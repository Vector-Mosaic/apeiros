"""Pure Card-13 authorization and shadow-qualification lifecycle semantics.

Persistence and provider execution belong to their existing owners.  This
module defines the exact front-loaded authorization, restrictive descendants,
semantic coordination epochs, provider reconciliation boundary, and explicit
Campaign failback that those owners must preserve.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Protocol, Sequence

from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw
from .workspace_commands import (
    AlertBundle,
    AlertClass,
    AlertEvent,
    AlertSummaryCode,
    prepare_alert_bundle,
)
from .workspace_store import ResearchControlStoreSnapshot, WorkspaceStore, WriterLease


_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class Card13LifecycleError(RuntimeError):
    """A closed Card-13 lifecycle invariant failed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _require_id(value: str, label: str) -> str:
    if not isinstance(value, str) or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a stable identifier")
    return value


def _require_sha256(value: str, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _require_utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{label} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _timestamp(value: datetime) -> str:
    return _require_utc(value, "timestamp").isoformat().replace("+00:00", "Z")


def _digest(value: Mapping[str, Any] | Sequence[Any]) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _dispatch_binding_transition(arm_key: str) -> str:
    """Encode an arm binding injectively without flattening its separators."""

    _arm_keys((arm_key,), "dispatch_binding_arm_key")
    return "dispatch_bound:" + _digest(
        {"kind": "card13_dispatch_binding_transition", "arm_key": arm_key}
    )


def _arm_keys(values: Sequence[str], label: str) -> tuple[str, ...]:
    result = tuple(values)
    if not result or len(set(result)) != len(result):
        raise ValueError(f"{label} must be nonempty and unique")
    for value in result:
        if not isinstance(value, str) or value.count("::") != 1:
            raise ValueError(f"{label} entries must use case_id::arm_id")
        case_id, arm_id = value.split("::", 1)
        _require_id(case_id, f"{label} case_id")
        _require_id(arm_id, f"{label} arm_id")
    return result


class CoordinationOwner(str, Enum):
    CAMPAIGN = "campaign"
    SHADOW_QUALIFICATION = "shadow_qualification"


class CoordinationDispatchScope(str, Enum):
    CAMPAIGN_INCUMBENT = "campaign_incumbent"
    CARD13_PREREGISTERED_ARMS_ONLY = "card13_preregistered_arms_only"


@dataclass(frozen=True, slots=True)
class SemanticCoordinationEpoch:
    """A research-coordination epoch, never a database writer epoch."""

    epoch_id: str
    sequence: int
    owner: CoordinationOwner
    dispatch_scope: CoordinationDispatchScope
    predecessor_epoch_id: str | None = None
    epoch_domain: str = "semantic_coordination"

    def __post_init__(self) -> None:
        _require_id(self.epoch_id, "epoch_id")
        if not isinstance(self.sequence, int) or self.sequence < 1:
            raise ValueError("semantic coordination epoch sequence must be positive")
        if not isinstance(self.owner, CoordinationOwner):
            raise TypeError("semantic coordination epoch owner must be typed")
        if not isinstance(self.dispatch_scope, CoordinationDispatchScope):
            raise TypeError("semantic coordination dispatch scope must be typed")
        if self.predecessor_epoch_id is not None:
            _require_id(self.predecessor_epoch_id, "predecessor_epoch_id")
        if self.epoch_domain != "semantic_coordination":
            raise ValueError("Card13 epochs cannot be database writer epochs")
        expected = {
            CoordinationOwner.CAMPAIGN: CoordinationDispatchScope.CAMPAIGN_INCUMBENT,
            CoordinationOwner.SHADOW_QUALIFICATION: (
                CoordinationDispatchScope.CARD13_PREREGISTERED_ARMS_ONLY
            ),
        }[self.owner]
        if self.dispatch_scope is not expected:
            raise ValueError("coordination owner and dispatch scope disagree")

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "epoch_id": self.epoch_id,
            "sequence": self.sequence,
            "owner": self.owner.value,
            "dispatch_scope": self.dispatch_scope.value,
            "predecessor_epoch_id": self.predecessor_epoch_id,
            "epoch_domain": self.epoch_domain,
            "database_writer_epoch": None,
        }


class Card13Action(str, Enum):
    ACTIVATE_SHADOW = "activate_shadow"
    DISPATCH_PREREGISTERED_ARMS = "dispatch_preregistered_arms"
    NARROW = "narrow"
    PAUSE = "pause"
    STOP = "stop"
    REVOKE = "revoke"
    RECONCILE = "reconcile"
    FAILBACK = "failback"


_SAFETY_ACTIONS = frozenset(
    {
        Card13Action.NARROW,
        Card13Action.PAUSE,
        Card13Action.STOP,
        Card13Action.REVOKE,
        Card13Action.RECONCILE,
        Card13Action.FAILBACK,
    }
)


@dataclass(frozen=True, slots=True)
class Card13AuthorizationScope:
    project_id: str
    operation_id: str
    source_commit: str
    configuration_digest: str
    qualification_plan_digest: str
    provider_id: str
    provider_profile: str
    budget_digest: str
    arm_keys: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_id(self.project_id, "project_id")
        _require_id(self.operation_id, "operation_id")
        if re.fullmatch(r"[0-9a-f]{40}", self.source_commit) is None:
            raise ValueError("source_commit must be an exact lowercase Git commit")
        for value, label in (
            (self.configuration_digest, "configuration_digest"),
            (self.qualification_plan_digest, "qualification_plan_digest"),
            (self.budget_digest, "budget_digest"),
        ):
            _require_sha256(value, label)
        _require_id(self.provider_id, "provider_id")
        _require_id(self.provider_profile, "provider_profile")
        object.__setattr__(self, "arm_keys", _arm_keys(self.arm_keys, "arm_keys"))

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "project_id": self.project_id,
            "operation_id": self.operation_id,
            "source_commit": self.source_commit,
            "configuration_digest": self.configuration_digest,
            "qualification_plan_digest": self.qualification_plan_digest,
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "budget_digest": self.budget_digest,
            "arm_keys": list(self.arm_keys),
            "coordination_mode": "mission_shadow_qualification",
            "mission_effect": "none",
            "strategy_effect": "none",
            "proof_effect": "none",
        }


@dataclass(frozen=True, slots=True)
class Card13Authorization:
    authorization_id: str
    task_authorization_ref: str
    scope: Card13AuthorizationScope
    campaign_epoch: SemanticCoordinationEpoch
    shadow_epoch: SemanticCoordinationEpoch
    allowed_actions: tuple[Card13Action, ...]
    issued_at: datetime
    expires_at: datetime
    authorization_digest: str
    interactive_approval_required: bool = False

    def __post_init__(self) -> None:
        _require_id(self.authorization_id, "authorization_id")
        _require_id(self.task_authorization_ref, "task_authorization_ref")
        if type(self.scope) is not Card13AuthorizationScope:
            raise TypeError("scope must be Card13AuthorizationScope")
        if type(self.campaign_epoch) is not SemanticCoordinationEpoch:
            raise TypeError("campaign_epoch must be a semantic epoch")
        if type(self.shadow_epoch) is not SemanticCoordinationEpoch:
            raise TypeError("shadow_epoch must be a semantic epoch")
        if self.campaign_epoch.owner is not CoordinationOwner.CAMPAIGN:
            raise ValueError("the incumbent epoch must be Campaign-owned")
        if self.shadow_epoch.owner is not CoordinationOwner.SHADOW_QUALIFICATION:
            raise ValueError("the future epoch must be shadow-qualification-owned")
        if (
            self.shadow_epoch.predecessor_epoch_id != self.campaign_epoch.epoch_id
            or self.shadow_epoch.sequence != self.campaign_epoch.sequence + 1
        ):
            raise ValueError("shadow epoch must be the next semantic epoch")
        actions = tuple(self.allowed_actions)
        if not actions or len(set(actions)) != len(actions):
            raise ValueError("allowed_actions must be nonempty and unique")
        if any(not isinstance(item, Card13Action) for item in actions):
            raise TypeError("allowed_actions must be typed")
        object.__setattr__(self, "allowed_actions", actions)
        issued = _require_utc(self.issued_at, "issued_at")
        expires = _require_utc(self.expires_at, "expires_at")
        object.__setattr__(self, "issued_at", issued)
        object.__setattr__(self, "expires_at", expires)
        if expires <= issued:
            raise ValueError("Card13 authorization must have a positive lifetime")
        if self.interactive_approval_required:
            raise ValueError("Card13 authorization must be front-loaded")
        _require_sha256(self.authorization_digest, "authorization_digest")
        if self.authorization_digest != _digest(self.body_mapping()):
            raise ValueError("Card13 authorization digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_authorization",
            "authorization_id": self.authorization_id,
            "task_authorization_ref": self.task_authorization_ref,
            "scope": self.scope.to_mapping(),
            "campaign_epoch": self.campaign_epoch.to_mapping(),
            "shadow_epoch": self.shadow_epoch.to_mapping(),
            "allowed_actions": [item.value for item in self.allowed_actions],
            "issued_at": _timestamp(self.issued_at),
            "expires_at": _timestamp(self.expires_at),
            "interactive_approval_required": False,
            "strict_descendants_only": True,
            "mathematical_effect": "none",
        }

    def is_expired(self, now: datetime) -> bool:
        return _require_utc(now, "now") >= self.expires_at


def build_card13_authorization(
    *,
    authorization_id: str,
    task_authorization_ref: str,
    scope: Card13AuthorizationScope,
    campaign_epoch: SemanticCoordinationEpoch,
    shadow_epoch: SemanticCoordinationEpoch,
    issued_at: datetime,
    expires_at: datetime,
    allowed_actions: Sequence[Card13Action] = tuple(Card13Action),
) -> Card13Authorization:
    values = {
        "authorization_id": authorization_id,
        "task_authorization_ref": task_authorization_ref,
        "scope": scope,
        "campaign_epoch": campaign_epoch,
        "shadow_epoch": shadow_epoch,
        "allowed_actions": tuple(allowed_actions),
        "issued_at": issued_at,
        "expires_at": expires_at,
    }
    body = {
        "kind": "card13_authorization",
        "authorization_id": authorization_id,
        "task_authorization_ref": task_authorization_ref,
        "scope": scope.to_mapping(),
        "campaign_epoch": campaign_epoch.to_mapping(),
        "shadow_epoch": shadow_epoch.to_mapping(),
        "allowed_actions": [item.value for item in allowed_actions],
        "issued_at": _timestamp(issued_at),
        "expires_at": _timestamp(expires_at),
        "interactive_approval_required": False,
        "strict_descendants_only": True,
        "mathematical_effect": "none",
    }
    return Card13Authorization(**values, authorization_digest=_digest(body))


@dataclass(frozen=True, slots=True)
class Card13DescendantCapability:
    capability_id: str
    parent_authorization_digest: str
    action: Card13Action
    qualification_plan_digest: str
    arm_keys: tuple[str, ...]
    issued_at: datetime
    expires_at: datetime
    capability_digest: str
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        _require_id(self.capability_id, "capability_id")
        _require_sha256(self.parent_authorization_digest, "parent_authorization_digest")
        if not isinstance(self.action, Card13Action):
            raise TypeError("action must be Card13Action")
        _require_sha256(self.qualification_plan_digest, "qualification_plan_digest")
        object.__setattr__(self, "arm_keys", _arm_keys(self.arm_keys, "arm_keys"))
        issued = _require_utc(self.issued_at, "issued_at")
        expires = _require_utc(self.expires_at, "expires_at")
        object.__setattr__(self, "issued_at", issued)
        object.__setattr__(self, "expires_at", expires)
        if expires <= issued:
            raise ValueError("descendant capability must have a positive lifetime")
        _require_sha256(self.capability_digest, "capability_digest")
        if self.capability_digest != _digest(self.body_mapping()):
            raise ValueError("descendant capability digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_descendant_capability",
            "capability_id": self.capability_id,
            "parent_authorization_digest": self.parent_authorization_digest,
            "action": self.action.value,
            "qualification_plan_digest": self.qualification_plan_digest,
            "arm_keys": list(self.arm_keys),
            "issued_at": _timestamp(self.issued_at),
            "expires_at": _timestamp(self.expires_at),
            "interactive_approval_required": False,
            "may_expand_parent": False,
        }

    def verify_issued(self) -> None:
        if type(self) is not Card13DescendantCapability:
            raise Card13LifecycleError(
                "capability_authority_invalid",
                "descendant capability subclasses have no authority",
            )
        expected = hmac.new(
            _CARD13_CAPABILITY_KEY,
            canonical_json_bytes(self.body_mapping()),
            hashlib.sha256,
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise Card13LifecycleError(
                "capability_authority_invalid",
                "descendant capability was not issued by this lifecycle controller",
            )


_CARD13_CAPABILITY_KEY = os.urandom(32)


class AttemptLifecycle(str, Enum):
    PLANNED = "planned"
    LEASED = "leased"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    FENCED = "fenced"

    @property
    def terminal(self) -> bool:
        return self in {self.SUCCEEDED, self.FAILED, self.CANCELLED, self.FENCED}


@dataclass(frozen=True, slots=True)
class AttemptObservation:
    attempt_id: str
    arm_key: str
    lifecycle: AttemptLifecycle
    unknown_effect: bool = False
    evidence_only: bool = False
    late_result_count: int = 0

    def __post_init__(self) -> None:
        _require_id(self.attempt_id, "attempt_id")
        _arm_keys((self.arm_key,), "arm_key")
        if not isinstance(self.lifecycle, AttemptLifecycle):
            raise TypeError("attempt lifecycle must be typed")
        if not isinstance(self.unknown_effect, bool) or not isinstance(
            self.evidence_only, bool
        ):
            raise TypeError("unknown_effect and evidence_only must be boolean")
        if self.unknown_effect is not (self.lifecycle is AttemptLifecycle.UNKNOWN):
            raise ValueError("unknown lifecycle and unknown effect must agree")
        if self.lifecycle in {AttemptLifecycle.UNKNOWN, AttemptLifecycle.FENCED} and not self.evidence_only:
            raise ValueError("unknown and fenced lifecycle observations are Evidence-only")
        if not isinstance(self.late_result_count, int) or self.late_result_count < 0:
            raise ValueError("late_result_count must be a nonnegative integer")
        if self.late_result_count and not self.evidence_only:
            raise ValueError("late provider output must remain Evidence-only")


@dataclass(frozen=True, slots=True)
class ProviderFenceReceipt:
    operation_id: str
    fence_generation: int
    accepted: bool
    provider_dispatch_blocked: bool

    def __post_init__(self) -> None:
        _require_id(self.operation_id, "operation_id")
        if self.fence_generation < 1:
            raise ValueError("provider fence generation must be positive")


@dataclass(frozen=True, slots=True)
class ProviderReconciliation:
    operation_id: str
    fence_generation: int
    attempts: tuple[AttemptObservation, ...]
    uncertainty_code: str | None = None

    def __post_init__(self) -> None:
        _require_id(self.operation_id, "operation_id")
        if self.fence_generation < 1:
            raise ValueError("reconciliation fence generation must be positive")
        if any(type(item) is not AttemptObservation for item in self.attempts):
            raise TypeError("reconciliation attempts must be typed")
        if len({item.attempt_id for item in self.attempts}) != len(self.attempts):
            raise ValueError("reconciliation attempt IDs must be unique")
        if self.uncertainty_code is not None and self.uncertainty_code not in {
            "provider_fence_exception",
            "provider_fence_invalid",
            "provider_reconcile_exception",
            "provider_reconcile_invalid",
        }:
            raise ValueError("reconciliation uncertainty code is not closed")

    @property
    def clear(self) -> bool:
        return self.uncertainty_code is None and all(
            item.lifecycle.terminal and not item.unknown_effect for item in self.attempts
        )

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "operation_id": self.operation_id,
            "fence_generation": self.fence_generation,
            "attempts": [
                {
                    "attempt_id": item.attempt_id,
                    "arm_key": item.arm_key,
                    "lifecycle": item.lifecycle.value,
                    "unknown_effect": item.unknown_effect,
                    "evidence_only": item.evidence_only,
                    "late_result_count": item.late_result_count,
                }
                for item in sorted(self.attempts, key=lambda value: value.attempt_id)
            ],
            "uncertainty_code": self.uncertainty_code,
            "clear": self.clear,
        }

    @property
    def digest_sha256(self) -> str:
        return _digest(self.to_mapping())


