"""Strict, content-safe contracts for concrete research Attempts."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass, field as dataclass_field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import ContractError


_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_SAFE_CODE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_MEDIA_TYPE_RE = re.compile(
    r"^(?:\*/\*|[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+)$"
)
_WINDOWS_RESERVED_NAMES = {
    "aux",
    "con",
    "nul",
    "prn",
    *(f"com{index}" for index in range(1, 10)),
    *(f"lpt{index}" for index in range(1, 10)),
}
_PROMPT_INPUT_ASSESSMENT_ISSUER_TOKEN = object()
_PROMPT_INPUT_ASSESSMENT_ISSUER_SECRET = os.urandom(32)
_PREPARED_ATTEMPT_RECEIPT_ISSUER_TOKEN = object()
_PREPARED_ATTEMPT_RECEIPT_ISSUER_SECRET = os.urandom(32)
_ATTEMPT_TERMINATION_OBSERVATION_ISSUER_TOKEN = object()
_ATTEMPT_TERMINATION_OBSERVATION_ISSUER_SECRET = os.urandom(32)


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def require_id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ContractError("invalid_identifier", f"{field} is not a valid identifier.")
    return value


def require_digest(value: str, field: str) -> str:
    if not isinstance(value, str) or not _DIGEST_RE.fullmatch(value):
        raise ContractError("invalid_digest", f"{field} must be a lowercase SHA-256 digest.")
    return value


def require_commit(value: str) -> str:
    if not isinstance(value, str) or not _COMMIT_RE.fullmatch(value):
        raise ContractError(
            "invalid_source_commit",
            "source_commit must be a resolved hexadecimal commit identity.",
        )
    return value


def require_safe_code(value: str, field: str) -> str:
    if not isinstance(value, str) or not _SAFE_CODE_RE.fullmatch(value):
        raise ContractError("invalid_safe_code", f"{field} is not a safe diagnostic code.")
    return value


def require_bounded_text(value: str, field: str, *, maximum: int = 512) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(character in value for character in "\x00\r\n")
    ):
        raise ContractError(
            "invalid_bounded_text",
            f"{field} must be bounded nonempty text without control delimiters.",
        )
    return value


def require_absolute_path(value: str | Path, field: str) -> str:
    if not isinstance(value, (str, Path)):
        raise ContractError("invalid_path", f"{field} must be an absolute path.")
    raw = str(value)
    if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
        raise ContractError("invalid_path", f"{field} contains forbidden content.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ContractError("invalid_path", f"{field} must be absolute.")
    return str(path.resolve(strict=False))


def require_lexical_absolute_path(value: str | Path, field: str) -> str:
    """Normalize an absolute path without following links or reparse points.

    Provider artifact paths must retain their lexical identity until the
    adapter can inspect every path component. Resolving here would erase the
    fact that a provider supplied a symlink or other reparse-point path.
    """

    if not isinstance(value, (str, Path)):
        raise ContractError("invalid_path", f"{field} must be an absolute path.")
    raw = str(value)
    if not raw or "\x00" in raw or "\r" in raw or "\n" in raw:
        raise ContractError("invalid_path", f"{field} contains forbidden content.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ContractError("invalid_path", f"{field} must be absolute.")
    return os.path.abspath(path)


def require_attachment_logical_name(value: str, field: str) -> str:
    """Validate one portable, canonical relative path used inside staging."""

    if (
        not isinstance(value, str)
        or not value
        or len(value) > 512
        or value.startswith("/")
        or "\\" in value
        or any(ord(character) < 32 for character in value)
    ):
        raise ContractError(
            "invalid_attachment_logical_name",
            f"{field} must be a bounded portable relative path.",
        )
    components = value.split("/")
    if any(
        not component
        or component in {".", ".."}
        or len(component) > 255
        or component.endswith((" ", "."))
        or any(character in '<>:"|?*' for character in component)
        or component.split(".", 1)[0].casefold() in _WINDOWS_RESERVED_NAMES
        for component in components
    ):
        raise ContractError(
            "invalid_attachment_logical_name",
            f"{field} contains a non-portable or reserved path component.",
        )
    return value


def staged_attachment_path(staging_root: str | Path, logical_name: str) -> str:
    root = Path(require_lexical_absolute_path(staging_root, "input_staging_root"))
    name = require_attachment_logical_name(logical_name, "attachment.logical_name")
    candidate = Path(os.path.abspath(root.joinpath(*name.split("/"))))
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ContractError(
            "attachment_staging_escape",
            "The attachment staging path escapes its exact Attempt root.",
        ) from exc
    return str(candidate)


class AttemptState(str, Enum):
    PREPARED = "prepared"
    LAUNCH_REQUESTED = "launch_requested"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    FENCED = "fenced"


TERMINAL_STATES = {
    AttemptState.SUCCEEDED,
    AttemptState.FAILED,
    AttemptState.CANCELLED,
    AttemptState.UNKNOWN,
    AttemptState.FENCED,
}


class ProviderState(str, Enum):
    NOT_FOUND = "not_found"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class AttemptTerminationClass(str, Enum):
    """Closed Workstation fact classification for one terminal Attempt head."""

    PROVIDER_SUCCEEDED = "provider_succeeded"
    PROVIDER_FAILED = "provider_failed"
    PROVIDER_CANCELLED = "provider_cancelled"
    CANCELLED_BEFORE_EFFECT = "cancelled_before_effect"
    PROVIDER_REJECTED_BEFORE_EFFECT = "provider_rejected_before_effect"
    FENCED_BEFORE_EFFECT = "fenced_before_effect"
    FENCED_AFTER_EFFECT = "fenced_after_effect"
    UNKNOWN_EFFECT = "unknown_effect"


class ProviderEffectCertainty(str, Enum):
    """Whether the provider effect boundary is absent, known, or unresolved."""

    NONE = "none"
    KNOWN = "known"
    UNKNOWN = "unknown"


class SandboxPolicy(str, Enum):
    READ_ONLY = "read-only"
    WORKSPACE_WRITE = "workspace-write"


class NetworkPolicy(str, Enum):
    DENIED = "denied"
    ALLOWLISTED = "allowlisted"


class PromptTransport(str, Enum):
    """Closed provider input transport owned by Workstation."""

    STDIN_PROMPT = "stdin_prompt"


class PromptMeasurementProfile(str, Enum):
    """Closed deterministic prompt-unit estimators; not vendor token claims."""

    UTF8_BYTES_V1 = "utf8_bytes_v1"


class EnforcementLevel(str, Enum):
    HARD = "hard"
    BEST_EFFORT = "best_effort"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class CancellationPolicy:
    authorization_bound: bool = True
    coordination_bound: bool = True
    on_pause: str = "request_cancel"
    on_revoke: str = "request_cancel"
    retry_on_unknown: bool = False

    def __post_init__(self) -> None:
        if not (
            self.authorization_bound is True
            and self.coordination_bound is True
            and self.on_pause == "request_cancel"
            and self.on_revoke == "request_cancel"
            and self.retry_on_unknown is False
        ):
            raise ContractError(
                "invalid_cancellation_policy",
                "cancellation_policy must remain authorization- and coordination-bound.",
            )

    def as_dict(self) -> dict[str, bool | str]:
        return {
            "authorization_bound": self.authorization_bound,
            "coordination_bound": self.coordination_bound,
            "on_pause": self.on_pause,
            "on_revoke": self.on_revoke,
            "retry_on_unknown": self.retry_on_unknown,
        }


@dataclass(frozen=True)
class ResourceRequest:
    vcpu: int
    memory_mb: int
    disk_mb: int
    timeout_seconds: int
    max_output_bytes: int

    def __post_init__(self) -> None:
        for field in (
            "vcpu",
            "memory_mb",
            "disk_mb",
            "timeout_seconds",
            "max_output_bytes",
        ):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ContractError(
                    "invalid_resource_request",
                    f"resource_request.{field} must be a positive integer.",
                )

    def as_dict(self) -> dict[str, int]:
        return {
            "vcpu": self.vcpu,
            "memory_mb": self.memory_mb,
            "disk_mb": self.disk_mb,
            "timeout_seconds": self.timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {"schema": "wc.research_attempt_resource_request.v1", **self.as_dict()}
            )
        )


@dataclass(frozen=True)
class ResourceEnforcementReport:
    provider_id: str
    provider_profile: str
    vcpu: EnforcementLevel
    memory_mb: EnforcementLevel
    disk_mb: EnforcementLevel
    timeout_seconds: EnforcementLevel
    max_output_bytes: EnforcementLevel
    tool_policy: EnforcementLevel
    network_policy: EnforcementLevel
    sandbox_policy: SandboxPolicy
    sandbox_enforced: bool

    def __post_init__(self) -> None:
        require_id(self.provider_id, "provider_id")
        if (
            not isinstance(self.provider_profile, str)
            or not self.provider_profile
            or len(self.provider_profile) > 256
            or any(ch in self.provider_profile for ch in "\x00\r\n")
        ):
            raise ContractError("invalid_provider_profile", "provider_profile is invalid.")
        for field in (
            "vcpu",
            "memory_mb",
            "disk_mb",
            "timeout_seconds",
            "max_output_bytes",
            "tool_policy",
            "network_policy",
        ):
            if not isinstance(getattr(self, field), EnforcementLevel):
                raise ContractError(
                    "invalid_enforcement_report",
                    f"{field} must be a validated EnforcementLevel.",
                )
        if not isinstance(self.sandbox_policy, SandboxPolicy):
            raise ContractError(
                "invalid_enforcement_report",
                "sandbox_policy must be a validated SandboxPolicy.",
            )
        if not isinstance(self.sandbox_enforced, bool):
            raise ContractError(
                "invalid_enforcement_report",
                "sandbox_enforced must be boolean.",
            )

    @property
    def all_resources_hard(self) -> bool:
        return all(
            level is EnforcementLevel.HARD
            for level in (
                self.vcpu,
                self.memory_mb,
                self.disk_mb,
                self.timeout_seconds,
                self.max_output_bytes,
            )
        )

    @property
    def all_execution_policies_hard(self) -> bool:
        return all(
            level is EnforcementLevel.HARD
            for level in (self.tool_policy, self.network_policy)
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "vcpu": self.vcpu.value,
            "memory_mb": self.memory_mb.value,
            "disk_mb": self.disk_mb.value,
            "timeout_seconds": self.timeout_seconds.value,
            "max_output_bytes": self.max_output_bytes.value,
            "tool_policy": self.tool_policy.value,
            "network_policy": self.network_policy.value,
            "sandbox_policy": self.sandbox_policy.value,
            "sandbox_enforced": self.sandbox_enforced,
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {"schema": "wc.research_attempt_resource_enforcement.v2", **self.as_dict()}
            )
        )


_ENFORCEMENT_RANK = {
    EnforcementLevel.UNSUPPORTED: 0,
    EnforcementLevel.BEST_EFFORT: 1,
    EnforcementLevel.HARD: 2,
}


@dataclass(frozen=True)
class ExecutionPolicyRequirements:
    """Minimum provider enforcement required for one concrete Attempt."""

    resource_minimum: EnforcementLevel
    tool_minimum: EnforcementLevel
    network_minimum: EnforcementLevel
    sandbox_minimum: EnforcementLevel

    def __post_init__(self) -> None:
        for field in (
            "resource_minimum",
            "tool_minimum",
            "network_minimum",
            "sandbox_minimum",
        ):
            try:
                object.__setattr__(self, field, EnforcementLevel(getattr(self, field)))
            except ValueError as exc:
                raise ContractError(
                    "invalid_execution_policy_requirements",
                    f"{field} must be a validated EnforcementLevel.",
                ) from exc

    def as_dict(self) -> dict[str, str]:
        return {
            "resource_minimum": self.resource_minimum.value,
            "tool_minimum": self.tool_minimum.value,
            "network_minimum": self.network_minimum.value,
            "sandbox_minimum": self.sandbox_minimum.value,
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_execution_policy_requirements.v1",
                    **self.as_dict(),
                }
            )
        )

    def unmet_categories(self, report: ResourceEnforcementReport) -> tuple[str, ...]:
        if not isinstance(report, ResourceEnforcementReport):
            raise ContractError(
                "invalid_enforcement_report",
                "report must be a validated ResourceEnforcementReport.",
            )
        actual_resource = min(
            (
                report.vcpu,
                report.memory_mb,
                report.disk_mb,
                report.timeout_seconds,
                report.max_output_bytes,
            ),
            key=_ENFORCEMENT_RANK.__getitem__,
        )
        sandbox_actual = (
            EnforcementLevel.HARD
            if report.sandbox_enforced
            else EnforcementLevel.UNSUPPORTED
        )
        actual = {
            "resource": actual_resource,
            "tool": report.tool_policy,
            "network": report.network_policy,
            "sandbox": sandbox_actual,
        }
        required = {
            "resource": self.resource_minimum,
            "tool": self.tool_minimum,
            "network": self.network_minimum,
            "sandbox": self.sandbox_minimum,
        }
        return tuple(
            category
            for category in ("resource", "tool", "network", "sandbox")
            if _ENFORCEMENT_RANK[actual[category]]
            < _ENFORCEMENT_RANK[required[category]]
        )

    def is_satisfied_by(self, report: ResourceEnforcementReport) -> bool:
        return not self.unmet_categories(report)


@dataclass(frozen=True)
class ProviderInputCapability:
    """Provider-issued technical input limits; never execution authorization."""

    provider_id: str
    provider_profile: str
    model_profile: str
    reasoning_effort: str
    prompt_transport: PromptTransport
    max_prompt_bytes: int
    prompt_measurement_profile: PromptMeasurementProfile
    max_prompt_units: int
    qualification_receipt_sha256: str | None
    max_attachment_count: int
    max_attachment_bytes: int
    supported_media_types: tuple[str, ...]
    supported_encodings: tuple[str, ...]
    binary_encoding_supported: bool
    staged_input_supported: bool

    def __post_init__(self) -> None:
        require_id(self.provider_id, "provider_input_capability.provider_id")
        for field in ("provider_profile", "model_profile", "reasoning_effort"):
            require_bounded_text(
                getattr(self, field),
                f"provider_input_capability.{field}",
                maximum=256,
            )
        for field in (
            "max_prompt_bytes",
            "max_prompt_units",
            "max_attachment_count",
            "max_attachment_bytes",
        ):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ContractError(
                    "invalid_provider_input_capability",
                    f"{field} must be a nonnegative integer.",
                )
        try:
            object.__setattr__(
                self,
                "prompt_transport",
                PromptTransport(self.prompt_transport),
            )
            object.__setattr__(
                self,
                "prompt_measurement_profile",
                PromptMeasurementProfile(self.prompt_measurement_profile),
            )
        except ValueError as exc:
            raise ContractError(
                "invalid_provider_input_capability",
                "Prompt transport and measurement profile must be closed values.",
            ) from exc
        if self.qualification_receipt_sha256 is not None:
            require_digest(
                self.qualification_receipt_sha256,
                "provider_input_capability.qualification_receipt_sha256",
            )
        media_types = tuple(self.supported_media_types)
        encodings = tuple(self.supported_encodings)
        if (
            media_types != tuple(sorted(media_types))
            or len(media_types) != len(set(media_types))
            or any(_MEDIA_TYPE_RE.fullmatch(item) is None for item in media_types)
        ):
            raise ContractError(
                "invalid_provider_input_capability",
                "supported_media_types must be a sorted unique exact sequence.",
            )
        if (
            encodings != tuple(sorted(encodings))
            or len(encodings) != len(set(encodings))
        ):
            raise ContractError(
                "invalid_provider_input_capability",
                "supported_encodings must be a sorted unique exact sequence.",
            )
        for index, encoding in enumerate(encodings):
            require_bounded_text(
                encoding,
                f"provider_input_capability.supported_encodings[{index}]",
                maximum=128,
            )
        if not isinstance(self.binary_encoding_supported, bool) or not isinstance(
            self.staged_input_supported,
            bool,
        ):
            raise ContractError(
                "invalid_provider_input_capability",
                "Provider input capability support flags must be boolean.",
            )
        if self.staged_input_supported:
            if self.max_attachment_count == 0 or self.max_attachment_bytes == 0:
                raise ContractError(
                    "invalid_provider_input_capability",
                    "Staged input support requires positive attachment ceilings.",
                )
        elif self.max_attachment_count != 0 or self.max_attachment_bytes != 0:
            raise ContractError(
                "invalid_provider_input_capability",
                "A provider without staging support must publish zero attachment ceilings.",
            )
        object.__setattr__(self, "supported_media_types", media_types)
        object.__setattr__(self, "supported_encodings", encodings)

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "model_profile": self.model_profile,
            "reasoning_effort": self.reasoning_effort,
            "prompt_transport": self.prompt_transport.value,
            "max_prompt_bytes": self.max_prompt_bytes,
            "prompt_measurement_profile": self.prompt_measurement_profile.value,
            "max_prompt_units": self.max_prompt_units,
            "qualification_receipt_sha256": self.qualification_receipt_sha256,
            "max_attachment_count": self.max_attachment_count,
            "max_attachment_bytes": self.max_attachment_bytes,
            "supported_media_types": list(self.supported_media_types),
            "supported_encodings": list(self.supported_encodings),
            "binary_encoding_supported": self.binary_encoding_supported,
            "staged_input_supported": self.staged_input_supported,
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_provider_input_capability.v3",
                    **self.as_dict(),
                }
            )
        )


def measure_prompt_units(
    profile: PromptMeasurementProfile,
    prompt_bytes: bytes,
) -> int:
    """Measure exact prompt units under one closed local profile."""

    if type(prompt_bytes) is not bytes:
        raise ContractError(
            "invalid_prompt_bytes",
            "Prompt measurement requires immutable exact bytes.",
        )
    try:
        selected = PromptMeasurementProfile(profile)
    except ValueError as exc:
        raise ContractError(
            "prompt_measurement_unavailable",
            "The prompt measurement profile is not implemented.",
        ) from exc
    if selected is PromptMeasurementProfile.UTF8_BYTES_V1:
        try:
            prompt_bytes.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ContractError(
                "prompt_measurement_unavailable",
                "The UTF-8 prompt measurement profile requires valid UTF-8 bytes.",
            ) from exc
        return len(prompt_bytes)
    raise ContractError(
        "prompt_measurement_unavailable",
        "The prompt measurement profile is not implemented.",
    )


@dataclass(frozen=True)
class PromptInputAssessment:
    """Adapter-issued exact assessment of one immutable prompt payload.

    Providers construct structural measurements.  Only the adapter may validate
    provider truth and attach the process-local issuer seal accepted by creation
    authority.
    """

    provider_id: str
    provider_profile: str
    model_profile: str
    reasoning_effort: str
    provider_input_capability_sha256: str
    prompt_digest: str
    prompt_byte_length: int
    prompt_transport: PromptTransport
    prompt_measurement_profile: PromptMeasurementProfile
    measured_units: int
    fits: bool
    _issuer_token: object | None = dataclass_field(
        default=None,
        repr=False,
        compare=False,
    )
    _issuer_seal: str = dataclass_field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        require_id(self.provider_id, "prompt_input_assessment.provider_id")
        for field in ("provider_profile", "model_profile", "reasoning_effort"):
            require_bounded_text(
                getattr(self, field),
                f"prompt_input_assessment.{field}",
                maximum=256,
            )
        require_digest(
            self.provider_input_capability_sha256,
            "prompt_input_assessment.provider_input_capability_sha256",
        )
        require_digest(self.prompt_digest, "prompt_input_assessment.prompt_digest")
        for field in ("prompt_byte_length", "measured_units"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ContractError(
                    "invalid_prompt_input_assessment",
                    f"{field} must be a nonnegative integer.",
                )
        try:
            object.__setattr__(
                self,
                "prompt_transport",
                PromptTransport(self.prompt_transport),
            )
            object.__setattr__(
                self,
                "prompt_measurement_profile",
                PromptMeasurementProfile(self.prompt_measurement_profile),
            )
        except ValueError as exc:
            raise ContractError(
                "invalid_prompt_input_assessment",
                "Prompt transport and measurement profile must be closed values.",
            ) from exc
        if type(self.fits) is not bool:
            raise ContractError(
                "invalid_prompt_input_assessment",
                "fits must be an exact boolean.",
            )

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "model_profile": self.model_profile,
            "reasoning_effort": self.reasoning_effort,
            "provider_input_capability_sha256": (
                self.provider_input_capability_sha256
            ),
            "prompt_digest": self.prompt_digest,
            "prompt_byte_length": self.prompt_byte_length,
            "prompt_transport": self.prompt_transport.value,
            "prompt_measurement_profile": self.prompt_measurement_profile.value,
            "measured_units": self.measured_units,
            "fits": self.fits,
        }

    def verify_issued(self) -> None:
        """Reject structural or altered values not issued by this process."""

        if (
            type(self) is not PromptInputAssessment
            or self._issuer_token is not _PROMPT_INPUT_ASSESSMENT_ISSUER_TOKEN
            or not isinstance(self._issuer_seal, str)
            or not hmac.compare_digest(
                self._issuer_seal,
                _prompt_input_assessment_issuer_seal(self),
            )
        ):
            raise ContractError(
                "prompt_input_assessment_not_issued",
                "The prompt input assessment lacks exact Workstation issuer authority.",
            )

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_prompt_input_assessment.v2",
                    **self.as_dict(),
                }
            )
        )


def _prompt_input_assessment_issuer_seal(
    assessment: PromptInputAssessment,
) -> str:
    return hmac.new(
        _PROMPT_INPUT_ASSESSMENT_ISSUER_SECRET,
        assessment.digest.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _issue_prompt_input_assessment(
    assessment: PromptInputAssessment,
) -> PromptInputAssessment:
    """Attach Workstation's process-local seal after provider validation."""

    if type(assessment) is not PromptInputAssessment:
        raise TypeError("Prompt assessment issuance requires the exact contract type")
    issued = replace(
        assessment,
        _issuer_token=_PROMPT_INPUT_ASSESSMENT_ISSUER_TOKEN,
        _issuer_seal=_prompt_input_assessment_issuer_seal(assessment),
    )
    issued.verify_issued()
    return issued


