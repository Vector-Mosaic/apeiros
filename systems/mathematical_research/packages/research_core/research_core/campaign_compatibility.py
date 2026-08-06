"""One-way, read-only Campaign-v4 compatibility observation.

Campaign v4 remains the sole live coordinator.  This module can observe and
replay its complete control document, render an explicitly ineffective shadow,
and report divergence.  It cannot mutate Campaign state, infer a mathematical
Branch, authorize a Mission, or launch work.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .campaign_contract import ALLOWED_STATUSES, CAMPAIGN_KIND, CAMPAIGN_SCHEMA_VERSION
from .historical_replay import compare_json_pointer_delta
from .json_support import canonical_json_bytes, loads_strict_json_object
from .observability import (
    NOOP_WORKSPACE_OBSERVER,
    EventKind,
    ObservationEnvironment,
    ObservationLevel,
    WorkspaceObserver,
    emit_event_safely,
)
from .research_model import (
    LegacyCampaignSnapshot,
    OperationFailure,
    OperationResult,
    deep_freeze,
    deep_thaw,
)


CAMPAIGN_COMPATIBILITY_VERSION = 1
CARD11_CAMPAIGN_COMPATIBILITY_VERSION = 2
HISTORICAL_CAMPAIGN_CORPUS_VERSION = 1
_HISTORICAL_FIXTURE_CONSTRUCTION_TOKEN = object()
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_REFERENCE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:@-]{2,255}$")
_CARD11_FIELD_DISPOSITIONS = frozenset(
    {"projected", "reference_only", "inapplicable_idle"}
)
_CARD11_BINDING_KEYS = frozenset(
    {
        "campaign_source_path",
        "protocol_source_path",
        "pushed_commit",
        "campaign_schema_version",
        "campaign_status",
        "canonical_authority_digest",
        "canonical_project_ref",
        "campaign_project_ref",
        "source_blob_sha256",
        "administrative_evidence_ref",
        "administrative_closure_ref",
        "administrative_closure_sha256",
    }
)


@dataclass(frozen=True, slots=True)
class CampaignFieldMapping:
    source_pointer: str
    observation_pointer: str
    value_sha256: str
    semantic_role: str
    disposition: str | None = None

    def to_mapping(self) -> dict[str, str]:
        value = {
            "source_pointer": self.source_pointer,
            "observation_pointer": self.observation_pointer,
            "value_sha256": self.value_sha256,
            "semantic_role": self.semantic_role,
        }
        if self.disposition is not None:
            value["disposition"] = self.disposition
        return value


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
    card11_binding: Mapping[str, Any] | None = None
    canonical_effect: str = "none"
    coordination_effect: str = "none"
    mathematical_effect: str = "none"

    def __post_init__(self) -> None:
        object.__setattr__(self, "control", deep_freeze(self.control))
        object.__setattr__(self, "field_mappings", tuple(self.field_mappings))
        object.__setattr__(self, "shadow_mission", deep_freeze(self.shadow_mission))
        if self.card11_binding is not None:
            object.__setattr__(
                self,
                "card11_binding",
                deep_freeze(self.card11_binding),
            )
        if self.compatibility_version == CAMPAIGN_COMPATIBILITY_VERSION:
            if self.card11_binding is not None or any(
                item.disposition is not None for item in self.field_mappings
            ):
                raise ValueError("Campaign compatibility v1 cannot carry Card-11 fields")
        elif self.compatibility_version == CARD11_CAMPAIGN_COMPATIBILITY_VERSION:
            if self.source_class != "live_canonical":
                raise ValueError("Card-11 Campaign observations require the live canonical source")
            if self.card11_binding is None:
                raise ValueError("Card-11 Campaign observation binding is absent")
            _validate_card11_binding(self.card11_binding)
            if not self.field_mappings or any(
                item.disposition not in _CARD11_FIELD_DISPOSITIONS
                for item in self.field_mappings
            ):
                raise ValueError("every Card-11 Campaign leaf requires one closed disposition")
        else:
            raise ValueError("unsupported Campaign compatibility version")
        if (
            self.canonical_effect != "none"
            or self.coordination_effect != "none"
            or self.mathematical_effect != "none"
        ):
            raise ValueError("Campaign observations cannot claim an effect")
        if self.digest_sha256 != _sha256(canonical_json_bytes(self.to_mapping())):
            raise ValueError("Campaign observation digest does not match its projection")

    def to_mapping(self) -> dict[str, Any]:
        value = {
            "compatibility_version": self.compatibility_version,
            "source_class": self.source_class,
            "campaign_sha256": self.campaign_sha256,
            "protocol_sha256": self.protocol_sha256,
            "canonical_state_sha256": self.canonical_state_sha256,
            "control": deep_thaw(self.control),
            "field_mappings": [item.to_mapping() for item in self.field_mappings],
            "shadow_mission": deep_thaw(self.shadow_mission),
            "mathematical_effect": self.mathematical_effect,
        }
        if self.compatibility_version == CARD11_CAMPAIGN_COMPATIBILITY_VERSION:
            value.update(
                {
                    "card11_binding": deep_thaw(self.card11_binding),
                    "canonical_effect": self.canonical_effect,
                    "coordination_effect": self.coordination_effect,
                }
            )
        return value


@dataclass(frozen=True, slots=True)
class CampaignDivergence:
    equal: bool
    changed_pointers: tuple[str, ...]
    details: tuple[Mapping[str, Any], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", tuple(deep_freeze(item) for item in self.details))


@dataclass(frozen=True, slots=True)
class HistoricalCampaignFixture:
    """One immutable, proof-neutral Campaign-v4 control captured from Git history."""

    fixture_id: str
    source_commit: str
    campaign_sha256: str
    protocol_sha256: str
    canonical_state_sha256: str
    control_canonical_sha256: str
    control: Mapping[str, Any]
    _construction_token: object | None = None

    def __post_init__(self) -> None:
        if self._construction_token is not _HISTORICAL_FIXTURE_CONSTRUCTION_TOKEN:
            raise ValueError("historical Campaign fixtures must be loaded from bound corpus bytes")
        if not isinstance(self.fixture_id, str) or not self.fixture_id.startswith(
            "campaign.v4."
        ):
            raise ValueError("historical Campaign fixture_id is not in the closed namespace")
        if not _COMMIT_RE.fullmatch(self.source_commit):
            raise ValueError("historical Campaign source_commit must be a full Git object ID")
        for label, digest in (
            ("campaign_sha256", self.campaign_sha256),
            ("protocol_sha256", self.protocol_sha256),
            ("canonical_state_sha256", self.canonical_state_sha256),
            ("control_canonical_sha256", self.control_canonical_sha256),
        ):
            if not _valid_sha(digest):
                raise ValueError(f"historical Campaign {label} must be a lowercase SHA-256")
        if self.control_canonical_sha256 != _sha256(canonical_json_bytes(self.control)):
            raise ValueError("historical Campaign control digest does not match its bytes")
        object.__setattr__(self, "control", deep_freeze(deep_thaw(self.control)))


@dataclass(frozen=True, slots=True)
class HistoricalCampaignCorpus:
    """Digest-bound collection used only for deterministic compatibility replay."""

    corpus_version: int
    source_class: str
    fixtures: tuple[HistoricalCampaignFixture, ...]
    corpus_sha256: str

    def __post_init__(self) -> None:
        if self.corpus_version != HISTORICAL_CAMPAIGN_CORPUS_VERSION:
            raise ValueError("unsupported historical Campaign corpus version")
        if self.source_class != "historical_fixture":
            raise ValueError("historical Campaign corpus cannot claim live authority")
        if len(self.fixtures) < 2:
            raise ValueError("historical Campaign corpus requires materially distinct controls")
        fixture_ids = tuple(item.fixture_id for item in self.fixtures)
        if len(set(fixture_ids)) != len(fixture_ids):
            raise ValueError("historical Campaign fixture identities cannot repeat")
        if len({item.control_canonical_sha256 for item in self.fixtures}) != len(
            self.fixtures
        ):
            raise ValueError("historical Campaign controls must be materially distinct")
        if not _valid_sha(self.corpus_sha256):
            raise ValueError("historical Campaign corpus digest is invalid")


def load_historical_campaign_corpus(
    raw: bytes, *, expected_corpus_sha256: str
) -> HistoricalCampaignCorpus:
    """Strictly load one caller-byte-bound historical corpus without live authority."""

    if not isinstance(raw, bytes):
        raise TypeError("historical Campaign corpus must be exact bytes")
    if not _valid_sha(expected_corpus_sha256):
        raise ValueError("expected historical Campaign corpus digest is invalid")
    actual_sha256 = _sha256(raw)
    if actual_sha256 != expected_corpus_sha256:
        raise ValueError("historical Campaign corpus bytes do not match the expected digest")
    try:
        document = loads_strict_json_object(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("historical Campaign corpus is not strict UTF-8 JSON") from exc
    if set(document) != {"corpus_version", "source_class", "fixtures"}:
        raise ValueError("historical Campaign corpus contains unknown or missing fields")
    if document["source_class"] != "historical_fixture":
        raise ValueError("historical Campaign corpus cannot enter through a live source class")
    fixture_documents = document["fixtures"]
    if not isinstance(fixture_documents, list):
        raise ValueError("historical Campaign fixtures must be an array")
    expected_fixture_fields = {
        "fixture_id",
        "source_commit",
        "campaign_sha256",
        "protocol_sha256",
        "canonical_state_sha256",
        "control_canonical_sha256",
        "control",
    }
    fixtures: list[HistoricalCampaignFixture] = []
    for fixture_document in fixture_documents:
        if not isinstance(fixture_document, Mapping) or set(fixture_document) != (
            expected_fixture_fields
        ):
            raise ValueError("historical Campaign fixture fields are not exact")
        if not isinstance(fixture_document["control"], Mapping):
            raise ValueError("historical Campaign fixture control must be an object")
        fixtures.append(
            HistoricalCampaignFixture(
                fixture_id=fixture_document["fixture_id"],
                source_commit=fixture_document["source_commit"],
                campaign_sha256=fixture_document["campaign_sha256"],
                protocol_sha256=fixture_document["protocol_sha256"],
                canonical_state_sha256=fixture_document["canonical_state_sha256"],
                control_canonical_sha256=fixture_document[
                    "control_canonical_sha256"
                ],
                control=fixture_document["control"],
                _construction_token=_HISTORICAL_FIXTURE_CONSTRUCTION_TOKEN,
            )
        )
    return HistoricalCampaignCorpus(
        corpus_version=document["corpus_version"],
        source_class=document["source_class"],
        fixtures=tuple(fixtures),
        corpus_sha256=actual_sha256,
    )


def replay_historical_campaign_fixture(
    fixture: HistoricalCampaignFixture,
) -> OperationResult[CampaignObservation]:
    """Replay a loaded historical control while preserving its inert authority class."""

    if type(fixture) is not HistoricalCampaignFixture:
        return _failure(
            "campaign_compatibility_authority",
            "historical_fixture",
            "requires an exact digest-bound historical Campaign fixture",
        )
    return _observe_campaign_control(
        fixture.control,
        source_class="historical_fixture",
        campaign_sha256=fixture.campaign_sha256,
        protocol_sha256=fixture.protocol_sha256,
        canonical_state_sha256=fixture.canonical_state_sha256,
    )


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


def _valid_repo_relative_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or "\\" in value:
        return False
    path = PurePosixPath(value)
    return (
        not path.is_absolute()
        and value == path.as_posix()
        and all(part not in {"", ".", ".."} for part in path.parts)
    )


def _validate_card11_binding(binding: Mapping[str, Any]) -> None:
    if set(binding) != _CARD11_BINDING_KEYS:
        raise ValueError("Card-11 Campaign binding fields are not exact")
    for key in ("campaign_source_path", "protocol_source_path"):
        if not _valid_repo_relative_path(binding[key]):
            raise ValueError(f"Card-11 {key} must be an exact repo-relative path")
    if not _COMMIT_RE.fullmatch(str(binding["pushed_commit"])):
        raise ValueError("Card-11 pushed commit must be a full Git object ID")
    if binding["campaign_schema_version"] != CAMPAIGN_SCHEMA_VERSION:
        raise ValueError("Card-11 Campaign schema version is not v4")
    if binding["campaign_status"] != "idle":
        raise ValueError("Card-11 Campaign status must be idle")
    for key in (
        "canonical_authority_digest",
        "source_blob_sha256",
        "administrative_closure_sha256",
    ):
        if not _valid_sha(binding[key]):
            raise ValueError(f"Card-11 {key} must be a lowercase SHA-256")
    for key in (
        "canonical_project_ref",
        "campaign_project_ref",
        "administrative_evidence_ref",
        "administrative_closure_ref",
    ):
        if not isinstance(binding[key], str) or not _REFERENCE_RE.fullmatch(binding[key]):
            raise ValueError(f"Card-11 {key} must be a stable typed reference")
    if binding["canonical_project_ref"] != binding["campaign_project_ref"]:
        raise ValueError("Card-11 canonical and Campaign project references differ")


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


def _card11_disposition(pointer: str) -> str:
    first_segment = pointer.removeprefix("/").split("/", 1)[0]
    if first_segment in {"lanes", "dispatch", "assignments", "wave"}:
        return "inapplicable_idle"
    if first_segment in {
        "project_ref",
        "canonical_state_path",
        "protocol_path",
        "status_path",
        "first_dependency_gap_ref",
        "immediate_target_ref",
    }:
        return "reference_only"
    return "projected"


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


def observe_card11_campaign(
    snapshot: LegacyCampaignSnapshot,
    *,
    pushed_commit: str,
    source_blob_sha256: str,
    administrative_evidence_ref: str,
    administrative_closure_ref: str,
    administrative_closure_sha256: str,
) -> OperationResult[CampaignObservation]:
    """Build the exact live Card-11 observation without creating authority.

    The caller supplies only bindings produced by the activation/Evidence
    owners.  This pure compatibility boundary verifies and incorporates them;
    it neither installs the source blob nor persists the resulting value.
    """

    if type(snapshot) is not LegacyCampaignSnapshot:
        return _failure(
            "campaign_compatibility_invalid",
            "snapshot",
            "Card-11 observation requires an exact LegacyCampaignSnapshot",
        )
    base = observe_campaign(snapshot)
    if not base.ok or base.value is None:
        return base
    vector = snapshot.authority_vector
    if vector.source_class.value != "live_canonical":
        return _failure(
            "campaign_compatibility_authority",
            "snapshot.authority_vector.source_class",
            "Card-11 observation accepts only the live canonical Campaign slot",
        )
    try:
        campaign_source_path = vector.campaign_path
        protocol_source_path = vector.protocol_path
        if not _valid_repo_relative_path(campaign_source_path):
            raise ValueError("Campaign authority has no exact repo-relative source path")
        if not _valid_repo_relative_path(protocol_source_path):
            raise ValueError("Campaign authority has no exact repo-relative protocol path")
        if snapshot.control.get("canonical_state_path") != vector.canonical_state_path:
            raise ValueError("Campaign canonical-state path differs from its authority vector")
        if snapshot.control.get("protocol_path") != protocol_source_path:
            raise ValueError("Campaign protocol path differs from its authority vector")
        canonical_project_ref = snapshot.canonical_snapshot.state["project"]["id"]
        campaign_project_ref = snapshot.control.get("project_ref")
        if canonical_project_ref != campaign_project_ref:
            raise ValueError("Campaign and canonical project references differ")
        if source_blob_sha256 != snapshot.campaign_sha256:
            raise ValueError("Card-11 source blob must be the exact Campaign bytes")
        binding = {
            "campaign_source_path": campaign_source_path,
            "protocol_source_path": protocol_source_path,
            "pushed_commit": pushed_commit,
            "campaign_schema_version": snapshot.control["campaign_schema_version"],
            "campaign_status": snapshot.control["campaign_status"],
            "canonical_authority_digest": _sha256(
                canonical_json_bytes(vector.to_mapping())
            ),
            "canonical_project_ref": canonical_project_ref,
            "campaign_project_ref": campaign_project_ref,
            "source_blob_sha256": source_blob_sha256,
            "administrative_evidence_ref": administrative_evidence_ref,
            "administrative_closure_ref": administrative_closure_ref,
            "administrative_closure_sha256": administrative_closure_sha256,
        }
        _validate_card11_binding(binding)
        mappings = tuple(
            CampaignFieldMapping(
                source_pointer=item.source_pointer,
                observation_pointer=(
                    f"/card11_campaign_observer/control{item.source_pointer}"
                ),
                value_sha256=item.value_sha256,
                semantic_role=item.semantic_role,
                disposition=_card11_disposition(item.source_pointer),
            )
            for item in base.value.field_mappings
        )
        material = {
            "compatibility_version": CARD11_CAMPAIGN_COMPATIBILITY_VERSION,
            "source_class": "live_canonical",
            "campaign_sha256": snapshot.campaign_sha256,
            "protocol_sha256": snapshot.protocol_sha256,
            "canonical_state_sha256": snapshot.canonical_snapshot.raw_sha256,
            "control": deep_thaw(base.value.control),
            "field_mappings": [item.to_mapping() for item in mappings],
            "shadow_mission": deep_thaw(base.value.shadow_mission),
            "mathematical_effect": "none",
            "card11_binding": binding,
            "canonical_effect": "none",
            "coordination_effect": "none",
        }
        observation = CampaignObservation(
            compatibility_version=CARD11_CAMPAIGN_COMPATIBILITY_VERSION,
            source_class="live_canonical",
            campaign_sha256=snapshot.campaign_sha256,
            protocol_sha256=snapshot.protocol_sha256,
            canonical_state_sha256=snapshot.canonical_snapshot.raw_sha256,
            control=base.value.control,
            field_mappings=mappings,
            shadow_mission=base.value.shadow_mission,
            digest_sha256=_sha256(canonical_json_bytes(material)),
            card11_binding=binding,
        )
    except (KeyError, TypeError, ValueError) as exc:
        return _failure(
            "campaign_compatibility_invalid",
            "card11_binding",
            str(exc),
        )
    return OperationResult(
        value=observation,
        metrics={
            "mapped_leaf_count": len(mappings),
            "unmapped_leaf_count": 0,
            "undisposed_leaf_count": 0,
        },
    )


def replay_campaign_observation(
    snapshot: LegacyCampaignSnapshot,
) -> OperationResult[CampaignObservation]:
    """Deterministically replay the same one-way observation."""

    return observe_campaign(snapshot)


def compare_campaign_observations(
    left: CampaignObservation,
    right: CampaignObservation,
    *,
    observer: WorkspaceObserver = NOOP_WORKSPACE_OBSERVER,
    observation_environment: ObservationEnvironment = ObservationEnvironment.LOCAL,
) -> CampaignDivergence:
    """Report exact control divergence without interpreting mathematical meaning."""

    deltas = compare_json_pointer_delta(left.control, right.control)
    binding_deltas: list[Mapping[str, Any]] = []
    for key in (
        "compatibility_version",
        "source_class",
        "campaign_sha256",
        "protocol_sha256",
        "canonical_state_sha256",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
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
    if left.card11_binding != right.card11_binding:
        left_binding = deep_thaw(left.card11_binding or {})
        right_binding = deep_thaw(right.card11_binding or {})
        binding_deltas.extend(
            {
                **item.to_mapping(),
                "pointer": f"/source_binding/card11_binding{item.pointer}",
            }
            for item in compare_json_pointer_delta(left_binding, right_binding)
        )
    details = tuple(binding_deltas) + tuple(item.to_mapping() for item in deltas)
    changed_pointers = tuple(item["pointer"] for item in details)
    divergence = CampaignDivergence(
        equal=not details,
        changed_pointers=changed_pointers,
        details=details,
    )
    if not divergence.equal:
        emit_event_safely(
            observer,
            kind=EventKind.COMPATIBILITY_DIVERGENCE_DETECTED,
            occurred_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            level=ObservationLevel.WARN,
            environment=ObservationEnvironment(observation_environment),
            attributes={
                "authority_digest": left.canonical_state_sha256,
                "count": len(details),
                "status": "diverged",
            },
        )
    return divergence
