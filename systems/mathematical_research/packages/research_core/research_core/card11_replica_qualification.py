"""Preregister and validate the software-only C11-G replica cohort.

The exact :class:`Card11ActivationPlan` remains operation- and root-bound. This
module freezes one invariant template plus three exact root-specific software
plans before execution, then reconstructs the retained result from the three
physical roots. It issues no human approval, exposes no operator or live-root
route, and cannot complete C11-G or authorize C11-H.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import stat
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .card11_activation import Card11ActivationPermit, Card11ActivationPlan
from .card11_lifecycle import classify_card11_bootstrap
from .card11_qualification import (
    Card11QualificationResult,
    execute_card11_disposable_qualification,
)
from .json_support import canonical_json_bytes, loads_strict_json_bytes
from .research_model import deep_freeze, deep_thaw
from .workspace_paths import (
    PrincipalAttestation,
    TrustedLiveWorkspacePaths,
    resolve_disposable_card11_workspace_paths,
)
from .workspace_recovery import verify_backup_set
from .workspace_store import WorkspaceStore


_TEMPLATE_SCHEMA = "mathematical_research.card11_replica_template.v1"
_COHORT_SCHEMA = "mathematical_research.card11_replica_cohort_manifest.v1"
_JOURNAL_SCHEMA = "mathematical_research.card11_replica_attempt_journal.v1"
_JOURNAL_EVENT_SCHEMA = "mathematical_research.card11_replica_attempt_event.v1"
_SET_SCHEMA = "mathematical_research.card11_replica_set_validation.v1"
_COHORT_ISSUER = object()
_COHORT_KEY = secrets.token_bytes(32)
_JOURNAL_ISSUER = object()
_JOURNAL_KEY = secrets.token_bytes(32)
_START_ISSUER = object()
_START_KEY = secrets.token_bytes(32)
_SET_ISSUER = object()
_SET_KEY = secrets.token_bytes(32)
_JOURNAL_LOCK = threading.Lock()
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")

_PLAN_INVARIANT_KEYS = (
    "schema_version",
    "project_id",
    "purpose",
    "execution_role",
    "actor",
    "actor_role",
    "approved_command",
    "host_identity",
    "principal_id",
    "relative_parent_suffix",
    "relative_root_suffix",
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
    "canonical_effect",
    "coordination_effect",
    "mathematical_effect",
)

_REVIEW_INVARIANT_KEYS = (
    "schema_version",
    "gate",
    "purpose",
    "execution_role",
    "requested_action",
    "project_id",
    "source_commit",
    "campaign_path",
    "campaign_sha256",
    "protocol_path",
    "protocol_sha256",
    "canonical_state_sha256",
    "canonical_authority_digest",
    "relative_parent_suffix",
    "relative_root_suffix",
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
)

_PER_REPLICA_BINDINGS = (
    "operation_id",
    "principal_attestation_digest",
    "trusted_base_identity",
    "direct_parent_identity",
    "approval_packet_digest",
    "created_at",
    "expires_at",
)

_STARTED_KEYS = frozenset(
    {
        "schema_version",
        "operation_id",
        "project_id",
        "activation_plan_digest",
        "permit_id",
        "permit_digest",
        "grant_digest",
        "lease_scope_digest",
        "lease_id",
        "trusted_base_identity",
        "relative_parent_suffix",
        "relative_root_suffix",
        "direct_parent_expected_absent",
        "root_expected_absent",
        "source_commit",
        "campaign_sha256",
        "protocol_sha256",
        "canonical_authority_digest",
        "import_manifest_digest",
        "approval_checkpoint_ref",
        "created_at",
        "expires_at",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    }
)

_JOURNAL_EVENT_KEYS = frozenset(
    {
        "schema_version",
        "sequence",
        "kind",
        "cohort_manifest_digest",
        "replica_index",
        "plan_digest",
        "permit_digest",
        "operation_id",
        "trusted_base_identity",
        "recorded_at",
        "previous_event_sha256",
        "closeout_sha256",
        "result_digest",
        "readback_digest",
        "failure_type",
        "c11_g_qualified",
        "c11_h_authorized",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
        "event_sha256",
        "authentication_tag",
    }
)

_COHORT_KEYS = frozenset(
    {
        "schema_version",
        "cohort_id",
        "issued_at",
        "source_commit",
        "attempt_journal",
        "template",
        "replica_count",
        "execution_role",
        "execution_policy",
        "slots",
        "separate_human_boundary_required",
        "human_boundary_satisfied",
        "c11_g_qualified",
        "c11_h_authorized",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    }
)

_COHORT_SLOT_KEYS = frozenset(
    {
        "replica_index",
        "attempt_budget",
        "plan_digest",
        "operation_id",
        "trusted_base_identity",
        "base_path",
        "workspace_root_path",
        "control_root_path",
        "operation_root_path",
        "started_path",
        "closeout_path",
    }
)


class Card11ReplicaQualificationError(ValueError):
    """One preregistration, replica, or retained cohort is not exact."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _utc_milliseconds(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _parse_time(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise Card11ReplicaQualificationError(
            "card11_replica_time_invalid", f"{label} is not text"
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Card11ReplicaQualificationError(
            "card11_replica_time_invalid", f"{label} is not ISO-8601"
        ) from exc
    if parsed.tzinfo is None:
        raise Card11ReplicaQualificationError(
            "card11_replica_time_invalid", f"{label} lacks a timezone"
        )
    return parsed.astimezone(timezone.utc)


def _path_text(path: Path) -> str:
    return os.path.normcase(str(path.expanduser().resolve(strict=False)))


def _read_object(path: Path, *, code: str) -> tuple[bytes, Mapping[str, Any]]:
    if path.is_symlink() or not path.is_file():
        raise Card11ReplicaQualificationError(code, f"retained file is absent: {path.name}")
    raw = path.read_bytes()
    try:
        value = loads_strict_json_bytes(raw)
    except (TypeError, ValueError) as exc:
        raise Card11ReplicaQualificationError(code, f"retained file is invalid: {path.name}") from exc
    if not isinstance(value, Mapping):
        raise Card11ReplicaQualificationError(code, f"retained file is not an object: {path.name}")
    return raw, value


@dataclass(frozen=True, slots=True)
class Card11ReplicaTemplate:
    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if frozen.get("schema_version") != _TEMPLATE_SCHEMA:
            raise ValueError("unsupported Card11 replica-template schema")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 replica-template digest differs from its document")

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value


def build_card11_replica_template(plan: Card11ActivationPlan) -> Card11ReplicaTemplate:
    """Project one exact software plan onto the frozen C11-G invariants."""

    if type(plan) is not Card11ActivationPlan:
        raise TypeError("Card11 replica templates require an exact activation plan")
    document = plan.document
    if (
        document["purpose"] != "disposable_qualification"
        or document["execution_role"] != "software_replica"
        or document["actor_role"] != "software_replica_attestor"
        or document["review_packet"]["requested_action"]["operator_command"]
        != "internal_package_harness"
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_role_forbidden",
            "only internal software-replica plans may enter the cohort",
        )
    review = document["review_packet"]
    created = _parse_time(document["created_at"], "plan created_at")
    expires = _parse_time(document["expires_at"], "plan expires_at")
    validity = expires - created
    validity_microseconds = (
        validity.days * 86_400_000_000
        + validity.seconds * 1_000_000
        + validity.microseconds
    )
    if validity_microseconds <= 0:
        raise Card11ReplicaQualificationError(
            "card11_replica_validity_invalid", "plan validity duration is not positive"
        )
    projected = {
        "schema_version": _TEMPLATE_SCHEMA,
        "plan_invariants": {key: deep_thaw(document[key]) for key in _PLAN_INVARIANT_KEYS},
        "review_invariants": {key: deep_thaw(review[key]) for key in _REVIEW_INVARIANT_KEYS},
        "validity_microseconds": validity_microseconds,
        "per_replica_binding_slots": list(_PER_REPLICA_BINDINGS),
    }
    return Card11ReplicaTemplate(projected, _digest(projected))