@dataclass(frozen=True)
class SourceAttachment:
    """Issuer-authorized source bytes that Workstation must stage exactly."""

    logical_name: str
    source_path: str
    sha256: str
    byte_length: int
    media_type: str
    encoding: str | None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "logical_name",
            require_attachment_logical_name(
                self.logical_name,
                "source_attachment.logical_name",
            ),
        )
        object.__setattr__(
            self,
            "source_path",
            require_lexical_absolute_path(
                self.source_path,
                "source_attachment.source_path",
            ),
        )
        require_digest(self.sha256, "source_attachment.sha256")
        if (
            isinstance(self.byte_length, bool)
            or not isinstance(self.byte_length, int)
            or self.byte_length < 0
        ):
            raise ContractError(
                "invalid_attachment_byte_length",
                "source_attachment.byte_length must be a nonnegative integer.",
            )
        require_bounded_text(
            self.media_type,
            "source_attachment.media_type",
            maximum=256,
        )
        if self.media_type == "*/*" or _MEDIA_TYPE_RE.fullmatch(self.media_type) is None:
            raise ContractError(
                "invalid_attachment_media_type",
                "source_attachment.media_type must be one exact media type.",
            )
        if self.encoding is not None:
            require_bounded_text(
                self.encoding,
                "source_attachment.encoding",
                maximum=128,
            )

    def as_dict(self) -> dict[str, Any]:
        return {
            "logical_name": self.logical_name,
            "source_path": self.source_path,
            "sha256": self.sha256,
            "byte_length": self.byte_length,
            "media_type": self.media_type,
            "encoding": self.encoding,
        }


