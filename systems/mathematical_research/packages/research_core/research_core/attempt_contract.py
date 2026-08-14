"""Mission Session intent and Workstation-owned Attempt result contracts.

The records here are transport-independent, proof-neutral value objects.  They
do not themselves enqueue, launch, cancel, retry, or settle provider work.  Concrete
Attempt lifecycle and raw telemetry remain owned by Workstation Control.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .json_support import canonical_json_bytes, loads_strict_json_object
from .mission_model import (
    MISSION_MODEL_SCHEMA_VERSION,
    MissionBundle,
    derive_current_attempt_allocation,
    derive_current_final_accounting,
    session_plan_digest,
)
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations


LEGACY_SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_session_execution_intent.schema.json"
)
SESSION_EXECUTION_INTENT_V3_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_session_execution_intent.v3.schema.json"
)
SESSION_EXECUTION_INTENT_V4_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_session_execution_intent.v4.schema.json"
)
SESSION_EXECUTION_INTENT_V5_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_session_execution_intent.v5.schema.json"
)
LEGACY_ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_attempt_result_envelope.schema.json"
)
ATTEMPT_RESULT_ENVELOPE_V3_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_attempt_result_envelope.v3.schema.json"
)
ATTEMPT_RESULT_ENVELOPE_V4_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_attempt_result_envelope.v4.schema.json"
)
ATTEMPT_RESULT_ENVELOPE_V5_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_attempt_result_envelope.v5.schema.json"
)
# Historical public constants remain the exact v1 contract locations.  The
# generic runtime uses the explicit V3 names above.
SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH = (
    LEGACY_SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH
)
ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH = (
    LEGACY_ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH
)
_SETTLEMENT_TRANSITION_ISSUER_TOKEN = object()
_SETTLEMENT_TRANSITION_ISSUER_SECRET = os.urandom(32)
_CONTROL_ADMISSION_ISSUER_TOKEN = object()
_SESSION_INTENT_ISSUER_TOKEN = object()
_ATTEMPT_RESULT_ISSUER_TOKEN = object()
_CONTRACT_VALUE_ISSUER_SECRET = os.urandom(32)
CURRENT_TERMINATION_OBSERVATION_CONTRACT = (
    "wc.research_attempt_termination_observation.v2"
)
CURRENT_TERMINAL_ATTEMPT_STATES = frozenset(
    {"succeeded", "failed", "cancelled", "unknown", "fenced"}
)
CURRENT_RETRYABLE_TERMINATION_CLASSES = frozenset({"provider_failed"})
CURRENT_ATTEMPT_TERMINATION_CLASSES = frozenset(
    {
        "provider_succeeded",
        "provider_failed",
        "provider_cancelled",
        "cancelled_before_effect",
        "provider_rejected_before_effect",
        "fenced_before_effect",
        "fenced_after_effect",
        "unknown_effect",
    }
)
CURRENT_ATTEMPT_DISPOSITION_ACTIONS = frozenset(
    {
        "blocked_unknown",
        "retry_authorized",
        "semantic_pending",
        "terminal_operational",
    }
)


def _contract_value_issuer_seal(
    kind: str,
    document: Mapping[str, Any],
    digest_sha256: str,
) -> str:
    return hmac.new(
        _CONTRACT_VALUE_ISSUER_SECRET,
        canonical_json_bytes(
            {
                "kind": kind,
                "document": document,
                "digest_sha256": digest_sha256,
            }
        ),
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class ResearchSessionExecutionIntent:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _SESSION_INTENT_ISSUER_TOKEN:
            raise ValueError(
                "Session intents are issued only by explicit-source validation"
            )
        if not hmac.compare_digest(
            self.digest_sha256,
            _sha256(canonical_json_bytes(self.document)),
        ):
            raise ValueError("Session intent digest does not match its document")
        if not hmac.compare_digest(
            self._issuer_seal,
            _contract_value_issuer_seal(
                "research_session_execution_intent",
                self.document,
                self.digest_sha256,
            ),
        ):
            raise ValueError("Session intent issuer seal is stale or invalid")

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class ResearchAttemptResultEnvelope:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        if self._issuer_token is not _ATTEMPT_RESULT_ISSUER_TOKEN:
            raise ValueError(
                "Attempt results are issued only by explicit-source validation"
            )
        if not hmac.compare_digest(
            self.digest_sha256,
            _sha256(canonical_json_bytes(self.document)),
        ):
            raise ValueError("Attempt result digest does not match its document")
        if not hmac.compare_digest(
            self._issuer_seal,
            _contract_value_issuer_seal(
                "research_attempt_result_envelope",
                self.document,
                self.digest_sha256,
            ),
        ):
            raise ValueError("Attempt result issuer seal is stale or invalid")

    def verify_issued(self) -> None:
        self.__post_init__()


@dataclass(frozen=True, slots=True)
class LegacyPreparedAttemptBinding:
    """Exact historical v6 binding; never retry- or receipt-authoritative."""

    binding_id: str
    intent_id: str
    intent_digest: str
    project_id: str
    mission_id: str
    session_id: str
    session_revision: int
    attempt_id: str
    attempt_chain_id: str
    attempt_sequence: int
    fence_id: str
    fence_digest: str
    coordination_id: str
    coordination_digest: str
    authorization_id: str
    authorization_digest: str
    prepared_record_digest: str
    workstation_journal_schema_version: int = 4
    workstation_attempt_state: str = "prepared"

    def __post_init__(self) -> None:
        for label in (
            "binding_id",
            "intent_id",
            "project_id",
            "mission_id",
            "session_id",
            "attempt_id",
            "attempt_chain_id",
            "fence_id",
            "coordination_id",
            "authorization_id",
        ):
            value = getattr(self, label)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{label} must be non-empty")
        for label in (
            "intent_digest",
            "fence_digest",
            "coordination_digest",
            "authorization_digest",
            "prepared_record_digest",
        ):
            value = getattr(self, label)
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{label} must be lowercase SHA-256")
        if (
            isinstance(self.session_revision, bool)
            or self.session_revision < 1
            or isinstance(self.attempt_sequence, bool)
            or self.attempt_sequence < 1
            or self.workstation_journal_schema_version != 4
            or self.workstation_attempt_state != "prepared"
        ):
            raise ValueError("legacy prepared Attempt binding revision/state is invalid")

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "prepared_attempt_binding",
            "binding_id": self.binding_id,
            "intent_id": self.intent_id,
            "intent_digest": self.intent_digest,
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "session_id": self.session_id,
            "session_revision": self.session_revision,
            "attempt_id": self.attempt_id,
            "attempt_chain_id": self.attempt_chain_id,
            "attempt_sequence": self.attempt_sequence,
            "fence_id": self.fence_id,
            "fence_digest": self.fence_digest,
            "coordination_id": self.coordination_id,
            "coordination_digest": self.coordination_digest,
            "authorization_id": self.authorization_id,
            "authorization_digest": self.authorization_digest,
            "prepared_record_digest": self.prepared_record_digest,
            "workstation_journal_schema_version": (
                self.workstation_journal_schema_version
            ),
            "workstation_attempt_state": self.workstation_attempt_state,
        }

    @property
    def digest_sha256(self) -> str:
        return _sha256(canonical_json_bytes(self.to_mapping()))


@dataclass(frozen=True, slots=True)
class PreparedAttemptBinding:
    """Immutable MR reference to one Workstation-persisted prepared Attempt."""

    contract_version: int
    binding_id: str
    intent_id: str
    intent_digest: str
    project_id: str
    mission_id: str
    session_id: str
    session_revision: int
    attempt_id: str
    attempt_chain_id: str
    attempt_sequence: int
    previous_attempt_id: str | None
    allocation_id: str
    allocation_sha256: str
    fence_id: str
    fence_digest: str
    intent_binding_digest: str
    journal_record_sha256: str
    staged_inventory_sha256: str
    prepared_receipt_sha256: str
    coordination_id: str
    coordination_digest: str
    authorization_id: str
    authorization_digest: str
    journal_schema_version: int = 6
    attempt_state: str = "prepared"

    def __post_init__(self) -> None:
        for label in (
            "binding_id",
            "intent_id",
            "project_id",
            "mission_id",
            "session_id",
            "attempt_id",
            "attempt_chain_id",
            "allocation_id",
            "fence_id",
            "coordination_id",
            "authorization_id",
        ):
            value = getattr(self, label)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{label} must be non-empty")
        for label in (
            "intent_digest",
            "fence_digest",
            "intent_binding_digest",
            "journal_record_sha256",
            "staged_inventory_sha256",
            "prepared_receipt_sha256",
            "coordination_digest",
            "authorization_digest",
            "allocation_sha256",
        ):
            value = getattr(self, label)
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{label} must be lowercase SHA-256")
        if (
            self.contract_version != 2
            or isinstance(self.session_revision, bool)
            or self.session_revision < 1
            or isinstance(self.attempt_sequence, bool)
            or self.attempt_sequence < 1
            or self.journal_schema_version != 6
            or self.attempt_state != "prepared"
        ):
            raise ValueError("prepared Attempt binding revision/state is invalid")
        if self.previous_attempt_id is not None and (
            not isinstance(self.previous_attempt_id, str)
            or not self.previous_attempt_id
        ):
            raise ValueError("previous_attempt_id must be non-empty or null")
        if (self.attempt_sequence == 1) != (self.previous_attempt_id is None):
            raise ValueError("prepared Attempt sequence and predecessor disagree")

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "prepared_attempt_binding",
            "contract_version": self.contract_version,
            "binding_id": self.binding_id,
            "intent_id": self.intent_id,
            "intent_digest": self.intent_digest,
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "session_id": self.session_id,
            "session_revision": self.session_revision,
            "attempt_id": self.attempt_id,
            "attempt_chain_id": self.attempt_chain_id,
            "attempt_sequence": self.attempt_sequence,
            "previous_attempt_id": self.previous_attempt_id,
            "allocation_id": self.allocation_id,
            "allocation_sha256": self.allocation_sha256,
            "fence_id": self.fence_id,
            "fence_digest": self.fence_digest,
            "intent_binding_digest": self.intent_binding_digest,
            "journal_record_sha256": self.journal_record_sha256,
            "staged_inventory_sha256": self.staged_inventory_sha256,
            "prepared_receipt_sha256": self.prepared_receipt_sha256,
            "coordination_id": self.coordination_id,
            "coordination_digest": self.coordination_digest,
            "authorization_id": self.authorization_id,
            "authorization_digest": self.authorization_digest,
            "journal_schema_version": self.journal_schema_version,
            "attempt_state": self.attempt_state,
        }

    @property
    def digest_sha256(self) -> str:
        return _sha256(canonical_json_bytes(self.to_mapping()))


def decode_prepared_attempt_binding(
    document: Mapping[str, Any],
) -> LegacyPreparedAttemptBinding | PreparedAttemptBinding:
    """Decode only the exact historical-v6 or current-v7 closed shape."""

    if not isinstance(document, Mapping):
        raise TypeError("prepared Attempt binding document must be an object")
    material = deep_thaw(document)
    legacy_fields = tuple(LegacyPreparedAttemptBinding.__dataclass_fields__)
    current_fields = tuple(PreparedAttemptBinding.__dataclass_fields__)
    keys = set(material)
    if material.get("kind") != "prepared_attempt_binding":
        raise ValueError("prepared Attempt binding kind is invalid")
    payload = {key: value for key, value in material.items() if key != "kind"}
    if keys == {"kind", *legacy_fields}:
        return LegacyPreparedAttemptBinding(**payload)
    if keys == {"kind", *current_fields}:
        return PreparedAttemptBinding(**payload)
    raise ValueError(
        "prepared Attempt binding is neither the exact legacy-v6 nor current-v7 shape"
    )


@dataclass(frozen=True, slots=True)
class AttemptEvidenceBinding:
    """Exact ordinary-Evidence closure required before a generic result can settle."""

    binding_id: str
    attempt_id: str
    result_receipt_id: str
    result_digest: str
    evidence_id: str
    evidence_revision: int
    evidence_payload_digest: str
    closure_id: str
    closure_digest: str

    def __post_init__(self) -> None:
        for label in (
            "binding_id",
            "attempt_id",
            "result_receipt_id",
            "evidence_id",
            "closure_id",
        ):
            value = getattr(self, label)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{label} must be non-empty")
        for label in (
            "result_digest",
            "evidence_payload_digest",
            "closure_digest",
        ):
            value = getattr(self, label)
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{label} must be lowercase SHA-256")
        if isinstance(self.evidence_revision, bool) or self.evidence_revision < 1:
            raise ValueError("evidence_revision must be positive")

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "attempt_evidence_binding",
            "binding_id": self.binding_id,
            "attempt_id": self.attempt_id,
            "result_receipt_id": self.result_receipt_id,
            "result_digest": self.result_digest,
            "evidence_id": self.evidence_id,
            "evidence_revision": self.evidence_revision,
            "evidence_payload_digest": self.evidence_payload_digest,
            "closure_id": self.closure_id,
            "closure_digest": self.closure_digest,
        }

    @property
    def digest_sha256(self) -> str:
        return _sha256(canonical_json_bytes(self.to_mapping()))


@dataclass(frozen=True, slots=True)
class ResearchControlAttemptAdmission:
    """Proof-neutral P11-D validation of one v3 Session against shared control.

    This is not a provider launch permit.  It exists so both ``branch_work``
    and non-owning ``mission_support`` Sessions can be checked before a later
    Workstation intent schema is designed, without changing the historical v1
    transport contract.
    """

    project_id: str
    mission_id: str
    session_id: str
    topology: str
    session_function: str
    mission_bundle_sha256: str
    research_control_source_sha256: str
    research_control_projection_sha256: str
    zero_launch_reasons: tuple[str, ...]
    dispatch_authorized: bool = False
    adapter_state: str = "inactive"
    mathematical_effect: str = "none"
    _issuer_token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _CONTROL_ADMISSION_ISSUER_TOKEN:
            raise ValueError(
                "research-control Attempt admission must be issued by its validator"
            )
        if any(
            not isinstance(value, str) or not value
            for value in (
                self.project_id,
                self.mission_id,
                self.session_id,
                self.topology,
                self.session_function,
            )
        ):
            raise ValueError("research-control Attempt admission identity is invalid")
        for digest in (
            self.mission_bundle_sha256,
            self.research_control_source_sha256,
            self.research_control_projection_sha256,
        ):
            if len(digest) != 64 or any(
                character not in "0123456789abcdef" for character in digest
            ):
                raise ValueError("research-control Attempt admission digest is invalid")
        if (
            self.dispatch_authorized
            or self.adapter_state != "inactive"
            or self.mathematical_effect != "none"
        ):
            raise ValueError(
                "pre-Card-11 Attempt admission remains inactive and proof-neutral"
            )
        if (
            not self.zero_launch_reasons
            or any(not isinstance(item, str) or not item for item in self.zero_launch_reasons)
            or len(set(self.zero_launch_reasons)) != len(self.zero_launch_reasons)
        ):
            raise ValueError("inactive Attempt admission requires exact zero-launch reasons")
        object.__setattr__(self, "zero_launch_reasons", tuple(sorted(self.zero_launch_reasons)))

    def to_mapping(self) -> dict[str, Any]:
        return {
            "kind": "research_control_attempt_admission",
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "session_id": self.session_id,
            "topology": self.topology,
            "session_function": self.session_function,
            "mission_bundle_sha256": self.mission_bundle_sha256,
            "research_control_source_sha256": self.research_control_source_sha256,
            "research_control_projection_sha256": (
                self.research_control_projection_sha256
            ),
            "zero_launch_reasons": list(self.zero_launch_reasons),
            "dispatch_authorized": self.dispatch_authorized,
            "adapter_state": self.adapter_state,
            "mathematical_effect": self.mathematical_effect,
        }

    @property
    def digest_sha256(self) -> str:
        return _sha256(canonical_json_bytes(self.to_mapping()))


@dataclass(frozen=True, slots=True)
class OperationalAttemptAdmission:
    """Store-bound operational permission for one launch-eligible Session."""

    project_id: str
    mission_id: str
    session_id: str
    topology: str
    session_function: str
    mission_bundle_sha256: str
    research_control_source_sha256: str
    research_control_projection_sha256: str
    launch_authorized: bool = True
    mathematical_effect: str = "none"
    _issuer_token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _CONTROL_ADMISSION_ISSUER_TOKEN:
            raise ValueError(
                "operational Attempt admission must be issued by its validator"
            )
        for value in (
            self.project_id,
            self.mission_id,
            self.session_id,
            self.topology,
            self.session_function,
        ):
            if not isinstance(value, str) or not value:
                raise ValueError("operational Attempt admission identity is invalid")
        for digest in (
            self.mission_bundle_sha256,
            self.research_control_source_sha256,
            self.research_control_projection_sha256,
        ):
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("operational Attempt admission digest is invalid")
        if not self.launch_authorized or self.mathematical_effect != "none":
            raise ValueError(
                "operational Attempt admission is launch-only and proof-neutral"
            )

    def to_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "operational_attempt_admission",
            "project_id": self.project_id,
            "mission_id": self.mission_id,
            "session_id": self.session_id,
            "topology": self.topology,
            "session_function": self.session_function,
            "mission_bundle_sha256": self.mission_bundle_sha256,
            "research_control_source_sha256": self.research_control_source_sha256,
            "research_control_projection_sha256": (
                self.research_control_projection_sha256
            ),
            "launch_authorized": self.launch_authorized,
            "mathematical_effect": self.mathematical_effect,
        }

    @property
    def digest_sha256(self) -> str:
        return _sha256(canonical_json_bytes(self.to_mapping()))


@dataclass(frozen=True, slots=True)
class AttemptSettlementTransition:
    """Module-issued proof of one exact Attempt-to-Evidence settlement transition.

    The transition is not a command and grants no writer, provider, campaign,
    or mathematical authority.  It only binds a validated pre-state to the
    exact post-state derived by the incumbent Mission transition functions.
    """

    before_mission: MissionBundle
    after_mission: MissionBundle
    intent: ResearchSessionExecutionIntent
    result: ResearchAttemptResultEnvelope
    evidence_binding: AttemptEvidenceBinding | None
    settlement_id: str
    reservation_ids: tuple[str, ...]
    transition_sha256: str
    prepared_binding: PreparedAttemptBinding | None = None
    current_disposition: Mapping[str, Any] | None = None
    charge_basis: Mapping[str, Any] | None = None
    release_conversion: Mapping[str, Any] | None = None
    mathematical_effect: str = "none"
    adapter_state: str = "inactive"
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.current_disposition is not None:
            object.__setattr__(
                self, "current_disposition", deep_freeze(self.current_disposition)
            )
        if self.charge_basis is not None:
            object.__setattr__(self, "charge_basis", deep_freeze(self.charge_basis))
        if self.release_conversion is not None:
            object.__setattr__(
                self, "release_conversion", deep_freeze(self.release_conversion)
            )
        if self._issuer_token is not _SETTLEMENT_TRANSITION_ISSUER_TOKEN:
            raise ValueError(
                "Attempt settlement transitions are issued only by "
                "issue_attempt_settlement_transition"
            )
        self._verify_value_bindings()
        expected_digest = _sha256(canonical_json_bytes(self.to_mapping()))
        if not hmac.compare_digest(self.transition_sha256, expected_digest):
            raise ValueError("Attempt settlement transition digest is stale")
        expected_seal = _settlement_transition_seal(
            self.to_mapping(), self.transition_sha256
        )
        if not hmac.compare_digest(self._issuer_seal, expected_seal):
            raise ValueError("Attempt settlement transition issuer binding is stale")

    def _verify_value_bindings(self) -> None:
        if type(self.before_mission) is not MissionBundle or type(
            self.after_mission
        ) is not MissionBundle:
            raise TypeError("Attempt settlement transition requires Mission bundles")
        if type(self.intent) is not ResearchSessionExecutionIntent or type(
            self.result
        ) is not ResearchAttemptResultEnvelope:
            raise TypeError(
                "Attempt settlement transition requires validated intent and result"
            )
        self.intent.verify_issued()
        self.result.verify_issued()
        values = (
            (self.before_mission.document, self.before_mission.digest_sha256),
            (self.after_mission.document, self.after_mission.digest_sha256),
            (self.intent.document, self.intent.digest_sha256),
            (self.result.document, self.result.digest_sha256),
        )
        if any(
            _sha256(canonical_json_bytes(document)) != digest
            for document, digest in values
        ):
            raise ValueError("Attempt settlement transition contains a stale value object")
        if not isinstance(self.settlement_id, str) or not self.settlement_id:
            raise ValueError("settlement_id must be non-empty")
        if (
            not self.reservation_ids
            or any(not isinstance(value, str) or not value for value in self.reservation_ids)
            or len(set(self.reservation_ids)) != len(self.reservation_ids)
        ):
            raise ValueError(
                "reservation_ids must be a non-empty unique sequence"
            )
        generic = self.intent.document.get("schema_version") in {3, 4, 5}
        expected_adapter_state = "active" if generic else "inactive"
        if (
            self.mathematical_effect != "none"
            or self.adapter_state != expected_adapter_state
        ):
            raise ValueError(
                "Attempt settlement transition mode is stale or non-neutral"
            )
        if generic:
            if type(self.evidence_binding) is not AttemptEvidenceBinding:
                raise ValueError(
                    "generic Attempt settlement requires an exact Evidence binding"
                )
            if (
                self.evidence_binding.attempt_id
                != self.result.document["attempt_id"]
                or self.evidence_binding.result_digest != self.result.digest_sha256
            ):
                raise ValueError(
                    "Attempt Evidence binding does not bind the exact result"
                )
        elif self.evidence_binding is not None:
            raise ValueError(
                "historical Attempt settlement cannot acquire a generic Evidence binding"
            )
        sessions = [
            item
            for item in self.before_mission.document["sessions"]
            if item["session_id"] == self.intent.document["session_id"]
        ]
        current_session = (
            len(sessions) == 1
            and all(
                key in sessions[0]
                for key in ("attempt_policy", "execution_chain", "execution_chain_sha256")
            )
        )
        current_values = (
            self.prepared_binding,
            self.current_disposition,
            self.charge_basis,
            self.release_conversion,
        )
        if current_session:
            if any(value is None for value in current_values):
                raise ValueError(
                    "current Attempt settlement requires disposition and final accounting"
                )
            _verify_current_settlement_projection(self)
        elif any(value is not None for value in current_values):
            raise ValueError(
                "historical Attempt settlement cannot acquire current accounting"
            )

    def to_mapping(self) -> Mapping[str, Any]:
        return _settlement_transition_mapping(
            before_mission=self.before_mission,
            after_mission=self.after_mission,
            intent=self.intent,
            result=self.result,
            evidence_binding=self.evidence_binding,
            settlement_id=self.settlement_id,
            reservation_ids=self.reservation_ids,
            mathematical_effect=self.mathematical_effect,
            adapter_state=self.adapter_state,
            current_disposition=self.current_disposition,
            charge_basis=self.charge_basis,
            release_conversion=self.release_conversion,
            prepared_binding=self.prepared_binding,
        )

    def verify_issued(self) -> None:
        """Reject construction, replacement, or nested value-object tampering."""

        self._verify_value_bindings()
        expected_digest = _sha256(canonical_json_bytes(self.to_mapping()))
        expected_seal = _settlement_transition_seal(
            self.to_mapping(), expected_digest
        )
        if (
            self._issuer_token is not _SETTLEMENT_TRANSITION_ISSUER_TOKEN
            or not hmac.compare_digest(self.transition_sha256, expected_digest)
            or not hmac.compare_digest(self._issuer_seal, expected_seal)
        ):
            raise ValueError(
                "Attempt settlement transition was not issued by the contract"
            )


@dataclass(frozen=True, slots=True)
class InactiveOutboxRecord:
    record_id: str
    intent_id: str
    intent_sha256: str
    state: str = "inactive"
    delivery_allowed: bool = False

    def __post_init__(self) -> None:
        if self.state != "inactive" or self.delivery_allowed:
            raise ValueError("pre-cutover outbox records must remain inactive")


@dataclass(frozen=True, slots=True)
class InactiveInboxRecord:
    record_id: str
    attempt_id: str
    result_sha256: str
    state: str
    semantic_settlement: str
    delivery_allowed: bool = False

    def __post_init__(self) -> None:
        if self.state != "inactive" or self.delivery_allowed:
            raise ValueError("pre-cutover inbox records must remain inactive")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _settlement_transition_mapping(
    *,
    before_mission: MissionBundle,
    after_mission: MissionBundle,
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    evidence_binding: AttemptEvidenceBinding | None,
    settlement_id: str,
    reservation_ids: tuple[str, ...],
    mathematical_effect: str,
    adapter_state: str,
    current_disposition: Mapping[str, Any] | None = None,
    charge_basis: Mapping[str, Any] | None = None,
    release_conversion: Mapping[str, Any] | None = None,
    prepared_binding: PreparedAttemptBinding | None = None,
) -> Mapping[str, Any]:
    result = {
        "kind": "attempt_settlement_transition",
        "before_mission_sha256": before_mission.digest_sha256,
        "after_mission_sha256": after_mission.digest_sha256,
        "intent_sha256": intent.digest_sha256,
        "result_sha256": result.digest_sha256,
        "evidence_binding_id": (
            evidence_binding.binding_id if evidence_binding is not None else None
        ),
        "evidence_binding_sha256": (
            evidence_binding.digest_sha256 if evidence_binding is not None else None
        ),
        "mission_id": intent.document["mission_id"],
        "session_id": intent.document["session_id"],
        "intent_id": intent.document["intent_id"],
        "attempt_id": result.document["attempt_id"],
        "settlement_id": settlement_id,
        "reservation_ids": list(reservation_ids),
        "mathematical_effect": mathematical_effect,
        "adapter_state": adapter_state,
    }
    if current_disposition is not None:
        result["settlement_contract_version"] = 7
        result["prepared_binding_sha256"] = prepared_binding.digest_sha256
        result["current_disposition"] = deep_thaw(current_disposition)
        result["charge_basis"] = deep_thaw(charge_basis)
        result["release_conversion"] = deep_thaw(release_conversion)
    return result


def _verify_current_settlement_projection(
    transition: AttemptSettlementTransition,
) -> None:
    """Re-derive the complete current disposition and accounting projection."""

    intent_document = transition.intent.document
    result_document = transition.result.document
    before_sessions = [
        item
        for item in transition.before_mission.document["sessions"]
        if item["session_id"] == intent_document["session_id"]
    ]
    after_sessions = [
        item
        for item in transition.after_mission.document["sessions"]
        if item["session_id"] == intent_document["session_id"]
    ]
    if len(before_sessions) != 1 or len(after_sessions) != 1:
        raise ValueError("current Attempt settlement requires one exact Session")
    before_session = before_sessions[0]
    after_session = after_sessions[0]
    before_chain = tuple(before_session["execution_chain"])
    after_chain = tuple(after_session["execution_chain"])
    prepared = transition.prepared_binding
    assert prepared is not None
    prepared.__post_init__()
    if (
        len(after_chain) != len(before_chain) + 1
        or tuple(before_chain) != tuple(after_chain[:-1])
    ):
        raise ValueError(
            "current Attempt settlement does not append one exact prepared chain tail"
        )
    if (
        after_chain[-1]["attempt_id"] != result_document["attempt_id"]
        or prepared.attempt_id != result_document["attempt_id"]
        or prepared.intent_id != intent_document["intent_id"]
        or prepared.intent_digest != transition.intent.digest_sha256
        or prepared.session_id != intent_document["session_id"]
        or prepared.session_revision != intent_document["session_revision"]
        or prepared.attempt_chain_id != result_document["attempt_chain_id"]
        or prepared.attempt_sequence != result_document["attempt_sequence"]
        or prepared.previous_attempt_id != result_document["retry_of_attempt_id"]
        or prepared.fence_id != result_document["provider_fence_id"]
        or prepared.fence_digest != result_document["provider_fence_digest"]
        or (
            before_chain
            and prepared.previous_attempt_id != before_chain[-1]["attempt_id"]
        )
    ):
        raise ValueError(
            "current Attempt settlement does not bind the exact persisted prepared identity"
        )
    expected_reference = {
        "contract_version": prepared.contract_version,
        "attempt_id": prepared.attempt_id,
        "session_id": prepared.session_id,
        "session_revision": prepared.session_revision,
        "execution_intent_id": prepared.intent_id,
        "intent_sha256": prepared.intent_digest,
        "allocation_id": prepared.allocation_id,
        "allocation_sha256": prepared.allocation_sha256,
        "attempt_chain_id": prepared.attempt_chain_id,
        "attempt_sequence": prepared.attempt_sequence,
        "previous_attempt_id": prepared.previous_attempt_id,
        "fence_id": prepared.fence_id,
        "fence_sha256": prepared.fence_digest,
        "intent_binding_digest": prepared.intent_binding_digest,
        "journal_record_sha256": prepared.journal_record_sha256,
        "staged_inventory_sha256": prepared.staged_inventory_sha256,
        "prepared_receipt_sha256": prepared.prepared_receipt_sha256,
        "journal_schema_version": prepared.journal_schema_version,
        "attempt_owner": "workstation_control",
    }
    after_references = [
        item
        for item in transition.after_mission.document["attempt_references"]
        if item["attempt_id"] == prepared.attempt_id
    ]
    before_reference_ids = {
        item["attempt_id"]
        for item in transition.before_mission.document["attempt_references"]
    }
    if (
        prepared.attempt_id in before_reference_ids
        or len(after_references) != 1
        or canonical_json_bytes(after_references[0])
        != canonical_json_bytes(expected_reference)
        or tuple(after_session["attempt_refs"])
        != (*tuple(before_session["attempt_refs"]), prepared.attempt_id)
    ):
        raise ValueError(
            "current Attempt settlement does not append the exact prepared reference"
        )
    disposition = transition.current_disposition
    assert disposition is not None
    if canonical_json_bytes(after_chain[-1]["current_disposition"]) != (
        canonical_json_bytes(disposition)
    ):
        raise ValueError("current Attempt settlement post-state has another disposition")
    observation = result_document.get("termination_observation")
    observation_sha256 = result_document.get("termination_observation_sha256")
    from research_attempt_adapter import (
        canonical_json_bytes as workstation_canonical_json_bytes,
    )
    if (
        result_document.get("schema_version") != 5
        or result_document.get("termination_observation_contract")
        != CURRENT_TERMINATION_OBSERVATION_CONTRACT
        or not isinstance(observation, Mapping)
        or observation_sha256
        != _sha256(
            workstation_canonical_json_bytes(
                {
                    "schema": CURRENT_TERMINATION_OBSERVATION_CONTRACT,
                    **deep_thaw(observation),
                }
            )
        )
    ):
        raise ValueError(
            "current Attempt settlement lacks its exact termination observation"
        )
    normalized_reason = observation["termination_class"]
    action = disposition["action"]
    expected_action = (
        "semantic_pending"
        if normalized_reason == "provider_succeeded"
        else "blocked_unknown"
        if normalized_reason == "unknown_effect"
        else "terminal_operational"
    )
    if (
        action != expected_action
        or action not in {"semantic_pending", "terminal_operational"}
        or disposition["termination_observation_sha256"] != observation_sha256
    ):
        raise ValueError(
            "current Attempt settlement disposition is not final-settlement eligible"
        )
    transition_sequence = len(after_chain)
    disposition_material = {
        "schema_version": 1,
        "kind": "session_attempt_disposition",
        "disposition_id": disposition["disposition_id"],
        "attempt_id": result_document["attempt_id"],
        "transition_sequence": transition_sequence,
        "action": action,
        "normalized_reason": normalized_reason,
        "termination_observation_sha256": observation_sha256,
    }
    if disposition["disposition_sha256"] != _sha256(
        canonical_json_bytes(disposition_material)
    ):
        raise ValueError("current Attempt settlement disposition digest is stale")
    preceding_classes: list[str] = []
    for entry in before_chain:
        preceding = entry["current_disposition"]
        if not isinstance(preceding, Mapping) or preceding.get("action") != (
            "retry_authorized"
        ):
            raise ValueError(
                "current Attempt settlement chain lacks exact retry-authorized predecessors"
            )
        preceding_classes.append("provider_failed")
    reservation_records = [
        item
        for item in transition.before_mission.document["reservations"]
        if item["session_id"] == intent_document["session_id"]
    ]
    reservation_ids = tuple(sorted(item["reservation_id"] for item in reservation_records))
    if (
        tuple(sorted(transition.reservation_ids)) != reservation_ids
        or any(item["status"] not in {"reserved", "held"} for item in reservation_records)
    ):
        raise ValueError(
            "current Attempt settlement does not enumerate the complete open reservation vector"
        )
    accounting = derive_current_final_accounting(
        attempt_policy=before_session["attempt_policy"],
        reserved={
            item["resource_kind"]: item["amount"] for item in reservation_records
        },
        termination_classes=(*preceding_classes, normalized_reason),
    )
    if not accounting.ok or accounting.value is None:
        assert accounting.failure is not None
        raise ValueError(accounting.failure.message)
    if (
        canonical_json_bytes(transition.charge_basis)
        != canonical_json_bytes(accounting.value["charge_basis"])
        or canonical_json_bytes(transition.release_conversion)
        != canonical_json_bytes(accounting.value["release_conversion"])
    ):
        raise ValueError("current Attempt settlement final accounting is not exact")


def _settlement_transition_seal(
    mapping: Mapping[str, Any], transition_sha256: str
) -> str:
    material = {
        "transition": deep_thaw(mapping),
        "transition_sha256": transition_sha256,
    }
    return hmac.new(
        _SETTLEMENT_TRANSITION_ISSUER_SECRET,
        canonical_json_bytes(material),
        hashlib.sha256,
    ).hexdigest()


def session_semantic_intent_digest(document: Mapping[str, Any]) -> str:
    """Digest every frozen intent field except the self-referential digest slot."""

    material = {
        key: deep_thaw(value)
        for key, value in document.items()
        if key != "semantic_intent_sha256"
    }
    return _sha256(canonical_json_bytes(material))


def execution_configuration_digest(document: Mapping[str, Any]) -> str:
    """Digest the complete operational configuration projected to Workstation."""

    keys = (
        "configuration_id",
        "source_commit",
        "source_tree_sha256",
        "provider_id",
        "provider_profile",
        "model_profile",
        "reasoning_effort",
        "sandbox_policy",
        "resource_request",
        "allowed_tools",
        "network_policy",
        "network_allowlist",
        "cancellation_policy",
        "execution_policy_requirements",
        "execution_policy_sha256",
        "context_composition_policy_sha256",
        "provider_input_capability_sha256",
        "source_attachments",
        "working_directory",
        "prompt_path",
        "prompt_digest",
        "output_root",
        "result_schema_version",
    )
    return _sha256(
        canonical_json_bytes({key: deep_thaw(document[key]) for key in keys})
    )


def sealed_artifact_set_digest(
    artifacts: Sequence[Mapping[str, Any]],
) -> str | None:
    """Digest the exact ordered Workstation seal inventory, or none when empty."""

    if not artifacts:
        return None
    return _sha256(
        canonical_json_bytes(
            {"sealed_artifacts": [deep_thaw(item) for item in artifacts]}
        )
    )


def execution_policy_requirements_digest(document: Mapping[str, Any]) -> str:
    """Match the Workstation v1 digest for the frozen enforcement minima."""

    return _sha256(
        canonical_json_bytes(
            {
                "schema": "wc.research_attempt_execution_policy_requirements.v1",
                **deep_thaw(document["execution_policy_requirements"]),
            }
        )
    )


def _schema_path_for_version(
    document: Mapping[str, Any],
    *,
    legacy: str,
    v3: str,
    v4: str,
    v5: str,
    contract_name: str,
) -> tuple[str | None, OperationResult[Any] | None]:
    version = document.get("schema_version")
    if version == 1:
        return legacy, None
    if version == 3:
        return v3, None
    if version == 4:
        return v4, None
    if version == 5:
        return v5, None
    return None, _failure(
        "attempt_contract_version_unsupported",
        f"{contract_name}.schema_version",
        "only historical v1 and generic Mission runtime v3/v4/v5 are supported",
    )


def derive_mission_intent_bindings(
    mission_bundle: MissionBundle,
    session_id: str,
) -> OperationResult[Mapping[str, Any]]:
    """Derive exact generic Workstation identity digests from one Session."""

    if type(mission_bundle) is not MissionBundle:
        return _failure(
            "attempt_mission_scope_invalid",
            "mission_bundle",
            "requires an exact validated MissionBundle",
        )
    document = mission_bundle.document
    if document.get("schema_version") != MISSION_MODEL_SCHEMA_VERSION:
        return _failure(
            "attempt_mission_scope_invalid",
            "mission_bundle.schema_version",
            "generic execution requires the current Mission schema",
        )
    if not isinstance(session_id, str) or not session_id:
        return _failure(
            "attempt_mission_scope_invalid",
            "session_id",
            "must be a non-empty Session identity",
        )
    sessions = [item for item in document["sessions"] if item["session_id"] == session_id]
    if len(sessions) != 1:
        return _failure(
            "attempt_mission_scope_invalid",
            "session_id",
            "does not identify one Session",
        )
    session = sessions[0]

    def one(collection: str, key: str, value: str) -> Mapping[str, Any] | None:
        matches = [item for item in document[collection] if item[key] == value]
        return matches[0] if len(matches) == 1 else None

    mission = one("missions", "mission_id", str(session["mission_id"]))
    context = one("contexts", "context_id", str(session["context_id"]))
    authorization = one(
        "authorizations", "authorization_id", str(session["authorization_id"])
    )
    topology = session["topology"]
    if topology not in {"branch_work", "mission_support"}:
        return _failure(
            "attempt_mission_scope_invalid",
            "session_id",
            "Session topology is unsupported",
        )
    branch = (
        one("branches", "branch_id", str(session["branch_id"]))
        if topology == "branch_work"
        else None
    )
    strategy = (
        one("strategies", "strategy_id", str(session["strategy_id"]))
        if topology == "branch_work"
        else None
    )
    unresolved = any(value is None for value in (mission, context, authorization))
    unresolved = unresolved or (
        topology == "branch_work" and (branch is None or strategy is None)
    )
    if unresolved:
        return _failure(
            "attempt_mission_scope_invalid",
            "session_id",
            "Session topology or authorization is unresolved",
        )
    exact = {
        "project_id": document["project_id"],
        "project_digest": _sha256(
            canonical_json_bytes(
                {
                    "project_id": document["project_id"],
                    "coordination_id": document["coordination_epoch"],
                    "canonical_baseline_sha256": session[
                        "canonical_baseline_sha256"
                    ],
                }
            )
        ),
        "coordination_id": document["coordination_epoch"],
        "coordination_digest": _sha256(
            canonical_json_bytes(
                {
                    "project_id": document["project_id"],
                    "coordination_id": document["coordination_epoch"],
                    "mission_id": session["mission_id"],
                    "mission_revision": session["mission_revision"],
                    "control_revision": session["control_revision"],
                }
            )
        ),
        "mission_id": session["mission_id"],
        "mission_digest": _sha256(canonical_json_bytes(mission)),
        "branch_id": session["branch_id"],
        "branch_digest": (
            _sha256(canonical_json_bytes(branch)) if branch is not None else None
        ),
        "strategy_id": session["strategy_id"],
        "strategy_digest": (
            _sha256(canonical_json_bytes(strategy)) if strategy is not None else None
        ),
        "context_id": session["context_id"],
        "context_digest": _sha256(canonical_json_bytes(context)),
        "session_id": session["session_id"],
        "session_digest": session_plan_digest(session),
        "semantic_work_unit_id": f"session-work.{session['session_id']}",
        "semantic_work_unit_digest": session_plan_digest(session),
        "authorization_id": session["authorization_id"],
        "authorization_digest": _sha256(canonical_json_bytes(authorization)),
    }
    return OperationResult(value=deep_freeze(exact))


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _timestamp(value: Any, location: str, *, nullable: bool = False) -> tuple[datetime | None, OperationResult[Any] | None]:
    if value is None and nullable:
        return None, None
    if not isinstance(value, str) or not value:
        return None, _failure("attempt_timestamp_invalid", location, "must be an exact timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        return None, _failure("attempt_timestamp_invalid", location, "must be an exact timezone-aware ISO-8601 timestamp")
    return parsed, None


def _schema(repo_root: Path | str, relative: str) -> tuple[Mapping[str, Any] | None, OperationResult[Any] | None]:
    path = (Path(repo_root).resolve() / relative).resolve()
    try:
        schema = loads_strict_json_object(path.read_bytes())
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return None, _failure("attempt_contract_schema_invalid", str(path), str(exc))
    return schema, None


def _validate_schema(
    document: Mapping[str, Any], *, repo_root: Path | str, relative: str, contract_name: str
) -> OperationResult[Any] | None:
    schema, failed = _schema(repo_root, relative)
    if failed is not None or schema is None:
        return failed
    violations = _schema_violations(document, schema, schema, "$")
    if violations:
        location, message = violations[0]
        return _failure(
            "attempt_contract_invalid",
            f"{contract_name}.{location}",
            message,
        )
    return None


def validate_session_execution_intent(
    document: Mapping[str, Any], *, repo_root: Path | str
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Validate one strict historical-v1 or generic Mission-runtime intent."""

    if not isinstance(document, Mapping):
        return _failure("attempt_contract_invalid", "execution_intent", "must be an object")
    relative, version_failure = _schema_path_for_version(
        document,
        legacy=LEGACY_SESSION_EXECUTION_INTENT_SCHEMA_REPO_PATH,
        v3=SESSION_EXECUTION_INTENT_V3_SCHEMA_REPO_PATH,
        v4=SESSION_EXECUTION_INTENT_V4_SCHEMA_REPO_PATH,
        v5=SESSION_EXECUTION_INTENT_V5_SCHEMA_REPO_PATH,
        contract_name="execution_intent",
    )
    if version_failure is not None or relative is None:
        return version_failure or _failure(
            "attempt_contract_version_unsupported",
            "execution_intent.schema_version",
            "contract version cannot be resolved",
        )
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative=relative,
        contract_name="execution_intent",
    )
    if failed is not None:
        return failed
    if document["schema_version"] in {4, 5}:
        topology = document["topology"]
        inputs = document["input_references"]
        ownership = (
            document["branch_id"],
            document["branch_digest"],
            document["branch_revision"],
            document["strategy_id"],
            document["strategy_digest"],
            document["strategy_revision"],
        )
        if topology == "branch_work" and (
            inputs or any(value is None for value in ownership)
        ):
            return _failure(
                "attempt_contract_invalid",
                "execution_intent.input_references",
                "branch_work requires empty non-owning inputs and complete Branch/Strategy ownership",
            )
        if topology == "mission_support" and (
            not inputs or any(value is not None for value in ownership)
        ):
            return _failure(
                "attempt_contract_invalid",
                "execution_intent.input_references",
                "mission_support requires nonempty inputs and absent Branch/Strategy ownership",
            )
        try:
            from research_attempt_adapter import SourceAttachment

            source_attachments = tuple(
                SourceAttachment(**deep_thaw(item))
                for item in document["source_attachments"]
            )
        except (ImportError, TypeError, ValueError) as exc:
            return _failure(
                "attempt_contract_invalid",
                "execution_intent.source_attachments",
                f"does not map to exact Workstation attachment contracts: {exc}",
            )
        logical_names = tuple(item.logical_name for item in source_attachments)
        if (
            logical_names != tuple(sorted(logical_names))
            or len(logical_names) != len(set(logical_names))
            or len({name.casefold() for name in logical_names})
            != len(logical_names)
        ):
            return _failure(
                "attempt_contract_invalid",
                "execution_intent.source_attachments",
                "must use unique portable logical names in exact sorted order",
            )
    _, timestamp_failure = _timestamp(
        document["created_at"], "execution_intent.created_at"
    )
    if timestamp_failure is not None:
        return timestamp_failure
    if bool(document["candidate_revisions"]) == bool(document["explicit_no_candidate"]):
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.candidate_revisions",
            "frozen Candidate revisions and explicit-no-candidate must be exclusive",
        )
    if document["network_policy"] == "denied" and document["network_allowlist"]:
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.network_allowlist",
            "denied network policy requires an empty allowlist",
        )
    if document["network_policy"] == "allowlisted" and not document["network_allowlist"]:
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.network_allowlist",
            "allowlisted network policy requires at least one exact destination",
        )
    if (
        document["schema_version"] in {3, 4, 5}
        and document["configuration_digest"]
        != execution_configuration_digest(document)
    ):
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.configuration_digest",
            "does not bind the complete operational configuration",
        )
    expected_semantic_digest = session_semantic_intent_digest(document)
    if document["semantic_intent_sha256"] != expected_semantic_digest:
        return _failure(
            "attempt_contract_invalid",
            "execution_intent.semantic_intent_sha256",
            "does not bind the complete frozen Session intent",
        )
    material = deep_thaw(document)
    digest = _sha256(canonical_json_bytes(material))
    value = ResearchSessionExecutionIntent(
        material,
        digest,
        _issuer_token=_SESSION_INTENT_ISSUER_TOKEN,
        _issuer_seal=_contract_value_issuer_seal(
            "research_session_execution_intent",
            material,
            digest,
        ),
    )
    return OperationResult(
        value=value,
        metrics={
            "schema_version": int(document["schema_version"]),
            "generic_runtime_intent": document["schema_version"] in {3, 4, 5},
        },
    )


