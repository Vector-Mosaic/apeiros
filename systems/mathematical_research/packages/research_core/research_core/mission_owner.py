"""Direct successor Mission purpose, execution policy, and lifecycle owner."""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw
from .scientific_target import BSD, COLLATZ
from .workspace_schema import IdentityKind, TypedWorkspaceId


_LEGACY_OBJECTIVE = (
    "Advance the Riemann Hypothesis frontier through the highest-value "
    "mathematically credible work available: select the next question, "
    "delegate adaptively when independent work helps, preserve and interpret "
    "useful results, revise Strategy from what was learned, and commit a "
    "concise truthful Continuation Checkpoint."
)

# These exact bytes remain part of historical Mission revisions and conversion receipts.
LEGACY_MISSION_PURPOSE = deep_freeze({
    "objective": _LEGACY_OBJECTIVE,
    "proof_standard": (
        "A genuinely correct, novel, self-contained, independently "
        "checkable proof or disproof of the Riemann Hypothesis whose "
        "exact statement, dependencies, derivation, assumptions, and "
        "verification package withstand independent reconstruction; "
        "computation, model confidence, repeated agreement, or system "
        "state cannot establish it."
    ),
    "non_goals": [
        (
            "Claiming a theorem from finite moments, bounded-degree "
            "tests, floating-point evidence, model agreement, or a "
            "green verification target."
        ),
        "Reusing PatchProof's code-patch semantics.",
        (
            "Owning public answer synthesis, repo retrieval, or "
            "Protocol Runner execution."
        ),
        "Treating the system as an automated theorem prover.",
        (
            "Requiring Justin to act as the mathematical strategist or "
            "routine proof reviewer, or treating AI agreement as a "
            "substitute for checkable mathematics."
        ),
        (
            "Treating an immortal process, unattended daemon, completed "
            "Goal, worker count, artifact count, or infrastructure "
            "qualification as research success."
        ),
    ],
    "closeout_conditions": {
        "strategy_mission_continuation": "closeout",
        "semantic_effect": (
            "Closeout is a Strategy-owned coordination decision; it "
            "does not establish proof, disproof, Admission, or research "
            "success."
        ),
    },
})

_RESEARCH_DIRECTIONS = (
    "Choose the most promising mathematical questions, use independent work "
    "when it helps, and revise Strategy when the mathematics warrants it. "
    "Preserve results, qualifications and unfinished questions in the "
    "scientific records so the work can continue across handoffs."
)
SUCCESSOR_MISSION_OBJECTIVE = (
    "Aim to be the first to produce a correct, independently checkable proof "
    "or disproof of the Riemann Hypothesis. " + _RESEARCH_DIRECTIONS
)
_PROOF_REQUIREMENTS = (
    "self-contained, independently checkable proof or disproof of the Riemann "
    "Hypothesis whose exact statement, dependencies, derivation, assumptions "
    "and verification package withstand independent reconstruction. A rigorous "
    "computer-assisted argument can establish the result when its mathematical "
    "reduction, coverage and computational bounds or certificates are verified. "
    "One rigorously certified finite violation of a necessary condition for RH "
    "suffices to disprove RH."
)
_FINITE_EVIDENCE_NON_GOAL = (
    "Extrapolating a universal statement from finitely many agreeing moments or "
    "bounded-degree tests without a proof that the reduction is exhaustive, or "
    "treating unaudited numerical output, model agreement or a successful tool "
    "run as proof."
)

FINITE_EVIDENCE_MISSION_PURPOSE = deep_freeze({
    **LEGACY_MISSION_PURPOSE,
    "objective": (
        "Pursue a correct, independently checkable proof or disproof of the "
        "Riemann Hypothesis. " + _RESEARCH_DIRECTIONS
    ),
    "proof_standard": "A genuinely correct, novel, " + _PROOF_REQUIREMENTS,
    "non_goals": [_FINITE_EVIDENCE_NON_GOAL, *LEGACY_MISSION_PURPOSE["non_goals"][1:]],
})