@dataclass(frozen=True)
class StagedInputAttachment:
    """Non-authoritative provider-visible copy of one exact source attachment."""

    logical_name: str
    staged_path: str
    sha256: str
    byte_length: int
    media_type: str
    encoding: str | None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "logical_name",
            require_attachment_logical_name(
                self.logical_name,
                "staged_attachment.logical_name",
            ),
        )
        object.__setattr__(
            self,
            "staged_path",
            require_lexical_absolute_path(
                self.staged_path,
                "staged_attachment.staged_path",
            ),
        )
        require_digest(self.sha256, "staged_attachment.sha256")
        if (
            isinstance(self.byte_length, bool)
            or not isinstance(self.byte_length, int)
            or self.byte_length < 0
        ):
            raise ContractError(
                "invalid_attachment_byte_length",
                "staged_attachment.byte_length must be a nonnegative integer.",
            )
        require_bounded_text(
            self.media_type,
            "staged_attachment.media_type",
            maximum=256,
        )
        if self.media_type == "*/*" or _MEDIA_TYPE_RE.fullmatch(self.media_type) is None:
            raise ContractError(
                "invalid_attachment_media_type",
                "staged_attachment.media_type must be one exact media type.",
            )
        if self.encoding is not None:
            require_bounded_text(
                self.encoding,
                "staged_attachment.encoding",
                maximum=128,
            )

    def as_dict(self) -> dict[str, Any]:
        return {
            "logical_name": self.logical_name,
            "staged_path": self.staged_path,
            "sha256": self.sha256,
            "byte_length": self.byte_length,
            "media_type": self.media_type,
            "encoding": self.encoding,
        }