def _provider_reconciliation_from_mapping(value: object) -> ProviderReconciliation:
    if not isinstance(value, Mapping) or set(value) != {
        "operation_id",
        "fence_generation",
        "attempts",
        "uncertainty_code",
        "clear",
    }:
        raise Card13LifecycleError(
            "provider_reconciliation_invalid",
            "provider reconciliation mapping is malformed",
        )
    raw_attempts = value["attempts"]
    if not isinstance(raw_attempts, list):
        raise Card13LifecycleError(
            "provider_reconciliation_invalid",
            "provider reconciliation attempts are malformed",
        )
    try:
        attempts = tuple(
            AttemptObservation(
                attempt_id=item["attempt_id"],
                arm_key=item["arm_key"],
                lifecycle=AttemptLifecycle(item["lifecycle"]),
                unknown_effect=item["unknown_effect"],
                evidence_only=item["evidence_only"],
                late_result_count=item["late_result_count"],
            )
            for item in raw_attempts
            if isinstance(item, Mapping)
            and set(item)
            == {
                "attempt_id",
                "arm_key",
                "lifecycle",
                "unknown_effect",
                "evidence_only",
                "late_result_count",
            }
        )
        reconciliation = ProviderReconciliation(
            operation_id=value["operation_id"],
            fence_generation=value["fence_generation"],
            attempts=attempts,
            uncertainty_code=value["uncertainty_code"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise Card13LifecycleError(
            "provider_reconciliation_invalid",
            "provider reconciliation mapping is malformed",
        ) from exc
    if len(attempts) != len(raw_attempts) or value["clear"] is not reconciliation.clear:
        raise Card13LifecycleError(
            "provider_reconciliation_invalid",
            "provider reconciliation mapping has a forged derived value",
        )
    return reconciliation


def _validate_reconciliation_bindings(
    snapshot: "Card13LifecycleSnapshot",
    reconciliation: ProviderReconciliation,
    *,
    authorization: Card13Authorization | None = None,
) -> None:
    if (
        reconciliation.operation_id != snapshot.operation_id
        or reconciliation.fence_generation != snapshot.provider_fence_generation
    ):
        raise Card13LifecycleError(
            "provider_reconciliation_mismatch",
            "provider reconciliation is stale",
        )
    authorized_arm_keys = (
        authorization.scope.arm_keys
        if authorization is not None
        else tuple(
            dict.fromkeys(
                (*snapshot.allowed_arm_keys, *(item.arm_key for item in snapshot.dispatch_bindings))
            )
        )
    )
    if any(item.arm_key not in authorized_arm_keys for item in reconciliation.attempts):
        raise Card13LifecycleError(
            "provider_reconciliation_scope",
            "provider reconciliation contains another operation scope",
        )
    observed = {item.attempt_id: item for item in reconciliation.attempts}
    expected = {item.attempt_id: item for item in snapshot.dispatch_bindings}
    if not set(expected).issubset(observed):
        raise Card13LifecycleError(
            "provider_reconciliation_incomplete",
            "provider reconciliation omitted a durable primary Attempt",
        )
    for attempt_id, item in observed.items():
        binding = expected.get(attempt_id)
        if binding is not None and item.arm_key != binding.arm_key:
            raise Card13LifecycleError(
                "provider_reconciliation_binding",
                "provider reconciliation changed an Attempt arm binding",
            )
        if binding is None and not item.evidence_only:
            raise Card13LifecycleError(
                "provider_reconciliation_unbound",
                "an unbound primary Attempt blocks recovery",
            )


def _conservative_provider_reconciliation(
    snapshot: "Card13LifecycleSnapshot",
    *,
    uncertainty_code: str,
) -> ProviderReconciliation:
    """Freeze safe provider uncertainty without persisting exception text."""

    return ProviderReconciliation(
        operation_id=snapshot.operation_id,
        fence_generation=snapshot.provider_fence_generation,
        attempts=tuple(
            AttemptObservation(
                attempt_id=binding.attempt_id,
                arm_key=binding.arm_key,
                lifecycle=AttemptLifecycle.UNKNOWN,
                unknown_effect=True,
                evidence_only=True,
            )
            for binding in snapshot.dispatch_bindings
        ),
        uncertainty_code=uncertainty_code,
    )


class ProviderReconciliationPort(Protocol):
    """Workstation-owned provider lifecycle boundary."""

    def fence(
        self, *, operation_id: str, fence_generation: int, reason: str
    ) -> ProviderFenceReceipt: ...

    def reconcile(
        self, *, operation_id: str, fence_generation: int
    ) -> ProviderReconciliation: ...


class Card13Posture(str, Enum):
    AUTHORIZED = "authorized"
    SHADOW_ACTIVE = "shadow_active"
    PAUSED = "paused"
    STOPPED = "stopped"
    REVOKED = "revoked"
    RECOVERY_BLOCKED = "recovery_blocked"
    FAILED_BACK = "failed_back"


@dataclass(frozen=True, slots=True)
class Card13DispatchAttemptBinding:
    """One Workstation Attempt bound durably before its provider launch."""

    arm_key: str
    attempt_id: str
    attempt_chain_id: str
    attempt_sequence: int
    fence_id: str
    intent_binding_sha256: str
    fence_binding_sha256: str

    def __post_init__(self) -> None:
        _arm_keys((self.arm_key,), "dispatch binding arm_key")
        _require_id(self.attempt_id, "attempt_id")
        _require_id(self.attempt_chain_id, "attempt_chain_id")
        _require_id(self.fence_id, "fence_id")
        if self.attempt_sequence != 1:
            raise ValueError("Card13 dispatch binding must identify a primary Attempt")
        _require_sha256(self.intent_binding_sha256, "intent_binding_sha256")
        _require_sha256(self.fence_binding_sha256, "fence_binding_sha256")

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "arm_key": self.arm_key,
            "attempt_id": self.attempt_id,
            "attempt_chain_id": self.attempt_chain_id,
            "attempt_sequence": self.attempt_sequence,
            "fence_id": self.fence_id,
            "intent_binding_sha256": self.intent_binding_sha256,
            "fence_binding_sha256": self.fence_binding_sha256,
        }


@dataclass(frozen=True, slots=True)
class Card13LifecycleSnapshot:
    operation_id: str
    authorization_digest: str
    authorization_expires_at: datetime
    posture: Card13Posture
    active_coordination_epoch: SemanticCoordinationEpoch
    allowed_arm_keys: tuple[str, ...]
    issued_capability_documents: tuple[Mapping[str, Any], ...]
    dispatch_authorization_capability_digest: str | None
    dispatch_bindings: tuple[Card13DispatchAttemptBinding, ...]
    consumed_capability_digests: tuple[str, ...]
    provider_fence_generation: int
    pending_posture: Card13Posture | None
    pending_fence_reason: str | None
    pending_coordination_epoch: SemanticCoordinationEpoch | None
    revoked: bool
    state_sequence: int
    reconciliation_authorization_capability_digest: str | None = None
    required_restrictive_alert_bundle_digest: str | None = None
    persisted_restrictive_alert_bundle_digest: str | None = None
    database_writer_epoch: None = None

    def __post_init__(self) -> None:
        _require_id(self.operation_id, "operation_id")
        _require_sha256(self.authorization_digest, "authorization_digest")
        object.__setattr__(
            self,
            "authorization_expires_at",
            _require_utc(self.authorization_expires_at, "authorization_expires_at"),
        )
        if not isinstance(self.posture, Card13Posture):
            raise TypeError("posture must be Card13Posture")
        if type(self.active_coordination_epoch) is not SemanticCoordinationEpoch:
            raise TypeError("active_coordination_epoch must be semantic")
        object.__setattr__(
            self, "allowed_arm_keys", _arm_keys(self.allowed_arm_keys, "allowed_arm_keys")
        )
        issued_documents = tuple(
            deep_freeze(deep_thaw(item))
            for item in self.issued_capability_documents
        )
        issued_capabilities = tuple(
            _capability_from_mapping(item) for item in issued_documents
        )
        if len({item.capability_id for item in issued_capabilities}) != len(
            issued_capabilities
        ) or len({item.capability_digest for item in issued_capabilities}) != len(
            issued_capabilities
        ):
            raise ValueError("issued descendant capabilities must be unique")
        object.__setattr__(
            self,
            "issued_capability_documents",
            issued_documents,
        )
        if self.dispatch_authorization_capability_digest is not None:
            _require_sha256(
                self.dispatch_authorization_capability_digest,
                "dispatch_authorization_capability_digest",
            )
        bindings = tuple(self.dispatch_bindings)
        if any(type(item) is not Card13DispatchAttemptBinding for item in bindings):
            raise TypeError("dispatch_bindings must be typed")
        if len({item.arm_key for item in bindings}) != len(bindings):
            raise ValueError("dispatch bindings cannot repeat an arm")
        if len({item.attempt_id for item in bindings}) != len(bindings):
            raise ValueError("dispatch bindings cannot repeat an Attempt")
        object.__setattr__(self, "dispatch_bindings", bindings)
        consumed = tuple(self.consumed_capability_digests)
        if tuple(sorted(set(consumed))) != consumed:
            raise ValueError("consumed capability digests must be unique and sorted")
        for value in consumed:
            _require_sha256(value, "consumed_capability_digest")
        if not set(consumed).issubset(
            {item.capability_digest for item in issued_capabilities}
        ):
            raise ValueError("consumed capability was never durably issued")
        if (
            self.dispatch_authorization_capability_digest is not None
            and self.dispatch_authorization_capability_digest not in consumed
        ):
            raise ValueError("dispatch authorization must already be consumed")
        if self.reconciliation_authorization_capability_digest is not None:
            _require_sha256(
                self.reconciliation_authorization_capability_digest,
                "reconciliation_authorization_capability_digest",
            )
            if self.reconciliation_authorization_capability_digest not in consumed:
                raise ValueError("reconciliation authorization must already be consumed")
            if self.posture is not Card13Posture.RECOVERY_BLOCKED:
                raise ValueError(
                    "reconciliation authorization belongs only to active recovery"
                )
        object.__setattr__(self, "consumed_capability_digests", consumed)
        if not isinstance(self.provider_fence_generation, int) or self.provider_fence_generation < 0:
            raise ValueError("provider_fence_generation must be nonnegative")
        if self.pending_posture is not None and not isinstance(
            self.pending_posture, Card13Posture
        ):
            raise TypeError("pending_posture must be typed")
        if (self.pending_posture is None) != (self.pending_fence_reason is None):
            raise ValueError("pending posture and fence reason must appear together")
        if self.pending_coordination_epoch is not None and type(
            self.pending_coordination_epoch
        ) is not SemanticCoordinationEpoch:
            raise TypeError("pending coordination epoch must be semantic")
        if self.pending_fence_reason is not None:
            _require_id(self.pending_fence_reason, "pending_fence_reason")
            if self.posture is not Card13Posture.RECOVERY_BLOCKED:
                raise ValueError("a pending fence requires recovery-blocked posture")
            if self.provider_fence_generation < 1:
                raise ValueError("a pending fence requires a positive generation")
        if self.pending_coordination_epoch is not None and (
            self.posture is not Card13Posture.RECOVERY_BLOCKED
            or self.pending_posture is not Card13Posture.FAILED_BACK
            or self.pending_coordination_epoch.owner is not CoordinationOwner.CAMPAIGN
            or self.pending_coordination_epoch.predecessor_epoch_id
            != self.active_coordination_epoch.epoch_id
            or self.pending_coordination_epoch.sequence
            != self.active_coordination_epoch.sequence + 1
        ):
            raise ValueError("pending failback epoch is not the next Campaign epoch")
        if (
            self.pending_posture is Card13Posture.FAILED_BACK
        ) is (self.pending_coordination_epoch is None):
            raise ValueError("failed-back pending posture requires its exact Campaign epoch")
        if not isinstance(self.revoked, bool):
            raise TypeError("revoked must be boolean")
        if self.revoked and self.posture not in {
            Card13Posture.RECOVERY_BLOCKED,
            Card13Posture.REVOKED,
            Card13Posture.FAILED_BACK,
        }:
            raise ValueError("revocation cannot coexist with launch-capable posture")
        if not isinstance(self.state_sequence, int) or self.state_sequence < 1:
            raise ValueError("state_sequence must be positive")
        for value, label in (
            (
                self.required_restrictive_alert_bundle_digest,
                "required_restrictive_alert_bundle_digest",
            ),
            (
                self.persisted_restrictive_alert_bundle_digest,
                "persisted_restrictive_alert_bundle_digest",
            ),
        ):
            if value is not None:
                _require_sha256(value, label)
        if self.persisted_restrictive_alert_bundle_digest is not None and (
            self.persisted_restrictive_alert_bundle_digest
            != self.required_restrictive_alert_bundle_digest
        ):
            raise ValueError(
                "persisted restrictive alert must equal its exact durable requirement"
            )
        if self.required_restrictive_alert_bundle_digest is not None and (
            self.posture is not Card13Posture.RECOVERY_BLOCKED
            or self.pending_fence_reason not in {"narrow", "pause", "stop", "revoke"}
        ):
            raise ValueError(
                "restrictive alert requirements belong only to an explicit pending fence"
            )
        if self.database_writer_epoch is not None:
            raise ValueError("Card13 lifecycle state is not a database writer epoch")

    @property
    def dispatched_arm_keys(self) -> tuple[str, ...]:
        return tuple(item.arm_key for item in self.dispatch_bindings)

    @property
    def launch_allowed(self) -> bool:
        return self.posture is Card13Posture.SHADOW_ACTIVE and not self.revoked

    @property
    def dispatch_complete(self) -> bool:
        return set(self.dispatched_arm_keys) == set(self.allowed_arm_keys)

    @property
    def digest_sha256(self) -> str:
        return _digest(self.to_mapping())

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_lifecycle_snapshot",
            "operation_id": self.operation_id,
            "authorization_digest": self.authorization_digest,
            "authorization_expires_at": _timestamp(self.authorization_expires_at),
            "posture": self.posture.value,
            "active_coordination_epoch": self.active_coordination_epoch.to_mapping(),
            "allowed_arm_keys": list(self.allowed_arm_keys),
            "issued_capabilities": [
                deep_thaw(item) for item in self.issued_capability_documents
            ],
            "dispatch_authorization_capability_digest": (
                self.dispatch_authorization_capability_digest
            ),
            "dispatch_bindings": [item.to_mapping() for item in self.dispatch_bindings],
            "consumed_capability_digests": list(self.consumed_capability_digests),
            "provider_fence_generation": self.provider_fence_generation,
            "pending_posture": (
                self.pending_posture.value if self.pending_posture is not None else None
            ),
            "pending_fence_reason": self.pending_fence_reason,
            "pending_coordination_epoch": (
                self.pending_coordination_epoch.to_mapping()
                if self.pending_coordination_epoch is not None
                else None
            ),
            "revoked": self.revoked,
            "state_sequence": self.state_sequence,
            "reconciliation_authorization_capability_digest": (
                self.reconciliation_authorization_capability_digest
            ),
            "required_restrictive_alert_bundle_digest": (
                self.required_restrictive_alert_bundle_digest
            ),
            "persisted_restrictive_alert_bundle_digest": (
                self.persisted_restrictive_alert_bundle_digest
            ),
            "launch_allowed": self.launch_allowed,
            "database_writer_epoch": None,
        }


@dataclass(frozen=True, slots=True)
class Card13LifecycleCheckpoint:
    snapshot: Card13LifecycleSnapshot
    record_sha256: str
    control_snapshot: ResearchControlStoreSnapshot

    def __post_init__(self) -> None:
        if type(self.snapshot) is not Card13LifecycleSnapshot:
            raise TypeError("checkpoint snapshot must be typed")
        _require_sha256(self.record_sha256, "record_sha256")
        if type(self.control_snapshot) is not ResearchControlStoreSnapshot:
            raise TypeError("checkpoint control snapshot must be store-issued")
        self.control_snapshot.verify_issued()


_CARD13_ALERT_SOURCE_SEAL = object()
_CARD13_ALERT_SOURCE_KEY = os.urandom(32)
_CARD13_HOLD_RESOLUTION_SOURCE_SEAL = object()
_CARD13_HOLD_RESOLUTION_SOURCE_KEY = os.urandom(32)


def _card13_alert_bundle_digest(bundle: AlertBundle) -> str:
    bundle.verify_issued()
    return _digest(bundle.to_mapping())


def _card13_alert_id(
    *, operation_id: str, fence_generation: int, role: str
) -> str:
    role_code = {"restrictive_control": "d", "integrity_reconciliation": "a2"}.get(
        role
    )
    if role_code is None:
        raise ValueError("Card13 alert role is unsupported")
    suffix = _digest(
        {
            "operation_id": operation_id,
            "fence_generation": fence_generation,
            "role": role,
        }
    )[:32]
    return f"card13.alert.{role_code}.{suffix}"


def _card13_fence_dependency_id(
    *, operation_id: str, fence_generation: int
) -> str:
    suffix = _digest(
        {
            "operation_id": operation_id,
            "fence_generation": fence_generation,
            "kind": "card13_provider_fence_dependency",
        }
    )[:32]
    return f"card13.fence.{suffix}"


