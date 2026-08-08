"""Workstation-owned concrete research Attempt execution adapter."""

from .adapter import ResearchAttemptAdapter
from .codex_exec_provider import CodexExecProvider
from .errors import (
    AttemptBlockedError,
    ContractError,
    InjectedCrash,
    JournalConflictError,
    ProviderEffectUnknownError,
    ProviderRejectedError,
    ResearchAttemptAdapterError,
)
from .fake_provider import FakeAttemptProvider, FakeProviderBackend
from .journal import AttemptJournal
from .models import (
    AttemptEvent,
    AttemptIntent,
    AttemptRecord,
    AttemptState,
    ExecutionFence,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    canonical_json_bytes,
    sha256_bytes,
    sha256_file,
)
from .provider import AttemptProvider, LaunchRequest, ProviderRequest

__all__ = [
    "AttemptBlockedError",
    "AttemptEvent",
    "AttemptIntent",
    "AttemptJournal",
    "AttemptProvider",
    "AttemptRecord",
    "AttemptState",
    "CodexExecProvider",
    "ContractError",
    "ExecutionFence",
    "FakeAttemptProvider",
    "FakeProviderBackend",
    "InjectedCrash",
    "JournalConflictError",
    "LaunchRequest",
    "OutputArtifact",
    "ProviderEffectUnknownError",
    "ProviderObservation",
    "ProviderRejectedError",
    "ProviderRequest",
    "ProviderState",
    "ResearchAttemptAdapter",
    "ResearchAttemptAdapterError",
    "canonical_json_bytes",
    "sha256_bytes",
    "sha256_file",
]
