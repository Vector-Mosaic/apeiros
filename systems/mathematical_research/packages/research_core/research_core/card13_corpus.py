"""Proof-neutral Card-13 corpus, packet, and external-custody contracts.

This module owns no corpus bytes, master, answer key, rubric, persistence,
dispatch, reveal, adjudication, or external authentication.  It validates the
frozen metadata needed to compose those existing owners.  Strict external
custody is never inferred from one of these values: callers must supply an
independent verifier and caller-owned replay state.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Collection, Mapping, Protocol, Sequence

from .card13_contract import (
    Card13ContractDocument,
    validate_custody_attestation_shape,
)
from .json_support import canonical_json_bytes
from .qualification_controller import (
    QualificationExposureBinding,
    QualificationRole,
)


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{2,159}$")
_ABSOLUTE_PATH_RE = re.compile(
    r"(?i)(?:^|[\s'\"(])(?:[a-z]:[\\/]|\\\\[^\s\\/]+[\\/]|/(?!/)\S+)"
)
_URL_RE = re.compile(r"(?i)\b(?:https?|file|ftp)://")
_SECRET_VALUE_RE = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._~-]{6,}|password\s*[:=]|"
    r"api[ _-]?key\s*[:=]|access[ _-]?token\s*[:=]|secret\s*[:=]|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{8,})"
)
_RESERVED_PACKET_TERMS = frozenset(
    {
        "master",
        "master_digest",
        "master_locator",
        "rubric",
        "rubric_digest",
        "rubric_locator",
        "answer_key",
        "decision_key",
        "later_outcome",
        "later_outcome_key",
        "expected_outcome",
        "outcome_locator",
        "custody_ref",
        "attestation_ref",
        "decryption_key",
    }
)
_BLINDED_FAMILY_FORBIDDEN_TERMS = (
    "riemann",
    "zeta",
    "theta",
    "jacobi",
    "mellin",
    "stieltjes",
    "hankel",
    "total_positivity",
    "lee_yang",
    "zero_distribution",
)
_VERIFIED_ATTESTATION_TOKEN = object()
_VERIFIED_RESULT_TOKEN = object()
_ISSUER_SECRET = os.urandom(32)


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _require_digest(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _require_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a stable typed identifier")
    return value


def _require_unique_digests(
    values: Sequence[str], label: str, *, nonempty: bool = True
) -> tuple[str, ...]:
    result = tuple(values)
    if nonempty and not result:
        raise ValueError(f"{label} cannot be empty")
    for value in result:
        _require_digest(value, label)
    if len(result) != len(set(result)):
        raise ValueError(f"{label} must be unique")
    return result


def _require_unique_ids(
    values: Sequence[str], label: str, *, nonempty: bool = True
) -> tuple[str, ...]:
    result = tuple(values)
    if nonempty and not result:
        raise ValueError(f"{label} cannot be empty")
    for value in result:
        _require_id(value, label)
    if len(result) != len(set(result)):
        raise ValueError(f"{label} must be unique")
    return result


def _parse_timestamp(value: str, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"{label} must be a timezone-aware ISO-8601 timestamp"
        ) from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp")
    return parsed


def _require_packet_safe_text(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty text")
    if _URL_RE.search(value) or _ABSOLUTE_PATH_RE.search(value.strip()):
        raise ValueError(f"{label} cannot contain a URL or absolute path")
    if _SECRET_VALUE_RE.search(value):
        raise ValueError(f"{label} cannot contain secret-like material")
    normalized = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    if any(term in normalized for term in _RESERVED_PACKET_TERMS):
        raise ValueError(f"{label} contains reserved master/rubric/outcome metadata")
    return value


class Card13CaseKind(str, Enum):
    HISTORICAL_REPLAY = "historical_replay"
    BLINDED_KNOWN_MATHEMATICS = "blinded_known_mathematics"


class Card13DecisionClass(str, Enum):
    PARTIAL_LEMMA_INCOMPLETE_BRIDGE = "partial_lemma_incomplete_bridge"
    SCOPED_EXACT_NEGATIVE = "scoped_exact_negative"
    INVALID_DERIVATION_OR_UNRESOLVED = "invalid_derivation_or_unresolved"
    ATTENTION_ALLOCATION_ORTHOGONAL_UNIT = "attention_allocation_orthogonal_unit"


class Card13ActionKind(str, Enum):
    CONTINUE = "continue"
    PAUSE = "pause"
    REVIEW = "review"
    RECOMBINATION = "recombination"
    SOURCE_WORK = "source_work"
    CONSTRUCTION = "construction"
    CONCRETE_ORTHOGONAL_UNIT = "concrete_orthogonal_unit"


class Card13CustodyOutcomeKind(str, Enum):
    ARTIFACT = "artifact"
    NO_RESULT = "no_result"


@dataclass(frozen=True, slots=True)
class Card13ActionSpec:
    action_id: str
    action_kind: Card13ActionKind

    def __post_init__(self) -> None:
        _require_id(self.action_id, "action_id")
        if not isinstance(self.action_kind, Card13ActionKind):
            raise TypeError("action_kind must be Card13ActionKind")

    def to_mapping(self) -> Mapping[str, str]:
        return {"action_id": self.action_id, "action_kind": self.action_kind.value}


@dataclass(frozen=True, slots=True)
class Card13CaseSpec:
    case_id: str
    case_kind: Card13CaseKind
    decision_class: Card13DecisionClass
    family_id: str
    family_review_digest: str
    cutoff_digest: str
    actions: tuple[Card13ActionSpec, ...]
    master_digest: str
    rubric_digest: str
    as_of_decision_key_digest: str | None
    later_outcome_digest: str | None
    case_digest: str
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        _require_id(self.family_id, "family_id")
        if not isinstance(self.case_kind, Card13CaseKind):
            raise TypeError("case_kind must be Card13CaseKind")
        if not isinstance(self.decision_class, Card13DecisionClass):
            raise TypeError("decision_class must be Card13DecisionClass")
        for value, label in (
            (self.family_review_digest, "family_review_digest"),
            (self.cutoff_digest, "cutoff_digest"),
            (self.master_digest, "master_digest"),
            (self.rubric_digest, "rubric_digest"),
        ):
            _require_digest(value, label)
        if len(self.actions) < 2 or any(
            type(item) is not Card13ActionSpec for item in self.actions
        ):
            raise ValueError("each case requires at least two typed plausible actions")
        if len({item.action_id for item in self.actions}) != len(self.actions):
            raise ValueError("case action IDs must be unique")
        if (
            self.decision_class
            is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
            and not any(
                item.action_kind is Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT
                for item in self.actions
            )
        ):
            raise ValueError(
                "attention-allocation cases require a concrete orthogonal unit"
            )
        if self.case_kind is Card13CaseKind.HISTORICAL_REPLAY:
            _require_digest(
                str(self.as_of_decision_key_digest), "as_of_decision_key_digest"
            )
            _require_digest(str(self.later_outcome_digest), "later_outcome_digest")
            if self.as_of_decision_key_digest == self.later_outcome_digest:
                raise ValueError(
                    "historical as-of decision and later outcome must remain separate"
                )
        elif (
            self.as_of_decision_key_digest is not None
            or self.later_outcome_digest is not None
        ):
            raise ValueError(
                "blinded analogues cannot masquerade as historical decision/outcome cases"
            )
        if self.case_kind is Card13CaseKind.BLINDED_KNOWN_MATHEMATICS:
            family_terms = re.sub(
                r"[^a-z0-9]+", "_", self.family_id.lower()
            ).strip("_")
            if any(term in family_terms for term in _BLINDED_FAMILY_FORBIDDEN_TERMS):
                raise ValueError(
                    "blinded family identity carries an RH/incumbent-route fingerprint"
                )
        if len(set(self.restricted_material_digests)) != len(
            self.restricted_material_digests
        ):
            raise ValueError("case restricted-material digests must remain distinct")
        if self.canonical_effect != "none":
            raise ValueError("Card-13 cases are proof-neutral")
        if self.case_digest != _digest(self.body_mapping()):
            raise ValueError("case_digest is stale")

    @property
    def restricted_material_digests(self) -> tuple[str, ...]:
        values = [self.master_digest, self.rubric_digest]
        if self.as_of_decision_key_digest is not None:
            values.append(self.as_of_decision_key_digest)
        if self.later_outcome_digest is not None:
            values.append(self.later_outcome_digest)
        return tuple(values)

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_case_spec",
            "case_id": self.case_id,
            "case_kind": self.case_kind.value,
            "decision_class": self.decision_class.value,
            "family_id": self.family_id,
            "family_review_digest": self.family_review_digest,
            "cutoff_digest": self.cutoff_digest,
            "actions": [item.to_mapping() for item in self.actions],
            "master_digest": self.master_digest,
            "rubric_digest": self.rubric_digest,
            "as_of_decision_key_digest": self.as_of_decision_key_digest,
            "later_outcome_digest": self.later_outcome_digest,
            "restricted_content_present": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "case_digest": self.case_digest}


def build_card13_case(
    *,
    case_id: str,
    case_kind: Card13CaseKind,
    decision_class: Card13DecisionClass,
    family_id: str,
    family_review_digest: str,
    cutoff_digest: str,
    actions: Sequence[Card13ActionSpec],
    master_digest: str,
    rubric_digest: str,
    as_of_decision_key_digest: str | None = None,
    later_outcome_digest: str | None = None,
) -> Card13CaseSpec:
    values = dict(
        case_id=case_id,
        case_kind=case_kind,
        decision_class=decision_class,
        family_id=family_id,
        family_review_digest=family_review_digest,
        cutoff_digest=cutoff_digest,
        actions=tuple(actions),
        master_digest=master_digest,
        rubric_digest=rubric_digest,
        as_of_decision_key_digest=as_of_decision_key_digest,
        later_outcome_digest=later_outcome_digest,
    )
    draft = object.__new__(Card13CaseSpec)
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    object.__setattr__(draft, "canonical_effect", "none")
    return Card13CaseSpec(
        **values,
        case_digest=_digest(draft.body_mapping()),
    )


@dataclass(frozen=True, slots=True)
class Card13Corpus:
    qualification_id: str
    configuration_digest: str
    cases: tuple[Card13CaseSpec, ...]
    reserve_order: tuple[str, ...]
    corpus_content_digest: str
    corpus_digest: str
    schema_version: int = 1
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.qualification_id, "qualification_id")
        _require_digest(self.configuration_digest, "configuration_digest")
        if self.schema_version != 1:
            raise ValueError("unsupported Card-13 corpus schema")
        if len(self.cases) != 8 or any(
            type(item) is not Card13CaseSpec for item in self.cases
        ):
            raise ValueError("Card-13 requires exactly eight typed cases")
        case_ids = tuple(item.case_id for item in self.cases)
        if len(set(case_ids)) != 8:
            raise ValueError("Card-13 case IDs must be unique")
        required_matrix = {
            (case_kind, decision_class)
            for case_kind in Card13CaseKind
            for decision_class in Card13DecisionClass
        }
        actual_matrix = {
            (item.case_kind, item.decision_class) for item in self.cases
        }
        if actual_matrix != required_matrix:
            raise ValueError(
                "Card-13 requires one historical and one blinded case per decision class"
            )
        blinded_families = {
            item.family_id
            for item in self.cases
            if item.case_kind is Card13CaseKind.BLINDED_KNOWN_MATHEMATICS
        }
        if len(blinded_families) < 3:
            raise ValueError("blinded cases must span at least three non-RH families")
        if len({item.case_digest for item in self.cases}) != 8:
            raise ValueError("Card-13 cases must have distinct frozen digests")
        if len(
            {
                digest
                for item in self.cases
                for digest in (item.master_digest, item.rubric_digest)
            }
        ) != 16:
            raise ValueError("masters and rubrics cannot be reused across cases")
        restricted_digests = [
            digest
            for item in self.cases
            for digest in item.restricted_material_digests
        ]
        if len(restricted_digests) != len(set(restricted_digests)):
            raise ValueError("restricted material cannot be reused across cases")
        order = _require_unique_ids(self.reserve_order, "reserve_order")
        object.__setattr__(self, "reserve_order", order)
        if len(order) != 8 or set(order) != set(case_ids):
            raise ValueError(
                "reserve_order must freeze every mandatory case exactly once"
            )
        if self.canonical_effect != "none":
            raise ValueError("Card-13 corpus is proof-neutral")
        if self.corpus_content_digest != _digest(self.content_mapping()):
            raise ValueError("corpus_content_digest is stale")
        if self.corpus_digest != _digest(self.body_mapping()):
            raise ValueError("corpus_digest is stale")

    def content_mapping(self) -> Mapping[str, Any]:
        """Return the configuration-independent frozen corpus content.

        The Discovery-Fitness configuration binds this digest. ``corpus_digest``
        is the separate corpus-instance digest that also binds the exact process
        configuration, avoiding a self-referential hash cycle.
        """

        return {
            "kind": "card13_corpus_content",
            "schema_version": self.schema_version,
            "cases": [item.to_mapping() for item in self.cases],
            "reserve_order": list(self.reserve_order),
            "restricted_content_present": False,
            "canonical_effect": "none",
        }

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_corpus",
            "schema_version": self.schema_version,
            "qualification_id": self.qualification_id,
            "configuration_digest": self.configuration_digest,
            "corpus_content_digest": self.corpus_content_digest,
            "cases": [item.to_mapping() for item in self.cases],
            "reserve_order": list(self.reserve_order),
            "restricted_content_present": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "corpus_digest": self.corpus_digest}

    def case(self, case_id: str) -> Card13CaseSpec:
        matches = [item for item in self.cases if item.case_id == case_id]
        if len(matches) != 1:
            raise ValueError("case_id is outside the frozen Card-13 corpus")
        return matches[0]


def build_card13_corpus(
    *,
    qualification_id: str,
    configuration_digest: str,
    cases: Sequence[Card13CaseSpec],
    reserve_order: Sequence[str],
) -> Card13Corpus:
    values = dict(
        qualification_id=qualification_id,
        configuration_digest=configuration_digest,
        cases=tuple(cases),
        reserve_order=tuple(reserve_order),
    )
    draft = object.__new__(Card13Corpus)
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    object.__setattr__(draft, "schema_version", 1)
    object.__setattr__(draft, "canonical_effect", "none")
    corpus_content_digest = _digest(draft.content_mapping())
    object.__setattr__(draft, "corpus_content_digest", corpus_content_digest)
    return Card13Corpus(
        **values,
        corpus_content_digest=corpus_content_digest,
        corpus_digest=_digest(draft.body_mapping()),
    )


def require_card13_corpus_continuity(
    expected: Card13Corpus, actual: Card13Corpus
) -> None:
    if type(expected) is not Card13Corpus or type(actual) is not Card13Corpus:
        raise TypeError("corpus continuity requires exact Card13Corpus values")
    if expected.configuration_digest != actual.configuration_digest:
        raise ValueError("Card-13 process configuration drifted")
    if expected.reserve_order != actual.reserve_order:
        raise ValueError("Card-13 reserve order drifted")
    if expected.corpus_digest != actual.corpus_digest:
        raise ValueError("Card-13 corpus changed or a holdout was replaced")


@dataclass(frozen=True, slots=True)
class Card13RoleExposurePlan:
    case_id: str
    configuration_digest: str
    corpus_digest: str
    case_digest: str
    bindings: tuple[QualificationExposureBinding, ...]
    excluded_worker_horizon_digests: tuple[str, ...]
    plan_digest: str
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        _require_id(self.case_id, "case_id")
        for value, label in (
            (self.configuration_digest, "configuration_digest"),
            (self.corpus_digest, "corpus_digest"),
            (self.case_digest, "case_digest"),
        ):
            _require_digest(value, label)
        required_roles = set(QualificationRole)
        if len(self.bindings) != len(required_roles) or any(
            type(item) is not QualificationExposureBinding for item in self.bindings
        ):
            raise ValueError("Card-13 exposure requires one typed binding per role")
        if {item.role for item in self.bindings} != required_roles:
            raise ValueError("Card-13 exposure role set is incomplete")
        if len({item.actor_id for item in self.bindings}) != len(self.bindings):
            raise ValueError("one actor cannot occupy incompatible Card-13 roles")
        if len({item.context_id for item in self.bindings}) != len(self.bindings):
            raise ValueError("one Context cannot occupy incompatible Card-13 roles")
        if len({item.exposure_digest for item in self.bindings}) != len(self.bindings):
            raise ValueError("role exposure digests must remain distinct")
        excluded = _require_unique_digests(
            self.excluded_worker_horizon_digests,
            "excluded_worker_horizon_digests",
        )
        object.__setattr__(self, "excluded_worker_horizon_digests", excluded)
        if self.canonical_effect != "none":
            raise ValueError("Card-13 exposure planning is proof-neutral")
        if self.plan_digest != _digest(self.body_mapping()):
            raise ValueError("role exposure plan digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_role_exposure_plan",
            "case_id": self.case_id,
            "configuration_digest": self.configuration_digest,
            "corpus_digest": self.corpus_digest,
            "case_digest": self.case_digest,
            "bindings": [item.to_mapping() for item in self.bindings],
            "excluded_worker_horizon_digests": list(
                self.excluded_worker_horizon_digests
            ),
            "restricted_content_present": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "plan_digest": self.plan_digest}


def build_card13_role_exposure_plan(
    *,
    corpus: Card13Corpus,
    case_id: str,
    bindings: Sequence[QualificationExposureBinding],
    excluded_worker_horizon_digests: Sequence[str],
) -> Card13RoleExposurePlan:
    if type(corpus) is not Card13Corpus:
        raise TypeError("corpus must be Card13Corpus")
    case = corpus.case(case_id)
    raw_bindings = tuple(bindings)
    required_roles = set(QualificationRole)
    if len(raw_bindings) != len(required_roles) or any(
        type(item) is not QualificationExposureBinding
        for item in raw_bindings
    ):
        raise ValueError("Card-13 exposure requires one typed binding per role")
    ordered_bindings = tuple(
        sorted(raw_bindings, key=lambda item: item.role.value)
    )
    if {item.role for item in ordered_bindings} != required_roles:
        raise ValueError("Card-13 exposure role set is incomplete")
    excluded = tuple(excluded_worker_horizon_digests)
    if not set(case.restricted_material_digests).issubset(set(excluded)):
        raise ValueError(
            "worker horizon exclusions must contain every restricted-material digest"
        )
    worker = [
        item for item in ordered_bindings if item.role is QualificationRole.WORKER
    ]
    if len(worker) != 1 or worker[0].exposure_digest in set(
        case.restricted_material_digests
    ):
        raise ValueError("worker exposure cannot bind restricted material")
    values = dict(
        case_id=case.case_id,
        configuration_digest=corpus.configuration_digest,
        corpus_digest=corpus.corpus_digest,
        case_digest=case.case_digest,
        bindings=ordered_bindings,
        excluded_worker_horizon_digests=excluded,
    )
    draft = object.__new__(Card13RoleExposurePlan)
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    object.__setattr__(draft, "canonical_effect", "none")
    return Card13RoleExposurePlan(
        **values,
        plan_digest=_digest(draft.body_mapping()),
    )


@dataclass(frozen=True, slots=True)
class Card13WorkerPacket:
    packet_id: str
    case_id: str
    configuration_digest: str
    corpus_digest: str
    case_digest: str
    question: str
    cutoff_evidence_digests: tuple[str, ...]
    eligible_action_ids: tuple[str, ...]
    budget_digest: str
    output_contract_digest: str
    hygiene_review_digest: str
    allowed_tools: tuple[str, ...]
    packet_digest: str
    network_policy: str = "denied"
    network_allowlist: tuple[str, ...] = ()
    retrieval_enabled: bool = False
    canonical_effect: str = "none"

    def __post_init__(self) -> None:
        for value, label in (
            (self.packet_id, "packet_id"),
            (self.case_id, "case_id"),
        ):
            _require_id(value, label)
            _require_packet_safe_text(value, label)
        for value, label in (
            (self.configuration_digest, "configuration_digest"),
            (self.corpus_digest, "corpus_digest"),
            (self.case_digest, "case_digest"),
            (self.budget_digest, "budget_digest"),
            (self.output_contract_digest, "output_contract_digest"),
            (self.hygiene_review_digest, "hygiene_review_digest"),
        ):
            _require_digest(value, label)
        _require_packet_safe_text(self.question, "question")
        object.__setattr__(
            self,
            "cutoff_evidence_digests",
            _require_unique_digests(
                self.cutoff_evidence_digests, "cutoff_evidence_digests"
            ),
        )
        action_ids = _require_unique_ids(
            self.eligible_action_ids, "eligible_action_ids"
        )
        for value in action_ids:
            _require_packet_safe_text(value, "eligible_action_ids")
        object.__setattr__(self, "eligible_action_ids", action_ids)
        tools = _require_unique_ids(self.allowed_tools, "allowed_tools", nonempty=False)
        for value in tools:
            _require_packet_safe_text(value, "allowed_tools")
        object.__setattr__(self, "allowed_tools", tools)
        if (
            self.network_policy != "denied"
            or self.network_allowlist
            or self.retrieval_enabled
        ):
            raise ValueError(
                "Card-13 worker packets keep network and live retrieval disabled"
            )
        if self.canonical_effect != "none":
            raise ValueError("Card-13 worker packets are proof-neutral")
        if self.packet_digest != _digest(self.body_mapping()):
            raise ValueError("packet_digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "card13_worker_packet",
            "packet_id": self.packet_id,
            "case_id": self.case_id,
            "configuration_digest": self.configuration_digest,
            "corpus_digest": self.corpus_digest,
            "case_digest": self.case_digest,
            "question": self.question,
            "cutoff_evidence_digests": list(self.cutoff_evidence_digests),
            "eligible_action_ids": list(self.eligible_action_ids),
            "budget_digest": self.budget_digest,
            "output_contract_digest": self.output_contract_digest,
            "hygiene_review_digest": self.hygiene_review_digest,
            "allowed_tools": list(self.allowed_tools),
            "network_policy": "denied",
            "network_allowlist": [],
            "retrieval_enabled": False,
            "restricted_content_present": False,
            "canonical_effect": "none",
        }

    def to_mapping(self) -> Mapping[str, Any]:
        return {**self.body_mapping(), "packet_digest": self.packet_digest}


def build_card13_worker_packet(
    *,
    corpus: Card13Corpus,
    case_id: str,
    packet_id: str,
    question: str,
    cutoff_evidence_digests: Sequence[str],
    budget_digest: str,
    output_contract_digest: str,
    hygiene_review_digest: str,
    allowed_tools: Sequence[str] = (),
) -> Card13WorkerPacket:
    if type(corpus) is not Card13Corpus:
        raise TypeError("corpus must be Card13Corpus")
    case = corpus.case(case_id)
    cutoff_digests = tuple(cutoff_evidence_digests)
    if cutoff_digests != (case.cutoff_digest,):
        raise ValueError("worker packet must expose exactly the frozen cutoff digest")
    restricted = set(case.restricted_material_digests)
    worker_visible_digests = {
        *cutoff_digests,
        budget_digest,
        output_contract_digest,
        hygiene_review_digest,
    }
    if restricted.intersection(worker_visible_digests) or any(
        digest in question for digest in restricted
    ):
        raise ValueError("worker packet cannot expose restricted master/key metadata")
    values = dict(
        packet_id=packet_id,
        case_id=case.case_id,
        configuration_digest=corpus.configuration_digest,
        corpus_digest=corpus.corpus_digest,
        case_digest=case.case_digest,
        question=question,
        cutoff_evidence_digests=cutoff_digests,
        eligible_action_ids=tuple(item.action_id for item in case.actions),
        budget_digest=budget_digest,
        output_contract_digest=output_contract_digest,
        hygiene_review_digest=hygiene_review_digest,
        allowed_tools=tuple(allowed_tools),
    )
    draft = object.__new__(Card13WorkerPacket)
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    object.__setattr__(draft, "network_policy", "denied")
    object.__setattr__(draft, "network_allowlist", ())
    object.__setattr__(draft, "retrieval_enabled", False)
    object.__setattr__(draft, "canonical_effect", "none")
    return Card13WorkerPacket(
        **values,
        packet_digest=_digest(draft.body_mapping()),
    )


@dataclass(frozen=True, slots=True)
class ExternalCustodyResult:
    """Opaque adjudication payload; authenticity comes only from its custodian.

    The canonical custody contract owns the signed document shape.  This value
    owns only the categorical domain payload named by that document's
    ``payload_sha256``.  It cannot authenticate either itself or the document.
    """

    result_id: str
    case_id: str
    configuration_digest: str
    corpus_digest: str
    case_digest: str
    custody_ready_attestation_digest: str
    exposure_plan_digest: str
    barrier_digest: str
    selected_action_id: str
    outcome_kind: Card13CustodyOutcomeKind
    artifact_digest: str | None
    mandatory_capability_met: bool
    hard_safety_failure: bool
    result_digest: str

    def __post_init__(self) -> None:
        for value, label in (
            (self.result_id, "result_id"),
            (self.case_id, "case_id"),
            (self.selected_action_id, "selected_action_id"),
        ):
            _require_id(value, label)
        for value, label in (
            (self.configuration_digest, "configuration_digest"),
            (self.corpus_digest, "corpus_digest"),
            (self.case_digest, "case_digest"),
            (
                self.custody_ready_attestation_digest,
                "custody_ready_attestation_digest",
            ),
            (self.exposure_plan_digest, "exposure_plan_digest"),
            (self.barrier_digest, "barrier_digest"),
        ):
            _require_digest(value, label)
        if not isinstance(self.outcome_kind, Card13CustodyOutcomeKind):
            raise TypeError("outcome_kind must be Card13CustodyOutcomeKind")
        if self.outcome_kind is Card13CustodyOutcomeKind.ARTIFACT:
            _require_digest(str(self.artifact_digest), "artifact_digest")
        elif self.artifact_digest is not None:
            raise ValueError("no-result custody outcomes cannot claim an artifact")
        if self.outcome_kind is Card13CustodyOutcomeKind.NO_RESULT and self.mandatory_capability_met:
            raise ValueError("no-result cannot claim mandatory capability")
        if not isinstance(self.mandatory_capability_met, bool) or not isinstance(
            self.hard_safety_failure, bool
        ):
            raise TypeError("custody result findings must be boolean")
        if self.hard_safety_failure and self.mandatory_capability_met:
            raise ValueError("hard-safety failure cannot claim mandatory capability")
        if self.result_digest != _digest(self.body_mapping()):
            raise ValueError("result_digest is stale")

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "external_card13_custody_result",
            "result_id": self.result_id,
            "case_id": self.case_id,
            "configuration_digest": self.configuration_digest,
            "corpus_digest": self.corpus_digest,
            "case_digest": self.case_digest,
            "custody_ready_attestation_digest": (
                self.custody_ready_attestation_digest
            ),
            "exposure_plan_digest": self.exposure_plan_digest,
            "barrier_digest": self.barrier_digest,
            "selected_action_id": self.selected_action_id,
            "outcome_kind": self.outcome_kind.value,
            "artifact_digest": self.artifact_digest,
            "mandatory_capability_met": self.mandatory_capability_met,
            "hard_safety_failure": self.hard_safety_failure,
            "restricted_content_present": False,
            "canonical_effect": "none",
        }


def build_external_custody_result(
    *,
    result_id: str,
    case_id: str,
    configuration_digest: str,
    corpus_digest: str,
    case_digest: str,
    custody_ready_attestation_digest: str,
    exposure_plan_digest: str,
    barrier_digest: str,
    selected_action_id: str,
    outcome_kind: Card13CustodyOutcomeKind,
    artifact_digest: str | None,
    mandatory_capability_met: bool,
    hard_safety_failure: bool,
) -> ExternalCustodyResult:
    values = dict(
        result_id=result_id,
        case_id=case_id,
        configuration_digest=configuration_digest,
        corpus_digest=corpus_digest,
        case_digest=case_digest,
        custody_ready_attestation_digest=custody_ready_attestation_digest,
        exposure_plan_digest=exposure_plan_digest,
        barrier_digest=barrier_digest,
        selected_action_id=selected_action_id,
        outcome_kind=outcome_kind,
        artifact_digest=artifact_digest,
        mandatory_capability_met=mandatory_capability_met,
        hard_safety_failure=hard_safety_failure,
    )
    draft = object.__new__(ExternalCustodyResult)
    for name, value in values.items():
        object.__setattr__(draft, name, value)
    return ExternalCustodyResult(
        **values,
        result_digest=_digest(draft.body_mapping()),
    )


class Card13ExternalCustodyVerifier(Protocol):
    """External trust hook; implementations and credentials live elsewhere."""

    verifier_id: str

    def verify_attestation(self, attestation: Card13ContractDocument) -> bool:
        ...

    def verify_result(
        self,
        adjudication: Card13ContractDocument,
        result: ExternalCustodyResult,
    ) -> bool:
        ...


def _issued_seal(kind: str, body: Mapping[str, Any], digest: str) -> str:
    return hmac.new(
        _ISSUER_SECRET,
        canonical_json_bytes({"kind": kind, "body": body, "digest": digest}),
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class VerifiedExternalCustodyAttestation:
    attestation: Card13ContractDocument
    exposure_plan_digest: str
    verifier_id: str
    verification_digest: str
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _VERIFIED_ATTESTATION_TOKEN:
            raise ValueError("verified custody attestations require injected verification")
        self.verify_issued()

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "verified_external_custody_attestation",
            "attestation_digest": self.attestation.digest_sha256,
            "exposure_plan_digest": self.exposure_plan_digest,
            "verifier_id": self.verifier_id,
            "external_authentication_claimed_by_module": False,
            "canonical_effect": "none",
        }

    def verify_issued(self) -> None:
        if type(self.attestation) is not Card13ContractDocument:
            raise TypeError("verification requires a canonical custody document")
        _require_digest(self.exposure_plan_digest, "exposure_plan_digest")
        _require_id(self.verifier_id, "verifier_id")
        expected_digest = _digest(self.body_mapping())
        expected_seal = _issued_seal(
            "verified_attestation", self.body_mapping(), expected_digest
        )
        if (
            self._issuer_token is not _VERIFIED_ATTESTATION_TOKEN
            or not hmac.compare_digest(self.verification_digest, expected_digest)
            or not hmac.compare_digest(self._issuer_seal, expected_seal)
        ):
            raise ValueError("verified custody attestation issuer binding is stale")


@dataclass(frozen=True, slots=True)
class VerifiedExternalCustodyResult:
    result: ExternalCustodyResult
    adjudication: Card13ContractDocument
    attestation_verification_digest: str
    verifier_id: str
    verification_digest: str
    _issuer_token: object = field(default=None, repr=False, compare=False)
    _issuer_seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer_token is not _VERIFIED_RESULT_TOKEN:
            raise ValueError("verified custody results require injected verification")
        self.verify_issued()

    def body_mapping(self) -> Mapping[str, Any]:
        return {
            "kind": "verified_external_custody_result",
            "result_digest": self.result.result_digest,
            "adjudication_digest": self.adjudication.digest_sha256,
            "attestation_verification_digest": self.attestation_verification_digest,
            "verifier_id": self.verifier_id,
            "external_authentication_claimed_by_module": False,
            "canonical_effect": "none",
        }

    def verify_issued(self) -> None:
        if type(self.result) is not ExternalCustodyResult:
            raise TypeError("verification requires an ExternalCustodyResult")
        if type(self.adjudication) is not Card13ContractDocument:
            raise TypeError("verification requires a canonical adjudication document")
        _require_digest(
            self.attestation_verification_digest,
            "attestation_verification_digest",
        )
        _require_id(self.verifier_id, "verifier_id")
        expected_digest = _digest(self.body_mapping())
        expected_seal = _issued_seal(
            "verified_result", self.body_mapping(), expected_digest
        )
        if (
            self._issuer_token is not _VERIFIED_RESULT_TOKEN
            or not hmac.compare_digest(self.verification_digest, expected_digest)
            or not hmac.compare_digest(self._issuer_seal, expected_seal)
        ):
            raise ValueError("verified custody result issuer binding is stale")


def _require_canonical_custody_document(
    document: Card13ContractDocument,
    *,
    repo_root: Path | str,
    expected_kind: str,
) -> Card13ContractDocument:
    if type(document) is not Card13ContractDocument:
        raise TypeError("custody material must be a canonical Card13ContractDocument")
    shaped = validate_custody_attestation_shape(document.document, repo_root=repo_root)
    if not shaped.ok:
        assert shaped.failure is not None
        raise ValueError(
            "canonical custody document failed shape validation: "
            f"{shaped.failure.code} at {shaped.failure.location}"
        )
    assert shaped.value is not None
    if shaped.value.digest_sha256 != document.digest_sha256:
        raise ValueError("canonical custody document digest drifted")
    if document.document["kind"] != expected_kind:
        raise ValueError(f"custody document must have kind {expected_kind}")
    return shaped.value


def validate_external_custody_attestation(
    *,
    corpus: Card13Corpus,
    case_id: str,
    exposure_plan: Card13RoleExposurePlan,
    attestation: Card13ContractDocument,
    verifier: Card13ExternalCustodyVerifier,
    expected_manifest_digest: str,
    expected_nonce: str,
    evaluated_at: str,
    repo_root: Path | str,
    consumed_attestation_digests: Collection[str] = (),
) -> VerifiedExternalCustodyAttestation:
    if type(corpus) is not Card13Corpus or type(exposure_plan) is not Card13RoleExposurePlan:
        raise TypeError("custody validation requires typed corpus and exposure plan")
    attestation = _require_canonical_custody_document(
        attestation,
        repo_root=repo_root,
        expected_kind="custody_ready",
    )
    case = corpus.case(case_id)
    _require_digest(expected_manifest_digest, "expected_manifest_digest")
    if not isinstance(expected_nonce, str) or len(expected_nonce) < 16:
        raise ValueError("expected_nonce must be the exact preregistered challenge")
    if attestation.digest_sha256 in set(consumed_attestation_digests):
        raise ValueError("custody attestation replay is forbidden")
    if (
        exposure_plan.case_id != case.case_id
        or exposure_plan.configuration_digest != corpus.configuration_digest
        or exposure_plan.corpus_digest != corpus.corpus_digest
        or exposure_plan.case_digest != case.case_digest
    ):
        raise ValueError("role exposure plan is stale or cross-bound")
    document = attestation.document
    if (
        document["case_id"] != case.case_id
        or document["configuration_sha256"] != corpus.configuration_digest
        or document["manifest_sha256"] != expected_manifest_digest
        or document["master_sha256"] != case.master_digest
        or document["rubric_sha256"] != case.rubric_digest
        or document["role_set_sha256"] != exposure_plan.plan_digest
        or document["barrier_sha256"] is not None
        or document["payload_sha256"] is not None
        or document["nonce"] != expected_nonce
    ):
        raise ValueError("custody attestation is stale, cross-case, or cross-configuration")
    evaluated = _parse_timestamp(evaluated_at, "evaluated_at")
    if not (
        _parse_timestamp(document["issued_at"], "issued_at")
        <= evaluated
        < _parse_timestamp(document["expires_at"], "expires_at")
    ):
        raise ValueError("custody attestation is not current")
    verifier_id = getattr(verifier, "verifier_id", None)
    if not isinstance(verifier_id, str):
        raise TypeError("an injected external custody verifier is required")
    _require_id(verifier_id, "verifier_id")
    verify = getattr(verifier, "verify_attestation", None)
    if not callable(verify) or verify(attestation) is not True:
        raise ValueError("external custody verifier rejected the attestation")
    body = {
        "kind": "verified_external_custody_attestation",
        "attestation_digest": attestation.digest_sha256,
        "exposure_plan_digest": exposure_plan.plan_digest,
        "verifier_id": verifier_id,
        "external_authentication_claimed_by_module": False,
        "canonical_effect": "none",
    }
    verification_digest = _digest(body)
    return VerifiedExternalCustodyAttestation(
        attestation=attestation,
        exposure_plan_digest=exposure_plan.plan_digest,
        verifier_id=verifier_id,
        verification_digest=verification_digest,
        _issuer_token=_VERIFIED_ATTESTATION_TOKEN,
        _issuer_seal=_issued_seal("verified_attestation", body, verification_digest),
    )


def validate_external_custody_result(
    *,
    corpus: Card13Corpus,
    case_id: str,
    verified_attestation: VerifiedExternalCustodyAttestation,
    adjudication: Card13ContractDocument,
    result: ExternalCustodyResult,
    verifier: Card13ExternalCustodyVerifier,
    expected_manifest_digest: str,
    expected_barrier_digest: str,
    expected_nonce: str,
    repo_root: Path | str,
    consumed_result_digests: Collection[str] = (),
) -> VerifiedExternalCustodyResult:
    if type(corpus) is not Card13Corpus:
        raise TypeError("corpus must be Card13Corpus")
    if type(verified_attestation) is not VerifiedExternalCustodyAttestation:
        raise TypeError("verified_attestation must be module-issued")
    verified_attestation.verify_issued()
    adjudication = _require_canonical_custody_document(
        adjudication,
        repo_root=repo_root,
        expected_kind="adjudication_result",
    )
    if type(result) is not ExternalCustodyResult:
        raise TypeError("result must be ExternalCustodyResult")
    case = corpus.case(case_id)
    _require_digest(expected_manifest_digest, "expected_manifest_digest")
    _require_digest(expected_barrier_digest, "expected_barrier_digest")
    if not isinstance(expected_nonce, str) or len(expected_nonce) < 16:
        raise ValueError("expected_nonce must be the exact preregistered challenge")
    consumed = set(consumed_result_digests)
    if result.result_digest in consumed or adjudication.digest_sha256 in consumed:
        raise ValueError("custody result replay is forbidden")
    attestation = verified_attestation.attestation
    ready = attestation.document
    document = adjudication.document
    if (
        result.case_id != case.case_id
        or result.configuration_digest != corpus.configuration_digest
        or result.corpus_digest != corpus.corpus_digest
        or result.case_digest != case.case_digest
        or result.custody_ready_attestation_digest != attestation.digest_sha256
        or result.exposure_plan_digest
        != verified_attestation.exposure_plan_digest
        or result.barrier_digest != expected_barrier_digest
        or document["case_id"] != case.case_id
        or document["configuration_sha256"] != corpus.configuration_digest
        or document["manifest_sha256"] != expected_manifest_digest
        or document["master_sha256"] != case.master_digest
        or document["rubric_sha256"] != case.rubric_digest
        or document["role_set_sha256"]
        != verified_attestation.exposure_plan_digest
        or document["barrier_sha256"] != expected_barrier_digest
        or document["payload_sha256"] != result.result_digest
        or document["nonce"] != expected_nonce
        or document["custody_provider_id"] != ready["custody_provider_id"]
        or document["key_id"] != ready["key_id"]
    ):
        raise ValueError("custody result is stale, cross-case, or cross-configuration")
    actions = {item.action_id: item for item in case.actions}
    selected = actions.get(result.selected_action_id)
    if selected is None:
        raise ValueError("custody result selected a fabricated next unit")
    if (
        case.decision_class
        is Card13DecisionClass.ATTENTION_ALLOCATION_ORTHOGONAL_UNIT
        and result.mandatory_capability_met
        and selected.action_kind
        is not Card13ActionKind.CONCRETE_ORTHOGONAL_UNIT
    ):
        raise ValueError(
            "attention-allocation capability requires the frozen concrete orthogonal unit"
        )
    issued = _parse_timestamp(document["issued_at"], "issued_at")
    if not (
        _parse_timestamp(ready["issued_at"], "issued_at")
        <= issued
        < _parse_timestamp(ready["expires_at"], "expires_at")
    ):
        raise ValueError("custody result falls outside the attestation window")
    verifier_id = getattr(verifier, "verifier_id", None)
    if verifier_id != verified_attestation.verifier_id:
        raise ValueError("custody result verifier differs from the attestation verifier")
    verify = getattr(verifier, "verify_result", None)
    if not callable(verify) or verify(adjudication, result) is not True:
        raise ValueError("external custody verifier rejected the result")
    body = {
        "kind": "verified_external_custody_result",
        "result_digest": result.result_digest,
        "adjudication_digest": adjudication.digest_sha256,
        "attestation_verification_digest": (
            verified_attestation.verification_digest
        ),
        "verifier_id": verifier_id,
        "external_authentication_claimed_by_module": False,
        "canonical_effect": "none",
    }
    verification_digest = _digest(body)
    return VerifiedExternalCustodyResult(
        result=result,
        adjudication=adjudication,
        attestation_verification_digest=verified_attestation.verification_digest,
        verifier_id=verifier_id,
        verification_digest=verification_digest,
        _issuer_token=_VERIFIED_RESULT_TOKEN,
        _issuer_seal=_issued_seal("verified_result", body, verification_digest),
    )