def _restrictive_alert_bundle(
    snapshot: Card13LifecycleSnapshot, *, project_id: str
) -> AlertBundle:
    if (
        snapshot.posture is not Card13Posture.RECOVERY_BLOCKED
        or snapshot.pending_posture is None
        or snapshot.pending_fence_reason not in {"narrow", "pause", "stop", "revoke"}
        or snapshot.provider_fence_generation < 1
    ):
        raise Card13LifecycleError(
            "restrictive_alert_not_required",
            "class-D diagnostics belong only to an explicit pending fence",
        )
    trigger_digest = _digest(
        {
            "kind": "card13_restrictive_control_alert_trigger",
            "operation_id": snapshot.operation_id,
            "authorization_digest": snapshot.authorization_digest,
            "fence_generation": snapshot.provider_fence_generation,
            "pending_fence_reason": snapshot.pending_fence_reason,
            "pending_posture": snapshot.pending_posture.value,
            "allowed_arm_keys": list(snapshot.allowed_arm_keys),
            "dispatch_bindings": [
                item.to_mapping() for item in snapshot.dispatch_bindings
            ],
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }
    )
    return prepare_alert_bundle(
        AlertEvent(
            alert_id=_card13_alert_id(
                operation_id=snapshot.operation_id,
                fence_generation=snapshot.provider_fence_generation,
                role="restrictive_control",
            ),
            alert_class=AlertClass.D,
            project_id=project_id,
            trigger_digest=trigger_digest,
            scope=tuple(
                sorted(
                    {
                        snapshot.operation_id,
                        *(item.attempt_id for item in snapshot.dispatch_bindings),
                    }
                )
            ),
            summary_code=AlertSummaryCode.DIAGNOSTIC_RECORDED,
            closure_digest=None,
        )
    )


def _reconciliation_alert_bundle(
    snapshot: Card13LifecycleSnapshot,
    reconciliation: ProviderReconciliation,
    *,
    project_id: str,
) -> AlertBundle:
    if (
        snapshot.posture is not Card13Posture.RECOVERY_BLOCKED
        or snapshot.pending_posture is None
        or snapshot.pending_fence_reason is None
        or reconciliation.clear
        or reconciliation.operation_id != snapshot.operation_id
        or reconciliation.fence_generation != snapshot.provider_fence_generation
    ):
        raise Card13LifecycleError(
            "reconciliation_alert_not_required",
            "class-A2 requires the exact current non-clear reconciliation",
        )
    affected_attempt_ids = {
        item.attempt_id
        for item in reconciliation.attempts
        if item.unknown_effect or not item.lifecycle.terminal
    }
    if not affected_attempt_ids and reconciliation.uncertainty_code is None:
        raise Card13LifecycleError(
            "reconciliation_alert_not_required",
            "a non-clear reconciliation must identify at least one affected Attempt",
        )
    scope = tuple(
        sorted(
            {
                snapshot.operation_id,
                _card13_fence_dependency_id(
                    operation_id=snapshot.operation_id,
                    fence_generation=snapshot.provider_fence_generation,
                ),
                *affected_attempt_ids,
            }
        )
    )
    return prepare_alert_bundle(
        AlertEvent(
            alert_id=_card13_alert_id(
                operation_id=snapshot.operation_id,
                fence_generation=snapshot.provider_fence_generation,
                role="integrity_reconciliation",
            ),
            alert_class=AlertClass.A2,
            project_id=project_id,
            trigger_digest=reconciliation.digest_sha256,
            scope=scope,
            summary_code=AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
            closure_digest=reconciliation.digest_sha256,
        ),
        dependency_scope=scope,
    )


@dataclass(frozen=True, slots=True)
class Card13LifecycleAlertSource:
    """One sealed Card13 wrapper around the existing AlertBundle owner."""

    role: str
    operation_id: str
    authorization_digest: str
    writer_epoch: int
    fence_generation: int
    lifecycle_record_sha256: str
    lifecycle_snapshot_sha256: str
    bundle: AlertBundle
    reconciliation: Mapping[str, Any] | None
    digest_sha256: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self._seal is not _CARD13_ALERT_SOURCE_SEAL:
            raise TypeError("Card13 alert sources are issued only by lifecycle helpers")
        if self.role not in {"restrictive_control", "integrity_reconciliation"}:
            raise ValueError("Card13 alert role is unsupported")
        _require_id(self.operation_id, "alert operation_id")
        _require_sha256(self.authorization_digest, "alert authorization_digest")
        if self.writer_epoch < 1 or self.fence_generation < 1:
            raise ValueError("Card13 alert writer/fence generation must be positive")
        _require_sha256(self.lifecycle_record_sha256, "lifecycle_record_sha256")
        _require_sha256(self.lifecycle_snapshot_sha256, "lifecycle_snapshot_sha256")
        if type(self.bundle) is not AlertBundle:
            raise TypeError("Card13 alert source requires the exact AlertBundle")
        self.bundle.verify_issued()
        if self.role == "restrictive_control":
            if (
                self.bundle.event.alert_class is not AlertClass.D
                or self.bundle.hold is not None
                or self.reconciliation is not None
            ):
                raise ValueError("restrictive Card13 diagnostics are class-D and hold-free")
        elif (
            self.bundle.event.alert_class is not AlertClass.A2
            or self.bundle.hold is None
            or not isinstance(self.reconciliation, Mapping)
        ):
            raise ValueError("Card13 reconciliation alerts require one class-A2 hold")
        _require_sha256(self.digest_sha256, "Card13 alert source digest")
        if self.digest_sha256 != _digest(self.body_mapping()):
            raise ValueError("Card13 alert source digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_lifecycle_alert_source",
            "role": self.role,
            "operation_id": self.operation_id,
            "authorization_digest": self.authorization_digest,
            "writer_epoch": self.writer_epoch,
            "fence_generation": self.fence_generation,
            "lifecycle_record_sha256": self.lifecycle_record_sha256,
            "lifecycle_snapshot_sha256": self.lifecycle_snapshot_sha256,
            "bundle": self.bundle.to_mapping(),
            "bundle_digest": _card13_alert_bundle_digest(self.bundle),
            "reconciliation": (
                deep_thaw(self.reconciliation)
                if self.reconciliation is not None
                else None
            ),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        expected = hmac.new(
            _CARD13_ALERT_SOURCE_KEY,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).digest()
        if (
            type(self) is not Card13LifecycleAlertSource
            or self._seal is not _CARD13_ALERT_SOURCE_SEAL
            or self._issuance_tag is None
            or not hmac.compare_digest(self._issuance_tag, expected)
        ):
            raise Card13LifecycleError(
                "alert_source_invalid", "Card13 alert source was not issued here"
            )


def _issue_card13_alert_source(
    *,
    role: str,
    authorization: Card13Authorization,
    checkpoint: Card13LifecycleCheckpoint,
    writer_epoch: int,
    bundle: AlertBundle,
    reconciliation: ProviderReconciliation | None,
) -> Card13LifecycleAlertSource:
    snapshot = checkpoint.snapshot
    if (
        snapshot.operation_id != authorization.scope.operation_id
        or snapshot.authorization_digest != authorization.authorization_digest
    ):
        raise Card13LifecycleError(
            "alert_source_stale", "Card13 alert source belongs to another lifecycle"
        )
    body = {
        "kind": "card13_lifecycle_alert_source",
        "role": role,
        "operation_id": snapshot.operation_id,
        "authorization_digest": snapshot.authorization_digest,
        "writer_epoch": writer_epoch,
        "fence_generation": snapshot.provider_fence_generation,
        "lifecycle_record_sha256": checkpoint.record_sha256,
        "lifecycle_snapshot_sha256": snapshot.digest_sha256,
        "bundle": bundle.to_mapping(),
        "bundle_digest": _card13_alert_bundle_digest(bundle),
        "reconciliation": (
            reconciliation.to_mapping() if reconciliation is not None else None
        ),
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    source = Card13LifecycleAlertSource(
        role=role,
        operation_id=snapshot.operation_id,
        authorization_digest=snapshot.authorization_digest,
        writer_epoch=writer_epoch,
        fence_generation=snapshot.provider_fence_generation,
        lifecycle_record_sha256=checkpoint.record_sha256,
        lifecycle_snapshot_sha256=snapshot.digest_sha256,
        bundle=bundle,
        reconciliation=(
            deep_freeze(reconciliation.to_mapping())
            if reconciliation is not None
            else None
        ),
        digest_sha256=_digest(body),
        _seal=_CARD13_ALERT_SOURCE_SEAL,
    )
    object.__setattr__(
        source,
        "_issuance_tag",
        hmac.new(
            _CARD13_ALERT_SOURCE_KEY,
            canonical_json_bytes(source.to_mapping()),
            hashlib.sha256,
        ).digest(),
    )
    source.verify_issued()
    return source


def issue_card13_restrictive_alert_source(
    *,
    authorization: Card13Authorization,
    checkpoint: Card13LifecycleCheckpoint,
    writer_epoch: int,
) -> Card13LifecycleAlertSource:
    bundle = _restrictive_alert_bundle(
        checkpoint.snapshot,
        project_id=authorization.scope.project_id,
    )
    if checkpoint.snapshot.required_restrictive_alert_bundle_digest != (
        _card13_alert_bundle_digest(bundle)
    ):
        raise Card13LifecycleError(
            "restrictive_alert_stale",
            "durable restrictive alert requirement does not match its bundle",
        )
    return _issue_card13_alert_source(
        role="restrictive_control",
        authorization=authorization,
        checkpoint=checkpoint,
        writer_epoch=writer_epoch,
        bundle=bundle,
        reconciliation=None,
    )


def issue_card13_reconciliation_alert_source(
    *,
    authorization: Card13Authorization,
    checkpoint: Card13LifecycleCheckpoint,
    writer_epoch: int,
    reconciliation: ProviderReconciliation,
) -> Card13LifecycleAlertSource:
    _validate_reconciliation_bindings(
        checkpoint.snapshot,
        reconciliation,
        authorization=authorization,
    )
    return _issue_card13_alert_source(
        role="integrity_reconciliation",
        authorization=authorization,
        checkpoint=checkpoint,
        writer_epoch=writer_epoch,
        bundle=_reconciliation_alert_bundle(
            checkpoint.snapshot,
            reconciliation,
            project_id=authorization.scope.project_id,
        ),
        reconciliation=reconciliation,
    )


@dataclass(frozen=True, slots=True)
class Card13LifecycleHoldResolutionSource:
    """One sealed A2 resolution bound to a clear provider reconciliation."""

    operation_id: str
    authorization_digest: str
    resolution_authorization_digest: str
    writer_epoch: int
    fence_generation: int
    lifecycle_record_sha256: str
    lifecycle_snapshot_sha256: str
    alert_id: str
    hold_id: str
    target_scope: tuple[str, ...]
    closure_digest: str
    integrity_reconciliation: Mapping[str, Any]
    digest_sha256: str
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if self._seal is not _CARD13_HOLD_RESOLUTION_SOURCE_SEAL:
            raise TypeError("Card13 hold resolutions are issued only by lifecycle helpers")
        _require_id(self.operation_id, "resolution operation_id")
        _require_sha256(self.authorization_digest, "resolution authorization_digest")
        _require_sha256(
            self.resolution_authorization_digest,
            "resolution descendant authorization digest",
        )
        if self.writer_epoch < 1 or self.fence_generation < 1:
            raise ValueError("Card13 resolution writer/fence generation must be positive")
        for value, label in (
            (self.lifecycle_record_sha256, "lifecycle_record_sha256"),
            (self.lifecycle_snapshot_sha256, "lifecycle_snapshot_sha256"),
            (self.closure_digest, "closure_digest"),
            (self.digest_sha256, "Card13 hold-resolution source digest"),
        ):
            _require_sha256(value, label)
        _require_id(self.alert_id, "resolution alert_id")
        _require_id(self.hold_id, "resolution hold_id")
        scope = tuple(sorted(set(self.target_scope)))
        if not scope:
            raise ValueError("Card13 hold resolution scope cannot be empty")
        for value in scope:
            _require_id(value, "resolution scope item")
        object.__setattr__(self, "target_scope", scope)
        if not isinstance(self.integrity_reconciliation, Mapping) or not bool(
            self.integrity_reconciliation.get("clear")
        ):
            raise ValueError("Card13 A2 resolution requires one clear reconciliation")
        if self.digest_sha256 != _digest(self.body_mapping()):
            raise ValueError("Card13 hold-resolution source digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_lifecycle_hold_resolution_source",
            "operation_id": self.operation_id,
            "authorization_digest": self.authorization_digest,
            "resolution_authorization_digest": (
                self.resolution_authorization_digest
            ),
            "writer_epoch": self.writer_epoch,
            "fence_generation": self.fence_generation,
            "lifecycle_record_sha256": self.lifecycle_record_sha256,
            "lifecycle_snapshot_sha256": self.lifecycle_snapshot_sha256,
            "alert_id": self.alert_id,
            "hold_id": self.hold_id,
            "target_scope": list(self.target_scope),
            "closure_digest": self.closure_digest,
            "integrity_reconciliation": deep_thaw(self.integrity_reconciliation),
            "integrity_reconciliation_digest": _digest(
                self.integrity_reconciliation
            ),
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "digest_sha256": self.digest_sha256}

    def verify_issued(self) -> None:
        expected = hmac.new(
            _CARD13_HOLD_RESOLUTION_SOURCE_KEY,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).digest()
        if (
            type(self) is not Card13LifecycleHoldResolutionSource
            or self._seal is not _CARD13_HOLD_RESOLUTION_SOURCE_SEAL
            or self._issuance_tag is None
            or not hmac.compare_digest(self._issuance_tag, expected)
        ):
            raise Card13LifecycleError(
                "hold_resolution_source_invalid",
                "Card13 hold-resolution source was not issued here",
            )


def issue_card13_hold_resolution_source(
    *,
    authorization: Card13Authorization,
    checkpoint: Card13LifecycleCheckpoint,
    writer_epoch: int,
    reconciliation: ProviderReconciliation,
    alert_id: str,
    hold_id: str,
    target_scope: Sequence[str],
    closure_digest: str,
) -> Card13LifecycleHoldResolutionSource:
    snapshot = checkpoint.snapshot
    _validate_reconciliation_bindings(
        snapshot,
        reconciliation,
        authorization=authorization,
    )
    if (
        snapshot.operation_id != authorization.scope.operation_id
        or snapshot.authorization_digest != authorization.authorization_digest
        or snapshot.posture is not Card13Posture.RECOVERY_BLOCKED
        or snapshot.reconciliation_authorization_capability_digest is None
        or reconciliation.operation_id != snapshot.operation_id
        or reconciliation.fence_generation != snapshot.provider_fence_generation
        or not reconciliation.clear
        or alert_id
        != _card13_alert_id(
            operation_id=snapshot.operation_id,
            fence_generation=snapshot.provider_fence_generation,
            role="integrity_reconciliation",
        )
        or hold_id != f"hold:{alert_id}"
    ):
        raise Card13LifecycleError(
            "hold_resolution_stale",
            "Card13 A2 resolution is not bound to the current clear reconciliation",
        )
    body = {
        "kind": "card13_lifecycle_hold_resolution_source",
        "operation_id": snapshot.operation_id,
        "authorization_digest": snapshot.authorization_digest,
        "resolution_authorization_digest": (
            snapshot.reconciliation_authorization_capability_digest
        ),
        "writer_epoch": writer_epoch,
        "fence_generation": snapshot.provider_fence_generation,
        "lifecycle_record_sha256": checkpoint.record_sha256,
        "lifecycle_snapshot_sha256": snapshot.digest_sha256,
        "alert_id": alert_id,
        "hold_id": hold_id,
        "target_scope": list(tuple(sorted(set(target_scope)))),
        "closure_digest": closure_digest,
        "integrity_reconciliation": reconciliation.to_mapping(),
        "integrity_reconciliation_digest": reconciliation.digest_sha256,
        "canonical_effect": "none",
        "mathematical_effect": "none",
    }
    source = Card13LifecycleHoldResolutionSource(
        operation_id=snapshot.operation_id,
        authorization_digest=snapshot.authorization_digest,
        resolution_authorization_digest=(
            snapshot.reconciliation_authorization_capability_digest
        ),
        writer_epoch=writer_epoch,
        fence_generation=snapshot.provider_fence_generation,
        lifecycle_record_sha256=checkpoint.record_sha256,
        lifecycle_snapshot_sha256=snapshot.digest_sha256,
        alert_id=alert_id,
        hold_id=hold_id,
        target_scope=tuple(target_scope),
        closure_digest=closure_digest,
        integrity_reconciliation=deep_freeze(reconciliation.to_mapping()),
        digest_sha256=_digest(body),
        _seal=_CARD13_HOLD_RESOLUTION_SOURCE_SEAL,
    )
    object.__setattr__(
        source,
        "_issuance_tag",
        hmac.new(
            _CARD13_HOLD_RESOLUTION_SOURCE_KEY,
            canonical_json_bytes(source.to_mapping()),
            hashlib.sha256,
        ).digest(),
    )
    source.verify_issued()
    return source


def _parse_timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise Card13LifecycleError("lifecycle_checkpoint_invalid", f"{label} is invalid")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", f"{label} is invalid"
        ) from exc
    return _require_utc(parsed, label)


def _epoch_from_mapping(value: object) -> SemanticCoordinationEpoch:
    if not isinstance(value, Mapping) or set(value) != {
        "epoch_id",
        "sequence",
        "owner",
        "dispatch_scope",
        "predecessor_epoch_id",
        "epoch_domain",
        "database_writer_epoch",
    }:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "semantic epoch mapping is invalid"
        )
    if value["database_writer_epoch"] is not None:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "semantic epoch became a writer epoch"
        )
    try:
        return SemanticCoordinationEpoch(
            epoch_id=value["epoch_id"],
            sequence=value["sequence"],
            owner=CoordinationOwner(value["owner"]),
            dispatch_scope=CoordinationDispatchScope(value["dispatch_scope"]),
            predecessor_epoch_id=value["predecessor_epoch_id"],
            epoch_domain=value["epoch_domain"],
        )
    except (TypeError, ValueError) as exc:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "semantic epoch mapping is invalid"
        ) from exc


