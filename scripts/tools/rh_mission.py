#!/usr/bin/env python3
"""CLI for the noncanonical RH Mission application facade."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, nullcontext
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = (
    REPO_ROOT / "systems" / "mathematical_research" / "packages" / "research_core"
)
WORKSTATION_PACKAGES_ROOT = REPO_ROOT / "systems" / "workstation_control" / "packages"
for package_root in (REPO_ROOT, PACKAGE_ROOT, WORKSTATION_PACKAGES_ROOT):
    if str(package_root) not in sys.path:
        sys.path.insert(0, str(package_root))

from research_core.mission_bridge_worker import (  # noqa: E402
    checkpoint_progress_notifier, checkpoint_response_notifier, pack_admission_gate, run_wal_lifetime, run_worker,
)
from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.scientific_target import COLLATZ, for_project  # noqa: E402
from research_core.mission_preparation import (  # noqa: E402
    CHARTER_MISSIONS,
    MISSION_ID as BSD_MISSION_ID,
    PROJECT_ID as BSD_PROJECT_ID,
)
from research_core.dot6_successor_conversion import (  # noqa: E402
    DOT6_MISSION_ID,
    DOT6_PROJECT_ID,
)
from research_core.json_support import loads_strict_json_object
from research_core.evidence_store import IntegrityFreeze
from research_core.operation_timing import (  # noqa: E402
    capture_operation_timing, native_work_projection, operation_timing_stage,
)
from research_core.mission_operation_contract import (  # noqa: E402
    MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
    MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
    MissionOperationContractError,
    operation_from_cli_verb,
    project_cli_operations,
    project_model_operations,
    project_operation_capabilities,
    validate_admission_case_request,
    validate_admission_decision_grant_request,
    validate_admission_decision_request,
    validate_admission_review_grant_request,
    validate_admission_review_request,
    validate_candidate_a1_review_grant_request,
    validate_candidate_a1_review_request,
    validate_research_read_request,
    validate_research_read_result,
    validate_semantic_request,
    validate_semantic_result,
)
from research_core.mission_interface import (  # noqa: E402
    CheckpointCommittedSourceHandoffError,
    FormalCaseDecided,
    FormalGrantLaunchPending,
    FormalGrantReferenceRejected,
    IntermediateSecondJudgmentUnneeded,
    IntermediateCaseCandidateKindIneligible, IntermediateRequestRefused,
    MissionInterface,
    MissionInterfaceError,
)
from research_core.mission_observation import validate_observation_request  # noqa: E402
from research_core.intermediate_admission import INTERMEDIATE_CLAIM_KINDS  # noqa: E402
from research_core.observability import CaptureWorkspaceObserver, EventKind, ObservationEnvironment
from research_core.mission_attempt_runtime import (  # noqa: E402
    FormalAttemptBridgeError,
    FormalAttemptControl,
    FormalAttemptRuntimeFacts,
    build_formal_attempt_adapter,
    execute_formal_attempt_operation,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.release_native_runtime import release_native_environment  # noqa: E402
from research_core.native_store import capture_native_work  # noqa: E402
from research_core.validator import _schema_violations  # noqa: E402
from research_core.workspace_paths import attest_current_principal
from research_core.workspace_store import (  # noqa: E402
    CheckpointSourceError,
    CheckpointSourceHandoffResult,
    CheckpointSourceReacquisitionError,
    CommandConflictError,
    MISSION_FENCE_DIAGNOSTIC_STAGES,
    MissionFenceStaleCommandError,
    OwnerContentStorageMaintenanceError,
    StaleCommandError,
    StaleWriterError,
    WorkspaceIntegrityError,  # noqa: F401 - exported through this loaded tool module in tests
    WorkspaceStore,
    WorkspaceStoreError,
    mission_fence_diagnostic_stage,
)
from research_core.mission_owner import MissionOwnerError, SUPPORTED_EXECUTION_PROVIDERS, owner_genesis_command_id, successor_mission_contract
from research_attempt_adapter import CodexReleaseModelBinding, ResearchAttemptAdapterError  # noqa: E402


TOOL_ID = "tool.mathematical_research.rh_mission"
ENTRYPOINT = "python3 scripts/tools/rh_mission.py"
MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_host_bridge_request.v1"
)
MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_owner_genesis_request.v1"
)
MISSION_RELEASE_RECORD_SCHEMA_VERSION = "wc.rh_mission_host_release.v1"
MISSION_RELEASE_RECORD_RELATIVE_PATH = Path(".vector-mosaic-rh-mission-release.json")
MISSION_RELEASE_RECORD_PATH = REPO_ROOT / MISSION_RELEASE_RECORD_RELATIVE_PATH
MISSION_SEED_RELATIVE_PATH = Path(
    "systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json"
)
BSD_MISSION_SEED_RELATIVE_PATH = Path(
    "systems/mathematical_research/contracts/bsd_autonomous_mission_seed.v1.json"
)
COLLATZ_MISSION_SEED_RELATIVE_PATH = Path(
    "systems/mathematical_research/contracts/collatz_autonomous_mission_seed.v1.json"
)
_ENROLLED_MISSIONS = {
    (DOT6_PROJECT_ID, DOT6_MISSION_ID): MISSION_SEED_RELATIVE_PATH,
    (BSD_PROJECT_ID, BSD_MISSION_ID): BSD_MISSION_SEED_RELATIVE_PATH,
    (COLLATZ.project_id, CHARTER_MISSIONS[COLLATZ.project_id]): COLLATZ_MISSION_SEED_RELATIVE_PATH,
}
_FULL_GIT_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CHECKPOINT_SOURCE_WARNING_CODES = frozenset(
    {
        "checkpoint_source_capture_failed_writer_reacquired",
        "checkpoint_source_operation_teardown_failed_writer_revalidated",
        "checkpoint_source_snapshot_skipped_writer_preserved",
    }
)
_CHECKPOINT_SOURCE_PRESERVED_WRITER_REASONS = frozenset(
    {
        "checkpoint_source_busy",
        "checkpoint_source_measurement_unavailable",
        "checkpoint_source_insufficient_capacity",
        "checkpoint_source_writer_release_failed",
    }
)
_CHECKPOINT_SOURCE_TEARDOWN_REASONS = frozenset(
    {
        "checkpoint_source_published",
        "checkpoint_source_capture_failed",
        *_CHECKPOINT_SOURCE_PRESERVED_WRITER_REASONS,
    }
)

_CLI_PROJECTION = deep_thaw(project_cli_operations())
_CLI_ITEMS_BY_VERB = {
    item["verb"]: item for item in _CLI_PROJECTION["verbs"]
}
_MUTATING_COMMANDS = frozenset(
    item["verb"] for item in _CLI_PROJECTION["verbs"] if not item["read_only"]
)

_HOST_BRIDGE_ACTIONS: Mapping[str, Mapping[str, Any]] = {
    "prepare_recovery_source": {
        "owner_method": "prepare_recovery_source",
        "payload_keys": {"request"},
    },
    "read_recovery_source": {
        "owner_method": "read_recovery_source",
        "payload_keys": {"request"},
    },
    "reconcile_recovery_source": {
        "owner_method": "reconcile_recovery_source",
        "payload_keys": {"request"},
    },
    "issue_participant_formal_grant": {
        "owner_method": "issue_participant_formal_grant",
        "payload_keys": {"request", "binding"},
        "optional_payload_keys": {"retained_grant"},
    },
    "execute_participant_formal": {
        "owner_method": "execute_participant_formal",
        "payload_keys": {"request", "grant", "binding"},
        "optional_payload_keys": {"operation_id"},
    },
    "open_participant_admission_case": {
        "owner_method": "open_participant_admission_case",
        "payload_keys": {"request", "binding"},
        "optional_payload_keys": {"operation_id"},
    },
    "execute_participant_formal_attempt": {
        "owner_method": "formal_attempt_runtime",
        "payload_keys": {"request", "binding", "runtime"},
        "optional_payload_keys": {"operation_id"},
    },
    "admit_participant_runtime": {
        "owner_method": "admit_participant_runtime",
        "payload_keys": set(),
        "optional_payload_keys": {"closeout", "admitted_result_digest"},
    },
    "read_organization": {
        "owner_method": "read_organization",
        "payload_keys": {"request"},
        "optional_payload_keys": {"binding"},
    },
    "execute_organization_operation": {
        "owner_method": "execute_organization_operation",
        "payload_keys": {"request", "host_action"},
        "optional_payload_keys": {"binding"},
    },
    "participant_orientation": {
        "owner_method": "participant_orientation",
        "payload_keys": {"binding"},
    },
    "original_participant_operation": {
        "owner_method": "original_participant_operation",
        "payload_keys": {"operation_id", "binding"},
    },
    "execute_participant_semantic_operation": {
        "owner_method": "execute_participant_semantic_operation",
        "payload_keys": {"request", "binding"},
        "optional_payload_keys": {"participant_query_context", "operation_id"},
    },
    "execute_participant_research_read": {
        "owner_method": "execute_participant_research_read",
        "payload_keys": {"request", "binding", "participant_query_context"},
    },
    "share_participant_files": {
        "owner_method": "share_participant_files",
        "payload_keys": {"request", "binding", "workspace_root", "operation_id"},
    },
    "capture_participant_material_observation": {
        "owner_method": "capture_participant_material_observation",
        "payload_keys": {"observation", "binding"},
    },
    "validate_semantic_request": {
        "owner_method": "validate_semantic_request",
        "payload_keys": {"request"},
        "optional_payload_keys": {"participant"},
    },
    "authorize_executive_epoch": {
        "owner_method": "authorize_executive_epoch_from_owner",
        "payload_keys": {"expected_cut"},
    },
    "validate_suspended_epoch_cut": {
        "owner_method": "validate_suspended_epoch_cut_from_owner",
        "payload_keys": {
            "expected_cut",
            "executiveEpochId",
            "rootThreadId",
            "workspaceRoot",
        },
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
        "optional_payload_keys": {"root_query_context"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
        },
    },
    "execute_research_read": {
        "owner_method": "execute_research_read",
        "payload_keys": {"request", "binding", "research_query_context"},
        "binding_keys": {"rootThreadId", "executiveEpochId", "callerThreadId", "parentThreadId", "depth"},
    },
    "issue_candidate_a1_review_grant": {
        "owner_method": "issue_candidate_a1_review_grant",
        "payload_keys": {"request", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
            "childThreadId",
            "parentThreadId",
            "depth",
        },
    },
    "execute_candidate_a1_review": {
        "owner_method": "execute_candidate_a1_review",
        "payload_keys": {"request", "grant", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
            "callerThreadId",
            "parentThreadId",
            "depth",
            "turnId",
        },
    },
    "open_complete_claim_admission_case": {
        "owner_method": "open_complete_claim_admission_case",
        "payload_keys": {"request", "binding"},
        "binding_keys": {"rootThreadId", "executiveEpochId"},
    },
    "issue_admission_review_grant": {
        "owner_method": "issue_admission_review_grant",
        "payload_keys": {"request", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
            "childThreadId",
            "parentThreadId",
            "depth",
        },
    },
    "issue_admission_decision_grant": {
        "owner_method": "issue_admission_decision_grant",
        "payload_keys": {"request", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
            "childThreadId",
            "parentThreadId",
            "depth",
        },
    },
    "execute_admission_review": {
        "owner_method": "execute_admission_review",
        "payload_keys": {"request", "grant", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
            "callerThreadId",
            "parentThreadId",
            "depth",
            "turnId",
        },
    },
    "execute_admission_decision": {
        "owner_method": "execute_admission_decision",
        "payload_keys": {"request", "grant", "binding"},
        "binding_keys": {
            "rootThreadId",
            "executiveEpochId",
            "callerThreadId",
            "parentThreadId",
            "depth",
            "turnId",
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
        "optional_payload_keys": {"selected_readback_handles"},
    },
    "host_snapshot": {
        "owner_method": "host_snapshot",
        "payload_keys": set(),
        "optional_payload_keys": {"canonical_source", "read_source"},
    },
    "observe_mission": {
        "owner_method": "observe_mission",
        "payload_keys": {"request", "cursor_mac_key"},
        "optional_payload_keys": {"canonical_source", "read_source"},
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
def _usage_contract(project_id: str = DOT6_PROJECT_ID) -> dict[str, Any]:
    target = for_project(project_id)
    mission_id = next(mission for project, mission in _ENROLLED_MISSIONS if project == target.project_id)
    selectors = f"--project-id {target.project_id} --mission-id {mission_id}"
    return {
        "schema_version": "tool_usage.v1",
        "tool_id": TOOL_ID,
        "status": "ok",
        "purpose": (
            f"Use the Mathematical Research console for the {target.title}. "
            "Select the scientific project for this usage display with --project-id."
        ),
        "entrypoint": ENTRYPOINT,
        "stability": "experimental",
        "lifecycle": "noncanonical_runtime",
        "safe_first_calls": [
            {"label": "usage", "cmd": f"{ENTRYPOINT} usage --project-id {target.project_id} --format json"},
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
                "name": "owner-initialize-scientific-context",
                "side_effects": "install or verify the opening Context of a fresh BSD or Collatz Mission",
            },
            {
                "name": "host-wal-lifetime",
                "side_effects": "keep the local SQLite log open for the lifetime of the Host",
            },
            {
                "name": "host-bridge-worker",
                "side_effects": "Host-only worker dispatching the same validated requests",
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
                "required": "all canonical semantic, Host bridge, and owner operations",
                "summary": (
                    "Strict JSON file using the selected semantic, trusted Host "
                    "bridge, or private owner schema."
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
            "writes_paths": [
                "caller-selected owner-authorized Mission workspace only",
            ],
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
                    f"{ENTRYPOINT} orient --workspace-root /path/to/mission-store "
                    f"{selectors} --request /path/to/orient.json --format json"
                ),
            },
            {
                "label": "Preview one Strategy judgment",
                "cmd": (
                    f"{ENTRYPOINT} record-strategy --workspace-root /path/to/mission-store "
                    f"{selectors} --request /path/to/strategy.json --dry-run --format json"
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
            "docs/architecture.md",
            "docs/reproducing.md",
        ],
        "semantic_request_schema_version": MISSION_SEMANTIC_REQUEST_SCHEMA_VERSION,
        "semantic_result_schema_version": MISSION_SEMANTIC_RESULT_SCHEMA_VERSION,
        "model_projection_project_id": target.project_id,
        "model_projection": deep_thaw(project_model_operations(project_id=target.project_id)),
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
    subparsers.add_parser("owner-initialize-scientific-context").add_argument("--request", required=True)
    bridge = subparsers.add_parser("host-bridge")
    bridge.add_argument("--request", required=True)
    bridge.add_argument("--response", required=True)
    worker = subparsers.add_parser("host-bridge-worker")
    worker.add_argument("--runtime-dir", required=True)
    worker.add_argument("--parent-pid", required=True, type=int)
    wal = subparsers.add_parser("host-wal-lifetime")
    wal.add_argument("--parent-pid", required=True, type=int)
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
    warnings: list[dict[str, Any]] | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "tool_result.v1",
        "tool_id": TOOL_ID,
        "status": status,
        "verb": verb,
        "summary": summary,
        "data": dict(data or {}),
        "warnings": warnings or [],
        "errors": errors or [],
    }


def _workspace_error_type_details(exc: Exception) -> dict[str, str]:
    """Keep a closed owner subtype after the transient bridge response is removed."""
    if not isinstance(exc, WorkspaceStoreError):
        return {}
    known_types = {
        WorkspaceStoreError, WorkspaceIntegrityError, StaleWriterError,
        StaleCommandError, CommandConflictError, OwnerContentStorageMaintenanceError,
    }
    return {"owner_error_type": type(exc).__name__ if type(exc) in known_types else "WorkspaceStoreError"}


def _mission_fence_error_details(exc: Exception) -> list[dict[str, str]]:
    """Preserve fixed diagnostic facts in the existing error-code projection."""

    stage = getattr(exc, "_mission_fence_stage", None)
    if not isinstance(stage, str) or stage not in MISSION_FENCE_DIAGNOSTIC_STAGES:
        return []
    codes = [f"mission_fence_stage_{stage}"]
    for error_type, category in (
        (MissionOwnerError, "mission_owner"),
        (MissionInterfaceError, "mission_interface"),
        (StaleCommandError, "stale_command"),
        (CommandConflictError, "command_conflict"),
        (StaleWriterError, "stale_writer"),
        (WorkspaceIntegrityError, "workspace_integrity"),
        (WorkspaceStoreError, "workspace_store"),
        (TypeError, "type"),
        (ValueError, "value"),
        (OSError, "os"),
    ):
        if isinstance(exc, error_type):
            codes.append(f"mission_fence_error_{category}")
            break
    if isinstance(exc, MissionFenceStaleCommandError):
        if (
            isinstance(exc.diagnostic_code, str)
            and exc.diagnostic_code in MissionFenceStaleCommandError.CODES
        ):
            codes.append(exc.diagnostic_code)
    if isinstance(exc, MissionOwnerError) and isinstance(exc.code, str) and exc.code in {
        "mission_contract_invalid",
        "successor_mission_contract_invalid",
        "mission_lifecycle_invalid",
    }:
        codes.append(f"mission_fence_{exc.code}")
    return [
        {"code": code, "message": "Safe Mission fence failure diagnostic."}
        for code in codes
    ]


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


def _read_release_record_commit(record_path: Path) -> str:
    raw = _read_file(
        str(record_path),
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


def _read_release_commit(release_root: Path) -> str:
    return _read_release_record_commit(
        release_root / MISSION_RELEASE_RECORD_RELATIVE_PATH
    )


def _read_owner_release_commit() -> str:
    return _read_release_record_commit(MISSION_RELEASE_RECORD_PATH)


def _require_store_root6_digest(value: Any, *, location: str) -> str:
    digest = _require_exact_text(value, location=location)
    if _SHA256.fullmatch(digest) is None:
        raise ValueError(f"{location} must be one lowercase SHA-256")
    return digest


def _run_owner_genesis(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    request_keys = {"schema_version", "mission_id", "workspace_root", "source_commit"}
    optional_request_keys = {"execution_policy_selection"}
    if not (request_keys <= set(request) <= (request_keys | optional_request_keys)):
        raise ValueError("owner genesis request has the wrong closed shape")
    if request["schema_version"] != MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION:
        raise ValueError("owner genesis request schema is not current")
    selection = None
    if "execution_policy_selection" in request:
        raw_selection = request["execution_policy_selection"]
        if not isinstance(raw_selection, Mapping):
            raise ValueError("request.execution_policy_selection must be an object")
        selection = raw_selection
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

    if (project_id, mission_id) not in _ENROLLED_MISSIONS:
        raise ValueError("no owner genesis seed is installed for this project and Mission")
    canonical = load_canonical_snapshot(
        REPO_ROOT, project_id=project_id, source_commit=source_commit,
    )
    if not canonical.ok or canonical.value is None:
        message = canonical.failure.message if canonical.failure is not None else "unknown failure"
        raise ValueError(f"canonical state for {project_id} could not be loaded: {message}")
    snapshot = canonical.value

    seed_raw = _read_file(
        str(REPO_ROOT / _ENROLLED_MISSIONS[(project_id, mission_id)]),
        label="owner Mission seed",
    )
    try:
        seed = loads_strict_json_object(seed_raw)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError(f"owner Mission seed is not strict UTF-8 JSON: {exc}") from exc
    owner_command_id = owner_genesis_command_id(source_commit, mission_id, selection)
    if selection is not None:
        try:
            contract = successor_mission_contract(
                project_id=project_id,
                execution_policy_selection=selection,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"owner genesis execution_policy_selection is invalid: {exc}") from exc
        if not isinstance(seed.get("mission"), dict):
            raise ValueError("owner Mission seed is missing its mission object")
        seed["mission"]["execution_policy"] = deep_thaw(contract["execution_policy"])
    try:
        genesis_seed = WorkspaceStore.validate_direct_mission_genesis_seed(
            seed,
            project_id=project_id,
            mission_id=mission_id,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"owner direct Mission seed is invalid: {exc}") from exc

    from research_core.native_store_readiness import read_native_index_readiness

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
        "native_index": read_native_index_readiness(interface._store),
    }


def _is_strictly_relative_release_path(path_text: str) -> bool:
    if not path_text or path_text.startswith("/") or "\\" in path_text:
        return False
    return not any(part in {"", ".", ".."} for part in path_text.split("/"))


def _read_owner_model_profile() -> Mapping[str, Any]:
    """Reuse the installed Host's actual profile/native/catalog validator.

    This local read does not execute Codex or contact a provider. A profile is
    release intent and mechanical input evidence, never model acceptance.
    """
    wrapper = REPO_ROOT / "systems/workstation_control/services/rh-mission-host/dist/model-runtime-profile.js"
    try:
        completed = subprocess.run(
            ["/usr/bin/node", str(wrapper), "--release-root", str(REPO_ROOT)],
            capture_output=True, check=False, timeout=30,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("installed Host model profile read timed out without a Store or provider effect") from exc
    if completed.returncode or len(completed.stdout) > (1 << 20):
        raise ValueError("installed Host model profile validation failed; inspect its release-owned profile/catalog/native receipt")
    value = loads_strict_json_object(completed.stdout)
    raw_profile = value.get("profile")
    profile_version = raw_profile.get("schema_version") if isinstance(raw_profile, Mapping) else None
    host_root = REPO_ROOT / "systems/workstation_control/services/rh-mission-host"
    if profile_version == "workstation_control.rh_model_runtime_profile.v3":
        if not isinstance(raw_profile, Mapping):
            raise ValueError("model profile reader returned an invalid v3 profile")
        provider = raw_profile.get("provider")
        if not isinstance(provider, str) or provider not in SUPPORTED_EXECUTION_PROVIDERS:
            raise ValueError("model profile reader returned an unsupported v3 provider")
        outer_keys = {
            "schema_version", "release_root", "release_sha", "profile_path",
            "profile_sha256", "profile", "native_runtime", "scope",
        }
        if provider == "openai" or "catalog" in value:
            outer_keys.add("catalog")
        _require_closed_mapping(value, outer_keys, location="Host profile read")
        if (value.get("schema_version") != "workstation_control.rh_model_runtime_profile_read.v1"
                or value.get("release_root") != str(REPO_ROOT)
                or value.get("release_sha") != _read_owner_release_commit()):
            raise ValueError("model profile reader returned another installed release")
        expected_runtime = SUPPORTED_EXECUTION_PROVIDERS[provider]
        base_profile_keys = {
            "schema_version", "provider", "runtime", "model",
            "reasoning_effort", "helper_reasoning_effort", "native_cli_version",
        }
        provider_profile_keys = (
            {"catalog_relative_path", "catalog_sha256"}
            if provider == "openai"
            else {"agy_cli_relative_path", "agy_cli_sha256"}
        )
        optional_profile_keys = {"peer_runtime"} if "peer_runtime" in raw_profile else set()
        profile = _require_closed_mapping(
            raw_profile,
            base_profile_keys | provider_profile_keys | optional_profile_keys,
            location="Host profile read.profile",
        )
        native = _require_closed_mapping(
            value["native_runtime"],
            {"cli_path", "version", "receipt_path", "receipt_sha256"},
            location="Host profile read.native_runtime",
        )
        rel_path_key = "catalog_relative_path" if provider == "openai" else "agy_cli_relative_path"
        for key in ("provider", "runtime", "model", "reasoning_effort",
                    "helper_reasoning_effort", "native_cli_version", rel_path_key):
            _require_exact_text(profile[key], location="Host profile read.profile." + key)
        if not _is_strictly_relative_release_path(profile[rel_path_key]):
            raise ValueError("model profile reader returned an unsafe release-relative path")
        _require_store_root6_digest(value["profile_sha256"], location="Host profile read digest")
        _require_store_root6_digest(native["receipt_sha256"], location="Host profile read digest")
        supported_efforts_v3 = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"}
        if (profile["runtime"] != expected_runtime
                or profile["reasoning_effort"] not in supported_efforts_v3
                or profile["helper_reasoning_effort"] not in supported_efforts_v3
                or value["scope"] != "immutable_release_inputs_and_runtime_receipt_not_model_acceptance"
                or value["profile_path"] != str(host_root / "assets/model-runtime-profile.v3.json")
                or native["version"] != profile["native_cli_version"]):
            raise ValueError("model profile reader returned inconsistent release-owned input identities")
        if provider == "openai":
            catalog = _require_closed_mapping(value["catalog"], {"path", "sha256"}, location="Host profile read.catalog")
            _require_store_root6_digest(profile["catalog_sha256"], location="Host profile read digest")
            _require_store_root6_digest(catalog["sha256"], location="Host profile read digest")
            if (catalog["path"] != str(REPO_ROOT / profile["catalog_relative_path"])
                    or catalog["sha256"] != profile["catalog_sha256"]
                    or native["cli_path"] != str(host_root / "runtime/codex")
                    or native["receipt_path"] != str(host_root / "runtime/runtime-identity.json")):
                raise ValueError("model profile reader returned inconsistent release-owned input identities")
        else:
            if "catalog" in value and value["catalog"] is not None:
                raise ValueError("model profile reader returned inconsistent release-owned input identities")
            _require_store_root6_digest(profile["agy_cli_sha256"], location="Host profile read digest")
            expected_agy_cli = REPO_ROOT / profile["agy_cli_relative_path"]
            expected_receipts = {
                str(expected_agy_cli.parent / "runtime-identity.json"),
                str(host_root / "runtime/runtime-identity.json"),
            }
            if (native["cli_path"] != str(expected_agy_cli)
                    or native["receipt_path"] not in expected_receipts):
                raise ValueError("model profile reader returned inconsistent release-owned input identities")
        if "peer_runtime" in profile:
            raw_peer = profile["peer_runtime"]
            if not isinstance(raw_peer, Mapping):
                raise ValueError("model profile reader returned an invalid peer_runtime object")
            peer_provider = raw_peer.get("provider")
            if not isinstance(peer_provider, str) or peer_provider not in SUPPORTED_EXECUTION_PROVIDERS:
                raise ValueError("model profile reader returned an unsupported peer_runtime provider")
            peer_base_keys = {"provider", "runtime", "model", "reasoning_effort", "native_cli_version"}
            peer_provider_keys = (
                {"catalog_relative_path", "catalog_sha256"}
                if peer_provider == "openai"
                else {"agy_cli_relative_path", "agy_cli_sha256"}
            )
            peer = _require_closed_mapping(
                raw_peer,
                peer_base_keys | peer_provider_keys,
                location="Host profile read.profile.peer_runtime",
            )
            peer_rel_key = "catalog_relative_path" if peer_provider == "openai" else "agy_cli_relative_path"
            peer_sha_key = "catalog_sha256" if peer_provider == "openai" else "agy_cli_sha256"
            for key in ("provider", "runtime", "model", "reasoning_effort", "native_cli_version", peer_rel_key):
                _require_exact_text(peer[key], location="Host profile read.profile.peer_runtime." + key)
            _require_store_root6_digest(peer[peer_sha_key], location="Host profile read peer digest")
            if (peer["runtime"] != SUPPORTED_EXECUTION_PROVIDERS[peer_provider]
                    or peer["reasoning_effort"] not in supported_efforts_v3
                    or not _is_strictly_relative_release_path(peer[peer_rel_key])):
                raise ValueError("model profile reader returned inconsistent peer_runtime identities")
        return value

    _require_closed_mapping(value, {"schema_version", "release_root", "release_sha", "profile_path",
        "profile_sha256", "profile", "catalog", "native_runtime", "scope"}, location="Host profile read")
    if (value.get("schema_version") != "workstation_control.rh_model_runtime_profile_read.v1"
            or value.get("release_root") != str(REPO_ROOT)
            or value.get("release_sha") != _read_owner_release_commit()):
        raise ValueError("model profile reader returned another installed release")
    explicit_helper = profile_version == "workstation_control.rh_model_runtime_profile.v2"
    profile = _require_closed_mapping(value["profile"], {"schema_version", "provider", "model", "reasoning_effort",
        "native_cli_version", "catalog_relative_path", "catalog_sha256"}
        | ({"helper_reasoning_effort"} if explicit_helper else set()), location="Host profile read.profile")
    catalog = _require_closed_mapping(value["catalog"], {"path", "sha256"}, location="Host profile read.catalog")
    native = _require_closed_mapping(value["native_runtime"], {"cli_path", "version", "receipt_path", "receipt_sha256"},
                                     location="Host profile read.native_runtime")
    for key in ("provider", "model", "reasoning_effort", "native_cli_version", "catalog_relative_path",
                *(("helper_reasoning_effort",) if explicit_helper else ())):
        _require_exact_text(profile[key], location="Host profile read.profile." + key)
    for digest in (value["profile_sha256"], profile["catalog_sha256"], catalog["sha256"], native["receipt_sha256"]):
        _require_store_root6_digest(digest, location="Host profile read digest")
    supported_efforts = {"low", "medium", "high", "xhigh", "max", "ultra"}
    if (profile["schema_version"] not in {"workstation_control.rh_model_runtime_profile.v1", "workstation_control.rh_model_runtime_profile.v2"}
            or profile["reasoning_effort"] not in supported_efforts
            or (explicit_helper and profile["helper_reasoning_effort"] not in supported_efforts)
            or value["scope"] != "immutable_release_inputs_and_runtime_receipt_not_model_acceptance"
            or value["profile_path"] != str(host_root / f"assets/model-runtime-profile.v{2 if explicit_helper else 1}.json")
            or catalog["path"] != str(REPO_ROOT / profile["catalog_relative_path"])
            or catalog["sha256"] != profile["catalog_sha256"]
            or native["cli_path"] != str(host_root / "runtime/codex")
            or native["receipt_path"] != str(host_root / "runtime/runtime-identity.json")
            or native["version"] != profile["native_cli_version"]):
        raise ValueError("model profile reader returned inconsistent release-owned input identities")
    return value


def _formal_model_binding(runtime_payload: Mapping[str, Any]) -> CodexReleaseModelBinding:
    """Derive formal execution inputs from the installed owner, never a model."""
    read = _read_owner_model_profile()
    if (runtime_payload["release_root"] != read["release_root"]
            or runtime_payload["release_commit"] != read["release_sha"]
            or runtime_payload["codex_executable"] != read["native_runtime"]["cli_path"]):
        raise ValueError("formal Attempt runtime differs from the executing release model profile")
    return CodexReleaseModelBinding(
        release_root=read["release_root"], release_commit=read["release_sha"],
        profile_path=read["profile_path"], profile_sha256=read["profile_sha256"],
        model=read["profile"]["model"], reasoning_effort=read["profile"]["reasoning_effort"],
        catalog_path=read["catalog"]["path"], catalog_sha256=read["catalog"]["sha256"],
        **({"helper_reasoning_effort": read["profile"]["helper_reasoning_effort"]}
           if "helper_reasoning_effort" in read["profile"] else {}),
    )


def _run_owner_scientific_context_initialization(
    arguments: argparse.Namespace, options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    if project_id in CHARTER_MISSIONS:
        from research_core.opening_science import initialize_fresh_opening_science

        fields = {"schema_version", "project_id", "mission_id", "workspace_root", "source_commit"}
        root = Path(workspace_root)
        if (set(request) not in (fields, fields | {"execution_policy_selection"})
            or ("execution_policy_selection" in request and not isinstance(request["execution_policy_selection"], Mapping))
            or request["schema_version"] != "mathematical_research.fresh_opening_science_request.v1"
            or request["project_id"] != project_id or request["mission_id"] != mission_id or mission_id != CHARTER_MISSIONS[project_id]
            or not root.is_absolute() or Path(request["workspace_root"]) != root
            or _read_owner_release_commit() != request["source_commit"]):
            raise ValueError("fresh scientific initialization differs from the selected Mission, Store or installed release")
        return initialize_fresh_opening_science(repo_root=REPO_ROOT, workspace_root=root, source_commit=request["source_commit"],
                                              project_id=project_id, selection=request.get("execution_policy_selection"))
    raise ValueError("The portable fresh scientific opening requires a supported project charter (BSD or Collatz).")


def _require_host_text(value: Any, *, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{location} must be a non-empty string.",
        )
    return value


def _validate_host_store_cut(value: Any, *, location: str) -> Mapping[str, Any]:
    cut = _require_closed_mapping(
        value,
        {
            "project_commit",
            "current_root_digest",
            "transition_head_digest",
            "canonical_authority_digest",
        },
        location=location,
    )
    project_commit = cut["project_commit"]
    if (
        isinstance(project_commit, bool)
        or not isinstance(project_commit, int)
        or project_commit < 0
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{location}.project_commit must be a nonnegative integer.",
        )
    for key in ("current_root_digest", "canonical_authority_digest"):
        digest = cut[key]
        if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                f"{location}.{key} must be one lowercase SHA-256 digest.",
            )
    transition = cut["transition_head_digest"]
    if transition is not None and (
        not isinstance(transition, str) or _SHA256.fullmatch(transition) is None
    ):
        raise MissionInterfaceError(
            "mission_host_bridge_request_invalid",
            f"{location}.transition_head_digest must be null or one lowercase SHA-256 digest.",
        )
    return deep_thaw(cut)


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
    if action in {
        "execute_semantic_operation",
        "execute_formal_attempt",
        "open_complete_claim_admission_case",
    }:
        for key in ("rootThreadId", "executiveEpochId"):
            _require_host_text(value[key], location=f"payload.binding.{key}")
    elif action in {
        "issue_candidate_a1_review_grant",
        "issue_admission_review_grant",
        "issue_admission_decision_grant",
    }:
        for key in (
            "rootThreadId",
            "executiveEpochId",
            "childThreadId",
            "parentThreadId",
        ):
            _require_host_text(value[key], location=f"payload.binding.{key}")
        if value["depth"] != 1:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Delegated grants require one authenticated direct child.",
            )
    elif action in {
        "execute_candidate_a1_review",
        "execute_admission_review",
        "execute_admission_decision",
    }:
        for key in (
            "rootThreadId",
            "executiveEpochId",
            "callerThreadId",
            "parentThreadId",
            "turnId",
        ):
            _require_host_text(value[key], location=f"payload.binding.{key}")
        if value["depth"] != 1:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Delegated specialist calls require one authenticated direct child.",
            )
    elif action == "execute_research_read":
        for key in ("rootThreadId", "executiveEpochId", "callerThreadId", "parentThreadId"):
            _require_host_text(value[key], location=f"payload.binding.{key}")
        depth = value["depth"]
        if (type(depth) is not int or depth < 1
            or value["callerThreadId"] in {value["rootThreadId"], value["parentThreadId"]}
            or (depth == 1 and value["parentThreadId"] != value["rootThreadId"])
            or (depth > 1 and value["parentThreadId"] == value["rootThreadId"])):
            raise MissionInterfaceError("mission_host_bridge_binding_mismatch", "Research read caller lineage is inconsistent.")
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


_PARTICIPANT_BRIDGE_ACTIONS = frozenset({
    "admit_participant_runtime", "read_organization", "execute_organization_operation",
    "participant_orientation", "original_participant_operation",
    "execute_participant_semantic_operation", "execute_participant_research_read",
    "capture_participant_material_observation", "share_participant_files",
    "issue_participant_formal_grant", "execute_participant_formal",
    "open_participant_admission_case",
    "execute_participant_formal_attempt",
})


class _UndispatchedParticipantRequest(MissionOperationContractError):
    """The participant semantic request failed shape validation before owner dispatch."""


def _validate_recovery_source_cut(value: Any) -> Mapping[str, Any]:
    cut = _require_closed_mapping(
        value, {"project_commit", "root_digest", "canonical_authority_digest", "source_root_identity"},
        location="recovery_cut",
    )
    if type(cut["project_commit"]) is not int or not 0 <= cut["project_commit"] < 1 << 53:
        raise MissionInterfaceError("mission_host_bridge_request_invalid", "Recovery cut commit is invalid.")
    for key in ("root_digest", "canonical_authority_digest", "source_root_identity"):
        if not isinstance(cut[key], str) or _SHA256.fullmatch(cut[key]) is None:
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Recovery cut identity is invalid.")
    return cut


def _validate_participant_bridge_payload(
    action: str, payload: dict[str, Any],
) -> None:
    """Validate transport shape; the Core checks fresh authority at admission."""
    from research_core.mission_organization import HOST_SUPERVISION_OPERATIONS
    if action == "admit_participant_runtime":
        closeout = payload.get("closeout", False)
        digest = payload.get("admitted_result_digest")
        if (type(closeout) is not bool or (closeout and (not isinstance(digest, str) or _SHA256.fullmatch(digest) is None))
                or (not closeout and "admitted_result_digest" in payload)):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "End-stage runtime admission requires its explicit exact result digest.")
    if "binding" in payload:
        binding = _require_closed_mapping(
            payload["binding"],
            {"participant_id", "execution_id", "native_thread_id"},
            location="payload.binding",
        )
        for key, value in binding.items():
            _require_host_text(value, location=f"payload.binding.{key}")
        payload["binding"] = deep_thaw(binding)
    if action == "execute_organization_operation":
        if type(payload["host_action"]) is not bool:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid", "host_action must be a boolean.",
            )
        if payload["host_action"] == ("binding" in payload):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Organization execution requires either authenticated participant binding or the private Host route.",
            )
        request = _require_closed_mapping(
            payload["request"], {"operation_id", "operation", "input"},
            location="payload.request",
        )
        for key in ("operation_id", "operation"):
            _require_host_text(request[key], location=f"payload.request.{key}")
        if request["operation"] in HOST_SUPERVISION_OPERATIONS and not payload["host_action"]:
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Automatic supervision is Host-only.")
        if not isinstance(request["input"], Mapping):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization input must be an object.")
    elif action == "read_organization":
        request = payload["request"]
        if isinstance(request, Mapping) and request.get("mode") == "authorize_communication":
            if (set(request) - {"include_formal_correspondence"} != {"mode", "kind", "id", "effect"}
                or request["kind"] not in {"participant", "responsibility"}
                or request["effect"] not in {"communicate", "attention", "inspect"}
                or "binding" not in payload):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Communication authorization requires an exact authenticated target and effect.")
            if "include_formal_correspondence" in request and (
                request["include_formal_correspondence"] is not True or request["effect"] != "communicate"
            ):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Formal correspondence capture requires an authenticated send.")
            _require_host_text(request["id"], location="payload.request.id")
            return
        if isinstance(request, Mapping) and request.get("mode") == "formal_correspondence_outcome":
            _require_closed_mapping(request, {"mode", "correspondence"}, location="payload.request")
            correspondence = request["correspondence"]
            if ("binding" in payload or not isinstance(correspondence, Mapping)
                or set(correspondence) - {"scope"} != {"sender", "sent_at"}
                or ("scope" in correspondence and not isinstance(correspondence["scope"], Mapping))):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Formal correspondence outcome requires the private Host's original message reference.")
            sender = _require_closed_mapping(correspondence["sender"], {"participant_id", "execution_id", "native_thread_id"},
                                             location="payload.request.correspondence.sender")
            for key, value in sender.items():
                _require_host_text(value, location=f"payload.request.correspondence.sender.{key}")
            _require_host_text(correspondence["sent_at"], location="payload.request.correspondence.sent_at")
            return
        if isinstance(request, Mapping) and request.get("mode") == "decision_delivery":
            # The Host reads one journal window for routing. A participant
            # instead authenticates a personal research_decisions selection.
            size, after = request.get("page_size", 12), request.get("after")
            if ("binding" in payload or set(request) - {"mode", "since", "after", "page_size"}
                    or ("since" not in request and len(request) != 1)
                    or ("since" in request and (type(request["since"]) is not int
                                                 or not 0 <= request["since"] < 1 << 53))
                    or type(size) is not int or not 1 <= size <= 200
                    or (after is not None and (not isinstance(after, list) or len(after) != 2
                                               or not all(isinstance(v, str) and v for v in after)))):
                raise MissionInterfaceError(
                    "mission_host_bridge_request_invalid",
                    "Decision delivery requires a private Host cut or a bounded update since an earlier cut.",
                )
            return
        if (not isinstance(request, Mapping) or "mode" not in request
            or set(request) - {"mode", "kind", "id", "revision", "after", "page_size", "participant_id", "request", "action", "materials", "for_operation", "known_proof_progress", "focus"}
            or request["mode"] not in {"read", "list", "usage", "inspect", "workspace_binding",
                                       "original_operation", "a1_visible_source", "execution_authority", "prepare_operation", "prepare_host_operation", "mission_execution", "authorize_execution_control", "calculation_materials"}):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization read has an invalid closed shape.")
        if "focus" in request and (
            request["mode"] != "list" or request.get("kind") not in ("research_decisions", "research_coverage")
            or "binding" not in payload or not isinstance(request["focus"], Mapping)
            or set(request) - {"mode", "kind", "focus", "after", "page_size"}
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "A focus requires a bound research_decisions or research_coverage list and an object of filters.",
            )
        if "known_proof_progress" in request:
            from research_core.proof_stage import valid_proof_progress_key
            if request["mode"] != "mission_execution" or not valid_proof_progress_key(request["known_proof_progress"]):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Proof progress reuse requires an exact private Mission execution key.")
        if "for_operation" in request:
            if request["mode"] != "usage" or set(request) != {"mode", "for_operation"}:
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Targeted organization usage selects exactly one operation name.")
            _require_host_text(request["for_operation"], location="payload.request.for_operation")
        if request["mode"] == "calculation_materials":
            if set(request) != {"mode", "materials"} or "binding" not in payload or not isinstance(request["materials"], list):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Calculation materials require exact selections and actual participant binding.")
            for index, material in enumerate(request["materials"]):
                if not isinstance(material, Mapping) or set(material) not in ({"reference", "identity"}, {"reference", "identity", "include_text"}):
                    raise MissionInterfaceError("mission_host_bridge_request_invalid", "Calculation material has an invalid closed shape.")
                for key in ("reference", "identity"):
                    _require_host_text(material[key], location=f"payload.request.materials[{index}].{key}")
                if "include_text" in material and type(material["include_text"]) is not bool:
                    raise MissionInterfaceError("mission_host_bridge_request_invalid", "Calculation material include_text must be a boolean.")
        elif request["mode"] in {"workspace_binding", "mission_execution"}:
            if set(request) - {"mode", "known_proof_progress"} or "binding" in payload:
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "This is a private Host owner read.")
        elif request["mode"] in {"original_operation", "a1_visible_source", "execution_authority"}:
            if set(request) != {"mode", "id"} or "binding" in payload:
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "This lookup requires an exact private Host read.")
            _require_host_text(request["id"], location="payload.request.id")
        elif request["mode"] in {"prepare_operation", "prepare_host_operation"}:
            private = request["mode"] == "prepare_host_operation"
            if set(request) != {"mode", "request"} or private == ("binding" in payload):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization preflight requires its exact authority.")
            proposed = _require_closed_mapping(request["request"], {"operation_id", "operation", "input"},
                                               location="payload.request.request")
            for key in ("operation_id", "operation"):
                _require_host_text(proposed[key], location=f"payload.request.request.{key}")
            if private != (proposed["operation"] in HOST_SUPERVISION_OPERATIONS):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Host preflight is for automatic supervision only.")
            if not isinstance(proposed["input"], Mapping):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization input must be an object.")
        elif request["mode"] == "authorize_execution_control":
            if (set(request) != {"mode", "id", "action"} or "binding" not in payload
                or request["action"] not in {"poll", "write", "interrupt", "terminate", "readOperation"}):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Execution control authorization requires an exact authenticated target and action.")
            _require_host_text(request["id"], location="payload.request.id")
        if "action" in request and request["mode"] != "authorize_execution_control":
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization control action is only valid for execution authorization.")
        if "request" in request and request["mode"] not in {"prepare_operation", "prepare_host_operation"}:
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Nested operations belong only to organization preflight.")
        if "materials" in request and request["mode"] != "calculation_materials":
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Material selections belong only to calculation-material reads.")
        if "participant_id" in request:
            if request["mode"] != "inspect":
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Exact participant filtering belongs only to scoped inspection.")
            _require_host_text(request["participant_id"], location="payload.request.participant_id")
    elif action == "original_participant_operation":
        _require_host_text(payload["operation_id"], location="payload.operation_id")
    elif action == "execute_participant_semantic_operation":
        if "operation_id" in payload:
            _require_host_text(payload["operation_id"], location="payload.operation_id")
        try:
            validated_request = validate_semantic_request(payload["request"], participant=True)
        except MissionOperationContractError as exc:
            if exc.code != "mission_operation_request_invalid":
                raise
            raise _UndispatchedParticipantRequest(exc.code, exc.location, exc.message) from exc
        payload["request"] = deep_thaw(validated_request)
        if payload["request"]["operation"] == "checkpoint":
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Participant scientific operations do not terminate a global Executive Epoch.",
            )
    elif action == "execute_participant_research_read":
        payload["request"] = deep_thaw(validate_research_read_request(payload["request"]))
    elif action == "share_participant_files":
        _require_host_text(payload["operation_id"], location="payload.operation_id")
        root = _require_host_text(payload["workspace_root"], location="payload.workspace_root")
        if not Path(root).is_absolute():
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Expected the trusted absolute participant workspace.")
    elif action == "capture_participant_material_observation":
        if not isinstance(payload["observation"], Mapping):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Participant observation must be an object.")
    elif action == "execute_participant_formal_attempt":
        if "operation_id" in payload:
            _require_host_text(payload["operation_id"], location="payload.operation_id")
        payload.update(_validate_formal_attempt_payload(payload))
    elif action in {"issue_participant_formal_grant", "execute_participant_formal", "open_participant_admission_case"}:
        if "operation_id" in payload:
            _require_host_text(payload["operation_id"], location="payload.operation_id")
        if not isinstance(payload["request"], Mapping):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Participant formal request must be an object.")
        if action == "execute_participant_formal" and not isinstance(payload["grant"], Mapping):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Participant formal grant must be an object.")
        if "retained_grant" in payload and not isinstance(payload["retained_grant"], Mapping):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Retained formal grant must be an object.")
    if "participant_query_context" in payload:
        query = payload["participant_query_context"]
        if (not isinstance(query, Mapping) or set(query) != {"cursor_mac_key"}
            or not isinstance(query["cursor_mac_key"], str)
            or _SHA256.fullmatch(query["cursor_mac_key"]) is None):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Private participant query context has an invalid closed shape.")


def _parse_host_bridge_request(
    value: Mapping[str, Any],
    *,
    project_id: str,
    mission_id: str,
) -> tuple[str, Mapping[str, Any]]:
    optional_keys = {"include_owner_stage_timings", "include_owner_failure_diagnostic"}
    request_keys = _HOST_BRIDGE_KEYS | (
        optional_keys.intersection(value) if isinstance(value, Mapping) else set()
    )
    request = _require_closed_mapping(value, request_keys, location="request")
    for key in sorted(optional_keys):
        if type(request.get(key, False)) is not bool:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                f"request.{key} must be a boolean.",
            )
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
    if action in {"prepare_recovery_source", "read_recovery_source", "reconcile_recovery_source"}:
        recovery = _require_closed_mapping(
            payload["request"], {"operation_id", "mission_id", "expected_release_sha", "expected_workspace_root_identity", "protected_cut", "protected_position"},
            location="payload.request",
        )
        _require_host_text(recovery["operation_id"], location="payload.request.operation_id")
        if recovery["mission_id"] != mission_id:
            raise MissionInterfaceError("mission_host_bridge_binding_mismatch", "Recovery source Mission differs from bridge binding.")
        if (not isinstance(recovery["expected_release_sha"], str)
            or _FULL_GIT_COMMIT.fullmatch(recovery["expected_release_sha"]) is None
            or not isinstance(recovery["expected_workspace_root_identity"], str)
            or _SHA256.fullmatch(recovery["expected_workspace_root_identity"]) is None):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Recovery source requires exact selected release and workspace identities.")
        if recovery["protected_cut"] is not None:
            cut = _validate_recovery_source_cut(recovery["protected_cut"])
            if cut["source_root_identity"] != recovery["expected_workspace_root_identity"]:
                raise MissionInterfaceError("mission_host_bridge_binding_mismatch", "Protected cut belongs to another workspace.")
        if recovery["protected_position"] is not None:
            position = _require_closed_mapping(
                recovery["protected_position"], {"project_commit", "root_digest", "source_root_identity"},
                location="payload.request.protected_position",
            )
            if (type(position["project_commit"]) is not int or not 0 <= position["project_commit"] < 1 << 53
                or not isinstance(position["root_digest"], str) or _SHA256.fullmatch(position["root_digest"]) is None
                or position["source_root_identity"] != recovery["expected_workspace_root_identity"]):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Protected historical position has an invalid exact binding.")
            if recovery["protected_cut"] is not None and any(recovery["protected_cut"][key] != value for key, value in position.items()):
                raise MissionInterfaceError("mission_host_bridge_binding_mismatch", "Protected recovery cut and historical position disagree.")
    elif action in _PARTICIPANT_BRIDGE_ACTIONS:
        _validate_participant_bridge_payload(action, payload)
    elif action == "authorize_executive_epoch":
        payload["expected_cut"] = _validate_host_store_cut(
            payload["expected_cut"], location="payload.expected_cut"
        )
    elif action == "validate_suspended_epoch_cut":
        payload["expected_cut"] = _validate_host_store_cut(
            payload["expected_cut"], location="payload.expected_cut"
        )
        for key in ("executiveEpochId", "rootThreadId", "workspaceRoot"):
            _require_host_text(payload[key], location=f"payload.{key}")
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
    elif action == "validate_semantic_request":
        participant = payload.get("participant", False)
        if type(participant) is not bool:
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "payload.participant must be boolean.")
        payload["request"] = deep_thaw(validate_semantic_request(payload["request"], participant=participant))
    elif action == "execute_semantic_operation":
        causal = _validate_host_binding(
            payload["binding"], action=action
        )
        payload["request"] = deep_thaw(validate_semantic_request(payload["request"]))
        payload["binding"] = deep_thaw(causal)
        if "root_query_context" in payload:
            query_context = payload["root_query_context"]
            if (
                not isinstance(query_context, Mapping)
                or set(query_context) != {"cursor_mac_key"}
                or not isinstance(query_context["cursor_mac_key"], str)
                or _SHA256.fullmatch(query_context["cursor_mac_key"]) is None
            ):
                raise MissionInterfaceError(
                    "mission_host_bridge_request_invalid",
                    "Private root query context has an invalid closed shape.",
                )
            payload["root_query_context"] = deep_thaw(query_context)
    elif action == "open_complete_claim_admission_case":
        causal = _validate_host_binding(payload["binding"], action=action)
        payload["request"] = deep_thaw(
            validate_admission_case_request(payload["request"])
        )
        payload["binding"] = deep_thaw(causal)
    elif action == "issue_candidate_a1_review_grant":
        causal = _validate_host_binding(payload["binding"], action=action)
        payload["request"] = deep_thaw(
            validate_candidate_a1_review_grant_request(payload["request"])
        )
        if payload["request"]["child_thread_id"] != causal["childThreadId"]:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Candidate A1 review grant target differs from the authenticated child.",
            )
        if causal["parentThreadId"] != causal["rootThreadId"]:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Candidate A1 reviewer is not a direct child of the root executive.",
            )
        payload["binding"] = deep_thaw(causal)
    elif action in {
        "issue_admission_review_grant",
        "issue_admission_decision_grant",
    }:
        causal = _validate_host_binding(payload["binding"], action=action)
        validator = (
            validate_admission_review_grant_request
            if action == "issue_admission_review_grant"
            else validate_admission_decision_grant_request
        )
        payload["request"] = deep_thaw(validator(payload["request"]))
        if payload["request"]["child_thread_id"] != causal["childThreadId"]:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Admission grant target differs from the authenticated child.",
            )
        if causal["parentThreadId"] != causal["rootThreadId"]:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Admission actor is not a direct child of the root executive.",
            )
        payload["binding"] = deep_thaw(causal)
    elif action == "execute_research_read":
        causal = _validate_host_binding(payload["binding"], action=action)
        payload["request"] = deep_thaw(validate_research_read_request(payload["request"]))
        payload["binding"] = deep_thaw(causal)
        query_context = payload["research_query_context"]
        if (not isinstance(query_context, Mapping)
            or set(query_context) != {"cursor_mac_key"}
            or not isinstance(query_context["cursor_mac_key"], str)
            or _SHA256.fullmatch(query_context["cursor_mac_key"]) is None):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Private research query context has an invalid closed shape.")
        payload["research_query_context"] = deep_thaw(query_context)
    elif action == "execute_candidate_a1_review":
        causal = _validate_host_binding(payload["binding"], action=action)
        if causal["parentThreadId"] != causal["rootThreadId"]:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Candidate A1 reviewer is not a direct child of the root executive.",
            )
        payload["request"] = deep_thaw(
            validate_candidate_a1_review_request(payload["request"])
        )
        if not isinstance(payload["grant"], Mapping):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "payload.grant must be the exact Candidate A1 review grant.",
            )
        payload["grant"] = deep_thaw(payload["grant"])
        payload["binding"] = deep_thaw(causal)
    elif action in {"execute_admission_review", "execute_admission_decision"}:
        causal = _validate_host_binding(payload["binding"], action=action)
        if causal["parentThreadId"] != causal["rootThreadId"]:
            raise MissionInterfaceError(
                "mission_host_bridge_binding_mismatch",
                "Admission caller is not a direct child of the root executive.",
            )
        validator = (
            validate_admission_review_request
            if action == "execute_admission_review"
            else validate_admission_decision_request
        )
        payload["request"] = deep_thaw(validator(payload["request"]))
        if not isinstance(payload["grant"], Mapping):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "payload.grant must be the exact Admission grant.",
            )
        payload["grant"] = deep_thaw(payload["grant"])
        payload["binding"] = deep_thaw(causal)
    elif action == "observe_mission":
        if (
            not isinstance(payload["cursor_mac_key"], str)
            or _SHA256.fullmatch(payload["cursor_mac_key"]) is None
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Private observation cursor context is invalid.",
            )
        try:
            payload["request"] = validate_observation_request(payload["request"])
        except (ValueError, TypeError) as exc:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Private observation request is invalid.",
            ) from exc
    elif action == "reconstruct" and "selected_readback_handles" in payload:
        handles = payload["selected_readback_handles"]
        if (
            not isinstance(handles, list)
            or any(
                not isinstance(handle, str)
                or not handle.strip()
                or handle != handle.strip()
                for handle in handles
            )
            or len(handles) != len(set(handles))
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "reconstruct selected_readback_handles must be unique exact strings.",
            )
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
    if action in {"host_snapshot", "observe_mission"} and "read_source" in payload:
        if payload["read_source"] != "sealed_fixture" or "canonical_source" not in payload:
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Private sealed fixture reads require the fixed read source and exact canonical byte source.",
            )
    if action in {"host_snapshot", "observe_mission"} and "canonical_source" in payload:
        source = payload["canonical_source"]
        if (
            not isinstance(source, Mapping)
            or set(source) != {"repo_root", "release_sha"}
            or not isinstance(source["repo_root"], str)
            or not source["repo_root"]
            or not Path(source["repo_root"]).is_absolute()
            or not isinstance(source["release_sha"], str)
            or _FULL_GIT_COMMIT.fullmatch(source["release_sha"]) is None
            or Path(source["repo_root"]).name != source["release_sha"]
            or Path(source["repo_root"]) != Path(source["repo_root"]).resolve()
        ):
            raise MissionInterfaceError(
                "mission_host_bridge_request_invalid",
                "Private canonical byte source requires one exact selected release root and identity.",
            )
        payload["canonical_source"] = deep_thaw(source)
    return action, payload


def _dispatch_host_bridge_attempt(
    *,
    workspace_root: str,
    project_id: str,
    mission_id: str,
    action: str,
    payload: Mapping[str, Any],
    observer: CaptureWorkspaceObserver | None = None,
    failure_stage: dict[str, str] | None = None,
    checkpoint_source_acquired: Callable[[Mapping[str, Any]], None] | None = None,
    checkpoint_source_cancelled: Callable[[], bool] | None = None,
    checkpoint_source_progress: Callable[[str, int, int], None] | None = None,
    checkpoint_source_finalized: Callable[
        [str, int, CheckpointSourceHandoffResult], None
    ] | None = None,
    recovery_source_acquired: Callable[[Mapping[str, Any]], None] | None = None,
    recovery_source_finalized: Callable[[Mapping[str, Any]], None] | None = None,
) -> Mapping[str, Any]:
    """Run one complete owner operation against a freshly opened facade."""

    attempt_payload = deep_thaw(payload)
    # This capability belongs only to the supervisor-bound child. It has no
    # representation in the tool request, payload or durable operation.
    pack_gate = pack_admission_gate()
    if pack_gate is not None and not (
        action == "share_participant_files" and isinstance(attempt_payload.get("request"), Mapping)
        and attempt_payload["request"].get("operation") == "pack_files"
    ):
        raise MissionInterfaceError("mission_host_bridge_request_invalid",
                                    "Deferred writer admission is restricted to packing workspace files.")
    if (action in {"prepare_recovery_source", "read_recovery_source", "reconcile_recovery_source"}
        and attempt_payload["request"]["expected_release_sha"] != _read_owner_release_commit()):
        raise MissionInterfaceError(
            "mission_host_bridge_binding_mismatch",
            "Recovery source request differs from the executing installed release.",
        )
    read_setup = action in {
        "execute_research_read", "execute_participant_research_read",
        "read_organization", "participant_orientation", "original_participant_operation",
        "read_recovery_source",
    } or (
        action in {"execute_semantic_operation", "execute_participant_semantic_operation"}
        and attempt_payload["request"]["operation"] in {"retrieve", "orient"}
    ) or (action == "share_participant_files" and isinstance(attempt_payload["request"], Mapping)
          and attempt_payload["request"].get("operation") in ("unpack_files", "pack_files"))
    with ExitStack() as setup_scope:
        if failure_stage is not None:
            failure_stage["stage"] = "owner_open"
        if action in {"host_snapshot", "observe_mission"} and "canonical_source" in attempt_payload:
            source = attempt_payload["canonical_source"]
            # Only the validated private operator payload selects this mode.
            # The transport binds its root-owned fixture record; the model has
            # no path/mode selector and Store retains sealed-image safeguards.
            opener = (MissionInterface.open_sealed_read_only
                      if attempt_payload.get("read_source") == "sealed_fixture"
                      else MissionInterface.open)
            interface = opener(
                workspace_root, project_id, mission_id,
                canonical_repo_root=source["repo_root"],
            )
        else:
            with operation_timing_stage("owner_open"), mission_fence_diagnostic_stage(
                "owner_open" if action == "fence_mission" else None
            ):
                opened = (MissionInterface.open_read_setup if read_setup else MissionInterface.open)(
                    workspace_root,
                    project_id,
                    mission_id,
                    **(
                        {
                            "observer": observer,
                            "observation_environment": ObservationEnvironment.PROD,
                        }
                        if observer is not None
                        else {}
                    ),
                )
                interface = setup_scope.enter_context(opened) if read_setup else opened
        if failure_stage is not None:
            failure_stage["stage"] = "host_binding"
        binding = attempt_payload.get("binding")
        if (isinstance(binding, Mapping)
            and action != "capture_native_material_observation"
            and action not in _PARTICIPANT_BRIDGE_ACTIONS):
            with operation_timing_stage("host_binding"), mission_fence_diagnostic_stage(
                "host_binding" if action == "fence_mission" else None
            ):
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
    if failure_stage is not None:
        failure_stage["stage"] = "owner_execution"
    if action in {"execute_formal_attempt", "execute_participant_formal_attempt"}:
        assert isinstance(binding, Mapping)
        def execute_attempt() -> Mapping[str, Any]:
            authority = (
                interface._participant_authority(binding)  # noqa: SLF001
                if action == "execute_participant_formal_attempt"
                else interface._direct_epoch_authority(str(binding["executiveEpochId"]))  # noqa: SLF001
            )
            if authority is None:
                raise MissionInterfaceError(
                    "mission_host_bridge_binding_mismatch",
                    "Formal execution requires the exact current authenticated research authority.",
                )
            runtime_payload = attempt_payload["runtime"]
            runtime = FormalAttemptRuntimeFacts(
                model_binding=_formal_model_binding(runtime_payload),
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
                adapter = build_formal_attempt_adapter(  # noqa: SLF001
                    cas=interface._cas,
                    runtime=runtime,
                )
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

        if action == "execute_participant_formal_attempt":
            return interface._execute_participant_effect(  # noqa: SLF001
                "participant_formal_attempt",
                {"request": attempt_payload["request"], "runtime": attempt_payload["runtime"]},
                binding=binding, operation_id=attempt_payload.get("operation_id"),
                execute=execute_attempt,
            )
        return execute_attempt()

    method_name = str(_HOST_BRIDGE_ACTIONS[action]["owner_method"])
    method = getattr(interface, method_name, None)
    if not callable(method):
        raise MissionInterfaceError(
            "mission_operation_unavailable",
            f"MissionInterface.{method_name} is unavailable.",
            missing_owner_primitives=(method_name,),
        )
    if action == "prepare_recovery_source":
        result = method(attempt_payload["request"], **{
            key: callback for key, callback in (
                ("recovery_source_acquired", recovery_source_acquired),
                ("recovery_source_cancelled", checkpoint_source_cancelled),
                ("recovery_source_progress", checkpoint_source_progress),
                ("recovery_source_finalized", recovery_source_finalized),
            ) if callback is not None
        })
    elif action in {"read_recovery_source", "reconcile_recovery_source"}:
        result = method(attempt_payload["request"])
    elif action == "admit_participant_runtime":
        result = method(**{key: attempt_payload[key] for key in ("closeout", "admitted_result_digest") if key in attempt_payload})
    elif action == "read_organization":
        result = method(attempt_payload["request"], binding=binding)
    elif action == "execute_organization_operation":
        result = method(
            attempt_payload["request"], binding=binding,
            host_action=attempt_payload["host_action"],
        )
    elif action == "participant_orientation":
        result = method(binding=binding)
    elif action == "original_participant_operation":
        result = method(attempt_payload["operation_id"], binding=binding)
    elif action == "issue_participant_formal_grant":
        result = method(attempt_payload["request"], binding=binding,
                        **({"retained_grant": attempt_payload["retained_grant"]} if "retained_grant" in attempt_payload else {}))
    elif action == "open_participant_admission_case":
        result = method(attempt_payload["request"], binding=binding,
                        **({"operation_id": attempt_payload["operation_id"]} if "operation_id" in attempt_payload else {}))
    elif action == "execute_participant_formal":
        result = method(attempt_payload["request"], grant=attempt_payload["grant"], binding=binding,
                        **({"operation_id": attempt_payload["operation_id"]} if "operation_id" in attempt_payload else {}))
    elif action in {"execute_participant_semantic_operation", "execute_participant_research_read"}:
        participant_options: dict[str, Any] = {"binding": binding}
        if "operation_id" in attempt_payload:
            participant_options["operation_id"] = attempt_payload["operation_id"]
        if "participant_query_context" in attempt_payload:
            participant_options["participant_query_context"] = attempt_payload["participant_query_context"]
        with operation_timing_stage("semantic_dispatch"):
            result = method(attempt_payload["request"], **participant_options)
    elif action == "share_participant_files":
        result = method(attempt_payload["request"], binding=binding, workspace_root=attempt_payload["workspace_root"],
                        operation_id=attempt_payload["operation_id"],
                        **({"admit_pack": pack_gate} if pack_gate is not None else {}))
    elif action == "capture_participant_material_observation":
        try:
            result = method(attempt_payload["observation"], binding=binding)
        except (WorkspaceIntegrityError, IntegrityFreeze) as exc:
            raise MissionInterfaceError(
                "mission_shared_integrity_failure",
                "Participant material capture detected shared Store/CAS integrity loss.",
            ) from exc
    elif action == "execute_semantic_operation":
        owner_options: dict[str, Any] = {
            "executive_epoch_id": binding["executiveEpochId"],
        }
        if "root_query_context" in attempt_payload:
            owner_options["root_query_context"] = attempt_payload["root_query_context"]
        if attempt_payload["request"]["operation"] == "checkpoint":
            for name, callback in (
                ("checkpoint_source_acquired", checkpoint_source_acquired),
                ("checkpoint_source_cancelled", checkpoint_source_cancelled),
                ("checkpoint_source_progress", checkpoint_source_progress),
                ("checkpoint_source_finalized", checkpoint_source_finalized),
            ):
                if callback is not None:
                    owner_options[name] = callback
        with operation_timing_stage("semantic_dispatch"):
            result = method(attempt_payload["request"], **owner_options)
    elif action == "open_complete_claim_admission_case":
        result = method(
            attempt_payload["request"],
            executive_epoch_id=binding["executiveEpochId"],
        )
    elif action == "issue_candidate_a1_review_grant":
        owner_binding = {
            "project_id": project_id,
            "mission_id": mission_id,
            "executive_epoch_id": binding["executiveEpochId"],
            "root_thread_id": binding["rootThreadId"],
            "actual_child_thread_id": binding["childThreadId"],
            "actual_parent_thread_id": binding["parentThreadId"],
            "actual_depth": binding["depth"],
        }
        result = method(
            attempt_payload["request"],
            binding=owner_binding,
        )
    elif action in {
        "issue_admission_review_grant",
        "issue_admission_decision_grant",
    }:
        owner_binding = {
            "project_id": project_id,
            "mission_id": mission_id,
            "executive_epoch_id": binding["executiveEpochId"],
            "root_thread_id": binding["rootThreadId"],
            "actual_child_thread_id": binding["childThreadId"],
            "actual_parent_thread_id": binding["parentThreadId"],
            "actual_depth": binding["depth"],
        }
        result = method(
            attempt_payload["request"],
            binding=owner_binding,
        )
    elif action == "execute_research_read":
        owner_binding = {
            "project_id": project_id, "mission_id": mission_id,
            "executive_epoch_id": binding["executiveEpochId"],
            "root_thread_id": binding["rootThreadId"],
            "actual_child_thread_id": binding["callerThreadId"],
            "actual_parent_thread_id": binding["parentThreadId"],
            "actual_depth": binding["depth"],
        }
        result = method(
            attempt_payload["request"], binding=owner_binding,
            research_query_context=attempt_payload["research_query_context"],
        )
    elif action == "execute_candidate_a1_review":
        owner_binding = {
            "project_id": project_id,
            "mission_id": mission_id,
            "executive_epoch_id": binding["executiveEpochId"],
            "root_thread_id": binding["rootThreadId"],
            "actual_child_thread_id": binding["callerThreadId"],
            "actual_parent_thread_id": binding["parentThreadId"],
            "actual_depth": binding["depth"],
        }
        result = method(
            attempt_payload["request"],
            grant=attempt_payload["grant"],
            binding=owner_binding,
        )
    elif action in {"execute_admission_review", "execute_admission_decision"}:
        owner_binding = {
            "project_id": project_id,
            "mission_id": mission_id,
            "executive_epoch_id": binding["executiveEpochId"],
            "root_thread_id": binding["rootThreadId"],
            "actual_child_thread_id": binding["callerThreadId"],
            "actual_parent_thread_id": binding["parentThreadId"],
            "actual_depth": binding["depth"],
        }
        result = method(
            attempt_payload["request"],
            grant=attempt_payload["grant"],
            binding=owner_binding,
        )
    elif action == "capture_native_material_observation":
        try:
            result = method(
                attempt_payload["observation"],
                executive_epoch_id=binding["executiveEpochId"],
            )
        except (WorkspaceIntegrityError, IntegrityFreeze) as exc:
            raise MissionInterfaceError(
                "mission_shared_integrity_failure",
                "Native material capture detected shared Store/CAS integrity loss.",
            ) from exc
    elif action == "fence_mission":
        with mission_fence_diagnostic_stage("owner"):
            result = method(
                attempt_payload["context"],
                executive_epoch_id=binding["executiveEpochId"],
            )
    elif action == "observe_mission":
        result = method(
            attempt_payload["request"],
            cursor_mac_key=attempt_payload["cursor_mac_key"],
        )
    elif action in {"reconstruct", "host_snapshot"}:
        if "selected_readback_handles" in attempt_payload:
            result = method(
                selected_readback_handles=attempt_payload[
                    "selected_readback_handles"
                ]
            )
        else:
            result = method()
    else:
        result = method(attempt_payload)
    if not isinstance(result, Mapping):
        raise MissionInterfaceError(
            "mission_host_bridge_result_invalid",
            f"MissionInterface.{method_name} returned no result object.",
        )
    if action in {"execute_semantic_operation", "execute_participant_semantic_operation"}:
        return deep_thaw(
            validate_semantic_result(attempt_payload["request"]["operation"], result)
        )
    if action == "execute_research_read":
        return deep_thaw(validate_research_read_result(result))
    if action == "execute_participant_research_read":
        from research_core.mission_operation_contract import validate_participant_research_read_result
        return deep_thaw(validate_participant_research_read_result(result))
    return deep_thaw(result)


def _checkpoint_source_capture_warning(
    observer: CaptureWorkspaceObserver,
) -> dict[str, Any] | None:
    matching = tuple(
        event
        for event in observer.events
        if event.kind is EventKind.BACKUP_CHANGED
        and event.attributes.get("status") in _CHECKPOINT_SOURCE_WARNING_CODES
    )
    if not matching:
        return None
    if len(matching) != 1:
        return None
    attributes = matching[0].attributes
    warning_code = attributes.get("status")
    reason_code = attributes.get("reason_code")
    database_bytes = attributes.get("byte_count")
    duration_seconds = attributes.get("duration_seconds")
    reason_code_valid = (
        warning_code == "checkpoint_source_capture_failed_writer_reacquired"
        and reason_code in {"checkpoint_source_capture_failed", "checkpoint_source_cancelled"}
    ) or (
        warning_code == "checkpoint_source_snapshot_skipped_writer_preserved"
        and reason_code in _CHECKPOINT_SOURCE_PRESERVED_WRITER_REASONS
    ) or (
        warning_code
        == "checkpoint_source_operation_teardown_failed_writer_revalidated"
        and reason_code in _CHECKPOINT_SOURCE_TEARDOWN_REASONS
    )
    nullable_measurement = warning_code == (
        "checkpoint_source_snapshot_skipped_writer_preserved"
    ) or (
        warning_code
        == "checkpoint_source_operation_teardown_failed_writer_revalidated"
        and reason_code in _CHECKPOINT_SOURCE_PRESERVED_WRITER_REASONS
    )
    database_measurement_valid = (
        database_bytes is None and nullable_measurement
    ) or (
        isinstance(database_bytes, int)
        and not isinstance(database_bytes, bool)
        and 0 < database_bytes < 1 << 53
    )
    if (
        not isinstance(warning_code, str)
        or warning_code not in _CHECKPOINT_SOURCE_WARNING_CODES
        or not isinstance(reason_code, str)
        or not reason_code_valid
        or not database_measurement_valid
        or isinstance(duration_seconds, bool)
        or not isinstance(duration_seconds, (int, float))
        or not math.isfinite(float(duration_seconds))
        or duration_seconds < 0
    ):
        return None
    handoff_elapsed_ms = int(round(float(duration_seconds) * 1000))
    if handoff_elapsed_ms < 0 or handoff_elapsed_ms >= 1 << 53:
        return None
    capacity_keys = (
        "capacity_required_bytes", "capacity_available_bytes", "capacity_reserve_bytes",
    )
    capacity = {key: attributes.get(key) for key in capacity_keys}
    capacity_skip = reason_code == "checkpoint_source_insufficient_capacity"
    if capacity_skip:
        if (
            type(database_bytes) is not int
            or any(type(value) is not int or not 0 <= value < 1 << 53 for value in capacity.values())
            or capacity["capacity_reserve_bytes"] != 2 * 1024 ** 3
            or capacity["capacity_required_bytes"] != database_bytes + capacity["capacity_reserve_bytes"]
            or capacity["capacity_available_bytes"] >= capacity["capacity_required_bytes"]
        ):
            return None
    elif any(key in attributes for key in capacity_keys):
        return None
    result = {
        "code": warning_code,
        "reason_code": reason_code,
        "database_bytes": database_bytes,
        "handoff_elapsed_ms": handoff_elapsed_ms,
    }
    if capacity_skip:
        result.update(capacity)
    return result


def _checkpoint_source_handoff_receipt(
    checkpoint_id: str,
    project_commit: int,
    handoff: CheckpointSourceHandoffResult,
) -> dict[str, Any]:
    """Project the private owner result, never optional events or process exit."""
    if (not isinstance(checkpoint_id, str) or not checkpoint_id
            or type(project_commit) is not int or not 0 <= project_commit < 2**53
            or not isinstance(handoff, CheckpointSourceHandoffResult)):
        raise ValueError("checkpoint source finalizer requires its typed owner result")
    if handoff.source is not None and (
        handoff.source.checkpoint_id != checkpoint_id
        or handoff.source.checkpoint_project_commit != project_commit
        or handoff.source.project_commit != project_commit
    ):
        raise ValueError("checkpoint source finalizer differs from its owner cut")
    reason = handoff.capture_failure_code
    if handoff.operation_failure_code is not None:
        reason = reason or "checkpoint_source_published"
        status = "cancelled" if reason == "checkpoint_source_cancelled" else "failed"
    elif handoff.status == "published":
        status = "published"
    elif handoff.status == "snapshot_skipped_writer_preserved":
        status = "skipped"
    elif reason == "checkpoint_source_cancelled":
        status = "cancelled"
    else:
        status = "failed"
    return {
        "status": status, "checkpoint_id": checkpoint_id,
        "project_commit": project_commit, "reason_code": reason,
    }


def _run_host_bridge(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
    *,
    warnings: list[dict[str, Any]] | None = None,
    owner_stage_timings: dict[str, Any] | None = None,
    owner_native_work: dict[str, Any] | None = None,
    owner_failure_diagnostic: dict[str, Any] | None = None,
    checkpoint_source_acquired: Callable[[Mapping[str, Any]], None] | None = None,
    checkpoint_source_cancelled: Callable[[], bool] | None = None,
    checkpoint_source_progress: Callable[[str, int, int], None] | None = None,
    checkpoint_source_finalizer: dict[str, Any] | None = None,
    recovery_source_acquired: Callable[[Mapping[str, Any]], None] | None = None,
) -> Mapping[str, Any]:
    if owner_failure_diagnostic is not None:
        owner_failure_diagnostic.clear()
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    raw = _read_request(arguments.request)
    action, payload = _parse_host_bridge_request(
        raw, project_id=project_id, mission_id=mission_id
    )
    # Ordinary owner readers use the original closed result. Private metadata
    # is collected only for the specific Host opt-in and response destination.
    timing_scope = (
        capture_operation_timing()
        if raw.get("include_owner_stage_timings", False) and owner_stage_timings is not None
        else nullcontext(None)
    )
    if owner_native_work is not None:
        owner_native_work.clear()
    # The native hook attaches only at apply and snapshots once at writer
    # close. Read-only operations never request a native stats call.
    work_scope = (capture_native_work() if raw.get("include_owner_stage_timings", False)
                  and owner_stage_timings is not None and owner_native_work is not None else nullcontext(None))
    with timing_scope as timings, work_scope as work:
        try:
            with operation_timing_stage("bridge_dispatch"):
                return _run_validated_host_bridge(
                    workspace_root=workspace_root, project_id=project_id, mission_id=mission_id,
                    action=action, payload=payload, warnings=warnings,
                    checkpoint_source_acquired=checkpoint_source_acquired,
                    checkpoint_source_cancelled=checkpoint_source_cancelled,
                    checkpoint_source_progress=checkpoint_source_progress,
                    checkpoint_source_finalizer=checkpoint_source_finalizer,
                    recovery_source_acquired=recovery_source_acquired,
                    owner_failure_diagnostic=(
                        owner_failure_diagnostic
                        if raw.get("include_owner_failure_diagnostic", False) else None
                    ),
                )
        finally:
            if timings is not None and owner_stage_timings is not None:
                owner_stage_timings.update(timings.snapshot())
                if work is not None and owner_native_work is not None:
                    try:
                        projection = native_work_projection(work.snapshot())
                        if projection is not None:
                            owner_native_work.update(projection)
                    except Exception:
                        # Diagnostics must not override the original owner outcome.
                        pass


def _run_validated_host_bridge(
    *,
    workspace_root: str,
    project_id: str,
    mission_id: str,
    action: str,
    payload: Mapping[str, Any],
    warnings: list[dict[str, Any]] | None,
    owner_failure_diagnostic: dict[str, Any] | None = None,
    checkpoint_source_acquired: Callable[[Mapping[str, Any]], None] | None = None,
    checkpoint_source_cancelled: Callable[[], bool] | None = None,
    checkpoint_source_progress: Callable[[str, int, int], None] | None = None,
    checkpoint_source_finalizer: dict[str, Any] | None = None,
    recovery_source_acquired: Callable[[Mapping[str, Any]], None] | None = None,
) -> Mapping[str, Any]:
    if action == "validate_semantic_request":
        # Pure schema/cross-field validation above deliberately precedes opening
        # a workspace facade, acquiring a writer or checking mutable Mission state.
        # Execution still performs its normal validation at the ordered effect.
        return {"valid": True}
    semantic_request = payload.get("request")
    capture_observer = (
        CaptureWorkspaceObserver()
        if action == "execute_semantic_operation"
        and isinstance(semantic_request, Mapping)
        and semantic_request.get("operation") == "checkpoint"
        else None
    )
    failure_stage: dict[str, str] | None = (
        {} if owner_failure_diagnostic is not None else None
    )

    def finalized(
        checkpoint_id: str, project_commit: int, handoff: CheckpointSourceHandoffResult,
    ) -> None:
        assert checkpoint_source_finalizer is not None
        if checkpoint_source_finalizer:
            checkpoint_source_finalizer.clear()
            raise ValueError("checkpoint source finalizer was reported more than once")
        checkpoint_source_finalizer.update(
            _checkpoint_source_handoff_receipt(checkpoint_id, project_commit, handoff)
        )

    try:
        result = _dispatch_host_bridge_attempt(
            workspace_root=workspace_root,
            project_id=project_id,
            mission_id=mission_id,
            action=action,
            payload=payload,
            observer=capture_observer,
            failure_stage=failure_stage,
            recovery_source_acquired=recovery_source_acquired,
            **{
                name: callback for name, callback in (
                    ("checkpoint_source_acquired", checkpoint_source_acquired),
                    ("checkpoint_source_cancelled", checkpoint_source_cancelled),
                    ("checkpoint_source_progress", checkpoint_source_progress),
                    ("checkpoint_source_finalized",
                     finalized if checkpoint_source_finalizer is not None else None),
                ) if callback is not None
            },
        )
        if capture_observer is not None:
            warning = _checkpoint_source_capture_warning(capture_observer)
            if warning is not None and warnings is not None:
                warnings.append(warning)
        return result
    except sqlite3.OperationalError as exc:
        error_code = getattr(exc, "sqlite_errorcode", None)
        if not isinstance(error_code, int) or error_code & 0xFF != sqlite3.SQLITE_BUSY:
            raise
        if owner_failure_diagnostic is not None and failure_stage is not None:
            try:
                stage = failure_stage.get("stage")
                if (
                    stage in {"owner_open", "host_binding", "owner_execution"}
                    and type(error_code) is int
                    and 0 < error_code <= 2**53 - 1
                ):
                    error_name = getattr(exc, "sqlite_errorname", None)
                    recognized_names = {
                        "SQLITE_BUSY", "SQLITE_BUSY_RECOVERY",
                        "SQLITE_BUSY_SNAPSHOT", "SQLITE_BUSY_TIMEOUT",
                    }
                    if (
                        type(error_name) is not str
                        or error_name not in recognized_names
                        or getattr(sqlite3, error_name, None) != error_code
                    ):
                        error_name = None
                    owner_failure_diagnostic.update({
                        "stage": stage,
                        "sqlite_errorcode": error_code,
                        "sqlite_errorname": error_name,
                    })
            except Exception:
                # Optional private diagnostics never replace the owner failure.
                pass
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
    result_warnings: list[dict[str, Any]] = []
    owner_stage_timings: dict[str, Any] = {}
    owner_native_work: dict[str, Any] = {}
    owner_failure_diagnostic: dict[str, Any] = {}
    checkpoint_source_finalizer: dict[str, Any] = {}
    checkpoint_responded = False
    checkpoint_cancelled = False
    checkpoint_handlers: dict[int, Any] = {}
    response_notifier = checkpoint_response_notifier()
    progress_notifier = checkpoint_progress_notifier()
    runtime_scope = ExitStack()

    def acquired(result: Mapping[str, Any]) -> None:
        nonlocal checkpoint_responded
        if checkpoint_responded or response_path is None or response_notifier is None:
            raise ValueError("checkpoint response milestone is not available")
        validated = deep_thaw(validate_semantic_result("checkpoint", result))
        if validated.get("status") != "completed" or validated.get("error") is not None:
            raise ValueError("checkpoint acquisition did not return semantic success")
        # One fsynced original response, unchanged public envelope. Scientific
        # completion is not finalizer completion; late output has a separate file.
        _emit(_result(
            status="ok", verb="host-bridge",
            summary="Mission interface command completed.", data=validated,
            warnings=result_warnings,
        ), output_format, response_path=response_path)
        checkpoint_responded = True

        def cancel_source(_signum: int, _frame: Any) -> None:
            nonlocal checkpoint_cancelled
            checkpoint_cancelled = True

        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR2):
            checkpoint_handlers[int(signum)] = signal.signal(signum, cancel_source)
        response_notifier()

    def recovery_acquired(result: Mapping[str, Any]) -> None:
        nonlocal checkpoint_responded
        if checkpoint_responded or response_path is None or response_notifier is None:
            raise ValueError("recovery source response milestone is not available")
        validated = _require_closed_mapping(
            result, {"operation_id", "status", "recovery_cut"}, location="recovery_source_acquired",
        )
        _require_host_text(validated["operation_id"], location="recovery_source_acquired.operation_id")
        if validated["status"] != "acquired":
            raise ValueError("recovery source acquisition status is invalid")
        _validate_recovery_source_cut(validated["recovery_cut"])
        _emit(_result(
            status="ok", verb="host-bridge", summary="Protected recovery source acquired.",
            data=deep_thaw(validated), warnings=result_warnings,
        ), output_format, response_path=response_path)
        checkpoint_responded = True

        def cancel_source(_signum: int, _frame: Any) -> None:
            nonlocal checkpoint_cancelled
            checkpoint_cancelled = True

        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR2):
            checkpoint_handlers[int(signum)] = signal.signal(signum, cancel_source)
        response_notifier()

    def emit(payload: Mapping[str, Any]) -> None:
        # Private bridge metadata is separate from the scientific result. Readers
        # may observe it, but the Host never adds it to an agent's answer bytes.
        emitted = dict(payload)
        if verb == "host-bridge" and owner_stage_timings:
            emitted["owner_stage_timings"] = owner_stage_timings
            if owner_native_work and not checkpoint_responded:
                emitted["owner_native_work"] = owner_native_work
        if verb == "host-bridge" and owner_failure_diagnostic:
            emitted["owner_failure_diagnostic"] = owner_failure_diagnostic
        destination = response_path
        if checkpoint_responded:
            if checkpoint_source_finalizer:
                emitted["checkpoint_source_finalizer"] = checkpoint_source_finalizer
            destination = Path(str(response_path) + ".finalizer")
        _emit(emitted, output_format, response_path=destination)

    try:
        cleaned, options = _extract_global_options(raw)
        output_format = str(options["format"])
        arguments = _parser().parse_args(cleaned)
        verb = arguments.verb
        # The portable CLI is private to the local operator and Host principal.
        if verb == "host-bridge":
            response_path = _bridge_response_path(
                arguments.request,
                arguments.response,
            )
            if response_notifier is not None and os.path.lexists(str(response_path) + ".finalizer"):
                raise ValueError("checkpoint finalizer destination already exists")
        if verb == "host-wal-lifetime":
            workspace_root, project_id, mission_id = _require_workspace_options(options)
            try:
                return run_wal_lifetime(
                    workspace_root=workspace_root, project_id=project_id,
                    mission_id=mission_id, parent_pid=arguments.parent_pid,
                )
            except Exception:
                # Only one readiness byte belongs on the private pipe.
                return 1
        if verb == "host-bridge-worker":
            workspace_root, project_id, mission_id = _require_workspace_options(options)
            # The single-threaded parent can pin the admitted v4 code and
            # initialize shared run filters. Only children open the workspace.
            return run_worker(
                main, workspace_root=workspace_root, project_id=project_id,
                mission_id=mission_id, runtime_dir=arguments.runtime_dir,
                parent_pid=arguments.parent_pid,
            )
        if verb == "usage":
            emit(_usage_contract(options["project_id"] or BSD_PROJECT_ID))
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
        runtime_scope.enter_context(release_native_environment(REPO_ROOT))
        if verb == "owner-genesis":
            data = _run_owner_genesis(arguments, options)
        elif verb == "owner-initialize-scientific-context":
            data = _run_owner_scientific_context_initialization(arguments, options)
        elif verb == "host-bridge":
            data = _run_host_bridge(
                arguments, options, warnings=result_warnings,
                owner_stage_timings=owner_stage_timings,
                owner_native_work=owner_native_work,
                owner_failure_diagnostic=owner_failure_diagnostic,
                **({
                    "checkpoint_source_acquired": acquired,
                    "checkpoint_source_cancelled": lambda: checkpoint_cancelled,
                    "checkpoint_source_progress": progress_notifier,
                    "checkpoint_source_finalizer": checkpoint_source_finalizer,
                    "recovery_source_acquired": recovery_acquired,
                } if response_notifier is not None else {}),
            )
        else:
            data = _run_domain_command(arguments, options)
        payload = _result(
            status="ok",
            verb=verb,
            summary="Mission interface command completed.",
            data=data,
            warnings=result_warnings,
        )
        emit(payload)
        return 0
    except OwnerContentStorageMaintenanceError as exc:
        # Only the typed physical progress is public. The original exception
        # may contain private SQLite data and is never serialized or printed.
        emit(_result(
            status="error", verb=verb,
            summary="Owner content storage maintenance did not complete; inspect whether reclamation committed before compaction failed.",
            data=exc.report.to_mapping(),
            errors=[{"code": exc.code, "message": "Inspect the exact physical progress before a same-cut resume; no automatic retry occurred."}],
        ))
        return 1
    except CheckpointCommittedSourceHandoffError as exc:
        checkpoint = deep_thaw(exc.checkpoint)
        payload = _result(
            status="error",
            verb=verb,
            summary=(
                "Research checkpoint committed, but post-commit operational "
                "handling failed."
            ),
            data={
                "canonical_effect": "none",
                "mathematical_effect": "none",
                "checkpoint_completed": True,
                "checkpoint": checkpoint,
                "source_publication_state": exc.source_publication_state,
                "source_handoff_failure_code": exc.reason_code,
                "continuation_safety": exc.continuation_safety,
            },
            errors=[
                {
                    "code": exc.code,
                    "reason_code": exc.reason_code,
                    "message": str(exc),
                    "checkpoint_completed": True,
                    "checkpoint_id": checkpoint["checkpoint_id"],
                    "executive_epoch_id": checkpoint["executive_epoch_id"],
                    "checkpoint_state": checkpoint["state"],
                    "source_publication_state": exc.source_publication_state,
                    "continuation_safety": exc.continuation_safety,
                }
            ],
        )
        emit(payload)
        return 1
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
                    "location": getattr(exc, "location", None),
                    **({"dispatch_state": "not_started"} if isinstance(exc, _UndispatchedParticipantRequest) else {}),
                    **({"decision_handle": exc.decision_handle} if isinstance(exc, FormalCaseDecided) else {}),
                    **({"outcome": "grant_not_issued"} if isinstance(exc, (FormalGrantLaunchPending, FormalGrantReferenceRejected, IntermediateSecondJudgmentUnneeded)) else {}),
                    **({"review_handle": exc.review_handle} if isinstance(exc, IntermediateSecondJudgmentUnneeded) and exc.review_handle else {}),
                    **({"outcome": "request_not_recorded"} if isinstance(exc, IntermediateRequestRefused) else {}),
                    **({"outcome": "case_not_opened", "candidate_kind": exc.candidate_kind,
                        "eligible_candidate_kinds": list(INTERMEDIATE_CLAIM_KINDS)}
                       if isinstance(exc, IntermediateCaseCandidateKindIneligible) else {}),
                    "missing_owner_primitives": list(
                        getattr(exc, "missing_owner_primitives", ())
                    ),
                    "retry_hint": (
                        "Use the model-facing targeted usage guide for this operation "
                        "or run the CLI usage handshake before retrying."
                    ),
                }
            ] + _mission_fence_error_details(exc),
        )
        emit(payload)
        return 1
    except (CheckpointSourceReacquisitionError, CheckpointSourceError) as exc:
        payload = _result(
            status="error",
            verb=verb,
            summary="Mission checkpoint-source handoff failed.",
            data={"canonical_effect": "none", "mathematical_effect": "none"},
            errors=[{"code": exc.code, "message": str(exc)}],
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
            ] + _mission_fence_error_details(exc),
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
                    **_workspace_error_type_details(exc),
                }
            ] + _mission_fence_error_details(exc),
        )
        emit(payload)
        return 2
    finally:
        try:
            runtime_scope.close()
        finally:
            for signum, handler in checkpoint_handlers.items():
                signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(main())
