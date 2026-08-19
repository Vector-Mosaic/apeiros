#!/usr/bin/env python3
"""Experimental CLI for the sole noncanonical RH Mission application facade."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = (
    REPO_ROOT / "systems" / "mathematical_research" / "packages" / "research_core"
)
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.context_catalog import render_native_context_handle  # noqa: E402
from research_core.mission_operation_contract import (  # noqa: E402
    MISSION_OPERATION_CONTRACT_SHA256,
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
from research_core.mission_model import validate_mission_bundle  # noqa: E402
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.validator import _schema_violations  # noqa: E402
from research_core.workspace_store import WorkspaceStoreError  # noqa: E402


TOOL_ID = "tool.mathematical_research.rh_mission"
ENTRYPOINT = "python scripts/tools/rh_mission.py"
MAX_REQUEST_BYTES = 4 * 1024 * 1024
MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_host_bridge_request.v1"
)
MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_owner_genesis_request.v1"
)
MISSION_OWNER_GENESIS_RESULT_SCHEMA_VERSION = (
    "mathematical_research.mission_owner_genesis_result.v1"
)
MISSION_RELEASE_RECORD_SCHEMA_VERSION = "wc.rh_mission_host_release.v1"
MISSION_RELEASE_RECORD_PATH = REPO_ROOT / ".vector-mosaic-rh-mission-release.json"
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
    "open_executive_epoch": {
        "owner_method": "open_executive_epoch_from_owner",
        "payload_keys": {
            "qualificationId",
            "role",
            "openingDisposition",
            "rootThreadId",
            "rootTurnId",
            "objective",
            "tokenBudget",
            "wallClockMs",
            "maxConcurrentSubagents",
            "workspaceRoot",
            "predecessorCheckpointHandle",
            "predecessorTranscriptSupplied",
            "predecessorWorkspaceSupplied",
        },
    },
    "execute_semantic_operation": {
        "owner_method": "execute_semantic_operation",
        "payload_keys": {"request", "binding"},
        "binding_keys": {
            "qualificationId",
            "role",
            "rootThreadId",
            "rootTurnId",
            "callId",
            "boundaryEventOrdinal",
        },
    },
    "mission_projection": {
        "owner_method": "mission_projection",
        "payload_keys": {"qualificationId", "role"},
    },
    "reconstruct": {
        "owner_method": "reconstruct",
        "payload_keys": {"qualificationId", "role"},
        "optional_payload_keys": {"phase"},
    },
    "capture_native_material_observation": {
        "owner_method": "capture_native_material_observation",
        "payload_keys": {"observation", "binding"},
        "binding_keys": {
            "qualificationId",
            "role",
            "rootThreadId",
            "executiveEpochHandle",
        },
    },
    "terminate_goal": {
        "owner_method": "terminate_goal_from_owner",
        "payload_keys": {"context", "binding"},
        "binding_keys": {"qualificationId", "role", "executiveEpochHandle"},
    },
    "fence_mission": {
        "owner_method": "fence_mission_from_owner",
        "payload_keys": {"context", "binding"},
        "binding_keys": {"qualificationId", "role", "executiveEpochHandle"},
    },
    "record_failed_executive_epoch": {
        "owner_method": "record_failed_executive_epoch_from_owner",
        "payload_keys": {"context", "binding"},
        "binding_keys": {"qualificationId", "role", "executiveEpochHandle"},
    },
    "build_semantic_review_manifest": {
        "owner_method": "build_semantic_review_manifest_from_owner",
        "payload_keys": {"qualificationId", "candidateCausalGraph"},
    },
}

_HOST_BRIDGE_KEYS = {"schema_version", "action", "binding", "payload"}
_HOST_BRIDGE_OUTER_BINDING_KEYS = {
    "qualification_id",
    "project_id",
    "mission_id",
}
_HOST_EXECUTIVE_ROLES = {"predecessor", "fresh_successor"}
_HOST_NONEXECUTIVE_ROLES = {"host", "preflight", "semantic_reviewer"}
_HOST_ROLES = _HOST_EXECUTIVE_ROLES | _HOST_NONEXECUTIVE_ROLES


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
                    "trusted qualification Host actions through existing Mission owners only"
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
                "required": "all six semantic operations and host-bridge",
                "summary": (
                    "Strict JSON file using the semantic request or trusted "
                    "Host bridge schema for the selected verb."
                ),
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
                "code": "preactivation_blocked",
                "meaning": "A required owning primitive is not yet implemented or qualified.",
            },
            {
                "code": "workspace_error",
                "meaning": "The workspace identity, integrity, or current-state check failed.",
            },
            {
                "code": "mission_host_bridge_required",
                "meaning": (
                    "Actual semantic mutation requires the trusted Host bridge "
                    "and its root/turn/call causal binding."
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
        "mission_operation_contract_sha256": MISSION_OPERATION_CONTRACT_SHA256,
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
    for item in _CLI_PROJECTION["verbs"]:
        command = subparsers.add_parser(item["verb"])
        command.add_argument("--request", required=True)
        if item["supports_dry_run"]:
            command.add_argument("--dry-run", action="store_true")
    return parser


def _read_bounded_file(path_value: str, *, max_bytes: int, label: str) -> bytes:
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
    size = resolved.stat().st_size
    if size > max_bytes:
        raise ValueError(f"{label} exceeds the {max_bytes}-byte limit")
    return resolved.read_bytes()


def _read_request(path_value: str) -> Mapping[str, Any]:
    raw = _read_bounded_file(
        path_value,
        max_bytes=MAX_REQUEST_BYTES,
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


def _emit(payload: Mapping[str, Any], output_format: str) -> None:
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
    raw = _read_bounded_file(
        str(MISSION_RELEASE_RECORD_PATH),
        max_bytes=256 * 1024,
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
    if set(request) != {"schema_version", "binding", "mission_bundle"}:
        raise ValueError("owner genesis request has the wrong closed shape")
    if request["schema_version"] != MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION:
        raise ValueError("owner genesis request schema is not current")
    binding = request["binding"]
    binding_keys = {
        "project_id",
        "mission_id",
        "workspace_root",
        "source_commit",
        "canonical_state_sha256",
        "mission_bundle_sha256",
        "authority_source_ref",
        "owner_command_id",
    }
    if not isinstance(binding, Mapping) or set(binding) != binding_keys:
        raise ValueError("owner genesis binding has the wrong closed shape")
    exact_binding = {
        key: _require_exact_text(binding[key], location=f"binding.{key}")
        for key in sorted(binding_keys)
    }
    if exact_binding["project_id"] != project_id or exact_binding["mission_id"] != mission_id:
        raise ValueError("owner genesis binding differs from project/Mission selectors")
    requested_root = Path(exact_binding["workspace_root"])
    selected_root = Path(workspace_root)
    if not requested_root.is_absolute() or not selected_root.is_absolute():
        raise ValueError("owner genesis workspace root must be absolute")
    if requested_root.resolve() != selected_root.resolve():
        raise ValueError("owner genesis binding differs from the workspace selector")
    if _FULL_GIT_COMMIT.fullmatch(exact_binding["source_commit"]) is None:
        raise ValueError("binding.source_commit must be one lowercase Git commit")
    for key in ("canonical_state_sha256", "mission_bundle_sha256"):
        if _SHA256.fullmatch(exact_binding[key]) is None:
            raise ValueError(f"binding.{key} must be one lowercase SHA-256")
    if _read_owner_release_commit() != exact_binding["source_commit"]:
        raise ValueError("owner genesis source commit differs from the installed release")

    canonical = load_canonical_snapshot(REPO_ROOT)
    if not canonical.ok or canonical.value is None:
        message = canonical.failure.message if canonical.failure is not None else "unknown failure"
        raise ValueError(f"canonical RH state could not be loaded: {message}")
    snapshot = canonical.value
    if snapshot.raw_sha256 != exact_binding["canonical_state_sha256"]:
        raise ValueError("owner genesis canonical state digest differs from the release")

    validated = validate_mission_bundle(request["mission_bundle"])
    if not validated.ok or validated.value is None:
        message = validated.failure.message if validated.failure is not None else "unknown failure"
        raise ValueError(f"owner Mission bundle is invalid: {message}")
    mission_bundle = validated.value
    if mission_bundle.digest_sha256 != exact_binding["mission_bundle_sha256"]:
        raise ValueError("owner genesis Mission bundle digest is invalid")
    if mission_bundle.document["project_id"] != project_id:
        raise ValueError("owner Mission bundle project differs from the selector")
    missions = [
        item for item in mission_bundle.document["missions"] if item["mission_id"] == mission_id
    ]
    if len(missions) != 1:
        raise ValueError("owner Mission bundle does not contain the selected Mission exactly once")
    authority_sources = [
        item["authority_source_ref"]
        for item in mission_bundle.document["authorizations"]
        if item["mode"] == "owner_root"
    ]
    if authority_sources != [exact_binding["authority_source_ref"]]:
        raise ValueError("owner genesis authority source differs from the Mission bundle")
    current_strategies = [
        item
        for item in mission_bundle.document["strategies"]
        if item["mission_id"] == mission_id and item["is_current"] is True
    ]
    if (
        len(current_strategies) != 1
        or current_strategies[0]["decision_capsule"]["branch_fingerprint_sha256"]
        != snapshot.normalized_digest
    ):
        raise ValueError("owner Mission Strategy is not bound to the current canonical RH state")

    expected_command_id = "owner-genesis:" + hashlib.sha256(
        canonical_json_bytes(
            {
                "project_id": project_id,
                "mission_id": mission_id,
                "workspace_root": str(selected_root.resolve()),
                "source_commit": exact_binding["source_commit"],
                "canonical_state_sha256": snapshot.raw_sha256,
                "mission_bundle_sha256": mission_bundle.digest_sha256,
                "authority_source_ref": exact_binding["authority_source_ref"],
            }
        )
    ).hexdigest()
    if exact_binding["owner_command_id"] != expected_command_id:
        raise ValueError("owner genesis command identity is not the deterministic owner binding")

    interface = MissionInterface.initialize_from_owner(
        selected_root,
        project_id=project_id,
        mission_id=mission_id,
        canonical_snapshot=snapshot,
        mission_bundle=mission_bundle,
        authority_source_ref=exact_binding["authority_source_ref"],
        owner_command_id=expected_command_id,
    )
    return {
        "schema_version": MISSION_OWNER_GENESIS_RESULT_SCHEMA_VERSION,
        "status": "initialized",
        "project_id": project_id,
        "mission_id": mission_id,
        "workspace_root": str(interface.workspace_root),
        "source_commit": exact_binding["source_commit"],
        "canonical_state_sha256": snapshot.raw_sha256,
        "canonical_state_normalized_sha256": snapshot.normalized_digest,
        "mission_bundle_sha256": mission_bundle.digest_sha256,
        "owner_command_id": expected_command_id,
        "expected_state": dict(interface.expected_state()),
        "provider_effect": "none",
        "canonical_effect": "none",
        "public_effect": "none",
        "mathematical_effect": "none",
    }


def _require_host_text(value: Any, *, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{location} must be a non-empty string.",
        )
    return value


def _require_host_role(value: Any, *, location: str, executive: bool = False) -> str:
    role = _require_host_text(value, location=location)
    allowed = _HOST_EXECUTIVE_ROLES if executive else _HOST_ROLES
    if role not in allowed:
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{location} is not an allowed Host role.",
        )
    return role


def _validate_host_binding(
    binding: Any,
    *,
    qualification_id: str,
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
    if value["qualificationId"] != qualification_id:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "inner qualification identity differs from the outer Host binding.",
        )
    role = _require_host_role(
        value["role"],
        location="payload.binding.role",
        executive=action
        in {
            "execute_semantic_operation",
            "capture_native_material_observation",
            "fence_mission",
            "record_failed_executive_epoch",
        },
    )
    if action == "execute_semantic_operation":
        for key in ("rootThreadId", "rootTurnId", "callId"):
            _require_host_text(value[key], location=f"payload.binding.{key}")
        ordinal = value["boundaryEventOrdinal"]
        if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "payload.binding.boundaryEventOrdinal must be a positive integer.",
            )
    elif action == "capture_native_material_observation":
        for key in ("rootThreadId", "executiveEpochHandle"):
            _require_host_text(value[key], location=f"payload.binding.{key}")
    else:
        if action != "terminate_goal" or role != "semantic_reviewer":
            _require_host_text(
                value["executiveEpochHandle"],
                location="payload.binding.executiveEpochHandle",
            )
        elif value["executiveEpochHandle"] is not None:
            _require_host_text(
                value["executiveEpochHandle"],
                location="payload.binding.executiveEpochHandle",
            )
    return value


def _current_epoch_binding(interface: Any) -> Mapping[str, Any]:
    method = getattr(interface, "current_epoch", None)
    if not callable(method):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            "MissionInterface.current_epoch is unavailable for Host binding validation.",
            missing_owner_primitives=("current_epoch",),
        )
    current = method()
    if not isinstance(current, Mapping) or current.get("state") != "open":
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The Host action is not bound to one open executive epoch.",
        )
    entry = current.get("entry")
    if not isinstance(entry, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The open executive epoch has no owner entry projection.",
        )
    document = entry.get("document")
    if not isinstance(document, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The open executive epoch has no owner document projection.",
        )
    try:
        handle = render_native_context_handle(
            {
                "kind": "evidence",
                "identity": entry["evidence_id"],
                "revision": entry["evidence_revision"],
                "payload_sha256": entry["evidence_payload_digest"],
            }
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The open executive epoch cannot project its canonical owner handle.",
        ) from exc
    disposition = document.get("opening_disposition")
    if disposition == "initial":
        role = "predecessor"
    elif disposition in {"adopt", "revise"}:
        role = "fresh_successor"
    else:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The open executive epoch has no supported semantic authority.",
        )
    return {
        "role": role,
        "rootThreadId": document.get("goal_thread_id"),
        "executiveEpochHandle": handle,
    }


def _validate_current_epoch_causality(
    interface: Any,
    *,
    action: str,
    binding: Mapping[str, Any],
) -> None:
    if action == "terminate_goal" and binding["role"] == "semantic_reviewer":
        return
    current = _current_epoch_binding(interface)
    if binding["role"] != current["role"]:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Host role differs from the current owner epoch.",
        )
    if "rootThreadId" in binding and binding["rootThreadId"] != current["rootThreadId"]:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Host root thread differs from the current owner epoch.",
        )
    if (
        "executiveEpochHandle" in binding
        and binding["executiveEpochHandle"] != current["executiveEpochHandle"]
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Host epoch handle differs from the current owner epoch.",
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


def _owner_operation_available(
    action: str, payload: Mapping[str, Any]
) -> str:
    method_name = str(_HOST_BRIDGE_ACTIONS[action]["owner_method"])
    capabilities = MissionInterface.capabilities()
    owner_operations = capabilities.get("owner_operations")
    if action == "execute_semantic_operation":
        operations = capabilities.get("operations")
        operation = payload["request"]["operation"]
        item = operations.get(operation) if isinstance(operations, Mapping) else None
        available = (
            isinstance(item, Mapping) and item.get("execute_method") == method_name
        )
    else:
        available = (
            isinstance(owner_operations, Mapping)
            and isinstance(owner_operations.get(method_name), Mapping)
            and owner_operations[method_name].get("available") is True
        )
    if not available:
        qualifier = (
            f" for {payload['request']['operation']}"
            if action == "execute_semantic_operation"
            else ""
        )
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            f"MissionInterface.{method_name} is not advertised{qualifier}.",
            missing_owner_primitives=(method_name,),
        )
    binding = payload.get("binding")
    needs_current_epoch = isinstance(binding, Mapping) and not (
        action == "terminate_goal" and binding.get("role") == "semantic_reviewer"
    )
    if needs_current_epoch and (
        not isinstance(owner_operations, Mapping)
        or not isinstance(owner_operations.get("current_epoch"), Mapping)
        or owner_operations["current_epoch"].get("available") is not True
    ):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            "MissionInterface.current_epoch is not advertised for Host binding validation.",
            missing_owner_primitives=("current_epoch",),
        )
    return method_name


def _validate_candidate_causal_graph(
    value: Any, *, qualification_id: str
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            "candidateCausalGraph must be an object.",
        )
    if value.get("qualification_id") != qualification_id:
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "The candidate causal graph differs from the Host qualification.",
        )
    return value


def _parse_host_bridge_request(
    value: Mapping[str, Any],
    *,
    project_id: str,
    mission_id: str,
) -> tuple[str, Mapping[str, Any], str]:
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
    qualification_id = _require_host_text(
        binding["qualification_id"], location="request.binding.qualification_id"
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
    if action == "open_executive_epoch":
        if payload["qualificationId"] != qualification_id:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "epoch qualification identity differs from the outer Host binding.",
            )
    elif action == "execute_semantic_operation":
        causal = _validate_host_binding(
            payload["binding"], qualification_id=qualification_id, action=action
        )
        payload["request"] = deep_thaw(validate_semantic_request(payload["request"]))
        payload["binding"] = deep_thaw(causal)
    elif action in {"mission_projection", "reconstruct"}:
        if payload["qualificationId"] != qualification_id:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                f"{action} qualification differs from the outer Host binding.",
            )
        _require_host_role(payload["role"], location="payload.role")
        if (
            action == "reconstruct"
            and "phase" in payload
            and payload["phase"] != "predecessor_complete"
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "reconstruction phase is unsupported.",
            )
    elif action == "capture_native_material_observation":
        causal = _validate_host_binding(
            payload["binding"], qualification_id=qualification_id, action=action
        )
        payload["observation"] = deep_thaw(
            _validate_host_observation(payload["observation"], binding=causal)
        )
        payload["binding"] = deep_thaw(causal)
    elif action in {
        "terminate_goal",
        "fence_mission",
        "record_failed_executive_epoch",
    }:
        causal = _validate_host_binding(
            payload["binding"], qualification_id=qualification_id, action=action
        )
        if not isinstance(payload["context"], Mapping):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                f"payload.{action}.context must be an object.",
            )
        payload["binding"] = deep_thaw(causal)
    else:
        if payload["qualificationId"] != qualification_id:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "semantic manifest qualification differs from the outer Host binding.",
            )
        payload["candidateCausalGraph"] = deep_thaw(
            _validate_candidate_causal_graph(
                payload["candidateCausalGraph"], qualification_id=qualification_id
            )
        )
    return action, payload, qualification_id


def _run_host_bridge(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    raw = _read_request(arguments.request)
    action, payload, _qualification_id = _parse_host_bridge_request(
        raw, project_id=project_id, mission_id=mission_id
    )
    method_name = _owner_operation_available(action, payload)
    interface = MissionInterface.open(workspace_root, project_id, mission_id)
    method = getattr(interface, method_name, None)
    if not callable(method):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            f"MissionInterface.{method_name} is unavailable.",
            missing_owner_primitives=(method_name,),
        )
    binding = payload.get("binding")
    if isinstance(binding, Mapping):
        _validate_current_epoch_causality(
            interface, action=action, binding=binding
        )
    if action == "execute_semantic_operation":
        result = method(payload["request"])
    elif action == "capture_native_material_observation":
        result = method(payload["observation"])
    elif action in {"terminate_goal", "fence_mission", "record_failed_executive_epoch"}:
        result = method(payload["context"])
    elif action in {"mission_projection", "reconstruct"}:
        result = method()
    else:
        result = method(payload)
    if not isinstance(result, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_result_invalid",
            f"MissionInterface.{method_name} returned no result object.",
        )
    if action == "execute_semantic_operation":
        return deep_thaw(
            validate_semantic_result(payload["request"]["operation"], result)
        )
    return deep_thaw(result)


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
    try:
        cleaned, options = _extract_global_options(raw)
        output_format = str(options["format"])
        arguments = _parser().parse_args(cleaned)
        verb = arguments.verb
        if verb == "usage":
            _emit(_usage_contract(), output_format)
            return 0
        if verb == "capabilities":
            payload = _result(
                status="ok",
                verb=verb,
                summary="Reported experimental preactivation capability state.",
                data=deep_thaw(project_operation_capabilities()),
            )
            _emit(payload, output_format)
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
        _emit(payload, output_format)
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
        _emit(payload, output_format)
        return 1
    except (OSError, TypeError, ValueError, WorkspaceStoreError) as exc:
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
        _emit(payload, output_format)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