def validate_inactive_attempt_admission(
    *,
    session_id: str,
    mission_bundle: MissionBundle,
    control_snapshot: object,
) -> OperationResult[ResearchControlAttemptAdmission]:
    """Bind one historical inactive Session to the sole shared store projection.

    ``adapter_not_active`` and the Cards-1-to-10 active-Session lifecycle are
    expected inactive boundary reasons.  Every mathematical/control reason
    (stale Context, ceiling debt mismatch, hold, A1 gap, or ambiguity) remains
    blocking.
    """

    from .workspace_store import (
        ResearchControlStoreSnapshot,
        WorkspaceIntegrityError,
    )

    if not isinstance(session_id, str) or not session_id:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.session_id",
            "must be a non-empty Session identity",
        )
    if type(mission_bundle) is not MissionBundle:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.mission_bundle",
            "requires an exact MissionBundle",
        )
    if type(control_snapshot) is not ResearchControlStoreSnapshot:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.control_snapshot",
            "requires an exact store-issued research-control snapshot",
        )
    try:
        control_snapshot.verify_issued()
    except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.control_snapshot",
            str(exc),
        )
    bundle = mission_bundle.document
    if (
        bundle.get("schema_version") != MISSION_MODEL_SCHEMA_VERSION
        or mission_bundle.digest_sha256 != control_snapshot.mission_bundle_sha256
        or bundle.get("project_id") != control_snapshot.project_id
    ):
        return _failure(
            "attempt_control_stale",
            "attempt_admission.mission_bundle",
            "does not bind the snapshot's exact current Mission source",
        )
    sessions = [
        item for item in bundle["sessions"] if item["session_id"] == session_id
    ]
    eligibility = [
        item
        for item in control_snapshot.projection.payload["session_eligibility"]
        if item["session_id"] == session_id
    ]
    if len(sessions) != 1 or len(eligibility) != 1:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.session_id",
            "does not identify one projection-bound Session",
        )
    session = sessions[0]
    item = eligibility[0]
    permitted_inactive_reasons = {"adapter_not_active", "session_not_planned"}
    blocking_reasons = sorted(
        set(item["ineligibility_reasons"]) - permitted_inactive_reasons
    )
    if control_snapshot.projection.payload["ambiguity"]["present"]:
        blocking_reasons = sorted(
            set(blocking_reasons) | {"research_control_ambiguity"}
        )
    if blocking_reasons:
        return _failure(
            "attempt_control_blocked",
            "attempt_admission.control_snapshot",
            "Session is blocked by shared control: " + ",".join(blocking_reasons),
        )
    zero_launch_reasons = tuple(
        sorted(
            set(control_snapshot.projection.payload["zero_launch_reasons"])
            | {"adapter_not_active"}
        )
    )
    value = ResearchControlAttemptAdmission(
        project_id=control_snapshot.project_id,
        mission_id=str(session["mission_id"]),
        session_id=session_id,
        topology=str(session["topology"]),
        session_function=str(session["session_function"]),
        mission_bundle_sha256=mission_bundle.digest_sha256,
        research_control_source_sha256=(
            control_snapshot.source_snapshot.digest_sha256
        ),
        research_control_projection_sha256=(
            control_snapshot.projection.digest_sha256
        ),
        zero_launch_reasons=zero_launch_reasons,
        _issuer_token=_CONTROL_ADMISSION_ISSUER_TOKEN,
    )
    return OperationResult(
        value=value,
        metrics={
            "dispatch_authorized": False,
            "research_control_projection_sha256": (
                control_snapshot.projection.digest_sha256
            ),
        },
    )