def require_sorted_source_attachments(
    value: Sequence[SourceAttachment],
) -> tuple[SourceAttachment, ...]:
    if not isinstance(value, (tuple, list)) or isinstance(value, (str, bytes)):
        raise ContractError(
            "invalid_source_attachments",
            "source_attachments must be an exact sorted sequence.",
        )
    attachments = tuple(value)
    if any(type(item) is not SourceAttachment for item in attachments):
        raise ContractError(
            "invalid_source_attachments",
            "Every source attachment must be an exact SourceAttachment.",
        )
    names = tuple(item.logical_name for item in attachments)
    if names != tuple(sorted(names)) or len(names) != len(set(names)):
        raise ContractError(
            "invalid_source_attachment_order",
            "source_attachments must have unique logical names in sorted order.",
        )
    if os.name == "nt" and len({name.casefold() for name in names}) != len(names):
        raise ContractError(
            "source_attachment_name_collision",
            "source_attachments contain a Windows case-fold name collision.",
        )
    return attachments


def require_sorted_staged_attachments(
    value: Sequence[StagedInputAttachment],
) -> tuple[StagedInputAttachment, ...]:
    if not isinstance(value, (tuple, list)) or isinstance(value, (str, bytes)):
        raise ContractError(
            "invalid_staged_attachments",
            "staged_attachments must be an exact sorted sequence.",
        )
    attachments = tuple(value)
    if any(type(item) is not StagedInputAttachment for item in attachments):
        raise ContractError(
            "invalid_staged_attachments",
            "Every staged attachment must be an exact StagedInputAttachment.",
        )
    names = tuple(item.logical_name for item in attachments)
    if names != tuple(sorted(names)) or len(names) != len(set(names)):
        raise ContractError(
            "invalid_staged_attachment_order",
            "staged_attachments must have unique logical names in sorted order.",
        )
    if os.name == "nt" and len({name.casefold() for name in names}) != len(names):
        raise ContractError(
            "staged_attachment_name_collision",
            "staged_attachments contain a Windows case-fold name collision.",
        )
    return attachments


@dataclass(frozen=True)
class ProviderExecutionSpec:
    """Closed provider-safe operational view with no semantic or CAS lineage."""

    binding_digest: str
    provider_id: str
    provider_profile: str
    model_profile: str
    reasoning_effort: str
    sandbox_policy: SandboxPolicy
    resource_request: ResourceRequest
    allowed_tools: tuple[str, ...]
    network_policy: NetworkPolicy
    network_allowlist: tuple[str, ...]
    cancellation_policy: CancellationPolicy
    execution_policy_requirements: ExecutionPolicyRequirements
    execution_policy_sha256: str
    provider_input_capability_sha256: str
    working_directory: str
    prompt_digest: str
    prompt_byte_length: int
    prompt_input_assessment_sha256: str
    output_directory: str
    input_staging_root: str
    staged_attachments: tuple[StagedInputAttachment, ...]

    def __post_init__(self) -> None:
        require_digest(self.binding_digest, "provider_execution_spec.binding_digest")
        require_id(self.provider_id, "provider_execution_spec.provider_id")
        for field in ("provider_profile", "model_profile", "reasoning_effort"):
            require_bounded_text(
                getattr(self, field),
                f"provider_execution_spec.{field}",
                maximum=256,
            )
        try:
            object.__setattr__(self, "sandbox_policy", SandboxPolicy(self.sandbox_policy))
            object.__setattr__(self, "network_policy", NetworkPolicy(self.network_policy))
        except ValueError as exc:
            raise ContractError(
                "invalid_provider_execution_spec",
                "Provider execution sandbox or network policy is invalid.",
            ) from exc
        if type(self.resource_request) is not ResourceRequest:
            raise ContractError(
                "invalid_provider_execution_spec",
                "Provider execution resources are invalid.",
            )
        if type(self.cancellation_policy) is not CancellationPolicy:
            raise ContractError(
                "invalid_provider_execution_spec",
                "Provider execution cancellation policy is invalid.",
            )
        if type(self.execution_policy_requirements) is not ExecutionPolicyRequirements:
            raise ContractError(
                "invalid_provider_execution_spec",
                "Provider execution policy minima are invalid.",
            )
        tools = tuple(self.allowed_tools)
        allowlist = tuple(self.network_allowlist)
        if (
            len(tools) != len(set(tools))
            or len(allowlist) != len(set(allowlist))
        ):
            raise ContractError(
                "invalid_provider_execution_spec",
                "Provider execution policy values must be unique.",
            )
        for index, value in enumerate(tools):
            require_bounded_text(value, f"provider_execution_spec.allowed_tools[{index}]")
        for index, value in enumerate(allowlist):
            require_bounded_text(
                value,
                f"provider_execution_spec.network_allowlist[{index}]",
            )
        if self.network_policy is NetworkPolicy.DENIED and allowlist:
            raise ContractError(
                "invalid_provider_execution_spec",
                "Denied provider network policy requires an empty allowlist.",
            )
        if self.network_policy is NetworkPolicy.ALLOWLISTED and not allowlist:
            raise ContractError(
                "invalid_provider_execution_spec",
                "Allowlisted provider network policy requires exact destinations.",
            )
        require_digest(
            self.execution_policy_sha256,
            "provider_execution_spec.execution_policy_sha256",
        )
        require_digest(
            self.provider_input_capability_sha256,
            "provider_execution_spec.provider_input_capability_sha256",
        )
        require_digest(self.prompt_digest, "provider_execution_spec.prompt_digest")
        if (
            isinstance(self.prompt_byte_length, bool)
            or not isinstance(self.prompt_byte_length, int)
            or self.prompt_byte_length < 0
        ):
            raise ContractError(
                "invalid_provider_execution_spec",
                "Provider prompt byte length must be a nonnegative integer.",
            )
        require_digest(
            self.prompt_input_assessment_sha256,
            "provider_execution_spec.prompt_input_assessment_sha256",
        )
        object.__setattr__(self, "allowed_tools", tools)
        object.__setattr__(self, "network_allowlist", allowlist)
        object.__setattr__(
            self,
            "working_directory",
            require_absolute_path(
                self.working_directory,
                "provider_execution_spec.working_directory",
            ),
        )
        object.__setattr__(
            self,
            "output_directory",
            require_lexical_absolute_path(
                self.output_directory,
                "provider_execution_spec.output_directory",
            ),
        )
        root = require_lexical_absolute_path(
            self.input_staging_root,
            "provider_execution_spec.input_staging_root",
        )
        staged = require_sorted_staged_attachments(self.staged_attachments)
        if any(
            item.staged_path != staged_attachment_path(root, item.logical_name)
            for item in staged
        ):
            raise ContractError(
                "attachment_staging_layout_mismatch",
                "Provider execution staging paths do not match their exact root.",
            )
        object.__setattr__(self, "input_staging_root", root)
        object.__setattr__(self, "staged_attachments", staged)

    def as_dict(self) -> dict[str, Any]:
        return {
            "binding_digest": self.binding_digest,
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "model_profile": self.model_profile,
            "reasoning_effort": self.reasoning_effort,
            "sandbox_policy": self.sandbox_policy.value,
            "resource_request": self.resource_request.as_dict(),
            "allowed_tools": list(self.allowed_tools),
            "network_policy": self.network_policy.value,
            "network_allowlist": list(self.network_allowlist),
            "cancellation_policy": self.cancellation_policy.as_dict(),
            "execution_policy_requirements": (
                self.execution_policy_requirements.as_dict()
            ),
            "execution_policy_sha256": self.execution_policy_sha256,
            "provider_input_capability_sha256": (
                self.provider_input_capability_sha256
            ),
            "working_directory": self.working_directory,
            "prompt_digest": self.prompt_digest,
            "prompt_byte_length": self.prompt_byte_length,
            "prompt_input_assessment_sha256": (
                self.prompt_input_assessment_sha256
            ),
            "output_directory": self.output_directory,
            "input_staging_root": self.input_staging_root,
            "staged_attachments": [item.as_dict() for item in self.staged_attachments],
        }

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_provider_execution_spec.v3",
                    **self.as_dict(),
                }
            )
        )


