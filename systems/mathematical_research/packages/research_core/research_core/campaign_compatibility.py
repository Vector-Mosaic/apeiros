"""One-way, read-only Campaign-v4 compatibility observation.

Campaign v4 remains the sole live coordinator.  This module can observe and
replay its complete control document, render an explicitly ineffective shadow,
and report divergence.  It cannot mutate Campaign state, infer a mathematical
Branch, authorize a Mission, or launch work.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .campaign_contract import ALLOWED_STATUSES, CAMPAIGN_KIND, CAMPAIGN_SCHEMA_VERSION
from .historical_replay import compare_json_pointer_delta
from .json_support import canonical_json_bytes
from .research_model import (
    LegacyCampaignSnapshot,
    OperationFailure,
    OperationResult,
    deep_freeze,
    deep_thaw,
)


CAMPAIGN_COMPATIBILITY_VERSION = 1


@dataclass(frozen=True, slots=True)
class CampaignFieldMapping:
    source_pointer: str
    observation_pointer: str
    value_sha256: str
    semantic_role: str

    def to_mapping(self) -> dict[str, str]:
        return {
            "source_pointer": self.source_pointer,
            "observation_pointer": self.observation_pointer,
            "value_sha256": self.value_sha256,
            "semantic_role": self.semantic_role,
        }


@dataclass(frozen=True, slots=True)
class CampaignObservation:
    compatibility_version: int
    source_class: str
    campaign_sha256: str
    protocol_sha256: str
    canonical_state_sha256: str
    control: Mapping[str, Any]
    field_mappings: tuple[CampaignFieldMapping, ...]
    shadow_mission: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "control", deep_freeze(self.control))
        object.__setattr__(self, "field_mappings", tuple(self.field_mappings))
        object.__setattr__(self, "shadow_mission", deep_freeze(self.shadow_mission))
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.to_mapping())):
            raise ValueError("Campaign observation digest does not match its projection")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "compatibility_version": self.compatibility_version,
            "source_class": self.source_class,
            "campaign_sha256": self.campaign_sha256,
            "protocol_sha256": self.protocol_sha256,
            "canonical_state_sha256": self.canonical_state_sha256,
            "control": deep_thaw(self.control),
            "field_mappings": [item.to_mapping() for item in self.field_mappings],
            "shadow_mission": deep_thaw(self.shadow_mission),
            "mathematical_effect": "none",
        }


@dataclass(frozen=True, slots=True)
class CampaignDivergence:
    equal: bool
    changed_pointers: tuple[str, ...]
    details: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", tuple(deep_freeze(item) for item in self.details))


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _valid_sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _encode_pointer_segment(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _leaf_pointers(value: Any, pointer: str = "") -> tuple[tuple[str, Any], ...]:
    """Enumerate every semantic leaf, including empty containers."""

    result: list[tuple[str, Any]] = []
    if isinstance(value, Mapping):
        if not value:
            return ((pointer, {}),)
        for key in sorted(value):
            child = f"{pointer}/{_encode_pointer_segment(str(key))}"
            result.extend(_leaf_pointers(value[key], child))
        return tuple(result)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if not value:
            return ((pointer, []),)
        for index, item in enumerate(value):
            result.extend(_leaf_pointers(item, f"{pointer}/{index}"))
        return tuple(result)
    return ((pointer, value),)


def _semantic_role(pointer: str) -> str:
    if pointer.endswith("/branch_id") or "/branch_id/" in pointer:
        return "legacy_identifier_only_no_branch_inference"
    if pointer.endswith("/campaign_status"):
        return "legacy_coordinator_status_only"
    if pointer.endswith("/lanes") or "/lanes/" in pointer:
        return "legacy_lane_observation_only"
    return "legacy_campaign_observation_only"


def _observe_campaign_control(
    control: Mapping[str, Any],
    *,
    source_class: str,
    campaign_sha256: str,
    protocol_sha256: str,
    canonical_state_sha256: str,
) -> OperationResult[CampaignObservation]:
    """Observe a complete Campaign-v4 control mapping without modifying it."""

    before = canonical_json_bytes(control)
    if source_class not in {"live_canonical", "historical_fixture", "synthetic_fixture"}:
        return _failure(
            "campaign_compatibility_invalid",
            "source_class",
            "unsupported Campaign observation source class",
        )
    if control.get("campaign_schema_version") != CAMPAIGN_SCHEMA_VERSION:
        return _failure(
            "campaign_compatibility_invalid",
            "campaign_control.campaign_schema_version",
            "only Campaign schema version 4 can be observed",
        )
    if control.get("kind") != CAMPAIGN_KIND:
        return _failure(
            "campaign_compatibility_invalid",
            "campaign_control.kind",
            "unexpected Campaign kind",
        )
    if control.get("campaign_status") not in ALLOWED_STATUSES:
        return _failure(
            "campaign_compatibility_invalid",
            "campaign_control.campaign_status",
            "unsupported Campaign status",
        )
    for name, digest in (
        ("campaign_sha256", campaign_sha256),
        ("protocol_sha256", protocol_sha256),
        ("canonical_state_sha256", canonical_state_sha256),
    ):
        if not _valid_sha(digest):
            return _failure("campaign_compatibility_invalid", name, "must be a lowercase SHA-256")

    frozen_control = deep_freeze(deep_thaw(control))
    mappings = tuple(
        CampaignFieldMapping(
            source_pointer=pointer,
            observation_pointer=f"/legacy_campaign/control{pointer}",
            value_sha256=_sha256(canonical_json_bytes(value)),
            semantic_role=_semantic_role(pointer),
        )
        for pointer, value in _leaf_pointers(frozen_control)
    )
    shadow = MappingProxyType(
        {
            "kind": "campaign_v4_shadow_mission",
            "effective": False,
            "autonomous": False,
            "launch_allowed": False,
            "mutation_allowed": False,
            "authorization_ref": None,
            "branch_refs": (),
            "branch_inference": False,
            "observed_campaign_sha256": campaign_sha256,
            "campaign_status": control["campaign_status"],
            "coordination_owner": "campaign_v4",
            "mathematical_effect": "none",
        }
    )
    material = {
        "compatibility_version": CAMPAIGN_COMPATIBILITY_VERSION,
        "source_class": source_class,
        "campaign_sha256": campaign_sha256,
        "protocol_sha256": protocol_sha256,
        "canonical_state_sha256": canonical_state_sha256,
        "control": deep_thaw(frozen_control),
        "field_mappings": [item.to_mapping() for item in mappings],
        "shadow_mission": deep_thaw(shadow),
        "mathematical_effect": "none",
    }
    observation = CampaignObservation(
        compatibility_version=CAMPAIGN_COMPATIBILITY_VERSION,
        source_class=source_class,
        campaign_sha256=campaign_sha256,
        protocol_sha256=protocol_sha256,
        canonical_state_sha256=canonical_state_sha256,
        control=frozen_control,
        field_mappings=mappings,
        shadow_mission=shadow,
        digest_sha256=_sha256(canonical_json_bytes(material)),
    )
    if canonical_json_bytes(control) != before:
        return _failure(
            "campaign_compatibility_mutation",
            "campaign_control",
            "Campaign observation changed its source",
        )
    return OperationResult(
        value=observation,
        metrics={"mapped_leaf_count": len(mappings), "unmapped_leaf_count": 0},
    )


def observe_synthetic_campaign_control(
    control: Mapping[str, Any],
    *,
    source_class: str,
    campaign_sha256: str,
    protocol_sha256: str,
    canonical_state_sha256: str,
) -> OperationResult[CampaignObservation]:
    """Observe raw control only when it is explicitly a synthetic fixture."""

    if source_class != "synthetic_fixture":
        return _failure(
            "campaign_compatibility_authority",
            "source_class",
            "raw Campaign control observation is restricted to synthetic_fixture",
        )
    return _observe_campaign_control(
        control,
        source_class=source_class,
        campaign_sha256=campaign_sha256,
        protocol_sha256=protocol_sha256,
        canonical_state_sha256=canonical_state_sha256,
    )


def observe_campaign(snapshot: LegacyCampaignSnapshot) -> OperationResult[CampaignObservation]:
    """Observe one already validated same-baseline Campaign snapshot."""

    if not isinstance(snapshot, LegacyCampaignSnapshot):
        return _failure(
            "campaign_compatibility_invalid",
            "snapshot",
            "requires a validated LegacyCampaignSnapshot",
        )
    return _observe_campaign_control(
        snapshot.control,
        source_class=snapshot.canonical_snapshot.authority_vector.source_class.value,
        campaign_sha256=snapshot.campaign_sha256,
        protocol_sha256=snapshot.protocol_sha256,
        canonical_state_sha256=snapshot.canonical_snapshot.raw_sha256,
    )


def replay_campaign_observation(
    snapshot: LegacyCampaignSnapshot,
) -> OperationResult[CampaignObservation]:
    """Deterministically replay the same one-way observation."""

    return observe_campaign(snapshot)


def compare_campaign_observations(
    left: CampaignObservation, right: CampaignObservation
) -> CampaignDivergence:
    """Report exact control divergence without interpreting mathematical meaning."""

    deltas = compare_json_pointer_delta(left.control, right.control)
    binding_deltas: list[Mapping[str, Any]] = []
    for key in (
        "source_class",
        "campaign_sha256",
        "protocol_sha256",
        "canonical_state_sha256",
    ):
        if getattr(left, key) != getattr(right, key):
            binding_deltas.append(
                {
                    "pointer": f"/source_binding/{key}",
                    "change": "modified",
                    "identity": None,
                    "before_present": True,
                    "after_present": True,
                    "before": getattr(left, key),
                    "after": getattr(right, key),
                }
            )
    details = tuple(binding_deltas) + tuple(item.to_mapping() for item in deltas)
    changed_pointers = tuple(item["pointer"] for item in details)
    return CampaignDivergence(
        equal=not details,
        changed_pointers=changed_pointers,
        details=details,
    )