def _capability_from_mapping(value: object) -> Card13DescendantCapability:
    if not isinstance(value, Mapping):
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "descendant capability mapping is invalid"
        )
    try:
        capability = Card13DescendantCapability(
            capability_id=value["capability_id"],
            parent_authorization_digest=value["parent_authorization_digest"],
            action=Card13Action(value["action"]),
            qualification_plan_digest=value["qualification_plan_digest"],
            arm_keys=tuple(value["arm_keys"]),
            issued_at=_parse_timestamp(value["issued_at"], "capability.issued_at"),
            expires_at=_parse_timestamp(value["expires_at"], "capability.expires_at"),
            capability_digest=_digest(value),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "descendant capability mapping is invalid"
        ) from exc
    if deep_thaw(capability.body_mapping()) != deep_thaw(value):
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "descendant capability fields are invalid"
        )
    return capability


def _authorization_from_mapping(value: object) -> Card13Authorization:
    if not isinstance(value, Mapping):
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "Card13 authorization mapping is invalid"
        )
    try:
        scope_mapping = value["scope"]
        if not isinstance(scope_mapping, Mapping):
            raise TypeError("authorization scope must be an object")
        scope = Card13AuthorizationScope(
            project_id=scope_mapping["project_id"],
            operation_id=scope_mapping["operation_id"],
            source_commit=scope_mapping["source_commit"],
            configuration_digest=scope_mapping["configuration_digest"],
            qualification_plan_digest=scope_mapping["qualification_plan_digest"],
            provider_id=scope_mapping["provider_id"],
            provider_profile=scope_mapping["provider_profile"],
            budget_digest=scope_mapping["budget_digest"],
            arm_keys=tuple(scope_mapping["arm_keys"]),
        )
        authorization = Card13Authorization(
            authorization_id=value["authorization_id"],
            task_authorization_ref=value["task_authorization_ref"],
            scope=scope,
            campaign_epoch=_epoch_from_mapping(value["campaign_epoch"]),
            shadow_epoch=_epoch_from_mapping(value["shadow_epoch"]),
            allowed_actions=tuple(
                Card13Action(item) for item in value["allowed_actions"]
            ),
            issued_at=_parse_timestamp(value["issued_at"], "authorization.issued_at"),
            expires_at=_parse_timestamp(
                value["expires_at"], "authorization.expires_at"
            ),
            authorization_digest=_digest(value),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "Card13 authorization mapping is invalid"
        ) from exc
    if deep_thaw(authorization.body_mapping()) != deep_thaw(value):
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "Card13 authorization fields are invalid"
        )
    return authorization


def _validate_persisted_capability_contract(
    authorization: Card13Authorization,
    previous: Card13LifecycleSnapshot,
    capability_mapping: Mapping[str, Any],
    *,
    expected_action: Card13Action,
    transition_at: datetime,
    exact_arms: tuple[str, ...] | None = None,
    require_prior_issuance: bool = True,
) -> Card13DescendantCapability:
    capability = _capability_from_mapping(capability_mapping)
    if (
        capability.parent_authorization_digest != authorization.authorization_digest
        or capability.qualification_plan_digest
        != authorization.scope.qualification_plan_digest
        or capability.action is not expected_action
        or expected_action not in authorization.allowed_actions
        or capability.issued_at < authorization.issued_at
        or capability.issued_at > transition_at
        or authorization.is_expired(capability.issued_at)
        or transition_at >= capability.expires_at
        or (
            expected_action not in _SAFETY_ACTIONS
            and capability.expires_at > authorization.expires_at
        )
    ):
        raise Card13LifecycleError(
            "transition_capability_mismatch",
            "persisted descendant capability exceeds its parent or trusted time",
        )
    if require_prior_issuance:
        issued = {
            _capability_from_mapping(item).capability_digest: item
            for item in previous.issued_capability_documents
        }.get(capability.capability_digest)
        if issued is None or deep_thaw(issued) != deep_thaw(capability.body_mapping()):
            raise Card13LifecycleError(
                "capability_not_issued",
                "persisted descendant capability lacks its prior issuance transition",
            )
        if capability.capability_digest in previous.consumed_capability_digests:
            raise Card13LifecycleError(
                "capability_replayed",
                "persisted descendant capability was already consumed",
            )
    if expected_action in _SAFETY_ACTIONS:
        if not set(previous.allowed_arm_keys).issubset(capability.arm_keys):
            raise Card13LifecycleError(
                "incomplete_safety_scope",
                "persisted safety capability does not cover the current scope",
            )
    elif not set(capability.arm_keys).issubset(previous.allowed_arm_keys):
        raise Card13LifecycleError(
            "scope_expansion", "persisted capability exceeds the current scope"
        )
    if exact_arms is not None and capability.arm_keys != exact_arms:
        raise Card13LifecycleError(
            "incomplete_arm_set", "persisted capability lacks the exact arm set"
        )
    return capability


def _snapshot_from_mapping(value: object) -> Card13LifecycleSnapshot:
    expected = {
        "kind",
        "operation_id",
        "authorization_digest",
        "authorization_expires_at",
        "posture",
        "active_coordination_epoch",
        "allowed_arm_keys",
        "issued_capabilities",
        "dispatch_authorization_capability_digest",
        "dispatch_bindings",
        "consumed_capability_digests",
        "provider_fence_generation",
        "pending_posture",
        "pending_fence_reason",
        "pending_coordination_epoch",
        "revoked",
        "state_sequence",
        "reconciliation_authorization_capability_digest",
        "required_restrictive_alert_bundle_digest",
        "persisted_restrictive_alert_bundle_digest",
        "launch_allowed",
        "database_writer_epoch",
    }
    if not isinstance(value, Mapping) or set(value) != expected:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "lifecycle snapshot fields are invalid"
        )
    if value["kind"] != "card13_lifecycle_snapshot" or value["database_writer_epoch"] is not None:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "lifecycle snapshot kind is invalid"
        )
    raw_bindings = value["dispatch_bindings"]
    raw_capabilities = value["issued_capabilities"]
    if not isinstance(raw_bindings, list) or not isinstance(raw_capabilities, list):
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "dispatch bindings are invalid"
        )
    bindings: list[Card13DispatchAttemptBinding] = []
    binding_fields = {
        "arm_key",
        "attempt_id",
        "attempt_chain_id",
        "attempt_sequence",
        "fence_id",
        "intent_binding_sha256",
        "fence_binding_sha256",
    }
    try:
        for raw in raw_bindings:
            if not isinstance(raw, Mapping) or set(raw) != binding_fields:
                raise ValueError("dispatch binding fields are invalid")
            bindings.append(Card13DispatchAttemptBinding(**dict(raw)))
        pending_raw = value["pending_posture"]
        pending_epoch_raw = value["pending_coordination_epoch"]
        snapshot = Card13LifecycleSnapshot(
            operation_id=value["operation_id"],
            authorization_digest=value["authorization_digest"],
            authorization_expires_at=_parse_timestamp(
                value["authorization_expires_at"], "authorization_expires_at"
            ),
            posture=Card13Posture(value["posture"]),
            active_coordination_epoch=_epoch_from_mapping(
                value["active_coordination_epoch"]
            ),
            allowed_arm_keys=tuple(value["allowed_arm_keys"]),
            issued_capability_documents=tuple(raw_capabilities),
            dispatch_authorization_capability_digest=value[
                "dispatch_authorization_capability_digest"
            ],
            dispatch_bindings=tuple(bindings),
            consumed_capability_digests=tuple(value["consumed_capability_digests"]),
            provider_fence_generation=value["provider_fence_generation"],
            pending_posture=(Card13Posture(pending_raw) if pending_raw is not None else None),
            pending_fence_reason=value["pending_fence_reason"],
            pending_coordination_epoch=(
                _epoch_from_mapping(pending_epoch_raw)
                if pending_epoch_raw is not None
                else None
            ),
            revoked=value["revoked"],
            state_sequence=value["state_sequence"],
            reconciliation_authorization_capability_digest=value[
                "reconciliation_authorization_capability_digest"
            ],
            required_restrictive_alert_bundle_digest=value[
                "required_restrictive_alert_bundle_digest"
            ],
            persisted_restrictive_alert_bundle_digest=value[
                "persisted_restrictive_alert_bundle_digest"
            ],
        )
    except (TypeError, ValueError) as exc:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "lifecycle snapshot content is invalid"
        ) from exc
    if value["launch_allowed"] is not snapshot.launch_allowed:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "derived launch posture was forged"
        )
    return snapshot


def _validate_persisted_card13_lifecycle_delta(
    previous_mapping: Mapping[str, Any] | None,
    candidate_mapping: Mapping[str, Any],
    *,
    transition: str,
    capability_digest: str | None,
    authorization_mapping: Mapping[str, Any],
    capability_mapping: Mapping[str, Any] | None,
    transition_at: str,
) -> None:
    """Revalidate the durable state delta without trusting process-local seals."""

    candidate = _snapshot_from_mapping(candidate_mapping)
    authorization = _authorization_from_mapping(authorization_mapping)
    trusted_transition_at = _parse_timestamp(transition_at, "transition_at")
    if (
        (capability_digest is None) != (capability_mapping is None)
        or (
            capability_mapping is not None
            and _digest(capability_mapping) != capability_digest
        )
    ):
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid",
            "persisted capability body and digest disagree",
        )
    if previous_mapping is None:
        if (
            transition != "initialized"
            or capability_digest is not None
            or candidate.state_sequence != 1
            or candidate.posture is not Card13Posture.AUTHORIZED
            or candidate.active_coordination_epoch.owner is not CoordinationOwner.CAMPAIGN
            or candidate.issued_capability_documents
            or candidate.dispatch_authorization_capability_digest is not None
            or candidate.dispatch_bindings
            or candidate.consumed_capability_digests
            or candidate.provider_fence_generation != 0
            or candidate.pending_posture is not None
            or candidate.pending_fence_reason is not None
            or candidate.pending_coordination_epoch is not None
            or candidate.revoked
            or candidate.operation_id != authorization.scope.operation_id
            or candidate.authorization_digest != authorization.authorization_digest
            or candidate.authorization_expires_at != authorization.expires_at
            or candidate.active_coordination_epoch != authorization.campaign_epoch
            or candidate.allowed_arm_keys != authorization.scope.arm_keys
        ):
            raise Card13LifecycleError(
                "lifecycle_checkpoint_invalid",
                "persisted Card13 initialization delta is invalid",
            )
        return
    previous = _snapshot_from_mapping(previous_mapping)
    if (
        candidate.operation_id != previous.operation_id
        or candidate.authorization_digest != previous.authorization_digest
        or candidate.authorization_expires_at != previous.authorization_expires_at
        or candidate.state_sequence != previous.state_sequence + 1
    ):
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid", "persisted Card13 chain is noncontiguous"
        )

    expected_capability_action: Card13Action | None = None
    exact_capability_arms: tuple[str, ...] | None = None
    require_prior_issuance = True
    if transition.startswith("capability_issued:"):
        if capability_mapping is not None:
            expected_capability_action = Card13Action(capability_mapping["action"])
        require_prior_issuance = False
    elif transition == "shadow_activated":
        expected_capability_action = Card13Action.ACTIVATE_SHADOW
    elif transition == "dispatch_authorized":
        expected_capability_action = Card13Action.DISPATCH_PREREGISTERED_ARMS
        exact_capability_arms = previous.allowed_arm_keys
    elif transition.startswith("provider_fence_pending:"):
        expected_capability_action = {
            "narrow": Card13Action.NARROW,
            "pause": Card13Action.PAUSE,
            "stop": Card13Action.STOP,
            "revoke": Card13Action.REVOKE,
            "failback": Card13Action.FAILBACK,
        }.get(transition.split(":", 1)[1])
    elif transition == "provider_reconcile_authorized":
        expected_capability_action = Card13Action.RECONCILE
    if expected_capability_action is not None:
        if capability_mapping is None:
            raise Card13LifecycleError(
                "lifecycle_checkpoint_invalid",
                "persisted capability transition lacks its body",
            )
        _validate_persisted_capability_contract(
            authorization,
            previous,
            capability_mapping,
            expected_action=expected_capability_action,
            transition_at=trusted_transition_at,
            exact_arms=exact_capability_arms,
            require_prior_issuance=require_prior_issuance,
        )
    elif capability_mapping is not None:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid",
            "persisted transition has an unexpected capability body",
        )

    def consumed() -> tuple[str, ...]:
        if capability_digest is None:
            raise Card13LifecycleError(
                "lifecycle_checkpoint_invalid",
                "persisted capability transition lacks its digest",
            )
        _require_sha256(capability_digest, "capability_digest")
        if capability_digest in previous.consumed_capability_digests:
            raise Card13LifecycleError(
                "capability_replayed", "persisted descendant capability was consumed"
            )
        return tuple(sorted({*previous.consumed_capability_digests, capability_digest}))

    if transition.startswith("capability_issued:"):
        if capability_digest is None:
            expected = previous
        else:
            previous_capabilities = tuple(
                _capability_from_mapping(item)
                for item in previous.issued_capability_documents
            )
            previous_digests = {
                item.capability_digest for item in previous_capabilities
            }
            previous_ids = {item.capability_id for item in previous_capabilities}
            added_documents = [
                item
                for item in candidate.issued_capability_documents
                if _capability_from_mapping(item).capability_digest
                not in previous_digests
            ]
            added = (
                _capability_from_mapping(added_documents[0])
                if len(added_documents) == 1
                else None
            )
            expected = replace(
                previous,
                issued_capability_documents=(
                    (*previous.issued_capability_documents, added_documents[0])
                    if added is not None
                    else previous.issued_capability_documents
                ),
                state_sequence=candidate.state_sequence,
            )
            if (
                added is None
                or len(candidate.issued_capability_documents)
                != len(previous.issued_capability_documents) + 1
                or any(
                    item not in candidate.issued_capability_documents
                    for item in previous.issued_capability_documents
                )
                or capability_digest != added.capability_digest
                or transition != "capability_issued:" + added.capability_digest
                or added.capability_id in previous_ids
            ):
                expected = previous
    elif transition == "shadow_activated":
        expected = replace(
            previous,
            posture=Card13Posture.SHADOW_ACTIVE,
            active_coordination_epoch=authorization.shadow_epoch,
            pending_posture=None,
            pending_fence_reason=None,
            pending_coordination_epoch=None,
            consumed_capability_digests=consumed(),
            state_sequence=candidate.state_sequence,
        )
        if (
            previous.posture not in {Card13Posture.AUTHORIZED, Card13Posture.PAUSED}
            or previous.revoked
        ):
            expected = previous
    elif transition == "dispatch_authorized":
        expected = replace(
            previous,
            dispatch_authorization_capability_digest=capability_digest,
            consumed_capability_digests=consumed(),
            state_sequence=candidate.state_sequence,
        )
        if (
            previous.posture is not Card13Posture.SHADOW_ACTIVE
            or previous.revoked
            or previous.dispatch_authorization_capability_digest is not None
        ):
            expected = previous
    elif transition.startswith("dispatch_bound:"):
        if capability_digest is not None:
            expected = previous
        else:
            added = [
                item
                for item in candidate.dispatch_bindings
                if item not in previous.dispatch_bindings
            ]
            ordered = {
                item.arm_key: item
                for item in (*previous.dispatch_bindings, *added)
            }
            expected = replace(
                previous,
                dispatch_bindings=tuple(
                    ordered[key]
                    for key in previous.allowed_arm_keys
                    if key in ordered
                ),
                state_sequence=candidate.state_sequence,
            )
            if (
                previous.posture is not Card13Posture.SHADOW_ACTIVE
                or previous.revoked
                or previous.dispatch_authorization_capability_digest is None
                or len(added) != 1
                or len(candidate.dispatch_bindings)
                != len(previous.dispatch_bindings) + 1
                or any(
                    item not in candidate.dispatch_bindings
                    for item in previous.dispatch_bindings
                )
                or any(
                    item.arm_key == added[0].arm_key
                    for item in previous.dispatch_bindings
                )
                or transition != _dispatch_binding_transition(added[0].arm_key)
            ):
                expected = previous
    elif transition.startswith("provider_fence_pending:"):
        reason = transition.split(":", 1)[1]
        automatic = reason in {"restart", "recovery", "partial_dispatch"}
        target = {
            "restart": Card13Posture.PAUSED,
            "recovery": Card13Posture.PAUSED,
            "partial_dispatch": Card13Posture.PAUSED,
            "narrow": Card13Posture.PAUSED,
            "pause": Card13Posture.PAUSED,
            "stop": Card13Posture.STOPPED,
            "revoke": Card13Posture.REVOKED,
            "failback": Card13Posture.FAILED_BACK,
        }.get(reason)
        if (
            target is None
            or (automatic != (capability_digest is None))
            or previous.posture in {
                Card13Posture.FAILED_BACK,
                Card13Posture.RECOVERY_BLOCKED,
            }
        ):
            expected = previous
        else:
            expected = replace(
                previous,
                posture=Card13Posture.RECOVERY_BLOCKED,
                allowed_arm_keys=(
                    candidate.allowed_arm_keys
                    if reason == "narrow"
                    else previous.allowed_arm_keys
                ),
                consumed_capability_digests=(
                    previous.consumed_capability_digests
                    if automatic
                    else consumed()
                ),
                provider_fence_generation=previous.provider_fence_generation + 1,
                pending_posture=target,
                pending_fence_reason=reason,
                pending_coordination_epoch=(
                    candidate.pending_coordination_epoch
                    if reason == "failback"
                    else None
                ),
                revoked=(True if reason == "revoke" else previous.revoked),
                reconciliation_authorization_capability_digest=None,
                required_restrictive_alert_bundle_digest=None,
                persisted_restrictive_alert_bundle_digest=None,
                state_sequence=candidate.state_sequence,
            )
            if reason in {"narrow", "pause", "stop", "revoke"}:
                expected = replace(
                    expected,
                    required_restrictive_alert_bundle_digest=(
                        _card13_alert_bundle_digest(
                            _restrictive_alert_bundle(
                                expected,
                                project_id=authorization.scope.project_id,
                            )
                        )
                    ),
                )
            if reason == "narrow" and not set(candidate.allowed_arm_keys).issubset(
                previous.allowed_arm_keys
            ):
                expected = previous
    elif transition.startswith("restrictive_alert_persisted:"):
        digest = transition.split(":", 1)[1]
        expected = replace(
            previous,
            persisted_restrictive_alert_bundle_digest=(
                previous.required_restrictive_alert_bundle_digest
            ),
            state_sequence=candidate.state_sequence,
        )
        if (
            capability_digest is not None
            or previous.posture is not Card13Posture.RECOVERY_BLOCKED
            or previous.required_restrictive_alert_bundle_digest is None
            or previous.persisted_restrictive_alert_bundle_digest is not None
            or digest != previous.required_restrictive_alert_bundle_digest
        ):
            expected = previous
    elif transition == "provider_reconcile_authorized":
        expected = replace(
            previous,
            consumed_capability_digests=consumed(),
            reconciliation_authorization_capability_digest=capability_digest,
            state_sequence=candidate.state_sequence,
        )
        if previous.posture is not Card13Posture.RECOVERY_BLOCKED:
            expected = previous
    elif transition.startswith("provider_reconciled:"):
        target = previous.pending_posture
        expected = replace(
            previous,
            posture=(target if target is not None else previous.posture),
            active_coordination_epoch=(
                previous.pending_coordination_epoch
                if target is Card13Posture.FAILED_BACK
                else previous.active_coordination_epoch
            ),
            pending_posture=None,
            pending_fence_reason=None,
            pending_coordination_epoch=None,
            reconciliation_authorization_capability_digest=None,
            required_restrictive_alert_bundle_digest=None,
            persisted_restrictive_alert_bundle_digest=None,
            state_sequence=candidate.state_sequence,
        )
        if (
            capability_digest is not None
            or previous.posture is not Card13Posture.RECOVERY_BLOCKED
            or target is None
            or transition != "provider_reconciled:" + target.value
            or (
                previous.required_restrictive_alert_bundle_digest is not None
                and previous.persisted_restrictive_alert_bundle_digest
                != previous.required_restrictive_alert_bundle_digest
            )
        ):
            expected = previous
    else:
        expected = previous
    if candidate != expected:
        raise Card13LifecycleError(
            "lifecycle_checkpoint_invalid",
            "persisted Card13 legal transition delta is invalid",
        )


