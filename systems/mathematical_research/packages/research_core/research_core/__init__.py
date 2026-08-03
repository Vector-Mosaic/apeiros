"""Validation primitives for canonical research state and campaign control."""

from .campaign_validator import (
    extract_campaign_control,
    validate_campaign,
    validate_campaign_file,
)
from .canonical_snapshot import (
    load_canonical_snapshot,
    load_legacy_campaign_snapshot,
    normalized_state_digest,
    validation_contract_digest,
    verify_snapshot_integrity,
)
from .research_model import (
    AuthorityVector,
    CanonicalStateSnapshot,
    DerivedView,
    LegacyCampaignSnapshot,
    OperationFailure,
    OperationResult,
    ProjectionBundle,
    SourceClass,
    TypedReference,
)
from .validator import Finding, ValidationResult, validate_file, validate_state

__all__ = [
    "AuthorityVector",
    "CanonicalStateSnapshot",
    "DerivedView",
    "Finding",
    "LegacyCampaignSnapshot",
    "OperationFailure",
    "OperationResult",
    "ProjectionBundle",
    "SourceClass",
    "TypedReference",
    "ValidationResult",
    "extract_campaign_control",
    "load_canonical_snapshot",
    "load_legacy_campaign_snapshot",
    "normalized_state_digest",
    "validate_campaign",
    "validate_campaign_file",
    "validate_file",
    "validate_state",
    "validation_contract_digest",
    "verify_snapshot_integrity",
]