@dataclass(frozen=True, slots=True)
class Card11ReplicaCohortManifest:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer is not _COHORT_ISSUER:
            raise TypeError("Card11 replica manifests are module-issued before execution")
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if frozen.get("schema_version") != _COHORT_SCHEMA:
            raise ValueError("unsupported Card11 replica-cohort schema")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 replica-cohort digest differs from its document")

    def verify_issued(self) -> None:
        if type(self) is not Card11ReplicaCohortManifest or self._issuer is not _COHORT_ISSUER:
            raise Card11ReplicaQualificationError(
                "card11_replica_manifest_forged", "cohort manifest is not module-issued"
            )
        if self.digest_sha256 != _digest(deep_thaw(self.document)):
            raise Card11ReplicaQualificationError(
                "card11_replica_manifest_forged", "cohort manifest digest changed"
            )
        expected = hmac.new(
            _COHORT_KEY, self.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_manifest_forged",
                "cohort manifest issuance authentication changed",
            )
        document = self.document
        expected_policy = {
            "ordered_slots": [1, 2, 3],
            "attempt_budget_per_slot": 1,
            "sequential": True,
            "stop_on_first_failure": True,
            "replacement_forbidden": True,
            "retain_success_and_failure_evidence": True,
        }
        journal = document.get("attempt_journal")
        template = document.get("template")
        slots = document.get("slots")
        if (
            set(document) != _COHORT_KEYS
            or document.get("replica_count") != 3
            or document.get("execution_role") != "software_replica"
            or deep_thaw(document.get("execution_policy")) != expected_policy
            or document.get("separate_human_boundary_required") is not True
            or document.get("human_boundary_satisfied") is not False
            or document.get("c11_g_qualified") is not False
            or document.get("c11_h_authorized") is not False
            or any(
                document.get(effect) != "none"
                for effect in (
                    "canonical_effect",
                    "coordination_effect",
                    "mathematical_effect",
                )
            )
            or not isinstance(journal, Mapping)
            or set(journal)
            != {
                "schema_version",
                "path",
                "outside_disposable_roots",
                "append_policy",
            }
            or journal["schema_version"] != _JOURNAL_SCHEMA
            or journal["outside_disposable_roots"] is not True
            or journal["append_policy"]
            != "module_authenticated_hash_chain_fsync"
            or not isinstance(template, Mapping)
            or template.get("schema_version") != _TEMPLATE_SCHEMA
            or template.get("digest_sha256")
            != _digest(
                {key: deep_thaw(value) for key, value in template.items() if key != "digest_sha256"}
            )
            or not isinstance(slots, Sequence)
            or isinstance(slots, (str, bytes, bytearray))
            or len(slots) != 3
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_manifest_invalid",
                "cohort manifest schema, policy, or no-effect boundary changed",
            )
        for index, slot in enumerate(slots, start=1):
            if (
                not isinstance(slot, Mapping)
                or set(slot) != _COHORT_SLOT_KEYS
                or slot["replica_index"] != index
                or slot["attempt_budget"] != 1
            ):
                raise Card11ReplicaQualificationError(
                    "card11_replica_manifest_invalid",
                    "cohort manifest slot schema or ordering changed",
                )

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value


@dataclass(frozen=True, slots=True)
class Card11ReplicaAttemptJournal:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if frozen.get("schema_version") != _JOURNAL_SCHEMA:
            raise ValueError("unsupported Card11 replica-attempt journal schema")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 replica-attempt journal digest differs")
        if self._issuer is not _JOURNAL_ISSUER:
            raise TypeError("Card11 replica-attempt journals are module-issued")

    @property
    def path(self) -> Path:
        return Path(str(self.document["path"]))

    def verify_issued(self) -> None:
        if type(self) is not Card11ReplicaAttemptJournal or self._issuer is not _JOURNAL_ISSUER:
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_forged", "attempt journal is not module-issued"
            )
        if self.digest_sha256 != _digest(deep_thaw(self.document)):
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_forged", "attempt-journal binding changed"
            )
        expected = hmac.new(
            _JOURNAL_KEY, self.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_forged",
                "attempt-journal issuance authentication changed",
            )

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value


@dataclass(frozen=True, slots=True)
class Card11ReplicaPreregistration:
    manifest: Card11ReplicaCohortManifest
    journal: Card11ReplicaAttemptJournal
    plans_and_paths: tuple[
        tuple[Card11ActivationPlan, TrustedLiveWorkspacePaths], ...
    ] = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if (
            type(self.manifest) is not Card11ReplicaCohortManifest
            or type(self.journal) is not Card11ReplicaAttemptJournal
        ):
            raise TypeError("Card11 preregistration requires exact manifest and journal")
        self.manifest.verify_issued()
        self.journal.verify_issued()
        if (
            self.journal.document["cohort_manifest_digest"]
            != self.manifest.digest_sha256
        ):
            raise ValueError("Card11 preregistration journal differs from its manifest")
        if len(self.plans_and_paths) != 3:
            raise ValueError("Card11 preregistration must retain exactly three plan/path pairs")
        for slot, item in zip(
            self.manifest.document["slots"], self.plans_and_paths, strict=True
        ):
            if (
                not isinstance(item, tuple)
                or len(item) != 2
                or type(item[0]) is not Card11ActivationPlan
                or type(item[1]) is not TrustedLiveWorkspacePaths
                or item[0].digest_sha256 != slot["plan_digest"]
                or _path_text(item[1].known_folder_base) != slot["base_path"]
            ):
                raise ValueError("Card11 preregistration plan/path bindings changed")


