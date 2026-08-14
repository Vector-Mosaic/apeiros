"""Canonical, proof-neutral RH cognitive execution policy binding."""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw


RH_COGNITIVE_EXECUTION_POLICY_SCHEMA_VERSION = (
    "mathematical_research.rh_cognitive_execution_policy.v1"
)
RH_COGNITIVE_EXECUTION_POLICY_ID = (
    "rh.cognitive_execution.openai.gpt-5.6-sol.ultra.v1"
)
RH_MODEL_PROVIDER = "openai"
RH_MODEL = "gpt-5.6-sol"
RH_SESSION_REASONING_EFFORT = "ultra"
RH_PROVIDER_WIRE_REASONING_EFFORT = "max"
RH_CODEX_APP_SERVER_VERSION = "0.144.1"
RH_NATIVE_MULTI_AGENT_VERSION = "v2"

_POLICY_KEYS = frozenset(
    {
        "schema_version",
        "kind",
        "policy_id",
        "provider_id",
        "model",
        "session_reasoning_effort",
        "provider_wire_reasoning_effort",
        "codex_app_server_version",
        "native_multi_agent_version",
        "native_spawn_override_policy",
        "applies_to",
        "attestation_requirements",
    }
)
_APPLIES_TO = (
    "coordinating_goal",
    "fresh_successor_goal",
    "native_subagent",
    "formal_codex_attempt",
    "candidate_author_agent",
    "admission_review_agent",
    "admission_decision_agent",
)
_ATTESTATION_REQUIREMENTS = (
    "root_thread_start_response",
    "root_thread_resume_response",
    "recursive_descendant_thread_resume_response",
    "complete_descendant_inventory",
    "formal_attempt_execution_spec",
    "formal_attempt_process_receipt",
)


def _policy_path() -> Path:
    return (
        Path(__file__).resolve().parents[3]
        / "contracts"
        / "rh_cognitive_execution_policy.v1.json"
    )


def _require_exact_policy(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != _POLICY_KEYS:
        raise ValueError("RH cognitive execution policy has the wrong closed shape")
    expected_scalars = {
        "schema_version": RH_COGNITIVE_EXECUTION_POLICY_SCHEMA_VERSION,
        "kind": "rh_cognitive_execution_policy",
        "policy_id": RH_COGNITIVE_EXECUTION_POLICY_ID,
        "provider_id": RH_MODEL_PROVIDER,
        "model": RH_MODEL,
        "session_reasoning_effort": RH_SESSION_REASONING_EFFORT,
        "provider_wire_reasoning_effort": RH_PROVIDER_WIRE_REASONING_EFFORT,
        "codex_app_server_version": RH_CODEX_APP_SERVER_VERSION,
        "native_multi_agent_version": RH_NATIVE_MULTI_AGENT_VERSION,
        "native_spawn_override_policy": "forbidden",
    }
    if any(value.get(key) != expected for key, expected in expected_scalars.items()):
        raise ValueError("RH cognitive execution policy differs from its exact identity")
    if tuple(value.get("applies_to", ())) != _APPLIES_TO:
        raise ValueError("RH cognitive execution policy has the wrong role coverage")
    if tuple(value.get("attestation_requirements", ())) != _ATTESTATION_REQUIREMENTS:
        raise ValueError("RH cognitive execution policy has the wrong evidence requirements")
    return value


@lru_cache(maxsize=1)
def load_rh_cognitive_execution_policy() -> Mapping[str, Any]:
    """Load and validate the sole repository-owned RH model/effort policy."""

    with _policy_path().open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    exact = _require_exact_policy(value)
    return deep_freeze(exact)


def rh_cognitive_execution_policy_sha256() -> str:
    """Return the canonical policy digest used by plans and receipts."""

    return hashlib.sha256(
        canonical_json_bytes(deep_thaw(load_rh_cognitive_execution_policy()))
    ).hexdigest()


def require_rh_cognitive_execution(
    *,
    provider_id: str,
    model: str,
    reasoning_effort: str,
) -> None:
    """Fail closed unless one model-bearing RH execution is exact Sol/Ultra."""

    if (
        provider_id != RH_MODEL_PROVIDER
        or model != RH_MODEL
        or reasoning_effort != RH_SESSION_REASONING_EFFORT
    ):
        raise ValueError("model-bearing RH execution must be openai/gpt-5.6-sol/ultra")
