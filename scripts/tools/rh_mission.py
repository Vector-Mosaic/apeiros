#!/usr/bin/env python3
"""CLI for the noncanonical RH Mission application facade."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = (
    REPO_ROOT / "systems" / "mathematical_research" / "packages" / "research_core"
)
WORKSTATION_PACKAGES_ROOT = REPO_ROOT / "systems" / "workstation_control" / "packages"
for package_root in (PACKAGE_ROOT, WORKSTATION_PACKAGES_ROOT):
    if str(package_root) not in sys.path:
        sys.path.insert(0, str(package_root))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.json_support import (  # noqa: E402
    loads_strict_json_object,
)
from research_core.mission_operation_contract import (  # noqa: E402
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    MissionOperationContractError,
    operation_from_cli_verb,
    project_cli_operations,
    project_model_operations,
    project_operation_capabilities,
    validate_semantic_request,
    validate_semantic_result,
)
from research_core.mission_interface import (  # noqa: E402
    MissionInterface,
    MissionInterfaceError,
)
from research_core.mission_attempt_runtime import (  # noqa: E402
    FormalAttemptBridgeError,
    FormalAttemptControl,
    FormalAttemptRuntimeFacts,
    build_formal_attempt_adapter,
    execute_formal_attempt_operation,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.validator import _schema_violations  # noqa: E402
from research_core.workspace_store import (  # noqa: E402
    CommandConflictError,
    StaleCommandError,
    WorkspaceIntegrityError,  # noqa: F401 - exported through this loaded tool module in tests
    WorkspaceStore,
    WorkspaceStoreError,
)
from research_attempt_adapter import ResearchAttemptAdapterError  # noqa: E402


TOOL_ID = "tool.mathematical_research.rh_mission"
ENTRYPOINT = "python scripts/tools/rh_mission.py"
MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_host_bridge_request.v1"
)
MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_owner_genesis_request.v1"
)
MISSION_RELEASE_RECORD_SCHEMA_VERSION = "wc.rh_mission_host_release.v1"
MISSION_RELEASE_RECORD_PATH = REPO_ROOT / ".vector-mosaic-rh-mission-release.json"
MISSION_SEED_RELATIVE_PATH = Path(
    "systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json"
)
_FULL_GIT_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

_CLI_PROJECTION = deep_thaw(project_cli_operations())
_CLI_ITEMS_BY_VERB = {
    item["verb"]: item for item in _CLI_PROJECTION["verbs"]
}
_DOMAIN_COMMANDS = tuple(_CLI_ITEMS_BY_VERB)
_MUTATING_COMMANDS = frozenset(
    item["verb"] for item in _CLI_PROJECTION["verbs"] if not item["read_only"]
)

_HOST_BRIDGE_ACTIONS: Mapping[str, Mapping[str, Any]] = {
    "authorize_executive_epoch": {
        "owner_method": "authorize_executive_epoch_from_owner",
        "payload_keys": set(),
    },
    "bind_executive_epoch": {
        "owner_method": "bind_executive_epoch_from_owner",
        "payload_keys": {
            "executiveEpochId",
            "rootThreadId",
            "workspaceRoot",
        },
    },
    "execute_semantic_operation": {
        "owner_method": "execute_semantic_operation",
        "payload_keys": {"request", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
        },
    },
    "execute_formal_attempt": {
        "owner_method": "formal_attempt_runtime",
        "payload_keys": {"request", "binding", "runtime"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
        },
    },
    "reconstruct": {
        "owner_method": "reconstruct",
        "payload_keys": set(),
    },
    "capture_native_material_observation": {
        "owner_method": "capture_native_material_observation",
        "payload_keys": {"observation", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
        },
    },
    "fence_mission": {
        "owner_method": "fence_mission_from_owner",
        "payload_keys": {"context", "binding"},
        "binding_keys": {"executiveEpochId"},
    },
    "record_direct_failed_executive_epoch": {
        "owner_method": "record_direct_failed_executive_epoch_from_owner",
        "payload_keys": {"executiveEpochId", "reconciliation"},
    },
}

_HOST_BRIDGE_KEYS = {"schema_version", "action", "binding", "payload"}
_HOST_BRIDGE_OUTER_BINDING_KEYS = {
    "project_id",
    "mission_id",
}
_FORMAL_ATTEMPT_REQUEST_KEYS = {
    "selected_bet_sha256",
    "correction_basis",
}
_FORMAL_ATTEMPT_RUNTIME_KEYS = {
    "release_root",
    "release_commit",
    "state_root",
    "codex_executable",
    "codex_home",
    "outer_containment_id",
    "trusted_mcp_server_ids",
    "trusted_app_ids",
    "polling_cadence_seconds",
}
def _usage_contract() -> dict[str, Any]:
    return {
        "schema_version": "tool_usage.v1",
        "tool_id": TOOL_ID,
        "status": "ok",
        "purpose": (
            "Exercise the compact semantic RH Mission console through the sole "
            "Mathematical Research application facade."
        ),
        "entrypoint": ENTRYPOINT,
        "stability": "experimental",
        "lifecycle": "noncanonical_runtime",
        "safe_first_calls": [
            {"label": "usage", "cmd": f"{ENTRYPOINT} usage --format json"},
            {
                "label": "capabilities",
                "cmd": f"{ENTRYPOINT} capabilities --format json",
            },
        ],
        "verbs": [
            {"name": "usage", "side_effects": "none"},
            {"name": "capabilities", "side_effects": "none"},
            {
                "name": "owner-genesis",
                "side_effects": (
                    "create one absent noncanonical Mission workspace from one "
                    "exact owner request"
                ),
            },
            {
                "name": "host-bridge",
                "side_effects": (
                    "Mission Host actions through the current Mission owner only"
                ),
            },
            *[
                {
                    "name": item["verb"],
                    "side_effects": (
                        "none; direct execution is blocked and only --dry-run is available"
                        if not item["read_only"]
                        else "none"
                    ),
                }
                for item in _CLI_PROJECTION["verbs"]
            ],
        ],
        "selectors": [
            {
                "name": "--workspace-root",
                "required": "all domain commands",
                "summary": (
                    "Exact existing Mission root; owner-genesis instead requires "
                    "the selected root to be absent."
                ),
            },
            {
                "name": "--project-id",
                "required": "all domain commands",
                "summary": "Expected immutable project identity.",
            },
            {
                "name": "--mission-id",
                "required": "all domain commands",
                "summary": "Expected immutable Mission identity.",
            },
            {
                "name": "--request",
                "required": "all canonical semantic operations and host-bridge",
                "summary": (
                    "Strict JSON file using the semantic request or trusted "
                    "Host bridge schema for the selected verb."
                ),
            },
            {
                "name": "--response",
                "required": "host-bridge",
                "summary": "Private response file adjacent to the Host request file.",
            },
            {
                "name": "--dry-run",
                "required": False,
                "summary": "Validate without issuing reusable authority or mutating state.",
            },
        ],
        "output_formats": ["text", "json"],
        "side_effects": {
            "writes_repo": False,
            "writes_paths": ["caller-selected owner-authorized Mission workspace only"],
            "network_access": "none",
            "canonical_effect": "none",
            "public_effect": "none",
            "provider_effect": "none",
            "supports_dry_run": True,
        },
        "restrictions": {
            "real_mission_activation": True,
            "real_mission_genesis_route": "owner-genesis",
            "disposable_initialization": False,
            "caller_supplied_actor_lease_seal_or_cas_path": False,
            "caller_supplied_identity_state_clock_hash_or_custody_fact": False,
            "strategy_ranking_or_prompt_generation": False,
            "codex_process_control": False,
            "host_bridge_is_model_capability": False,
            "host_bridge_provider_or_runtime_control": False,
            "direct_semantic_mutation": False,
            "mcp_interface": False,
            "interface_readiness_claim": False,
        },
        "examples": [
            {
                "label": "Orient to the Mission panorama",
                "cmd": (
                    f"{ENTRYPOINT} orient --workspace-root C:\\path\\to\\disposable "
                    "--project-id project.rh --mission-id mission.1 "
                    "--request C:\\path\\orient.json --format json"
                ),
            },
            {
                "label": "Preview one Strategy judgment",
                "cmd": (
                    f"{ENTRYPOINT} record-strategy --workspace-root C:\\path\\to\\disposable "
                    "--project-id project.rh --mission-id mission.1 "
                    "--request C:\\path\\strategy.json --dry-run --format json"
                ),
            },
        ],
        "errors": [
            {
                "code": "invalid_invocation",
                "meaning": "Required selectors or strict input are missing or malformed.",
            },
            {
                "code": "workspace_error",
                "meaning": "The workspace identity, integrity, or current-state check failed.",
            },
            {
                "code": "mission_host_bridge_required",
                "meaning": (
                    "Actual semantic mutation requires the Mission Host bridge "
                    "and its current Goal binding."
                ),
            },
            {
                "code": "mission_cli_operation_mismatch",
                "meaning": "The semantic request operation differs from its CLI verb.",
            },
        ],
        "docs": [
            "docs/systems/mathematical_research/Architecture.md",
            "docs/systems/mathematical_research/Subsystems/research_workspace/Architecture.md",
        ],
        "semantic_request_schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        "semantic_result_schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
        "model_projection": deep_thaw(project_model_operations()),
        "cli_projection": deep_thaw(project_cli_operations()),
        "host_bridge": {
            "schema_version": MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION,
            "actions": {
                action: {"owner_method": item["owner_method"]}
                for action, item in _HOST_BRIDGE_ACTIONS.items()
            },
            "model_visible": False,
        },
    }


def _extract_global_options(
    argv: Sequence[str],
) -> tuple[list[str], dict[str, str | None]]:
    cleaned: list[str] = []
    options: dict[str, str | None] = {
        "workspace_root": None,
        "project_id": None,
        "mission_id": None,
        "format": "text",
    }
    option_map = {
        "--workspace-root": "workspace_root",
        "--project-id": "project_id",
        "--mission-id": "mission_id",
        "--format": "format",
    }
    index = 0
    while index < len(argv):
        item = argv[index]
        if item in option_map:
            if index + 1 >= len(argv):
                raise ValueError(f"{item} requires one value")
            options[option_map[item]] = argv[index + 1]
            index += 2
            continue
        if item == "--json":
            options["format"] = "json"
            index += 1
            continue
        cleaned.append(item)
        index += 1
    if options["format"] not in {"text", "json"}:
        raise ValueError("--format must be text or json")
    return cleaned, options


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog=ENTRYPOINT,
        description="Experimental noncanonical RH Mission facade.",
    )
    subparsers = parser.add_subparsers(
        dest="verb",
        required=True,
        parser_class=_ArgumentParser,
    )
    subparsers.add_parser("usage")
    subparsers.add_parser("capabilities")
    genesis = subparsers.add_parser("owner-genesis")
    genesis.add_argument("--request", required=True)
    bridge = subparsers.add_parser("host-bridge")
    bridge.add_argument("--request", required=True)
    bridge.add_argument("--response", required=True)
    for item in _CLI_PROJECTION["verbs"]:
        command = subparsers.add_parser(item["verb"])
        command.add_argument("--request", required=True)
        if item["supports_dry_run"]:
            command.add_argument("--dry-run", action="store_true")
    return parser


def _read_file(path_value: str, *, label: str) -> bytes:
    path = Path(path_value)
    if not path.is_absolute():
        raise ValueError(f"{label} must be an absolute path")
    if path.is_symlink():
        raise ValueError(f"{label} must be one existing non-symlink file")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"{label} cannot be resolved: {exc}") from exc
    if not resolved.is_file():
        raise ValueError(f"{label} must be one existing non-symlink file")
    return resolved.read_bytes()


def _read_request(path_value: str) -> Mapping[str, Any]:
    raw = _read_file(
        path_value,
        label="--request",
    )
    try:
        return loads_strict_json_object(raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"--request is not one strict UTF-8 JSON object: {exc}") from exc


def _result(
    *,
    status: str,
    verb: str,
    summary: str,
    data: Mapping[str, Any] | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "tool_result.v1",
        "tool_id": TOOL_ID,
        "status": status,
        "verb": verb,
        "summary": summary,
        "data": dict(data or {}),
        "warnings": [],
        "errors": errors or [],
    }


def _bridge_response_path(request_value: str, response_value: str) -> Path:
    request = Path(request_value)
    response = Path(response_value)
    if not response.is_absolute():
        raise ValueError("--response must be an absolute path")
    if response.exists() or response.is_symlink():
        raise ValueError("--response must be one absent non-symlink file")
    if response.parent.resolve(strict=True) != request.resolve(strict=True).parent:
        raise ValueError("--response must be adjacent to the private Host request file")
    return response


def _emit(
    payload: Mapping[str, Any],
    output_format: str,
    *,
    response_path: Path | None = None,
) -> None:
    if response_path is not None:
        if output_format != "json":
            raise ValueError("host-bridge response transport requires JSON format")
        descriptor = os.open(
            response_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        return
    if output_format == "json":
        print(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False))
        return
    if payload.get("schema_version") == "tool_usage.v1":
        print(f"{TOOL_ID}: {payload['purpose']}")
        print("stability: experimental; lifecycle: noncanonical_runtime")
        print("verbs: " + ", ".join(item["name"] for item in payload["verbs"]))
        print(f"safe first call: {ENTRYPOINT} usage --format json")
        return
    print(f"{payload['status']}: {payload['summary']}")
    for key, value in payload.get("data", {}).items():
        print(f"{key}: {value}")
    for error in payload.get("errors", []):
        print(f"error[{error['code']}]: {error['message']}")


def _require_workspace_options(options: Mapping[str, str | None]) -> tuple[str, str, str]:
    values = (
        options["workspace_root"],
        options["project_id"],
        options["mission_id"],
    )
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError(
            "domain commands require --workspace-root, --project-id, and --mission-id"
        )
    return values  # type: ignore[return-value]


def _require_closed_mapping(
    value: Any,
    keys: set[str],
    *,
    location: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{location} has the wrong closed shape.",
        )
    return value


def _require_exact_text(value: Any, *, location: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{location} must be exact non-empty text")
    return value


def _read_owner_release_commit() -> str:
    raw = _read_file(
        str(MISSION_RELEASE_RECORD_PATH),
        label="RH Mission release record",
    )
    try:
        record = loads_strict_json_object(raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"RH Mission release record is invalid: {exc}") from exc
    if record.get("schema_version") != MISSION_RELEASE_RECORD_SCHEMA_VERSION:
        raise ValueError("RH Mission release record schema is not current")
    release_sha = _require_exact_text(
        record.get("release_sha"), location="release_record.release_sha"
    )
    if _FULL_GIT_COMMIT.fullmatch(release_sha) is None:
        raise ValueError("release_record.release_sha must be one lowercase Git commit")
    return release_sha


def _run_owner_genesis(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    request_keys = {"schema_version", "mission_id", "workspace_root", "source_commit"}
    if set(request) != request_keys:
        raise ValueError("owner genesis request has the wrong closed shape")
    if request["schema_version"] != MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION:
        raise ValueError("owner genesis request schema is not current")
    requested_mission_id = _require_exact_text(
        request["mission_id"], location="request.mission_id"
    )
    requested_workspace_root = _require_exact_text(
        request["workspace_root"], location="request.workspace_root"
    )
    source_commit = _require_exact_text(
        request["source_commit"], location="request.source_commit"
    )
    if requested_mission_id != mission_id:
        raise ValueError("owner genesis request differs from the Mission selector")
    requested_root = Path(requested_workspace_root)
    selected_root = Path(workspace_root)
    if not requested_root.is_absolute() or not selected_root.is_absolute():
        raise ValueError("owner genesis workspace root must be absolute")
    if requested_root.resolve() != selected_root.resolve():
        raise ValueError("owner genesis request differs from the workspace selector")
    if _FULL_GIT_COMMIT.fullmatch(source_commit) is None:
        raise ValueError("request.source_commit must be one lowercase Git commit")
    if _read_owner_release_commit() != source_commit:
        raise ValueError("owner genesis source commit differs from the installed release")

    canonical = load_canonical_snapshot(REPO_ROOT, source_commit=source_commit)
    if not canonical.ok or canonical.value is None:
        message = canonical.failure.message if canonical.failure is not None else "unknown failure"
        raise ValueError(f"canonical RH state could not be loaded: {message}")
    snapshot = canonical.value

    seed_raw = _read_file(
        str(REPO_ROOT / MISSION_SEED_RELATIVE_PATH),
        label="owner Mission seed",
    )
    try:
        seed = loads_strict_json_object(seed_raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"owner Mission seed is not strict UTF-8 JSON: {exc}") from exc
    try:
        genesis_seed = WorkspaceStore.validate_direct_mission_genesis_seed(
            seed,
            project_id=project_id,
            mission_id=mission_id,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"owner direct Mission seed is invalid: {exc}") from exc

    owner_command_id = f"owner-genesis:{source_commit}:{mission_id}"
    interface = MissionInterface.initialize_from_owner(
        selected_root,
        project_id=project_id,
        mission_id=mission_id,
        canonical_snapshot=snapshot,
        genesis_seed=genesis_seed,
        owner_command_id=owner_command_id,
    )
    return {
        "status": "initialized",
        "project_id": project_id,
        "mission_id": mission_id,
        "workspace_root": str(interface.workspace_root),
        "source_commit": source_commit,
    }


def _require_host_text(value: Any, *, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{location} must be a non-empty string.",
        )
    return value


def _validate_host_binding(
    binding: Any,
    *,
    action: str,
) -> Mapping[str, Any]:
    item = _HOST_BRIDGE_ACTIONS[action]
    keys = item.get("binding_keys")
    if not isinstance(keys, set):
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{action} does not accept a nested causal binding.",
        )
    value = _require_closed_mapping(binding, keys, location=f"payload.{action}.binding")
    if action in {"execute_semantic_operation", "execute_formal_attempt"}:
        for key in ("rootThreadId", "executiveEpochId"):
            _require_host_text(value[key], location=f"payload.binding.{key}")
    elif action == "capture_native_material_observation":
        for key in ("rootThreadId", "executiveEpochId"):
            _require_host_text(value[key], location=f"payload.binding.{key}")
    else:
        _require_host_text(
            value["executiveEpochId"],
            location="payload.binding.executiveEpochId",
        )
    return value


def _current_epoch_binding(
    interface: Any,
    *,
    allowed_states: frozenset[str] = frozenset({"open"}),
) -> Mapping[str, Any]:
    method = getattr(interface, "current_epoch", None)
    if not callable(method):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            "MissionInterface.current_epoch is unavailable for Host binding validation.",
            missing_owner_primitives=("current_epoch",),
        )
    current = method()
    if (
        not isinstance(current, Mapping)
        or current.get("state") not in allowed_states
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The Host action is not bound to an allowed current executive epoch.",
        )
    entry = current.get("entry")
    if not isinstance(entry, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The current executive epoch has no owner entry projection.",
        )
    executive_epoch_id = entry.get("executive_epoch_id")
    if not isinstance(executive_epoch_id, str) or not executive_epoch_id:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The current executive epoch has no owner identity.",
        )
    root_thread_id = entry.get("goal_thread_id")
    if root_thread_id is not None and (
        not isinstance(root_thread_id, str) or not root_thread_id
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The current executive epoch has an invalid Goal thread binding.",
        )
    workspace_root = entry.get("workspace_root")
    if workspace_root is not None and (
        not isinstance(workspace_root, str) or not workspace_root
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The current executive epoch has an invalid workspace binding.",
        )
    return {
        "state": current["state"],
        "rootThreadId": root_thread_id,
        "executiveEpochId": executive_epoch_id,
        "workspaceRoot": workspace_root,
    }


def _validate_current_epoch_causality(
    interface: Any,
    *,
    action: str,
    binding: Mapping[str, Any],
    semantic_operation: str | None = None,
) -> None:
    if action == "bind_executive_epoch":
        allowed_states = frozenset({"authorized", "open"})
    elif action == "record_direct_failed_executive_epoch":
        allowed_states = frozenset(
            {"authorized", "open", "closed", "mission_fenced"}
        )
    elif action == "execute_semantic_operation" and semantic_operation == "checkpoint":
        allowed_states = frozenset({"open", "closed", "mission_fenced"})
    elif action == "fence_mission":
        allowed_states = frozenset({"open", "mission_fenced"})
    else:
        allowed_states = frozenset({"open"})
    current = _current_epoch_binding(interface, allowed_states=allowed_states)
    if (
        "rootThreadId" in binding
        and current["rootThreadId"] is not None
        and binding["rootThreadId"] != current["rootThreadId"]
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Host root thread differs from the current owner epoch.",
        )
    if (
        "executiveEpochId" in binding
        and binding["executiveEpochId"] != current["executiveEpochId"]
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Host epoch identity differs from the current owner epoch.",
        )
    if (
        "workspaceRoot" in binding
        and current["workspaceRoot"] is not None
        and binding["workspaceRoot"] != current["workspaceRoot"]
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Host workspace differs from the current owner epoch.",
        )


def _validate_host_observation(
    value: Any,
    *,
    binding: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            "payload.observation must be an object.",
        )
    if value.get("rootThreadId") != binding["rootThreadId"]:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "native observation root differs from its Host causal binding.",
        )
    return value


def _validate_preview_result(
    interface: Any,
    result: Mapping[str, Any],
) -> Mapping[str, Any]:
    schema_method = getattr(interface, "semantic_preview_schema", None)
    if not callable(schema_method):
        schema_method = getattr(type(interface), "semantic_preview_schema", None)
    if not callable(schema_method):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            "MissionInterface.semantic_preview_schema is unavailable.",
            missing_owner_primitives=("semantic_preview_schema",),
        )
    schema = deep_thaw(schema_method())
    normalized = deep_thaw(result)
    violations = _schema_violations(normalized, schema, schema, "$")
    if violations:
        location, message = violations[0]
        raise MissionInterfaceError(
            "mission_operation_result_invalid",
            f"Semantic preview differs from its closed owner schema at {location}: {message}",
        )
    return normalized


def _validate_formal_attempt_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    request = _require_closed_mapping(
        payload["request"],
        _FORMAL_ATTEMPT_REQUEST_KEYS,
        location="payload.request",
    )
    selected_bet_sha256 = _require_host_text(
        request["selected_bet_sha256"],
        location="payload.request.selected_bet_sha256",
    )
    if _SHA256.fullmatch(selected_bet_sha256) is None:
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            "payload.request.selected_bet_sha256 must be one lowercase SHA-256 digest.",
        )
    correction_basis = request["correction_basis"]
    if correction_basis is not None:
        correction_basis = _require_host_text(
            correction_basis,
            location="payload.request.correction_basis",
        )

    runtime = _require_closed_mapping(
        payload["runtime"],
        _FORMAL_ATTEMPT_RUNTIME_KEYS,
        location="payload.runtime",
    )
    for key in (
        "release_root",
        "state_root",
        "codex_executable",
        "codex_home",
        "outer_containment_id",
    ):
        _require_host_text(runtime[key], location=f"payload.runtime.{key}")
    release_commit = _require_host_text(
        runtime["release_commit"],
        location="payload.runtime.release_commit",
    )
    if _FULL_GIT_COMMIT.fullmatch(release_commit) is None:
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            "payload.runtime.release_commit must be one exact lowercase Git commit.",
        )
    for key in ("trusted_mcp_server_ids", "trusted_app_ids"):
        values = runtime[key]
        if not isinstance(values, list):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                f"payload.runtime.{key} must be an exact JSON array.",
            )
        normalized = [
            _require_host_text(item, location=f"payload.runtime.{key}[{index}]")
            for index, item in enumerate(values)
        ]
        if len(normalized) != len(set(normalized)):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                f"payload.runtime.{key} contains a duplicate trusted connector.",
            )
    cadence = runtime["polling_cadence_seconds"]
    if (
        isinstance(cadence, bool)
        or not isinstance(cadence, (int, float))
        or cadence <= 0
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            "payload.runtime.polling_cadence_seconds must be a positive transport cadence.",
        )
    return {
        "request": {
            "selected_bet_sha256": selected_bet_sha256,
            "correction_basis": correction_basis,
        },
        "binding": deep_thaw(payload["binding"]),
        "runtime": deep_thaw(runtime),
    }


def _parse_host_bridge_request(
    value: Mapping[str, Any],
    *,
    project_id: str,
    mission_id: str,
) -> tuple[str, Mapping[str, Any]]:
    request = _require_closed_mapping(value, _HOST_BRIDGE_KEYS, location="request")
    if request["schema_version"] != MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION:
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            "Host bridge request schema version is unsupported.",
        )
    action = _require_host_text(request["action"], location="request.action")
    if action not in _HOST_BRIDGE_ACTIONS:
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"Unsupported Mission Host bridge action: {action!r}.",
        )
    binding = _require_closed_mapping(
        request["binding"],
        _HOST_BRIDGE_OUTER_BINDING_KEYS,
        location="request.binding",
    )
    if binding["project_id"] != project_id or binding["mission_id"] != mission_id:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Host bridge selectors differ from the exact request binding.",
        )
    raw_payload = request["payload"]
    item = _HOST_BRIDGE_ACTIONS[action]
    required = item["payload_keys"]
    optional = item.get("optional_payload_keys", set())
    if (
        not isinstance(raw_payload, Mapping)
        or not required.issubset(raw_payload)
        or set(raw_payload) - required - optional
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"payload for {action} has the wrong closed shape.",
        )
    payload = deep_thaw(raw_payload)
    if action == "authorize_executive_epoch":
        pass
    elif action == "bind_executive_epoch":
        for key in ("executiveEpochId", "rootThreadId", "workspaceRoot"):
            _require_host_text(payload[key], location=f"payload.{key}")
    elif action == "record_direct_failed_executive_epoch":
        _require_host_text(
            payload["executiveEpochId"], location="payload.executiveEpochId"
        )
        reconciliation = payload["reconciliation"]
        if (
            not isinstance(reconciliation, Mapping)
            or set(reconciliation) != {"stage", "failure_reason"}
            or reconciliation["stage"] not in {"authorization_only", "goal_runtime"}
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "payload.reconciliation must contain only the factual failure stage and reason.",
            )
        _require_host_text(
            reconciliation["failure_reason"],
            location="payload.reconciliation.failure_reason",
        )
    elif action == "execute_semantic_operation":
        causal = _validate_host_binding(
            payload["binding"], action=action
        )
        payload["request"] = deep_thaw(validate_semantic_request(payload["request"]))
        payload["binding"] = deep_thaw(causal)
    elif action == "execute_formal_attempt":
        causal = _validate_host_binding(payload["binding"], action=action)
        payload["binding"] = deep_thaw(causal)
        payload = _validate_formal_attempt_payload(payload)
    elif action == "capture_native_material_observation":
        causal = _validate_host_binding(
            payload["binding"], action=action
        )
        payload["observation"] = deep_thaw(
            _validate_host_observation(payload["observation"], binding=causal)
        )
        payload["binding"] = deep_thaw(causal)
    elif action in {
        "fence_mission",
    }:
        causal = _validate_host_binding(
            payload["binding"], action=action
        )
        if not isinstance(payload["context"], Mapping):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                f"payload.{action}.context must be an object.",
            )
        payload["binding"] = deep_thaw(causal)
    return action, payload


def _dispatch_host_bridge_attempt(
    *,
    workspace_root: str,
    project_id: str,
    mission_id: str,
    action: str,
    payload: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Run one complete owner operation against a freshly opened facade."""

    attempt_payload = deep_thaw(payload)
    interface = MissionInterface.open(workspace_root, project_id, mission_id)
    binding = attempt_payload.get("binding")
    if isinstance(binding, Mapping) and action != "capture_native_material_observation":
        _validate_current_epoch_causality(
            interface,
            action=action,
            binding=binding,
            semantic_operation=(
                attempt_payload["request"]["operation"]
                if action == "execute_semantic_operation"
                else None
            ),
        )
    elif action in {
        "bind_executive_epoch",
        "record_direct_failed_executive_epoch",
    }:
        _validate_current_epoch_causality(
            interface, action=action, binding=attempt_payload
        )
    if action == "execute_formal_attempt":
        assert isinstance(binding, Mapping)
        authority = interface._direct_epoch_authority(  # noqa: SLF001
            str(binding["executiveEpochId"])
        )
        if authority is None:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Formal execution requires the exact active direct Executive Epoch.",
            )
        runtime_payload = attempt_payload["runtime"]
        runtime = FormalAttemptRuntimeFacts(
            release_root=Path(runtime_payload["release_root"]),
            release_commit=str(runtime_payload["release_commit"]),
            state_root=Path(runtime_payload["state_root"]),
            codex_executable=Path(runtime_payload["codex_executable"]),
            codex_home=Path(runtime_payload["codex_home"]),
            outer_containment_id=str(runtime_payload["outer_containment_id"]),
            trusted_mcp_server_ids=tuple(runtime_payload["trusted_mcp_server_ids"]),
            trusted_app_ids=tuple(runtime_payload["trusted_app_ids"]),
            polling_cadence_seconds=float(
                runtime_payload["polling_cadence_seconds"]
            ),
        )
        adapter = build_formal_attempt_adapter(cas=interface._cas, runtime=runtime)  # noqa: SLF001
        control = FormalAttemptControl()
        previous_handlers: dict[int, Any] = {}

        def handle_control(signum: int, _frame: Any) -> None:
            if signum == getattr(signal, "SIGUSR2", None):
                control.request_force_stop()
            else:
                control.request_cancel()

        control_signals = [signal.SIGINT, signal.SIGTERM]
        explicit_force_signal = getattr(signal, "SIGUSR2", None)
        if explicit_force_signal is not None:
            control_signals.append(explicit_force_signal)
        try:
            for signum in control_signals:
                previous_handlers[int(signum)] = signal.getsignal(signum)
                signal.signal(signum, handle_control)
            request = attempt_payload["request"]
            result = execute_formal_attempt_operation(
                interface._store,  # noqa: SLF001
                cas=interface._cas,  # noqa: SLF001
                authority=authority,
                adapter=adapter,
                runtime=runtime,
                selected_bet_sha256=str(request["selected_bet_sha256"]),
                correction_basis=request["correction_basis"],
                lease=interface._writer_lease(),  # noqa: SLF001
                control=control,
            )
        except (FormalAttemptBridgeError, ResearchAttemptAdapterError) as exc:
            raise MissionInterfaceError(exc.code, str(exc)) from exc
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
        return result.to_payload()

    method_name = str(_HOST_BRIDGE_ACTIONS[action]["owner_method"])
    method = getattr(interface, method_name, None)
    if not callable(method):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            f"MissionInterface.{method_name} is unavailable.",
            missing_owner_primitives=(method_name,),
        )
    if action == "execute_semantic_operation":
        result = method(
            attempt_payload["request"],
            executive_epoch_id=binding["executiveEpochId"],
        )
    elif action == "capture_native_material_observation":
        result = method(
            attempt_payload["observation"],
            executive_epoch_id=binding["executiveEpochId"],
        )
    elif action == "fence_mission":
        result = method(
            attempt_payload["context"],
            executive_epoch_id=binding["executiveEpochId"],
        )
    elif action == "reconstruct":
        result = method()
    else:
        result = method(attempt_payload)
    if not isinstance(result, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_result_invalid",
            f"MissionInterface.{method_name} returned no result object.",
        )
    if action == "execute_semantic_operation":
        return deep_thaw(
            validate_semantic_result(attempt_payload["request"]["operation"], result)
        )
    return deep_thaw(result)