def validate_operational_attempt_admission(
    *,
    session_id: str,
    mission_bundle: MissionBundle,
    control_snapshot: object,
) -> OperationResult[OperationalAttemptAdmission]:
    """Issue launch-only admission from the exact active store projection."""

    from .workspace_store import (
        ResearchControlStoreSnapshot,
        WorkspaceIntegrityError,
    )

    if type(mission_bundle) is not MissionBundle:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.mission_bundle",
            "requires an exact MissionBundle",
        )
    if type(control_snapshot) is not ResearchControlStoreSnapshot:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.control_snapshot",
            "requires an exact store-issued research-control snapshot",
        )
    try:
        control_snapshot.verify_issued()
    except (TypeError, ValueError, WorkspaceIntegrityError) as exc:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.control_snapshot",
            str(exc),
        )
    bundle = mission_bundle.document
    if (
        bundle.get("schema_version") != MISSION_MODEL_SCHEMA_VERSION
        or bundle.get("coordination_mode") != "bounded_autonomous_control"
        or mission_bundle.digest_sha256 != control_snapshot.mission_bundle_sha256
        or bundle.get("project_id") != control_snapshot.project_id
    ):
        return _failure(
            "attempt_control_stale",
            "attempt_admission.mission_bundle",
            "does not bind the snapshot's exact current Mission source",
        )
    sessions = [
        item for item in bundle["sessions"] if item["session_id"] == session_id
    ]
    eligibility = [
        item
        for item in control_snapshot.projection.payload["session_eligibility"]
        if item["session_id"] == session_id
    ]
    if len(sessions) != 1 or len(eligibility) != 1:
        return _failure(
            "attempt_control_invalid",
            "attempt_admission.session_id",
            "does not identify one projection-bound Session",
        )
    source = control_snapshot.source_snapshot.document
    launch_control = source.get("launch_control")
    reasons = set(eligibility[0]["ineligibility_reasons"])
    session = sessions[0]
    if (
        not isinstance(launch_control, Mapping)
        or launch_control.get("adapter_state") != "active"
        or control_snapshot.projection.payload["ambiguity"]["present"]
        or reasons
    ):
        blocked = sorted(
            set(reasons)
            | (
                set(control_snapshot.projection.payload["zero_launch_reasons"])
                - {"no_launch_eligible_session"}
            )
        )
        return _failure(
            "attempt_control_blocked",
            "attempt_admission.control_snapshot",
            "Session is not launch-eligible: " + ",".join(blocked),
        )
    value = OperationalAttemptAdmission(
        project_id=control_snapshot.project_id,
        mission_id=str(session["mission_id"]),
        session_id=session_id,
        topology=str(session["topology"]),
        session_function=str(session["session_function"]),
        mission_bundle_sha256=mission_bundle.digest_sha256,
        research_control_source_sha256=(
            control_snapshot.source_snapshot.digest_sha256
        ),
        research_control_projection_sha256=(
            control_snapshot.projection.digest_sha256
        ),
        _issuer_token=_CONTROL_ADMISSION_ISSUER_TOKEN,
    )
    return OperationResult(
        value=value,
        metrics={
            "launch_authorized": True,
            "research_control_projection_sha256": (
                control_snapshot.projection.digest_sha256
            ),
        },
    )