@dataclass(frozen=True)
class AttemptIntent:
    """Exact semantic and operational binding supplied by the coordinator."""

    intent_id: str
    intent_digest: str
    project_id: str
    project_digest: str
    mission_id: str
    mission_digest: str
    branch_id: str | None
    branch_digest: str | None
    strategy_id: str | None
    strategy_digest: str | None
    session_id: str
    session_digest: str
    context_id: str
    context_digest: str
    semantic_work_unit_id: str
    semantic_work_unit_digest: str
    configuration_id: str
    configuration_digest: str
    coordination_id: str
    coordination_digest: str
    authorization_id: str
    authorization_digest: str
    source_commit: str
    source_digest: str
    provider_id: str
    provider_profile: str
    model_profile: str
    reasoning_effort: str
    sandbox_policy: SandboxPolicy
    resource_request: ResourceRequest
    allowed_tools: tuple[str, ...]
    network_policy: NetworkPolicy
    network_allowlist: tuple[str, ...]
    cancellation_policy: CancellationPolicy
    execution_policy_requirements: ExecutionPolicyRequirements
    execution_policy_sha256: str
    context_composition_policy_sha256: str
    provider_input_capability_sha256: str
    source_attachments: tuple[SourceAttachment, ...]
    working_directory: str
    prompt_path: str
    prompt_digest: str
    output_root: str

    def __post_init__(self) -> None:
        for field in (
            "intent_id",
            "project_id",
            "mission_id",
            "session_id",
            "context_id",
            "semantic_work_unit_id",
            "configuration_id",
            "coordination_id",
            "authorization_id",
            "provider_id",
        ):
            require_id(getattr(self, field), field)
        for field in ("provider_profile", "model_profile", "reasoning_effort"):
            value = getattr(self, field)
            if (
                not isinstance(value, str)
                or not value
                or len(value) > 256
                or any(ch in value for ch in "\x00\r\n")
            ):
                raise ContractError(
                    "invalid_execution_profile",
                    f"{field} must be an exact nonempty profile identifier.",
                )
        for field in (
            "intent_digest",
            "project_digest",
            "mission_digest",
            "session_digest",
            "context_digest",
            "semantic_work_unit_digest",
            "configuration_digest",
            "coordination_digest",
            "authorization_digest",
            "source_digest",
            "prompt_digest",
            "execution_policy_sha256",
            "context_composition_policy_sha256",
            "provider_input_capability_sha256",
        ):
            require_digest(getattr(self, field), field)
        ownership = (
            self.branch_id,
            self.branch_digest,
            self.strategy_id,
            self.strategy_digest,
        )
        if any(value is None for value in ownership) and not all(
            value is None for value in ownership
        ):
            raise ContractError(
                "invalid_attempt_ownership",
                "branch and strategy identity/digest pairs must be wholly present or wholly absent.",
            )
        if self.branch_id is not None:
            require_id(self.branch_id, "branch_id")
            require_digest(self.branch_digest, "branch_digest")
            require_id(self.strategy_id, "strategy_id")
            require_digest(self.strategy_digest, "strategy_digest")
        require_commit(self.source_commit)
        try:
            object.__setattr__(self, "sandbox_policy", SandboxPolicy(self.sandbox_policy))
            object.__setattr__(self, "network_policy", NetworkPolicy(self.network_policy))
        except ValueError as exc:
            raise ContractError(
                "invalid_execution_policy",
                "sandbox_policy or network_policy is invalid.",
            ) from exc
        if not isinstance(self.resource_request, ResourceRequest):
            raise ContractError(
                "invalid_resource_request",
                "resource_request must be a validated ResourceRequest.",
            )
        if not isinstance(self.cancellation_policy, CancellationPolicy):
            raise ContractError(
                "invalid_cancellation_policy",
                "cancellation_policy must be a validated CancellationPolicy.",
            )
        if not isinstance(self.execution_policy_requirements, ExecutionPolicyRequirements):
            raise ContractError(
                "invalid_execution_policy_requirements",
                "execution_policy_requirements must be validated.",
            )
        if not isinstance(self.allowed_tools, (tuple, list)) or isinstance(
            self.allowed_tools, (str, bytes)
        ):
            raise ContractError(
                "invalid_allowed_tools",
                "allowed_tools must be an exact sequence of bounded strings.",
            )
        if not isinstance(self.network_allowlist, (tuple, list)) or isinstance(
            self.network_allowlist, (str, bytes)
        ):
            raise ContractError(
                "invalid_network_allowlist",
                "network_allowlist must be an exact sequence of bounded strings.",
            )
        tools = tuple(self.allowed_tools)
        allowlist = tuple(self.network_allowlist)
        if len(set(tools)) != len(tools) or len(set(allowlist)) != len(allowlist):
            raise ContractError(
                "duplicate_execution_policy_value",
                "allowed_tools and network_allowlist must contain unique values.",
            )
        for index, value in enumerate(tools):
            require_bounded_text(value, f"allowed_tools[{index}]")
        for index, value in enumerate(allowlist):
            require_bounded_text(value, f"network_allowlist[{index}]")
        if self.network_policy is NetworkPolicy.DENIED and allowlist:
            raise ContractError(
                "invalid_network_policy",
                "Denied network policy requires an empty allowlist.",
            )
        if self.network_policy is NetworkPolicy.ALLOWLISTED and not allowlist:
            raise ContractError(
                "invalid_network_policy",
                "Allowlisted network policy requires an exact nonempty allowlist.",
            )
        object.__setattr__(self, "allowed_tools", tools)
        object.__setattr__(self, "network_allowlist", allowlist)
        object.__setattr__(
            self,
            "source_attachments",
            require_sorted_source_attachments(self.source_attachments),
        )
        object.__setattr__(
            self,
            "working_directory",
            require_absolute_path(self.working_directory, "working_directory"),
        )
        object.__setattr__(
            self,
            "prompt_path",
            require_absolute_path(self.prompt_path, "prompt_path"),
        )
        object.__setattr__(
            self,
            "output_root",
            require_absolute_path(self.output_root, "output_root"),
        )

    def binding_payload(self) -> dict[str, Any]:
        return {
            "schema": self.binding_schema,
            **{
                key: (
                    value.value
                    if isinstance(value, Enum)
                    else value.as_dict()
                    if isinstance(
                        value,
                        (
                            ResourceRequest,
                            CancellationPolicy,
                            ExecutionPolicyRequirements,
                        ),
                    )
                    else [
                        item.as_dict() if isinstance(item, SourceAttachment) else item
                        for item in value
                    ]
                    if isinstance(value, tuple)
                    else value
                )
                for key, value in self.__dict__.items()
            },
        }

    @property
    def binding_schema(self) -> str:
        return "wc.research_attempt_intent_binding.v5"

    @property
    def binding_digest(self) -> str:
        return sha256_bytes(canonical_json_bytes(self.binding_payload()))


@dataclass(frozen=True)
class ExecutionFence:
    fence_id: str
    provider_id: str
    coordination_id: str
    coordination_digest: str
    authorization_id: str
    authorization_digest: str
    source_commit: str
    source_digest: str

    def __post_init__(self) -> None:
        for field in (
            "fence_id",
            "provider_id",
            "coordination_id",
            "authorization_id",
        ):
            require_id(getattr(self, field), field)
        for field in (
            "coordination_digest",
            "authorization_digest",
            "source_digest",
        ):
            require_digest(getattr(self, field), field)
        require_commit(self.source_commit)

    @property
    def binding_digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {"schema": "wc.research_attempt_provider_fence.v2", **self.__dict__}
            )
        )

    def matches(self, intent: AttemptIntent) -> bool:
        return all(
            (
                self.provider_id == intent.provider_id,
                self.coordination_id == intent.coordination_id,
                self.coordination_digest == intent.coordination_digest,
                self.authorization_id == intent.authorization_id,
                self.authorization_digest == intent.authorization_digest,
                self.source_commit == intent.source_commit,
                self.source_digest == intent.source_digest,
            )
        )