def _journal_event(
    *,
    sequence: int,
    kind: str,
    manifest_digest: str,
    replica_index: int | None,
    plan_digest: str | None,
    permit_digest: str | None,
    operation_id: str | None,
    trusted_base_identity: str | None,
    previous_event_sha256: str,
    closeout_sha256: str | None = None,
    result_digest: str | None = None,
    readback_digest: str | None = None,
    failure_type: str | None = None,
) -> dict[str, Any]:
    body = {
        "schema_version": _JOURNAL_EVENT_SCHEMA,
        "sequence": sequence,
        "kind": kind,
        "cohort_manifest_digest": manifest_digest,
        "replica_index": replica_index,
        "plan_digest": plan_digest,
        "permit_digest": permit_digest,
        "operation_id": operation_id,
        "trusted_base_identity": trusted_base_identity,
        "recorded_at": _utc_milliseconds(datetime.now(timezone.utc)),
        "previous_event_sha256": previous_event_sha256,
        "closeout_sha256": closeout_sha256,
        "result_digest": result_digest,
        "readback_digest": readback_digest,
        "failure_type": failure_type,
        "c11_g_qualified": False,
        "c11_h_authorized": False,
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    event_sha256 = _digest(body)
    return {
        **body,
        "event_sha256": event_sha256,
        "authentication_tag": hmac.new(
            _JOURNAL_KEY, event_sha256.encode("ascii"), hashlib.sha256
        ).hexdigest(),
    }


def _read_journal_events(
    journal: Card11ReplicaAttemptJournal,
) -> tuple[Mapping[str, Any], ...]:
    journal.verify_issued()
    path = journal.path
    if path.is_symlink() or not path.is_file():
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_missing", "external attempt journal is absent"
        )
    raw_lines = path.read_bytes().splitlines()
    if not raw_lines:
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_invalid", "external attempt journal is empty"
        )
    events: list[Mapping[str, Any]] = []
    previous = "0" * 64
    for expected_sequence, raw in enumerate(raw_lines):
        try:
            event = loads_strict_json_bytes(raw)
        except (TypeError, ValueError) as exc:
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_invalid", "attempt journal contains invalid JSON"
            ) from exc
        if not isinstance(event, Mapping) or set(event) != _JOURNAL_EVENT_KEYS:
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_invalid", "attempt-journal event fields are not exact"
            )
        body = {
            key: deep_thaw(value)
            for key, value in event.items()
            if key not in {"event_sha256", "authentication_tag"}
        }
        event_sha256 = _digest(body)
        expected_tag = hmac.new(
            _JOURNAL_KEY, event_sha256.encode("ascii"), hashlib.sha256
        ).hexdigest()
        if (
            event["schema_version"] != _JOURNAL_EVENT_SCHEMA
            or event["sequence"] != expected_sequence
            or event["cohort_manifest_digest"]
            != journal.document["cohort_manifest_digest"]
            or event["previous_event_sha256"] != previous
            or event["event_sha256"] != event_sha256
            or not hmac.compare_digest(str(event["authentication_tag"]), expected_tag)
            or event["c11_g_qualified"] is not False
            or event["c11_h_authorized"] is not False
            or any(
                event[effect] != "none"
                for effect in (
                    "canonical_effect",
                    "coordination_effect",
                    "mathematical_effect",
                )
            )
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_invalid", "attempt-journal event binding changed"
            )
        _parse_time(event["recorded_at"], "attempt-journal recorded_at")
        events.append(deep_freeze(deep_thaw(event)))
        previous = event_sha256
    return tuple(events)


def _journal_state(
    manifest: Card11ReplicaCohortManifest,
    events: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    manifest.verify_issued()
    if not events:
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_invalid", "attempt journal has no preregistration event"
        )
    first = events[0]
    empty_binding_fields = (
        "replica_index",
        "plan_digest",
        "permit_digest",
        "operation_id",
        "trusted_base_identity",
        "closeout_sha256",
        "result_digest",
        "readback_digest",
        "failure_type",
    )
    if first["kind"] != "cohort_preregistered" or any(
        first[field_name] is not None for field_name in empty_binding_fields
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_invalid", "attempt journal did not begin with preregistration"
        )
    next_index = 1
    active: Mapping[str, Any] | None = None
    failed: Mapping[str, Any] | None = None
    terminal: str | None = None
    prior_time = _parse_time(first["recorded_at"], "attempt-journal recorded_at")
    slots = tuple(manifest.document["slots"])
    for event in events[1:]:
        current_time = _parse_time(event["recorded_at"], "attempt-journal recorded_at")
        if current_time < prior_time or terminal is not None:
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_invalid",
                "attempt-journal ordering or terminality changed",
            )
        prior_time = current_time
        kind = event["kind"]
        if failed is not None:
            if kind != "cohort_failed" or any(
                event[field_name] is not None for field_name in empty_binding_fields
            ):
                raise Card11ReplicaQualificationError(
                    "card11_replica_journal_invalid",
                    "a failed replica was not followed immediately by cohort failure",
                )
            terminal = kind
            failed = None
            continue
        if active is None:
            if next_index == 4:
                if kind != "cohort_completed" or any(
                    event[field_name] is not None for field_name in empty_binding_fields
                ):
                    raise Card11ReplicaQualificationError(
                        "card11_replica_journal_invalid",
                        "three successes were not followed by cohort completion",
                    )
                terminal = kind
                continue
            slot = slots[next_index - 1]
            if (
                kind != "replica_started"
                or event["replica_index"] != next_index
                or event["plan_digest"] != slot["plan_digest"]
                or event["operation_id"] != slot["operation_id"]
                or event["trusted_base_identity"] != slot["trusted_base_identity"]
                or not isinstance(event["permit_digest"], str)
                or re.fullmatch(r"[0-9a-f]{64}", event["permit_digest"])
                is None
                or any(
                    event[field_name] is not None
                    for field_name in (
                        "closeout_sha256",
                        "result_digest",
                        "readback_digest",
                        "failure_type",
                    )
                )
            ):
                raise Card11ReplicaQualificationError(
                    "card11_replica_journal_invalid",
                    "attempt journal started a non-next or mismatched replica",
                )
            active = event
            continue
        if (
            event["replica_index"] != active["replica_index"]
            or event["plan_digest"] != active["plan_digest"]
            or event["permit_digest"] != active["permit_digest"]
            or event["operation_id"] != active["operation_id"]
            or event["trusted_base_identity"] != active["trusted_base_identity"]
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_invalid",
                "attempt-journal outcome differs from its active start",
            )
        if kind == "replica_succeeded":
            if (
                any(
                    not isinstance(event[field_name], str)
                    or re.fullmatch(r"[0-9a-f]{64}", event[field_name]) is None
                    for field_name in (
                        "closeout_sha256",
                        "result_digest",
                        "readback_digest",
                    )
                )
                or event["failure_type"] is not None
            ):
                raise Card11ReplicaQualificationError(
                    "card11_replica_journal_invalid",
                    "successful replica lacks exact result bindings",
                )
            next_index += 1
            active = None
        elif kind == "replica_failed":
            if (
                any(
                    event[field_name] is not None
                    for field_name in (
                        "closeout_sha256",
                        "result_digest",
                        "readback_digest",
                    )
                )
                or not isinstance(event["failure_type"], str)
                or _ID_RE.fullmatch(event["failure_type"]) is None
            ):
                raise Card11ReplicaQualificationError(
                    "card11_replica_journal_invalid",
                    "failed replica has invalid bounded failure evidence",
                )
            failed = event
            active = None
        else:
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_invalid",
                "active replica lacks one exact success or failure outcome",
            )
    return {
        "next_index": next_index,
        "active": active,
        "pending_failure": failed,
        "terminal": terminal,
    }


def _append_journal_event(
    journal: Card11ReplicaAttemptJournal,
    event: Mapping[str, Any],
) -> None:
    events = _read_journal_events(journal)
    if (
        event["sequence"] != len(events)
        or event["previous_event_sha256"] != events[-1]["event_sha256"]
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_invalid", "attempt-journal append is not contiguous"
        )
    try:
        with journal.path.open("ab", buffering=0) as handle:
            handle.write(canonical_json_bytes(deep_thaw(event)) + b"\n")
            os.fsync(handle.fileno())
    except OSError as exc:
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_write_failed", "attempt journal could not be appended"
        ) from exc
    _read_journal_events(journal)


def _seal_journal(journal: Card11ReplicaAttemptJournal) -> None:
    journal.path.chmod(stat.S_IREAD)
    if stat.S_IMODE(journal.path.stat().st_mode) & stat.S_IWUSR:
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_seal_failed", "attempt journal remains owner-writable"
        )


