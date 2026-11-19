"""Pure, exact conversion plan for the inactive Mission ``.6`` successor."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping

from .json_support import canonical_json_bytes
from .mission_owner import LEGACY_MISSION_PURPOSE, successor_mission_contract


CONVERSION_CONTRACT = "mathematical_research.dot6_successor_conversion.v1"
DOT6_SOURCE_CONTRACT = "mission.example.rh.fixture6.source.v1"
DOT6_TARGET_CONTRACT = "mission.example.rh.fixture6.successor.v1"
DOT6_MISSION_ID = "mission.example.rh.fixture6"
DOT6_PROJECT_ID = "project.riemann_hypothesis"
DOT6_OBSOLETE_BRANCH_ID = "branch.rh.primary.6"
DOT6_OBSOLETE_STRATEGY_ID = "strategy.rh.primary.6"
DOT6_SUCCESSOR_STRATEGY_ID = "strategy.rh.mission-wide.6"
NEUTRAL_STRATEGY_INTEGRATED_COMPARISON = (
    "Run one genuine source-grounded opening investigation of a current unresolved "
    "RH frontier question. Use a real public mathematical source, a useful "
    "deterministic computation, and an independent delegated check as distinct "
    "inputs; interpret and synthesize only the exact decision consequences and "
    "limitations they support."
)
OPENING_SMOKE_SELECTED_BET = (
    "Investigate one current unresolved RH frontier question through a real public "
    "source lookup, a deterministic computation that can materially change the "
    "assessment, and an independent delegated check of the source applicability, "
    "calculation, or inference. Preserve the actual material, interpret it without "
    "inventing Evidence, and synthesize the joint consequence for the frontier."
)
OPENING_SMOKE_DISCRIMINATOR = (
    "The source, computation, and independent check have each produced inspectable "
    "material whose exact scope and limitations are interpreted together into a "
    "truthful next mathematical decision, whether the result advances, redirects, "
    "or leaves the frontier unchanged."
)
OPENING_RESEARCH_HANDOFF_CONDITION = (
    "After the selected source, computation, and independent check have produced "
    "inspectable material and their exact decision consequences and limitations have "
    "been interpreted and synthesized, record the current Strategy and checkpoint. "
    "Researchers author mission_continuation=continue whenever productive research remains, "
    "or closeout only for a genuine Mission-wide semantic decision; they do not control "
    "runtime pause or suspension. A failed process, tool route, formal Attempt, or "
    "temporarily unavailable capability changes neither the mathematical bet nor Strategy; "
    "preserve that exact operational failure, retry only after a material correction, and continue "
    "unaffected work. Elapsed time, a collaboration wait timeout, a currently unfinished "
    "worker, provider-usage telemetry, worker count, or a desire to finish the epoch is "
    "also not a Strategy reconsideration fact."
)

_OWNER_KINDS = frozenset(
    {"mission", "branch", "strategy", "context", "session", "candidate", "evidence"}
)


class SuccessorConversionError(ValueError):
    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location


def _reject(code: str, location: str, message: str) -> SuccessorConversionError:
    return SuccessorConversionError(code, location, message)


def _require_text(value: object, location: str) -> None:
    if type(value) is not str or not value.strip():
        raise _reject("text_required", location, "must be nonblank text")


def _require_digest(value: object, location: str) -> None:
    if type(value) is not str or len(value) != 64 or any(
        character not in "0123456789abcdef" for character in value
    ):
        raise _reject("digest_invalid", location, "must be a lowercase SHA-256 digest")


def _require_git_sha(value: object, location: str) -> None:
    if type(value) is not str or len(value) != 40 or any(
        character not in "0123456789abcdef" for character in value
    ):
        raise _reject("git_sha_invalid", location, "must be an exact lowercase Git SHA")


def _freeze_json(value: Any, location: str = "payload") -> Any:
    """Copy JSON-like data into immutable containers without importing runtime owners."""

    if isinstance(value, Mapping):
        frozen: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError(f"{location} requires string object keys")
            frozen[key] = _freeze_json(item, f"{location}.{key}")
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(
            _freeze_json(item, f"{location}[{index}]")
            for index, item in enumerate(value)
        )
    if value is None or type(value) in {str, int, float, bool}:
        return value
    raise TypeError(f"{location} contains a non-JSON value")


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_json(item) for item in value]
    return value


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


@dataclass(frozen=True, slots=True, order=True)
class OwnerRevisionRef:
    kind: str
    object_id: str
    revision: int
    payload_digest: str

    def __post_init__(self) -> None:
        if self.kind not in _OWNER_KINDS:
            raise _reject("owner_kind_invalid", "owner.kind", "is not a known owner kind")
        _require_text(self.object_id, "owner.object_id")
        if type(self.revision) is not int or self.revision < 1:
            raise _reject("revision_invalid", "owner.revision", "must be positive")
        _require_digest(self.payload_digest, "owner.payload_digest")

    @property
    def identity(self) -> tuple[str, str]:
        return (self.kind, self.object_id)

    def to_payload(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "object_id": self.object_id,
            "revision": self.revision,
            "payload_digest": self.payload_digest,
        }


@dataclass(frozen=True, slots=True)
class SuccessorSourceState:
    source_contract: str
    source_release: str
    project_id: str
    mission_id: str
    source_root_digest: str
    owner_heads: tuple[OwnerRevisionRef, ...]
    occupied_strategy_ids: tuple[str, ...]
    mission_payload: Mapping[str, Any]
    digest_sha256: str = field(init=False)

    def __post_init__(self) -> None:
        if self.source_contract != DOT6_SOURCE_CONTRACT:
            raise _reject(
                "source_contract_invalid",
                "source.source_contract",
                f"must equal {DOT6_SOURCE_CONTRACT!r}",
            )
        _require_git_sha(self.source_release, "source.source_release")
        if self.project_id != DOT6_PROJECT_ID:
            raise _reject(
                "source_project_invalid",
                "source.project_id",
                f"must equal {DOT6_PROJECT_ID!r}",
            )
        if self.mission_id != DOT6_MISSION_ID:
            raise _reject(
                "source_mission_invalid",
                "source.mission_id",
                f"must equal {DOT6_MISSION_ID!r}",
            )
        _require_digest(self.source_root_digest, "source.source_root_digest")
        if any(type(item) is not OwnerRevisionRef for item in self.owner_heads):
            raise TypeError("owner_heads require exact OwnerRevisionRef values")
        heads = tuple(sorted(self.owner_heads))
        if len({item.identity for item in heads}) != len(heads):
            raise _reject(
                "source_head_ambiguous",
                "source.owner_heads",
                "contains a duplicate head identity",
            )
        mission_heads = tuple(item for item in heads if item.kind == "mission")
        if len(mission_heads) != 1 or mission_heads[0].object_id != DOT6_MISSION_ID:
            raise _reject(
                "source_mission_ambiguous",
                "source.owner_heads",
                "must contain exactly the .6 Mission head",
            )
        strategy_heads = tuple(item for item in heads if item.kind == "strategy")
        if len(strategy_heads) != 1 or strategy_heads[0].object_id != DOT6_OBSOLETE_STRATEGY_ID:
            raise _reject(
                "source_strategy_ambiguous",
                "source.owner_heads",
                "must contain exactly the legacy .6 Strategy placeholder head",
            )
        if not any(
            item.kind == "branch" and item.object_id == DOT6_OBSOLETE_BRANCH_ID
            for item in heads
        ):
            raise _reject(
                "source_branch_placeholder_missing",
                "source.owner_heads",
                "does not contain the legacy .6 Branch placeholder head",
            )
        if any(
            type(item) is not str or not item.strip()
            for item in self.occupied_strategy_ids
        ):
            raise TypeError("occupied_strategy_ids require nonblank strings")
        occupied = tuple(sorted(self.occupied_strategy_ids))
        if len(set(occupied)) != len(occupied):
            raise _reject(
                "source_strategy_identity_ambiguous",
                "source.occupied_strategy_ids",
                "contains a duplicate Strategy identity",
            )
        if DOT6_OBSOLETE_STRATEGY_ID not in occupied:
            raise _reject(
                "source_strategy_identity_missing",
                "source.occupied_strategy_ids",
                "does not include the current legacy Strategy identity",
            )
        if not isinstance(self.mission_payload, Mapping):
            raise TypeError("source Mission payload must be a mapping")
        mission_payload = _freeze_json(self.mission_payload, "source.mission_payload")
        mission_head = mission_heads[0]
        if mission_payload.get("mission_id") != DOT6_MISSION_ID:
            raise _reject(
                "source_mission_payload_invalid",
                "source.mission_payload.mission_id",
                "does not bind the exact .6 Mission identity",
            )
        if (
            type(mission_payload.get("revision")) is not int
            or mission_payload.get("revision") != mission_head.revision
        ):
            raise _reject(
                "source_mission_payload_invalid",
                "source.mission_payload.revision",
                "does not bind the exact current Mission revision",
            )
        if mission_payload.get("project_id") != DOT6_PROJECT_ID:
            raise _reject(
                "source_mission_payload_invalid",
                "source.mission_payload.project_id",
                "does not bind the exact RH project",
            )
        if mission_payload.get("strategy_ids") != (DOT6_OBSOLETE_STRATEGY_ID,):
            raise _reject(
                "source_mission_payload_invalid",
                "source.mission_payload.strategy_ids",
                "does not bind only the current legacy Strategy placeholder",
            )
        if _digest(mission_payload) != mission_head.payload_digest:
            raise _reject(
                "source_mission_payload_digest_mismatch",
                "source.mission_payload",
                "does not match the exact Mission head payload digest",
            )
        object.__setattr__(self, "owner_heads", heads)
        object.__setattr__(self, "occupied_strategy_ids", occupied)
        object.__setattr__(self, "mission_payload", mission_payload)
        object.__setattr__(self, "digest_sha256", _digest(self.body_payload()))

    def body_payload(self) -> dict[str, object]:
        return {
            "source_contract": self.source_contract,
            "source_release": self.source_release,
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "source_root_digest": self.source_root_digest,
            "owner_heads": [item.to_payload() for item in self.owner_heads],
            "occupied_strategy_ids": list(self.occupied_strategy_ids),
            "mission_payload": _thaw_json(self.mission_payload),
        }


@dataclass(frozen=True, slots=True)
class SuccessorTargetSpec:
    target_release: str
    expected_source_digest: str
    obsolete_heads: tuple[OwnerRevisionRef, ...]
    target_contract: str = field(init=False, default=DOT6_TARGET_CONTRACT)
    digest_sha256: str = field(init=False)

    def __post_init__(self) -> None:
        _require_git_sha(self.target_release, "target.target_release")
        _require_digest(self.expected_source_digest, "target.expected_source_digest")
        if any(type(item) is not OwnerRevisionRef for item in self.obsolete_heads):
            raise TypeError("obsolete heads require exact OwnerRevisionRef values")
        obsolete = tuple(sorted(self.obsolete_heads))
        expected_identities = {
            ("branch", DOT6_OBSOLETE_BRANCH_ID),
            ("strategy", DOT6_OBSOLETE_STRATEGY_ID),
        }
        if len(obsolete) != 2 or {item.identity for item in obsolete} != expected_identities:
            raise _reject(
                "obsolete_head_set_invalid",
                "target.obsolete_heads",
                "must contain exactly the two legacy .6 placeholder heads",
            )
        object.__setattr__(self, "obsolete_heads", obsolete)
        object.__setattr__(self, "digest_sha256", _digest(self.body_payload()))

    def body_payload(self) -> dict[str, object]:
        return {
            "target_contract": self.target_contract,
            "target_release": self.target_release,
            "expected_source_digest": self.expected_source_digest,
            "obsolete_heads": [item.to_payload() for item in self.obsolete_heads],
        }


@dataclass(frozen=True, slots=True)
class AppendedRevision:
    kind: str
    object_id: str
    revision: int
    predecessor: OwnerRevisionRef | None
    payload: Mapping[str, Any]
    payload_digest: str

    def __post_init__(self) -> None:
        if self.kind not in {"mission", "strategy"}:
            raise _reject("appended_kind_invalid", "appended.kind", "is not appendable here")
        _require_text(self.object_id, "appended.object_id")
        if type(self.revision) is not int or self.revision < 1:
            raise _reject("revision_invalid", "appended.revision", "must be positive")
        if self.predecessor is not None and type(self.predecessor) is not OwnerRevisionRef:
            raise TypeError("appended predecessor requires an exact OwnerRevisionRef")
        if not isinstance(self.payload, Mapping):
            raise TypeError("appended payload must be a mapping")
        payload = _freeze_json(self.payload, "appended.payload")
        _require_digest(self.payload_digest, "appended.payload_digest")
        if _digest(payload) != self.payload_digest:
            raise _reject(
                "appended_payload_digest_mismatch",
                "appended.payload_digest",
                "does not match the appended payload",
            )
        object.__setattr__(self, "payload", payload)

    def to_payload(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "object_id": self.object_id,
            "revision": self.revision,
            "predecessor": (
                None if self.predecessor is None else self.predecessor.to_payload()
            ),
            "payload": _thaw_json(self.payload),
            "payload_digest": self.payload_digest,
        }


@dataclass(frozen=True, slots=True)
class SuccessorConversionResult:
    """Ephemeral plan consumed directly by the later specialized upgrader."""

    source_digest: str
    target_digest: str
    appended_revisions: tuple[AppendedRevision, ...]
    retired_heads: tuple[OwnerRevisionRef, ...]
    resulting_heads: tuple[OwnerRevisionRef, ...]
    projection: Mapping[str, Any]
    digest_sha256: str = field(init=False)

    def __post_init__(self) -> None:
        projection = _freeze_json(self.projection, "projection")
        object.__setattr__(self, "projection", projection)
        object.__setattr__(self, "digest_sha256", _digest(self.body_payload()))

    def body_payload(self) -> dict[str, object]:
        return {
            "conversion_contract": CONVERSION_CONTRACT,
            "source_digest": self.source_digest,
            "target_digest": self.target_digest,
            "appended_revisions": [item.to_payload() for item in self.appended_revisions],
            "retired_heads": [item.to_payload() for item in self.retired_heads],
            "resulting_heads": [item.to_payload() for item in self.resulting_heads],
            "projection": _thaw_json(self.projection),
        }

    def to_payload(self) -> dict[str, object]:
        return {**self.body_payload(), "digest_sha256": self.digest_sha256}


def convert_dot6_successor(
    source: SuccessorSourceState,
    target: SuccessorTargetSpec,
) -> SuccessorConversionResult:
    """Construct the exact successor plan without any write capability."""

    if type(source) is not SuccessorSourceState or type(target) is not SuccessorTargetSpec:
        raise TypeError("conversion requires exact frozen source and target specifications")
    if target.expected_source_digest != source.digest_sha256:
        raise _reject(
            "source_binding_changed",
            "target.expected_source_digest",
            "does not bind the exact source state",
        )
    source_heads = {item.identity: item for item in source.owner_heads}
    mission_head = source_heads[("mission", DOT6_MISSION_ID)]
    for obsolete in target.obsolete_heads:
        if source_heads.get(obsolete.identity) != obsolete:
            raise _reject(
                "obsolete_head_binding_changed",
                "target.obsolete_heads",
                "does not match the exact source placeholder head",
            )
    if DOT6_SUCCESSOR_STRATEGY_ID in source.occupied_strategy_ids:
        raise _reject(
            "target_strategy_collision",
            "successor.strategy_id",
            "already exists in source history",
        )

    mission_payload = _thaw_json(source.mission_payload)
    mission_payload["revision"] = mission_head.revision + 1
    mission_payload["strategy_ids"] = [DOT6_SUCCESSOR_STRATEGY_ID]
    # This exact conversion predates the participant handoff and scientific-purpose revision.
    mission_payload["execution_policy"] = _thaw_json(successor_mission_contract()["execution_policy"])
    mission_payload["purpose"] = _thaw_json(LEGACY_MISSION_PURPOSE)
    mission_payload = _freeze_json(mission_payload, "successor.mission_payload")
    strategy_document = {
        "schema_version": 1,
        "kind": "mission_strategy",
        "project_id": DOT6_PROJECT_ID,
        "mission_id": DOT6_MISSION_ID,
        "strategy_id": DOT6_SUCCESSOR_STRATEGY_ID,
        "mission_continuation": "continue",
        "integrated_comparison": NEUTRAL_STRATEGY_INTEGRATED_COMPARISON,
        "causal_inputs": [],
        "serious_opportunities": [],
        "selected_bets": [
            {
                "bet": OPENING_SMOKE_SELECTED_BET,
                "discriminator": OPENING_SMOKE_DISCRIMINATOR,
                "owner_refs": [],
            }
        ],
        "attention_actions": [],
        "context_treatment": [],
        "creativity_treatment": [],
        "reconsideration_conditions": [
            {
                "condition": OPENING_RESEARCH_HANDOFF_CONDITION,
                "owner_refs": [],
            }
        ],
        "reversal_conditions": [],
        "revival_conditions": [],
        "owner_refs": [],
    }
    strategy_payload = _freeze_json(
        strategy_document,
        "successor.strategy_payload",
    )
    appended = (
        AppendedRevision(
            kind="mission",
            object_id=DOT6_MISSION_ID,
            revision=mission_head.revision + 1,
            predecessor=mission_head,
            payload=mission_payload,
            payload_digest=_digest(mission_payload),
        ),
        AppendedRevision(
            kind="strategy",
            object_id=DOT6_SUCCESSOR_STRATEGY_ID,
            revision=1,
            predecessor=None,
            payload=strategy_payload,
            payload_digest=_digest(strategy_payload),
        ),
    )
    retired_identities = {item.identity for item in target.obsolete_heads}
    resulting = [
        item
        for item in source.owner_heads
        if item.identity not in retired_identities and item.identity != mission_head.identity
    ]
    resulting.extend(
        OwnerRevisionRef(item.kind, item.object_id, item.revision, item.payload_digest)
        for item in appended
    )
    resulting_heads = tuple(sorted(resulting))
    if len({item.identity for item in resulting_heads}) != len(resulting_heads):
        raise _reject(
            "resulting_head_collision",
            "resulting_heads",
            "contains a duplicate owner identity",
        )
    if tuple(item.object_id for item in resulting_heads if item.kind == "strategy") != (
        DOT6_SUCCESSOR_STRATEGY_ID,
    ):
        raise _reject(
            "resulting_strategy_ambiguous",
            "resulting_heads",
            "must contain exactly the neutral Mission-wide Strategy",
        )
    projection = {
        "kind": "rebuildable_successor_owner_projection",
        "project_id": DOT6_PROJECT_ID,
        "mission_id": DOT6_MISSION_ID,
        "target_contract": DOT6_TARGET_CONTRACT,
        "target_release": target.target_release,
        "heads": [item.to_payload() for item in resulting_heads],
    }
    return SuccessorConversionResult(
        source_digest=source.digest_sha256,
        target_digest=target.digest_sha256,
        appended_revisions=appended,
        retired_heads=target.obsolete_heads,
        resulting_heads=resulting_heads,
        projection=projection,
    )


__all__ = [
    "AppendedRevision",
    "CONVERSION_CONTRACT",
    "DOT6_MISSION_ID",
    "DOT6_OBSOLETE_BRANCH_ID",
    "DOT6_OBSOLETE_STRATEGY_ID",
    "DOT6_PROJECT_ID",
    "DOT6_SOURCE_CONTRACT",
    "DOT6_SUCCESSOR_STRATEGY_ID",
    "DOT6_TARGET_CONTRACT",
    "NEUTRAL_STRATEGY_INTEGRATED_COMPARISON",
    "OPENING_SMOKE_DISCRIMINATOR",
    "OPENING_SMOKE_SELECTED_BET",
    "OPENING_RESEARCH_HANDOFF_CONDITION",
    "OwnerRevisionRef",
    "SuccessorConversionError",
    "SuccessorConversionResult",
    "SuccessorSourceState",
    "SuccessorTargetSpec",
    "convert_dot6_successor",
]
