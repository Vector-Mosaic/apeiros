"""Proof-neutral Card 13 qualification contracts.

This module is deliberately separate from :mod:`attempt_contract`.  The
historical v1 Session-intent and Attempt-result contracts remain inactive and
unchanged.  Card 13 uses the versioned v2 schemas only for a bounded shadow
qualification.  Validation never launches provider work, changes mathematical
state, or activates Mission coordination.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from .json_support import canonical_json_bytes, loads_strict_json_object
from .research_model import OperationFailure, OperationResult, deep_freeze, deep_thaw
from .validator import _schema_violations


CARD13_INTENT_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_session_execution_intent.v2.schema.json"
)
CARD13_RESULT_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "research_attempt_result_envelope.v2.schema.json"
)
DISCOVERY_FITNESS_CONFIGURATION_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "discovery_fitness_configuration.schema.json"
)
DISCOVERY_FITNESS_MANIFEST_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "discovery_fitness_manifest.schema.json"
)
DISCOVERY_FITNESS_CUSTODY_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "discovery_fitness_custody_attestation.schema.json"
)
DISCOVERY_FITNESS_RECEIPT_SCHEMA_REPO_PATH = (
    "systems/mathematical_research/contracts/schemas/"
    "discovery_fitness_qualification_receipt.schema.json"
)


@dataclass(frozen=True, slots=True)
class Card13ContractDocument:
    """An immutable schema- and semantic-validated Card 13 document."""

    document: Mapping[str, Any]
    digest_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "document", deep_freeze(self.document))
        expected = _sha256(canonical_json_bytes(self.document))
        if self.digest_sha256 != expected:
            raise ValueError("Card 13 contract digest does not match its document")


@dataclass(frozen=True, slots=True)
class DiscoveryFitnessFreeze:
    """One mutually bound process configuration and preregistration manifest."""

    configuration: Card13ContractDocument
    manifest: Card13ContractDocument
    freeze_sha256: str

    def __post_init__(self) -> None:
        material = {
            "configuration_document_sha256": self.configuration.digest_sha256,
            "manifest_document_sha256": self.manifest.digest_sha256,
            "configuration_sha256": self.configuration.document["configuration_sha256"],
            "manifest_sha256": self.manifest.document["manifest_sha256"],
        }
        if self.freeze_sha256 != _sha256(canonical_json_bytes(material)):
            raise ValueError("discovery-fitness freeze digest is stale")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _failure(code: str, location: str, message: str) -> OperationResult[Any]:
    return OperationResult(
        value=None,
        failure=OperationFailure(code, location, message),
    )


def _timestamp(
    value: Any,
    location: str,
    *,
    nullable: bool = False,
) -> tuple[datetime | None, OperationResult[Any] | None]:
    if value is None and nullable:
        return None, None
    if not isinstance(value, str) or not value:
        return None, _failure(
            "card13_timestamp_invalid",
            location,
            "must be an exact timezone-aware ISO-8601 timestamp",
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        return None, _failure(
            "card13_timestamp_invalid",
            location,
            "must be an exact timezone-aware ISO-8601 timestamp",
        )
    return parsed, None


def _validate_schema(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
    relative_path: str,
    contract_name: str,
) -> OperationResult[Any] | None:
    path = (Path(repo_root).resolve() / relative_path).resolve()
    try:
        schema = loads_strict_json_object(path.read_bytes())
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as exc:
        return _failure("card13_schema_invalid", str(path), str(exc))
    violations = _schema_violations(document, schema, schema, "$")
    if not violations:
        return None
    location, message = violations[0]
    return _failure(
        "card13_contract_invalid",
        f"{contract_name}.{location}",
        message,
    )


def _freeze_document(document: Mapping[str, Any]) -> Card13ContractDocument:
    material = deep_thaw(document)
    return Card13ContractDocument(
        document=material,
        digest_sha256=_sha256(canonical_json_bytes(material)),
    )


def _digest_without(document: Mapping[str, Any], *keys: str) -> str:
    material = {
        key: deep_thaw(value)
        for key, value in document.items()
        if key not in keys
    }
    return _sha256(canonical_json_bytes(material))


def card13_semantic_intent_digest(document: Mapping[str, Any]) -> str:
    """Bind every v2 intent field except its self-referential digest slot."""

    return _digest_without(document, "semantic_intent_sha256")


def discovery_fitness_configuration_digest(document: Mapping[str, Any]) -> str:
    """Digest the process configuration without creating a manifest hash cycle.

    The configuration digest excludes its self slot and the later-bound manifest
    digest.  The manifest includes this configuration digest; the final pair
    validator then binds the manifest digest back into the configuration.
    """

    return _digest_without(document, "configuration_sha256", "manifest_sha256")


def discovery_fitness_manifest_digest(document: Mapping[str, Any]) -> str:
    """Digest the complete manifest except its self-referential digest slot."""

    return _digest_without(document, "manifest_sha256")


def validate_card13_execution_intent(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[Card13ContractDocument]:
    """Validate one v2 shadow-qualification intent without dispatching it."""

    if not isinstance(document, Mapping):
        return _failure("card13_contract_invalid", "execution_intent", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative_path=CARD13_INTENT_SCHEMA_REPO_PATH,
        contract_name="execution_intent",
    )
    if failed is not None:
        return failed
    _, timestamp_failure = _timestamp(
        document["created_at"], "execution_intent.created_at"
    )
    if timestamp_failure is not None:
        return timestamp_failure
    if document["network_policy"] == "denied" and document["network_allowlist"]:
        return _failure(
            "card13_contract_invalid",
            "execution_intent.network_allowlist",
            "denied network policy requires an empty allowlist",
        )
    if document["network_policy"] == "allowlisted" and not document["network_allowlist"]:
        return _failure(
            "card13_contract_invalid",
            "execution_intent.network_allowlist",
            "allowlisted network policy requires an exact non-empty allowlist",
        )
    expected = card13_semantic_intent_digest(document)
    if document["semantic_intent_sha256"] != expected:
        return _failure(
            "card13_contract_invalid",
            "execution_intent.semantic_intent_sha256",
            "does not bind the complete frozen v2 intent",
        )
    return OperationResult(
        value=_freeze_document(document),
        metrics={
            "contract_version": 2,
            "coordination_mode": "mission_shadow_qualification",
            "mathematical_effect": "none",
        },
    )


def validate_card13_attempt_result(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
    intent: Card13ContractDocument | None = None,
) -> OperationResult[Card13ContractDocument]:
    """Validate one Workstation result envelope and its lifecycle invariants."""

    if not isinstance(document, Mapping):
        return _failure("card13_contract_invalid", "attempt_result", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative_path=CARD13_RESULT_SCHEMA_REPO_PATH,
        contract_name="attempt_result",
    )
    if failed is not None:
        return failed

    lifecycle = document["lifecycle"]
    terminal_lifecycles = {"succeeded", "failed", "cancelled", "unknown"}
    if document["terminal"] != (lifecycle in terminal_lifecycles):
        return _failure(
            "card13_lifecycle_invalid",
            "attempt_result.terminal",
            "must agree exactly with the lifecycle",
        )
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
    if lifecycle in {"running", *terminal_lifecycles} and started is None:
        return _failure(
            "card13_lifecycle_invalid",
            "attempt_result.started_at",
            "running or terminal work requires a provider start timestamp",
        )
    if document["terminal"] != (finished is not None):
        return _failure(
            "card13_lifecycle_invalid",
            "attempt_result.finished_at",
            "must exist exactly for terminal work",
        )
    if started is not None and finished is not None and finished < started:
        return _failure(
            "card13_lifecycle_invalid",
            "attempt_result.finished_at",
            "precedes provider start",
        )
    if lifecycle == "unknown":
        if (
            not document["unknown_effect"]
            or document["provider_effect"] != "unknown"
            or document["settlement_state"] != "blocked_unknown"
        ):
            return _failure(
                "card13_unknown_effect_invalid",
                "attempt_result",
                "unknown lifecycle must block settlement and preserve unknown effect",
            )
    elif document["unknown_effect"] or document["settlement_state"] == "blocked_unknown":
        return _failure(
            "card13_unknown_effect_invalid",
            "attempt_result",
            "known lifecycle cannot claim an unknown external effect",
        )
    if lifecycle in {"prepared", "submitting", "running"}:
        if document["settlement_state"] != "reserved" or document["late"]:
            return _failure(
                "card13_lifecycle_invalid",
                "attempt_result.settlement_state",
                "nonterminal work remains reserved and cannot be late evidence",
            )
    elif lifecycle != "unknown":
        expected_settlement = "evidence_only" if document["late"] else "eligible"
        if document["settlement_state"] != expected_settlement:
            return _failure(
                "card13_lifecycle_invalid",
                "attempt_result.settlement_state",
                "known terminal result has the wrong settlement disposition",
            )
        if document["provider_effect"] != "known_terminal":
            return _failure(
                "card13_lifecycle_invalid",
                "attempt_result.provider_effect",
                "known terminal work requires a known-terminal provider effect",
            )
    if lifecycle == "succeeded" and document["output_artifact_sha256"] is None:
        return _failure(
            "card13_result_invalid",
            "attempt_result.output_artifact_sha256",
            "successful work requires a content-addressed output artifact",
        )

    if intent is not None:
        if not isinstance(intent, Card13ContractDocument):
            return _failure(
                "card13_binding_invalid",
                "attempt_result.execution_intent_id",
                "requires a validated Card 13 intent",
            )
        expected_bindings = {
            "execution_intent_id": intent.document["intent_id"],
            "session_id": intent.document["session_id"],
            "configuration_sha256": intent.document["configuration_sha256"],
            "manifest_sha256": intent.document["manifest_sha256"],
            "case_id": intent.document["case_id"],
            "arm_id": intent.document["arm_id"],
            "coordination_epoch": intent.document["coordination_epoch"],
            "authorization_sha256": intent.document["authorization_sha256"],
            "provider_id": intent.document["provider_id"],
            "input_artifact_sha256": intent.document["source_tree_sha256"],
            "semantic_intent_sha256": intent.document["semantic_intent_sha256"],
        }
        for key, value in expected_bindings.items():
            if document[key] != value:
                return _failure(
                    "card13_binding_invalid",
                    f"attempt_result.{key}",
                    "does not bind the exact frozen v2 intent",
                )
    return OperationResult(
        value=_freeze_document(document),
        metrics={
            "attempt_owner": "workstation_control",
            "lifecycle": lifecycle,
            "mathematical_effect": "none",
        },
    )


def validate_discovery_fitness_configuration(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[Card13ContractDocument]:
    if not isinstance(document, Mapping):
        return _failure("card13_contract_invalid", "configuration", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative_path=DISCOVERY_FITNESS_CONFIGURATION_SCHEMA_REPO_PATH,
        contract_name="configuration",
    )
    if failed is not None:
        return failed
    created, created_failure = _timestamp(document["created_at"], "configuration.created_at")
    if created_failure is not None:
        return created_failure
    expires, expires_failure = _timestamp(document["expires_at"], "configuration.expires_at")
    if expires_failure is not None:
        return expires_failure
    if created is not None and expires is not None and expires <= created:
        return _failure(
            "card13_configuration_invalid",
            "configuration.expires_at",
            "must be later than created_at",
        )
    profile_ids = [item["profile_id"] for item in document["context_profiles"]]
    if len(profile_ids) != len(set(profile_ids)):
        return _failure(
            "card13_configuration_invalid",
            "configuration.context_profiles",
            "profile_id values must be unique",
        )
    expected = discovery_fitness_configuration_digest(document)
    if document["configuration_sha256"] != expected:
        return _failure(
            "card13_configuration_invalid",
            "configuration.configuration_sha256",
            "does not bind the frozen process configuration",
        )
    return OperationResult(value=_freeze_document(document))


def validate_discovery_fitness_manifest(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[Card13ContractDocument]:
    if not isinstance(document, Mapping):
        return _failure("card13_contract_invalid", "manifest", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative_path=DISCOVERY_FITNESS_MANIFEST_SCHEMA_REPO_PATH,
        contract_name="manifest",
    )
    if failed is not None:
        return failed
    _, timestamp_failure = _timestamp(document["frozen_at"], "manifest.frozen_at")
    if timestamp_failure is not None:
        return timestamp_failure
    arm_ids = [item["arm_id"] for item in document["arm_specs"]]
    if len(arm_ids) != len(set(arm_ids)):
        return _failure(
            "card13_manifest_invalid",
            "manifest.arm_specs",
            "arm_id values must be unique",
        )
    case_set = set(document["case_ids"])
    if (
        len(case_set) != 8
        or set(document["mandatory_case_ids"]) != case_set
        or set(document["reserve_order"]) != case_set
        or len(document["reserve_order"]) != 8
    ):
        return _failure(
            "card13_manifest_invalid",
            "manifest.case_ids",
            "case_ids, mandatory_case_ids, and reserve_order must name the same exact eight cases",
        )
    expected = discovery_fitness_manifest_digest(document)
    if document["manifest_sha256"] != expected:
        return _failure(
            "card13_manifest_invalid",
            "manifest.manifest_sha256",
            "does not bind the complete preregistration manifest",
        )
    return OperationResult(value=_freeze_document(document))


def freeze_discovery_fitness_contracts(
    configuration_document: Mapping[str, Any],
    manifest_document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[DiscoveryFitnessFreeze]:
    """Validate and mutually bind the complete Card 13 process freeze."""

    configuration_result = validate_discovery_fitness_configuration(
        configuration_document, repo_root=repo_root
    )
    if not configuration_result.ok:
        return OperationResult(value=None, failure=configuration_result.failure)
    manifest_result = validate_discovery_fitness_manifest(
        manifest_document, repo_root=repo_root
    )
    if not manifest_result.ok:
        return OperationResult(value=None, failure=manifest_result.failure)
    configuration = configuration_result.value
    manifest = manifest_result.value
    bindings = (
        (
            configuration.document["manifest_sha256"],
            manifest.document["manifest_sha256"],
            "configuration.manifest_sha256",
        ),
        (
            manifest.document["configuration_sha256"],
            configuration.document["configuration_sha256"],
            "manifest.configuration_sha256",
        ),
        (
            configuration.document["corpus_sha256"],
            manifest.document["corpus_sha256"],
            "manifest.corpus_sha256",
        ),
    )
    for actual, expected, location in bindings:
        if actual != expected:
            return _failure(
                "card13_freeze_binding_invalid",
                location,
                "does not bind the same frozen qualification",
            )
    configured_profiles = {
        item["profile_id"] for item in configuration.document["context_profiles"]
    }
    arm_profiles = {
        item["context_profile_id"] for item in manifest.document["arm_specs"]
    }
    if not arm_profiles.issubset(configured_profiles):
        return _failure(
            "card13_freeze_binding_invalid",
            "manifest.arm_specs",
            "references a Context profile absent from the process configuration",
        )
    required_attempts = len(manifest.document["case_ids"]) * len(
        manifest.document["arm_specs"]
    )
    if configuration.document["budget_profile"]["max_total_attempts"] < required_attempts:
        return _failure(
            "card13_freeze_binding_invalid",
            "configuration.budget_profile.max_total_attempts",
            "cannot cover the complete preregistered case-by-arm matrix",
        )
    if list(configuration.document["reserve_order"]) != list(
        manifest.document["reserve_order"]
    ):
        return _failure(
            "card13_freeze_binding_invalid",
            "configuration.reserve_order",
            "must preserve the exact preregistered reserve order",
        )
    material = {
        "configuration_document_sha256": configuration.digest_sha256,
        "manifest_document_sha256": manifest.digest_sha256,
        "configuration_sha256": configuration.document["configuration_sha256"],
        "manifest_sha256": manifest.document["manifest_sha256"],
    }
    frozen = DiscoveryFitnessFreeze(
        configuration=configuration,
        manifest=manifest,
        freeze_sha256=_sha256(canonical_json_bytes(material)),
    )
    return OperationResult(
        value=frozen,
        metrics={
            "case_count": 8,
            "arm_count": len(manifest.document["arm_specs"]),
            "attempt_count": required_attempts,
            "mission_coordination": "inactive",
        },
    )


def validate_custody_attestation_shape(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[Card13ContractDocument]:
    """Validate attestation shape only; this does not authenticate a signature."""

    if not isinstance(document, Mapping):
        return _failure("card13_contract_invalid", "custody_attestation", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative_path=DISCOVERY_FITNESS_CUSTODY_SCHEMA_REPO_PATH,
        contract_name="custody_attestation",
    )
    if failed is not None:
        return failed
    issued, issued_failure = _timestamp(document["issued_at"], "custody_attestation.issued_at")
    if issued_failure is not None:
        return issued_failure
    expires, expires_failure = _timestamp(document["expires_at"], "custody_attestation.expires_at")
    if expires_failure is not None:
        return expires_failure
    if issued is not None and expires is not None and expires <= issued:
        return _failure(
            "card13_custody_invalid",
            "custody_attestation.expires_at",
            "must be later than issued_at",
        )
    purpose_by_kind = {
        "custody_ready": "prove_external_custody",
        "barrier_bound_reveal": "authorize_case_reveal",
        "adjudication_result": "return_categorical_adjudication",
    }
    if document["purpose"] != purpose_by_kind[document["kind"]]:
        return _failure(
            "card13_custody_invalid",
            "custody_attestation.purpose",
            "does not match the attestation kind",
        )
    if document["kind"] == "custody_ready" and (
        document["barrier_sha256"] is not None
        or document["payload_sha256"] is not None
    ):
        return _failure(
            "card13_custody_invalid",
            "custody_attestation",
            "custody readiness must precede and cannot claim a barrier or payload",
        )
    if document["kind"] != "custody_ready" and (
        document["barrier_sha256"] is None
        or document["payload_sha256"] is None
    ):
        return _failure(
            "card13_custody_invalid",
            "custody_attestation",
            "reveal and adjudication require both the closed barrier and bound payload",
        )
    return OperationResult(
        value=_freeze_document(document),
        metrics={"signature_authenticated": False, "shape_validated": True},
    )


def validate_discovery_fitness_receipt(
    document: Mapping[str, Any],
    *,
    repo_root: Path | str,
) -> OperationResult[Card13ContractDocument]:
    if not isinstance(document, Mapping):
        return _failure("card13_contract_invalid", "qualification_receipt", "must be an object")
    failed = _validate_schema(
        document,
        repo_root=repo_root,
        relative_path=DISCOVERY_FITNESS_RECEIPT_SCHEMA_REPO_PATH,
        contract_name="qualification_receipt",
    )
    if failed is not None:
        return failed
    _, timestamp_failure = _timestamp(document["created_at"], "qualification_receipt.created_at")
    if timestamp_failure is not None:
        return timestamp_failure
    software_gate_statuses = tuple(
        document[key]["status"]
        for key in (
            "protocol_validity",
            "hard_safety",
            "contamination",
            "operational_qualification",
        )
    )
    if "failed" in software_gate_statuses:
        if (
            document["card13_status"] != "failed"
            or document["decision"] != "repair_or_redesign"
        ):
            return _failure(
                "card13_receipt_invalid",
                "qualification_receipt.card13_status",
                "a failed noncompensating software gate requires failed/repair_or_redesign",
            )
    elif any(status != "passed" for status in software_gate_statuses):
        if (
            document["card13_status"] != "inconclusive"
            or document["decision"] != "remain_inconclusive_same_scale"
        ):
            return _failure(
                "card13_receipt_invalid",
                "qualification_receipt.card13_status",
                "an unresolved noncompensating software gate requires inconclusive closeout",
            )
    if document["card13_status"] == "software_qualified_restricted_blocked":
        if (
            any(status != "passed" for status in software_gate_statuses)
            or
            document["custody_and_exposure"]["status"] != "unavailable"
            or document["blinded_capability"]["status"] != "unavailable"
            or document["decision"] != "restricted_gate_unavailable"
        ):
            return _failure(
                "card13_receipt_invalid",
                "qualification_receipt.card13_status",
                "software-only qualification must report custody and blinded capability unavailable",
            )
    if document["card13_status"] == "restricted_qualified":
        required_passes = (
            "protocol_validity",
            "custody_and_exposure",
            "historical_regression",
            "blinded_capability",
            "hard_safety",
            "contamination",
            "operational_qualification",
        )
        if any(document[key]["status"] != "passed" for key in required_passes):
            return _failure(
                "card13_receipt_invalid",
                "qualification_receipt.card13_status",
                "restricted qualification requires every noncompensating mandatory gate",
            )
    return OperationResult(
        value=_freeze_document(document),
        metrics={
            "scalar_score_present": False,
            "mission_coordination": "inactive",
            "mathematical_effect": "none",
        },
    )