def validate_intent_against_research_control(
    intent: ResearchSessionExecutionIntent,
    mission_bundle: MissionBundle,
    *,
    control_snapshot: object,
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Bind an intent to inactive historical or active generic control."""

    scoped = validate_intent_against_mission(intent, mission_bundle)
    if not scoped.ok or scoped.value is None:
        return scoped
    is_generic = intent.document.get("schema_version") in {3, 4, 5}
    admitted = (
        validate_operational_attempt_admission(
            session_id=str(intent.document["session_id"]),
            mission_bundle=mission_bundle,
            control_snapshot=control_snapshot,
        )
        if is_generic
        else validate_inactive_attempt_admission(
            session_id=str(intent.document["session_id"]),
            mission_bundle=mission_bundle,
            control_snapshot=control_snapshot,
        )
    )
    if not admitted.ok:
        return OperationResult(value=None, failure=admitted.failure)
    return OperationResult(
        value=intent,
        metrics={
            "dispatch_authorized": is_generic,
            "research_control_projection_sha256": (
                admitted.value.research_control_projection_sha256
            ),
        },
    )


def _validate_current_termination_observation(
    document: Mapping[str, Any],
    observation: object | None,
    *,
    intent: ResearchSessionExecutionIntent | None,
    attempt_adapter: object | None,
) -> OperationResult[Mapping[str, Any] | None]:
    """Bind a current v5 result to current exact Workstation journal truth."""

    if document.get("termination_observation_contract") != (
        CURRENT_TERMINATION_OBSERVATION_CONTRACT
    ):
        return _failure(
            "attempt_termination_observation_invalid",
            "attempt_result.termination_observation_contract",
            "does not name the exact current Workstation observation contract",
        )
    lifecycle = document["lifecycle"]
    requires_observation = lifecycle in CURRENT_TERMINAL_ATTEMPT_STATES
    if not requires_observation:
        if (
            observation is not None
            or attempt_adapter is not None
            or document["termination_observation"] is not None
            or document["termination_observation_sha256"] is not None
        ):
            return _failure(
                "attempt_termination_observation_invalid",
                "attempt_result.termination_observation",
                "a nonterminal current result cannot carry a termination fact",
            )
        return OperationResult(value=None)
    try:
        from research_attempt_adapter import (
            AttemptTerminationObservation,
            ResearchAttemptAdapter,
            ResearchAttemptAdapterError,
        )
    except ImportError as exc:  # pragma: no cover - package wiring failure
        return _failure(
            "attempt_termination_observation_unavailable",
            "attempt_result.termination_observation",
            str(exc),
        )
    if (
        type(observation) is not AttemptTerminationObservation
        or type(attempt_adapter) is not ResearchAttemptAdapter
    ):
        return _failure(
            "attempt_termination_observation_not_issued",
            "attempt_result.termination_observation",
            "current terminal result requires the exact Workstation-issued value and verifier owner",
        )
    try:
        verified = attempt_adapter.verify_issued_attempt_termination_observation(
            observation
        )
    except (ResearchAttemptAdapterError, TypeError, ValueError) as exc:
        return _failure(
            "attempt_termination_observation_not_issued",
            "attempt_result.termination_observation",
            str(exc),
        )
    if verified is not observation:
        return _failure(
            "attempt_termination_observation_not_issued",
            "attempt_result.termination_observation",
            "Workstation did not return the exact verified observation object",
        )
    material = observation.as_dict()
    if (
        canonical_json_bytes(document["termination_observation"])
        != canonical_json_bytes(material)
        or document["termination_observation_sha256"] != observation.digest
    ):
        return _failure(
            "attempt_termination_observation_invalid",
            "attempt_result.termination_observation",
            "does not equal the complete issued Workstation fact and digest",
        )
    bindings = {
        "attempt_id": document["attempt_id"],
        "chain_id": document["attempt_chain_id"],
        "attempt_sequence": document["attempt_sequence"],
        "previous_attempt_id": document["retry_of_attempt_id"],
        "fence_id": document["provider_fence_id"],
        "intent_id": document["execution_intent_id"],
        "attempt_state": lifecycle,
    }
    for key, expected in bindings.items():
        if material[key] != expected:
            return _failure(
                "attempt_termination_observation_invalid",
                f"attempt_result.termination_observation.{key}",
                "does not bind the exact result identity and lifecycle",
            )
    if intent is not None and material["intent_digest"] != intent.digest_sha256:
        return _failure(
            "attempt_termination_observation_invalid",
            "attempt_result.termination_observation.intent_digest",
            "does not bind the exact issued Mission intent digest",
        )
    expected_effect = {
        "none": "none",
        "known": "known_terminal",
        "unknown": "unknown",
    }[material["provider_effect_certainty"]]
    if document["provider_effect"] != expected_effect:
        return _failure(
            "attempt_termination_observation_invalid",
            "attempt_result.provider_effect",
            "does not reflect the issued provider-effect certainty",
        )
    has_late = material["late_observation_sequence"] is not None
    if document["late"] is not has_late:
        return _failure(
            "attempt_termination_observation_invalid",
            "attempt_result.late",
            "does not reflect the issued late-observation binding",
        )
    evidence_failure = _validate_current_result_evidence_projection(
        document,
        observation=observation,
        attempt_adapter=attempt_adapter,
        intent=intent,
    )
    if evidence_failure is not None:
        return OperationResult(value=None, failure=evidence_failure)
    return OperationResult(value=material)


def _validate_persisted_current_termination_observation(
    document: Mapping[str, Any],
    store_record: object,
    *,
    intent: ResearchSessionExecutionIntent,
) -> OperationResult[Mapping[str, Any]]:
    """Recheck current observation semantics through exact Store readback."""

    try:
        from research_attempt_adapter import (
            canonical_json_bytes as workstation_canonical_json_bytes,
        )
        from .workspace_store import PersistedAttemptResultStoreRecord

        if type(store_record) is not PersistedAttemptResultStoreRecord:
            raise TypeError(
                "persisted current result requires the exact Store-issued record"
            )
        store_record.verify_issued()
        material = document["termination_observation"]
        if not isinstance(material, Mapping):
            raise TypeError("persisted termination observation must be an object")
        checks = {
            "document": canonical_json_bytes(store_record.document)
            == canonical_json_bytes(document),
            "result_digest": store_record.result_digest
            == _sha256(canonical_json_bytes(document)),
            "intent_id": store_record.intent_id == intent.document["intent_id"],
            "intent_digest": store_record.intent_digest == intent.digest_sha256,
            "session_id": store_record.session_id == document["session_id"],
            "session_revision": store_record.session_revision
            == intent.document["session_revision"],
            "attempt_id": store_record.attempt_id == document["attempt_id"],
            "observation_contract": document.get(
                "termination_observation_contract"
            )
            == CURRENT_TERMINATION_OBSERVATION_CONTRACT,
            "observation_digest": document.get("termination_observation_sha256")
            == _sha256(
                workstation_canonical_json_bytes(
                    {
                        "schema": CURRENT_TERMINATION_OBSERVATION_CONTRACT,
                        **material,
                    }
                )
            ),
        }
        stale = [key for key, valid in checks.items() if not valid]
        if stale:
            raise ValueError(
                "persisted current result differs from its exact Store readback: "
                + ", ".join(stale)
            )
        bindings = {
            "attempt_id": document["attempt_id"],
            "chain_id": document["attempt_chain_id"],
            "attempt_sequence": document["attempt_sequence"],
            "previous_attempt_id": document["retry_of_attempt_id"],
            "fence_id": document["provider_fence_id"],
            "intent_id": document["execution_intent_id"],
            "intent_digest": intent.digest_sha256,
            "attempt_state": document["lifecycle"],
        }
        for key, expected in bindings.items():
            if material[key] != expected:
                raise ValueError(
                    f"persisted termination observation {key} binding is stale"
                )
        expected_effect = {
            "none": "none",
            "known": "known_terminal",
            "unknown": "unknown",
        }[material["provider_effect_certainty"]]
        if document["provider_effect"] != expected_effect:
            raise ValueError(
                "persisted provider-effect certainty differs from its result"
            )
        if document["late"] is not (
            material["late_observation_sequence"] is not None
        ):
            raise ValueError("persisted late-observation binding is stale")
    except (KeyError, TypeError, ValueError) as exc:
        return _failure(
            "attempt_termination_observation_invalid",
            "attempt_result.termination_observation",
            str(exc),
        )
    return OperationResult(value=material)


def _result_lifecycle_event_projection(event: object) -> Mapping[str, Any]:
    """Project exact journal facts into MR-owned lifecycle evidence bytes."""

    from research_attempt_adapter import AttemptEvent

    if type(event) is not AttemptEvent:
        raise TypeError("current result evidence requires exact AttemptEvent values")
    return {
        "sequence": event.sequence,
        "attempt_id": event.attempt_id,
        "operation_key": event.operation_key,
        "event_type": event.event_type,
        "state": event.state.value,
        "recorded_at": event.recorded_at,
        "provider_ref": event.provider_ref,
        "provider_state": (
            event.provider_state.value if event.provider_state is not None else None
        ),
        "detail_code": event.detail_code,
        "evidence_only": event.evidence_only,
        "exit_code": event.exit_code,
        "artifacts": [artifact.as_dict() for artifact in event.artifacts],
    }


def workstation_attempt_intent_binding(
    intent: ResearchSessionExecutionIntent,
) -> object:
    """Map one issued MR v5 intent to Workstation's exact public binding.

    This contract-layer mapper is the singular expected-binding owner used when
    accepting current Workstation facts.  The runtime mapper is migrated to
    delegate to this owner in the subsequent runtime card.
    """

    if type(intent) is not ResearchSessionExecutionIntent:
        raise TypeError("Workstation binding requires the exact issued MR intent")
    intent.verify_issued()
    document = intent.document
    if document.get("schema_version") != 5:
        raise ValueError("Workstation binding requires a current v5 MR intent")
    from research_attempt_adapter import (
        AttemptIntent,
        CancellationPolicy,
        ExecutionPolicyRequirements,
        NetworkPolicy,
        ResourceRequest,
        SandboxPolicy,
        SourceAttachment,
    )

    return AttemptIntent(
        intent_id=document["intent_id"],
        intent_digest=intent.digest_sha256,
        project_id=document["project_id"],
        project_digest=document["project_digest"],
        mission_id=document["mission_id"],
        mission_digest=document["mission_digest"],
        branch_id=document["branch_id"],
        branch_digest=document["branch_digest"],
        strategy_id=document["strategy_id"],
        strategy_digest=document["strategy_digest"],
        session_id=document["session_id"],
        session_digest=document["session_digest"],
        context_id=document["context_id"],
        context_digest=document["context_digest"],
        semantic_work_unit_id=document["semantic_work_unit_id"],
        semantic_work_unit_digest=document["semantic_work_unit_digest"],
        configuration_id=document["configuration_id"],
        configuration_digest=document["configuration_digest"],
        coordination_id=document["coordination_id"],
        coordination_digest=document["coordination_digest"],
        authorization_id=document["authorization_id"],
        authorization_digest=document["authorization_digest"],
        source_commit=document["source_commit"],
        source_digest=document["source_tree_sha256"],
        provider_id=document["provider_id"],
        provider_profile=document["provider_profile"],
        model_profile=document["model_profile"],
        reasoning_effort=document["reasoning_effort"],
        sandbox_policy=SandboxPolicy(document["sandbox_policy"]),
        resource_request=ResourceRequest(**deep_thaw(document["resource_request"])),
        allowed_tools=tuple(document["allowed_tools"]),
        network_policy=NetworkPolicy(document["network_policy"]),
        network_allowlist=tuple(document["network_allowlist"]),
        cancellation_policy=CancellationPolicy(
            **deep_thaw(document["cancellation_policy"])
        ),
        execution_policy_requirements=ExecutionPolicyRequirements(
            **deep_thaw(document["execution_policy_requirements"])
        ),
        execution_policy_sha256=document["execution_policy_sha256"],
        context_composition_policy_sha256=document[
            "context_composition_policy_sha256"
        ],
        provider_input_capability_sha256=document[
            "provider_input_capability_sha256"
        ],
        source_attachments=tuple(
            SourceAttachment(**deep_thaw(item))
            for item in document["source_attachments"]
        ),
        working_directory=document["working_directory"],
        prompt_path=document["prompt_path"],
        prompt_digest=document["prompt_digest"],
        output_root=document["output_root"],
    )


def _validate_current_result_evidence_projection(
    document: Mapping[str, Any],
    *,
    observation: object,
    attempt_adapter: object,
    intent: ResearchSessionExecutionIntent,
) -> OperationFailure | None:
    """Bind result evidence to exact current journal bytes, never retry authority."""

    try:
        from research_attempt_adapter import ResearchAttemptAdapterError

        record = attempt_adapter.journal.get_attempt(observation.attempt_id)
        expected_intent = workstation_attempt_intent_binding(intent)
        if record.intent != expected_intent:
            raise ValueError("Attempt journal intent differs from the exact MR intent")
        if record.intent.binding_digest != observation.intent_binding_digest:
            raise ValueError("Attempt intent binding differs from the issued observation")
        fence, _active = attempt_adapter.journal.get_fence(observation.fence_id)
        if not fence.matches(record.intent):
            raise ValueError("Attempt provider fence differs from its exact intent")
        if (
            document["provider_fence_digest"] != fence.binding_digest
            or document["provider_fence_id"] != fence.fence_id
        ):
            raise ValueError("result provider fence differs from journal authority")
        events = tuple(attempt_adapter.journal.events(observation.attempt_id))
        projections = tuple(
            _result_lifecycle_event_projection(event) for event in events
        )
        if not events:
            raise ValueError("Attempt history is empty")
        if any(item["attempt_id"] != observation.attempt_id for item in projections):
            raise ValueError("Attempt history crosses identity")
        by_sequence = {event.sequence: event for event in events}
        if len(by_sequence) != len(events):
            raise ValueError("Attempt event history contains duplicate sequences")
        termination = by_sequence.get(observation.termination_event_sequence)
        if (
            termination is None
            or termination.state.value != observation.attempt_state.value
        ):
            raise ValueError("termination event binding is stale")
        for role in ("primary", "late"):
            sequence = getattr(observation, f"{role}_observation_sequence")
            digest = getattr(observation, f"{role}_observation_sha256")
            provider_state = getattr(observation, f"{role}_provider_state")
            if sequence is None:
                if digest is not None or provider_state is not None:
                    raise ValueError(f"{role} observation binding is partial")
                continue
            event = by_sequence.get(sequence)
            if (
                event is None
                or digest is None
                or event.provider_state is not provider_state
                or (role == "primary" and event.sequence != termination.sequence)
                or (role == "late" and (
                    event.sequence <= termination.sequence
                    or event.event_type != "late_result"
                    or not event.evidence_only
                ))
            ):
                raise ValueError(f"{role} observation binding is stale")
        selected = (
            by_sequence[observation.late_observation_sequence]
            if observation.late_observation_sequence is not None
            else by_sequence[observation.primary_observation_sequence]
            if observation.primary_observation_sequence is not None
            else termination
        )
        lifecycle_bytes = canonical_json_bytes(
            {
                "schema": "mathematical_research.workstation_lifecycle_evidence.v1",
                "attempt_id": observation.attempt_id,
                "events": list(projections),
            }
        )
        lifecycle_digest = _sha256(lifecycle_bytes)
        sealed_artifacts = [artifact.as_dict() for artifact in selected.artifacts]
        raw_references = [
            {
                "kind": "events",
                "uri": f"workstation-journal://{observation.attempt_id}/events",
                "sha256": lifecycle_digest,
                "byte_length": len(lifecycle_bytes),
            },
            *(
                {
                    "kind": "final_output",
                    "uri": (
                        "workstation-artifact://"
                        f"{observation.attempt_id}/{artifact.sha256}"
                    ),
                    "sha256": artifact.sha256,
                    "byte_length": artifact.size_bytes,
                }
                for artifact in selected.artifacts
            ),
        ]
        before_effect = observation.provider_effect_certainty.value == "none"
        launch_event = next(
            (event for event in events if event.event_type == "launch_requested"),
            None,
        )
        started_at = None if before_effect else (
            launch_event.recorded_at if launch_event is not None else None
        )
        finished_at = termination.recorded_at
        receipt_sha256 = _sha256(
            canonical_json_bytes(
                {
                    "attempt_id": observation.attempt_id,
                    "lifecycle": observation.attempt_state.value,
                    "lifecycle_evidence_sha256": lifecycle_digest,
                    "sealed_artifacts": sealed_artifacts,
                }
            )
        )
        expected = {
            "provider_attempt_ref": selected.provider_ref,
            "lifecycle_evidence_sha256": lifecycle_digest,
            "sealed_artifacts": sealed_artifacts,
            "output_artifact_sha256": sealed_artifact_set_digest(sealed_artifacts),
            "receipt_sha256": receipt_sha256,
            "raw_measurement_refs": raw_references,
            "started_at": started_at,
            "finished_at": finished_at,
        }
        for key, value in expected.items():
            if canonical_json_bytes(document[key]) != canonical_json_bytes(value):
                return OperationFailure(
                    "attempt_result_evidence_mismatch",
                    f"attempt_result.{key}",
                    "does not equal the exact current Workstation journal projection",
                )
        verified = attempt_adapter.verify_issued_attempt_termination_observation(
            observation
        )
        if verified is not observation:
            raise ValueError("Workstation did not return the exact observation")
    except (ResearchAttemptAdapterError, KeyError, TypeError, ValueError) as exc:
        return OperationFailure(
            "attempt_result_evidence_mismatch",
            "attempt_result",
            str(exc),
        )
    return None


def validate_attempt_result_envelope(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
    intent: ResearchSessionExecutionIntent | None = None,
    termination_observation: object | None = None,
    attempt_adapter: object | None = None,
    _persisted_result_record: object | None = None,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Validate a Workstation-owned result reference and its lifecycle semantics."""

    if not isinstance(document, Mapping):
        return _failure("attempt_contract_invalid", "attempt_result", "must be an object")
    if intent is not None:
        if type(intent) is not ResearchSessionExecutionIntent:
            return _failure(
                "attempt_intent_mismatch",
                "execution_intent",
                "must be an exact explicit-source validated Session intent",
            )
        try:
            intent.verify_issued()
        except (TypeError, ValueError) as exc:
            return _failure(
                "attempt_intent_mismatch",
                "execution_intent",
                str(exc),
            )
    relative, version_failure = _schema_path_for_version(
        document,
        legacy=LEGACY_ATTEMPT_RESULT_ENVELOPE_SCHEMA_REPO_PATH,
        v3=ATTEMPT_RESULT_ENVELOPE_V3_SCHEMA_REPO_PATH,
        v4=ATTEMPT_RESULT_ENVELOPE_V4_SCHEMA_REPO_PATH,
        v5=ATTEMPT_RESULT_ENVELOPE_V5_SCHEMA_REPO_PATH,
        contract_name="attempt_result",
    )
    if version_failure is not None or relative is None:
        return version_failure or _failure(
            "attempt_contract_version_unsupported",
            "attempt_result.schema_version",
            "contract version cannot be resolved",
        )
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative=relative,
        contract_name="attempt_result",
    )
    if failed is not None:
        return failed
    is_current_v5 = (
        document["schema_version"] == 5
        and "termination_observation_contract" in document
    )
    if is_current_v5 and intent is None:
        return _failure(
            "attempt_intent_mismatch",
            "execution_intent",
            "current v5 result requires the exact issued Session intent",
        )
    if not is_current_v5 and (
        termination_observation is not None
        or attempt_adapter is not None
        or _persisted_result_record is not None
    ):
        return _failure(
            "attempt_termination_observation_invalid",
            "attempt_result.termination_observation",
            "legacy result contracts cannot consume current Workstation authority",
        )
    current_observation_material: Mapping[str, Any] | None = None
    if is_current_v5:
        assert intent is not None
        if _persisted_result_record is not None:
            if termination_observation is not None or attempt_adapter is not None:
                return _failure(
                    "attempt_termination_observation_invalid",
                    "attempt_result.termination_observation",
                    "persisted Store readback cannot be combined with live Workstation authority",
                )
            observed = _validate_persisted_current_termination_observation(
                document,
                _persisted_result_record,
                intent=intent,
            )
        else:
            observed = _validate_current_termination_observation(
                document,
                termination_observation,
                intent=intent,
                attempt_adapter=attempt_adapter,
            )
        if observed.failure is not None:
            return OperationResult(value=None, failure=observed.failure)
        current_observation_material = observed.value
    if document["schema_version"] in {4, 5} and (
        (document["branch_id"] is None) != (document["strategy_id"] is None)
    ):
        return _failure(
            "attempt_contract_invalid",
            "attempt_result.branch_id",
            "current Branch and Strategy ownership must be wholly present or wholly absent",
        )
    lifecycle = document["lifecycle"]
    terminal_lifecycles = (
        set(CURRENT_TERMINAL_ATTEMPT_STATES)
        if is_current_v5
        else {"succeeded", "failed", "cancelled"}
    )
    if document["terminal"] != (lifecycle in terminal_lifecycles):
        return _failure("attempt_lifecycle_invalid", "attempt_result.terminal", "does not match lifecycle")
    if lifecycle == "unknown":
        expected_unknown_state = (
            "blocked_unknown"
            if document["schema_version"] in {3, 4, 5}
            else "reserved"
        )
        if (
            not document["unknown_effect"]
            or document["settlement_state"] != expected_unknown_state
        ):
            return _failure("attempt_unknown_blocks", "attempt_result", "unknown outcome must preserve reservation and block semantic settlement")
    elif document["unknown_effect"]:
        return _failure("attempt_lifecycle_invalid", "attempt_result.unknown_effect", "is allowed only for unknown lifecycle")
    if document["late"]:
        expected_late_settlement = (
            "blocked_unknown" if is_current_v5 and lifecycle == "unknown" else "evidence_only"
        )
        if (
            not document["terminal"]
            or document["settlement_state"] != expected_late_settlement
        ):
            return _failure("attempt_late_result_invalid", "attempt_result", "late result must be terminal evidence-only")
    elif (
        lifecycle in terminal_lifecycles
        and lifecycle not in {"unknown", "fenced"}
        and document["settlement_state"] != "eligible"
    ):
        return _failure("attempt_settlement_invalid", "attempt_result.settlement_state", "on-time terminal result may only be marked eligible for semantic settlement")
    elif is_current_v5 and lifecycle == "fenced" and document[
        "settlement_state"
    ] != "evidence_only":
        return _failure(
            "attempt_settlement_invalid",
            "attempt_result.settlement_state",
            "fenced current result is operational evidence only",
        )
    elif lifecycle in {
        "planned",
        "leased",
        "prepared",
        "launch_requested",
        "running",
        "cancel_requested",
        "unknown",
        "fenced",
    } and document["settlement_state"] not in {
        "reserved",
        "evidence_only",
        "blocked_unknown",
    }:
        return _failure("attempt_settlement_invalid", "attempt_result.settlement_state", "nonterminal or unknown result must preserve reservation")
    started, started_failure = _timestamp(
        document["started_at"], "attempt_result.started_at", nullable=True
    )
    if started_failure is not None:
        return started_failure
    finished, finished_failure = _timestamp(
        document["finished_at"], "attempt_result.finished_at", nullable=True
    )
    if finished_failure is not None:
        return finished_failure
    output = document["output_artifact_sha256"]
    receipt = document["receipt_sha256"]
    if lifecycle in {"planned", "leased", "prepared"} and any(
        value is not None for value in (started, finished, output, receipt)
    ):
        return _failure("attempt_lifecycle_invalid", "attempt_result", "planned/leased result cannot claim start, finish, output, or receipt")
    if lifecycle in {"launch_requested", "running", "cancel_requested"} and (
        started is None
        or finished is not None
        or output is not None
        or receipt is not None
    ):
        return _failure("attempt_lifecycle_invalid", "attempt_result", "running result requires only a start timestamp")
    if is_current_v5 and current_observation_material is not None:
        termination_class = current_observation_material["termination_class"]
        before_launch = termination_class in {
            "cancelled_before_effect",
            "provider_rejected_before_effect",
            "fenced_before_effect",
        }
        if finished is None or receipt is None:
            return _failure(
                "attempt_lifecycle_invalid",
                "attempt_result",
                "current operational terminal requires a finish and receipt",
            )
        if before_launch:
            if started is not None or document["provider_attempt_ref"] is not None:
                return _failure(
                    "attempt_lifecycle_invalid",
                    "attempt_result.started_at",
                    "pre-effect termination before launch cannot claim a start or provider reference",
                )
        elif started is None:
            return _failure(
                "attempt_lifecycle_invalid",
                "attempt_result.started_at",
                "post-launch operational termination requires a start timestamp",
            )
        if started is not None and finished < started:
            return _failure(
                "attempt_timestamp_invalid",
                "attempt_result.finished_at",
                "precedes started_at",
            )
        if lifecycle == "succeeded" and output is None:
            return _failure(
                "attempt_lifecycle_invalid",
                "attempt_result.output_artifact_sha256",
                "successful result requires output",
            )
    elif lifecycle == "unknown" and (
        started is None or finished is not None or output is not None
    ):
        return _failure("attempt_lifecycle_invalid", "attempt_result", "unknown result requires a start, no finish, and no final output")
    elif lifecycle in {"succeeded", "failed", "cancelled"}:
        if started is None or finished is None or receipt is None:
            return _failure("attempt_lifecycle_invalid", "attempt_result", "terminal result requires start, finish, and receipt")
        if finished < started:
            return _failure("attempt_timestamp_invalid", "attempt_result.finished_at", "precedes started_at")
        if lifecycle == "succeeded" and output is None:
            return _failure("attempt_lifecycle_invalid", "attempt_result.output_artifact_sha256", "successful result requires output")
    if document["schema_version"] in {3, 4, 5}:
        artifacts = document["sealed_artifacts"]
        if document["output_artifact_sha256"] != sealed_artifact_set_digest(
            artifacts
        ):
            return _failure(
                "attempt_artifact_binding_invalid",
                "attempt_result.output_artifact_sha256",
                "does not bind the exact Workstation-sealed artifact inventory",
            )
        if lifecycle == "succeeded" and not artifacts:
            return _failure(
                "attempt_artifact_binding_invalid",
                "attempt_result.sealed_artifacts",
                "successful Attempt requires at least one verified sealed artifact",
            )
        if not is_current_v5 and lifecycle == "fenced" and (
            document["provider_effect"] != "none"
            or document["settlement_state"] != "evidence_only"
        ):
            return _failure(
                "attempt_lifecycle_invalid",
                "attempt_result",
                "fenced Attempt is proof-neutral evidence-only with no provider effect",
            )
        expected_provider_effect = None if is_current_v5 else (
            "unknown"
            if lifecycle == "unknown"
            else "known_terminal"
            if lifecycle in terminal_lifecycles
            else "none"
        )
        if (
            expected_provider_effect is not None
            and document["provider_effect"] != expected_provider_effect
        ):
            return _failure(
                "attempt_lifecycle_invalid",
                "attempt_result.provider_effect",
                "does not match the observed Workstation lifecycle",
            )
        if intent is not None and document[
            "execution_policy_requirements_sha256"
        ] != execution_policy_requirements_digest(intent.document):
            return _failure(
                "attempt_intent_mismatch",
                "attempt_result.execution_policy_requirements_sha256",
                "does not bind the Workstation enforcement minima",
            )
    if document["attempt_sequence"] == 1:
        if document["retry_of_attempt_id"] is not None or (
            document["schema_version"] == 1
            and document["attempt_chain_id"] != document["attempt_id"]
        ):
            return _failure(
                "attempt_retry_invalid",
                "attempt_result",
                "first Attempt must have no retry parent and obey its versioned chain identity",
            )
    elif document["retry_of_attempt_id"] is None:
        return _failure("attempt_retry_invalid", "attempt_result.retry_of_attempt_id", "retry sequence requires a parent Attempt")
    if intent is not None:
        expected = intent.document
        comparisons = {
            "execution_intent_id": expected["intent_id"],
            "session_id": expected["session_id"],
            "semantic_intent_sha256": expected["semantic_intent_sha256"],
        }
        if document["schema_version"] in {3, 4, 5}:
            if expected.get("schema_version") != document["schema_version"]:
                return _failure(
                    "attempt_intent_mismatch",
                    "attempt_result.schema_version",
                    "generic result requires the exact companion Mission Session intent version",
                )
            comparisons.update(
                {
                    "project_id": expected["project_id"],
                    "mission_id": expected["mission_id"],
                    "branch_id": expected["branch_id"],
                    "strategy_id": expected["strategy_id"],
                    "context_id": expected["context_id"],
                    "semantic_work_unit_id": expected["semantic_work_unit_id"],
                    "configuration_id": expected["configuration_id"],
                    "coordination_id": expected["coordination_id"],
                    "coordination_digest": expected["coordination_digest"],
                    "authorization_id": expected["authorization_id"],
                    "authorization_digest": expected["authorization_digest"],
                    "provider_fence_id": expected["provider_fence_id"],
                    "provider_id": expected["provider_id"],
                    "provider_profile": expected["provider_profile"],
                    "model_profile": expected["model_profile"],
                    "reasoning_effort": expected["reasoning_effort"],
                    "input_artifact_sha256": expected["source_tree_sha256"],
                }
            )
        for key, value in comparisons.items():
            if document[key] != value:
                return _failure("attempt_intent_mismatch", f"attempt_result.{key}", "does not match the frozen Session intent")
        created, created_failure = _timestamp(
            expected["created_at"], "execution_intent.created_at"
        )
        if created_failure is not None:
            return created_failure
        if started is not None and created is not None and started < created:
            return _failure("attempt_timestamp_invalid", "attempt_result.started_at", "precedes the execution intent")
    material = deep_thaw(document)
    digest = _sha256(canonical_json_bytes(material))
    value = ResearchAttemptResultEnvelope(
        material,
        digest,
        _issuer_token=_ATTEMPT_RESULT_ISSUER_TOKEN,
        _issuer_seal=_contract_value_issuer_seal(
            "research_attempt_result_envelope",
            material,
            digest,
        ),
    )
    return OperationResult(
        value=value,
        metrics={
            "schema_version": int(document["schema_version"]),
            "terminal": document["terminal"],
            "late": document["late"],
            "unknown_effect": document["unknown_effect"],
        },
    )


