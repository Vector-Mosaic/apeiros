"""Pure Card-13 authorization and shadow-qualification lifecycle semantics.

Persistence and provider execution belong to their existing owners.  This
module defines the exact front-loaded authorization, restrictive descendants,
semantic coordination epochs, provider reconciliation boundary, and explicit
Campaign failback that those owners must preserve.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Protocol, Sequence

from .json_support import canonical_json_bytes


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
        _require_id(self.provider_profile, "provider_profile")
        object.__setattr__(self, "arm_keys", _arm_keys(self.arm_keys, "arm_keys"))

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "project_id": self.project_id,
            "operation_id": self.operation_id,
            "source_commit": self.source_commit,
            "configuration_digest": self.configuration_digest,
            "qualification_plan_digest": self.qualification_plan_digest,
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


class AttemptLifecycle(str, Enum):
    PLANNED = "planned"
    LEASED = "leased"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"

    @property
    def terminal(self) -> bool:
        return self in {self.SUCCEEDED, self.FAILED, self.CANCELLED}


@dataclass(frozen=True, slots=True)
class AttemptObservation:
    attempt_id: str
    arm_key: str
    lifecycle: AttemptLifecycle
    unknown_effect: bool = False

    def __post_init__(self) -> None:
        _require_id(self.attempt_id, "attempt_id")
        _arm_keys((self.arm_key,), "arm_key")
        if not isinstance(self.lifecycle, AttemptLifecycle):
            raise TypeError("attempt lifecycle must be typed")
        if self.lifecycle is AttemptLifecycle.UNKNOWN and not self.unknown_effect:
            raise ValueError("unknown lifecycle must preserve unknown effect")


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

    def __post_init__(self) -> None:
        _require_id(self.operation_id, "operation_id")
        if self.fence_generation < 1:
            raise ValueError("reconciliation fence generation must be positive")
        if any(type(item) is not AttemptObservation for item in self.attempts):
            raise TypeError("reconciliation attempts must be typed")
        if len({item.attempt_id for item in self.attempts}) != len(self.attempts):
            raise ValueError("reconciliation attempt IDs must be unique")

    @property
    def clear(self) -> bool:
        return all(item.lifecycle.terminal and not item.unknown_effect for item in self.attempts)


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
class Card13LifecycleSnapshot:
    operation_id: str
    posture: Card13Posture
    active_coordination_epoch: SemanticCoordinationEpoch
    allowed_arm_keys: tuple[str, ...]
    dispatched_arm_keys: tuple[str, ...]
    provider_fence_generation: int
    pending_posture: Card13Posture | None
    revoked: bool
    launch_allowed: bool
    database_writer_epoch: None = None


class Card13LifecycleController:
    """In-memory pure controller; persistence adapters store its snapshot."""

    def __init__(self, authorization: Card13Authorization, *, now: datetime) -> None:
        if type(authorization) is not Card13Authorization:
            raise TypeError("authorization must be Card13Authorization")
        if authorization.is_expired(now):
            raise Card13LifecycleError("authorization_expired", "Card13 authorization expired")
        self.authorization = authorization
        self._posture = Card13Posture.AUTHORIZED
        self._active_epoch = authorization.campaign_epoch
        self._allowed_arm_keys = authorization.scope.arm_keys
        self._dispatched_arm_keys: tuple[str, ...] = ()
        self._fence_generation = 0
        self._pending_posture: Card13Posture | None = None
        self._revoked = False
        self._consumed_capabilities: set[str] = set()

    @property
    def snapshot(self) -> Card13LifecycleSnapshot:
        launch_allowed = (
            self._posture is Card13Posture.SHADOW_ACTIVE and not self._revoked
        )
        return Card13LifecycleSnapshot(
            operation_id=self.authorization.scope.operation_id,
            posture=self._posture,
            active_coordination_epoch=self._active_epoch,
            allowed_arm_keys=self._allowed_arm_keys,
            dispatched_arm_keys=self._dispatched_arm_keys,
            provider_fence_generation=self._fence_generation,
            pending_posture=self._pending_posture,
            revoked=self._revoked,
            launch_allowed=launch_allowed,
        )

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
        if not set(selected).issubset(self._allowed_arm_keys):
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
        return Card13DescendantCapability(
            capability_id=capability_id,
            parent_authorization_digest=self.authorization.authorization_digest,
            action=action,
            qualification_plan_digest=self.authorization.scope.qualification_plan_digest,
            arm_keys=selected,
            issued_at=issued,
            expires_at=expires,
            capability_digest=_digest(body),
        )

    def _consume(
        self,
        capability: Card13DescendantCapability,
        *,
        expected_action: Card13Action,
        now: datetime,
        exact_arms: Sequence[str] | None = None,
    ) -> None:
        if type(capability) is not Card13DescendantCapability:
            raise TypeError("capability must be Card13DescendantCapability")
        if capability.parent_authorization_digest != self.authorization.authorization_digest:
            raise Card13LifecycleError("wrong_parent", "capability has another parent")
        if capability.action is not expected_action:
            raise Card13LifecycleError("wrong_action", "capability action is not valid here")
        if capability.qualification_plan_digest != self.authorization.scope.qualification_plan_digest:
            raise Card13LifecycleError("wrong_plan", "capability has another qualification plan")
        if expected_action in _SAFETY_ACTIONS:
            if not set(self._allowed_arm_keys).issubset(capability.arm_keys):
                raise Card13LifecycleError(
                    "incomplete_safety_scope",
                    "safety capability does not cover the current scope",
                )
        elif not set(capability.arm_keys).issubset(self._allowed_arm_keys):
            raise Card13LifecycleError("scope_expansion", "capability exceeds current scope")
        if exact_arms is not None and tuple(capability.arm_keys) != tuple(exact_arms):
            raise Card13LifecycleError("incomplete_arm_set", "capability lacks the exact arm set")
        current = _require_utc(now, "now")
        if current >= capability.expires_at:
            raise Card13LifecycleError("capability_expired", "descendant capability expired")
        if self.authorization.is_expired(current) and expected_action not in _SAFETY_ACTIONS:
            raise Card13LifecycleError("authorization_expired", "parent authorization expired")
        if capability.capability_digest in self._consumed_capabilities:
            raise Card13LifecycleError("capability_replayed", "descendant capability was consumed")
        self._consumed_capabilities.add(capability.capability_digest)

    def activate_shadow(
        self,
        capability: Card13DescendantCapability,
        *,
        campaign_quiescent: bool,
        now: datetime,
    ) -> None:
        if not campaign_quiescent:
            raise Card13LifecycleError("coordinator_overlap", "Campaign is not quiescent")
        if self._posture not in {Card13Posture.AUTHORIZED, Card13Posture.PAUSED}:
            raise Card13LifecycleError("invalid_posture", "shadow activation is not available")
        if self._revoked:
            raise Card13LifecycleError("authorization_revoked", "revoked scope cannot activate")
        self._consume(capability, expected_action=Card13Action.ACTIVATE_SHADOW, now=now)
        self._active_epoch = self.authorization.shadow_epoch
        self._posture = Card13Posture.SHADOW_ACTIVE
        self._pending_posture = None

    def consume_dispatch_capability(
        self,
        capability: Card13DescendantCapability,
        *,
        qualification_plan_digest: str,
        arm_keys: Sequence[str],
        now: datetime,
    ) -> None:
        if self._posture is not Card13Posture.SHADOW_ACTIVE or self._revoked:
            raise Card13LifecycleError("launch_fenced", "shadow qualification cannot launch")
        if qualification_plan_digest != self.authorization.scope.qualification_plan_digest:
            raise Card13LifecycleError("wrong_plan", "qualification plan is not authorized")
        exact = tuple(arm_keys)
        if exact != self._allowed_arm_keys:
            raise Card13LifecycleError("incomplete_arm_set", "dispatch must use all current arms")
        self._consume(
            capability,
            expected_action=Card13Action.DISPATCH_PREREGISTERED_ARMS,
            now=now,
            exact_arms=exact,
        )
        self._dispatched_arm_keys = exact

    def _fence_and_reconcile(
        self,
        provider: ProviderReconciliationPort,
        *,
        reason: str,
        target: Card13Posture,
    ) -> bool:
        self._posture = Card13Posture.RECOVERY_BLOCKED
        self._pending_posture = target
        self._fence_generation += 1
        try:
            fence = provider.fence(
                operation_id=self.authorization.scope.operation_id,
                fence_generation=self._fence_generation,
                reason=reason,
            )
            if (
                type(fence) is not ProviderFenceReceipt
                or fence.operation_id != self.authorization.scope.operation_id
                or fence.fence_generation != self._fence_generation
                or not fence.accepted
                or not fence.provider_dispatch_blocked
            ):
                raise Card13LifecycleError("provider_fence_failed", "provider fence is not binding")
            reconciliation = provider.reconcile(
                operation_id=self.authorization.scope.operation_id,
                fence_generation=self._fence_generation,
            )
            if (
                type(reconciliation) is not ProviderReconciliation
                or reconciliation.operation_id != self.authorization.scope.operation_id
                or reconciliation.fence_generation != self._fence_generation
            ):
                raise Card13LifecycleError(
                    "provider_reconciliation_mismatch", "provider reconciliation is stale"
                )
            if any(
                item.arm_key not in self.authorization.scope.arm_keys
                for item in reconciliation.attempts
            ):
                raise Card13LifecycleError(
                    "provider_reconciliation_scope",
                    "provider reconciliation contains another operation scope",
                )
        except Exception:
            self._posture = Card13Posture.RECOVERY_BLOCKED
            raise
        if not reconciliation.clear:
            return False
        self._posture = target
        self._pending_posture = None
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
        if not set(remaining).issubset(self._allowed_arm_keys):
            raise Card13LifecycleError("scope_expansion", "narrow cannot add arms")
        if not set(remaining).issubset(capability.arm_keys):
            raise Card13LifecycleError(
                "narrow_scope_mismatch", "narrow target exceeds its descendant capability"
            )
        self._consume(capability, expected_action=Card13Action.NARROW, now=now)
        self._allowed_arm_keys = remaining
        return self._fence_and_reconcile(
            provider, reason="narrow", target=Card13Posture.PAUSED
        )

    def pause(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        self._consume(capability, expected_action=Card13Action.PAUSE, now=now)
        return self._fence_and_reconcile(provider, reason="pause", target=Card13Posture.PAUSED)

    def stop(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        self._consume(capability, expected_action=Card13Action.STOP, now=now)
        return self._fence_and_reconcile(provider, reason="stop", target=Card13Posture.STOPPED)

    def revoke(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        self._consume(capability, expected_action=Card13Action.REVOKE, now=now)
        self._revoked = True
        return self._fence_and_reconcile(
            provider, reason="revoke", target=Card13Posture.REVOKED
        )

    def enter_zero_launch_recovery(self) -> None:
        if self._posture is Card13Posture.FAILED_BACK:
            raise Card13LifecycleError("already_failed_back", "Campaign already owns a new epoch")
        self._posture = Card13Posture.RECOVERY_BLOCKED
        self._pending_posture = Card13Posture.PAUSED

    def reconcile_recovery(
        self,
        capability: Card13DescendantCapability,
        *,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        if self._posture is not Card13Posture.RECOVERY_BLOCKED:
            raise Card13LifecycleError("not_recovering", "no zero-launch recovery is active")
        self._consume(capability, expected_action=Card13Action.RECONCILE, now=now)
        target = self._pending_posture or Card13Posture.PAUSED
        return self._fence_and_reconcile(provider, reason="recovery", target=target)

    def failback(
        self,
        capability: Card13DescendantCapability,
        *,
        new_campaign_epoch_id: str,
        provider: ProviderReconciliationPort,
        now: datetime,
    ) -> bool:
        self._ensure_not_failed_back()
        _require_id(new_campaign_epoch_id, "new_campaign_epoch_id")
        if new_campaign_epoch_id in {
            self.authorization.campaign_epoch.epoch_id,
            self.authorization.shadow_epoch.epoch_id,
        }:
            raise Card13LifecycleError("stale_failback_epoch", "failback requires a new epoch")
        self._consume(capability, expected_action=Card13Action.FAILBACK, now=now)
        if not self._fence_and_reconcile(
            provider, reason="failback", target=Card13Posture.PAUSED
        ):
            return False
        predecessor = self._active_epoch
        self._active_epoch = SemanticCoordinationEpoch(
            epoch_id=new_campaign_epoch_id,
            sequence=predecessor.sequence + 1,
            owner=CoordinationOwner.CAMPAIGN,
            dispatch_scope=CoordinationDispatchScope.CAMPAIGN_INCUMBENT,
            predecessor_epoch_id=predecessor.epoch_id,
        )
        self._posture = Card13Posture.FAILED_BACK
        self._pending_posture = None
        return True

    def _ensure_not_failed_back(self) -> None:
        if self._posture is Card13Posture.FAILED_BACK:
            raise Card13LifecycleError(
                "already_failed_back", "Card13 no longer owns coordination"
            )
