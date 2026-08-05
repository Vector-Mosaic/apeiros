"""Closed, proof-neutral controls for the inactive research workspace.

This module is deliberately a *pre-writer* evaluator.  It has no persistence,
notification transport, provider adapter, admission authority, or mathematical
transition.  An accepted result means only that a typed request is eligible to
be presented to the separately owned workspace writer.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from .json_support import canonical_json_bytes
from .mission_model import restrictive_subset_failure
from .research_model import deep_freeze, deep_thaw


_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,159}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMAND_VALIDATION_ISSUER_TOKEN = object()
_COMMAND_VALIDATION_ISSUER_SECRET = os.urandom(32)
_ALERT_BUNDLE_ISSUER_TOKEN = object()
_ALERT_BUNDLE_ISSUER_SECRET = os.urandom(32)


def _id(value: str, label: str) -> None:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a stable typed identifier")


def _digest(value: str, label: str) -> None:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")


class CommandClass(str, Enum):
    READ = "read"
    RESTRICTIVE = "restrictive"
    EXPANSIVE = "expansive"


class CommandKind(str, Enum):
    """Closed vocabulary; proof, admission, publication, and dispatch are absent."""

    READ_NOW = "read_now"
    READ_ATTENTION = "read_attention"
    READ_DIGEST = "read_digest"
    READ_CLOSEOUT = "read_closeout"
    READ_DRILLDOWN = "read_drilldown"
    ACKNOWLEDGE_ALERT = "acknowledge_alert"
    HANDOFF_ALERT = "handoff_alert"
    PAUSE_AFTER_CHECKPOINT = "pause_after_checkpoint"
    DRAIN_THEN_PAUSE = "drain_then_pause"
    STOP_NOW = "stop_now"
    NARROW_SCOPE = "narrow_scope"
    RESOLVE_A1_HOLD = "resolve_a1_hold"
    RESOLVE_A2_HOLD = "resolve_a2_hold"
    RESOLVE_B_HOLD = "resolve_b_hold"
    RESUME = "resume"
    SELECT_B_OPTION = "select_b_option"
    REVISE_AUTHORIZATION = "revise_authorization"
    CLOSEOUT = "closeout"

    @property
    def mutates_workspace(self) -> bool:
        return not self.value.startswith("read_")

    @property
    def command_class(self) -> CommandClass:
        if self.value.startswith("read_") or self is self.ACKNOWLEDGE_ALERT:
            # Acknowledgement is a writer mutation, but never an expansion of
            # authority and never a hold release.
            return CommandClass.READ
        if self in {
            self.PAUSE_AFTER_CHECKPOINT,
            self.DRAIN_THEN_PAUSE,
            self.STOP_NOW,
            self.NARROW_SCOPE,
        }:
            return CommandClass.RESTRICTIVE
        return CommandClass.EXPANSIVE

    @property
    def resolves_hold_class(self) -> "AlertClass | None":
        return {
            self.RESOLVE_A1_HOLD: AlertClass.A1,
            self.RESOLVE_A2_HOLD: AlertClass.A2,
            self.RESOLVE_B_HOLD: AlertClass.B,
        }.get(self)


_FORBIDDEN_SEMANTICS = frozenset(
    {
        "admit",
        "admission",
        "canonicaleffect",
        "disprove",
        "dispatchmission",
        "launchprovider",
        "mathematicaleffect",
        "promote",
        "promotion",
        "proof",
        "prove",
        "proved",
        "publicrelease",
        "publication",
        "publish",
        "refute",
        "refutation",
        "rhstatus",
    }
)


def _normalized_words(value: str) -> tuple[str, ...]:
    separated = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    words = tuple(part.casefold() for part in re.findall(r"[A-Za-z0-9]+", separated))
    return words + (("".join(words),) if words else ())


def _has_forbidden_semantics(value: str) -> bool:
    words = _normalized_words(value)
    compact = words[-1] if words else ""
    return bool(_FORBIDDEN_SEMANTICS.intersection(words)) or any(
        term in compact for term in _FORBIDDEN_SEMANTICS
    )


def _reject_forbidden_semantics(value: Any, *, path: str = "payload") -> None:
    """Reject forbidden concepts in both keys and scalar values, recursively."""

    if isinstance(value, Mapping):
        for key, item in value.items():
            if _has_forbidden_semantics(str(key)):
                raise ValueError(f"{path}.{key} contains forbidden control semantics")
            _reject_forbidden_semantics(item, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple, set, frozenset)):
        for index, item in enumerate(value):
            _reject_forbidden_semantics(item, path=f"{path}[{index}]")
    elif isinstance(value, str):
        if _has_forbidden_semantics(value):
            raise ValueError(f"{path} contains forbidden control semantics")


class OperatorRole(str, Enum):
    HUMAN_OWNER = "human_owner"
    SECURITY_REVIEWER = "security_reviewer"
    MISSION_COORDINATOR = "mission_coordinator"


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    principal_id: str
    role: OperatorRole
    authentication_context_digest: str
    permitted_kinds: tuple[CommandKind, ...]

    def __post_init__(self) -> None:
        _id(self.principal_id, "principal_id")
        if not isinstance(self.role, OperatorRole):
            raise TypeError("role must be OperatorRole")
        _digest(self.authentication_context_digest, "authentication_context_digest")
        if not self.permitted_kinds or any(
            not isinstance(kind, CommandKind) for kind in self.permitted_kinds
        ):
            raise ValueError("principal must carry a closed non-empty command permission set")
        if len(set(self.permitted_kinds)) != len(self.permitted_kinds):
            raise ValueError("principal command permissions cannot contain duplicates")
        role_ceiling = {
            OperatorRole.HUMAN_OWNER: frozenset(CommandKind),
            OperatorRole.SECURITY_REVIEWER: frozenset(
                {
                    CommandKind.READ_NOW,
                    CommandKind.READ_ATTENTION,
                    CommandKind.READ_DIGEST,
                    CommandKind.READ_CLOSEOUT,
                    CommandKind.READ_DRILLDOWN,
                    CommandKind.ACKNOWLEDGE_ALERT,
                    CommandKind.HANDOFF_ALERT,
                    CommandKind.STOP_NOW,
                    CommandKind.NARROW_SCOPE,
                    CommandKind.RESOLVE_A2_HOLD,
                }
            ),
            OperatorRole.MISSION_COORDINATOR: frozenset(
                {
                    CommandKind.READ_NOW,
                    CommandKind.READ_ATTENTION,
                    CommandKind.READ_DIGEST,
                    CommandKind.READ_CLOSEOUT,
                    CommandKind.READ_DRILLDOWN,
                    CommandKind.ACKNOWLEDGE_ALERT,
                    CommandKind.PAUSE_AFTER_CHECKPOINT,
                    CommandKind.DRAIN_THEN_PAUSE,
                    CommandKind.STOP_NOW,
                    CommandKind.NARROW_SCOPE,
                    CommandKind.CLOSEOUT,
                }
            ),
        }[self.role]
        if not set(self.permitted_kinds).issubset(role_ceiling):
            raise ValueError("principal permissions exceed the closed role ceiling")
        object.__setattr__(
            self, "permitted_kinds", tuple(sorted(self.permitted_kinds, key=lambda x: x.value))
        )


@dataclass(frozen=True, slots=True)
class CommandTarget:
    target_kind: str
    target_id: str
    target_revision: int

    def __post_init__(self) -> None:
        if self.target_kind not in {"project", "mission", "branch", "strategy", "session", "alert", "hold"}:
            raise ValueError("unsupported command target kind")
        _id(self.target_id, "target_id")
        if isinstance(self.target_revision, bool) or self.target_revision < 1:
            raise ValueError("target_revision must be positive")


class AlertClass(str, Enum):
    A1 = "A1"
    A2 = "A2"
    B = "B"
    C = "C"
    D = "D"


@dataclass(frozen=True, slots=True)
class OpenHold:
    hold_id: str
    alert_id: str
    alert_class: AlertClass
    target: CommandTarget
    scope: tuple[str, ...]
    closure_digest: str

    def __post_init__(self) -> None:
        _id(self.hold_id, "hold_id")
        _id(self.alert_id, "alert_id")
        if self.alert_class not in {AlertClass.A1, AlertClass.A2, AlertClass.B}:
            raise ValueError("only A1/A2/B create blocking holds")
        if not self.scope:
            raise ValueError("hold scope cannot be empty")
        for item in self.scope:
            _id(item, "hold scope item")
        _digest(self.closure_digest, "closure_digest")
        object.__setattr__(self, "scope", tuple(sorted(set(self.scope))))


@dataclass(frozen=True, slots=True)
class OperatorStateSnapshot:
    """Typed, immutable source state used only for pre-writer evaluation."""

    project_id: str
    writer_epoch: int
    project_commit: int
    root_digest: str
    canonical_authority_digest: str
    mission_id: str
    mission_revision: int
    authorization_revision: int
    control_revision: int
    current_views: tuple[str, ...]
    current_targets: tuple[CommandTarget, ...]
    open_holds: tuple[OpenHold, ...]
    current_authorization: Mapping[str, Any]
    restrictive_fence_sequence: int | None = None
    next_command_sequence: int | None = None

    def __post_init__(self) -> None:
        _id(self.project_id, "project_id")
        _id(self.mission_id, "mission_id")
        if self.writer_epoch < 1 or self.project_commit < 0:
            raise ValueError("state epoch/commit is invalid")
        for label, value in (
            ("mission_revision", self.mission_revision),
            ("authorization_revision", self.authorization_revision),
            ("control_revision", self.control_revision),
        ):
            if isinstance(value, bool) or value < 1:
                raise ValueError(f"{label} must be positive")
        _digest(self.root_digest, "root_digest")
        _digest(self.canonical_authority_digest, "canonical_authority_digest")
        for value in self.current_views:
            _digest(value, "current view digest")
        if any(not isinstance(target, CommandTarget) for target in self.current_targets):
            raise TypeError("current targets must be typed CommandTarget bindings")
        if any(not isinstance(hold, OpenHold) for hold in self.open_holds):
            raise TypeError("open holds must be typed OpenHold bindings")
        identities = [(target.target_kind, target.target_id) for target in self.current_targets]
        if len(identities) != len(set(identities)):
            raise ValueError("current target bindings cannot be ambiguous")
        if len({hold.hold_id for hold in self.open_holds}) != len(self.open_holds):
            raise ValueError("open hold identities cannot be duplicated")
        authorization_fields = {
            "authorization_id",
            "project_id",
            "coordination_epoch",
            "authorization_revision",
            "control_revision",
            "mode",
            "parent_authorization_id",
            "human_approval_ref",
            "allowed_program_ids",
            "allowed_branch_ids",
            "allowed_actions",
            "allowed_tools",
            "allowed_providers",
            "allowed_network_scopes",
            "resource_ceilings",
            "allow_no_program",
            "expires_at",
        }
        if not isinstance(self.current_authorization, Mapping) or set(self.current_authorization) != authorization_fields:
            raise ValueError("state must bind one complete closed authorization record")
        if (
            self.current_authorization["project_id"] != self.project_id
            or self.current_authorization["authorization_revision"]
            != self.authorization_revision
            or self.current_authorization["control_revision"] > self.control_revision
        ):
            raise ValueError(
                "state authorization does not match its project/revision/control-floor binding"
            )
        if self.restrictive_fence_sequence is not None and self.restrictive_fence_sequence < 0:
            raise ValueError("restrictive fence sequence cannot be negative")
        if self.next_command_sequence is not None and self.next_command_sequence < 0:
            raise ValueError("next command sequence cannot be negative")
        object.__setattr__(self, "current_views", tuple(sorted(set(self.current_views))))
        object.__setattr__(self, "current_targets", tuple(self.current_targets))
        object.__setattr__(self, "open_holds", tuple(self.open_holds))
        object.__setattr__(self, "current_authorization", deep_freeze(dict(self.current_authorization)))

    def to_mapping(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "writer_epoch": self.writer_epoch,
            "project_commit": self.project_commit,
            "root_digest": self.root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "mission_id": self.mission_id,
            "mission_revision": self.mission_revision,
            "authorization_revision": self.authorization_revision,
            "control_revision": self.control_revision,
            "current_views": list(self.current_views),
            "current_targets": [
                {
                    "target_kind": target.target_kind,
                    "target_id": target.target_id,
                    "target_revision": target.target_revision,
                }
                for target in self.current_targets
            ],
            "open_holds": [
                {
                    "hold_id": hold.hold_id,
                    "alert_id": hold.alert_id,
                    "alert_class": hold.alert_class.value,
                    "target": {
                        "target_kind": hold.target.target_kind,
                        "target_id": hold.target.target_id,
                        "target_revision": hold.target.target_revision,
                    },
                    "scope": list(hold.scope),
                    "closure_digest": hold.closure_digest,
                }
                for hold in self.open_holds
            ],
            "current_authorization": deep_thaw(self.current_authorization),
            "restrictive_fence_sequence": self.restrictive_fence_sequence,
            "next_command_sequence": self.next_command_sequence,
        }


_REASON_CODES = frozenset(
    {"operator_request", "safety_review", "budget_boundary", "scope_reduction", "closeout"}
)
_DISPOSITIONS = frozenset({"closed_no_result", "closed_completed", "closed_superseded"})
_DRILLDOWNS = frozenset(
    {"branch_strategy", "candidate_genealogy", "session_attempt", "evidence_independence", "budget_provider", "recovery", "mathematical_audit"}
)


def _enum(values: frozenset[str]):
    def validate(value: Any, label: str) -> None:
        if value not in values:
            raise ValueError(f"{label} is not in the closed value set")

    return validate


def _string_id(value: Any, label: str) -> None:
    _id(value, label)


def _string_digest(value: Any, label: str) -> None:
    _digest(value, label)


def _scope(value: Any, label: str) -> None:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"{label} must be a non-empty exact scope")
    for item in value:
        _id(item, label)
    if len(set(value)) != len(value):
        raise ValueError(f"{label} cannot contain duplicates")


_PAYLOAD_SCHEMAS: Mapping[CommandKind, Mapping[str, Any]] = {
    CommandKind.READ_NOW: {},
    CommandKind.READ_ATTENTION: {},
    CommandKind.READ_DIGEST: {},
    CommandKind.READ_CLOSEOUT: {},
    CommandKind.READ_DRILLDOWN: {"drilldown_kind": _enum(_DRILLDOWNS), "target_id": _string_id},
    CommandKind.ACKNOWLEDGE_ALERT: {"alert_id": _string_id},
    CommandKind.HANDOFF_ALERT: {
        "alert_id": _string_id,
        "target_context_id": _string_id,
        "closure_digest": _string_digest,
        "authorization_digest": _string_digest,
    },
    CommandKind.PAUSE_AFTER_CHECKPOINT: {"checkpoint_id": _string_id, "reason_code": _enum(_REASON_CODES)},
    CommandKind.DRAIN_THEN_PAUSE: {"reason_code": _enum(_REASON_CODES)},
    CommandKind.STOP_NOW: {"reason_code": _enum(_REASON_CODES)},
    CommandKind.NARROW_SCOPE: {"reason_code": _enum(_REASON_CODES)},
    CommandKind.RESOLVE_A1_HOLD: {
        "hold_id": _string_id,
        "alert_id": _string_id,
        "target_scope": _scope,
        "closure_digest": _string_digest,
        "review_context_id": _string_id,
        "resolution_authorization_digest": _string_digest,
    },
    CommandKind.RESOLVE_A2_HOLD: {
        "hold_id": _string_id,
        "alert_id": _string_id,
        "target_scope": _scope,
        "closure_digest": _string_digest,
        "integrity_reconciliation_digest": _string_digest,
        "resolution_authorization_digest": _string_digest,
    },
    CommandKind.RESOLVE_B_HOLD: {
        "hold_id": _string_id,
        "alert_id": _string_id,
        "target_scope": _scope,
        "closure_digest": _string_digest,
        "option_id": _string_id,
        "resolution_authorization_digest": _string_digest,
    },
    CommandKind.RESUME: {"reason_code": _enum(_REASON_CODES)},
    CommandKind.SELECT_B_OPTION: {
        "alert_id": _string_id,
        "hold_id": _string_id,
        "option_id": _string_id,
        "closure_digest": _string_digest,
    },
    CommandKind.REVISE_AUTHORIZATION: {"new_authorization_id": _string_id, "authorization_digest": _string_digest},
    CommandKind.CLOSEOUT: {"disposition": _enum(_DISPOSITIONS), "reason_code": _enum(_REASON_CODES)},
}


def _validate_payload(kind: CommandKind, payload: Mapping[str, Any]) -> None:
    expected = _PAYLOAD_SCHEMAS[kind]
    _reject_forbidden_semantics(payload)
    if set(payload) != set(expected):
        raise ValueError(f"{kind.value} payload must contain exactly {sorted(expected)!r}")
    for key, validator in expected.items():
        validator(payload[key], f"{kind.value}.{key}")


@dataclass(frozen=True, slots=True)
class CommandEnvelope:
    command_id: str
    principal: AuthenticatedPrincipal
    kind: CommandKind
    project_id: str
    writer_epoch: int
    expected_project_commit: int
    expected_root_digest: str
    canonical_authority_digest: str
    requested_effect: str
    payload: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    mission_id: str | None = None
    mission_revision: int | None = None
    authorization_revision: int | None = None
    control_revision: int | None = None
    target: CommandTarget | None = None
    source_view_digest: str | None = None
    restrictive_authorization: Mapping[str, Any] | None = None
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _id(self.command_id, "command_id")
        _id(self.project_id, "project_id")
        if not isinstance(self.principal, AuthenticatedPrincipal):
            raise TypeError("principal must be an authenticated typed binding")
        if not isinstance(self.kind, CommandKind):
            raise TypeError("kind must be CommandKind")
        if self.kind not in self.principal.permitted_kinds:
            raise ValueError("authenticated principal role does not permit this command kind")
        if self.writer_epoch < 1 or self.expected_project_commit < 0:
            raise ValueError("writer epoch/project commit is invalid")
        _digest(self.expected_root_digest, "expected_root_digest")
        _digest(self.canonical_authority_digest, "canonical_authority_digest")
        if self.canonical_effect != "none":
            raise ValueError("workspace commands cannot have canonical effect")
        if self.requested_effect != self.kind.value:
            raise ValueError("requested_effect must exactly equal the closed command kind")
        _reject_forbidden_semantics(self.requested_effect, path="requested_effect")
        _validate_payload(self.kind, self.payload)

        if self.kind.mutates_workspace:
            if any(
                value is None
                for value in (
                    self.mission_id,
                    self.mission_revision,
                    self.authorization_revision,
                    self.control_revision,
                    self.target,
                    self.source_view_digest,
                )
            ):
                raise ValueError("every mutating command requires Mission/control/target/current-view bindings")
            _id(self.mission_id or "", "mission_id")
            for label, value in (
                ("mission_revision", self.mission_revision),
                ("authorization_revision", self.authorization_revision),
                ("control_revision", self.control_revision),
            ):
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise ValueError(f"{label} must be positive")
            _digest(self.source_view_digest or "", "source_view_digest")
            if self.kind in {
                CommandKind.ACKNOWLEDGE_ALERT,
                CommandKind.HANDOFF_ALERT,
            } and (
                self.target.target_kind != "alert"
                or self.target.target_id != self.payload["alert_id"]
            ):
                raise ValueError(
                    "alert command payload must bind the exact alert target"
                )
            if self.kind.resolves_hold_class is not None and (
                self.target.target_kind != "hold"
                or self.target.target_id != self.payload["hold_id"]
            ):
                raise ValueError(
                    "hold-resolution payload must bind the exact hold target"
                )
        elif any(
            value is not None
            for value in (
                self.mission_id,
                self.mission_revision,
                self.authorization_revision,
                self.control_revision,
                self.target,
                self.source_view_digest,
            )
        ):
            raise ValueError("read commands cannot masquerade as mutations")

        if self.kind.command_class is CommandClass.RESTRICTIVE:
            if not isinstance(self.restrictive_authorization, Mapping):
                raise ValueError("restrictive commands require a complete descendant authorization")
            _reject_forbidden_semantics(self.restrictive_authorization, path="restrictive_authorization")
            object.__setattr__(self, "restrictive_authorization", deep_freeze(dict(self.restrictive_authorization)))
        elif self.restrictive_authorization is not None:
            raise ValueError("only restrictive commands carry a descendant authorization")
        object.__setattr__(self, "payload", deep_freeze(dict(self.payload)))

    @property
    def request_digest(self) -> str:
        return hashlib.sha256(canonical_json_bytes(self.to_mapping(include_digest=False))).hexdigest()

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = {
            "command_id": self.command_id,
            "principal": {
                "principal_id": self.principal.principal_id,
                "role": self.principal.role.value,
                "authentication_context_digest": self.principal.authentication_context_digest,
                "permitted_kinds": [kind.value for kind in self.principal.permitted_kinds],
            },
            "kind": self.kind.value,
            "command_class": self.kind.command_class.value,
            "mutates_workspace": self.kind.mutates_workspace,
            "project_id": self.project_id,
            "writer_epoch": self.writer_epoch,
            "mission_id": self.mission_id,
            "mission_revision": self.mission_revision,
            "authorization_revision": self.authorization_revision,
            "control_revision": self.control_revision,
            "target": (
                {
                    "target_kind": self.target.target_kind,
                    "target_id": self.target.target_id,
                    "target_revision": self.target.target_revision,
                }
                if self.target is not None
                else None
            ),
            "expected_project_commit": self.expected_project_commit,
            "expected_root_digest": self.expected_root_digest,
            "canonical_authority_digest": self.canonical_authority_digest,
            "source_view_digest": self.source_view_digest,
            "requested_effect": self.requested_effect,
            "restrictive_authorization": (
                deep_thaw(self.restrictive_authorization)
                if self.restrictive_authorization is not None
                else None
            ),
            "payload": deep_thaw(self.payload),
            "canonical_effect": self.canonical_effect,
        }
        if include_digest:
            value["request_digest"] = self.request_digest
        return value


@dataclass(frozen=True, slots=True)
class CommandValidation:
    accepted: bool
    reason_code: str
    request_digest: str
    resolved_hold_id: str | None = None
    remaining_hold_ids: tuple[str, ...] = ()
    operator_capability_digest: str | None = None
    writer_authority_granted: bool = False
    mathematical_effect: str = "none"
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.writer_authority_granted:
            raise ValueError("pre-writer evaluation cannot grant writer authority")
        if self.mathematical_effect != "none":
            raise ValueError("command evaluation is proof-neutral")
        if self.operator_capability_digest is not None:
            _digest(
                self.operator_capability_digest,
                "operator_capability_digest",
            )
        if self._issuer_token is not _COMMAND_VALIDATION_ISSUER_TOKEN:
            raise ValueError(
                "command validations are issued only by the state evaluator"
            )
        expected = hmac.new(
            _COMMAND_VALIDATION_ISSUER_SECRET,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).hexdigest()
        if self._issuer_seal and not hmac.compare_digest(self._issuer_seal, expected):
            raise ValueError("command validation issuer binding is stale")
        object.__setattr__(self, "_issuer_seal", expected)

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "accepted": self.accepted,
            "reason_code": self.reason_code,
            "request_digest": self.request_digest,
            "resolved_hold_id": self.resolved_hold_id,
            "remaining_hold_ids": list(self.remaining_hold_ids),
            "operator_capability_digest": self.operator_capability_digest,
            "writer_authority_granted": self.writer_authority_granted,
            "mathematical_effect": self.mathematical_effect,
        }

    def verify_issued(self) -> None:
        expected = hmac.new(
            _COMMAND_VALIDATION_ISSUER_SECRET,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).hexdigest()
        if (
            self._issuer_token is not _COMMAND_VALIDATION_ISSUER_TOKEN
            or not hmac.compare_digest(self._issuer_seal, expected)
        ):
            raise ValueError("command validation was not issued by the state evaluator")


def _result(
    command: CommandEnvelope,
    accepted: bool,
    reason: str,
    *,
    resolved: str | None = None,
    remaining: Iterable[str] = (),
    operator_capability_digest: str | None = None,
) -> CommandValidation:
    return CommandValidation(
        accepted=accepted,
        reason_code=reason,
        request_digest=command.request_digest,
        resolved_hold_id=resolved,
        remaining_hold_ids=tuple(sorted(remaining)),
        operator_capability_digest=operator_capability_digest,
        _issuer_token=_COMMAND_VALIDATION_ISSUER_TOKEN,
    )


def validate_command_against_state(
    command: CommandEnvelope, *, state: OperatorStateSnapshot
) -> CommandValidation:
    """Evaluate a command against one exact snapshot; never authorize or persist it."""

    checks = (
        (command.project_id == state.project_id, "wrong_project"),
        (command.writer_epoch == state.writer_epoch, "stale_writer_epoch"),
        (command.expected_project_commit == state.project_commit, "stale_project_commit"),
        (command.expected_root_digest == state.root_digest, "stale_root_digest"),
        (command.canonical_authority_digest == state.canonical_authority_digest, "stale_canonical_authority"),
    )
    for passed, reason in checks:
        if not passed:
            return _result(command, False, reason)

    if command.kind.mutates_workspace:
        mutation_checks = (
            (command.mission_id == state.mission_id, "stale_mission"),
            (command.mission_revision == state.mission_revision, "stale_mission_revision"),
            (command.authorization_revision == state.authorization_revision, "stale_authorization_revision"),
            (command.control_revision == state.control_revision, "stale_control_revision"),
            (command.source_view_digest in state.current_views, "stale_operator_view"),
            (command.target in state.current_targets, "stale_or_unknown_target"),
        )
        for passed, reason in mutation_checks:
            if not passed:
                return _result(command, False, reason)

    if command.kind.command_class is CommandClass.RESTRICTIVE:
        failure = restrictive_subset_failure(
            deep_thaw(state.current_authorization),
            deep_thaw(command.restrictive_authorization),
        )
        if failure is not None:
            return _result(command, False, "restriction_is_not_monotone")

    holds = tuple(state.open_holds)
    hold_ids = tuple(hold.hold_id for hold in holds)
    resolution_class = command.kind.resolves_hold_class
    if resolution_class is not None:
        requested_id = str(command.payload["hold_id"])
        matches = [hold for hold in holds if hold.hold_id == requested_id]
        if len(matches) != 1:
            return _result(command, False, "unknown_hold")
        hold = matches[0]
        if (
            hold.alert_class is not resolution_class
            or command.payload["alert_id"] != hold.alert_id
            or tuple(sorted(command.payload["target_scope"])) != hold.scope
            or command.payload["closure_digest"] != hold.closure_digest
            or command.target != hold.target
        ):
            return _result(command, False, "hold_resolution_binding_mismatch")
        if resolution_class is AlertClass.A1 and any(
            other.alert_class is AlertClass.A2
            and set(other.scope).intersection(hold.scope)
            for other in holds
        ):
            return _result(
                command,
                False,
                "a2_contamination_precedence",
                remaining=hold_ids,
            )
        return _result(
            command,
            True,
            "accepted_for_pre_writer_evaluation",
            resolved=hold.hold_id,
            remaining=(item.hold_id for item in holds if item.hold_id != hold.hold_id),
        )

    # Acknowledgement is allowed while held, but never resolves anything.
    if command.kind is CommandKind.ACKNOWLEDGE_ALERT:
        return _result(
            command,
            True,
            "accepted_for_pre_writer_evaluation",
            remaining=hold_ids,
        )
    if command.kind is CommandKind.RESUME and holds:
        return _result(command, False, "blocking_hold_open", remaining=hold_ids)
    if command.kind.command_class is CommandClass.EXPANSIVE and holds:
        return _result(command, False, "blocking_hold_open", remaining=hold_ids)
    if (
        command.kind.command_class is CommandClass.EXPANSIVE
        and state.restrictive_fence_sequence is not None
        and (
            state.next_command_sequence is None
            or state.next_command_sequence > state.restrictive_fence_sequence
        )
    ):
        return _result(command, False, "restrictive_control_won", remaining=hold_ids)
    return _result(
        command,
        True,
        "accepted_for_pre_writer_evaluation",
        remaining=hold_ids,
    )


def validate_operator_command(
    command: CommandEnvelope,
    *,
    capability: object,
) -> CommandValidation:
    """Evaluate one command against an exact store-issued mutation capability.

    ``validate_command_against_state`` remains a pure evaluator for diagnostics
    and unit derivations.  Only this capability-bound result may cross the
    persistence boundary.
    """

    from .workspace_store import OperatorCommandCapability

    if type(capability) is not OperatorCommandCapability:
        raise TypeError(
            "operator persistence evaluation requires an exact store-issued capability"
        )
    capability.verify_issued()
    if command.target != capability.requested_target:
        return _result(
            command,
            False,
            "capability_target_mismatch",
            operator_capability_digest=capability.digest_sha256,
        )
    unbound = validate_command_against_state(command, state=capability.state)
    return _result(
        command,
        unbound.accepted,
        unbound.reason_code,
        resolved=unbound.resolved_hold_id,
        remaining=unbound.remaining_hold_ids,
        operator_capability_digest=capability.digest_sha256,
    )


class AlertSummaryCode(str, Enum):
    CANDIDATE_REVIEW_REQUIRED = "candidate_review_required"
    INTEGRITY_RECONCILIATION_REQUIRED = "integrity_reconciliation_required"
    HUMAN_OPTION_REQUIRED = "human_option_required"
    RESEARCH_UPDATE_AVAILABLE = "research_update_available"
    DIAGNOSTIC_RECORDED = "diagnostic_recorded"


@dataclass(frozen=True, slots=True)
class SensitiveRecordReference:
    reference_id: str
    content_digest: str
    closure_digest: str

    def __post_init__(self) -> None:
        _id(self.reference_id, "reference_id")
        _digest(self.content_digest, "content_digest")
        _digest(self.closure_digest, "closure_digest")


@dataclass(frozen=True, slots=True)
class SensitiveContextCapability:
    capability_id: str
    principal_id: str
    context_id: str
    alert_id: str
    reference_id: str
    closure_digest: str
    authorization_digest: str

    def __post_init__(self) -> None:
        for label, value in (
            ("capability_id", self.capability_id),
            ("principal_id", self.principal_id),
            ("context_id", self.context_id),
            ("alert_id", self.alert_id),
            ("reference_id", self.reference_id),
        ):
            _id(value, label)
        _digest(self.closure_digest, "closure_digest")
        _digest(self.authorization_digest, "authorization_digest")


@dataclass(frozen=True, slots=True)
class AlertEvent:
    alert_id: str
    alert_class: AlertClass
    project_id: str
    trigger_digest: str
    scope: tuple[str, ...]
    summary_code: AlertSummaryCode
    closure_digest: str | None
    sensitive_reference: SensitiveRecordReference | None = None
    shared_root_uncertain: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _id(self.alert_id, "alert_id")
        _id(self.project_id, "project_id")
        _digest(self.trigger_digest, "trigger_digest")
        if not isinstance(self.alert_class, AlertClass):
            raise TypeError("alert_class must be AlertClass")
        if not isinstance(self.summary_code, AlertSummaryCode):
            raise TypeError("summary_code must be AlertSummaryCode")
        if not self.scope:
            raise ValueError("alert scope must be explicit")
        for item in self.scope:
            _id(item, "alert scope item")
        if self.closure_digest is not None:
            _digest(self.closure_digest, "closure_digest")
        if self.sensitive_reference is not None and (
            self.closure_digest != self.sensitive_reference.closure_digest
        ):
            raise ValueError("sensitive reference must bind the alert closure")
        if self.canonical_effect != "none":
            raise ValueError("alerts are proof-neutral")
        object.__setattr__(self, "scope", tuple(sorted(set(self.scope))))

    @property
    def dedupe_digest(self) -> str:
        return hashlib.sha256(
            canonical_json_bytes(
                {
                    "alert_class": self.alert_class.value,
                    "project_id": self.project_id,
                    "trigger_digest": self.trigger_digest,
                    "scope": self.scope,
                }
            )
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class HoldRecord:
    hold_id: str
    alert_id: str
    alert_class: AlertClass
    scope: tuple[str, ...]
    reason_code: str
    closure_digest: str
    resolved: bool = False

    def __post_init__(self) -> None:
        _id(self.hold_id, "hold_id")
        _id(self.alert_id, "alert_id")
        if self.alert_class not in {AlertClass.A1, AlertClass.A2, AlertClass.B}:
            raise ValueError("only A1/A2/B may own a blocking hold")
        if not self.scope:
            raise ValueError("hold scope cannot be empty")
        for item in self.scope:
            _id(item, "hold scope item")
        _digest(self.closure_digest, "closure_digest")
        object.__setattr__(self, "scope", tuple(sorted(set(self.scope))))


@dataclass(frozen=True, slots=True)
class DeliveryIntent:
    delivery_intent_id: str
    alert_id: str
    hold_id: str | None
    channel: str = "task_only"
    status: str = "inactive_not_dispatched"

    def __post_init__(self) -> None:
        _id(self.delivery_intent_id, "delivery_intent_id")
        if self.channel != "task_only" or self.status != "inactive_not_dispatched":
            raise ValueError("external alert transport is not authorized")


@dataclass(frozen=True, slots=True)
class AlertBundle:
    event: AlertEvent
    hold: HoldRecord | None
    delivery_intent: DeliveryIntent
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _ALERT_BUNDLE_ISSUER_TOKEN:
            raise ValueError("alert bundles are issued only by prepare_alert_bundle")
        expected = hmac.new(
            _ALERT_BUNDLE_ISSUER_SECRET,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).hexdigest()
        if self._issuer_seal and not hmac.compare_digest(self._issuer_seal, expected):
            raise ValueError("alert bundle issuer binding is stale")
        object.__setattr__(self, "_issuer_seal", expected)

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "event": {
                "alert_id": self.event.alert_id,
                "alert_class": self.event.alert_class.value,
                "project_id": self.event.project_id,
                "trigger_digest": self.event.trigger_digest,
                "scope": list(self.event.scope),
                "summary_code": self.event.summary_code.value,
                "closure_digest": self.event.closure_digest,
                "sensitive_reference": (
                    {
                        "reference_id": self.event.sensitive_reference.reference_id,
                        "content_digest": self.event.sensitive_reference.content_digest,
                        "closure_digest": self.event.sensitive_reference.closure_digest,
                    }
                    if self.event.sensitive_reference is not None
                    else None
                ),
                "shared_root_uncertain": self.event.shared_root_uncertain,
                "canonical_effect": self.event.canonical_effect,
            },
            "hold": (
                {
                    "hold_id": self.hold.hold_id,
                    "alert_id": self.hold.alert_id,
                    "alert_class": self.hold.alert_class.value,
                    "scope": list(self.hold.scope),
                    "reason_code": self.hold.reason_code,
                    "closure_digest": self.hold.closure_digest,
                    "resolved": self.hold.resolved,
                }
                if self.hold is not None
                else None
            ),
            "delivery_intent": {
                "delivery_intent_id": self.delivery_intent.delivery_intent_id,
                "alert_id": self.delivery_intent.alert_id,
                "hold_id": self.delivery_intent.hold_id,
                "channel": self.delivery_intent.channel,
                "status": self.delivery_intent.status,
            },
        }

    def verify_issued(self) -> None:
        expected = hmac.new(
            _ALERT_BUNDLE_ISSUER_SECRET,
            canonical_json_bytes(self.to_mapping()),
            hashlib.sha256,
        ).hexdigest()
        if (
            self._issuer_token is not _ALERT_BUNDLE_ISSUER_TOKEN
            or not hmac.compare_digest(self._issuer_seal, expected)
        ):
            raise ValueError("alert bundle was not issued by prepare_alert_bundle")


def prepare_alert_bundle(event: AlertEvent, *, dependency_scope: Iterable[str] = ()) -> AlertBundle:
    """Construct the frozen alert/hold/delivery bundle before any notification."""

    expected_summary = {
        AlertClass.A1: AlertSummaryCode.CANDIDATE_REVIEW_REQUIRED,
        AlertClass.A2: AlertSummaryCode.INTEGRITY_RECONCILIATION_REQUIRED,
        AlertClass.B: AlertSummaryCode.HUMAN_OPTION_REQUIRED,
        AlertClass.C: AlertSummaryCode.RESEARCH_UPDATE_AVAILABLE,
        AlertClass.D: AlertSummaryCode.DIAGNOSTIC_RECORDED,
    }[event.alert_class]
    if event.summary_code is not expected_summary:
        raise ValueError(
            "alert class and fixed safe-summary code do not match the closed presentation policy"
        )
    scope = set(event.scope)
    if event.alert_class is AlertClass.A2:
        scope.update(item for item in dependency_scope if item)
        if event.shared_root_uncertain:
            scope.add(event.project_id)
    event = AlertEvent(
        alert_id=event.alert_id,
        alert_class=event.alert_class,
        project_id=event.project_id,
        trigger_digest=event.trigger_digest,
        scope=tuple(sorted(scope)),
        summary_code=event.summary_code,
        closure_digest=event.closure_digest,
        sensitive_reference=event.sensitive_reference,
        shared_root_uncertain=event.shared_root_uncertain,
    )
    urgent = event.alert_class in {AlertClass.A1, AlertClass.A2, AlertClass.B}
    if urgent and event.closure_digest is None:
        raise ValueError("A1/A2/B requires a frozen closure before delivery intent")
    hold = (
        HoldRecord(
            hold_id=f"hold:{event.alert_id}",
            alert_id=event.alert_id,
            alert_class=event.alert_class,
            scope=event.scope,
            reason_code=f"{event.alert_class.value.lower()}_pending_resolution",
            closure_digest=event.closure_digest or "",
        )
        if urgent
        else None
    )
    return AlertBundle(
        event=event,
        hold=hold,
        delivery_intent=DeliveryIntent(
            delivery_intent_id=f"delivery:{event.alert_id}",
            alert_id=event.alert_id,
            hold_id=hold.hold_id if hold else None,
        ),
        _issuer_token=_ALERT_BUNDLE_ISSUER_TOKEN,
    )


def safe_alert_presentation(
    bundle: AlertBundle,
    *,
    principal: AuthenticatedPrincipal | None = None,
    sensitive_capability: SensitiveContextCapability | None = None,
) -> Mapping[str, Any]:
    """Return fixed-code metadata; sensitive bytes are never returned here."""

    event = bundle.event
    packet: dict[str, Any] = {
        "alert_id": event.alert_id,
        "alert_class": event.alert_class.value,
        "scope": event.scope,
        "summary_code": event.summary_code.value,
        "trigger_digest": event.trigger_digest,
        "closure_digest": event.closure_digest,
        "hold_id": bundle.hold.hold_id if bundle.hold else None,
        "acknowledgement_is_resolution": False,
        "delivery_channel": "task_only",
        "mathematical_effect": "none",
    }
    reference = event.sensitive_reference
    if reference is not None:
        authorized = (
            principal is not None
            and sensitive_capability is not None
            and sensitive_capability.principal_id == principal.principal_id
            and sensitive_capability.alert_id == event.alert_id
            and sensitive_capability.reference_id == reference.reference_id
            and sensitive_capability.closure_digest == reference.closure_digest
            and sensitive_capability.authorization_digest
            == principal.authentication_context_digest
        )
        packet["sensitive_content"] = (
            {
                "authorized_reference_id": reference.reference_id,
                "content_digest": reference.content_digest,
                "capability_id": sensitive_capability.capability_id,
                "context_id": sensitive_capability.context_id,
            }
            if authorized
            else {"withheld": True, "reason_code": "sensitive_context_capability_required"}
        )
    return deep_freeze(packet)


def should_emit_alert(event: AlertEvent, open_dedupe_digests: Iterable[str]) -> bool:
    """Dedupe delivery only; a duplicate remains unresolved and held."""

    return event.dedupe_digest not in set(open_dedupe_digests)