def validate_retry_result(
    original: ResearchAttemptResultEnvelope,
    retry: ResearchAttemptResultEnvelope,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Require a new Attempt identity with byte-identical semantic intent."""

    if type(original) is not ResearchAttemptResultEnvelope or type(
        retry
    ) is not ResearchAttemptResultEnvelope:
        return _failure(
            "attempt_retry_invalid",
            "attempt_result",
            "retry validation requires exact explicit-source validated results",
        )
    try:
        original.verify_issued()
        retry.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            "attempt_retry_invalid",
            "attempt_result",
            str(exc),
        )

    left = original.document
    right = retry.document
    left_current = left.get("termination_observation_contract") == (
        CURRENT_TERMINATION_OBSERVATION_CONTRACT
    )
    right_current = right.get("termination_observation_contract") == (
        CURRENT_TERMINATION_OBSERVATION_CONTRACT
    )
    if left_current != right_current:
        return _failure(
            "attempt_retry_invalid",
            "retry_attempt.termination_observation_contract",
            "retry cannot cross the current and legacy result contracts",
        )
    if left["lifecycle"] == "unknown" or left["unknown_effect"]:
        return _failure("attempt_unknown_blocks", "original_attempt.lifecycle", "unknown Attempt blocks retry until reconciled")
    if left_current:
        observation = left["termination_observation"]
        if (
            not isinstance(observation, Mapping)
            or observation["termination_class"] not in (
                CURRENT_RETRYABLE_TERMINATION_CLASSES
            )
            or left["late"]
        ):
            return _failure(
                "attempt_retry_invalid",
                "original_attempt.termination_observation.termination_class",
                "current v1 policy retries only an on-time provider_failed fact",
            )
    elif (
        left["lifecycle"] not in {"failed", "cancelled"}
        or not left["terminal"]
        or left["late"]
        or left["unknown_effect"]
    ):
        return _failure("attempt_retry_invalid", "original_attempt.lifecycle", "retry requires an on-time terminal failed or cancelled Attempt")
    if right["attempt_id"] == left["attempt_id"]:
        return _failure("attempt_retry_invalid", "retry_attempt.attempt_id", "retry requires a new Attempt identity")
    if right["retry_of_attempt_id"] != left["attempt_id"]:
        return _failure("attempt_retry_invalid", "retry_attempt.retry_of_attempt_id", "must bind the original Attempt")
    if right["attempt_chain_id"] != left["attempt_chain_id"]:
        return _failure("attempt_retry_invalid", "retry_attempt.attempt_chain_id", "must preserve the Attempt chain identity")
    if right["attempt_sequence"] != left["attempt_sequence"] + 1:
        return _failure("attempt_retry_invalid", "retry_attempt.attempt_sequence", "must advance the Attempt chain exactly once")
    for key in (
        "execution_intent_id",
        "session_id",
        "semantic_intent_sha256",
        "input_artifact_sha256",
    ):
        if right[key] != left[key]:
            return _failure("attempt_retry_semantic_drift", f"retry_attempt.{key}", "retry changed frozen semantic identity")
    return OperationResult(value=retry)


def derive_session_attempt_disposition_binding(
    observation: object,
    *,
    attempt_adapter: object,
    attempt_policy: Mapping[str, Any],
    execution_chain_entry: Mapping[str, Any],
    disposition_id: str,
    transition_sequence: int,
) -> OperationResult[Mapping[str, Any] | None]:
    """Derive one proof-neutral current disposition from an issued fact.

    Late provider evidence never changes an existing UNKNOWN disposition.  A
    first observation recovered only after that evidence still materializes
    the missing UNKNOWN block on the exact current execution-chain tail.
    """

    try:
        from research_attempt_adapter import (
            AttemptTerminationObservation,
            ResearchAttemptAdapter,
            ResearchAttemptAdapterError,
        )
    except ImportError as exc:  # pragma: no cover - package wiring failure
        return _failure(
            "attempt_termination_observation_unavailable",
            "attempt_disposition.termination_observation",
            str(exc),
        )
    if (
        type(observation) is not AttemptTerminationObservation
        or type(attempt_adapter) is not ResearchAttemptAdapter
    ):
        return _failure(
            "attempt_termination_observation_not_issued",
            "attempt_disposition.termination_observation",
            "requires the exact Workstation-issued value and verifier owner",
        )
    try:
        verified = attempt_adapter.verify_issued_attempt_termination_observation(
            observation
        )
    except (ResearchAttemptAdapterError, TypeError, ValueError) as exc:
        return _failure(
            "attempt_termination_observation_not_issued",
            "attempt_disposition.termination_observation",
            str(exc),
        )
    if verified is not observation:
        return _failure(
            "attempt_termination_observation_not_issued",
            "attempt_disposition.termination_observation",
            "Workstation did not return the exact verified observation object",
        )
    if not isinstance(attempt_policy, Mapping) or set(attempt_policy) != {
        "schema_version",
        "max_attempts",
        "retryable_termination_classes",
    }:
        return _failure(
            "attempt_policy_invalid",
            "attempt_disposition.attempt_policy",
            "does not have the closed current shape",
        )
    max_attempts = attempt_policy["max_attempts"]
    retryable = attempt_policy["retryable_termination_classes"]
    if (
        attempt_policy["schema_version"] != 1
        or isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or max_attempts < 1
        or retryable
        not in ([], ["provider_failed"], (), ("provider_failed",))
        or (max_attempts == 1 and bool(retryable))
        or (max_attempts > 1 and list(retryable) != ["provider_failed"])
    ):
        return _failure(
            "attempt_policy_invalid",
            "attempt_disposition.attempt_policy",
            "v1 allows no retries at max one and provider_failed only above one",
        )
    if not isinstance(disposition_id, str) or not disposition_id:
        return _failure(
            "attempt_disposition_invalid",
            "attempt_disposition.disposition_id",
            "must be nonempty",
        )
    if observation.attempt_sequence > max_attempts:
        return _failure(
            "attempt_policy_invalid",
            "attempt_disposition.attempt_sequence",
            "exceeds the frozen Session maximum Attempt count",
        )
    if (
        isinstance(transition_sequence, bool)
        or not isinstance(transition_sequence, int)
        or transition_sequence < 1
    ):
        return _failure(
            "attempt_disposition_invalid",
            "attempt_disposition.transition_sequence",
            "must be a positive integer",
        )
    if (
        not isinstance(execution_chain_entry, Mapping)
        or set(execution_chain_entry) != {"attempt_id", "current_disposition"}
        or execution_chain_entry["attempt_id"] != observation.attempt_id
    ):
        return _failure(
            "attempt_disposition_invalid",
            "attempt_disposition.execution_chain_entry",
            "must be the exact closed current chain entry for the observed Attempt",
        )
    current_disposition = execution_chain_entry["current_disposition"]
    if current_disposition is not None:
        if (
            not isinstance(current_disposition, Mapping)
            or set(current_disposition)
            != {
                "disposition_id",
                "disposition_sha256",
                "action",
                "termination_observation_sha256",
            }
            or not isinstance(current_disposition["disposition_id"], str)
            or not current_disposition["disposition_id"]
            or not isinstance(current_disposition["disposition_sha256"], str)
            or re.fullmatch(
                r"[0-9a-f]{64}", current_disposition["disposition_sha256"]
            )
            is None
            or not isinstance(current_disposition["action"], str)
            or current_disposition["action"] not in CURRENT_ATTEMPT_DISPOSITION_ACTIONS
            or not isinstance(
                current_disposition["termination_observation_sha256"], str
            )
            or re.fullmatch(
                r"[0-9a-f]{64}",
                current_disposition["termination_observation_sha256"],
            )
            is None
        ):
            return _failure(
                "attempt_disposition_invalid",
                "attempt_disposition.execution_chain_entry.current_disposition",
                "is not the exact closed current disposition shape",
            )
    document = observation.as_dict()
    if document["late_observation_sequence"] is not None:
        if document["termination_class"] != "unknown_effect":
            return _failure(
                "attempt_disposition_invalid",
                "attempt_disposition.termination_observation",
                "late evidence may only preserve an UNKNOWN termination",
            )
        if current_disposition is not None:
            if current_disposition["action"] != "blocked_unknown":
                return _failure(
                    "attempt_disposition_conflict",
                    "attempt_disposition.execution_chain_entry.current_disposition",
                    "late UNKNOWN evidence conflicts with the current disposition",
                )
            return OperationResult(
                value=None,
                metrics={"late_observation_evidence_only": True},
            )
    elif current_disposition is not None:
        return _failure(
            "attempt_disposition_conflict",
            "attempt_disposition.execution_chain_entry.current_disposition",
            "the observed Attempt already has a current disposition",
        )
    reason = document["termination_class"]
    if reason == "unknown_effect":
        action = "blocked_unknown"
    elif reason == "provider_succeeded":
        action = "semantic_pending"
    elif (
        reason == "provider_failed"
        and observation.attempt_sequence < max_attempts
    ):
        action = "retry_authorized"
    else:
        action = "terminal_operational"
    material = {
        "schema_version": 1,
        "kind": "session_attempt_disposition",
        "disposition_id": disposition_id,
        "attempt_id": observation.attempt_id,
        "transition_sequence": transition_sequence,
        "action": action,
        "normalized_reason": reason,
        "termination_observation_sha256": observation.digest,
    }
    disposition_sha256 = _sha256(canonical_json_bytes(material))
    metrics: dict[str, Any] = {"action": action, "normalized_reason": reason}
    if document["late_observation_sequence"] is not None:
        metrics["late_observation_evidence_only"] = True
    return OperationResult(
        value={
            "disposition_id": disposition_id,
            "disposition_sha256": disposition_sha256,
            "action": action,
            "termination_observation_sha256": observation.digest,
        },
        metrics=metrics,
    )


def validate_intent_against_mission(
    intent: ResearchSessionExecutionIntent,
    mission_bundle: MissionBundle,
    *,
    _require_forward_authority: bool = True,
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Prove that an intent is a restrictive projection of Mission authority."""

    if type(intent) is not ResearchSessionExecutionIntent:
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent",
            "requires an exact explicit-source validated Session intent",
        )
    try:
        intent.verify_issued()
    except (TypeError, ValueError) as exc:
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent",
            str(exc),
        )
    if type(mission_bundle) is not MissionBundle:
        return _failure(
            "attempt_mission_scope_invalid",
            "mission_bundle",
            "requires an exact MissionBundle",
        )

    document = intent.document
    bundle = mission_bundle.document
    is_generic = document.get("schema_version") in {3, 4, 5}
    has_explicit_topology = document.get("schema_version") in {4, 5}
    topology = document["topology"] if has_explicit_topology else "branch_work"
    missions = [item for item in bundle["missions"] if item["mission_id"] == document["mission_id"]]
    contexts = [item for item in bundle["contexts"] if item["context_id"] == document["context_id"]]
    sessions = [item for item in bundle["sessions"] if item["session_id"] == document["session_id"]]
    strategies = (
        [
            item
            for item in bundle["strategies"]
            if item["strategy_id"] == document["strategy_id"]
        ]
        if topology == "branch_work"
        else []
    )
    branches = (
        [
            item
            for item in bundle["branches"]
            if item["branch_id"] == document["branch_id"]
        ]
        if topology == "branch_work"
        else []
    )
    required_topology = (missions, contexts, sessions) + (
        (strategies, branches) if topology == "branch_work" else ()
    )
    if any(len(items) != 1 for items in required_topology):
        return _failure("attempt_mission_scope_invalid", "execution_intent", "contains an unresolved Mission topology reference")
    mission, context, session = missions[0], contexts[0], sessions[0]
    strategy = strategies[0] if strategies else None
    branch = branches[0] if branches else None
    if is_generic:
        bindings = derive_mission_intent_bindings(
            mission_bundle, str(document["session_id"])
        )
        if not bindings.ok or bindings.value is None:
            return OperationResult(value=None, failure=bindings.failure)
        for key, expected in bindings.value.items():
            if not _require_forward_authority and key == "mission_digest":
                # Settlement advances the owning Mission control revision and
                # therefore its complete record digest.  A frozen intent still
                # binds the immutable Session-era revision/authorization/
                # control tuple checked below; it cannot require the current
                # post-settlement Mission bytes to equal the pre-effect digest.
                continue
            if document[key] != expected:
                return _failure(
                    "attempt_mission_scope_invalid",
                    f"execution_intent.{key}",
                    "does not bind the exact current Mission identity",
                )
        if (
            document["prompt_digest"] != session["context_packet_sha256"]
            or document["context_revision"] != session["context_revision"]
            or (
                has_explicit_topology
                and (
                    document["topology"] != session["topology"]
                    or document["session_function"] != session["session_function"]
                    or canonical_json_bytes(
                        {"input_references": deep_thaw(document["input_references"])}
                    )
                    != canonical_json_bytes(
                        {"input_references": deep_thaw(session["input_references"])}
                    )
                )
            )
        ):
            return _failure(
                "attempt_mission_scope_invalid",
                "execution_intent.prompt_digest",
                "does not bind the Session's exact Context packet and revision",
            )
        if has_explicit_topology:
            manifest = context["context_manifest"]
            if (
                document["execution_policy_sha256"]
                != manifest["execution_policy_sha256"]
                or document["context_composition_policy_sha256"]
                != manifest["selection_policy_sha256"]
            ):
                return _failure(
                    "attempt_mission_scope_invalid",
                    "execution_intent.execution_policy_sha256",
                    "does not bind the persisted Context execution and composition policies",
                )
    forward_binding_failed = (
        _require_forward_authority
        and (
            not mission["effective"]
            or mission["lifecycle"] != "active"
            or session["lifecycle"] != "active"
            or (
                topology == "branch_work"
                and (
                    strategy is None
                    or branch is None
                    or not strategy["is_current"]
                    or strategy["lifecycle"] != "active"
                    or branch["current_strategy_id"] != strategy["strategy_id"]
                )
            )
        )
    )
    historical_binding_failed = (
        not _require_forward_authority
        and (
            session["lifecycle"] not in {"active", "held", "closed"}
            or (
                session["lifecycle"] == "closed"
                and session.get("semantic_outcome_binding") is None
            )
            or (
                mission["lifecycle"] == "active" and not mission["effective"]
            )
            or (
                mission["lifecycle"] == "held"
                and (mission["effective"] or mission["fence_reason"] is None)
            )
            or mission["lifecycle"] not in {"active", "held"}
        )
    )
    if forward_binding_failed or historical_binding_failed:
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent.session_id",
            "Session and its owning Mission topology do not satisfy the required current or frozen binding",
        )
    intent_coordination = (
        document["coordination_id"] if is_generic else document["coordination_epoch"]
    )
    if (
        document["project_id"] != bundle["project_id"]
        or intent_coordination != bundle["coordination_epoch"]
        or session["project_id"] != document["project_id"]
        or session["coordination_epoch"] != intent_coordination
    ):
        return _failure("attempt_mission_scope_invalid", "execution_intent.project_id", "does not bind the exact Session project and coordination epoch")
    revisions = {
        "mission_revision": session["mission_revision"],
        "context_revision": context["revision"],
        "session_revision": session["revision"],
    }
    if topology == "branch_work":
        revisions.update(
            {
                "strategy_revision": session["strategy_revision"],
                "branch_revision": session["branch_revision"],
            }
        )
    elif has_explicit_topology and (
        document["strategy_revision"] is not None
        or document["branch_revision"] is not None
    ):
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent.topology",
            "mission_support cannot claim Branch or Strategy ownership revisions",
        )
    for key, expected in revisions.items():
        if document[key] != expected:
            return _failure("attempt_mission_scope_invalid", f"execution_intent.{key}", "does not bind the frozen Session topology revision")
    if topology == "branch_work" and (
        strategy is None
        or branch is None
        or strategy["mission_id"] != mission["mission_id"]
        or strategy["branch_id"] != branch["branch_id"]
    ):
        return _failure("attempt_mission_scope_invalid", "execution_intent.strategy_id", "crosses Mission topology")
    session_topology_mismatch = (
        session["context_id"] != context["context_id"]
        or session["mission_id"] != mission["mission_id"]
        or session["topology"] != topology
        or (
            topology == "branch_work"
            and (
                strategy is None
                or branch is None
                or session["strategy_id"] != strategy["strategy_id"]
                or session["branch_id"] != branch["branch_id"]
            )
        )
        or (
            topology == "mission_support"
            and (session["strategy_id"] is not None or session["branch_id"] is not None)
        )
    )
    if session_topology_mismatch:
        return _failure("attempt_mission_scope_invalid", "execution_intent.session_id", "does not bind the frozen Session topology")
    if deep_thaw(document["candidate_revisions"]) != deep_thaw(session["candidate_revisions"]) or document["explicit_no_candidate"] != session["explicit_no_candidate"]:
        return _failure("attempt_mission_scope_invalid", "execution_intent.candidate_revisions", "does not match the frozen Session Candidates")
    for key in ("requested_action", "role", "question", "output_contract_sha256"):
        if document[key] != session[key]:
            return _failure("attempt_mission_scope_invalid", f"execution_intent.{key}", "does not match the frozen Session execution semantics")
    authorizations = [item for item in bundle["authorizations"] if item["authorization_id"] == mission["authorization_id"]]
    if (
        len(authorizations) != 1
        or session["authorization_id"] != mission["authorization_id"]
        or (
            _require_forward_authority
            and mission["authorization_id"] != bundle["effective_authorization_id"]
        )
    ):
        return _failure("attempt_mission_scope_invalid", "execution_intent.mission_id", "Mission authorization is unresolved")
    authorization = authorizations[0]
    if (
        document["authorization_revision"] != session["authorization_revision"]
        or document["control_revision"] != session["control_revision"]
        or session["authorization_revision"] != authorization["authorization_revision"]
        or session["control_revision"] < authorization["control_revision"]
        or session["control_revision"] > mission["control_revision"]
    ):
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent.authorization_revision",
            "does not bind the frozen Session authorization and realized Mission control revision",
        )
    if document["requested_action"] not in authorization["allowed_actions"]:
        return _failure("attempt_mission_scope_invalid", "execution_intent.requested_action", "exceeds Mission action authority")
    if not set(document["allowed_tools"]).issubset(set(authorization["allowed_tools"])):
        return _failure("attempt_mission_scope_invalid", "execution_intent.allowed_tools", "exceeds Mission tool authority")
    allowed_execution_profiles = {
        (
            item["provider_id"],
            item["provider_profile"],
            item["model_profile"],
            item["reasoning_effort"],
        )
        for item in authorization["allowed_execution_profiles"]
    }
    if is_generic:
        authorized_profile = (
            document["provider_id"],
            document["provider_profile"],
            document["model_profile"],
            document["reasoning_effort"],
        ) in allowed_execution_profiles
    else:
        legacy_provider = document["provider_profile"].split(".", 1)[0]
        authorized_profile = any(
            provider_id == legacy_provider
            and provider_profile == document["provider_profile"]
            for provider_id, provider_profile, _model_profile, _reasoning_effort in allowed_execution_profiles
        )
    if not authorized_profile:
        return _failure(
            "attempt_mission_scope_invalid",
            "execution_intent.provider_profile",
            "exceeds exact Mission provider/profile/model/reasoning authority",
        )
    if has_explicit_topology:
        attachment_count = len(document["source_attachments"])
        attachment_bytes = sum(
            int(item["byte_length"]) for item in document["source_attachments"]
        )
        if (
            attachment_count
            > int(authorization["resource_ceilings"]["context_attachment_count"])
            or attachment_bytes
            > int(authorization["resource_ceilings"]["context_attachment_bytes"])
        ):
            return _failure(
                "attempt_mission_scope_invalid",
                "execution_intent.source_attachments",
                "exceeds exact Mission Context attachment authority",
            )
    if document["network_policy"] == "denied":
        if "none" not in authorization["allowed_network_scopes"]:
            return _failure("attempt_mission_scope_invalid", "execution_intent.network_policy", "denied-network execution is outside Mission scope")
    elif not set(document["network_allowlist"]).issubset(set(authorization["allowed_network_scopes"])):
        return _failure("attempt_mission_scope_invalid", "execution_intent.network_allowlist", "exceeds Mission network authority")
    resource_request = document["resource_request"]
    for key, requested in resource_request.items():
        if key == "max_output_bytes" and is_generic:
            disk_ceiling = authorization["resource_ceilings"].get("disk_mb")
            if (
                disk_ceiling is None
                or requested > int(disk_ceiling) * 1024 * 1024
            ):
                return _failure(
                    "attempt_mission_scope_invalid",
                    "execution_intent.resource_request.max_output_bytes",
                    "exceeds the authorized disk-byte ceiling",
                )
            continue
        ceiling = authorization["resource_ceilings"].get(key)
        if ceiling is None or requested > ceiling:
            return _failure("attempt_mission_scope_invalid", f"execution_intent.resource_request.{key}", "exceeds Mission resource authority")
    reservation_states = (
        {"reserved", "held"}
        if _require_forward_authority
        else {"reserved", "held", "settled"}
    )
    if "attempt_policy" in session:
        try:
            required_current = derive_current_attempt_allocation(
                session["attempt_policy"],
                vcpu=resource_request["vcpu"],
                memory_mb=resource_request["memory_mb"],
                disk_mb=resource_request["disk_mb"],
                timeout_seconds=resource_request["timeout_seconds"],
                max_output_bytes=resource_request["max_output_bytes"],
            )
        except (TypeError, ValueError) as exc:
            return _failure(
                "attempt_mission_scope_invalid",
                "execution_intent.resource_request",
                str(exc),
            )
        if int(session["attempt_policy"]["max_attempts"]) > 1 and (
            not has_explicit_topology or document["source_attachments"]
        ):
            return _failure(
                "attempt_mission_scope_invalid",
                "execution_intent.source_attachments",
                "plural Attempt execution requires zero source attachments",
            )
        for key, required in required_current.items():
            ceiling = authorization["resource_ceilings"].get(key)
            if ceiling is None or required > ceiling:
                return _failure(
                    "attempt_mission_scope_invalid",
                    f"execution_intent.resource_request.{key}",
                    "whole-chain allocation exceeds Mission resource authority",
                )
        reserved_current: dict[str, int] = {}
        for reservation in bundle["reservations"]:
            if (
                reservation["session_id"] == document["session_id"]
                and reservation["status"] in reservation_states
            ):
                kind = reservation["resource_kind"]
                reserved_current[kind] = (
                    reserved_current.get(kind, 0) + reservation["amount"]
                )
        for key, required in required_current.items():
            if reserved_current.get(key, 0) < required:
                return _failure(
                    "attempt_reservation_incomplete",
                    f"execution_intent.resource_request.{key}",
                    "Session reservation does not cover the complete whole-chain allocation",
                )
    else:
        required_resources: dict[str, float] = {
            key: float(value)
            for key, value in resource_request.items()
            if key != "max_output_bytes"
        }
        required_resources["vcpu_hours"] = (
            float(resource_request["vcpu"])
            * float(resource_request["timeout_seconds"])
            / 3600.0
        )
        vcpu_hour_ceiling = authorization["resource_ceilings"].get("vcpu_hours")
        if (
            vcpu_hour_ceiling is None
            or required_resources["vcpu_hours"] > vcpu_hour_ceiling
        ):
            return _failure(
                "attempt_mission_scope_invalid",
                "execution_intent.resource_request.vcpu_hours",
                "derived worst-case vCPU-hours exceed Mission resource authority",
            )
        reserved: dict[str, float] = {}
        for reservation in bundle["reservations"]:
            if (
                reservation["session_id"] == document["session_id"]
                and reservation["status"] in reservation_states
            ):
                kind = reservation["resource_kind"]
                reserved[kind] = reserved.get(kind, 0.0) + float(
                    reservation["amount"]
                )
        for key, required in required_resources.items():
            if reserved.get(key, 0.0) < required:
                return _failure(
                    "attempt_reservation_incomplete",
                    f"execution_intent.resource_request.{key}",
                    "Session reservation does not cover the complete worst-case resource request",
                )
    created, created_failure = _timestamp(
        document["created_at"], "execution_intent.created_at"
    )
    if created_failure is not None:
        return created_failure
    expires, expires_failure = _timestamp(
        authorization["expires_at"],
        "mission_authorization.expires_at",
        nullable=True,
    )
    if expires_failure is not None:
        return expires_failure
    if expires is not None and created is not None and created >= expires:
        return _failure(
            "attempt_authorization_expired",
            "execution_intent.created_at",
            "execution intent was not created before effective authorization expiry",
        )
    return OperationResult(value=intent)