_CARD13_TRANSITION_SEAL = object()
_CARD13_TRANSITION_KEY = os.urandom(32)


def _consumed_with(
    snapshot: Card13LifecycleSnapshot,
    capability: Card13DescendantCapability,
) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                *snapshot.consumed_capability_digests,
                capability.capability_digest,
            }
        )
    )


def _validate_transition_capability(
    authorization: Card13Authorization,
    previous: Card13LifecycleSnapshot,
    capability: Card13DescendantCapability | None,
    *,
    expected_action: Card13Action,
    transition_at: datetime,
    exact_arms: tuple[str, ...] | None = None,
) -> Card13DescendantCapability:
    if type(capability) is not Card13DescendantCapability:
        raise Card13LifecycleError(
            "transition_capability_missing",
            "lifecycle transition lacks its exact descendant capability",
        )
    capability.verify_issued()
    issued_documents = {
        _capability_from_mapping(item).capability_digest: item
        for item in previous.issued_capability_documents
    }
    issued_document = issued_documents.get(capability.capability_digest)
    if issued_document is None or deep_thaw(issued_document) != deep_thaw(
        capability.body_mapping()
    ):
        raise Card13LifecycleError(
            "capability_not_issued",
            "descendant capability is absent from the durable lifecycle chain",
        )
    if (
        capability.parent_authorization_digest != authorization.authorization_digest
        or capability.qualification_plan_digest
        != authorization.scope.qualification_plan_digest
        or capability.action is not expected_action
        or expected_action not in authorization.allowed_actions
    ):
        raise Card13LifecycleError(
            "transition_capability_mismatch",
            "lifecycle transition capability has another parent, plan, or action",
        )
    if (
        capability.issued_at < authorization.issued_at
        or capability.issued_at > transition_at
    ):
        raise Card13LifecycleError(
            "capability_time_invalid",
            "descendant capability predates its parent or postdates the transition",
        )
    if (
        expected_action not in _SAFETY_ACTIONS
        and capability.expires_at > authorization.expires_at
    ):
        raise Card13LifecycleError(
            "capability_outlives_parent",
            "launch authority cannot outlive its parent",
        )
    if capability.capability_digest in previous.consumed_capability_digests:
        raise Card13LifecycleError(
            "capability_replayed", "descendant capability was consumed"
        )
    if transition_at >= capability.expires_at:
        raise Card13LifecycleError(
            "capability_expired", "descendant capability expired"
        )
    if authorization.is_expired(transition_at) and expected_action not in _SAFETY_ACTIONS:
        raise Card13LifecycleError(
            "authorization_expired", "parent authorization expired"
        )
    if expected_action in _SAFETY_ACTIONS:
        if not set(previous.allowed_arm_keys).issubset(capability.arm_keys):
            raise Card13LifecycleError(
                "incomplete_safety_scope",
                "safety capability does not cover the current scope",
            )
    elif not set(capability.arm_keys).issubset(previous.allowed_arm_keys):
        raise Card13LifecycleError(
            "scope_expansion", "capability exceeds current scope"
        )
    if exact_arms is not None and capability.arm_keys != exact_arms:
        raise Card13LifecycleError(
            "incomplete_arm_set", "capability lacks the exact arm set"
        )
    return capability


def _validate_card13_lifecycle_transition(
    *,
    authorization: Card13Authorization,
    previous: Card13LifecycleSnapshot | None,
    candidate: Card13LifecycleSnapshot,
    transition: str,
    capability: Card13DescendantCapability | None,
    transition_at: datetime,
) -> None:
    """Validate the finite Card-13 before/after transition algebra exactly."""

    if type(authorization) is not Card13Authorization:
        raise TypeError("transition authorization must be typed")
    if type(candidate) is not Card13LifecycleSnapshot:
        raise TypeError("transition candidate must be typed")
    transition_at = _require_utc(transition_at, "transition_at")
    _require_id(transition, "transition")
    if (
        candidate.operation_id != authorization.scope.operation_id
        or candidate.authorization_digest != authorization.authorization_digest
        or candidate.authorization_expires_at != authorization.expires_at
        or not set(candidate.allowed_arm_keys).issubset(authorization.scope.arm_keys)
        or any(
            item.arm_key not in authorization.scope.arm_keys
            for item in candidate.dispatch_bindings
        )
    ):
        raise Card13LifecycleError(
            "lifecycle_authorization_mismatch",
            "lifecycle transition is outside its exact Card13 authorization",
        )
    if previous is None:
        if transition != "initialized" or capability is not None:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition", "initial lifecycle transition is invalid"
            )
        expected = Card13LifecycleSnapshot(
            operation_id=authorization.scope.operation_id,
            authorization_digest=authorization.authorization_digest,
            authorization_expires_at=authorization.expires_at,
            posture=Card13Posture.AUTHORIZED,
            active_coordination_epoch=authorization.campaign_epoch,
            allowed_arm_keys=authorization.scope.arm_keys,
            issued_capability_documents=(),
            dispatch_authorization_capability_digest=None,
            dispatch_bindings=(),
            consumed_capability_digests=(),
            provider_fence_generation=0,
            pending_posture=None,
            pending_fence_reason=None,
            pending_coordination_epoch=None,
            revoked=False,
            state_sequence=1,
        )
        if candidate != expected:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition",
                "initial lifecycle snapshot is not the authorized baseline",
            )
        return
    if type(previous) is not Card13LifecycleSnapshot:
        raise TypeError("transition predecessor must be typed")
    if (
        previous.operation_id != candidate.operation_id
        or previous.authorization_digest != candidate.authorization_digest
        or candidate.state_sequence != previous.state_sequence + 1
    ):
        raise Card13LifecycleError(
            "illegal_lifecycle_transition", "lifecycle predecessor is not contiguous"
        )

    if transition.startswith("capability_issued:"):
        if type(capability) is not Card13DescendantCapability:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition",
                "capability issuance lacks its exact descendant",
            )
        if capability.action not in authorization.allowed_actions:
            raise Card13LifecycleError(
                "action_not_authorized",
                "descendant capability action is outside its parent",
            )
        if (
            capability.parent_authorization_digest
            != authorization.authorization_digest
            or capability.qualification_plan_digest
            != authorization.scope.qualification_plan_digest
            or capability.issued_at < authorization.issued_at
            or capability.issued_at > transition_at
            or authorization.is_expired(capability.issued_at)
            or (
                capability.action not in _SAFETY_ACTIONS
                and capability.expires_at > authorization.expires_at
            )
            or not set(capability.arm_keys).issubset(previous.allowed_arm_keys)
        ):
            raise Card13LifecycleError(
                "transition_capability_mismatch",
                "descendant capability issuance exceeds its parent",
            )
        existing = tuple(
            _capability_from_mapping(item)
            for item in previous.issued_capability_documents
        )
        if any(
            item.capability_id == capability.capability_id
            or item.capability_digest == capability.capability_digest
            for item in existing
        ):
            raise Card13LifecycleError(
                "capability_replayed",
                "descendant capability is already durably issued",
            )
        expected = replace(
            previous,
            issued_capability_documents=(
                *previous.issued_capability_documents,
                deep_freeze(deep_thaw(capability.body_mapping())),
            ),
            state_sequence=candidate.state_sequence,
        )
        if transition != "capability_issued:" + capability.capability_digest:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition",
                "capability issuance transition name is stale",
            )
    elif transition == "shadow_activated":
        cap = _validate_transition_capability(
            authorization,
            previous,
            capability,
            expected_action=Card13Action.ACTIVATE_SHADOW,
            transition_at=transition_at,
        )
        if previous.posture not in {
            Card13Posture.AUTHORIZED,
            Card13Posture.PAUSED,
        } or previous.revoked:
            raise Card13LifecycleError(
                "invalid_posture",
                "shadow activation requires an unrevoked authorized or paused posture",
            )
        expected = replace(
            previous,
            posture=Card13Posture.SHADOW_ACTIVE,
            active_coordination_epoch=authorization.shadow_epoch,
            pending_posture=None,
            pending_fence_reason=None,
            pending_coordination_epoch=None,
            consumed_capability_digests=_consumed_with(previous, cap),
            state_sequence=candidate.state_sequence,
        )
    elif transition == "dispatch_authorized":
        cap = _validate_transition_capability(
            authorization,
            previous,
            capability,
            expected_action=Card13Action.DISPATCH_PREREGISTERED_ARMS,
            transition_at=transition_at,
            exact_arms=previous.allowed_arm_keys,
        )
        if previous.posture is not Card13Posture.SHADOW_ACTIVE or previous.revoked:
            raise Card13LifecycleError("launch_fenced", "shadow qualification cannot launch")
        if previous.dispatch_authorization_capability_digest is not None:
            raise Card13LifecycleError(
                "dispatch_already_authorized", "dispatch authority is one-shot"
            )
        expected = replace(
            previous,
            dispatch_authorization_capability_digest=cap.capability_digest,
            consumed_capability_digests=_consumed_with(previous, cap),
            state_sequence=candidate.state_sequence,
        )
    elif transition.startswith("dispatch_bound:"):
        if capability is not None:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition", "dispatch binding consumes no capability"
            )
        added = [item for item in candidate.dispatch_bindings if item not in previous.dispatch_bindings]
        if (
            previous.posture is not Card13Posture.SHADOW_ACTIVE
            or previous.revoked
            or previous.dispatch_authorization_capability_digest is None
            or len(added) != 1
            or len(candidate.dispatch_bindings)
            != len(previous.dispatch_bindings) + 1
            or any(
                item not in candidate.dispatch_bindings
                for item in previous.dispatch_bindings
            )
            or any(
                item.arm_key == added[0].arm_key
                for item in previous.dispatch_bindings
            )
            or transition != _dispatch_binding_transition(added[0].arm_key)
        ):
            raise Card13LifecycleError(
                "illegal_lifecycle_transition", "dispatch binding delta is invalid"
            )
        expected_bindings = {
            item.arm_key: item for item in (*previous.dispatch_bindings, added[0])
        }
        expected = replace(
            previous,
            dispatch_bindings=tuple(
                expected_bindings[key]
                for key in previous.allowed_arm_keys
                if key in expected_bindings
            ),
            state_sequence=candidate.state_sequence,
        )
    elif transition.startswith("provider_fence_pending:"):
        reason = transition.split(":", 1)[1]
        if capability is None:
            if reason not in {"restart", "recovery", "partial_dispatch"}:
                raise Card13LifecycleError(
                    "illegal_lifecycle_transition", "automatic fence reason is invalid"
                )
            consumed = previous.consumed_capability_digests
            target = Card13Posture.PAUSED
            allowed = previous.allowed_arm_keys
            revoked = previous.revoked
            pending_epoch = None
        else:
            action_by_reason = {
                "narrow": Card13Action.NARROW,
                "pause": Card13Action.PAUSE,
                "stop": Card13Action.STOP,
                "revoke": Card13Action.REVOKE,
                "failback": Card13Action.FAILBACK,
            }
            action = action_by_reason.get(reason)
            if action is None:
                raise Card13LifecycleError(
                    "illegal_lifecycle_transition", "capability fence reason is invalid"
                )
            cap = _validate_transition_capability(
                authorization,
                previous,
                capability,
                expected_action=action,
                transition_at=transition_at,
            )
            consumed = _consumed_with(previous, cap)
            target = {
                Card13Action.NARROW: Card13Posture.PAUSED,
                Card13Action.PAUSE: Card13Posture.PAUSED,
                Card13Action.STOP: Card13Posture.STOPPED,
                Card13Action.REVOKE: Card13Posture.REVOKED,
                Card13Action.FAILBACK: Card13Posture.FAILED_BACK,
            }[action]
            allowed = candidate.allowed_arm_keys if action is Card13Action.NARROW else previous.allowed_arm_keys
            if action is Card13Action.NARROW and (
                not set(allowed).issubset(previous.allowed_arm_keys)
                or not set(allowed).issubset(cap.arm_keys)
            ):
                raise Card13LifecycleError(
                    "scope_expansion", "narrow transition exceeds its capability"
                )
            revoked = True if action is Card13Action.REVOKE else previous.revoked
            pending_epoch = (
                candidate.pending_coordination_epoch
                if action is Card13Action.FAILBACK
                else None
            )
        expected = replace(
            previous,
            posture=Card13Posture.RECOVERY_BLOCKED,
            allowed_arm_keys=allowed,
            consumed_capability_digests=consumed,
            provider_fence_generation=previous.provider_fence_generation + 1,
            pending_posture=target,
            pending_fence_reason=reason,
            pending_coordination_epoch=pending_epoch,
            revoked=revoked,
            reconciliation_authorization_capability_digest=None,
            required_restrictive_alert_bundle_digest=None,
            persisted_restrictive_alert_bundle_digest=None,
            state_sequence=candidate.state_sequence,
        )
        if reason in {"narrow", "pause", "stop", "revoke"}:
            expected = replace(
                expected,
                required_restrictive_alert_bundle_digest=(
                    _card13_alert_bundle_digest(
                        _restrictive_alert_bundle(
                            expected,
                            project_id=authorization.scope.project_id,
                        )
                    )
                ),
            )
    elif transition.startswith("restrictive_alert_persisted:"):
        if capability is not None:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition",
                "restrictive alert receipt consumes no capability",
            )
        digest = transition.split(":", 1)[1]
        if (
            previous.posture is not Card13Posture.RECOVERY_BLOCKED
            or previous.required_restrictive_alert_bundle_digest is None
            or previous.persisted_restrictive_alert_bundle_digest is not None
            or digest != previous.required_restrictive_alert_bundle_digest
        ):
            raise Card13LifecycleError(
                "restrictive_alert_receipt_invalid",
                "restrictive alert receipt does not match its durable requirement",
            )
        expected = replace(
            previous,
            persisted_restrictive_alert_bundle_digest=digest,
            state_sequence=candidate.state_sequence,
        )
    elif transition == "provider_reconcile_authorized":
        cap = _validate_transition_capability(
            authorization,
            previous,
            capability,
            expected_action=Card13Action.RECONCILE,
            transition_at=transition_at,
        )
        if previous.posture is not Card13Posture.RECOVERY_BLOCKED:
            raise Card13LifecycleError("not_recovering", "no recovery is active")
        expected = replace(
            previous,
            consumed_capability_digests=_consumed_with(previous, cap),
            reconciliation_authorization_capability_digest=cap.capability_digest,
            state_sequence=candidate.state_sequence,
        )
    elif transition.startswith("provider_reconciled:"):
        if capability is not None or previous.posture is not Card13Posture.RECOVERY_BLOCKED:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition", "provider reconciliation delta is invalid"
            )
        target = previous.pending_posture
        if target is None or transition != "provider_reconciled:" + target.value:
            raise Card13LifecycleError(
                "illegal_lifecycle_transition", "provider reconciliation target is invalid"
            )
        if (
            previous.required_restrictive_alert_bundle_digest is not None
            and previous.persisted_restrictive_alert_bundle_digest
            != previous.required_restrictive_alert_bundle_digest
        ):
            raise Card13LifecycleError(
                "restrictive_alert_missing",
                "provider reconciliation cannot complete before its class-D diagnostic",
            )
        expected = replace(
            previous,
            posture=target,
            active_coordination_epoch=(
                previous.pending_coordination_epoch
                if target is Card13Posture.FAILED_BACK
                else previous.active_coordination_epoch
            ),
            pending_posture=None,
            pending_fence_reason=None,
            pending_coordination_epoch=None,
            reconciliation_authorization_capability_digest=None,
            required_restrictive_alert_bundle_digest=None,
            persisted_restrictive_alert_bundle_digest=None,
            state_sequence=candidate.state_sequence,
        )
    else:
        raise Card13LifecycleError(
            "illegal_lifecycle_transition", "unknown Card13 lifecycle transition"
        )
    if candidate != expected:
        raise Card13LifecycleError(
            "illegal_lifecycle_transition", "Card13 lifecycle delta is not exact"
        )