@dataclass(frozen=True)
class OutputArtifact:
    name: str
    path: str
    sha256: str
    size_bytes: int
    media_type: str
    encoding: str | None

    def __post_init__(self) -> None:
        require_safe_code(self.name, "artifact.name")
        object.__setattr__(
            self,
            "path",
            require_lexical_absolute_path(self.path, "artifact.path"),
        )
        require_digest(self.sha256, "artifact.sha256")
        if (
            isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or self.size_bytes < 0
        ):
            raise ContractError("invalid_artifact_size", "artifact.size_bytes is invalid.")
        if (
            not isinstance(self.media_type, str)
            or self.media_type == "*/*"
            or _MEDIA_TYPE_RE.fullmatch(self.media_type) is None
        ):
            raise ContractError(
                "invalid_artifact_media_type",
                "artifact.media_type must be one exact media type.",
            )
        if self.encoding is not None:
            require_bounded_text(
                self.encoding,
                "artifact.encoding",
                maximum=128,
            )

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
            "encoding": self.encoding,
        }


@dataclass(frozen=True)
class ProviderObservation:
    provider_id: str
    provider_ref: str
    state: ProviderState
    detail_code: str
    exit_code: int | None = None
    artifacts: tuple[OutputArtifact, ...] = ()

    def __post_init__(self) -> None:
        require_id(self.provider_id, "provider_id")
        require_id(self.provider_ref, "provider_ref")
        require_safe_code(self.detail_code, "detail_code")
        if self.exit_code is not None and (
            isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int)
        ):
            raise ContractError("invalid_exit_code", "exit_code must be an integer.")
        object.__setattr__(self, "artifacts", tuple(self.artifacts))


@dataclass(frozen=True)
class AttemptRecord:
    attempt_id: str
    chain_id: str
    attempt_sequence: int
    previous_attempt_id: str | None
    fence_id: str
    intent: AttemptIntent
    input_staging_root: str
    staged_attachments: tuple[StagedInputAttachment, ...]
    state: AttemptState
    provider_ref: str | None
    created_at: str
    last_event_at: str

    def __post_init__(self) -> None:
        require_id(self.attempt_id, "attempt_id")
        root = require_lexical_absolute_path(
            self.input_staging_root,
            "input_staging_root",
        )
        if Path(root).name != self.attempt_id:
            raise ContractError(
                "attachment_staging_layout_mismatch",
                "The input staging root is not the deterministic Attempt path.",
            )
        object.__setattr__(self, "input_staging_root", root)
        staged = require_sorted_staged_attachments(self.staged_attachments)
        if len(staged) != len(self.intent.source_attachments):
            raise ContractError(
                "attachment_staging_layout_mismatch",
                "The staged and source attachment inventories have different lengths.",
            )
        for source, delivered in zip(self.intent.source_attachments, staged, strict=True):
            if (
                delivered.logical_name != source.logical_name
                or delivered.sha256 != source.sha256
                or delivered.byte_length != source.byte_length
                or delivered.media_type != source.media_type
                or delivered.encoding != source.encoding
                or delivered.staged_path
                != staged_attachment_path(root, source.logical_name)
            ):
                raise ContractError(
                    "attachment_staging_layout_mismatch",
                    "The staged attachment layout does not match its exact source inventory.",
                )
        object.__setattr__(self, "staged_attachments", staged)


def _staged_attempt_inventory_digest(record: AttemptRecord) -> str:
    """Bind the exact provider-visible staging layout without source paths."""

    if type(record) is not AttemptRecord:
        raise TypeError("Prepared receipt inventory requires the exact AttemptRecord type")
    return sha256_bytes(
        canonical_json_bytes(
            {
                "schema": "wc.research_attempt_staged_inventory.v1",
                "input_staging_root": record.input_staging_root,
                "staged_attachments": [
                    attachment.as_dict() for attachment in record.staged_attachments
                ],
            }
        )
    )


def _attempt_record_history_digest(
    record: AttemptRecord,
    events: Sequence[AttemptEvent],
) -> str:
    """Digest the complete durable AttemptRecord and ordered event projection."""

    if type(record) is not AttemptRecord:
        raise TypeError("Attempt history binding requires the exact AttemptRecord type")
    event_tuple = tuple(events)
    if not event_tuple or any(type(event) is not AttemptEvent for event in event_tuple):
        raise TypeError("Attempt history binding requires exact AttemptEvent values")
    return sha256_bytes(
        canonical_json_bytes(
            {
                "schema": "wc.research_attempt_record_projection.v1",
                "attempt_id": record.attempt_id,
                "chain_id": record.chain_id,
                "attempt_sequence": record.attempt_sequence,
                "previous_attempt_id": record.previous_attempt_id,
                "fence_id": record.fence_id,
                "intent_id": record.intent.intent_id,
                "intent_digest": record.intent.intent_digest,
                "intent_binding_schema": record.intent.binding_schema,
                "intent_binding_digest": record.intent.binding_digest,
                "input_staging_root": record.input_staging_root,
                "staged_inventory_sha256": _staged_attempt_inventory_digest(record),
                "state": record.state.value,
                "provider_ref": record.provider_ref,
                "created_at": record.created_at,
                "last_event_at": record.last_event_at,
                "journal_events": [
                    {
                        "sequence": event.sequence,
                        "attempt_id": event.attempt_id,
                        "operation_key": event.operation_key,
                        "event_type": event.event_type,
                        "state": event.state.value,
                        "recorded_at": event.recorded_at,
                        "provider_ref": event.provider_ref,
                        "provider_state": (
                            event.provider_state.value
                            if event.provider_state is not None
                            else None
                        ),
                        "detail_code": event.detail_code,
                        "evidence_only": event.evidence_only,
                        "exit_code": event.exit_code,
                        "artifacts": [artifact.as_dict() for artifact in event.artifacts],
                    }
                    for event in event_tuple
                ],
            }
        )
    )


@dataclass(frozen=True)
class PreparedAttemptReceipt:
    """Process-sealed observation of one exact durable PREPARED Attempt.

    The receipt conveys provenance only. It carries no dispatch, retry,
    settlement, Admission, or mathematical authority.
    """

    attempt_id: str
    chain_id: str
    attempt_sequence: int
    previous_attempt_id: str | None
    fence_id: str
    intent_id: str
    intent_digest: str
    intent_binding_digest: str
    provider_id: str
    provider_profile: str
    model_profile: str
    reasoning_effort: str
    journal_record_sha256: str
    staged_inventory_sha256: str
    journal_schema_version: int
    attempt_state: AttemptState
    _issuer_token: object | None = dataclass_field(
        default=None,
        repr=False,
        compare=False,
    )
    _issuer_seal: str = dataclass_field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        for field in (
            "attempt_id",
            "chain_id",
            "fence_id",
            "intent_id",
            "provider_id",
        ):
            require_id(getattr(self, field), f"prepared_attempt_receipt.{field}")
        for field in ("provider_profile", "model_profile", "reasoning_effort"):
            require_bounded_text(
                getattr(self, field),
                f"prepared_attempt_receipt.{field}",
                maximum=256,
            )
        if self.previous_attempt_id is not None:
            require_id(
                self.previous_attempt_id,
                "prepared_attempt_receipt.previous_attempt_id",
            )
        if (
            isinstance(self.attempt_sequence, bool)
            or not isinstance(self.attempt_sequence, int)
            or self.attempt_sequence < 1
        ):
            raise ContractError(
                "invalid_prepared_attempt_receipt",
                "attempt_sequence must be a positive integer.",
            )
        for field in (
            "intent_digest",
            "intent_binding_digest",
            "journal_record_sha256",
            "staged_inventory_sha256",
        ):
            require_digest(
                getattr(self, field),
                f"prepared_attempt_receipt.{field}",
            )
        if (
            type(self.journal_schema_version) is not int
            or self.journal_schema_version != 6
        ):
            raise ContractError(
                "invalid_prepared_attempt_receipt",
                "PreparedAttemptReceipt v2 binds exactly Workstation journal v6.",
            )
        try:
            state = AttemptState(self.attempt_state)
        except ValueError as exc:
            raise ContractError(
                "invalid_prepared_attempt_receipt",
                "attempt_state must be the closed PREPARED state.",
            ) from exc
        if state is not AttemptState.PREPARED:
            raise ContractError(
                "invalid_prepared_attempt_receipt",
                "PreparedAttemptReceipt can bind only the PREPARED state.",
            )
        object.__setattr__(self, "attempt_state", state)

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "chain_id": self.chain_id,
            "attempt_sequence": self.attempt_sequence,
            "previous_attempt_id": self.previous_attempt_id,
            "fence_id": self.fence_id,
            "intent_id": self.intent_id,
            "intent_digest": self.intent_digest,
            "intent_binding_digest": self.intent_binding_digest,
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "model_profile": self.model_profile,
            "reasoning_effort": self.reasoning_effort,
            "journal_record_sha256": self.journal_record_sha256,
            "staged_inventory_sha256": self.staged_inventory_sha256,
            "journal_schema_version": self.journal_schema_version,
            "attempt_state": self.attempt_state.value,
        }

    def verify_issued(self) -> None:
        """Reject structural, altered, or foreign-process receipt values."""

        if (
            type(self) is not PreparedAttemptReceipt
            or self._issuer_token is not _PREPARED_ATTEMPT_RECEIPT_ISSUER_TOKEN
            or not isinstance(self._issuer_seal, str)
            or not hmac.compare_digest(
                self._issuer_seal,
                _prepared_attempt_receipt_issuer_seal(self),
            )
        ):
            raise ContractError(
                "prepared_attempt_receipt_not_issued",
                "The prepared Attempt receipt lacks exact Workstation issuer authority.",
            )

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_prepared_receipt.v2",
                    **self.as_dict(),
                }
            )
        )