def _run_host_bridge(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    raw = _read_request(arguments.request)
    action, payload = _parse_host_bridge_request(
        raw, project_id=project_id, mission_id=mission_id
    )
    try:
        return _dispatch_host_bridge_attempt(
            workspace_root=workspace_root,
            project_id=project_id,
            mission_id=mission_id,
            action=action,
            payload=payload,
        )
    except sqlite3.OperationalError as exc:
        error_code = getattr(exc, "sqlite_errorcode", None)
        if not isinstance(error_code, int) or error_code & 0xFF != sqlite3.SQLITE_BUSY:
            raise
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            "Mission Store is currently busy; no automatic replay occurred. "
            "Refresh current owner state and explicitly reissue the operation only "
            "if it is still warranted.",
        ) from exc


def _run_domain_command(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    verb = arguments.verb
    dry_run = bool(getattr(arguments, "dry_run", False))
    if verb in _MUTATING_COMMANDS and not dry_run:
        raise MissionInterfaceError(
            "mission_host_bridge_required",
            "Actual semantic mutation requires host-bridge causal binding.",
        )
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    operation = operation_from_cli_verb(verb)
    request = deep_thaw(validate_semantic_request(_read_request(arguments.request)))
    if request["operation"] != operation:
        raise MissionInterfaceError(
            "mission_cli_operation_mismatch",
            "Semantic request operation differs from its CLI verb.",
        )
    interface = MissionInterface.open(workspace_root, project_id, mission_id)
    item = _CLI_ITEMS_BY_VERB[verb]
    method_name = (
        item["preview_method"]
        if dry_run
        else item["execute_method"]
    )
    method = getattr(interface, str(method_name), None)
    if not callable(method):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            f"MissionInterface.{method_name} is not integrated for GA-R1.",
            missing_owner_primitives=(str(method_name),),
        )
    result = method(request)
    if not isinstance(result, Mapping):
        raise MissionInterfaceError(
            "mission_operation_result_invalid",
            "Mission semantic operation returned no result object.",
        )
    if dry_run:
        return _validate_preview_result(interface, result)
    return deep_thaw(validate_semantic_result(operation, result))


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        raw = ["usage"]
    verb = raw[0] if raw else "usage"
    output_format = "json" if "--json" in raw else "text"
    response_path: Path | None = None

    def emit(payload: Mapping[str, Any]) -> None:
        _emit(payload, output_format, response_path=response_path)

    try:
        cleaned, options = _extract_global_options(raw)
        output_format = str(options["format"])
        arguments = _parser().parse_args(cleaned)
        verb = arguments.verb
        if verb == "host-bridge":
            response_path = _bridge_response_path(
                arguments.request,
                arguments.response,
            )
        if verb == "usage":
            emit(_usage_contract())
            return 0
        if verb == "capabilities":
            payload = _result(
                status="ok",
                verb=verb,
                summary="Reported current noncanonical Mission capabilities.",
                data=deep_thaw(project_operation_capabilities()),
            )
            emit(payload)
            return 0
        if verb == "owner-genesis":
            data = _run_owner_genesis(arguments, options)
        elif verb == "host-bridge":
            data = _run_host_bridge(arguments, options)
        else:
            data = _run_domain_command(arguments, options)
        payload = _result(
            status="ok",
            verb=verb,
            summary="Mission interface command completed.",
            data=data,
        )
        emit(payload)
        return 0
    except (MissionInterfaceError, MissionOperationContractError) as exc:
        payload = _result(
            status="error",
            verb=verb,
            summary="Mission interface command is blocked by its owner contract.",
            data={
                "stability": "experimental",
                "activation_state": "owner_genesis_and_noncanonical_runtime",
                "canonical_effect": "none",
                "mathematical_effect": "none",
            },
            errors=[
                {
                    "code": exc.code,
                    "message": str(exc),
                    "missing_owner_primitives": list(
                        getattr(exc, "missing_owner_primitives", ())
                    ),
                }
            ],
        )
        emit(payload)
        return 1
    except (TypeError, ValueError, StaleCommandError, CommandConflictError) as exc:
        payload = _result(
            status="error",
            verb=verb,
            summary="Mission interface command failed validation.",
            data={"canonical_effect": "none", "mathematical_effect": "none"},
            errors=[
                {
                    "code": "invalid_invocation",
                    "message": str(exc),
                    "retry_hint": f"Run `{ENTRYPOINT} usage --format json`.",
                }
            ],
        )
        emit(payload)
        return 2
    except (OSError, WorkspaceStoreError) as exc:
        payload = _result(
            status="error",
            verb=verb,
            summary="Mission workspace integrity failed.",
            data={"canonical_effect": "none", "mathematical_effect": "none"},
            errors=[
                {
                    "code": "workspace_error",
                    "message": str(exc),
                }
            ],
        )
        emit(payload)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