@dataclass(frozen=True, slots=True)
class Card13LifecycleTransitionSource:
    """Issuer-sealed exact projection for one canonical WorkspaceStore transition."""

    authorization: Card13Authorization
    previous_snapshot: Card13LifecycleSnapshot | None
    snapshot: Card13LifecycleSnapshot
    transition: str
    capability: Card13DescendantCapability | None
    transition_at: datetime
    writer_epoch: int
    control_snapshot: ResearchControlStoreSnapshot
    previous_record_sha256: str | None
    _seal: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _CARD13_TRANSITION_SEAL:
            raise TypeError("Card13 lifecycle transitions require the validating issuer")
        if not isinstance(self.writer_epoch, int) or isinstance(self.writer_epoch, bool) or self.writer_epoch < 1:
            raise ValueError("Card13 transition writer epoch must be positive")
        if type(self.control_snapshot) is not ResearchControlStoreSnapshot:
            raise TypeError("Card13 transition requires a store-issued control snapshot")
        self.control_snapshot.verify_issued()
        if (
            self.control_snapshot.project_id != self.authorization.scope.project_id
            or self.control_snapshot.current_writer_epoch != self.writer_epoch
        ):
            raise Card13LifecycleError(
                "transition_control_mismatch",
                "Card13 transition control snapshot has another project or writer",
            )
        head = next(
            (
                item
                for item in self.control_snapshot.card13_lifecycle_heads
                if item["operation_id"] == self.snapshot.operation_id
            ),
            None,
        )
        if self.previous_snapshot is None:
            if head is not None:
                raise Card13LifecycleError(
                    "transition_control_mismatch",
                    "Card13 initialization already has a control head",
                )
        elif (
            head is None
            or head["authorization_digest"] != self.authorization.authorization_digest
            or head["state_sequence"] != self.previous_snapshot.state_sequence
            or head["snapshot_sha256"] != self.previous_snapshot.digest_sha256
            or head["record_sha256"] != self.previous_record_sha256
        ):
            raise Card13LifecycleError(
                "transition_control_mismatch",
                "Card13 transition is not bound to its exact control head",
            )
        if self.transition == "shadow_activated":
            other_shadow = any(
                item["operation_id"] != self.snapshot.operation_id
                and item["snapshot"].get("active_coordination_epoch", {}).get(
                    "owner"
                )
                == CoordinationOwner.SHADOW_QUALIFICATION.value
                for item in self.control_snapshot.card13_lifecycle_heads
            )
            initial_activation = (
                self.previous_snapshot is not None
                and self.previous_snapshot.posture is Card13Posture.AUTHORIZED
            )
            retained_resume = (
                self.previous_snapshot is not None
                and self.previous_snapshot.posture is Card13Posture.PAUSED
                and self.control_snapshot.effective_coordination_owner
                == "card13_shadow_qualification"
                and self.previous_snapshot.active_coordination_epoch
                == self.authorization.shadow_epoch
            )
            if other_shadow or (
                initial_activation
                and not self.control_snapshot.card13_shadow_activation_quiescent
            ) or (not initial_activation and not retained_resume):
                raise Card13LifecycleError(
                    "coordinator_overlap",
                    "store-issued control does not prove exclusive Card13 coordination",
                )
        if self.previous_record_sha256 is not None:
            _require_sha256(self.previous_record_sha256, "previous_record_sha256")
        if (self.previous_snapshot is None) != (self.previous_record_sha256 is None):
            raise ValueError("Card13 predecessor snapshot and record must agree")
        _validate_card13_lifecycle_transition(
            authorization=self.authorization,
            previous=self.previous_snapshot,
            candidate=self.snapshot,
            transition=self.transition,
            capability=self.capability,
            transition_at=self.transition_at,
        )

    @property
    def record_sha256(self) -> str:
        return _digest(self.to_mapping())

    @property
    def digest_sha256(self) -> str:
        return self.record_sha256

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_lifecycle_transition",
            "operation_id": self.snapshot.operation_id,
            "authorization_digest": self.snapshot.authorization_digest,
            "state_sequence": self.snapshot.state_sequence,
            "transition": self.transition,
            "transition_at": _timestamp(self.transition_at),
            "writer_epoch": self.writer_epoch,
            "control_snapshot_sha256": self.control_snapshot.digest_sha256,
            "expected_project_commit": self.control_snapshot.project_commit,
            "expected_root_digest": self.control_snapshot.root_digest,
            "expected_canonical_authority_digest": (
                self.control_snapshot.canonical_authority_digest
            ),
            "previous_record_sha256": self.previous_record_sha256,
            "previous_snapshot_sha256": (
                self.previous_snapshot.digest_sha256
                if self.previous_snapshot is not None
                else None
            ),
            "capability_digest": (
                self.capability.capability_digest if self.capability is not None else None
            ),
            "capability": (
                deep_thaw(self.capability.body_mapping())
                if self.capability is not None
                else None
            ),
            "snapshot": self.snapshot.to_mapping(),
            "snapshot_sha256": self.snapshot.digest_sha256,
            "canonical_effect": "none",
            "mathematical_effect": "none",
        }

    def verify_issued(self) -> None:
        if type(self) is not Card13LifecycleTransitionSource:
            raise Card13LifecycleError(
                "transition_authority_invalid", "transition subclasses have no authority"
            )
        _validate_card13_lifecycle_transition(
            authorization=self.authorization,
            previous=self.previous_snapshot,
            candidate=self.snapshot,
            transition=self.transition,
            capability=self.capability,
            transition_at=self.transition_at,
        )
        expected = hmac.new(
            _CARD13_TRANSITION_KEY,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).digest()
        if (
            self._seal is not _CARD13_TRANSITION_SEAL
            or self._issuance_tag is None
            or not hmac.compare_digest(self._issuance_tag, expected)
        ):
            raise Card13LifecycleError(
                "transition_authority_invalid",
                "Card13 transition issuance seal is absent or stale",
            )


def _issue_card13_lifecycle_transition(
    *,
    authorization: Card13Authorization,
    previous_snapshot: Card13LifecycleSnapshot | None,
    snapshot: Card13LifecycleSnapshot,
    transition: str,
    capability: Card13DescendantCapability | None,
    transition_at: datetime,
    writer_epoch: int,
    control_snapshot: ResearchControlStoreSnapshot,
    previous_record_sha256: str | None,
) -> Card13LifecycleTransitionSource:
    source = Card13LifecycleTransitionSource(
        authorization=authorization,
        previous_snapshot=previous_snapshot,
        snapshot=snapshot,
        transition=transition,
        capability=capability,
        transition_at=transition_at,
        writer_epoch=writer_epoch,
        control_snapshot=control_snapshot,
        previous_record_sha256=previous_record_sha256,
        _seal=_CARD13_TRANSITION_SEAL,
    )
    object.__setattr__(
        source,
        "_issuance_tag",
        hmac.new(
            _CARD13_TRANSITION_KEY,
            canonical_json_bytes(source.to_mapping()),
            hashlib.sha256,
        ).digest(),
    )
    source.verify_issued()
    return source


class Card13LifecycleWorkspacePort:
    """Card 13 lifecycle persistence through the canonical WorkspaceStore."""

    def __init__(
        self,
        *,
        store: WorkspaceStore,
        lease: WriterLease,
        actor: str,
        operation_id: str,
        authorization_digest: str,
    ) -> None:
        if type(store) is not WorkspaceStore:
            raise TypeError("store must be WorkspaceStore")
        if type(lease) is not WriterLease:
            raise TypeError("lease must be WriterLease")
        self.store = store
        self.lease = lease
        self.actor = _require_id(actor, "actor")
        self.operation_id = _require_id(operation_id, "operation_id")
        self.authorization_digest = _require_sha256(
            authorization_digest, "authorization_digest"
        )
        self.store.verify_writer_lease(self.lease)
        self._initial_control_snapshot = self.store.read_research_control_snapshot()
        self._initial_control_snapshot.verify_issued()

    def _validate_snapshot(self, snapshot: Card13LifecycleSnapshot) -> None:
        if (
            snapshot.operation_id != self.operation_id
            or snapshot.authorization_digest != self.authorization_digest
        ):
            raise Card13LifecycleError(
                "lifecycle_authorization_mismatch",
                "lifecycle snapshot belongs to another operation or authorization",
            )

    def _persist(
        self,
        authorization: Card13Authorization,
        previous_snapshot: Card13LifecycleSnapshot | None,
        snapshot: Card13LifecycleSnapshot,
        *,
        transition: str,
        capability: Card13DescendantCapability | None,
        transition_at: datetime,
        control_snapshot: ResearchControlStoreSnapshot,
        previous_record_sha256: str | None,
    ) -> Card13LifecycleCheckpoint:
        self._validate_snapshot(snapshot)
        source = _issue_card13_lifecycle_transition(
            authorization=authorization,
            previous_snapshot=previous_snapshot,
            snapshot=snapshot,
            transition=transition,
            capability=capability,
            transition_at=transition_at,
            writer_epoch=self.lease.epoch,
            control_snapshot=control_snapshot,
            previous_record_sha256=previous_record_sha256,
        )
        self.store.apply_card13_lifecycle_transition(
            source=source,
            lease=self.lease,
            actor=self.actor,
        )
        return self.load()

    def initialize(
        self,
        authorization: Card13Authorization,
        snapshot: Card13LifecycleSnapshot,
        *,
        now: datetime,
    ) -> Card13LifecycleCheckpoint:
        if snapshot.state_sequence != 1:
            raise ValueError("initial Card13 lifecycle sequence must be one")
        return self._persist(
            authorization,
            None,
            snapshot,
            transition="initialized",
            capability=None,
            transition_at=now,
            control_snapshot=self._initial_control_snapshot,
            previous_record_sha256=None,
        )

    def append(
        self,
        authorization: Card13Authorization,
        previous_snapshot: Card13LifecycleSnapshot,
        snapshot: Card13LifecycleSnapshot,
        *,
        expected_head_sha256: str,
        transition: str,
        capability: Card13DescendantCapability | None,
        now: datetime,
        expected_control_snapshot: ResearchControlStoreSnapshot,
    ) -> Card13LifecycleCheckpoint:
        _require_sha256(expected_head_sha256, "expected_head_sha256")
        expected_control_snapshot.verify_issued()
        current_control = self.store.read_research_control_snapshot()
        current_control.verify_issued()
        expected_head = next(
            (
                item
                for item in expected_control_snapshot.card13_lifecycle_heads
                if item["operation_id"] == self.operation_id
            ),
            None,
        )
        current_head = next(
            (
                item
                for item in current_control.card13_lifecycle_heads
                if item["operation_id"] == self.operation_id
            ),
            None,
        )
        if (
            expected_head is None
            or expected_head["authorization_digest"] != self.authorization_digest
            or expected_head["state_sequence"] != previous_snapshot.state_sequence
            or expected_head["snapshot_sha256"] != previous_snapshot.digest_sha256
            or expected_head["record_sha256"] != expected_head_sha256
        ):
            raise Card13LifecycleError(
                "transition_control_mismatch",
                "caller control snapshot does not bind the exact lifecycle predecessor",
            )
        if (
            current_control.project_id != expected_control_snapshot.project_id
            or current_control.canonical_authority_digest
            != expected_control_snapshot.canonical_authority_digest
            or current_control.current_writer_epoch
            != expected_control_snapshot.current_writer_epoch
            or current_control.source_snapshot.document.get("qualification_binding")
            != expected_control_snapshot.source_snapshot.document.get(
                "qualification_binding"
            )
            or current_control.source_snapshot.document.get("coordination_basis")
            != expected_control_snapshot.source_snapshot.document.get(
                "coordination_basis"
            )
        ):
            raise Card13LifecycleError(
                "transition_control_mismatch",
                "intervening control changed the Card13 qualification authority",
            )
        if current_head is not None and (
            current_head["authorization_digest"] == self.authorization_digest
            and current_head["state_sequence"] == snapshot.state_sequence
            and current_head["snapshot_sha256"] == snapshot.digest_sha256
        ):
            capability_digest = (
                capability.capability_digest if capability is not None else None
            )
            with self.store.snapshot_connection() as connection:
                row = connection.execute(
                    "SELECT transition_kind, previous_record_sha256, capability_digest "
                    "FROM card13_lifecycle_transition WHERE operation_id = ? "
                    "AND state_sequence = ?",
                    (self.operation_id, snapshot.state_sequence),
                ).fetchone()
            if row is not None and (
                str(row["transition_kind"]) == transition
                and row["previous_record_sha256"] == expected_head_sha256
                and row["capability_digest"] == capability_digest
            ):
                return self.load()
        if (
            current_head is None
            or current_head["authorization_digest"] != self.authorization_digest
            or current_head["state_sequence"] != previous_snapshot.state_sequence
            or current_head["snapshot_sha256"] != previous_snapshot.digest_sha256
            or current_head["record_sha256"] != expected_head_sha256
        ):
            raise Card13LifecycleError(
                "transition_control_mismatch",
                "intervening control changed the lifecycle predecessor",
            )
        return self._persist(
            authorization,
            previous_snapshot,
            snapshot,
            transition=transition,
            capability=capability,
            transition_at=now,
            control_snapshot=current_control,
            previous_record_sha256=expected_head_sha256,
        )

    def load(self) -> Card13LifecycleCheckpoint:
        return self.store.read_card13_lifecycle_checkpoint(
            operation_id=self.operation_id,
            authorization_digest=self.authorization_digest,
        )

    def persist_restrictive_alert(
        self,
        authorization: Card13Authorization,
        checkpoint: Card13LifecycleCheckpoint,
    ) -> str:
        source = issue_card13_restrictive_alert_source(
            authorization=authorization,
            checkpoint=checkpoint,
            writer_epoch=self.lease.epoch,
        )
        self.store.persist_card13_lifecycle_alert(
            lease=self.lease,
            source=source,
            actor=self.actor,
        )
        return _card13_alert_bundle_digest(source.bundle)

    def persist_reconciliation_alert(
        self,
        authorization: Card13Authorization,
        checkpoint: Card13LifecycleCheckpoint,
        reconciliation: ProviderReconciliation,
    ) -> Mapping[str, Any]:
        source = issue_card13_reconciliation_alert_source(
            authorization=authorization,
            checkpoint=checkpoint,
            writer_epoch=self.lease.epoch,
            reconciliation=reconciliation,
        )
        self.store.persist_card13_lifecycle_alert(
            lease=self.lease,
            source=source,
            actor=self.actor,
        )
        state = self.current_fence_a2_state(checkpoint.snapshot)
        if state is None:
            raise Card13LifecycleError(
                "reconciliation_alert_missing",
                "persisted A2 alert is absent from canonical operator state",
            )
        return state

    def current_fence_a2_state(
        self,
        snapshot: Card13LifecycleSnapshot,
    ) -> Mapping[str, Any] | None:
        self._validate_snapshot(snapshot)
        alert_id = _card13_alert_id(
            operation_id=snapshot.operation_id,
            fence_generation=snapshot.provider_fence_generation,
            role="integrity_reconciliation",
        )
        hold_id = f"hold:{alert_id}"
        control = self.store.read_operator_control_snapshot()
        control.verify_issued()
        alert = next(
            (item for item in control.alerts if item["alert_id"] == alert_id),
            None,
        )
        hold = next(
            (item for item in control.holds if item["hold_id"] == hold_id),
            None,
        )
        delivery = tuple(
            item
            for item in control.delivery_intents
            if item["alert_id"] == alert_id
        )
        if alert is None and hold is None and not delivery:
            return None
        if (
            alert is None
            or hold is None
            or len(delivery) != 1
            or alert["severity"] != "A2"
            or alert["summary"].get("summary_code")
            != AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED.value
            or hold["alert_id"] != alert_id
            or tuple(hold["exact_scope"]) != tuple(
                item["scope_id"] for item in alert["scopes"]
            )
            or delivery[0]["transport_kind"] != "task_only"
            or delivery[0]["lifecycle"] != "inactive"
        ):
            raise Card13LifecycleError(
                "reconciliation_alert_conflict",
                "current-fence A2 rows are partial or inconsistent",
            )
        closure_digest = alert["summary"].get("closure_digest")
        _require_sha256(closure_digest, "A2 closure_digest")
        return deep_freeze(
            {
                "alert_id": alert_id,
                "hold_id": hold_id,
                "target_scope": list(hold["exact_scope"]),
                "closure_digest": closure_digest,
                "resolved": bool(hold["resolved"]),
                "operator_snapshot_digest": control.digest_sha256,
            }
        )

    def resolve_current_fence_a2(
        self,
        authorization: Card13Authorization,
        checkpoint: Card13LifecycleCheckpoint,
        reconciliation: ProviderReconciliation,
        state: Mapping[str, Any],
    ) -> None:
        source = issue_card13_hold_resolution_source(
            authorization=authorization,
            checkpoint=checkpoint,
            writer_epoch=self.lease.epoch,
            reconciliation=reconciliation,
            alert_id=str(state["alert_id"]),
            hold_id=str(state["hold_id"]),
            target_scope=tuple(state["target_scope"]),
            closure_digest=str(state["closure_digest"]),
        )
        self.store.resolve_card13_lifecycle_a2_hold(
            lease=self.lease,
            source=source,
            actor=self.actor,
        )
        resolved = self.current_fence_a2_state(checkpoint.snapshot)
        if resolved is None or not bool(resolved["resolved"]):
            raise Card13LifecycleError(
                "reconciliation_resolution_missing",
                "A2 resolution is absent from canonical operator state",
            )