def _prepared_attempt_receipt_issuer_seal(
    receipt: PreparedAttemptReceipt,
) -> str:
    return hmac.new(
        _PREPARED_ATTEMPT_RECEIPT_ISSUER_SECRET,
        receipt.digest.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _issue_prepared_attempt_receipt(
    receipt: PreparedAttemptReceipt,
) -> PreparedAttemptReceipt:
    """Attach Workstation's process-local seal after adapter validation."""

    if type(receipt) is not PreparedAttemptReceipt:
        raise TypeError("Prepared receipt issuance requires the exact contract type")
    issued = replace(
        receipt,
        _issuer_token=_PREPARED_ATTEMPT_RECEIPT_ISSUER_TOKEN,
        _issuer_seal=_prepared_attempt_receipt_issuer_seal(receipt),
    )
    issued.verify_issued()
    return issued


@dataclass(frozen=True)
class AttemptEvent:
    sequence: int
    attempt_id: str
    operation_key: str
    event_type: str
    state: AttemptState
    recorded_at: str
    provider_ref: str | None
    provider_state: ProviderState | None
    detail_code: str
    evidence_only: bool
    exit_code: int | None
    artifacts: tuple[OutputArtifact, ...]


def _attempt_event_projection(event: AttemptEvent) -> dict[str, Any]:
    if type(event) is not AttemptEvent:
        raise TypeError("Attempt event projection requires the exact AttemptEvent type")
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


def _attempt_event_digest(event: AttemptEvent) -> str:
    return sha256_bytes(
        canonical_json_bytes(
            {
                "schema": "wc.research_attempt_event_projection.v1",
                **_attempt_event_projection(event),
            }
        )
    )


def _attempt_event_history_digest(events: Sequence[AttemptEvent]) -> str:
    event_tuple = tuple(events)
    if not event_tuple or any(type(event) is not AttemptEvent for event in event_tuple):
        raise TypeError("Attempt history requires exact nonempty AttemptEvent values")
    return sha256_bytes(
        canonical_json_bytes(
            {
                "schema": "wc.research_attempt_event_history.v1",
                "events": [_attempt_event_projection(event) for event in event_tuple],
            }
        )
    )


@dataclass(frozen=True)
class AttemptTerminationObservation:
    """Process-sealed fact about one exact terminal Workstation journal head.

    This observation conveys no retry, closeout, dispatch, settlement,
    Admission, or mathematical authority.
    """

    attempt_id: str
    chain_id: str
    attempt_sequence: int
    previous_attempt_id: str | None
    fence_id: str
    intent_id: str
    intent_digest: str
    intent_binding_digest: str
    provider_id: str
    provider_profile: str
    model_profile: str
    reasoning_effort: str
    journal_record_sha256: str
    event_history_sha256: str
    journal_schema_version: int
    attempt_state: AttemptState
    termination_class: AttemptTerminationClass
    provider_effect_certainty: ProviderEffectCertainty
    cancellation_requested: bool
    termination_event_sequence: int
    termination_event_sha256: str
    primary_observation_sequence: int | None
    primary_observation_sha256: str | None
    primary_provider_state: ProviderState | None
    late_observation_sequence: int | None
    late_observation_sha256: str | None
    late_provider_state: ProviderState | None
    _issuer_token: object | None = dataclass_field(
        default=None,
        repr=False,
        compare=False,
    )
    _issuer_seal: str = dataclass_field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        for field in (
            "attempt_id",
            "chain_id",
            "fence_id",
            "intent_id",
            "provider_id",
        ):
            require_id(getattr(self, field), f"attempt_termination_observation.{field}")
        for field in ("provider_profile", "model_profile", "reasoning_effort"):
            require_bounded_text(
                getattr(self, field),
                f"attempt_termination_observation.{field}",
                maximum=256,
            )
        if self.previous_attempt_id is not None:
            require_id(
                self.previous_attempt_id,
                "attempt_termination_observation.previous_attempt_id",
            )
        if (
            isinstance(self.attempt_sequence, bool)
            or not isinstance(self.attempt_sequence, int)
            or self.attempt_sequence < 1
        ):
            raise ContractError(
                "invalid_attempt_termination_observation",
                "attempt_sequence must be a positive integer.",
            )
        if (self.attempt_sequence == 1) is not (self.previous_attempt_id is None):
            raise ContractError(
                "invalid_attempt_termination_observation",
                "Attempt sequence and predecessor identity are inconsistent.",
            )
        for field in (
            "intent_digest",
            "intent_binding_digest",
            "journal_record_sha256",
            "event_history_sha256",
            "termination_event_sha256",
        ):
            require_digest(
                getattr(self, field),
                f"attempt_termination_observation.{field}",
            )
        if (
            type(self.journal_schema_version) is not int
            or self.journal_schema_version != 6
        ):
            raise ContractError(
                "invalid_attempt_termination_observation",
                "AttemptTerminationObservation v2 binds exactly Workstation journal v6.",
            )
        try:
            state = AttemptState(self.attempt_state)
            termination_class = AttemptTerminationClass(self.termination_class)
            effect = ProviderEffectCertainty(self.provider_effect_certainty)
        except ValueError as exc:
            raise ContractError(
                "invalid_attempt_termination_observation",
                "Attempt termination state, class, or effect certainty is invalid.",
            ) from exc
        if state not in TERMINAL_STATES:
            raise ContractError(
                "invalid_attempt_termination_observation",
                "Attempt termination observation requires a terminal journal state.",
            )
        if type(self.cancellation_requested) is not bool:
            raise ContractError(
                "invalid_attempt_termination_observation",
                "cancellation_requested must be boolean.",
            )
        if (
            isinstance(self.termination_event_sequence, bool)
            or not isinstance(self.termination_event_sequence, int)
            or self.termination_event_sequence < 1
        ):
            raise ContractError(
                "invalid_attempt_termination_observation",
                "termination_event_sequence must be positive.",
            )
        primary = self._validated_observation_binding(
            "primary",
            self.primary_observation_sequence,
            self.primary_observation_sha256,
            self.primary_provider_state,
        )
        late = self._validated_observation_binding(
            "late",
            self.late_observation_sequence,
            self.late_observation_sha256,
            self.late_provider_state,
        )
        exact = {
            AttemptTerminationClass.PROVIDER_SUCCEEDED: (
                AttemptState.SUCCEEDED,
                ProviderEffectCertainty.KNOWN,
                ProviderState.SUCCEEDED,
            ),
            AttemptTerminationClass.PROVIDER_FAILED: (
                AttemptState.FAILED,
                ProviderEffectCertainty.KNOWN,
                ProviderState.FAILED,
            ),
            AttemptTerminationClass.PROVIDER_CANCELLED: (
                AttemptState.CANCELLED,
                ProviderEffectCertainty.KNOWN,
                ProviderState.CANCELLED,
            ),
        }
        if termination_class in exact:
            expected_state, expected_effect, expected_provider_state = exact[
                termination_class
            ]
            if (
                state is not expected_state
                or effect is not expected_effect
                or primary is not expected_provider_state
            ):
                raise ContractError(
                    "invalid_attempt_termination_observation",
                    "Known provider termination does not match its exact state and effect.",
                )
        elif termination_class is AttemptTerminationClass.CANCELLED_BEFORE_EFFECT:
            if (
                state is not AttemptState.CANCELLED
                or effect is not ProviderEffectCertainty.NONE
                or primary is not None
            ):
                raise ContractError(
                    "invalid_attempt_termination_observation",
                    "Pre-effect cancellation has inconsistent lifecycle facts.",
                )
        elif termination_class is AttemptTerminationClass.PROVIDER_REJECTED_BEFORE_EFFECT:
            if (
                state is not AttemptState.FAILED
                or effect is not ProviderEffectCertainty.NONE
                or primary is not None
            ):
                raise ContractError(
                    "invalid_attempt_termination_observation",
                    "Provider rejection must remain a pre-effect failed fact.",
                )
        elif termination_class is AttemptTerminationClass.FENCED_BEFORE_EFFECT:
            if (
                state is not AttemptState.FENCED
                or effect is not ProviderEffectCertainty.NONE
                or primary is not None
            ):
                raise ContractError(
                    "invalid_attempt_termination_observation",
                    "Pre-effect fencing has inconsistent lifecycle facts.",
                )
        elif termination_class is AttemptTerminationClass.FENCED_AFTER_EFFECT:
            if (
                state is not AttemptState.FENCED
                or effect is not ProviderEffectCertainty.KNOWN
                or primary is None
            ):
                raise ContractError(
                    "invalid_attempt_termination_observation",
                    "Post-effect fencing requires one known provider observation.",
                )
        elif termination_class is AttemptTerminationClass.UNKNOWN_EFFECT:
            if (
                state is not AttemptState.UNKNOWN
                or effect is not ProviderEffectCertainty.UNKNOWN
                or primary is not None
            ):
                raise ContractError(
                    "invalid_attempt_termination_observation",
                    "UNKNOWN must remain effect-unknown without a primary resolution.",
                )
        else:  # pragma: no cover - the enum conversion above is exhaustive
            raise ContractError(
                "invalid_attempt_termination_observation",
                "Attempt termination class is unsupported.",
            )
        if primary is not None and (
            self.primary_observation_sequence != self.termination_event_sequence
            or self.primary_observation_sha256 != self.termination_event_sha256
        ):
            raise ContractError(
                "invalid_attempt_termination_observation",
                "The primary provider observation must be the exact termination event.",
            )
        if late is not None:
            assert self.late_observation_sequence is not None
            if self.late_observation_sequence <= self.termination_event_sequence:
                raise ContractError(
                    "invalid_attempt_termination_observation",
                    "A late observation must follow the primary termination event.",
                )
        object.__setattr__(self, "primary_provider_state", primary)
        object.__setattr__(self, "late_provider_state", late)
        object.__setattr__(self, "attempt_state", state)
        object.__setattr__(self, "termination_class", termination_class)
        object.__setattr__(self, "provider_effect_certainty", effect)

    @staticmethod
    def _validated_observation_binding(
        role: str,
        sequence: int | None,
        digest: str | None,
        state: ProviderState | None,
    ) -> ProviderState | None:
        present = (sequence is not None, digest is not None, state is not None)
        if len(set(present)) != 1:
            raise ContractError(
                "invalid_attempt_termination_observation",
                f"{role} observation fields must be wholly present or absent.",
            )
        if sequence is None:
            return None
        if (
            isinstance(sequence, bool)
            or not isinstance(sequence, int)
            or sequence < 1
        ):
            raise ContractError(
                "invalid_attempt_termination_observation",
                f"{role} observation sequence must be positive.",
            )
        assert digest is not None and state is not None
        require_digest(digest, f"attempt_termination_observation.{role}_observation_sha256")
        try:
            provider_state = ProviderState(state)
        except ValueError as exc:
            raise ContractError(
                "invalid_attempt_termination_observation",
                f"{role} provider state is invalid.",
            ) from exc
        if provider_state not in {
            ProviderState.SUCCEEDED,
            ProviderState.FAILED,
            ProviderState.CANCELLED,
        }:
            raise ContractError(
                "invalid_attempt_termination_observation",
                f"{role} observation must identify a terminal provider state.",
            )
        return provider_state

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "chain_id": self.chain_id,
            "attempt_sequence": self.attempt_sequence,
            "previous_attempt_id": self.previous_attempt_id,
            "fence_id": self.fence_id,
            "intent_id": self.intent_id,
            "intent_digest": self.intent_digest,
            "intent_binding_digest": self.intent_binding_digest,
            "provider_id": self.provider_id,
            "provider_profile": self.provider_profile,
            "model_profile": self.model_profile,
            "reasoning_effort": self.reasoning_effort,
            "journal_record_sha256": self.journal_record_sha256,
            "event_history_sha256": self.event_history_sha256,
            "journal_schema_version": self.journal_schema_version,
            "attempt_state": self.attempt_state.value,
            "termination_class": self.termination_class.value,
            "provider_effect_certainty": self.provider_effect_certainty.value,
            "cancellation_requested": self.cancellation_requested,
            "termination_event_sequence": self.termination_event_sequence,
            "termination_event_sha256": self.termination_event_sha256,
            "primary_observation_sequence": self.primary_observation_sequence,
            "primary_observation_sha256": self.primary_observation_sha256,
            "primary_provider_state": (
                self.primary_provider_state.value
                if self.primary_provider_state is not None
                else None
            ),
            "late_observation_sequence": self.late_observation_sequence,
            "late_observation_sha256": self.late_observation_sha256,
            "late_provider_state": (
                self.late_provider_state.value
                if self.late_provider_state is not None
                else None
            ),
        }

    def verify_issued(self) -> None:
        """Reject structural, altered, or foreign-process observation values."""

        if (
            type(self) is not AttemptTerminationObservation
            or self._issuer_token is not _ATTEMPT_TERMINATION_OBSERVATION_ISSUER_TOKEN
            or not isinstance(self._issuer_seal, str)
            or not hmac.compare_digest(
                self._issuer_seal,
                _attempt_termination_observation_issuer_seal(self),
            )
        ):
            raise ContractError(
                "attempt_termination_observation_not_issued",
                "The Attempt termination observation lacks exact Workstation issuer authority.",
            )

    @property
    def digest(self) -> str:
        return sha256_bytes(
            canonical_json_bytes(
                {
                    "schema": "wc.research_attempt_termination_observation.v2",
                    **self.as_dict(),
                }
            )
        )