CURRENT_MISSION_PURPOSE = deep_freeze({
    **FINITE_EVIDENCE_MISSION_PURPOSE,
    "objective": SUCCESSOR_MISSION_OBJECTIVE,
    "proof_standard": "A genuinely correct, " + _PROOF_REQUIREMENTS,
})
BSD_EXHIBITED_CURVE_MISSION_PURPOSE = deep_freeze({
    "objective": (
        "Aim to be the first to produce a correct, independently checkable proof or "
        "disproof of the rank form of the Birch and Swinnerton-Dyer conjecture. "
        + BSD.statement + " " + _RESEARCH_DIRECTIONS
    ),
    "proof_standard": (
        "Give an unconditional proof for every elliptic curve over Q, directly or "
        "through a proved reduction, or rigorously exhibit a curve whose algebraic "
        "and analytic ranks differ. Disjoint certified bounds suffice for a "
        "counterexample. State the exact dependencies and provide enough evidence "
        "to reconstruct each mathematical inference and computational certificate."
    ),
    "non_goals": [
        "Inferring the universal rank equality from finitely many tested curves, "
        "approximate L-values, model agreement or success of a tool run.",
        "Making the stronger leading-coefficient formula a required part of a "
        "solution to the selected rank conjecture.",
        *LEGACY_MISSION_PURPOSE["non_goals"][3:],
    ],
    "closeout_conditions": LEGACY_MISSION_PURPOSE["closeout_conditions"],
})
BSD_MISSION_PURPOSE = deep_freeze({
    **BSD_EXHIBITED_CURVE_MISSION_PURPOSE,
    "proof_standard": (
        "Give an unconditional proof for every elliptic curve over Q, directly or "
        "through a proved reduction, or prove that at least one such curve has "
        "unequal algebraic and analytic ranks. A particular curve with rigorous "
        "disjoint bounds suffices. A contradiction to simultaneous rank equality "
        "on several curves also suffices even when it leaves open which curve "
        "fails. State the exact dependencies and provide enough evidence "
        "to reconstruct each mathematical inference and computational certificate."
    ),
})
COLLATZ_MISSION_PURPOSE = deep_freeze({
    "objective": (
        "Aim to be the first to produce a correct, independently checkable proof or "
        "disproof of the Collatz conjecture. " + COLLATZ.statement + " " + _RESEARCH_DIRECTIONS
    ),
    "proof_standard": (
        "Give an unconditional proof for every positive integer, directly or through "
        "a proved reduction, or prove that at least one positive integer never reaches "
        "1. A cycle avoiding 1, an orbit tending to infinity or an indirect existence "
        "proof suffices for disproof. State the exact dependencies and provide enough "
        "evidence to reconstruct each mathematical inference and computational certificate."
    ),
    "non_goals": [
        "Inferring convergence of all positive orbits from a finite search, a statistical "
        "model or an almost-everywhere estimate without a rigorous argument covering every exception.",
        "Inferring a counterexample from a long excursion, a nonintegral trajectory or the "
        "failure of a proposed proof method.",
        *LEGACY_MISSION_PURPOSE["non_goals"][3:],
    ],
    "closeout_conditions": LEGACY_MISSION_PURPOSE["closeout_conditions"],
})
_CHARTER_PURPOSES = {
    BSD.project_id: BSD_MISSION_PURPOSE,
    COLLATZ.project_id: COLLATZ_MISSION_PURPOSE,
}
_HISTORICAL_PURPOSES = {
    purpose["objective"]: purpose
    for purpose in (LEGACY_MISSION_PURPOSE, FINITE_EVIDENCE_MISSION_PURPOSE)
}


_DIRECT_MISSION_KEYS = {
    "mission_id",
    "revision",
    "project_id",
    "coordination_epoch",
    "authorization_id",
    "control_revision",
    "lifecycle",
    "fence_reason",
    "fenced_at",
    "autonomous",
    "effective",
    "strategy_ids",
    "scientific_context_id",
    "purpose",
    "execution_policy",
}
_HISTORICAL_DIRECT_MISSION_KEYS = _DIRECT_MISSION_KEYS - {"scientific_context_id"}
_RETAINED_MISSION_HISTORY_KEYS = {"unresolved_decision_bundle_ceiling"}
_CONTRACT_KEYS = {"purpose", "execution_policy"}
_PURPOSE_KEYS = {
    "objective",
    "proof_standard",
    "non_goals",
    "closeout_conditions",
}
_CLOSEOUT_KEYS = {"strategy_mission_continuation", "semantic_effect"}
SUPPORTED_EXECUTION_PROVIDERS = MappingProxyType({
    "openai": "codex",
    "antigravity": "agy_acp",
})
_SUPPORTED_PEER_UNAVAILABLE_POLICIES = frozenset({
    "pause_role1",
    "degrade_to_solo_with_notice",
})
_ROLE1_COLLABORATION_SOLO_KEYS = {"mode"}
_ROLE1_COLLABORATION_PAIRED_KEYS = {
    "mode",
    "peer_provider",
    "peer_runtime",
    "peer_model",
    "peer_reasoning_effort",
    "max_rounds",
    "on_peer_unavailable",
}
_EXECUTION_POLICY_KEYS = {
    "provider",
    "model",
    "reasoning_effort",
    "model_fallback",
    "baseline_capabilities",
    "selected_capabilities",
    "network",
    "filesystem",
    "automatic_installation",
}
_EXECUTION_POLICY_V4_KEYS = _EXECUTION_POLICY_KEYS | {
    "schema_version",
    "runtime",
    "helper_reasoning_effort",
    "role1_collaboration",
}
_EXECUTION_POLICY_SELECTION_KEYS = {
    "provider",
    "runtime",
    "model",
    "reasoning_effort",
    "helper_reasoning_effort",
    "role1_collaboration",
}
_EXECUTION_POLICY_SELECTION_REQUIRED_KEYS = {
    "provider",
    "model",
    "reasoning_effort",
}
_MODEL_SELECTION_KEYS = {"model", "reasoning_effort"}
_REASONING_SELECTION_KEYS = _MODEL_SELECTION_KEYS | {"helper_reasoning_effort"}
_COLLABORATION_SELECTION_KEYS = _REASONING_SELECTION_KEYS | {"role1_collaboration"}
_NETWORK_KEYS = {
    "public_egress",
    "secretless",
    "credential_inheritance",
    "denied_destinations",
}
_FILESYSTEM_KEYS = {
    "release_access",
    "goal_workspace",
    "protected_credentials_access",
}
_SELECTED_CAPABILITY_KEYS = {"local_roots", "mcp_servers", "apps", "browser"}
_LOCAL_ROOT_KEYS = {"kind", "id", "release_relative_path"}
_MCP_SERVER_KEYS = {"server_id", "enabled_tools"}
_APP_KEYS = {"app_id", "enabled_tools"}
_LOCAL_ROOT_KINDS = frozenset({"skill", "plugin"})
_BROWSER_SELECTION = "isolated_ephemeral_unauthenticated"
_CURRENT_MODEL = "gpt-6-astra"
_HISTORICAL_MODEL = "gpt-5.6-sol"