class Card13LifecycleController:
    """Restart-durable Card-13 control owner over one checkpoint chain."""

    def __init__(
        self,
        authorization: Card13Authorization,
        *,
        now: datetime,
        checkpoint_store: Card13LifecycleWorkspacePort,
    ) -> None:
        if type(authorization) is not Card13Authorization:
            raise TypeError("authorization must be Card13Authorization")
        if type(checkpoint_store) is not Card13LifecycleWorkspacePort:
            raise TypeError("checkpoint_store must be Card13LifecycleWorkspacePort")
        if authorization.is_expired(now):
            raise Card13LifecycleError("authorization_expired", "Card13 authorization expired")
        self.authorization = authorization
        self._checkpoint_store = checkpoint_store
        initial = Card13LifecycleSnapshot(
            operation_id=authorization.scope.operation_id,
            authorization_digest=authorization.authorization_digest,
            authorization_expires_at=authorization.expires_at,
            posture=Card13Posture.AUTHORIZED,
            active_coordination_epoch=authorization.campaign_epoch,
            allowed_arm_keys=authorization.scope.arm_keys,
            issued_capability_documents=(),
            dispatch_authorization_capability_digest=None,
            dispatch_bindings=(),
            consumed_capability_digests=(),
            provider_fence_generation=0,
            pending_posture=None,
            pending_fence_reason=None,
            pending_coordination_epoch=None,
            revoked=False,
            state_sequence=1,
        )
        checkpoint = checkpoint_store.initialize(authorization, initial, now=now)
        self._snapshot = checkpoint.snapshot
        self._checkpoint_head_sha256 = checkpoint.record_sha256
        self._control_snapshot = checkpoint.control_snapshot

    @classmethod
    def bootstrap(
        cls,
        authorization: Card13Authorization,
        *,
        now: datetime,
        checkpoint_store: Card13LifecycleWorkspacePort,
    ) -> Card13LifecycleController:
        """Initialize the exact empty chain or conservatively restore its head.

        This closes the process-crash gap between disposable-root genesis and
        lifecycle sequence one.  It never claims a writer and never launches.
        """

        try:
            checkpoint_store.load()
        except Card13LifecycleError as exc:
            if exc.code != "lifecycle_checkpoint_missing":
                raise
            return cls(
                authorization,
                now=now,
                checkpoint_store=checkpoint_store,
            )
        return cls.restore(
            authorization,
            now=now,
            checkpoint_store=checkpoint_store,
        )

    @classmethod
    def restore(
        cls,
        authorization: Card13Authorization,
        *,
        now: datetime,
        checkpoint_store: Card13LifecycleWorkspacePort,
    ) -> Card13LifecycleController:
        """Restore without launching and durably fence nonterminal prior posture."""

        if type(authorization) is not Card13Authorization:
            raise TypeError("authorization must be Card13Authorization")
        if type(checkpoint_store) is not Card13LifecycleWorkspacePort:
            raise TypeError("checkpoint_store must be Card13LifecycleWorkspacePort")
        _require_utc(now, "now")
        checkpoint = checkpoint_store.load()
        snapshot = checkpoint.snapshot
        if (
            snapshot.operation_id != authorization.scope.operation_id
            or snapshot.authorization_digest != authorization.authorization_digest
            or snapshot.authorization_expires_at != authorization.expires_at
            or not set(snapshot.allowed_arm_keys).issubset(authorization.scope.arm_keys)
            or any(
                item.arm_key not in authorization.scope.arm_keys
                for item in snapshot.dispatch_bindings
            )
        ):
            raise Card13LifecycleError(
                "lifecycle_authorization_mismatch",
                "checkpoint does not bind the exact Card13 authorization",
            )
        self = cls.__new__(cls)
        self.authorization = authorization
        self._checkpoint_store = checkpoint_store
        self._snapshot = snapshot
        self._checkpoint_head_sha256 = checkpoint.record_sha256
        self._control_snapshot = checkpoint.control_snapshot
        if snapshot.posture not in {
            Card13Posture.RECOVERY_BLOCKED,
            Card13Posture.FAILED_BACK,
        }:
            if snapshot.revoked:
                target = Card13Posture.REVOKED
            elif snapshot.posture in {
                Card13Posture.PAUSED,
                Card13Posture.STOPPED,
                Card13Posture.REVOKED,
            }:
                target = snapshot.posture
            else:
                target = Card13Posture.PAUSED
            self._begin_fence(reason="restart", target=target, now=now)
        return self

    @property
    def snapshot(self) -> Card13LifecycleSnapshot:
        return self._snapshot

    def _commit(
        self,
        candidate: Card13LifecycleSnapshot,
        *,
        transition: str,
        now: datetime,
        capability: Card13DescendantCapability | None = None,
    ) -> None:
        candidate = replace(candidate, state_sequence=self._snapshot.state_sequence + 1)
        checkpoint = self._checkpoint_store.append(
            self.authorization,
            self._snapshot,
            candidate,
            expected_head_sha256=self._checkpoint_head_sha256,
            transition=transition,
            capability=capability,
            now=now,
            expected_control_snapshot=self._control_snapshot,
        )
        self._snapshot = checkpoint.snapshot
        self._checkpoint_head_sha256 = checkpoint.record_sha256
        self._control_snapshot = checkpoint.control_snapshot

    def derive_descendant(
        self,
        *,
        capability_id: str,
        action: Card13Action,
        arm_keys: Sequence[str],
        issued_at: datetime,
        expires_at: datetime,
    ) -> Card13DescendantCapability:
        if action not in self.authorization.allowed_actions:
            raise Card13LifecycleError("action_not_authorized", "action is outside parent scope")
        selected = _arm_keys(arm_keys, "arm_keys")
        if not set(selected).issubset(self._snapshot.allowed_arm_keys):
            raise Card13LifecycleError("scope_expansion", "descendant cannot expand arm scope")
        issued = _require_utc(issued_at, "issued_at")
        expires = _require_utc(expires_at, "expires_at")
        if issued < self.authorization.issued_at:
            raise Card13LifecycleError(
                "capability_predates_parent", "descendant predates its parent"
            )
        if self.authorization.is_expired(issued):
            raise Card13LifecycleError(
                "authorization_expired", "descendants must be front-loaded before expiry"
            )
        if action not in _SAFETY_ACTIONS and expires > self.authorization.expires_at:
            raise Card13LifecycleError(
                "capability_outlives_parent", "launch authority cannot outlive its parent"
            )
        body = {
            "kind": "card13_descendant_capability",
            "capability_id": capability_id,
            "parent_authorization_digest": self.authorization.authorization_digest,
            "action": action.value,
            "qualification_plan_digest": self.authorization.scope.qualification_plan_digest,
            "arm_keys": list(selected),
            "issued_at": _timestamp(issued),
            "expires_at": _timestamp(expires),
            "interactive_approval_required": False,
            "may_expand_parent": False,
        }
        capability = Card13DescendantCapability(
            capability_id=capability_id,
            parent_authorization_digest=self.authorization.authorization_digest,
            action=action,
            qualification_plan_digest=self.authorization.scope.qualification_plan_digest,
            arm_keys=selected,
            issued_at=issued,
            expires_at=expires,
            capability_digest=_digest(body),
        )
        existing = tuple(
            _capability_from_mapping(item)
            for item in self._snapshot.issued_capability_documents
        )
        for item in existing:
            if item.capability_id == capability.capability_id:
                if item.body_mapping() != capability.body_mapping():
                    raise Card13LifecycleError(
                        "capability_id_conflict",
                        "descendant capability ID is already bound to another body",
                    )
                return self._seal_persisted_capability(item)
        self._commit(
            replace(
                self._snapshot,
                issued_capability_documents=(
                    *self._snapshot.issued_capability_documents,
                    deep_freeze(deep_thaw(capability.body_mapping())),
                ),
            ),
            transition="capability_issued:" + capability.capability_digest,
            capability=capability,
            now=issued,
        )
        return self._seal_persisted_capability(capability)

    @staticmethod
    def _seal_persisted_capability(
        capability: Card13DescendantCapability,
    ) -> Card13DescendantCapability:
        object.__setattr__(
            capability,
            "_issuance_tag",
            hmac.new(
                _CARD13_CAPABILITY_KEY,
                canonical_json_bytes(capability.body_mapping()),
                hashlib.sha256,
            ).digest(),
        )
        capability.verify_issued()
        return capability

    def restore_descendant(
        self,
        *,
        capability_digest: str,
    ) -> Card13DescendantCapability:
        """Reissue a process tag only for an exact durably registered child."""

        _require_sha256(capability_digest, "capability_digest")
        for document in self._snapshot.issued_capability_documents:
            capability = _capability_from_mapping(document)
            if capability.capability_digest == capability_digest:
                return self._seal_persisted_capability(capability)
        raise Card13LifecycleError(
            "capability_not_issued",
            "descendant capability is absent from the durable lifecycle chain",
        )

    def _consume(
        self,
        capability: Card13DescendantCapability,
        *,
        expected_action: Card13Action,
        now: datetime,
        exact_arms: Sequence[str] | None = None,
    ) -> tuple[str, ...]:
        current = _require_utc(now, "now")
        _validate_transition_capability(
            self.authorization,
            self._snapshot,
            capability,
            expected_action=expected_action,
            transition_at=current,
            exact_arms=(tuple(exact_arms) if exact_arms is not None else None),
        )
        return _consumed_with(self._snapshot, capability)

    def _reject_consumed_capability(
        self,
        capability: Card13DescendantCapability,
    ) -> None:
        """Reject an exact replay before posture-specific guards obscure it."""

        if type(capability) is not Card13DescendantCapability:
            raise TypeError("capability must be Card13DescendantCapability")
        capability.verify_issued()
        if capability.capability_digest in self._snapshot.consumed_capability_digests:
            raise Card13LifecycleError(
                "capability_replayed", "descendant capability was consumed"
            )

    def activate_shadow(
        self,
        capability: Card13DescendantCapability,
        *,
        now: datetime,
    ) -> None:
        self._reject_consumed_capability(capability)
        self._control_snapshot.verify_issued()
        if self._snapshot.posture not in {Card13Posture.AUTHORIZED, Card13Posture.PAUSED}:
            raise Card13LifecycleError("invalid_posture", "shadow activation is not available")
        if self._snapshot.revoked:
            raise Card13LifecycleError("authorization_revoked", "revoked scope cannot activate")
        if self._snapshot.posture is Card13Posture.AUTHORIZED:
            exclusive = self._control_snapshot.card13_shadow_activation_quiescent
        else:
            exclusive = (
                self._control_snapshot.effective_coordination_owner
                == "card13_shadow_qualification"
                and self._snapshot.active_coordination_epoch
                == self.authorization.shadow_epoch
                and all(
                    item["operation_id"] == self._snapshot.operation_id
                    or item["snapshot"].get("active_coordination_epoch", {}).get(
                        "owner"
                    )
                    != CoordinationOwner.SHADOW_QUALIFICATION.value
                    for item in self._control_snapshot.card13_lifecycle_heads
                )
            )
        if not exclusive:
            raise Card13LifecycleError(
                "coordinator_overlap",
                "the store does not prove exclusive Card13 coordination",
            )
        consumed = self._consume(
            capability, expected_action=Card13Action.ACTIVATE_SHADOW, now=now
        )
        self._commit(
            replace(
                self._snapshot,
                active_coordination_epoch=self.authorization.shadow_epoch,
                posture=Card13Posture.SHADOW_ACTIVE,
                pending_posture=None,
                pending_fence_reason=None,
                pending_coordination_epoch=None,
                consumed_capability_digests=consumed,
            ),
            transition="shadow_activated",
            capability=capability,
            now=now,
        )

    def consume_dispatch_capability(
        self,
        capability: Card13DescendantCapability,
        *,
        qualification_plan_digest: str,
        arm_keys: Sequence[str],
        now: datetime,
    ) -> None:
        self._reject_consumed_capability(capability)
        if self._snapshot.posture is not Card13Posture.SHADOW_ACTIVE or self._snapshot.revoked:
            raise Card13LifecycleError("launch_fenced", "shadow qualification cannot launch")
        if qualification_plan_digest != self.authorization.scope.qualification_plan_digest:
            raise Card13LifecycleError("wrong_plan", "qualification plan is not authorized")
        exact = tuple(arm_keys)
        if exact != self._snapshot.allowed_arm_keys:
            raise Card13LifecycleError("incomplete_arm_set", "dispatch must use all current arms")
        if self._snapshot.dispatch_authorization_capability_digest is not None:
            raise Card13LifecycleError(
                "dispatch_already_authorized", "dispatch authority is one-shot"
            )
        consumed = self._consume(
            capability,
            expected_action=Card13Action.DISPATCH_PREREGISTERED_ARMS,
            now=now,
            exact_arms=exact,
        )
        self._commit(
            replace(
                self._snapshot,
                dispatch_authorization_capability_digest=capability.capability_digest,
                consumed_capability_digests=consumed,
            ),
            transition="dispatch_authorized",
            capability=capability,
            now=now,
        )

    def record_dispatch_binding(
        self,
        binding: Card13DispatchAttemptBinding,
        *,
        now: datetime,
    ) -> None:
        """Persist the exact primary Attempt binding before provider launch."""

        if type(binding) is not Card13DispatchAttemptBinding:
            raise TypeError("binding must be Card13DispatchAttemptBinding")
        current = _require_utc(now, "now")
        snapshot = self._snapshot
        if snapshot.posture is not Card13Posture.SHADOW_ACTIVE or snapshot.revoked:
            raise Card13LifecycleError("launch_fenced", "shadow qualification cannot launch")
        if self.authorization.is_expired(current):
            raise Card13LifecycleError(
                "authorization_expired",
                "expired Card13 authorization cannot bind a provider launch",
            )
        if snapshot.dispatch_authorization_capability_digest is None:
            raise Card13LifecycleError(
                "dispatch_not_authorized", "dispatch capability was not consumed"
            )
        if binding.arm_key not in snapshot.allowed_arm_keys:
            raise Card13LifecycleError("arm_not_authorized", "Attempt arm is not authorized")
        existing = next(
            (item for item in snapshot.dispatch_bindings if item.arm_key == binding.arm_key),
            None,
        )
        if existing is not None:
            if existing != binding:
                raise Card13LifecycleError(
                    "dispatch_binding_conflict", "arm is already bound to another Attempt"
                )
            return
        if any(item.attempt_id == binding.attempt_id for item in snapshot.dispatch_bindings):
            raise Card13LifecycleError(
                "dispatch_binding_conflict", "Attempt is already bound to another arm"
            )
        ordered = {
            item.arm_key: item for item in (*snapshot.dispatch_bindings, binding)
        }
        self._commit(
            replace(
                snapshot,
                dispatch_bindings=tuple(
                    ordered[key] for key in snapshot.allowed_arm_keys if key in ordered
                ),
            ),
            transition=_dispatch_binding_transition(binding.arm_key),
            now=current,
        )

    def _begin_fence(
        self,
        *,
        reason: str,
        target: Card13Posture,
        now: datetime,
        allowed_arm_keys: tuple[str, ...] | None = None,
        revoked: bool | None = None,
        pending_coordination_epoch: SemanticCoordinationEpoch | None = None,
        capability: Card13DescendantCapability | None = None,
        consumed_capability_digests: tuple[str, ...] | None = None,
    ) -> None:
        _require_id(reason, "reason")
        candidate = replace(
            self._snapshot,
            posture=Card13Posture.RECOVERY_BLOCKED,
            allowed_arm_keys=(
                allowed_arm_keys
                if allowed_arm_keys is not None
                else self._snapshot.allowed_arm_keys
            ),
            provider_fence_generation=self._snapshot.provider_fence_generation + 1,
            pending_posture=target,
            pending_fence_reason=reason,
            pending_coordination_epoch=pending_coordination_epoch,
            consumed_capability_digests=(
                consumed_capability_digests
                if consumed_capability_digests is not None
                else self._snapshot.consumed_capability_digests
            ),
            revoked=self._snapshot.revoked if revoked is None else revoked,
            reconciliation_authorization_capability_digest=None,
            required_restrictive_alert_bundle_digest=None,
            persisted_restrictive_alert_bundle_digest=None,
        )
        if reason in {"narrow", "pause", "stop", "revoke"}:
            candidate = replace(
                candidate,
                required_restrictive_alert_bundle_digest=(
                    _card13_alert_bundle_digest(
                        _restrictive_alert_bundle(
                            candidate,
                            project_id=self.authorization.scope.project_id,
                        )
                    )
                ),
            )
        self._commit(
            candidate,
            transition="provider_fence_pending:" + reason,
            capability=capability,
            now=now,
        )

    def _execute_pending_fence(
        self,
        provider: ProviderReconciliationPort,
        *,
        now: datetime,
    ) -> bool:
        snapshot = self._snapshot
        if (
            snapshot.posture is not Card13Posture.RECOVERY_BLOCKED
            or snapshot.pending_posture is None
            or snapshot.pending_fence_reason is None
            or snapshot.provider_fence_generation < 1
        ):
            raise Card13LifecycleError(
                "recovery_checkpoint_missing", "no durable pending provider fence exists"
            )
        if snapshot.required_restrictive_alert_bundle_digest is not None:
            if snapshot.persisted_restrictive_alert_bundle_digest is None:
                digest = self._checkpoint_store.persist_restrictive_alert(
                    self.authorization,
                    Card13LifecycleCheckpoint(
                        snapshot=self._snapshot,
                        record_sha256=self._checkpoint_head_sha256,
                        control_snapshot=self._control_snapshot,
                    ),
                )
                if digest != snapshot.required_restrictive_alert_bundle_digest:
                    raise Card13LifecycleError(
                        "restrictive_alert_conflict",
                        "persisted class-D diagnostic differs from its requirement",
                    )
                self._commit(
                    replace(
                        self._snapshot,
                        persisted_restrictive_alert_bundle_digest=digest,
                    ),
                    transition="restrictive_alert_persisted:" + digest,
                    now=now,
                )
                snapshot = self._snapshot
            if (
                snapshot.persisted_restrictive_alert_bundle_digest
                != snapshot.required_restrictive_alert_bundle_digest
            ):
                raise Card13LifecycleError(
                    "restrictive_alert_missing",
                    "provider effect is blocked until the class-D diagnostic is durable",
                )
        existing_a2 = self._checkpoint_store.current_fence_a2_state(snapshot)
        if existing_a2 is not None and bool(existing_a2["resolved"]):
            # The canonical hold-resolution row is the durable receipt that an
            # explicitly authorized clear reconciliation was already accepted.
            # A crash after that row committed must finish the lifecycle state
            # transition without issuing the provider effect a second time.
            return self._finalize_pending_fence(now=now)
        if (
            existing_a2 is not None
            and not bool(existing_a2["resolved"])
            and snapshot.reconciliation_authorization_capability_digest is None
        ):
            raise Card13LifecycleError(
                "explicit_reconcile_required",
                "an open current-fence A2 requires explicit reconcile authority",
            )

        def persist_uncertainty(code: str) -> None:
            if self._checkpoint_store.current_fence_a2_state(self._snapshot) is None:
                self._checkpoint_store.persist_reconciliation_alert(
                    self.authorization,
                    Card13LifecycleCheckpoint(
                        snapshot=self._snapshot,
                        record_sha256=self._checkpoint_head_sha256,
                        control_snapshot=self._control_snapshot,
                    ),
                    _conservative_provider_reconciliation(
                        self._snapshot,
                        uncertainty_code=code,
                    ),
                )

        try:
            fence = provider.fence(
                operation_id=self.authorization.scope.operation_id,
                fence_generation=snapshot.provider_fence_generation,
                reason=snapshot.pending_fence_reason,
            )
        except Exception as exc:
            persist_uncertainty("provider_fence_exception")
            raise Card13LifecycleError(
                "provider_fence_failed", "provider fence raised an opaque failure"
            ) from exc
        if (
            type(fence) is not ProviderFenceReceipt
            or fence.operation_id != self.authorization.scope.operation_id
            or fence.fence_generation != snapshot.provider_fence_generation
            or not fence.accepted
            or not fence.provider_dispatch_blocked
        ):
            persist_uncertainty("provider_fence_invalid")
            raise Card13LifecycleError(
                "provider_fence_failed", "provider fence is not binding"
            )
        try:
            reconciliation = provider.reconcile(
                operation_id=self.authorization.scope.operation_id,
                fence_generation=snapshot.provider_fence_generation,
            )
        except Exception as exc:
            persist_uncertainty("provider_reconcile_exception")
            raise Card13LifecycleError(
                "provider_reconciliation_failed",
                "provider reconciliation raised an opaque failure",
            ) from exc
        try:
            if type(reconciliation) is not ProviderReconciliation:
                raise Card13LifecycleError(
                    "provider_reconciliation_mismatch",
                    "provider reconciliation type is invalid",
                )
            _validate_reconciliation_bindings(
                snapshot,
                reconciliation,
                authorization=self.authorization,
            )
        except (Card13LifecycleError, TypeError, ValueError) as exc:
            persist_uncertainty("provider_reconcile_invalid")
            raise Card13LifecycleError(
                "provider_reconciliation_mismatch",
                "provider reconciliation is invalid or stale",
            ) from exc
        if not reconciliation.clear:
            state = self._checkpoint_store.current_fence_a2_state(self._snapshot)
            if state is None:
                self._checkpoint_store.persist_reconciliation_alert(
                    self.authorization,
                    Card13LifecycleCheckpoint(
                        snapshot=self._snapshot,
                        record_sha256=self._checkpoint_head_sha256,
                        control_snapshot=self._control_snapshot,
                    ),
                    reconciliation,
                )
            elif bool(state["resolved"]):
                raise Card13LifecycleError(
                    "provider_reconciliation_regressed",
                    "a resolved current-fence A2 cannot be reopened",
                )
            else:
                current_scope = set(state["target_scope"])
                repeated_scope = set(
                    _reconciliation_alert_bundle(
                        self._snapshot,
                        reconciliation,
                        project_id=self.authorization.scope.project_id,
                    ).hold.scope
                )
                if not repeated_scope.issubset(current_scope):
                    raise Card13LifecycleError(
                        "provider_reconciliation_scope_changed",
                        "repeated non-clear reconciliation cannot escape its durable A2 scope",
                    )
            return False
        state = self._checkpoint_store.current_fence_a2_state(self._snapshot)
        if state is not None and not bool(state["resolved"]):
            if self._snapshot.reconciliation_authorization_capability_digest is None:
                raise Card13LifecycleError(
                    "explicit_reconcile_required",
                    "current-fence A2 resolution requires explicit reconcile authority",
                )
            self._checkpoint_store.resolve_current_fence_a2(
                self.authorization,
                Card13LifecycleCheckpoint(
                    snapshot=self._snapshot,
                    record_sha256=self._checkpoint_head_sha256,
                    control_snapshot=self._control_snapshot,
                ),
                reconciliation,
                state,
            )
        return self._finalize_pending_fence(now=now)

    def _finalize_pending_fence(self, *, now: datetime) -> bool:
        snapshot = self._snapshot
        target = snapshot.pending_posture
        if (
            snapshot.posture is not Card13Posture.RECOVERY_BLOCKED
            or target is None
            or snapshot.pending_fence_reason is None
        ):
            raise Card13LifecycleError(
                "recovery_checkpoint_missing",
                "no durable pending provider fence exists",
            )
        self._commit(
            replace(
                snapshot,
                posture=target,
                active_coordination_epoch=(
                    snapshot.pending_coordination_epoch
                    if target is Card13Posture.FAILED_BACK
                    else snapshot.active_coordination_epoch
                ),
                pending_posture=None,
                pending_fence_reason=None,
                pending_coordination_epoch=None,
                reconciliation_authorization_capability_digest=None,
                required_restrictive_alert_bundle_digest=None,
                persisted_restrictive_alert_bundle_digest=None,
            ),
            transition="provider_reconciled:" + target.value,
            now=now,
        )
        return True

    def narrow(
        self,
        capability: Card13DescendantCapability,
        *,
        remaining_arm_keys: Sequence[str],
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        remaining = _arm_keys(remaining_arm_keys, "remaining_arm_keys")
        if not set(remaining).issubset(self._snapshot.allowed_arm_keys):
            raise Card13LifecycleError("scope_expansion", "narrow cannot add arms")
        if not set(remaining).issubset(capability.arm_keys):
            raise Card13LifecycleError(
                "narrow_scope_mismatch", "narrow target exceeds its descendant capability"
            )
        consumed = self._consume(
            capability, expected_action=Card13Action.NARROW, now=now
        )
        self._begin_fence(
            reason="narrow",
            target=Card13Posture.PAUSED,
            allowed_arm_keys=remaining,
            capability=capability,
            consumed_capability_digests=consumed,
            now=now,
        )
        return self._execute_pending_fence(provider, now=now)

    def pause(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        consumed = self._consume(
            capability, expected_action=Card13Action.PAUSE, now=now
        )
        self._begin_fence(
            reason="pause",
            target=Card13Posture.PAUSED,
            capability=capability,
            consumed_capability_digests=consumed,
            now=now,
        )
        return self._execute_pending_fence(provider, now=now)

    def stop(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        consumed = self._consume(
            capability, expected_action=Card13Action.STOP, now=now
        )
        self._begin_fence(
            reason="stop",
            target=Card13Posture.STOPPED,
            capability=capability,
            consumed_capability_digests=consumed,
            now=now,
        )
        return self._execute_pending_fence(provider, now=now)

    def revoke(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        consumed = self._consume(
            capability, expected_action=Card13Action.REVOKE, now=now
        )
        self._begin_fence(
            reason="revoke",
            target=Card13Posture.REVOKED,
            revoked=True,
            capability=capability,
            consumed_capability_digests=consumed,
            now=now,
        )
        return self._execute_pending_fence(provider, now=now)

    def enter_zero_launch_recovery(
        self,
        *,
        now: datetime,
        reason: str = "recovery",
    ) -> None:
        if self._snapshot.posture is Card13Posture.FAILED_BACK:
            raise Card13LifecycleError("already_failed_back", "Campaign already owns a new epoch")
        if self._snapshot.posture is Card13Posture.RECOVERY_BLOCKED:
            return
        self._begin_fence(reason=reason, target=Card13Posture.PAUSED, now=now)

    def resume_pending_fence(
        self,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        """Resume only the idempotent safety effect named by durable pending state."""

        return self._execute_pending_fence(provider, now=now)

    def abort_dispatch(
        self,
        *,
        provider: ProviderReconciliationPort,
        reason: str,
        now: datetime,
    ) -> bool:
        """Durably block launch before fencing every bound provider Attempt."""

        self.enter_zero_launch_recovery(now=now, reason=reason)
        return self._execute_pending_fence(provider, now=now)

    def reconcile_recovery(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        if self._snapshot.posture is not Card13Posture.RECOVERY_BLOCKED:
            raise Card13LifecycleError("not_recovering", "no zero-launch recovery is active")
        consumed = self._consume(
            capability, expected_action=Card13Action.RECONCILE, now=now
        )
        self._commit(
            replace(
                self._snapshot,
                consumed_capability_digests=consumed,
                reconciliation_authorization_capability_digest=(
                    capability.capability_digest
                ),
            ),
            transition="provider_reconcile_authorized",
            capability=capability,
            now=now,
        )
        return self._execute_pending_fence(provider, now=now)

    def failback(
        self,
        capability: Card13DescendantCapability,
        *,
        new_campaign_epoch_id: str,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        if self._snapshot.posture is Card13Posture.RECOVERY_BLOCKED:
            raise Card13LifecycleError(
                "recovery_pending", "reconcile recovery before explicit failback"
            )
        _require_id(new_campaign_epoch_id, "new_campaign_epoch_id")
        if new_campaign_epoch_id in {
            self.authorization.campaign_epoch.epoch_id,
            self.authorization.shadow_epoch.epoch_id,
        }:
            raise Card13LifecycleError("stale_failback_epoch", "failback requires a new epoch")
        consumed = self._consume(
            capability, expected_action=Card13Action.FAILBACK, now=now
        )
        predecessor = self._snapshot.active_coordination_epoch
        new_epoch = SemanticCoordinationEpoch(
            epoch_id=new_campaign_epoch_id,
            sequence=predecessor.sequence + 1,
            owner=CoordinationOwner.CAMPAIGN,
            dispatch_scope=CoordinationDispatchScope.CAMPAIGN_INCUMBENT,
            predecessor_epoch_id=predecessor.epoch_id,
        )
        self._begin_fence(
            reason="failback",
            target=Card13Posture.FAILED_BACK,
            pending_coordination_epoch=new_epoch,
            capability=capability,
            consumed_capability_digests=consumed,
            now=now,
        )
        return self._execute_pending_fence(provider, now=now)

    def _ensure_not_failed_back(self) -> None:
        if self._snapshot.posture is Card13Posture.FAILED_BACK:
            raise Card13LifecycleError(
                "already_failed_back", "Card13 no longer owns coordination"
            )
