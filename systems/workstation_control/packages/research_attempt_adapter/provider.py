"""Provider protocol; provider implementations own external process effects."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from .errors import ContractError
from .models import (
    ProviderExecutionSpec,
    ProviderInputCapability,
    PromptInputAssessment,
    ProviderObservation,
    ResourceEnforcementReport,
    StagedInputAttachment,
    require_digest,
    require_id,
    require_lexical_absolute_path,
    require_sorted_staged_attachments,
    sha256_bytes,
    staged_attachment_path,
)


def _validated_staged_delivery(
    input_staging_root: str,
    staged_attachments: tuple[StagedInputAttachment, ...],
) -> tuple[str, tuple[StagedInputAttachment, ...]]:
    root = require_lexical_absolute_path(
        input_staging_root,
        "input_staging_root",
    )
    staged = require_sorted_staged_attachments(staged_attachments)
    if any(
        item.staged_path != staged_attachment_path(root, item.logical_name)
        for item in staged
    ):
        raise ContractError(
            "attachment_staging_layout_mismatch",
            "Provider delivery paths do not match the exact staging root.",
        )
    return root, staged


@dataclass(frozen=True)
class LaunchRequest:
    attempt_id: str
    chain_id: str
    attempt_sequence: int
    fence_id: str
    execution_spec: ProviderExecutionSpec
    prompt_bytes: bytes = field(repr=False)
    prompt_digest: str
    prompt_byte_length: int
    prompt_input_assessment: PromptInputAssessment

    def __post_init__(self) -> None:
        for value, field_name in (
            (self.attempt_id, "attempt_id"),
            (self.chain_id, "chain_id"),
            (self.fence_id, "fence_id"),
        ):
            require_id(value, field_name)
        if type(self.execution_spec) is not ProviderExecutionSpec:
            raise ContractError(
                "invalid_provider_execution_spec",
                "LaunchRequest requires one exact provider-safe execution spec.",
            )
        if type(self.prompt_bytes) is not bytes:
            raise ContractError(
                "invalid_prompt_bytes",
                "LaunchRequest requires immutable exact prompt bytes.",
            )
        require_digest(self.prompt_digest, "launch_request.prompt_digest")
        if (
            isinstance(self.prompt_byte_length, bool)
            or not isinstance(self.prompt_byte_length, int)
            or self.prompt_byte_length < 0
        ):
            raise ContractError(
                "invalid_prompt_byte_length",
                "LaunchRequest prompt_byte_length must be nonnegative.",
            )
        if (
            len(self.prompt_bytes) != self.prompt_byte_length
            or sha256_bytes(self.prompt_bytes) != self.prompt_digest
            or self.execution_spec.prompt_digest != self.prompt_digest
            or self.execution_spec.prompt_byte_length != self.prompt_byte_length
        ):
            raise ContractError(
                "prompt_payload_mismatch",
                "LaunchRequest prompt bytes do not match the provider-safe binding.",
            )
        assessment = self.prompt_input_assessment
        if type(assessment) is not PromptInputAssessment:
            raise ContractError(
                "invalid_prompt_input_assessment",
                "LaunchRequest requires one exact adapter-issued prompt assessment.",
            )
        assessment.verify_issued()
        if (
            assessment.provider_id != self.execution_spec.provider_id
            or assessment.provider_profile != self.execution_spec.provider_profile
            or assessment.model_profile != self.execution_spec.model_profile
            or assessment.reasoning_effort != self.execution_spec.reasoning_effort
            or assessment.provider_input_capability_sha256
            != self.execution_spec.provider_input_capability_sha256
            or assessment.prompt_digest != self.prompt_digest
            or assessment.prompt_byte_length != self.prompt_byte_length
            or assessment.digest
            != self.execution_spec.prompt_input_assessment_sha256
            or not assessment.fits
        ):
            raise ContractError(
                "prompt_assessment_mismatch",
                "LaunchRequest prompt assessment does not match the execution spec.",
            )
        if isinstance(self.attempt_sequence, bool) or self.attempt_sequence <= 0:
            raise ContractError(
                "invalid_launch_sequence",
                "LaunchRequest attempt_sequence must be positive.",
            )
        if (
            Path(self.execution_spec.output_directory).name != self.attempt_id
            or Path(self.execution_spec.input_staging_root).name != self.attempt_id
        ):
            raise ContractError(
                "provider_execution_path_mismatch",
                "Provider execution paths do not match the exact Attempt identity.",
            )


@dataclass(frozen=True)
class ProviderRequest:
    attempt_id: str
    provider_ref: str | None
    binding_digest: str
    provider_execution_spec_sha256: str
    prompt_digest: str
    prompt_byte_length: int
    prompt_input_assessment_sha256: str
    output_directory: str
    input_staging_root: str
    staged_attachments: tuple[StagedInputAttachment, ...]

    def __post_init__(self) -> None:
        require_id(self.attempt_id, "attempt_id")
        require_digest(self.binding_digest, "binding_digest")
        require_digest(
            self.provider_execution_spec_sha256,
            "provider_execution_spec_sha256",
        )
        require_digest(self.prompt_digest, "provider_request.prompt_digest")
        if (
            isinstance(self.prompt_byte_length, bool)
            or not isinstance(self.prompt_byte_length, int)
            or self.prompt_byte_length < 0
        ):
            raise ContractError(
                "invalid_prompt_byte_length",
                "ProviderRequest prompt_byte_length must be nonnegative.",
            )
        require_digest(
            self.prompt_input_assessment_sha256,
            "provider_request.prompt_input_assessment_sha256",
        )
        root, staged = _validated_staged_delivery(
            self.input_staging_root,
            self.staged_attachments,
        )
        output = require_lexical_absolute_path(
            self.output_directory,
            "output_directory",
        )
        object.__setattr__(self, "output_directory", output)
        object.__setattr__(self, "input_staging_root", root)
        object.__setattr__(self, "staged_attachments", staged)
        if (
            Path(output).name != self.attempt_id
            or Path(root).name != self.attempt_id
        ):
            raise ContractError(
                "provider_execution_path_mismatch",
                "Provider request paths do not match the exact Attempt identity.",
            )


@runtime_checkable
class AttemptProvider(Protocol):
    @property
    def provider_id(self) -> str:
        ...

    def enforcement_report(
        self,
        execution_spec: ProviderExecutionSpec,
    ) -> ResourceEnforcementReport:
        ...

    def input_capability(
        self,
        provider_profile: str,
        model_profile: str,
    ) -> ProviderInputCapability:
        ...

    def assess_prompt(
        self,
        provider_profile: str,
        model_profile: str,
        prompt_digest: str,
        prompt_bytes: bytes,
    ) -> PromptInputAssessment:
        ...

    def launch(self, request: LaunchRequest) -> ProviderObservation:
        ...

    def cancel(self, request: ProviderRequest) -> ProviderObservation:
        ...

    def reconcile(self, request: ProviderRequest) -> ProviderObservation:
        ...