class MissionOwnerError(ValueError):
    """One exact direct Mission contract or lifecycle error."""

    def __init__(self, code: str, location: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.location = location
        self.message = message


class MissionFenceReason(str, Enum):
    """Closed reasons retained on an ineffective direct Mission revision."""

    EXPIRED = "expired"
    REVOKED = "revoked"
    SUPERSEDED = "superseded"


def _error(code: str, location: str, message: str) -> MissionOwnerError:
    return MissionOwnerError(code, location, message)


def _mapping(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error("mission_contract_invalid", location, "must be an object")
    return value


def _sequence(value: Any, location: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise _error("mission_contract_invalid", location, "must be an array")
    return value


def _exact(value: Mapping[str, Any], keys: set[str], location: str) -> None:
    missing = sorted(keys - set(value))
    extra = sorted(set(value) - keys)
    if missing or extra:
        raise _error(
            "mission_contract_invalid",
            location,
            f"closed object mismatch; missing={missing}, extra={extra}",
        )


def _text(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _error("mission_contract_invalid", location, "must be a non-empty string")
    return value


def _positive_int(value: Any, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _error("mission_contract_invalid", location, "must be a positive integer")
    return value


def _iso(value: Any, location: str) -> datetime:
    text = _text(value, location)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise _error(
            "mission_contract_invalid",
            location,
            "must be an ISO-8601 timestamp with a timezone",
        ) from exc
    if parsed.tzinfo is None:
        raise _error(
            "mission_contract_invalid",
            location,
            "must be an ISO-8601 timestamp with a timezone",
        )
    return parsed


def _capability_identifier(value: Any, location: str) -> str:
    text = _text(value, location)
    if text != text.strip() or any(
        ord(character) < 32 or ord(character) == 127 for character in text
    ):
        raise _error(
            "successor_mission_contract_invalid",
            location,
            "must be one exact trimmed identifier without control characters",
        )
    return text


def _model_selection_text(value: Any, location: str) -> str:
    text = _text(value, location)
    if text != text.strip() or any(
        ord(character) < 32 or 127 <= ord(character) <= 159 for character in text
    ):
        raise _error(
            "successor_mission_contract_invalid",
            location,
            "must be one exact trimmed selection without control characters",
        )
    return text


def validate_role1_collaboration(value: Any, location: str) -> Mapping[str, Any]:
    """Validate and normalize Role1 collaboration policy for execution_policy v4."""

    collab = _mapping(value, location)
    mode = collab.get("mode")
    if not isinstance(mode, str) or mode not in {"solo", "paired"}:
        raise _error(
            "successor_mission_contract_invalid",
            f"{location}.mode",
            "role1_collaboration.mode must be 'solo' or 'paired'",
        )
    if mode == "solo":
        _exact(collab, _ROLE1_COLLABORATION_SOLO_KEYS, location)
        return {"mode": "solo"}
    _exact(collab, _ROLE1_COLLABORATION_PAIRED_KEYS, location)
    raw_peer_provider = collab["peer_provider"]
    if (
        not isinstance(raw_peer_provider, str)
        or raw_peer_provider not in SUPPORTED_EXECUTION_PROVIDERS
    ):
        raise _error(
            "successor_mission_contract_invalid",
            f"{location}.peer_provider",
            f"unsupported peer_provider {raw_peer_provider!r}",
        )
    expected_peer_runtime = SUPPORTED_EXECUTION_PROVIDERS[raw_peer_provider]
    raw_peer_runtime = collab["peer_runtime"]
    if not isinstance(raw_peer_runtime, str) or raw_peer_runtime != expected_peer_runtime:
        raise _error(
            "successor_mission_contract_invalid",
            f"{location}.peer_runtime",
            f"peer_runtime must be {expected_peer_runtime!r} for peer_provider {raw_peer_provider!r}",
        )
    peer_model = _model_selection_text(collab["peer_model"], f"{location}.peer_model")
    peer_reasoning_effort = _model_selection_text(
        collab["peer_reasoning_effort"], f"{location}.peer_reasoning_effort"
    )
    max_rounds = collab["max_rounds"]
    if type(max_rounds) is not int or max_rounds < 1 or max_rounds > 6:
        raise _error(
            "successor_mission_contract_invalid",
            f"{location}.max_rounds",
            "max_rounds must be an integer between 1 and 6",
        )
    on_peer_unavailable = collab["on_peer_unavailable"]
    if (
        not isinstance(on_peer_unavailable, str)
        or on_peer_unavailable not in _SUPPORTED_PEER_UNAVAILABLE_POLICIES
    ):
        raise _error(
            "successor_mission_contract_invalid",
            f"{location}.on_peer_unavailable",
            "on_peer_unavailable must be 'pause_role1' or 'degrade_to_solo_with_notice'",
        )
    return {
        "mode": "paired",
        "peer_provider": raw_peer_provider,
        "peer_runtime": raw_peer_runtime,
        "peer_model": peer_model,
        "peer_reasoning_effort": peer_reasoning_effort,
        "max_rounds": max_rounds,
        "on_peer_unavailable": on_peer_unavailable,
    }


def owner_genesis_command_id(source_commit: str, mission_id: str, selection: Mapping[str, Any] | None) -> str:
    """Opening science must identify the same exact genesis, including an explicit policy."""
    identity = f"owner-genesis:{source_commit}:{mission_id}"
    if selection is None:
        return identity
    return identity + ":" + hashlib.sha256(canonical_json_bytes(selection)).hexdigest()[:16]


def successor_mission_contract(
    contract: Mapping[str, Any] | None = None,
    *,
    project_id: str = "project.riemann_hypothesis",
    selected_capabilities: Mapping[str, Any] | None = None,
    execution_policy_selection: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    """Build the current default or validate an exact current or historical contract.

    Unversioned policies retain their historical closed selections. Version 2
    records explicit model and root effort; version 3 also records the organic
    helper effort; version 4 adds explicit provider/runtime selection and Role1
    collaboration policy. Validation is not model availability or runtime admission.
    """

    charter = project_id in _CHARTER_PURPOSES
    expected_purpose = _CHARTER_PURPOSES.get(project_id, CURRENT_MISSION_PURPOSE)
    provider = "openai"
    runtime: str | None = None
    policy_version: int | None = None
    reasoning_effort = "ultra"
    helper_reasoning_effort: str | None = None
    role1_collaboration: Mapping[str, Any] | None = None
    if contract is None:
        if project_id == COLLATZ.project_id and execution_policy_selection is None:
            execution_policy_selection = {
                "provider": "openai", "runtime": "codex", "model": "gpt-6.3-astra",
                "reasoning_effort": "persistent", "helper_reasoning_effort": "persistent",
                "role1_collaboration": {"mode": "solo"},
            }
        if execution_policy_selection is None:
            model = "gpt-6.2-astra" if charter else _CURRENT_MODEL
            if charter:
                policy_version = 3
                helper_reasoning_effort = reasoning_effort
        else:
            sel = _mapping(execution_policy_selection, "execution_policy_selection")
            missing = sorted(_EXECUTION_POLICY_SELECTION_REQUIRED_KEYS - set(sel))
            extra = sorted(set(sel) - _EXECUTION_POLICY_SELECTION_KEYS)
            if missing or extra:
                raise _error(
                    "successor_mission_contract_invalid",
                    "execution_policy_selection",
                    f"closed selection mismatch; missing={missing}, extra={extra}",
                )
            raw_provider = sel["provider"]
            if (
                not isinstance(raw_provider, str)
                or raw_provider not in SUPPORTED_EXECUTION_PROVIDERS
            ):
                raise _error(
                    "successor_mission_contract_invalid",
                    "execution_policy_selection.provider",
                    f"unsupported execution provider {raw_provider!r}",
                )
            provider = raw_provider
            expected_runtime = SUPPORTED_EXECUTION_PROVIDERS[provider]
            if "runtime" in sel:
                raw_runtime = sel["runtime"]
                if not isinstance(raw_runtime, str) or raw_runtime != expected_runtime:
                    raise _error(
                        "successor_mission_contract_invalid",
                        "execution_policy_selection.runtime",
                        f"runtime must be {expected_runtime!r} for provider {provider!r}",
                    )
                runtime = raw_runtime
            else:
                runtime = expected_runtime
            model = _model_selection_text(
                sel["model"], "execution_policy_selection.model"
            )
            reasoning_effort = _model_selection_text(
                sel["reasoning_effort"], "execution_policy_selection.reasoning_effort"
            )
            if "helper_reasoning_effort" in sel:
                helper_reasoning_effort = _model_selection_text(
                    sel["helper_reasoning_effort"],
                    "execution_policy_selection.helper_reasoning_effort",
                )
            else:
                helper_reasoning_effort = reasoning_effort
            if "role1_collaboration" in sel:
                role1_collaboration = validate_role1_collaboration(
                    sel["role1_collaboration"],
                    "execution_policy_selection.role1_collaboration",
                )
            else:
                role1_collaboration = {"mode": "solo"}
            policy_version = 4
        selections_input: Any = (
            selected_capabilities
            if selected_capabilities is not None
            else {
                "local_roots": [],
                "mcp_servers": [],
                "apps": [],
                "browser": None,
            }
        )
        persisted = None
    else:
        if selected_capabilities is not None:
            raise _error(
                "successor_mission_contract_invalid",
                "selected_capabilities",
                "cannot override selections while validating a persisted contract",
            )
        if execution_policy_selection is not None:
            raise _error(
                "successor_mission_contract_invalid",
                "execution_policy_selection",
                "cannot override execution policy while validating a persisted contract",
            )
        persisted = _mapping(contract, "successor_mission_contract")
        _exact(persisted, _CONTRACT_KEYS, "successor_mission_contract")
        purpose = _mapping(persisted["purpose"], "successor_mission_contract.purpose")
        _exact(purpose, _PURPOSE_KEYS, "successor_mission_contract.purpose")
        objective = _text(purpose["objective"], "successor_mission_contract.purpose.objective")
        if not charter:
            expected_purpose = _HISTORICAL_PURPOSES.get(objective, CURRENT_MISSION_PURPOSE)
        elif (project_id == BSD.project_id
              and purpose["proof_standard"] == BSD_EXHIBITED_CURVE_MISSION_PURPOSE["proof_standard"]):
            expected_purpose = BSD_EXHIBITED_CURVE_MISSION_PURPOSE
        closeout = _mapping(
            purpose["closeout_conditions"],
            "successor_mission_contract.purpose.closeout_conditions",
        )
        _exact(
            closeout,
            _CLOSEOUT_KEYS,
            "successor_mission_contract.purpose.closeout_conditions",
        )
        policy = _mapping(
            persisted["execution_policy"],
            "successor_mission_contract.execution_policy",
        )
        if "schema_version" in policy:
            if type(policy["schema_version"]) is not int or policy["schema_version"] not in {2, 3, 4}:
                raise _error(
                    "successor_mission_contract_invalid",
                    "successor_mission_contract.execution_policy.schema_version",
                    "explicit execution policy schema_version must be 2, 3, or 4",
                )
            policy_version = policy["schema_version"]
            if policy_version == 4:
                _exact(
                    policy,
                    _EXECUTION_POLICY_V4_KEYS,
                    "successor_mission_contract.execution_policy",
                )
                raw_provider = policy["provider"]
                if (
                    not isinstance(raw_provider, str)
                    or raw_provider not in SUPPORTED_EXECUTION_PROVIDERS
                ):
                    raise _error(
                        "successor_mission_contract_invalid",
                        "successor_mission_contract.execution_policy.provider",
                        f"unsupported execution provider {raw_provider!r}",
                    )
                provider = raw_provider
                expected_runtime = SUPPORTED_EXECUTION_PROVIDERS[provider]
                raw_runtime = policy["runtime"]
                if not isinstance(raw_runtime, str) or raw_runtime != expected_runtime:
                    raise _error(
                        "successor_mission_contract_invalid",
                        "successor_mission_contract.execution_policy.runtime",
                        f"runtime must be {expected_runtime!r} for provider {provider!r}",
                    )
                runtime = raw_runtime
                model = _model_selection_text(
                    policy["model"], "successor_mission_contract.execution_policy.model"
                )
                reasoning_effort = _model_selection_text(
                    policy["reasoning_effort"],
                    "successor_mission_contract.execution_policy.reasoning_effort",
                )
                helper_reasoning_effort = _model_selection_text(
                    policy["helper_reasoning_effort"],
                    "successor_mission_contract.execution_policy.helper_reasoning_effort",
                )
                role1_collaboration = validate_role1_collaboration(
                    policy["role1_collaboration"],
                    "successor_mission_contract.execution_policy.role1_collaboration",
                )
            else:
                _exact(
                    policy,
                    _EXECUTION_POLICY_KEYS
                    | {"schema_version"}
                    | ({"helper_reasoning_effort"} if policy_version == 3 else set()),
                    "successor_mission_contract.execution_policy",
                )
                model = _model_selection_text(
                    policy["model"], "successor_mission_contract.execution_policy.model"
                )
                reasoning_effort = _model_selection_text(
                    policy["reasoning_effort"],
                    "successor_mission_contract.execution_policy.reasoning_effort",
                )
                if policy_version == 3:
                    helper_reasoning_effort = _model_selection_text(
                        policy["helper_reasoning_effort"],
                        "successor_mission_contract.execution_policy.helper_reasoning_effort",
                    )
        else:
            _exact(policy, _EXECUTION_POLICY_KEYS,
                   "successor_mission_contract.execution_policy")
            model = policy["model"]
            if model not in (_HISTORICAL_MODEL, _CURRENT_MODEL):
                raise _error(
                    "successor_mission_contract_invalid",
                    "successor_mission_contract.execution_policy.model",
                    "model must be an exact supported historical or current selection",
                )
        network = _mapping(
            policy["network"],
            "successor_mission_contract.execution_policy.network",
        )
        _exact(
            network,
            _NETWORK_KEYS,
            "successor_mission_contract.execution_policy.network",
        )
        filesystem = _mapping(
            policy["filesystem"],
            "successor_mission_contract.execution_policy.filesystem",
        )
        _exact(
            filesystem,
            _FILESYSTEM_KEYS,
            "successor_mission_contract.execution_policy.filesystem",
        )
        selections_input = policy["selected_capabilities"]

    selections = _mapping(
        selections_input,
        "successor_mission_contract.execution_policy.selected_capabilities",
    )
    _exact(
        selections,
        _SELECTED_CAPABILITY_KEYS,
        "successor_mission_contract.execution_policy.selected_capabilities",
    )

    normalized_roots: list[Mapping[str, str]] = []
    root_ids: set[str] = set()
    root_paths: set[str] = set()
    for index, raw_root in enumerate(
        _sequence(
            selections["local_roots"],
            "successor_mission_contract.execution_policy."
            "selected_capabilities.local_roots",
        )
    ):
        location = (
            "successor_mission_contract.execution_policy."
            f"selected_capabilities.local_roots[{index}]"
        )
        root = _mapping(raw_root, location)
        _exact(root, _LOCAL_ROOT_KEYS, location)
        kind = _text(root["kind"], f"{location}.kind")
        if kind not in _LOCAL_ROOT_KINDS:
            raise _error(
                "successor_mission_contract_invalid",
                f"{location}.kind",
                "must be skill or plugin",
            )
        root_id = _capability_identifier(root["id"], f"{location}.id")
        relative_path = _text(
            root["release_relative_path"], f"{location}.release_relative_path"
        )
        path_parts = relative_path.split("/")
        if (
            relative_path.startswith("/")
            or "\\" in relative_path
            or any(part in {"", ".", ".."} for part in path_parts)
        ):
            raise _error(
                "successor_mission_contract_invalid",
                f"{location}.release_relative_path",
                "must be one canonical path strictly relative to the immutable release",
            )
        if root_id in root_ids or relative_path in root_paths:
            raise _error(
                "successor_mission_contract_invalid",
                location,
                "selected local root ids and release-relative paths must be unique",
            )
        root_ids.add(root_id)
        root_paths.add(relative_path)
        normalized_roots.append(
            {
                "kind": kind,
                "id": root_id,
                "release_relative_path": relative_path,
            }
        )

    def normalize_tool_selections(
        raw_value: Any,
        *,
        family: str,
        keys: set[str],
        id_key: str,
    ) -> list[Mapping[str, Any]]:
        normalized: list[Mapping[str, Any]] = []
        identities: set[str] = set()
        for index, raw_selection in enumerate(
            _sequence(
                raw_value,
                "successor_mission_contract.execution_policy."
                f"selected_capabilities.{family}",
            )
        ):
            location = (
                "successor_mission_contract.execution_policy."
                f"selected_capabilities.{family}[{index}]"
            )
            selection = _mapping(raw_selection, location)
            _exact(selection, keys, location)
            identity = _capability_identifier(selection[id_key], f"{location}.{id_key}")
            tools = tuple(
                _capability_identifier(item, f"{location}.enabled_tools[{tool_index}]")
                for tool_index, item in enumerate(
                    _sequence(selection["enabled_tools"], f"{location}.enabled_tools")
                )
            )
            if not tools:
                raise _error(
                    "successor_mission_contract_invalid",
                    f"{location}.enabled_tools",
                    "must name at least one exact tool when selected",
                )
            if len(tools) != len(set(tools)):
                raise _error(
                    "successor_mission_contract_invalid",
                    f"{location}.enabled_tools",
                    "contains duplicate tool identifiers",
                )
            if identity in identities:
                raise _error(
                    "successor_mission_contract_invalid",
                    f"{location}.{id_key}",
                    "contains a duplicate capability identifier",
                )
            identities.add(identity)
            normalized.append({id_key: identity, "enabled_tools": list(tools)})
        return normalized

    normalized_mcp_servers = normalize_tool_selections(
        selections["mcp_servers"],
        family="mcp_servers",
        keys=_MCP_SERVER_KEYS,
        id_key="server_id",
    )
    normalized_apps = normalize_tool_selections(
        selections["apps"],
        family="apps",
        keys=_APP_KEYS,
        id_key="app_id",
    )
    browser = selections["browser"]
    if browser is not None and browser != _BROWSER_SELECTION:
        raise _error(
            "successor_mission_contract_invalid",
            "successor_mission_contract.execution_policy.selected_capabilities.browser",
            "must be null or the isolated ephemeral unauthenticated browser",
        )

    expected = {
        "purpose": expected_purpose,
        "execution_policy": {
            "provider": provider,
            "model": model,
            "reasoning_effort": reasoning_effort,
            "model_fallback": False,
            "baseline_capabilities": [
                "rh_mission",
                "shell",
                "web_search",
                "native_delegation",
            ],
            "selected_capabilities": {
                "local_roots": normalized_roots,
                "mcp_servers": normalized_mcp_servers,
                "apps": normalized_apps,
                "browser": browser,
            },
            "network": {
                "public_egress": True,
                "secretless": True,
                "credential_inheritance": False,
                "denied_destinations": [
                    "loopback",
                    "private_internal",
                    "link_local",
                    "cloud_metadata",
                ],
            },
            "filesystem": {
                "release_access": "read_only",
                "goal_workspace": "fresh_private_writable",
                "protected_credentials_access": "denied",
            },
            "automatic_installation": False,
        },
    }
    if policy_version is not None:
        expected["execution_policy"]["schema_version"] = policy_version
    if policy_version in {3, 4}:
        expected["execution_policy"]["helper_reasoning_effort"] = helper_reasoning_effort
    if policy_version == 4:
        expected["execution_policy"]["runtime"] = runtime
        expected["execution_policy"]["role1_collaboration"] = role1_collaboration
    if persisted is not None and canonical_json_bytes(
        persisted
    ) != canonical_json_bytes(expected):
        raise _error(
            "successor_mission_contract_invalid",
            "successor_mission_contract",
            "persisted purpose or execution policy differs from the successor Mission contract",
        )
    return deep_freeze(expected)


def _direct_mission_lifecycle_source(mission: Mapping[str, Any]) -> Mapping[str, Any]:
    record = _mapping(mission, "mission")
    # Converted predecessors may retain this obsolete field as immutable
    # history. Lifecycle successors carry it unchanged, never as Goal policy.
    # Fresh genesis has its own closed seed shape and cannot create it.
    _exact(
        record,
        (
            _DIRECT_MISSION_KEYS
            if "scientific_context_id" in record
            else _HISTORICAL_DIRECT_MISSION_KEYS
        ) | (_RETAINED_MISSION_HISTORY_KEYS & set(record)),
        "mission",
    )
    successor_mission_contract(
        {
            "purpose": record["purpose"],
            "execution_policy": record["execution_policy"],
        }, project_id=record["project_id"],
    )
    _text(record["mission_id"], "mission.mission_id")
    _scientific_context_identity(record.get("scientific_context_id"))
    return record


def _scientific_context_identity(value: Any) -> str | None:
    if value is None:
        return None
    try:
        identity = TypedWorkspaceId(IdentityKind.CONTEXT, value)
    except (TypeError, ValueError) as exc:
        raise _error(
            "mission_contract_invalid",
            "mission.scientific_context_id",
            "must be null or one bare Context identity",
        ) from exc
    if identity.value.startswith("context:"):
        raise _error(
            "mission_contract_invalid",
            "mission.scientific_context_id",
            "must be a bare Context identity, not a typed reference",
        )
    return identity.value


def _mission_successor_document(
    record: Mapping[str, Any], *, preserve_historical_shape: bool,
) -> dict[str, Any]:
    """Keep old effects reconstructable; ordinary writes always use new shape.

    The opt-in is solely for exact historical journal-effect authentication,
    never a write-time fallback. Reading historical input does not mutate it.
    """
    successor = deep_thaw(record)
    if not preserve_historical_shape:
        successor.setdefault("scientific_context_id", None)
    return successor


def direct_mission_scientific_context_successor(
    mission: Mapping[str, Any], *, context_id: str,
) -> Mapping[str, Any]:
    """Derive an explicitly selected binding, without changing research meaning.

    Writer custody, an inactive Mission runtime, exact target v3 scope and all
    current-head preimages are checked atomically by the sole Store writer.
    No Context is created and no target is inferred from Strategy or recency.
    """
    record = _direct_mission_lifecycle_source(mission)
    selected = _scientific_context_identity(context_id)
    if selected is None:
        raise _error(
            "mission_scientific_context_binding_invalid",
            "context_id",
            "binding requires one explicitly selected Context identity",
        )
    successor = _mission_successor_document(record, preserve_historical_shape=False)
    successor["scientific_context_id"] = selected
    successor["control_revision"] = _positive_int(
        record["control_revision"], "mission.control_revision"
    ) + 1
    return deep_freeze(successor)


def direct_mission_astra_successor(
    mission: Mapping[str, Any],
    *,
    preserve_historical_shape: bool = False,
) -> Mapping[str, Any]:
    """Derive only the owner-authorized Sol/ultra to Astra/ultra revision."""

    record = _direct_mission_lifecycle_source(mission)
    if (
        record["lifecycle"] != "active"
        or record["effective"] is not True
        or record["fence_reason"] is not None
        or record["fenced_at"] is not None
    ):
        raise _error(
            "mission_lifecycle_invalid",
            "mission",
            "model migration requires one current effective unfenced Mission",
        )
    if (
        "schema_version" in record["execution_policy"]
        or record["execution_policy"]["model"] != _HISTORICAL_MODEL
        or record["execution_policy"]["reasoning_effort"] != "ultra"
    ):
        raise _error(
            "mission_model_migration_invalid",
            "mission.execution_policy.model",
            "only the exact unversioned Sol/ultra to Astra/ultra migration is supported",
        )
    control_revision = _positive_int(
        record["control_revision"], "mission.control_revision"
    )
    successor = _mission_successor_document(
        record, preserve_historical_shape=preserve_historical_shape
    )
    successor["execution_policy"]["model"] = _CURRENT_MODEL
    successor["control_revision"] = control_revision + 1
    return deep_freeze(successor)


def direct_mission_purpose_successor(mission: Mapping[str, Any]) -> Mapping[str, Any]:
    """Revise only the approved historical purpose under stopped-writer custody."""
    record = _direct_mission_lifecycle_source(mission)
    if (record["lifecycle"] != "active" or record["effective"] is not True
            or record["fence_reason"] is not None or record["fenced_at"] is not None):
        raise _error("mission_lifecycle_invalid", "mission",
                     "purpose revision requires a current effective unfenced Mission")
    # Each exact predecessor determines its successor, including on historical journal replay.
    objective = record["purpose"]["objective"]
    if objective == _LEGACY_OBJECTIVE:
        revised_purpose = FINITE_EVIDENCE_MISSION_PURPOSE
    elif objective == FINITE_EVIDENCE_MISSION_PURPOSE["objective"]:
        revised_purpose = CURRENT_MISSION_PURPOSE
    elif (record["project_id"] == BSD.project_id
          and record["purpose"]["proof_standard"] == BSD_EXHIBITED_CURVE_MISSION_PURPOSE["proof_standard"]):
        revised_purpose = BSD_MISSION_PURPOSE
    else:
        raise _error("mission_purpose_transition_invalid", "mission.purpose",
                     "the current Mission already has the revised scientific purpose")
    # _direct_mission_lifecycle_source validated every byte of the selected purpose.
    successor = deep_thaw(record)
    successor["purpose"] = deep_thaw(revised_purpose)
    successor["control_revision"] = _positive_int(record["control_revision"], "mission.control_revision") + 1
    return deep_freeze(successor)


def direct_mission_model_policy_successor(
    mission: Mapping[str, Any], *, target_selection: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Derive an explicitly selected model/root/helper/collaboration successor.

    The stopped-owner transaction owns custody, exact preimages and replay;
    the installed-runtime boundary owns admission of the supplied selection.
    The historical two-field request remains model-only. A three-field request
    deliberately selects both efforts; a four-field request additionally sets
    Role1 collaboration under execution_policy v4. Cross-provider or
    cross-runtime primary migration on an existing Mission is unsupported.
    """
    record = _direct_mission_lifecycle_source(mission)
    if (
        record["lifecycle"] != "active"
        or record["effective"] is not True
        or record["fence_reason"] is not None
        or record["fenced_at"] is not None
    ):
        raise _error(
            "mission_lifecycle_invalid",
            "mission",
            "model switch requires one current effective unfenced Mission",
        )
    selection = _mapping(target_selection, "target_selection")
    policy = record["execution_policy"]
    current_provider = policy["provider"]
    current_runtime = policy.get("runtime", SUPPORTED_EXECUTION_PROVIDERS[current_provider])
    if "provider" in selection and selection["provider"] != current_provider:
        raise _error(
            "mission_provider_migration_unsupported",
            "target_selection.provider",
            "cross-provider primary runtime migration on an existing Mission is unsupported; create a new Mission for another provider",
        )
    if "runtime" in selection and selection["runtime"] != current_runtime:
        raise _error(
            "mission_provider_migration_unsupported",
            "target_selection.runtime",
            "cross-runtime primary migration on an existing Mission is unsupported; create a new Mission for another runtime",
        )
    explicit_collaboration = "role1_collaboration" in selection
    explicit_helper = explicit_collaboration or ("helper_reasoning_effort" in selection)
    if explicit_collaboration:
        allowed_keys = _COLLABORATION_SELECTION_KEYS
    elif "helper_reasoning_effort" in selection:
        allowed_keys = _REASONING_SELECTION_KEYS
    else:
        allowed_keys = _MODEL_SELECTION_KEYS
    _exact(selection, allowed_keys, "target_selection")
    model = _model_selection_text(selection["model"], "target_selection.model")
    effort = _model_selection_text(
        selection["reasoning_effort"], "target_selection.reasoning_effort"
    )
    previous_helper = policy.get("helper_reasoning_effort", policy["reasoning_effort"])
    helper_effort = (
        _model_selection_text(
            selection["helper_reasoning_effort"],
            "target_selection.helper_reasoning_effort",
        )
        if explicit_helper
        else previous_helper
    )
    previous_collab: Mapping[str, Any] = (
        deep_thaw(policy["role1_collaboration"])
        if "role1_collaboration" in policy
        else {"mode": "solo"}
    )
    collab: Mapping[str, Any] = (
        validate_role1_collaboration(
            selection["role1_collaboration"], "target_selection.role1_collaboration"
        )
        if explicit_collaboration
        else previous_collab
    )
    if not explicit_helper and effort != policy["reasoning_effort"]:
        raise _error(
            "mission_model_policy_selection_invalid",
            "target_selection.reasoning_effort",
            "model switch must preserve the exact existing reasoning effort",
        )
    if (
        model == policy["model"]
        and effort == policy["reasoning_effort"]
        and helper_effort == previous_helper
        and canonical_json_bytes(collab) == canonical_json_bytes(previous_collab)
    ):
        raise _error(
            "mission_model_policy_selection_invalid",
            "target_selection",
            "model switch requires a different selection, not a format-only revision",
        )
    existing_version = policy.get("schema_version")
    if explicit_collaboration or existing_version == 4:
        target_version = 4
    elif explicit_helper or existing_version == 3:
        target_version = 3
    else:
        target_version = 2
    successor = _mission_successor_document(record, preserve_historical_shape=False)
    successor["execution_policy"].update(
        {
            "schema_version": target_version,
            "model": model,
            "reasoning_effort": effort,
        }
    )
    if explicit_helper:
        successor["execution_policy"]["helper_reasoning_effort"] = helper_effort
    if target_version == 4:
        successor["execution_policy"]["runtime"] = current_runtime
        successor["execution_policy"]["helper_reasoning_effort"] = helper_effort
        successor["execution_policy"]["role1_collaboration"] = collab
    successor["control_revision"] = _positive_int(
        record["control_revision"], "mission.control_revision"
    ) + 1
    successor_mission_contract(
        {
            "purpose": successor["purpose"],
            "execution_policy": successor["execution_policy"],
        },
        project_id=successor["project_id"],
    )
    return deep_freeze(successor)


def direct_mission_reauthorization_successor(
    mission: Mapping[str, Any],
    *,
    preserve_historical_shape: bool = False,
) -> Mapping[str, Any]:
    """Derive a fresh owner grant while retaining the revoked revision as history.

    The original authorization_id remains genesis provenance. The immutable
    reauthorization command and new Mission revision carry the renewed grant;
    the Store separately verifies the exact incident fence and terminal.
    """

    record = _direct_mission_lifecycle_source(mission)
    if (
        record["lifecycle"] != "held"
        or record["effective"] is not False
        or record["fence_reason"] != MissionFenceReason.REVOKED.value
    ):
        raise _error(
            "mission_lifecycle_invalid",
            "mission",
            "reauthorization requires one exact revoked Mission",
        )
    _iso(record["fenced_at"], "mission.fenced_at")
    control_revision = _positive_int(
        record["control_revision"], "mission.control_revision"
    )
    successor = _mission_successor_document(
        record, preserve_historical_shape=preserve_historical_shape
    )
    successor.update(
        {
            "lifecycle": "active",
            "effective": True,
            "fence_reason": None,
            "fenced_at": None,
            "control_revision": control_revision + 1,
        }
    )
    return deep_freeze(successor)


def direct_mission_fence_successor(
    mission: Mapping[str, Any],
    *,
    fenced_at: str,
    preserve_historical_shape: bool = False,
) -> Mapping[str, Any]:
    """Derive the sole revoked successor of one exact direct Mission owner."""

    record = _direct_mission_lifecycle_source(mission)
    if (
        record["lifecycle"] != "active"
        or record["effective"] is not True
        or record["fence_reason"] is not None
        or record["fenced_at"] is not None
    ):
        raise _error(
            "mission_lifecycle_invalid",
            "mission",
            "only one current effective unfenced Mission may be directly fenced",
        )
    control_revision = _positive_int(
        record["control_revision"], "mission.control_revision"
    )
    _iso(fenced_at, "fenced_at")
    successor = _mission_successor_document(
        record, preserve_historical_shape=preserve_historical_shape
    )
    successor.update(
        {
            "lifecycle": "held",
            "effective": False,
            "fence_reason": MissionFenceReason.REVOKED.value,
            "fenced_at": fenced_at,
            "control_revision": control_revision + 1,
        }
    )
    return deep_freeze(successor)


__all__ = [
    "MissionFenceReason",
    "MissionOwnerError",
    "SUPPORTED_EXECUTION_PROVIDERS",
    "CURRENT_MISSION_PURPOSE",
    "BSD_MISSION_PURPOSE",
    "COLLATZ_MISSION_PURPOSE",
    "BSD_EXHIBITED_CURVE_MISSION_PURPOSE",
    "FINITE_EVIDENCE_MISSION_PURPOSE",
    "LEGACY_MISSION_PURPOSE",
    "SUCCESSOR_MISSION_OBJECTIVE",
    "direct_mission_astra_successor",
    "direct_mission_fence_successor",
    "direct_mission_model_policy_successor",
    "direct_mission_purpose_successor",
    "direct_mission_reauthorization_successor",
    "direct_mission_scientific_context_successor",
    "successor_mission_contract",
    "validate_role1_collaboration",
]