def preregister_card11_replica_cohort(
    *,
    cohort_id: str,
    plans_and_paths: Sequence[tuple[Card11ActivationPlan, TrustedLiveWorkspacePaths]],
    attempt_journal_path: Path | str,
) -> Card11ReplicaPreregistration:
    """Freeze exactly three fresh software slots before any Card11 effect."""

    if not isinstance(cohort_id, str) or _ID_RE.fullmatch(cohort_id) is None:
        raise ValueError("Card11 cohort_id is not a safe typed identifier")
    journal_path = Path(attempt_journal_path).expanduser().resolve(strict=False)
    if (
        journal_path.exists()
        or journal_path.is_symlink()
        or not journal_path.parent.is_dir()
        or journal_path.parent.is_symlink()
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_path_invalid",
            "attempt journal must be a fresh absent file under one plain existing parent",
        )
    items = tuple(plans_and_paths)
    if len(items) != 3:
        raise Card11ReplicaQualificationError(
            "card11_replica_count_invalid", "cohort preregistration requires exactly three slots"
        )
    templates: list[Card11ReplicaTemplate] = []
    slots: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if (
            not isinstance(item, tuple)
            or len(item) != 2
            or type(item[0]) is not Card11ActivationPlan
            or type(item[1]) is not TrustedLiveWorkspacePaths
        ):
            raise TypeError("Card11 cohort slots require exact plan/path pairs")
        plan, paths = item
        template = build_card11_replica_template(plan)
        templates.append(template)
        operation = paths.control.for_operation(str(plan.document["operation_id"]))
        if (
            paths.known_folder_base_identity != plan.document["trusted_base_identity"]
            or paths.parent_relative_suffix != plan.document["relative_parent_suffix"]
            or paths.root_relative_suffix != plan.document["relative_root_suffix"]
            or plan.document["root_expected_absent"] is not True
            or paths.workspace.root.exists()
            or paths.workspace.root.is_symlink()
            or operation.root.exists()
            or operation.root.is_symlink()
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_slot_not_fresh",
                "a preregistered replica is not bound to one fresh absent root and operation",
            )
        if paths.control.operations.exists():
            if paths.control.operations.is_symlink() or not paths.control.operations.is_dir():
                raise Card11ReplicaQualificationError(
                    "card11_replica_slot_not_fresh", "control operations path is not a plain directory"
                )
            if any(paths.control.operations.iterdir()):
                raise Card11ReplicaQualificationError(
                    "card11_replica_slot_not_fresh", "fresh replica base already has operations"
                )
        slots.append(
            {
                "replica_index": index,
                "attempt_budget": 1,
                "plan_digest": plan.digest_sha256,
                "operation_id": plan.document["operation_id"],
                "trusted_base_identity": paths.known_folder_base_identity,
                "base_path": _path_text(paths.known_folder_base),
                "workspace_root_path": _path_text(paths.workspace.root),
                "control_root_path": _path_text(paths.control.root),
                "operation_root_path": _path_text(operation.root),
                "started_path": _path_text(operation.started),
                "closeout_path": _path_text(operation.closeout),
            }
        )
    for slot in slots:
        for bound_name in (
            "base_path",
            "workspace_root_path",
            "control_root_path",
            "operation_root_path",
        ):
            bound = Path(str(slot[bound_name]))
            if journal_path == bound or journal_path.is_relative_to(bound):
                raise Card11ReplicaQualificationError(
                    "card11_replica_journal_path_invalid",
                    "attempt journal must remain outside every disposable replica root",
                )
    if len({template.digest_sha256 for template in templates}) != 1:
        raise Card11ReplicaQualificationError(
            "card11_replica_template_drift", "preregistered plans do not share one frozen template"
        )
    distinct_fields = (
        "plan_digest",
        "operation_id",
        "trusted_base_identity",
        "base_path",
        "workspace_root_path",
        "operation_root_path",
    )
    for name in distinct_fields:
        if len({slot[name] for slot in slots}) != 3:
            raise Card11ReplicaQualificationError(
                "card11_replica_identity_reused", f"preregistered replicas reuse {name}"
            )
    source_commits = {str(plan.document["source_commit"]) for plan, _paths in items}
    if len(source_commits) != 1:
        raise Card11ReplicaQualificationError(
            "card11_replica_source_drift", "preregistered plans do not bind one source commit"
        )
    document = {
        "schema_version": _COHORT_SCHEMA,
        "cohort_id": cohort_id,
        "issued_at": _utc_milliseconds(datetime.now(timezone.utc)),
        "source_commit": next(iter(source_commits)),
        "attempt_journal": {
            "schema_version": _JOURNAL_SCHEMA,
            "path": _path_text(journal_path),
            "outside_disposable_roots": True,
            "append_policy": "module_authenticated_hash_chain_fsync",
        },
        "template": templates[0].to_mapping(),
        "replica_count": 3,
        "execution_role": "software_replica",
        "execution_policy": {
            "ordered_slots": [1, 2, 3],
            "attempt_budget_per_slot": 1,
            "sequential": True,
            "stop_on_first_failure": True,
            "replacement_forbidden": True,
            "retain_success_and_failure_evidence": True,
        },
        "slots": slots,
        "separate_human_boundary_required": True,
        "human_boundary_satisfied": False,
        "c11_g_qualified": False,
        "c11_h_authorized": False,
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    manifest = Card11ReplicaCohortManifest(
        document=document,
        digest_sha256=_digest(document),
        _issuer=_COHORT_ISSUER,
    )
    object.__setattr__(
        manifest,
        "_issuance_tag",
        hmac.new(
            _COHORT_KEY, manifest.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest(),
    )
    manifest.verify_issued()
    journal_document = {
        "schema_version": _JOURNAL_SCHEMA,
        "cohort_id": cohort_id,
        "cohort_manifest_digest": manifest.digest_sha256,
        "path": _path_text(journal_path),
        "event_schema_version": _JOURNAL_EVENT_SCHEMA,
        "append_policy": "module_authenticated_hash_chain_fsync",
        "effect": "none",
    }
    journal = Card11ReplicaAttemptJournal(
        journal_document,
        _digest(journal_document),
        _issuer=_JOURNAL_ISSUER,
    )
    object.__setattr__(
        journal,
        "_issuance_tag",
        hmac.new(
            _JOURNAL_KEY, journal.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest(),
    )
    journal.verify_issued()
    initial_event = _journal_event(
        sequence=0,
        kind="cohort_preregistered",
        manifest_digest=manifest.digest_sha256,
        replica_index=None,
        plan_digest=None,
        permit_digest=None,
        operation_id=None,
        trusted_base_identity=None,
        previous_event_sha256="0" * 64,
    )
    try:
        with journal.path.open("xb", buffering=0) as handle:
            handle.write(canonical_json_bytes(initial_event) + b"\n")
            os.fsync(handle.fileno())
    except OSError as exc:
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_write_failed",
            "attempt journal could not be created exclusively",
        ) from exc
    _read_journal_events(journal)
    return Card11ReplicaPreregistration(
        manifest=manifest,
        journal=journal,
        plans_and_paths=items,
    )


@dataclass(frozen=True, slots=True)
class Card11SoftwareReplicaStartCapability:
    document: Mapping[str, Any]
    digest_sha256: str
    _journal: Card11ReplicaAttemptJournal = field(repr=False, compare=False)
    _issuer: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)
    _consumed: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if frozen.get("schema_version") != "mathematical_research.card11_replica_start.v1":
            raise ValueError("unsupported Card11 software-replica start capability")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 software-replica start digest differs")
        if self._issuer is not _START_ISSUER:
            raise TypeError("Card11 software-replica starts are module-issued")

    def verify_issued(self) -> None:
        if (
            type(self) is not Card11SoftwareReplicaStartCapability
            or self._issuer is not _START_ISSUER
            or self._consumed
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_start_invalid",
                "software-replica start capability is forged, replayed, or consumed",
            )
        if self.digest_sha256 != _digest(deep_thaw(self.document)):
            raise Card11ReplicaQualificationError(
                "card11_replica_start_invalid", "software-replica start binding changed"
            )
        expected = hmac.new(
            _START_KEY, self.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_start_invalid",
                "software-replica start authentication changed",
            )
        self._journal.verify_issued()


def _issue_replica_start_capability(
    *,
    journal: Card11ReplicaAttemptJournal,
    start_event: Mapping[str, Any],
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    paths: TrustedLiveWorkspacePaths,
) -> Card11SoftwareReplicaStartCapability:
    document = {
        "schema_version": "mathematical_research.card11_replica_start.v1",
        "journal_digest": journal.digest_sha256,
        "journal_path": _path_text(journal.path),
        "start_event_sha256": start_event["event_sha256"],
        "replica_index": start_event["replica_index"],
        "plan_digest": plan.digest_sha256,
        "permit_digest": permit.digest_sha256,
        "operation_id": plan.document["operation_id"],
        "trusted_base_identity": paths.known_folder_base_identity,
        "workspace_root_path": _path_text(paths.workspace.root),
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    capability = Card11SoftwareReplicaStartCapability(
        document,
        _digest(document),
        _journal=journal,
        _issuer=_START_ISSUER,
    )
    object.__setattr__(
        capability,
        "_issuance_tag",
        hmac.new(
            _START_KEY, capability.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest(),
    )
    capability.verify_issued()
    return capability


def _consume_card11_replica_start_capability(
    capability: object,
    *,
    plan: Card11ActivationPlan,
    permit: Card11ActivationPermit,
    paths: TrustedLiveWorkspacePaths,
) -> None:
    if type(capability) is not Card11SoftwareReplicaStartCapability:
        raise Card11ReplicaQualificationError(
            "card11_replica_start_required",
            "software execution requires the exact journal-issued start capability",
        )
    capability.verify_issued()
    expected = {
        "plan_digest": plan.digest_sha256,
        "permit_digest": permit.digest_sha256,
        "operation_id": plan.document["operation_id"],
        "trusted_base_identity": paths.known_folder_base_identity,
        "workspace_root_path": _path_text(paths.workspace.root),
    }
    if any(capability.document[key] != value for key, value in expected.items()):
        raise Card11ReplicaQualificationError(
            "card11_replica_start_mismatch",
            "software-replica start capability differs from the execution boundary",
        )
    events = _read_journal_events(capability._journal)
    last = events[-1]
    if (
        last["kind"] != "replica_started"
        or last["event_sha256"] != capability.document["start_event_sha256"]
        or last["plan_digest"] != plan.digest_sha256
        or last["permit_digest"] != permit.digest_sha256
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_start_mismatch",
            "external journal no longer exposes this exact active start",
        )
    object.__setattr__(capability, "_consumed", True)


@dataclass(frozen=True, slots=True)
class Card11ReplicaEvidence:
    replica_index: int
    plan: Card11ActivationPlan
    permit: Card11ActivationPermit
    result: Card11QualificationResult
    paths: TrustedLiveWorkspacePaths


def execute_next_card11_replica(
    *,
    repo_root: Path | str,
    preregistration: Card11ReplicaPreregistration,
    permit: Card11ActivationPermit,
    principal_attestation: PrincipalAttestation,
) -> Card11ReplicaEvidence:
    """Execute exactly the next journal-selected software replica once."""

    if type(preregistration) is not Card11ReplicaPreregistration:
        raise TypeError("Card11 software execution requires exact preregistration")
    manifest = preregistration.manifest
    journal = preregistration.journal
    manifest.verify_issued()
    journal.verify_issued()
    if type(permit) is not Card11ActivationPermit:
        raise TypeError("Card11 software execution requires an exact permit")
    permit.verify_issued()
    if type(principal_attestation) is not PrincipalAttestation:
        raise TypeError("Card11 software execution requires an exact principal attestation")

    with _JOURNAL_LOCK:
        events = _read_journal_events(journal)
        state = _journal_state(manifest, events)
        next_index = state["next_index"]
        if (
            state["active"] is not None
            or state["pending_failure"] is not None
            or state["terminal"] is not None
            or next_index not in {1, 2, 3}
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_start_forbidden",
                "cohort is active, failed, interrupted, or terminal",
            )
        plan, paths = preregistration.plans_and_paths[next_index - 1]
        slot = manifest.document["slots"][next_index - 1]
        if (
            plan.digest_sha256 != slot["plan_digest"]
            or permit.plan_digest != plan.digest_sha256
            or permit.operation_id != plan.document["operation_id"]
            or permit.approval_checkpoint_ref.startswith(
                "approval-checkpoint:software-test:"
            )
            is False
            or plan.document["execution_role"] != "software_replica"
            or paths.known_folder_base_identity != slot["trusted_base_identity"]
            or _path_text(paths.workspace.root) != slot["workspace_root_path"]
            or paths.workspace.root.exists()
            or paths.workspace.root.is_symlink()
            or paths.control.for_operation(permit.operation_id).root.exists()
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_start_mismatch",
                "next permit, plan, path, or fresh-root binding differs from preregistration",
            )
        start_event = _journal_event(
            sequence=len(events),
            kind="replica_started",
            manifest_digest=manifest.digest_sha256,
            replica_index=next_index,
            plan_digest=plan.digest_sha256,
            permit_digest=permit.digest_sha256,
            operation_id=plan.document["operation_id"],
            trusted_base_identity=paths.known_folder_base_identity,
            previous_event_sha256=events[-1]["event_sha256"],
        )
        _append_journal_event(journal, start_event)
        start_capability = _issue_replica_start_capability(
            journal=journal,
            start_event=start_event,
            plan=plan,
            permit=permit,
            paths=paths,
        )

    try:
        result = execute_card11_disposable_qualification(
            repo_root=repo_root,
            paths=paths,
            plan=plan,
            permit=permit,
            principal_attestation=principal_attestation,
            software_replica_start_capability=start_capability,
        )
    except BaseException as exc:
        with _JOURNAL_LOCK:
            events = _read_journal_events(journal)
            state = _journal_state(manifest, events)
            if (
                state["active"] is not None
                and state["active"]["event_sha256"] == start_event["event_sha256"]
            ):
                failure = _journal_event(
                    sequence=len(events),
                    kind="replica_failed",
                    manifest_digest=manifest.digest_sha256,
                    replica_index=next_index,
                    plan_digest=plan.digest_sha256,
                    permit_digest=permit.digest_sha256,
                    operation_id=plan.document["operation_id"],
                    trusted_base_identity=paths.known_folder_base_identity,
                    previous_event_sha256=events[-1]["event_sha256"],
                    failure_type=type(exc).__name__,
                )
                _append_journal_event(journal, failure)
                events = _read_journal_events(journal)
                terminal = _journal_event(
                    sequence=len(events),
                    kind="cohort_failed",
                    manifest_digest=manifest.digest_sha256,
                    replica_index=None,
                    plan_digest=None,
                    permit_digest=None,
                    operation_id=None,
                    trusted_base_identity=None,
                    previous_event_sha256=events[-1]["event_sha256"],
                )
                _append_journal_event(journal, terminal)
                _seal_journal(journal)
        raise

    evidence = Card11ReplicaEvidence(
        replica_index=next_index,
        plan=plan,
        permit=permit,
        result=result,
        paths=paths,
    )
    with _JOURNAL_LOCK:
        events = _read_journal_events(journal)
        state = _journal_state(manifest, events)
        if (
            state["active"] is None
            or state["active"]["event_sha256"] != start_event["event_sha256"]
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_invalid",
                "external journal lost the active start before success closeout",
            )
        operation = paths.control.for_operation(str(plan.document["operation_id"]))
        if operation.closeout.is_symlink() or not operation.closeout.is_file():
            raise Card11ReplicaQualificationError(
                "card11_replica_closeout_invalid",
                "successful executor did not retain its exact closeout",
            )
        success = _journal_event(
            sequence=len(events),
            kind="replica_succeeded",
            manifest_digest=manifest.digest_sha256,
            replica_index=next_index,
            plan_digest=plan.digest_sha256,
            permit_digest=permit.digest_sha256,
            operation_id=plan.document["operation_id"],
            trusted_base_identity=paths.known_folder_base_identity,
            previous_event_sha256=events[-1]["event_sha256"],
            closeout_sha256=_sha256(operation.closeout.read_bytes()),
            result_digest=_digest(result.to_mapping()),
            readback_digest=result.readback_body.digest_sha256,
        )
        _append_journal_event(journal, success)
        if next_index == 3:
            events = _read_journal_events(journal)
            terminal = _journal_event(
                sequence=len(events),
                kind="cohort_completed",
                manifest_digest=manifest.digest_sha256,
                replica_index=None,
                plan_digest=None,
                permit_digest=None,
                operation_id=None,
                trusted_base_identity=None,
                previous_event_sha256=events[-1]["event_sha256"],
            )
            _append_journal_event(journal, terminal)
            _seal_journal(journal)
    return evidence


@dataclass(frozen=True, slots=True)
class Card11ReplicaSetValidation:
    document: Mapping[str, Any]
    digest_sha256: str
    _issuer: object = field(repr=False, compare=False)
    _issuance_tag: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        frozen = deep_freeze(deep_thaw(self.document))
        object.__setattr__(self, "document", frozen)
        if frozen.get("schema_version") != _SET_SCHEMA:
            raise ValueError("unsupported Card11 replica-set validation schema")
        if self.digest_sha256 != _digest(deep_thaw(frozen)):
            raise ValueError("Card11 replica-set digest differs from its document")
        if self._issuer is not _SET_ISSUER:
            raise TypeError("Card11 replica-set validations are module-issued")

    def verify_issued(self) -> None:
        if type(self) is not Card11ReplicaSetValidation or self._issuer is not _SET_ISSUER:
            raise Card11ReplicaQualificationError(
                "card11_replica_validation_forged",
                "replica-set validation is not module-issued",
            )
        if self.digest_sha256 != _digest(deep_thaw(self.document)):
            raise Card11ReplicaQualificationError(
                "card11_replica_validation_forged",
                "replica-set validation digest changed",
            )
        expected = hmac.new(
            _SET_KEY, self.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest()
        if self._issuance_tag is None or not hmac.compare_digest(
            self._issuance_tag, expected
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_validation_forged",
                "replica-set validation issuance authentication changed",
            )
        document = self.document
        if (
            document.get("status")
            != "validated_preregistered_software_cohort_only"
            or document.get("replica_count") != 3
            or document.get("execution_role") != "software_replica"
            or document.get("human_boundary_satisfied") is not False
            or document.get("c11_g_qualified") is not False
            or document.get("c11_h_authorized") is not False
            or any(
                document.get(effect) != "none"
                for effect in (
                    "canonical_effect",
                    "coordination_effect",
                    "mathematical_effect",
                )
            )
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_validation_overclaim",
                "replica-set validation exceeds its software-only no-effect authority",
            )

    def to_mapping(self, *, include_digest: bool = True) -> dict[str, Any]:
        value = deep_thaw(self.document)
        if include_digest:
            value["digest_sha256"] = self.digest_sha256
        return value


def _validate_replica(
    *,
    manifest: Card11ReplicaCohortManifest,
    slot: Mapping[str, Any],
    evidence: Card11ReplicaEvidence,
) -> tuple[datetime, datetime, dict[str, Any]]:
    if type(evidence) is not Card11ReplicaEvidence:
        raise TypeError("Card11 replica-set entries must be exact Card11ReplicaEvidence")
    plan, permit, result, original_paths = (
        evidence.plan,
        evidence.permit,
        evidence.result,
        evidence.paths,
    )
    if (
        type(plan) is not Card11ActivationPlan
        or type(permit) is not Card11ActivationPermit
        or type(result) is not Card11QualificationResult
        or type(original_paths) is not TrustedLiveWorkspacePaths
    ):
        raise TypeError("Card11 replica evidence contains a non-exact domain object")
    if evidence.replica_index != slot["replica_index"]:
        raise Card11ReplicaQualificationError(
            "card11_replica_slot_mismatch", "evidence does not occupy its preregistered slot"
        )
    if (
        plan.digest_sha256 != slot["plan_digest"]
        or plan.document["operation_id"] != slot["operation_id"]
        or build_card11_replica_template(plan).digest_sha256
        != manifest.document["template"]["digest_sha256"]
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_slot_mismatch", "plan differs from its preregistered slot"
        )
    if (
        plan.document["execution_role"] != "software_replica"
        or permit.approval_checkpoint_ref.startswith("approval-checkpoint:software-test:") is False
        or permit.permit_id.startswith("permit.software-test.") is False
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_role_forbidden", "replica does not use software-only authority"
        )

    current_paths = resolve_disposable_card11_workspace_paths(
        original_paths.known_folder_base
    )
    operation = current_paths.control.for_operation(str(plan.document["operation_id"]))
    expected_paths = {
        "base_path": current_paths.known_folder_base,
        "workspace_root_path": current_paths.workspace.root,
        "control_root_path": current_paths.control.root,
        "operation_root_path": operation.root,
        "started_path": operation.started,
        "closeout_path": operation.closeout,
    }
    if any(_path_text(path) != slot[name] for name, path in expected_paths.items()):
        raise Card11ReplicaQualificationError(
            "card11_replica_path_binding_mismatch", "retained paths differ from preregistration"
        )
    if (
        current_paths.known_folder_base_identity != slot["trusted_base_identity"]
        or current_paths.known_folder_base_identity != plan.document["trusted_base_identity"]
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_path_binding_mismatch", "retained base identity changed"
        )
    current_paths.workspace.revalidate_physical(require_root=True, require_database=True)
    if (
        not current_paths.control.operations.is_dir()
        or current_paths.control.operations.is_symlink()
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_operation_inventory_invalid", "operations directory is absent or unsafe"
        )
    entries = tuple(sorted(current_paths.control.operations.iterdir(), key=lambda path: path.name))
    if (
        len(entries) != 1
        or entries[0].name != plan.document["operation_id"]
        or entries[0].is_symlink()
        or not entries[0].is_dir()
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_operation_inventory_invalid",
            "retained base does not contain exactly its one preregistered operation",
        )

    started_raw, started = _read_object(
        operation.started, code="card11_replica_started_invalid"
    )
    closeout_raw, closeout = _read_object(
        operation.closeout, code="card11_replica_closeout_invalid"
    )
    if set(started) != _STARTED_KEYS or started["schema_version"] != "mathematical_research.card11_started.v1":
        raise Card11ReplicaQualificationError(
            "card11_replica_started_invalid", "started receipt fields are not exact"
        )
    bootstrap = classify_card11_bootstrap(
        current_paths, operation_id=str(plan.document["operation_id"])
    )
    if not bootstrap.accepted:
        raise Card11ReplicaQualificationError(
            "card11_replica_retained_chain_invalid", bootstrap.reason
        )

    store = WorkspaceStore.open(
        current_paths.workspace,
        expected_project_id=str(plan.document["project_id"]),
    )
    store.verify_integrity()
    snapshot = store.read_card11_workspace_snapshot()
    snapshot.verify_issued()
    control = store.read_research_control_snapshot()
    control.verify_issued()
    backup = verify_backup_set(
        current_paths.workspace.backups / f"card11-{plan.document['operation_id']}"
    )

    permit_bindings = {
        "plan_digest": plan.digest_sha256,
        "principal_attestation_digest": plan.document["principal_attestation_digest"],
        "operation_id": plan.document["operation_id"],
        "project_id": plan.document["project_id"],
        "actor": plan.document["actor"],
        "actor_role": plan.document["actor_role"],
        "host_identity": plan.document["host_identity"],
        "trusted_base_identity": plan.document["trusted_base_identity"],
        "relative_parent_suffix": plan.document["relative_parent_suffix"],
        "relative_root_suffix": plan.document["relative_root_suffix"],
        "source_commit": plan.document["source_commit"],
        "approved_command": plan.document["approved_command"],
        "expires_at": plan.document["expires_at"],
    }
    if any(getattr(permit, key) != value for key, value in permit_bindings.items()):
        raise Card11ReplicaQualificationError(
            "card11_replica_permit_binding_mismatch", "permit differs from its exact plan"
        )
    started_at = _parse_time(started["created_at"], "started created_at")
    completed_at = _parse_time(closeout.get("completed_at"), "closeout completed_at")
    manifest_issued_at = _parse_time(manifest.document["issued_at"], "manifest issued_at")
    plan_created_at = _parse_time(plan.document["created_at"], "plan created_at")
    plan_expires_at = _parse_time(plan.document["expires_at"], "plan expires_at")
    if not (
        plan_created_at <= manifest_issued_at <= started_at <= completed_at < plan_expires_at
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_time_order_invalid",
            "plan, preregistration, start, completion, and expiry are not ordered",
        )
    permit.verify_issued(now=started_at)

    expected_started = {
        "operation_id": plan.document["operation_id"],
        "project_id": plan.document["project_id"],
        "activation_plan_digest": plan.digest_sha256,
        "permit_id": permit.permit_id,
        "permit_digest": permit.digest_sha256,
        "grant_digest": snapshot.grant_digest,
        "lease_scope_digest": snapshot.lease_scope_digest,
        "lease_id": snapshot.lease_id,
        "trusted_base_identity": plan.document["trusted_base_identity"],
        "relative_parent_suffix": plan.document["relative_parent_suffix"],
        "relative_root_suffix": plan.document["relative_root_suffix"],
        "direct_parent_expected_absent": plan.document["direct_parent_expected_absent"],
        "root_expected_absent": plan.document["root_expected_absent"],
        "source_commit": plan.document["source_commit"],
        "campaign_sha256": plan.document["campaign_sha256"],
        "protocol_sha256": plan.document["protocol_sha256"],
        "canonical_authority_digest": plan.document["canonical_authority_digest"],
        "import_manifest_digest": plan.document["import_manifest_digest"],
        "approval_checkpoint_ref": permit.approval_checkpoint_ref,
        "expires_at": permit.expires_at,
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    if any(started[key] != value for key, value in expected_started.items()):
        raise Card11ReplicaQualificationError(
            "card11_replica_started_binding_mismatch", "started receipt differs from plan or store"
        )

    readback = result.readback_body
    result_closeout = dict(result.closeout_receipt)
    result_closeout_digest = result_closeout.pop("receipt_sha256", None)
    if (
        result_closeout_digest != _sha256(closeout_raw)
        or result_closeout != dict(closeout)
        or _sha256(started_raw) != readback.document["started_receipt_digest"]
        or closeout["readback_body"] != deep_thaw(readback.document)
        or closeout["readback_body_digest"] != readback.digest_sha256
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_closeout_binding_mismatch",
            "retained closeout differs from the returned result and readback",
        )
    if (
        result.bootstrap_classification != "completed"
        or result.operation_id != plan.document["operation_id"]
        or result.activation_plan_digest != plan.digest_sha256
        or result.root_identity != snapshot.root_identity
        or result.source_snapshot_digest != snapshot.snapshot_sha256
        or result.research_control_digest != control.digest_sha256
        or result.backup_manifest_digest != backup.manifest.manifest_sha256
        or result.backup_manifest_digest != readback.document["backup_manifest_digest"]
        or result.restore_verification_digest != readback.document["restore_verification_digest"]
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_result_binding_mismatch", "retained store differs from the returned result"
        )
    if (
        snapshot.lifecycle != "quiesced"
        or snapshot.current_writer_epoch is not None
        or snapshot.writer_epoch_high_watermark != 1
        or snapshot.operation_id != plan.document["operation_id"]
        or snapshot.project_id != plan.document["project_id"]
        or snapshot.activation_plan_digest != plan.digest_sha256
        or snapshot.permit_digest != permit.digest_sha256
        or snapshot.trusted_base_identity != plan.document["trusted_base_identity"]
        or snapshot.source_commit != plan.document["source_commit"]
        or snapshot.canonical_authority_digest != plan.document["canonical_authority_digest"]
        or snapshot.campaign_sha256 != plan.document["campaign_sha256"]
        or snapshot.protocol_sha256 != plan.document["protocol_sha256"]
        or snapshot.import_manifest_digest != plan.document["import_manifest_digest"]
        or snapshot.genesis_digest != readback.document["genesis_digest"]
        or snapshot.source_quiesced_digest != readback.document["source_quiesced_digest"]
        or snapshot.snapshot_sha256 != readback.document["source_snapshot_digest"]
        or snapshot.direct_parent_identity != current_paths.direct_parent_identity
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_retention_mismatch", "retained quiesced root differs from its exact chain"
        )
    if (
        readback.document["operation_id"] != plan.document["operation_id"]
        or readback.document["project_id"] != plan.document["project_id"]
        or readback.document["source_commit"] != plan.document["source_commit"]
        or readback.document["activation_plan_digest"] != plan.digest_sha256
        or readback.document["principal_attestation_digest"]
        != permit.principal_attestation_digest
        or readback.document["approval_capability_digest"]
        != permit.approval_capability_digest
        or readback.document["approval_checkpoint_ref"] != permit.approval_checkpoint_ref
        or readback.document["permit_digest"] != permit.digest_sha256
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_readback_binding_mismatch", "readback differs from plan or permit"
        )
    for authority, expected_digest in {
        "canonical": plan.document["canonical_state_sha256"],
        "campaign": plan.document["campaign_sha256"],
        "protocol": plan.document["protocol_sha256"],
    }.items():
        if (
            readback.document[f"{authority}_before_sha256"] != expected_digest
            or readback.document[f"{authority}_after_sha256"] != expected_digest
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_authority_binding_mismatch",
                f"replica {authority} authority differs from its frozen plan",
            )
    for effect in (
        "provider_effect",
        "public_effect",
        "live_root_effect",
        "canonical_effect",
        "coordination_effect",
        "mathematical_effect",
    ):
        if readback.document[effect] != "none":
            raise Card11ReplicaQualificationError(
                "card11_replica_effect_forbidden", f"replica has nonzero {effect}"
            )
    if any(
        value != "none"
        for value in (
            result.canonical_effect,
            result.coordination_effect,
            result.mathematical_effect,
            closeout["canonical_effect"],
            closeout["coordination_effect"],
            closeout["mathematical_effect"],
        )
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_effect_forbidden", "replica result or closeout has an effect"
        )

    return (
        started_at,
        completed_at,
        {
            "replica_index": evidence.replica_index,
            "preregistered_attempt_budget": slot["attempt_budget"],
            "operation_id": result.operation_id,
            "plan_digest": plan.digest_sha256,
            "trusted_base_identity": plan.document["trusted_base_identity"],
            "root_identity": result.root_identity,
            "permit_id": permit.permit_id,
            "permit_digest": permit.digest_sha256,
            "approval_checkpoint_ref": permit.approval_checkpoint_ref,
            "approval_capability_digest": permit.approval_capability_digest,
            "grant_digest": snapshot.grant_digest,
            "provisioning_capability_digest": snapshot.provisioning_capability_digest,
            "lease_id": snapshot.lease_id,
            "lease_scope_digest": snapshot.lease_scope_digest,
            "genesis_digest": snapshot.genesis_digest,
            "started_at": started["created_at"],
            "completed_at": closeout["completed_at"],
            "source_snapshot_digest": snapshot.snapshot_sha256,
            "research_control_digest": control.digest_sha256,
            "readback_digest": readback.digest_sha256,
            "closeout_digest": result_closeout_digest,
            "retained_lifecycle": snapshot.lifecycle,
            "retained_base_path": slot["base_path"],
        },
    )


def validate_card11_replica_set(
    preregistration: Card11ReplicaPreregistration,
    replicas: Sequence[Card11ReplicaEvidence],
) -> Card11ReplicaSetValidation:
    """Reconstruct exactly the preregistered three-root retained cohort."""

    if type(preregistration) is not Card11ReplicaPreregistration:
        raise TypeError("Card11 replica validation requires exact preregistration")
    manifest = preregistration.manifest
    journal = preregistration.journal
    manifest.verify_issued()
    journal.verify_issued()
    events = _read_journal_events(journal)
    journal_state = _journal_state(manifest, events)
    if (
        journal_state["terminal"] != "cohort_completed"
        or journal_state["next_index"] != 4
        or journal_state["active"] is not None
        or journal_state["pending_failure"] is not None
        or len(events) != 8
        or stat.S_IMODE(journal.path.stat().st_mode) & stat.S_IWUSR
    ):
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_incomplete",
            "successful validation requires one sealed exact three-success journal",
        )
    items = tuple(replicas)
    if len(items) != 3:
        raise Card11ReplicaQualificationError(
            "card11_replica_count_invalid", "C11-G replica validation requires exactly three entries"
        )
    if tuple(item.replica_index for item in items) != (1, 2, 3):
        raise Card11ReplicaQualificationError(
            "card11_replica_slot_mismatch", "replica evidence must preserve preregistered order"
        )
    slots = tuple(manifest.document["slots"])
    validated = tuple(
        _validate_replica(manifest=manifest, slot=slot, evidence=evidence)
        for slot, evidence in zip(slots, items, strict=True)
    )
    summaries = tuple(item[2] for item in validated)
    starts = tuple(event for event in events if event["kind"] == "replica_started")
    successes = tuple(
        event for event in events if event["kind"] == "replica_succeeded"
    )
    if len(starts) != 3 or len(successes) != 3:
        raise Card11ReplicaQualificationError(
            "card11_replica_journal_incomplete",
            "attempt journal does not contain exactly three starts and successes",
        )
    for summary, evidence, start, success in zip(
        summaries, items, starts, successes, strict=True
    ):
        operation = evidence.paths.control.for_operation(summary["operation_id"])
        if (
            start["replica_index"] != summary["replica_index"]
            or start["plan_digest"] != summary["plan_digest"]
            or start["permit_digest"] != summary["permit_digest"]
            or success["replica_index"] != summary["replica_index"]
            or success["plan_digest"] != summary["plan_digest"]
            or success["permit_digest"] != summary["permit_digest"]
            or success["closeout_sha256"] != _sha256(operation.closeout.read_bytes())
            or success["result_digest"] != _digest(evidence.result.to_mapping())
            or success["readback_digest"] != summary["readback_digest"]
            or _parse_time(start["recorded_at"], "journal start")
            > _parse_time(summary["started_at"], "retained start")
            or _parse_time(summary["completed_at"], "retained completion")
            > _parse_time(success["recorded_at"], "journal success")
        ):
            raise Card11ReplicaQualificationError(
                "card11_replica_journal_binding_mismatch",
                "external attempt journal differs from retained success evidence",
            )
    distinct_fields = (
        "operation_id",
        "plan_digest",
        "trusted_base_identity",
        "root_identity",
        "permit_id",
        "permit_digest",
        "approval_checkpoint_ref",
        "approval_capability_digest",
        "grant_digest",
        "provisioning_capability_digest",
        "lease_id",
        "lease_scope_digest",
        "genesis_digest",
        "retained_base_path",
    )
    for name in distinct_fields:
        if len({summary[name] for summary in summaries}) != 3:
            raise Card11ReplicaQualificationError(
                "card11_replica_identity_reused", f"replicas reuse {name}"
            )
    for previous, current in zip(validated, validated[1:]):
        if current[0] < previous[1]:
            raise Card11ReplicaQualificationError(
                "card11_replica_not_sequential", "replica execution intervals overlap"
            )
    verified_at = _utc_milliseconds(datetime.now(timezone.utc))
    document = {
        "schema_version": _SET_SCHEMA,
        "status": "validated_preregistered_software_cohort_only",
        "cohort_manifest_digest": manifest.digest_sha256,
        "template_digest": manifest.document["template"]["digest_sha256"],
        "source_commit": manifest.document["source_commit"],
        "replicas": list(summaries),
        "replica_count": 3,
        "execution_role": "software_replica",
        "attempt_evidence": {
            "preregistered_budget_per_slot": 1,
            "journal_path": _path_text(journal.path),
            "journal_sha256": _sha256(journal.path.read_bytes()),
            "journal_event_count": len(events),
            "journal_terminal_event_sha256": events[-1]["event_sha256"],
            "exact_started_slots": 3,
            "exact_successful_slots": 3,
            "exact_registered_operations_observed_per_base": 1,
            "caller_attempt_selector": False,
            "replacement_selector": False,
            "scope": (
                "module_authenticated_same_process_journal_plus_retained_operation_"
                "inventory_at_validation"
            ),
            "non_inference": (
                "does_not_claim_an_unbounded_negative_about_attempts_outside_this_"
                "preregistered_cohort"
            ),
        },
        "sequential": True,
        "retained_status": "present_and_quiesced_at_validation",
        "retained_verified_at": verified_at,
        "separate_human_boundary_required": True,
        "human_boundary_satisfied": False,
        "c11_g_qualified": False,
        "c11_h_authorized": False,
        "canonical_effect": "none",
        "coordination_effect": "none",
        "mathematical_effect": "none",
    }
    validation = Card11ReplicaSetValidation(
        document,
        _digest(document),
        _issuer=_SET_ISSUER,
    )
    object.__setattr__(
        validation,
        "_issuance_tag",
        hmac.new(
            _SET_KEY, validation.digest_sha256.encode("ascii"), hashlib.sha256
        ).digest(),
    )
    validation.verify_issued()
    return validation


__all__ = [
    "Card11ReplicaCohortManifest",
    "Card11ReplicaEvidence",
    "Card11ReplicaQualificationError",
    "Card11ReplicaSetValidation",
    "Card11ReplicaTemplate",
    "build_card11_replica_template",
    "preregister_card11_replica_cohort",
    "validate_card11_replica_set",
]