def _attempt_termination_observation_issuer_seal(
    observation: AttemptTerminationObservation,
) -> str:
    return hmac.new(
        _ATTEMPT_TERMINATION_OBSERVATION_ISSUER_SECRET,
        observation.digest.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _issue_attempt_termination_observation(
    observation: AttemptTerminationObservation,
) -> AttemptTerminationObservation:
    """Attach Workstation's process-local seal after adapter validation."""

    if type(observation) is not AttemptTerminationObservation:
        raise TypeError(
            "Attempt termination issuance requires the exact contract type"
        )
    issued = replace(
        observation,
        _issuer_token=_ATTEMPT_TERMINATION_OBSERVATION_ISSUER_TOKEN,
        _issuer_seal=_attempt_termination_observation_issuer_seal(observation),
    )
    issued.verify_issued()
    return issued


def artifacts_json(artifacts: Sequence[OutputArtifact]) -> str:
    return canonical_json_bytes(
        {"schema": "wc.research_attempt_artifacts.v1", "artifacts": [a.as_dict() for a in artifacts]}
    ).decode("utf-8").strip()


def parse_artifacts_json(value: str) -> tuple[OutputArtifact, ...]:
    parsed = json.loads(value)
    if parsed.get("schema") != "wc.research_attempt_artifacts.v1":
        raise ContractError("invalid_artifact_manifest", "Artifact manifest schema is invalid.")
    raw = parsed.get("artifacts")
    if not isinstance(raw, list):
        raise ContractError("invalid_artifact_manifest", "Artifact manifest is invalid.")
    return tuple(OutputArtifact(**item) for item in raw)