def validate_frozen_intent_binding(
    intent: ResearchSessionExecutionIntent,
    mission_bundle: MissionBundle,
) -> OperationResult[ResearchSessionExecutionIntent]:
    """Validate an already-created intent without restoring forward authority."""

    return validate_intent_against_mission(
        intent,
        mission_bundle,
        _require_forward_authority=False,
    )


def validate_attempt_timing_against_mission(
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    mission_bundle: MissionBundle,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Derive Attempt timing validity from Session and authorization state."""

    if not isinstance(intent, ResearchSessionExecutionIntent) or not isinstance(
        result, ResearchAttemptResultEnvelope
    ):
        return _failure(
            "attempt_timing_invalid",
            "attempt_timing",
            "requires validated intent and result value objects",
        )
    scoped = validate_frozen_intent_binding(intent, mission_bundle)
    if not scoped.ok:
        return _failure(
            "attempt_settlement_stale", scoped.failure.location, scoped.failure.message
        )
    bundle = mission_bundle.document
    mission = next(
        item
        for item in bundle["missions"]
        if item["mission_id"] == intent.document["mission_id"]
    )
    authorizations = [
        item
        for item in bundle["authorizations"]
        if item["authorization_id"] == mission["authorization_id"]
    ]
    if len(authorizations) != 1:
        return _failure(
            "attempt_settlement_stale",
            "execution_intent.mission_id",
            "the frozen Mission authorization is unresolved",
        )
    expires, expires_failure = _timestamp(
        authorizations[0]["expires_at"],
        "mission_authorization.expires_at",
        nullable=True,
    )
    if expires_failure is not None:
        return expires_failure
    started, started_failure = _timestamp(
        result.document["started_at"],
        "attempt_result.started_at",
        nullable=True,
    )
    if started_failure is not None:
        return started_failure
    created, created_failure = _timestamp(
        intent.document["created_at"], "execution_intent.created_at"
    )
    if created_failure is not None:
        return created_failure
    if started is not None and created is not None and started < created:
        return _failure(
            "attempt_timestamp_invalid",
            "attempt_result.started_at",
            "precedes the exact execution intent",
        )
    terminal_at = None
    if mission["fenced_at"] is not None:
        terminal_at, terminal_failure = _timestamp(
            mission["fenced_at"], "mission.fenced_at"
        )
        if terminal_failure is not None:
            return terminal_failure
    boundary = min(
        value for value in (expires, terminal_at) if value is not None
    ) if expires is not None or terminal_at is not None else None
    if boundary is not None and started is not None and started >= boundary:
        return _failure(
            "attempt_authorization_expired",
            "attempt_result.started_at",
            "Attempt did not start before its authorization or Mission terminal boundary",
        )
    finished, finished_failure = _timestamp(
        result.document["finished_at"],
        "attempt_result.finished_at",
        nullable=True,
    )
    if finished_failure is not None:
        return finished_failure
    if (
        boundary is not None
        and finished is not None
        and finished >= boundary
        and not result.document["late"]
    ):
        return _failure(
            "attempt_late_result_invalid",
            "attempt_result.late",
            "must mark output completed after its authorization or Mission terminal boundary as late evidence-only",
        )
    return OperationResult(value=result)


def validate_settlement_eligibility(
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    mission_bundle: MissionBundle,
) -> OperationResult[ResearchAttemptResultEnvelope]:
    """Prove that one on-time terminal result may be semantically settled."""

    if not isinstance(intent, ResearchSessionExecutionIntent) or not isinstance(
        result, ResearchAttemptResultEnvelope
    ):
        return _failure("attempt_settlement_invalid", "settlement", "requires validated intent and result value objects")
    scoped = validate_frozen_intent_binding(intent, mission_bundle)
    if not scoped.ok:
        return _failure("attempt_settlement_stale", scoped.failure.location, scoped.failure.message)
    timed = validate_attempt_timing_against_mission(intent, result, mission_bundle)
    if not timed.ok:
        return timed
    intent_document = intent.document
    result_document = result.document
    expected = {
        "execution_intent_id": intent_document["intent_id"],
        "session_id": intent_document["session_id"],
        "semantic_intent_sha256": intent_document["semantic_intent_sha256"],
        "input_artifact_sha256": intent_document["source_tree_sha256"],
    }
    for key, wanted in expected.items():
        if result_document[key] != wanted:
            return _failure("attempt_settlement_stale", f"attempt_result.{key}", "does not match the exact frozen intent")
    if (
        result_document["lifecycle"] not in {"succeeded", "failed", "cancelled"}
        or not result_document["terminal"]
        or result_document["late"]
        or result_document["unknown_effect"]
        or result_document["settlement_state"] != "eligible"
    ):
        return _failure("attempt_settlement_invalid", "attempt_result", "late, unknown, nonterminal, or ineligible result cannot settle")
    sessions = [
        item for item in mission_bundle.document["sessions"]
        if item["session_id"] == intent_document["session_id"]
    ]
    attempt_references = [
        item
        for item in mission_bundle.document["attempt_references"]
        if item["attempt_id"] == result_document["attempt_id"]
    ]
    if len(sessions) == 1 and any(
        key in sessions[0]
        for key in ("attempt_policy", "execution_chain", "execution_chain_sha256")
    ):
        return _failure(
            "attempt_settlement_invalid",
            "settlement",
            "current Sessions require the v7 disposition and final-accounting owner",
        )
    if (
        len(sessions) != 1
        or sessions[0]["lifecycle"] not in {"active", "held"}
        or result_document["attempt_id"] not in sessions[0]["attempt_refs"]
        or len(attempt_references) != 1
        or attempt_references[0]["result_envelope_sha256"]
        != result.digest_sha256
        or attempt_references[0]["intent_sha256"] != intent.digest_sha256
    ):
        return _failure("attempt_settlement_stale", "attempt_result.attempt_id", "Session does not bind this Workstation Attempt")
    return OperationResult(value=result)


def _derive_current_settlement_endpoint(
    before_mission: MissionBundle,
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    *,
    prepared_binding: PreparedAttemptBinding,
    termination_observation: object,
    attempt_adapter: object,
    settlement_id: str,
    reservation_ids: tuple[str, ...],
) -> OperationResult[tuple[MissionBundle, Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]]:
    """Compose the one current prepared/disposition/final-accounting endpoint.

    The PREPARED value is an observation-only Store input.  This compositor
    grants it no authority: the public Store seam independently requires the
    same durable binding before it can apply the issued transition.
    """

    from .mission_model import (
        apply_current_attempt_disposition,
        session_execution_chain_digest,
        validate_mission_bundle,
    )

    try:
        prepared_binding.__post_init__()
    except (TypeError, ValueError) as exc:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.prepared_binding",
            str(exc),
        )
    scoped = validate_frozen_intent_binding(intent, before_mission)
    if not scoped.ok:
        return OperationResult(value=None, failure=scoped.failure)
    timed = validate_attempt_timing_against_mission(intent, result, before_mission)
    if not timed.ok:
        return OperationResult(value=None, failure=timed.failure)
    result_document = result.document
    if (
        result_document.get("schema_version") != 5
        or result_document.get("termination_observation_contract")
        != CURRENT_TERMINATION_OBSERVATION_CONTRACT
        or result_document["lifecycle"] not in {"succeeded", "failed", "cancelled"}
        or not result_document["terminal"]
        or result_document["late"]
        or result_document["unknown_effect"]
        or result_document["settlement_state"] != "eligible"
    ):
        return _failure(
            "attempt_settlement_invalid",
            "attempt_result",
            "current settlement requires one on-time known terminal eligible result",
        )
    try:
        verified_observation = attempt_adapter.verify_issued_attempt_termination_observation(
            termination_observation
        )
    except (AttributeError, TypeError, ValueError) as exc:
        return _failure(
            "attempt_termination_observation_not_issued",
            "settlement_transition.termination_observation",
            str(exc),
        )
    if (
        verified_observation is not termination_observation
        or termination_observation.digest
        != result_document["termination_observation_sha256"]
        or canonical_json_bytes(termination_observation.as_dict())
        != canonical_json_bytes(result_document["termination_observation"])
    ):
        return _failure(
            "attempt_termination_observation_not_issued",
            "settlement_transition.termination_observation",
            "does not equal the exact current issued result fact",
        )
    exact_prepared_bindings = {
        "project_id": intent.document["project_id"],
        "mission_id": intent.document["mission_id"],
        "session_id": intent.document["session_id"],
        "session_revision": intent.document["session_revision"],
        "intent_id": intent.document["intent_id"],
        "intent_digest": intent.digest_sha256,
        "attempt_id": result_document["attempt_id"],
        "attempt_chain_id": result_document["attempt_chain_id"],
        "attempt_sequence": result_document["attempt_sequence"],
        "previous_attempt_id": result_document["retry_of_attempt_id"],
        "fence_id": result_document["provider_fence_id"],
        "fence_digest": result_document["provider_fence_digest"],
        "coordination_id": intent.document["coordination_id"],
        "coordination_digest": intent.document["coordination_digest"],
        "authorization_id": intent.document["authorization_id"],
        "authorization_digest": intent.document["authorization_digest"],
    }
    if any(
        getattr(prepared_binding, key) != expected
        for key, expected in exact_prepared_bindings.items()
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.prepared_binding",
            "does not bind the exact intent, result, and authority lineage",
        )

    document = deep_thaw(before_mission.document)
    sessions = [
        item
        for item in document["sessions"]
        if item["session_id"] == intent.document["session_id"]
    ]
    if len(sessions) != 1:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.session",
            "does not resolve one exact current Session",
        )
    session = sessions[0]
    if (
        session.get("lifecycle") != "active"
        or not all(
            key in session
            for key in ("attempt_policy", "execution_chain", "execution_chain_sha256")
        )
        or len(session["execution_chain"]) != prepared_binding.attempt_sequence - 1
        or len(session["attempt_refs"]) != prepared_binding.attempt_sequence - 1
        or (
            prepared_binding.previous_attempt_id is not None
            and (
                not session["execution_chain"]
                or session["execution_chain"][-1]["attempt_id"]
                != prepared_binding.previous_attempt_id
            )
        )
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.session",
            "is not the exact active predecessor of this prepared Attempt",
        )
    reference = {
        "contract_version": prepared_binding.contract_version,
        "attempt_id": prepared_binding.attempt_id,
        "session_id": prepared_binding.session_id,
        "session_revision": prepared_binding.session_revision,
        "execution_intent_id": prepared_binding.intent_id,
        "intent_sha256": prepared_binding.intent_digest,
        "allocation_id": prepared_binding.allocation_id,
        "allocation_sha256": prepared_binding.allocation_sha256,
        "attempt_chain_id": prepared_binding.attempt_chain_id,
        "attempt_sequence": prepared_binding.attempt_sequence,
        "previous_attempt_id": prepared_binding.previous_attempt_id,
        "fence_id": prepared_binding.fence_id,
        "fence_sha256": prepared_binding.fence_digest,
        "intent_binding_digest": prepared_binding.intent_binding_digest,
        "journal_record_sha256": prepared_binding.journal_record_sha256,
        "staged_inventory_sha256": prepared_binding.staged_inventory_sha256,
        "prepared_receipt_sha256": prepared_binding.prepared_receipt_sha256,
        "journal_schema_version": prepared_binding.journal_schema_version,
        "attempt_owner": "workstation_control",
    }
    if any(
        item["attempt_id"] == prepared_binding.attempt_id
        for item in document["attempt_references"]
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.prepared_binding.attempt_id",
            "is already projected before this transition",
        )
    document["attempt_references"].append(reference)
    session["attempt_refs"].append(prepared_binding.attempt_id)
    session["execution_chain"].append(
        {"attempt_id": prepared_binding.attempt_id, "current_disposition": None}
    )
    session["execution_chain_sha256"] = session_execution_chain_digest(
        session["execution_chain"]
    )
    prepared_projection = validate_mission_bundle(document)
    if not prepared_projection.ok or prepared_projection.value is None:
        return OperationResult(value=None, failure=prepared_projection.failure)
    disposition = derive_session_attempt_disposition_binding(
        termination_observation,
        attempt_adapter=attempt_adapter,
        attempt_policy=session["attempt_policy"],
        execution_chain_entry=session["execution_chain"][-1],
        disposition_id=f"disposition.{prepared_binding.attempt_id}",
        transition_sequence=len(session["execution_chain"]),
    )
    if not disposition.ok or disposition.value is None:
        return OperationResult(value=None, failure=disposition.failure)
    if disposition.value["action"] not in {
        "semantic_pending",
        "terminal_operational",
    }:
        return _failure(
            "attempt_settlement_invalid",
            "settlement_transition.current_disposition.action",
            "retry-authorized or unknown dispositions cannot final-settle",
        )
    after = apply_current_attempt_disposition(
        prepared_projection.value,
        session_id=prepared_binding.session_id,
        attempt_id=prepared_binding.attempt_id,
        disposition=disposition.value,
    )
    if not after.ok or after.value is None:
        return OperationResult(value=None, failure=after.failure)
    reservations = [
        item
        for item in before_mission.document["reservations"]
        if item["session_id"] == prepared_binding.session_id
    ]
    exact_reservation_ids = tuple(
        sorted(item["reservation_id"] for item in reservations)
    )
    if (
        tuple(sorted(reservation_ids)) != exact_reservation_ids
        or any(item["status"] not in {"reserved", "held"} for item in reservations)
        or len({item["resource_kind"] for item in reservations}) != len(reservations)
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.reservation_ids",
            "does not enumerate the complete open current reservation vector",
        )
    preceding_classes = tuple(
        "provider_failed" for _entry in session["execution_chain"][:-1]
    )
    accounting = derive_current_final_accounting(
        attempt_policy=session["attempt_policy"],
        reserved={item["resource_kind"]: item["amount"] for item in reservations},
        termination_classes=(
            *preceding_classes,
            termination_observation.termination_class.value,
        ),
    )
    if not accounting.ok or accounting.value is None:
        return OperationResult(value=None, failure=accounting.failure)
    return OperationResult(
        value=(
            after.value,
            disposition.value,
            accounting.value["charge_basis"],
            accounting.value["release_conversion"],
        )
    )


def issue_attempt_settlement_transition(
    before_mission: MissionBundle,
    after_mission: MissionBundle | None,
    intent: ResearchSessionExecutionIntent,
    result: ResearchAttemptResultEnvelope,
    *,
    evidence_binding: AttemptEvidenceBinding | None = None,
    settlement_id: str,
    reservation_ids: Sequence[str],
    prepared_binding: PreparedAttemptBinding | None = None,
    termination_observation: object | None = None,
    attempt_adapter: object | None = None,
) -> OperationResult[AttemptSettlementTransition]:
    """Issue proof of the sole allowed Attempt settlement composition.

    The caller supplies both Mission endpoints, but the post-state is accepted
    only when it is exactly the value independently derived by appending the
    Workstation Attempt reference and settling the complete Session reservation
    vector once.  This function performs no persistence or external action.
    """

    if type(before_mission) is not MissionBundle or (
        after_mission is not None and type(after_mission) is not MissionBundle
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.mission",
            "requires exact before and after Mission bundles",
        )
    if type(intent) is not ResearchSessionExecutionIntent or type(
        result
    ) is not ResearchAttemptResultEnvelope:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition",
            "requires validated intent and result value objects",
        )
    try:
        intent.verify_issued()
        result.verify_issued()
    except (TypeError, ValueError):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.intent_result",
            "intent and result must be exact explicit-source validated values",
        )
    if not isinstance(settlement_id, str) or not settlement_id:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.settlement_id",
            "must be a non-empty settlement identity",
        )
    is_generic = intent.document.get("schema_version") in {3, 4, 5}
    if is_generic:
        if type(evidence_binding) is not AttemptEvidenceBinding:
            return _failure(
                "attempt_evidence_binding_required",
                "settlement_transition.evidence_binding",
                "generic settlement requires exact ordinary-Evidence materialization",
            )
        if (
            evidence_binding.attempt_id != result.document["attempt_id"]
            or evidence_binding.result_digest != result.digest_sha256
        ):
            return _failure(
                "attempt_evidence_binding_invalid",
                "settlement_transition.evidence_binding",
                "does not bind the exact Workstation result",
            )
    elif evidence_binding is not None:
        return _failure(
            "attempt_evidence_binding_invalid",
            "settlement_transition.evidence_binding",
            "historical v1 settlement has no generic Evidence binding",
        )
    try:
        wanted_reservations = tuple(reservation_ids)
    except TypeError:
        wanted_reservations = ()
    if (
        not wanted_reservations
        or any(
            not isinstance(value, str) or not value
            for value in wanted_reservations
        )
        or len(set(wanted_reservations)) != len(wanted_reservations)
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.reservation_ids",
            "must be a non-empty unique sequence",
        )

    # Local imports preserve the incumbent Mission module as the sole owner of
    # topology and accounting transitions without creating an import cycle.
    from .mission_model import (
        append_workstation_attempt_reference,
        settle_session_once,
        validate_mission_bundle,
    )

    for label, bundle in (
        ("before_mission", before_mission),
        *(((("after_mission", after_mission),) if after_mission is not None else ())),
    ):
        validated_bundle = validate_mission_bundle(deep_thaw(bundle.document))
        if (
            not validated_bundle.ok
            or validated_bundle.value is None
            or validated_bundle.value.digest_sha256 != bundle.digest_sha256
        ):
            return _failure(
                "attempt_settlement_transition_invalid",
                f"settlement_transition.{label}",
                "is not an exact validated Mission bundle",
            )

    before_sessions = [
        item
        for item in before_mission.document["sessions"]
        if item["session_id"] == intent.document["session_id"]
    ]
    current_session = (
        len(before_sessions) == 1
        and all(
            key in before_sessions[0]
            for key in ("attempt_policy", "execution_chain", "execution_chain_sha256")
        )
    )
    if current_session:
        if (
            type(prepared_binding) is not PreparedAttemptBinding
            or termination_observation is None
            or attempt_adapter is None
        ):
            return _failure(
                "attempt_settlement_transition_invalid",
                "settlement_transition.current_source",
                "current settlement requires its persisted PREPARED binding and live Workstation termination fact",
            )
        current = _derive_current_settlement_endpoint(
            before_mission,
            intent,
            result,
            prepared_binding=prepared_binding,
            termination_observation=termination_observation,
            attempt_adapter=attempt_adapter,
            settlement_id=settlement_id,
            reservation_ids=wanted_reservations,
        )
        if not current.ok or current.value is None:
            return OperationResult(value=None, failure=current.failure)
        derived_after, disposition, charge_basis, release_conversion = current.value
        if after_mission is not None and (
            derived_after.digest_sha256 != after_mission.digest_sha256
            or canonical_json_bytes(derived_after.document)
            != canonical_json_bytes(after_mission.document)
        ):
            return _failure(
                "attempt_settlement_transition_mismatch",
                "settlement_transition.after_mission",
                "caller-supplied current post-state is not the exact derived endpoint",
            )
        after_mission = derived_after
        mapping = _settlement_transition_mapping(
            before_mission=before_mission,
            after_mission=after_mission,
            intent=intent,
            result=result,
            evidence_binding=evidence_binding,
            settlement_id=settlement_id,
            reservation_ids=wanted_reservations,
            mathematical_effect="none",
            adapter_state="active",
            prepared_binding=prepared_binding,
            current_disposition=disposition,
            charge_basis=charge_basis,
            release_conversion=release_conversion,
        )
        transition_sha256 = _sha256(canonical_json_bytes(mapping))
        transition = AttemptSettlementTransition(
            before_mission=before_mission,
            after_mission=after_mission,
            intent=intent,
            result=result,
            evidence_binding=evidence_binding,
            settlement_id=settlement_id,
            reservation_ids=wanted_reservations,
            transition_sha256=transition_sha256,
            prepared_binding=prepared_binding,
            current_disposition=disposition,
            charge_basis=charge_basis,
            release_conversion=release_conversion,
            adapter_state="active",
            _issuer_token=_SETTLEMENT_TRANSITION_ISSUER_TOKEN,
            _issuer_seal=_settlement_transition_seal(mapping, transition_sha256),
        )
        return OperationResult(
            value=transition,
            metrics={
                "adapter_state": "active",
                "mathematical_effect": "none",
                "settlement_transition_verified": True,
                "settlement_contract_version": 7,
            },
        )

    if any(
        value is not None
        for value in (prepared_binding, termination_observation, attempt_adapter)
    ):
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.current_source",
            "historical settlement cannot consume current Attempt authority",
        )
    if after_mission is None:
        return _failure(
            "attempt_settlement_transition_invalid",
            "settlement_transition.after_mission",
            "historical settlement requires its exact post-state",
        )
    scoped = validate_frozen_intent_binding(intent, before_mission)
    if not scoped.ok:
        return OperationResult(value=None, failure=scoped.failure)
    timed = validate_attempt_timing_against_mission(intent, result, before_mission)
    if not timed.ok:
        return OperationResult(value=None, failure=timed.failure)

    bound = append_workstation_attempt_reference(before_mission, intent, result)
    if not bound.ok:
        return OperationResult(value=None, failure=bound.failure)
    eligible = validate_settlement_eligibility(intent, result, bound.value)
    if not eligible.ok:
        return OperationResult(value=None, failure=eligible.failure)
    derived = settle_session_once(
        bound.value,
        intent,
        result,
        settlement_id=settlement_id,
        reservation_ids=wanted_reservations,
    )
    if not derived.ok:
        return OperationResult(value=None, failure=derived.failure)
    if (
        derived.value.digest_sha256 != after_mission.digest_sha256
        or canonical_json_bytes(derived.value.document)
        != canonical_json_bytes(after_mission.document)
    ):
        return _failure(
            "attempt_settlement_transition_mismatch",
            "settlement_transition.after_mission",
            "caller-supplied post-state is not the exact derived settlement state",
        )

    mapping = _settlement_transition_mapping(
        before_mission=before_mission,
        after_mission=after_mission,
        intent=intent,
        result=result,
        evidence_binding=evidence_binding,
        settlement_id=settlement_id,
        reservation_ids=wanted_reservations,
        mathematical_effect="none",
        adapter_state="active" if is_generic else "inactive",
    )
    transition_sha256 = _sha256(canonical_json_bytes(mapping))
    transition = AttemptSettlementTransition(
        before_mission=before_mission,
        after_mission=after_mission,
        intent=intent,
        result=result,
        evidence_binding=evidence_binding,
        settlement_id=settlement_id,
        reservation_ids=wanted_reservations,
        transition_sha256=transition_sha256,
        adapter_state="active" if is_generic else "inactive",
        _issuer_token=_SETTLEMENT_TRANSITION_ISSUER_TOKEN,
        _issuer_seal=_settlement_transition_seal(mapping, transition_sha256),
    )
    return OperationResult(
        value=transition,
        metrics={
            "adapter_state": "active" if is_generic else "inactive",
            "mathematical_effect": "none",
            "settlement_transition_verified": True,
        },
    )


def inactive_outbox_record(intent: ResearchSessionExecutionIntent) -> InactiveOutboxRecord:
    """Render an explicitly non-deliverable pre-cutover outbox record."""

    return InactiveOutboxRecord(
        record_id=f"outbox.{intent.document['intent_id']}",
        intent_id=intent.document["intent_id"],
        intent_sha256=intent.digest_sha256,
    )


def inactive_inbox_record(result: ResearchAttemptResultEnvelope) -> InactiveInboxRecord:
    """Render an explicitly non-deliverable pre-cutover result reference."""

    document = result.document
    settlement = (
        "blocked_unknown"
        if document["lifecycle"] == "unknown"
        else "evidence_only"
        if document["late"]
        else document["settlement_state"]
    )
    return InactiveInboxRecord(
        record_id=f"inbox.{document['attempt_id']}",
        attempt_id=document["attempt_id"],
        result_sha256=result.digest_sha256,
        state="inactive",
        semantic_settlement=settlement,
    )
