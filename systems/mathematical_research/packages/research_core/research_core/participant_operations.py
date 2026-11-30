"""Original scientific-operation identity without a second effect journal.

The Host owns the request and complete response receipt. Each actual Store
transaction retains its own command journal entry, with this operation binding.
Recovery reads those entries; it never reruns a facade against changed heads.
The scope is process-local invocation context, not durable authority or a retry
engine. Current scientific authority is still checked inside each transaction.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import re
from typing import Any, Callable, Iterator, Mapping, Sequence

from .json_support import canonical_json_bytes
from .participant_authority import validated_participant_binding
from .research_model import deep_freeze, deep_thaw


_PREFIX = "participant-effect:"
_HEX = re.compile(r"[0-9a-f]{64}\Z")


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be exact nonempty text")
    return value


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def operation_command_prefix(mission_id: str, operation_id: str) -> str:
    """One indexed command-id range, independent of the recovering holder."""
    return _PREFIX + _digest({"mission_id": _text(mission_id, "mission_id"),
                              "operation_id": _text(operation_id, "operation_id")}) + ":"


def _declared_units(request: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """Describe requested grouping without claiming which effects executed."""
    operation = _text(request.get("operation"), "operation")
    semantic_input = request.get("input")
    if not isinstance(semantic_input, Mapping):
        raise ValueError("semantic operation input must be a mapping")
    if operation == "synthesize":
        consequences = semantic_input.get("consequences", ())
        if not isinstance(consequences, (list, tuple)):
            raise ValueError("synthesis consequences must be a sequence")
        if any(not isinstance(consequence, Mapping) for consequence in consequences):
            raise ValueError("each synthesis consequence must be a mapping")
        return tuple(deep_freeze({
            "unit_id": f"consequence/{index}",
            "kind": str(consequence.get("kind", "unknown")),
            "atomic_scientific_publication": consequence.get("scientific_continuation") is not None,
        }) for index, consequence in enumerate(consequences))
    return (deep_freeze({
        "unit_id": "operation", "kind": operation,
        "atomic_scientific_publication": (
            operation == "record_context" and semantic_input.get("mode") == "scientific"
            or semantic_input.get("scientific_continuation") is not None
        ),
    }),)


@dataclass(slots=True)
class ParticipantOperationScope:
    mission_id: str
    operation_id: str
    binding: Mapping[str, str]
    request: Mapping[str, Any]
    request_sha256: str = field(init=False)
    prefix: str = field(init=False)
    declared_units: tuple[Mapping[str, Any], ...] = field(init=False)
    current_unit: str = field(init=False, default="operation")
    _effects: dict[str, Mapping[str, Any]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self.mission_id = _text(self.mission_id, "mission_id")
        self.operation_id = _text(self.operation_id, "operation_id")
        self.binding = validated_participant_binding(self.binding)
        if not isinstance(self.request, Mapping):
            raise ValueError("original request must be a mapping")
        self.request = deep_freeze(deep_thaw(self.request))
        self.request_sha256 = _digest(self.request)
        self.prefix = operation_command_prefix(self.mission_id, self.operation_id)
        self.declared_units = _declared_units(self.request)

    def command_id(self, suggested_id: str) -> str:
        suggested_id = _text(suggested_id, "scientific command_id")
        if suggested_id.startswith(self.prefix) and _HEX.fullmatch(suggested_id[len(self.prefix):]):
            return suggested_id
        # Preserve distinct actual owner effects; an atomic publication is one
        # command, while independent Capture/Evidence and synthesis siblings are
        # separate commands. The old owner identity remains the stable effect key.
        return self.prefix + _digest({"owner_command_id": suggested_id})

    def effect(self, command_id: str, command_kind: str,
               participant_authority: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
        if (participant_authority.get("mission_id") != self.mission_id
                or canonical_json_bytes(participant_authority.get("binding")) != canonical_json_bytes(self.binding)):
            raise ValueError("scientific effect differs from its original authenticated operation")
        actual_id = self.command_id(command_id)
        command_kind = _text(command_kind, "command_kind")
        if self.current_unit not in {unit["unit_id"] for unit in self.declared_units}:
            raise ValueError("scientific effect has no declared request unit")
        existing = self._effects.get(actual_id)
        if existing is not None:
            if existing["command_kind"] != command_kind or existing["unit_id"] != self.current_unit:
                raise ValueError("one original effect identity names different owner effects")
            return actual_id, existing
        receipt = deep_freeze({
            "schema_version": "mathematical_research.participant_effect.v1",
            "operation_id": self.operation_id,
            "operation": self.request["operation"],
            "operation_request_sha256": self.request_sha256,
            "mission_id": self.mission_id,
            "binding": deep_thaw(self.binding),
            "effect_id": actual_id,
            "effect_ordinal": len(self._effects),
            "command_kind": command_kind,
            "unit_id": self.current_unit,
            "declared_units": deep_thaw(self.declared_units),
            "atomic_owner_effect": command_kind == "commit_scientific_context_publication",
        })
        self._effects[actual_id] = receipt
        return actual_id, receipt


_ACTIVE: ContextVar[ParticipantOperationScope | None] = ContextVar("rh_participant_operation", default=None)


@contextmanager
def participant_operation_scope(*, mission_id: str, operation_id: str,
                                binding: Mapping[str, Any], request: Mapping[str, Any]) -> Iterator[ParticipantOperationScope]:
    if _ACTIVE.get() is not None:
        raise ValueError("a scientific operation cannot silently nest another original operation")
    scope = ParticipantOperationScope(mission_id, operation_id, binding, request)
    token = _ACTIVE.set(scope)
    try:
        yield scope
    finally:
        _ACTIVE.reset(token)


def participant_command_id(suggested_id: str) -> str:
    """Use at owner-specific pre/post-commit readback as well as Store admission."""
    scope = _ACTIVE.get()
    return suggested_id if scope is None else scope.command_id(suggested_id)


def select_participant_operation_unit(unit_id: str) -> None:
    scope = _ACTIVE.get()
    if scope is None:
        return
    if unit_id not in {unit["unit_id"] for unit in scope.declared_units}:
        raise ValueError("scientific operation selected an undeclared request unit")
    scope.current_unit = unit_id


def bind_participant_effect(*, command_id: str, command_kind: str,
                            participant_authority: Mapping[str, Any] | None) -> tuple[str, Mapping[str, Any] | None]:
    scope = _ACTIVE.get()
    if scope is None:
        return command_id, None
    if participant_authority is None:
        raise ValueError("an original participant operation lost effect-time participant authority")
    return scope.effect(command_id, command_kind, participant_authority)


def discard_uncommitted_participant_effect(command_id: str, command_kind: str) -> None:
    """Release the most recent in-memory binding after its transaction rolled back."""
    scope = _ACTIVE.get()
    if scope is None:
        return
    identity = scope.command_id(command_id)
    if (not scope._effects or next(reversed(scope._effects)) != identity
            or scope._effects[identity]["command_kind"] != command_kind):
        raise ValueError("only the current uncommitted owner effect can be rebound")
    del scope._effects[identity]


def participant_effect_owner_references(*, writes: Sequence[Any], auxiliary_writes: Sequence[Any],
                                        evidence_head_advances: Sequence[Any]) -> tuple[Mapping[str, Any], ...]:
    """Expose exact owner locators from the already-issued Store projection.

    This is receipt navigation, not another semantic projection or authority
    source. It is called only by Store with its actual typed write objects; the
    existing transaction validates those objects and their resulting effects.
    """
    references: dict[bytes, Mapping[str, Any]] = {}

    def keep(reference: Mapping[str, Any]) -> None:
        references.setdefault(canonical_json_bytes(reference), deep_freeze(reference))

    for write in writes:
        keep({"kind": write.object_id.kind.value, "identity": write.object_id.value,
              "revision": 1 if write.expected_revision is None else write.expected_revision + 1,
              "payload_sha256": _digest(write.payload)})
    for advance in evidence_head_advances:
        keep({"kind": "evidence", "identity": advance.evidence_id,
              "revision": advance.target_revision, "payload_sha256": advance.target_payload_digest})
    for write in auxiliary_writes:
        values = write.values
        if write.table.value == "raw_capture":
            keep({"kind": "capture", "identity": values["capture_id"], "revision": 1})
        elif write.table.value == "raw_capture_artifact":
            keep({"kind": "capture-artifact", "identity": values["capture_id"] + "#" + str(values["ordinal"]),
                  "revision": 1, "blob_sha256": values["blob_sha256"]})
        elif write.table.value == "capture_scope_annotation_revision":
            keep({"kind": "capture-annotation", "identity": values["annotation_id"],
                  "revision": values["revision"], "payload_sha256": values["payload_digest"]})
    return tuple(references.values())


class OriginalParticipantOperationAlreadyEffective(ValueError):
    def __init__(self, recovery: Mapping[str, Any]):
        super().__init__("Original scientific operation already has committed effects; recover its exact outcome instead of re-executing it")
        self.recovery = deep_freeze(deep_thaw(recovery))


def execute_original_participant_operation(*, store: Any, mission_id: str,
                                          operation_id: str, binding: Mapping[str, Any],
                                          request: Mapping[str, Any], execute: Callable[[], Any]) -> Any:
    """Guard before mutable owner resolution, not merely before a second commit.

    Host intent custody controls dispatch of an operation with no committed
    effect. This function does not declare absence a failure or request a retry.
    """
    scope = ParticipantOperationScope(mission_id, operation_id, binding, request)
    original = store.read_mission_participant_operation(
        mission_id=mission_id, operation_id=operation_id, binding=binding)
    if original.get("state") != "no_committed_effects":
        if (original.get("operation_request_sha256") != scope.request_sha256
                or canonical_json_bytes(original.get("original_binding")) != canonical_json_bytes(scope.binding)):
            raise ValueError("operation ID was already used by a different original participant request")
        raise OriginalParticipantOperationAlreadyEffective(original)
    with participant_operation_scope(mission_id=mission_id, operation_id=operation_id,
                                     binding=binding, request=request):
        return execute()


def recover_participant_effects(*, mission_id: str, operation_id: str,
                               authenticated_effects: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Project validated existing journal outcomes without inventing a reply.

    The Store must authenticate every supplied envelope and authorize the
    current reader against the original participant. No physical reads or
    scientific mutations occur here. Missing effects are not labeled failed,
    rejected or unattempted: only the retained complete Host response or actual
    operation evidence can establish those dispositions.
    """
    prefix = operation_command_prefix(mission_id, operation_id)
    effects = []
    origin = None
    ordinals: set[int] = set()
    for entry in authenticated_effects:
        receipt = entry.get("participant_operation")
        if not isinstance(receipt, Mapping):
            raise ValueError("committed effect has no original participant receipt")
        identity = entry.get("command_id")
        if (not isinstance(identity, str) or not identity.startswith(prefix)
                or not _HEX.fullmatch(identity[len(prefix):])
                or receipt.get("effect_id") != identity
                or receipt.get("operation_id") != operation_id
                or receipt.get("mission_id") != mission_id
                or receipt.get("schema_version") != "mathematical_research.participant_effect.v1"):
            raise ValueError("committed effect differs from the requested original operation")
        ordinal = receipt.get("effect_ordinal")
        if type(ordinal) is not int or ordinal < 0 or ordinal in ordinals:
            raise ValueError("original operation has inconsistent effect ordinals")
        ordinals.add(ordinal)
        current_origin = {key: deep_thaw(receipt[key]) for key in (
            "operation", "operation_request_sha256", "binding", "declared_units")}
        if origin is None:
            origin = current_origin
        elif canonical_json_bytes(origin) != canonical_json_bytes(current_origin):
            raise ValueError("original operation effects disagree about their request or authorship")
        if receipt.get("unit_id") not in {unit["unit_id"] for unit in origin["declared_units"]}:
            raise ValueError("original effect has an undeclared unit")
        effects.append(deep_thaw(entry))
    effects.sort(key=lambda entry: entry["participant_operation"]["effect_ordinal"])
    return deep_freeze({
        "schema_version": "mathematical_research.participant_original_operation.v1",
        "mission_id": mission_id, "operation_id": operation_id,
        "state": "effects_recorded" if effects else "no_committed_effects",
        "operation": None if origin is None else origin["operation"],
        "operation_request_sha256": None if origin is None else origin["operation_request_sha256"],
        "original_binding": None if origin is None else origin["binding"],
        "effects": effects,
        "units": [] if origin is None else [{
            **unit,
            "effect_ids": [effect["command_id"] for effect in effects
                           if effect["participant_operation"]["unit_id"] == unit["unit_id"]],
            "disposition": "committed_effects_recorded" if any(
                effect["participant_operation"]["unit_id"] == unit["unit_id"] for effect in effects
            ) else "no_committed_effect_recorded",
        } for unit in origin["declared_units"]],
        "complete_semantic_response": None,
        "complete_semantic_response_owner": "Host original operation response custody",
        "unrecorded_effect_disposition": "unknown; absence does not distinguish rejected, unattempted or unresolved work",
        "may_reexecute_original_request": False,
    })
