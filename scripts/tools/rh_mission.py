#!/usr/bin/env python3
"""CLI for the noncanonical RH Mission application facade."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import asdict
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
    checkpoint_progress_notifier, checkpoint_response_notifier, pack_admission_gate, run_worker,
)
from research_core.canonical_snapshot import load_canonical_snapshot  # noqa: E402
from research_core.scientific_target import for_project  # noqa: E402
from research_core.mission_preparation import (  # noqa: E402
    CHARTER_MISSIONS,
    MISSION_ID as BSD_MISSION_ID,
    PROJECT_ID as BSD_PROJECT_ID,
)
from research_core.dot6_successor_conversion import (  # noqa: E402
    DOT6_MISSION_ID,
    DOT6_PROJECT_ID,
)
from research_core.dot6_predecessor_backup import (  # noqa: E402
    Dot6PredecessorBackupError,
    prepare_dot6_predecessor_backup,
)
from research_core.dot6_successor_upgrade import (  # noqa: E402
    Dot6SuccessorUpgradeError,
    UPGRADE_COMMAND_ID,
    inspect_exact_live_dot6_successor_source,
    upgrade_dot6_successor_in_place,
)
from research_core.json_support import (  # noqa: E402
    canonical_json_bytes,
    loads_strict_json_object,
)
from research_core.migration_executor import (  # noqa: E402
    MigrationExecutionError,
    _inspect_passed_offline_migration,
    _inspect_offline_migration_source_binding,
    _logical_database_digest,
    _read_only_logical_digest,
    execute_offline_migration,
)
from research_core.evidence_store import EvidenceCAS, IntegrityFreeze  # noqa: E402
from research_core.operation_timing import (  # noqa: E402
    capture_operation_timing, operation_timing_stage,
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
    IntermediateCaseCandidateKindIneligible,
    MissionInterface,
    MissionInterfaceError,
)
from research_core.mission_observation import validate_observation_request  # noqa: E402
from research_core.intermediate_admission import INTERMEDIATE_CLAIM_KINDS  # noqa: E402
from research_core.observability import (  # noqa: E402
    CaptureWorkspaceObserver,
    EventKind,
    ObservationEnvironment,
    preparation_progress_sink,
    report_preparation_progress,
)
from research_core.mission_attempt_runtime import (  # noqa: E402
    FormalAttemptBridgeError,
    FormalAttemptControl,
    FormalAttemptRuntimeFacts,
    build_formal_attempt_adapter,
    execute_formal_attempt_operation,
)
from research_core.research_model import deep_thaw  # noqa: E402
from research_core.release_native_runtime import release_native_environment  # noqa: E402
from research_core.validator import _schema_violations  # noqa: E402
from research_core.workspace_paths import (  # noqa: E402
    WorkspacePathError,
    WorkspacePaths,
    attest_current_principal,
)
from research_core.workspace_schema import (  # noqa: E402
    IdentityKind,
    RevisionRef,
    TypedWorkspaceId,
    open_immutable_snapshot_connection,
    open_snapshot_connection,
)
from research_core.workspace_recovery import (  # noqa: E402
    BACKUP_ID_RE,
    RecoveryError,
    RecoveryLifecycle,
    _copy_verified,
    _fsync_directory,
    _inspect_backup_tree_contents,
    _prepare_offline_migration_from_verified,
    _portable_backup_report_from_verified,
    _read_pinned_completed_backup_manifest,
    _verify_installed_release_canonical_archive,
    activate_portable_checkpoint_source_takeover_from_owner,
    create_installed_current_backup,
    inspect_installed_current_backup,
    inspect_portable_backup_set,
    rebackup_verified_offline_migration,
    verify_backup_set,
)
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
from research_core.mission_owner import (  # noqa: E402
    MissionOwnerError,
    SUPPORTED_EXECUTION_PROVIDERS,
    owner_genesis_command_id,
    successor_mission_contract,
    validate_role1_collaboration,
)
from research_attempt_adapter import CodexReleaseModelBinding, ResearchAttemptAdapterError  # noqa: E402


TOOL_ID = "tool.mathematical_research.rh_mission"
ENTRYPOINT = "python scripts/tools/rh_mission.py"
MISSION_HOST_BRIDGE_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_host_bridge_request.v1"
)
MISSION_OWNER_GENESIS_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.mission_owner_genesis_request.v1"
)
DOT6_SUCCESSOR_OWNER_STATUS_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.dot6_successor_owner_status_request.v1"
)
DOT6_SUCCESSOR_OWNER_STATUS_SCHEMA_VERSION = (
    "mathematical_research.dot6_successor_owner_status.v1"
)
DOT6_PREDECESSOR_BACKUP_PREPARE_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.dot6_predecessor_backup_prepare_request.v1"
)
DOT6_SUCCESSOR_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.dot6_successor_owner_request.v1"
)
ASR0A_BACKUP_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.asr0a_backup_owner_request.v1"
)
ASR0A_PREFLIGHT_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.asr0a_preflight_owner_request.v1"
)
ASR0A_SOURCE_CLAIM_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.asr0a_source_claim_owner_request.v1"
)
ASR0A_SOURCE_FINALIZE_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.asr0a_source_finalize_owner_request.v1"
)
STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.store_root6_transition_owner_request.v1"
)
STORE_ROOT6_TRANSITION_PREPARATION_SCHEMA_VERSION = (
    "mathematical_research.store_root6_transition_preparation.v1"
)
STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION = (
    "mathematical_research.store_root6_transition_runtime_ready.v1"
)
STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.store_root6_prerequisites_owner_request.v1"
)
STORE_ROOT6_PREREQUISITES_RESULT_SCHEMA_VERSION = (
    "mathematical_research.store_root6_prerequisites.v1"
)
STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3 = (
    "mathematical_research.store_root6_transition_owner_request.v3"
)
STORE_ROOT6_TRANSITION_PREPARATION_SCHEMA_VERSION_V3 = (
    "mathematical_research.store_root6_transition_preparation.v3"
)
STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION_V3 = (
    "mathematical_research.store_root6_transition_runtime_ready.v3"
)
STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION_V3 = (
    "mathematical_research.store_root6_prerequisites_owner_request.v3"
)
STORE_ROOT6_PREREQUISITES_RESULT_SCHEMA_VERSION_V3 = (
    "mathematical_research.store_root6_prerequisites.v3"
)
CHECKPOINT_SOURCE_TAKEOVER_OWNER_REQUEST_SCHEMA_VERSION = (
    "mathematical_research.portable_checkpoint_source_takeover_owner_request.v1"
)
CHECKPOINT_SOURCE_TAKEOVER_OWNER_RESULT_SCHEMA_VERSION = (
    "mathematical_research.portable_checkpoint_source_takeover_owner.v1"
)
MISSION_RELEASE_RECORD_SCHEMA_VERSION = "wc.rh_mission_host_release.v1"
MISSION_RELEASE_RECORD_RELATIVE_PATH = Path(".vector-mosaic-rh-mission-release.json")
MISSION_RELEASE_RECORD_PATH = REPO_ROOT / MISSION_RELEASE_RECORD_RELATIVE_PATH
MISSION_STATE_ROOT = Path("/example/research-state/rh-mission")
MISSION_BINDING_PATH = Path("/etc/vector-mosaic/rh-mission/active-mission.json")
MISSION_SEED_RELATIVE_PATH = Path(
    "systems/mathematical_research/contracts/rh_autonomous_mission_seed.v1.json"
)
BSD_MISSION_SEED_RELATIVE_PATH = Path(
    "systems/mathematical_research/contracts/bsd_autonomous_mission_seed.v1.json"
)
_ENROLLED_MISSIONS = {
    (DOT6_PROJECT_ID, DOT6_MISSION_ID): MISSION_SEED_RELATIVE_PATH,
    (BSD_PROJECT_ID, BSD_MISSION_ID): BSD_MISSION_SEED_RELATIVE_PATH,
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
                "name": "owner-migrate-model-policy",
                "side_effects": (
                    "append the exact inactive Mission Sol/ultra to Astra/ultra "
                    "owner revision; no Goal, provider, or mathematical effect"
                ),
            },
            {
                "name": "owner-transition-model-policy",
                "side_effects": (
                    "validate read-only, apply_or_verify one exact stopped same-provider model/reasoning "
                    "successor with atomic writer claim/release, or verify the current original "
                    "result read-only; requires installed release profile and actual Host lease; "
                    "legacy two-field selections preserve same-effort model-only semantics; explicit "
                    "three-field selections bind dedicated-role and organic-helper effort; "
                    "effectful use belongs behind the paired-selection start fence; no provider, "
                    "research, account, budget, concurrency, service or schedule effects"
                ),
                "request": "--request FILE|-; bounded strict owner JSON (stdin only for this verb)",
            },
            {
                "name": "owner-transition-scientific-purpose",
                "side_effects": "validate, apply or verify one fixed same-Mission purpose successor under stopped Host and Store custody; original revisions remain readable",
                "request": "--request FILE|-; paired stopped release selection owns the binding and start fence",
            },
            {
                "name": "owner-bind-scientific-context",
                "side_effects": (
                    "append only one inactive Mission scientific Context binding "
                    "from exact owner-selected preimages; no Context creation, "
                    "Strategy, canonical, Goal, or provider effect; no dry-run"
                ),
            },
            {
                "name": "owner-initialize-scientific-context",
                "side_effects": "validate without writes, or atomically create initial Context and Mission binding after Host rollback closure; no provider or service start",
            },
            {
                "name": "owner-revise-scientific-context",
                "side_effects": "append only an exact patch to the already-bound scientific Context under stopped owner authority; no Mission binding, Strategy, canonical, Epoch, provider or service effect",
            },
            {
                "name": "owner-maintain-owner-content-storage",
                "side_effects": "initialize current-index reference lifetime and delete obsolete schema12/root6 index blocks atomically, then optionally compact SQLite under exact stopped owner custody; preserves scientific records and logical cuts; no service or provider effect",
            },
            {
                "name": "owner-reauthorize-mission",
                "side_effects": (
                    "append one explicit new Mission grant after its exact fatal "
                    "fence and failed terminal; no Goal, provider, or mathematical effect"
                ),
            },
            {
                "name": "owner-prepare-dot6-backup",
                "side_effects": (
                    "quiesce the exact same-principal .6 predecessor when active "
                    "and publish its ordinary full-CAS restore-tested BackupSet"
                ),
            },
            {
                "name": "owner-upgrade-dot6-status",
                "side_effects": (
                    "none; inspect exact verified inactive .6 backup candidates"
                ),
            },
            {
                "name": "owner-upgrade-dot6-successor",
                "side_effects": (
                    "apply or reconcile the one exact inactive .6 schema9/root5 "
                    "owner upgrade"
                ),
            },
            {
                "name": "owner-asr0a-preflight",
                "side_effects": (
                    "none; inspect the current cut and the two fixed checkpoint-source slots"
                ),
            },
            {
                "name": "owner-claim-asr0a-source",
                "side_effects": (
                    "atomically move the deterministic latest checkpoint source "
                    "into the sole immutable claimed slot"
                ),
            },
            {
                "name": "owner-create-asr0a-backup",
                "side_effects": (
                    "publish one dormant current-schema full-CAS BackupSet from "
                    "the exact claimed source under the fixed installed Mission root"
                ),
            },
            {
                "name": "owner-inspect-asr0a-backup",
                "side_effects": "none; verify one existing installed source-bound BackupSet",
            },
            {
                "name": "owner-finalize-asr0a-source",
                "side_effects": (
                    "delete only the exact claimed checkpoint source after "
                    "BackupSet and manifest revalidation"
                ),
            },
            {"name": "owner-prepare-asr0a-export", "side_effects": "seal metadata borrowing the exact claimed checkpoint; no database copy"},
            {"name": "owner-accept-asr0a-receiver", "side_effects": "none; bind actual off-host copy proof to the borrowed source"},
            {"name": "owner-finalize-asr0a-export", "side_effects": "finalize only the exact claim after receiver acceptance"},
            {"name": "owner-preempt-asr0a-claim", "side_effects": "cancel a root-bound unpublished backup claim for a Mission update"},
            {
                "name": "owner-prepare-store-root6-prerequisites",
                "side_effects": (
                    "quiesce and seal the exact stopped source for v1 schema9/root5 "
                    "to schema10/root6 or explicit v3 schema10/root6 to schema12/root6, then publish "
                    "one source BackupSet, its exact offline migration, and one target BackupSet; "
                    "private --preparation-progress emits only bounded numeric stderr diagnostics"
                ),
            },
            {
                "name": "owner-inspect-prepared-target",
                "side_effects": "none; authenticate one exact retained migration target and unchanged stopped source",
            },
            {
                "name": "owner-prepare-store-root6-transition",
                "side_effects": (
                    "verify one exact passed v1 schema9/root5 to schema10/root6 "
                    "or explicit v3 schema10/root6 to schema12/root6 "
                    "migration and publish its database into the sole fixed exchange slot; "
                    "private --preparation-progress emits only bounded numeric stderr diagnostics"
                ),
            },
            {
                "name": "owner-open-store-root6-runtime",
                "side_effects": (
                    "validate the selected v1 schema10/root6 or explicit v3 schema12/root6 database and converge "
                    "only its ordinary SQLite journal mode to WAL"
                ),
            },
            {
                "name": "owner-prepare-stopped-schema13-transition",
                "side_effects": "none on scientific Store state; capture the exact stopped schema12/root6 source request under the real held Host runtime lease; no backup or corpus copy",
            },
            {
                "name": "owner-transition-stopped-schema13",
                "side_effects": "apply or verify the exact prepared metadata-only schema13 transition on the same database under the held Host lease; verify never reapplies; selector v2 retains start-fence and launch-preimage authority",
            },
            {
                "name": "owner-recover-checkpoint-source",
                "side_effects": (
                    "restore and activate one fixed portable checkpoint-source "
                    "successor after exact owner source fencing; optional explicit "
                    "reuse_completed_verification reuses the independently retained "
                    "backup_manifest_sha256 pin, not source authority; no Mission "
                    "start, provider, or canonical effect"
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
                "fixed installed Mission BackupSet root for owner-create-asr0a-backup",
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
            "docs/systems/mathematical_research/Architecture.md",
            "docs/systems/mathematical_research/Subsystems/research_workspace/Architecture.md",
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
    migration = subparsers.add_parser("owner-migrate-model-policy")
    migration.add_argument("--request", required=True)
    model_transition = subparsers.add_parser("owner-transition-model-policy")
    model_transition.add_argument("--request", required=True)
    purpose_transition = subparsers.add_parser("owner-transition-scientific-purpose")
    purpose_transition.add_argument("--request", required=True)
    scientific_binding = subparsers.add_parser("owner-bind-scientific-context")
    scientific_binding.add_argument("--request", required=True)
    scientific_initialization = subparsers.add_parser("owner-initialize-scientific-context")
    scientific_initialization.add_argument("--request", required=True)
    scientific_revision = subparsers.add_parser("owner-revise-scientific-context")
    scientific_revision.add_argument("--request", required=True)
    content_storage = subparsers.add_parser("owner-maintain-owner-content-storage")
    content_storage.add_argument("--request", required=True)
    reauthorization = subparsers.add_parser("owner-reauthorize-mission")
    reauthorization.add_argument("--request", required=True)
    prepare_backup = subparsers.add_parser("owner-prepare-dot6-backup")
    prepare_backup.add_argument("--request", required=True)
    upgrade_status = subparsers.add_parser("owner-upgrade-dot6-status")
    upgrade_status.add_argument("--request", required=True)
    upgrade = subparsers.add_parser("owner-upgrade-dot6-successor")
    upgrade.add_argument("--request", required=True)
    asr0a_preflight = subparsers.add_parser("owner-asr0a-preflight")
    asr0a_preflight.add_argument("--request", required=True)
    asr0a_claim = subparsers.add_parser("owner-claim-asr0a-source")
    asr0a_claim.add_argument("--request", required=True)
    asr0a_backup = subparsers.add_parser("owner-create-asr0a-backup")
    asr0a_backup.add_argument("--request", required=True)
    asr0a_inspect = subparsers.add_parser("owner-inspect-asr0a-backup")
    asr0a_inspect.add_argument("--request", required=True)
    asr0a_finalize = subparsers.add_parser("owner-finalize-asr0a-source")
    asr0a_finalize.add_argument("--request", required=True)
    for verb in ("owner-prepare-asr0a-export", "owner-accept-asr0a-receiver", "owner-finalize-asr0a-export",
                 "owner-preempt-asr0a-claim"):
        subparsers.add_parser(verb).add_argument("--request", required=True)
    root6_prerequisites = subparsers.add_parser(
        "owner-prepare-store-root6-prerequisites"
    )
    root6_prerequisites.add_argument("--request", required=True)
    root6_prerequisites.add_argument("--preparation-progress", action="store_true")
    prepared_target = subparsers.add_parser("owner-inspect-prepared-target")
    prepared_target.add_argument("--request", type=Path, required=True)
    root6_prepare = subparsers.add_parser("owner-prepare-store-root6-transition")
    root6_prepare.add_argument("--request", required=True)
    root6_prepare.add_argument("--preparation-progress", action="store_true")
    root6_runtime = subparsers.add_parser("owner-open-store-root6-runtime")
    root6_runtime.add_argument("--request", required=True)
    for verb in ("owner-prepare-stopped-schema13-transition", "owner-transition-stopped-schema13"):
        subparsers.add_parser(verb).add_argument("--request", required=True)
    checkpoint_recovery = subparsers.add_parser("owner-recover-checkpoint-source")
    checkpoint_recovery.add_argument("--request", required=True)
    bridge = subparsers.add_parser("host-bridge")
    bridge.add_argument("--request", required=True)
    bridge.add_argument("--response", required=True)
    worker = subparsers.add_parser("host-bridge-worker")
    worker.add_argument("--runtime-dir", required=True)
    worker.add_argument("--parent-pid", required=True, type=int)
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


def _require_private_asr0a_invocation(
    options: Mapping[str, str | None],
    *,
    verb: str,
) -> None:
    if any(
        options[name] is not None
        for name in ("workspace_root", "project_id", "mission_id")
    ):
        raise ValueError(f"{verb} derives all workspace and project selectors")


def _selected_mission_workspace_root(*, allow_missing_leaf: bool = False, selected_release_sha: str | None = None) -> Path:
    # The paired release/database selection may name a new physical Store.
    # The root-owned installed binding, never a caller path, selects that root.
    from systems.mathematical_research.packages.operational_backup import contract as framing
    for path in (*reversed(MISSION_BINDING_PATH.parents), MISSION_BINDING_PATH):
        framing.plain(path, directory=path != MISSION_BINDING_PATH)
        info = path.stat()
        if os.name != "posix" or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("ASR installed binding lacks root-owned custody")
    binding = framing.read_json(MISSION_BINDING_PATH)
    if (set(binding) != {"schema", "mission_id", "release_sha", "workspace_root", "runtime_dir"}
            or binding["schema"] != "wc.rh_mission_host_binding.v1" or binding["mission_id"] != DOT6_MISSION_ID
            or binding["release_sha"] != (selected_release_sha or _read_owner_release_commit())
            or binding["runtime_dir"] != str(MISSION_STATE_ROOT / "runtime" / DOT6_MISSION_ID)):
        raise ValueError("ASR installed binding differs from the executing Mission release")
    workspace_root = Path(_require_exact_text(
        binding["workspace_root"], location="installed binding.workspace_root"
    ))
    if (not workspace_root.is_absolute()
            or workspace_root.parent != MISSION_STATE_ROOT / "projects"):
        raise ValueError("ASR workspace is outside the exact installed projects parent")
    # An imported BackupSet can recover a lost selected leaf, never a missing
    # parent or an unselected old root. Resolve only paths; do not open the Store.
    for parent in reversed(workspace_root.parents):
        framing.plain(parent, directory=True)
    if workspace_root.parent != workspace_root.parent.resolve(strict=True):
        raise ValueError("ASR workspace parent differs from its installed path")
    try:
        framing.plain(workspace_root, directory=True)
    except FileNotFoundError:
        if not allow_missing_leaf:
            raise
        for parent in (
            workspace_root.parent, MISSION_STATE_ROOT, MISSION_STATE_ROOT.parent
        ):
            info = parent.stat()
            if (os.name != "posix" or info.st_uid != 0 or info.st_gid != 0
                    or info.st_mode & 0o022):
                raise ValueError("absent selected workspace lacks protected ancestors")
    else:
        if workspace_root != workspace_root.resolve(strict=True):
            raise ValueError("ASR workspace differs from its installed path")
    return workspace_root


def _asr0a_store() -> WorkspaceStore:
    workspace_root = _selected_mission_workspace_root()
    return WorkspaceStore(WorkspacePaths.from_root(workspace_root), DOT6_PROJECT_ID)


def _run_owner_preempt_asr0a_claim(arguments, options):
    """The root request pins both the operating release and the maintenance code."""
    from systems.mathematical_research.packages.operational_backup import contract as framing

    verb = "owner-preempt-asr0a-claim"
    _require_private_asr0a_invocation(options, verb=verb)
    path = Path(arguments.request)
    directory = MISSION_BINDING_PATH.parent / "asr0a" / DOT6_MISSION_ID / "owner-request"
    if path.parent != directory or not re.fullmatch(verb + r"\.[1-9][0-9]*\.json", path.name):
        raise ValueError("backup cancellation requires the installed root request")
    for target in (*reversed(path.parents), path):
        framing.plain(target, directory=target != path)
        info = target.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("backup cancellation lacks root request custody")
    request = _read_request(str(path))
    if (set(request) != {"schema_version", "mission_id", "generation_id", "control_release_sha",
                         "source_release_sha", "expected_file_identity"}
            or request["schema_version"] != "mathematical_research.asr0a_export_owner_request.v1"
            or request["control_release_sha"] != _read_owner_release_commit()):
        raise ValueError("backup cancellation requires the exact maintenance release")
    release_sha = _require_exact_text(request["source_release_sha"], location="source_release_sha")
    if not _FULL_GIT_COMMIT.fullmatch(release_sha):
        raise ValueError("backup cancellation source release identity is invalid")
    mission = _require_asr0a_mission(request["mission_id"])
    generation = _require_asr0a_generation(request["generation_id"])
    workspace = _selected_mission_workspace_root(selected_release_sha=release_sha)
    store = WorkspaceStore(WorkspacePaths.from_root(workspace), DOT6_PROJECT_ID)
    disposition = store.cancel_checkpoint_source_claim(mission_id=mission, claim_id="asr0a." + generation,
        expected_file_identity=request["expected_file_identity"])
    return {"generation_id": generation, "disposition": disposition}


def _run_owner_asr0a_export(arguments, options, *, action):
    from research_core.workspace_backup_transfer import (
        ClaimedCheckpointPreparation, complete_checkpoint_manifest,
        finalize_claimed_checkpoint_export, MAX_CHUNK, MAX_METADATA,
    )
    from systems.mathematical_research.packages.operational_backup import contract as framing
    verb = {"prepare": "owner-prepare-asr0a-export", "accept": "owner-accept-asr0a-receiver",
            "finalize": "owner-finalize-asr0a-export"}[action]
    _require_private_asr0a_invocation(options, verb=verb)
    request = _read_request(arguments.request)
    fields = {"schema_version", "mission_id", "generation_id"}
    if action != "prepare":
        fields |= {"export_sha256", "receiver"}
    if set(request) != fields or request["schema_version"] != "mathematical_research.asr0a_export_owner_request.v1":
        raise ValueError("ASR borrowed export request has an invalid closed shape")
    mission = _require_asr0a_mission(request["mission_id"])
    generation = _require_asr0a_generation(request["generation_id"])
    store = _asr0a_store()
    operation_root = MISSION_STATE_ROOT / "backup-transfer" / mission
    operation_id = hashlib.sha256(canonical_json_bytes({"mission_id": mission, "generation_id": generation})).hexdigest()[:32]
    if action == "prepare":
        from research_core import native_store, workspace_schema
        # The root source owner has durably journaled this request before entry.
        # Reentry admits only that pending generation's same immutable claim.
        admission = store.claim_checkpoint_source_admission_for_pending(
            mission_id=mission, claim_id="asr0a." + generation)
        stopped = False
        handlers = {}

        def request_stop(_signum, _frame):
            nonlocal stopped
            stopped = True

        try:
            for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                handlers[signum] = signal.signal(signum, request_stop)
            with closing(sqlite3.connect(":memory:", isolation_level=None,
                    factory=workspace_schema._WorkspaceConnection)) as hashes:
                # main() has already authenticated this installed release's
                # explicit native binding. This connection holds no Store DB.
                hashes._native_store_bridge = native_store.NativeConnection(hashes)
                preparation = ClaimedCheckpointPreparation(store=store, cas=EvidenceCAS(store.paths),
                    checkpoint_admission=admission, operation_root=operation_root,
                    installed_release_root=REPO_ROOT, executing_release_sha=_read_owner_release_commit(),
                    operation_id=operation_id, hash_connection=hashes)
                while True:
                    if stopped:
                        raise CheckpointSourceError("checkpoint_source_preparation_stopped",
                            "Checkpoint preparation stopped at a durable boundary; retain the same pending request.")
                    progress = preparation.step(byte_budget=MAX_CHUNK)
                    if progress["phase"] == "complete":
                        break
                source, export = preparation.source, preparation.export
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
        raw = canonical_json_bytes(export)
        source_offer = (
            {"source": {"source_kind": "recovery", "recovery_cut": deep_thaw(source.recovery_cut),
                        "historical_checkpoint": deep_thaw(source.historical_checkpoint)}}
            if source.source_kind == "recovery" else {"checkpoint": _asr0a_checkpoint(source)}
        )
        return {"export_sha256": hashlib.sha256(raw).hexdigest(), "export_bytes": len(raw),
            "operation_id": operation_id, **source_offer,
            "total_bytes": sum(item["length"] for item in export["files"]),
            "file_count": len(export["files"]), "executing_release_sha": export["release"]["sha"]}
    path = operation_root / "export.json"
    framing.plain(path)
    if not 0 < path.stat().st_size <= MAX_METADATA:
        raise ValueError("ASR borrowed export exceeds its metadata bound")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != request["export_sha256"]:
        raise ValueError("ASR borrowed export differs from its independent pin")
    export = framing.parse_json(raw, maximum_bytes=MAX_METADATA)
    if (canonical_json_bytes(export) != raw or export["operation_id"] != operation_id
            or export["claim_id"] != "asr0a." + generation
            or export["checkpoint_source"].get("mission_id") != mission
            or export["checkpoint_source"]["source_root_identity"] != store.paths.root_identity
            or export["release"]["sha"] != _read_owner_release_commit()):
        raise ValueError("ASR borrowed export identity differs")
    if action == "finalize":
        manifest, disposition = finalize_claimed_checkpoint_export(
            store=store, export=export, receipt=request["receiver"])
        return {"manifest_sha256": manifest.manifest_sha256, "disposition": disposition}
    manifest = complete_checkpoint_manifest(export, request["receiver"])
    source = manifest.checkpoint_source
    if source is None or source.mission_id != mission:
        raise ValueError("ASR receiver has no genuine checkpoint binding")
    # These facts describe the source-authenticated receiver copy. They are not
    # a PortableBackupVerificationReport and do not claim a native/SQLite audit.
    owner = {"schema_version": "mathematical_research.borrowed_received_checkpoint.v1",
        "backup_id": manifest.backup_id, "manifest_sha256": manifest.manifest_sha256,
        "mission_id": mission, "project_id": manifest.store.project_id,
        "executing_release_sha": export["release"]["sha"],
        "installed_release_record_sha256": export["release"]["record_sha256"],
        "installed_release_bundle_sha256": export["release"]["bundle_sha256"],
        "canonical_source_commit": manifest.canonical.source_commit,
        "database_project_commit": manifest.store.project_commit_id,
        "database_root_digest": manifest.store.project_root_digest, "database_transition_head": manifest.store.transition_head,
        "checkpoint_id": source.checkpoint_id, "checkpoint_sha256": source.checkpoint_sha256,
        "checkpoint_project_commit": source.checkpoint_project_commit,
        "closure_id": manifest.closure.closure_id, "closure_sha256": manifest.closure.manifest_sha256,
        "cas_inventory_contract": manifest.cas_inventory_contract, "cas_object_count": len(manifest.evidence_inventory),
        "cas_total_bytes": sum(item.length for item in manifest.evidence_inventory), "writer_leases_created": 0,
        "mission_mutations": 0, "lifecycle_mutations": 0, "host_effects": 0, "provider_effects": 0,
        "generation_id": generation, "backup_path": str(operation_root)}
    portable = {"schema_version": "mathematical_research.workspace_backup_portable_facts.v1",
        "backup_schema_version": manifest.store.schema_version, "backup_id": manifest.backup_id,
        "manifest_sha256": manifest.manifest_sha256, "database_sha256": manifest.sqlite_sha256,
        "database_length": manifest.sqlite_length, "source_root_identity": manifest.store.root_identity,
        "project_id": manifest.store.project_id, "project_commit": manifest.store.project_commit_id,
        "project_root_digest": manifest.store.project_root_digest, "transition_head": manifest.store.transition_head,
        "canonical_path": manifest.canonical.path, "canonical_sha256": manifest.canonical.sha256,
        "canonical_source_commit": manifest.canonical.source_commit, "closure_id": manifest.closure.closure_id,
        "closure_sha256": manifest.closure.manifest_sha256, "cas_object_count": len(manifest.evidence_inventory),
        "cas_total_bytes": sum(item.length for item in manifest.evidence_inventory),
        "checkpoint_id": source.checkpoint_id, "checkpoint_sha256": source.checkpoint_sha256,
        "checkpoint_project_commit": source.checkpoint_project_commit,
        "structural_verification_passed": False, "semantic_verification_passed": False,
        "read_only_tree_verified": True, "capability_bearing_values_returned": False}
    if source.source_kind == "recovery":
        for document in (owner, portable):
            for key in ("checkpoint_id", "checkpoint_sha256", "checkpoint_project_commit"):
                del document[key]
            document.update({"source_kind": "recovery", "recovery_cut": deep_thaw(source.recovery_cut),
                "historical_checkpoint": deep_thaw(source.historical_checkpoint)})
        owner["schema_version"] = "mathematical_research.borrowed_received_recovery.v1"
        portable["schema_version"] = "mathematical_research.workspace_backup_portable_facts.v2"
    return {"owner": owner, "portable": portable}


def _require_asr0a_mission(value: Any) -> str:
    mission_id = _require_exact_text(value, location="request.mission_id")
    if mission_id != DOT6_MISSION_ID:
        raise ValueError("ASR-0A owner accepts only the fixed Mission")
    return mission_id


def _require_asr0a_generation(value: Any) -> str:
    generation_id = _require_exact_text(value, location="request.generation_id")
    if len(generation_id) > 128 or BACKUP_ID_RE.fullmatch(generation_id) is None:
        raise ValueError("request.generation_id is not one portable opaque identity")
    return generation_id


def _asr0a_checkpoint(source: Any) -> Mapping[str, Any]:
    return {
        "checkpoint_id": source.checkpoint_id,
        "checkpoint_sha256": source.checkpoint_sha256,
        "checkpoint_project_commit": source.checkpoint_project_commit,
    }


def _run_owner_asr0a_preflight(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    _require_private_asr0a_invocation(options, verb="owner-asr0a-preflight")
    request = _read_request(arguments.request)
    if set(request) != {"schema_version", "mission_id", "pending_claim_id"}:
        raise ValueError("ASR-0A preflight owner request has the wrong closed shape")
    if request["schema_version"] != ASR0A_PREFLIGHT_OWNER_REQUEST_SCHEMA_VERSION:
        raise ValueError("ASR-0A preflight owner request schema is not current")
    mission_id = _require_asr0a_mission(request["mission_id"])
    pending_claim_id = request["pending_claim_id"]
    if pending_claim_id is not None:
        pending_claim_id = _require_exact_text(
            pending_claim_id,
            location="request.pending_claim_id",
        )
        if (
            len(pending_claim_id) > 134
            or not pending_claim_id.startswith("asr0a.")
            or BACKUP_ID_RE.fullmatch(pending_claim_id) is None
        ):
            raise ValueError(
                "request.pending_claim_id must be one internal ASR BackupSet identity"
            )
    return deep_thaw(
        _asr0a_store().inspect_checkpoint_source_preflight(
            mission_id=mission_id,
            pending_claim_id=pending_claim_id,
        )
    )


def _run_owner_claim_asr0a_source(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    _require_private_asr0a_invocation(options, verb="owner-claim-asr0a-source")
    request = _read_request(arguments.request)
    if set(request) != {"schema_version", "mission_id", "generation_id"}:
        raise ValueError("ASR-0A source-claim owner request has the wrong closed shape")
    if request["schema_version"] != ASR0A_SOURCE_CLAIM_OWNER_REQUEST_SCHEMA_VERSION:
        raise ValueError("ASR-0A source-claim owner request schema is not current")
    mission_id = _require_asr0a_mission(request["mission_id"])
    generation_id = _require_asr0a_generation(request["generation_id"])
    backup_id = f"asr0a.{generation_id}"
    source = _asr0a_store().claim_checkpoint_source_for_pending(
        mission_id=mission_id,
        claim_id=backup_id,
    )
    return {
        "schema_version": "mathematical_research.asr0a_source_claim_owner.v1",
        "mission_id": mission_id,
        "generation_id": generation_id,
        "backup_id": backup_id,
        "source_incarnation": source.source_incarnation,
        "checkpoint": _asr0a_checkpoint(source),
    }


def _run_owner_create_asr0a_backup(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
    *, inspect_existing: bool = False,
) -> Mapping[str, Any]:
    verb = (
        "owner-inspect-asr0a-backup"
        if inspect_existing
        else "owner-create-asr0a-backup"
    )
    _require_private_asr0a_invocation(options, verb=verb)
    request = _read_request(arguments.request)
    existing_source = request.get("existing_source")
    completed_manifest_pin = request.get("expected_manifest_sha256")
    expected_keys = {"schema_version", "mission_id", "generation_id"}
    if "expected_manifest_sha256" in request:
        expected_keys.add("expected_manifest_sha256")
        if (not inspect_existing or existing_source is not None
                or not isinstance(completed_manifest_pin, str)
                or _SHA256.fullmatch(completed_manifest_pin) is None):
            raise ValueError("ASR completed manifest pin is an inspection-only exact binding")
    if "existing_source" in request:
        expected_keys.add("existing_source")
        if not inspect_existing or not isinstance(existing_source, dict) or set(existing_source) != {
            "inspection_release_sha", "source_backup_id", "source_backup_manifest_sha256", "migration_id",
        }:
            raise ValueError("Existing ASR source is an inspection-only closed binding")
        from systems.mathematical_research.packages.operational_backup import contract as framing
        framing.validate(existing_source, "ExistingSourceBinding")
    if set(request) != expected_keys:
        raise ValueError("ASR-0A backup owner request has the wrong closed shape")
    if request["schema_version"] != ASR0A_BACKUP_OWNER_REQUEST_SCHEMA_VERSION:
        raise ValueError("ASR-0A backup owner request schema is not current")
    mission_id = _require_asr0a_mission(request["mission_id"])
    generation_id = _require_asr0a_generation(request["generation_id"])

    release_sha = _read_owner_release_commit()
    store = _asr0a_store()
    cas = EvidenceCAS(store.paths)
    backup_id = f"asr0a.{generation_id}"
    if existing_source is not None:
        if existing_source["inspection_release_sha"] != release_sha:
            raise ValueError("Existing ASR source differs from the executing installed release")
        backup_id = existing_source["source_backup_id"]
    try:
        owner = inspect_installed_current_backup if inspect_existing else create_installed_current_backup
        checkpoint_source = (
            None
            if inspect_existing
            else store.inspect_claimed_checkpoint_source_for_pending(
                mission_id=mission_id,
                claim_id=backup_id,
            )
        )
        backup, report = owner(
            store=store,
            **({} if inspect_existing else {"cas": cas}),
            **(
                {}
                if inspect_existing
                else {"checkpoint_source": checkpoint_source}
            ),
            backup_id=backup_id,
            mission_id=DOT6_MISSION_ID,
            project_id=DOT6_PROJECT_ID,
            installed_release_root=REPO_ROOT,
            executing_release_sha=release_sha,
            **({"expected_manifest_sha256": completed_manifest_pin}
               if completed_manifest_pin is not None else {}),
            **({
                "require_quiesced_current": True,
                "expected_manifest_sha256": existing_source["source_backup_manifest_sha256"],
            } if existing_source is not None else {}),
        )
        if existing_source is not None:
            if (backup.manifest.manifest_sha256 != existing_source["source_backup_manifest_sha256"]
                    or backup.manifest.store.schema_version != 10
                    or backup.manifest.store.root_digest_version != 6):
                raise RecoveryError("backup_manifest_mismatch", "Existing ASR source differs from the exact schema10/root6 input")
            source_database = backup.path / backup.manifest.sqlite_relative_path
            _require_standalone_sqlite(source_database, location="existing ASR source")
            if _sqlite_journal_mode(source_database) != "delete":
                raise RecoveryError("migration_requires_offline", "Existing ASR source must remain sealed")
            plan = _prepare_offline_migration_from_verified(
                backup=backup, target_schema_version=12, lifecycle=RecoveryLifecycle.QUIESCED,
            )
            _inspect_offline_migration_source_binding(
                migration_id=existing_source["migration_id"], plan=plan, backup=backup,
            )
            # This exports the accepted historical source, not a new live cut.
            # Live equality is established by actual cutover, not backup custody.
    except (RecoveryError, MigrationExecutionError) as exc:
        if existing_source is not None and exc.code == "stale_backup":
            raise MissionInterfaceError(
                "backup_manifest_mismatch", "Existing ASR source differs from its manifest pin",
            ) from exc
        raise MissionInterfaceError(exc.code, str(exc)) from exc
    return {
        **asdict(report),
        "generation_id": generation_id,
        "backup_path": str(backup.path),
        **({"portable": asdict(_portable_backup_report_from_verified(backup))} if inspect_existing else {}),
    }


def _run_owner_finalize_asr0a_source(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    _require_private_asr0a_invocation(options, verb="owner-finalize-asr0a-source")
    request = _read_request(arguments.request)
    if set(request) != {
        "schema_version",
        "mission_id",
        "generation_id",
        "manifest_sha256",
    }:
        raise ValueError("ASR-0A source-finalize owner request has the wrong closed shape")
    if (
        request["schema_version"]
        != ASR0A_SOURCE_FINALIZE_OWNER_REQUEST_SCHEMA_VERSION
    ):
        raise ValueError("ASR-0A source-finalize owner request schema is not current")
    mission_id = _require_asr0a_mission(request["mission_id"])
    generation_id = _require_asr0a_generation(request["generation_id"])
    manifest_sha256 = _require_exact_text(
        request["manifest_sha256"],
        location="request.manifest_sha256",
    )
    if _SHA256.fullmatch(manifest_sha256) is None:
        raise ValueError("request.manifest_sha256 must be one lowercase SHA-256")
    backup_id = f"asr0a.{generation_id}"
    store = _asr0a_store()
    try:
        manifest = _read_pinned_completed_backup_manifest(
            store.paths.backups / backup_id,
            expected_manifest_sha256=manifest_sha256,
        )
        source = manifest.checkpoint_source
        if (
            manifest.backup_id != backup_id
            or source is None
            or source.mission_id != mission_id
        ):
            raise RecoveryError(
                "checkpoint_source_binding_invalid",
                "finalization request differs from the exact source-bound BackupSet",
            )
        disposition = store.finalize_claimed_checkpoint_source(
            mission_id=mission_id,
            expected_source_incarnation=source.source_incarnation,
            claim_id=backup_id,
        )
    except RecoveryError as exc:
        raise MissionInterfaceError(exc.code, str(exc)) from exc
    return {
        "schema_version": "mathematical_research.asr0a_source_finalize_owner.v1",
        "mission_id": mission_id,
        "generation_id": generation_id,
        "backup_id": backup_id,
        "manifest_sha256": manifest_sha256,
        "disposition": disposition,
    }


def _require_private_store_root6_invocation(
    options: Mapping[str, str | None],
    *,
    verb: str,
) -> None:
    if any(
        options[name] is not None
        for name in ("workspace_root", "project_id", "mission_id")
    ):
        raise ValueError(f"{verb} derives all workspace and project selectors")


def _require_store_root6_digest(value: Any, *, location: str) -> str:
    digest = _require_exact_text(value, location=location)
    if _SHA256.fullmatch(digest) is None:
        raise ValueError(f"{location} must be one lowercase SHA-256")
    return digest


def _require_store_root6_release(value: Any, *, location: str) -> str:
    release = _require_exact_text(value, location=location)
    if _FULL_GIT_COMMIT.fullmatch(release) is None:
        raise ValueError(f"{location} must be one lowercase Git commit")
    return release


def _require_store_root6_identity(value: Any, *, location: str) -> str:
    identity = _require_exact_text(value, location=location)
    if len(identity) > 128 or BACKUP_ID_RE.fullmatch(identity) is None:
        raise ValueError(f"{location} must be one portable opaque identity")
    return identity


def _store_root6_paths(
    request: Mapping[str, Any],
) -> tuple[WorkspacePaths, Path]:
    workspace_text = _require_exact_text(
        request["workspace_root"], location="request.workspace_root"
    )
    exchange_text = _require_exact_text(
        request["exchange_database"], location="request.exchange_database"
    )
    requested_workspace = Path(workspace_text)
    requested_exchange = Path(exchange_text)
    fixed_workspace = MISSION_STATE_ROOT / "projects" / DOT6_MISSION_ID
    if (
        not requested_workspace.is_absolute()
        or requested_workspace.is_symlink()
        or not requested_exchange.is_absolute()
        or requested_exchange.is_symlink()
    ):
        raise ValueError("Store root6 owner paths must be absolute non-symlink paths")
    paths = WorkspacePaths.from_root(fixed_workspace)
    paths.revalidate_physical(require_root=True, require_database=True)
    expected_exchange = (
        paths.recovery / ".store-root6-exchange" / "workspace.sqlite3"
    )
    if (
        requested_workspace.resolve(strict=True) != paths.root
        or requested_exchange.resolve(strict=False)
        != expected_exchange.resolve(strict=False)
    ):
        raise ValueError("Store root6 owner request differs from the fixed Workspace paths")
    return paths, expected_exchange


def _sqlite_file_sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            length += len(chunk)
    return digest.hexdigest(), length


def _require_standalone_sqlite(path: Path, *, location: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{location} must be one ordinary SQLite file")
    entry = path.stat()
    if not entry.st_size or getattr(entry, "st_nlink", 1) != 1:
        raise ValueError(f"{location} must be one independent nonempty SQLite file")
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise ValueError(f"{location} must not retain a SQLite sidecar")


def _require_runtime_sqlite_path(path: Path, *, location: str) -> None:
    """Reject redirected runtime databases while permitting ordinary WAL files."""

    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{location} must be one ordinary SQLite file")
    entry = path.stat()
    if not entry.st_size or getattr(entry, "st_nlink", 1) != 1:
        raise ValueError(f"{location} must be one independent nonempty SQLite file")
    journal = Path(str(path) + "-journal")
    if journal.exists() or journal.is_symlink():
        raise ValueError(f"{location} must not retain a rollback journal")
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if not sidecar.exists() and not sidecar.is_symlink():
            continue
        if (
            sidecar.is_symlink()
            or not sidecar.is_file()
            or getattr(sidecar.stat(), "st_nlink", 1) != 1
        ):
            raise ValueError(f"{location} has an unsafe WAL sidecar")


def _sqlite_journal_mode(path: Path) -> str:
    try:
        connection = sqlite3.connect(
            f"{path.resolve(strict=True).as_uri()}?mode=ro",
            uri=True,
            isolation_level=None,
            timeout=0,
        )
        try:
            row = connection.execute("PRAGMA journal_mode").fetchone()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise ValueError("SQLite journal mode cannot be inspected") from exc
    if row is None or not isinstance(row[0], str):
        raise ValueError("SQLite journal mode is unavailable")
    return row[0].lower()


def _store_root6_cas_inventory_sha256(backup: Any) -> str:
    payload = [record.to_payload() for record in backup.manifest.evidence_inventory]
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def _decode_store_root6_request_target(
    request: Mapping[str, Any],
    *,
    schema_v1: str,
    schema_v3: str,
    expected_keys: set[str],
    label: str,
) -> int:
    """Keep the historical implicit target separate from explicit 10-to-12."""
    is_v3 = request.get("schema_version") == schema_v3
    keys = expected_keys | {"target_schema_version"} if is_v3 else expected_keys
    if set(request) != keys:
        raise ValueError(f"{label} request has the wrong closed shape")
    if not is_v3:
        if request["schema_version"] != schema_v1:
            raise ValueError(f"{label} request schema is not current")
        return 10
    if type(request["target_schema_version"]) is not int or request["target_schema_version"] != 12:
        raise ValueError(f"{label} v3 requires exact integer target_schema_version 12")
    return 12


def _store_root6_source_generation(target_schema_version: int) -> tuple[int, int]:
    if type(target_schema_version) is not int or target_schema_version not in {10, 12}:
        raise ValueError("Store root6 target must be exactly schema10 or schema12")
    return (9, 5) if target_schema_version == 10 else (10, 6)


def _validate_store_root6_generations(
    source: Any, target: Any, *, target_schema_version: int = 10,
) -> None:
    source_schema, source_root = _store_root6_source_generation(target_schema_version)
    source_store = source.manifest.store
    target_store = target.manifest.store
    if (
        (
            source_store.schema_version,
            source_store.root_digest_version,
            source_store.operating_mode,
        )
        != (source_schema, source_root, "mission_runtime")
        or (
            target_store.schema_version,
            target_store.root_digest_version,
            target_store.operating_mode,
        )
        != (target_schema_version, 6, "mission_runtime")
        or source_store.current_writer_epoch is not None
        or target_store.current_writer_epoch is not None
        or source_store.writer_lifecycle
        not in {RecoveryLifecycle.OFFLINE.value, RecoveryLifecycle.QUIESCED.value}
        or target_store.writer_lifecycle != source_store.writer_lifecycle
        or target_store.project_commit_id <= source_store.project_commit_id
        or source_store.transition_head is None
        or target_store.transition_head is None
    ):
        raise ValueError(
            f"Store root6 transition requires one exact quiesced schema{source_schema}/root{source_root} "
            f"source and its forward schema{target_schema_version}/root6 target"
        )


def _store_root6_prerequisite_paths(request: Mapping[str, Any]) -> WorkspacePaths:
    workspace_text = _require_exact_text(
        request["workspace_root"], location="request.workspace_root"
    )
    requested_workspace = Path(workspace_text)
    fixed_workspace = MISSION_STATE_ROOT / "projects" / DOT6_MISSION_ID
    if not requested_workspace.is_absolute() or requested_workspace.is_symlink():
        raise ValueError(
            "Store root6 prerequisite workspace must be one absolute non-symlink path"
        )
    paths = WorkspacePaths.from_root(fixed_workspace)
    paths.revalidate_physical(require_root=True, require_database=True)
    if requested_workspace.resolve(strict=True) != paths.root:
        raise ValueError(
            "Store root6 prerequisite request differs from the fixed Workspace path"
        )
    return paths


def _inspect_store_root6_prepared_pair(
    *, paths: WorkspacePaths, source_backup_id: str, source_manifest_sha256: str,
    target_backup_id: str, target_manifest_sha256: str, migration_id: str,
    target_schema_version: int,
) -> tuple[Any, Any, Any, Any, Mapping[str, Any]]:
    """Bind existing completed records to unchanged bytes, without re-auditing them."""
    try:
        source, source_portable = inspect_portable_backup_set(
            paths.backups / source_backup_id,
            expected_manifest_sha256=source_manifest_sha256,
        )
        # Prerequisite replay has only the protected completed target manifest,
        # not an externally pinned target request. Admit its bytes provisionally;
        # the saved migration supplies the independent target correspondence.
        target = _inspect_backup_tree_contents(
            paths.backups / target_backup_id,
            enforce_source_location=True,
            expected_manifest_sha256=target_manifest_sha256,
        )
    except RecoveryError as exc:
        if exc.code == "stale_backup":
            raise RecoveryError(
                "backup_manifest_mismatch", "Prepared BackupSet manifest differs",
            ) from exc
        raise
    if (source.manifest.backup_id != source_backup_id
            or target.manifest.backup_id != target_backup_id):
        raise RecoveryError("backup_manifest_mismatch", "Prepared BackupSet identity differs")
    _validate_store_root6_generations(source, target, target_schema_version=target_schema_version)
    plan = _prepare_offline_migration_from_verified(
        backup=source, target_schema_version=target_schema_version,
        lifecycle=RecoveryLifecycle(source.manifest.store.writer_lifecycle),
    )
    migration = _inspect_passed_offline_migration(
        migration_id=migration_id, plan=plan, backup=source, target_backup=target,
    )
    for backup in (source, target):
        database = backup.path / backup.manifest.sqlite_relative_path
        _require_standalone_sqlite(database, location="prepared sealed database")
        if _sqlite_journal_mode(database) != "delete":
            raise RecoveryError("migration_requires_offline", "Prepared inputs must remain sealed")
    target_portable = _portable_backup_report_from_verified(target)
    return source, target, source_portable, target_portable, migration


def _quiesce_and_seal_store_root6_source(
    *,
    paths: WorkspacePaths,
    mission_id: str,
    target_schema_version: int = 10,
) -> tuple[WorkspaceStore, Mapping[str, Any], str]:
    """Close the exact stopped writer and durably normalize its SQLite image."""

    source_schema, source_root = _store_root6_source_generation(target_schema_version)
    initial_journal_mode = _sqlite_journal_mode(paths.database)
    if initial_journal_mode == "wal":
        store = WorkspaceStore.open(paths, expected_project_id=DOT6_PROJECT_ID)
        MissionInterface(
            store=store,
            cas=EvidenceCAS(store.paths),
            expected_mission_id=mission_id,
        )
        metadata = dict(store.read_metadata())
    elif initial_journal_mode == "delete":
        metadata, sealed_logical_sha256 = _store_root6_sealed_runtime_facts(
            paths=paths,
            mission_id=mission_id,
        )
        store = WorkspaceStore(paths, DOT6_PROJECT_ID)
    else:
        raise ValueError("Store root6 source has an unsupported journal mode")
    if (
        int(metadata["schema_version"]) != source_schema
        or int(metadata["root_digest_version"]) != source_root
        or str(metadata["operating_mode"]) != "mission_runtime"
    ):
        raise ValueError(
            f"Store root6 prerequisites require the exact schema{source_schema}/root{source_root} Mission source"
        )
    if initial_journal_mode == "delete":
        # The sealed owner has already checked this exact quiesced snapshot,
        # including Mission identity. Ordinary Store reads remain WAL-only.
        return store, metadata, sealed_logical_sha256
    lifecycle = str(metadata["lifecycle"])
    current_writer_epoch = metadata["current_writer_epoch"]
    if (lifecycle == RecoveryLifecycle.ACTIVE.value) != (
        current_writer_epoch is not None
    ):
        raise ValueError("Store root6 source writer state is inconsistent")
    if lifecycle == RecoveryLifecycle.ACTIVE.value:
        lease = store.reissue_writer_lease(attest_current_principal())
        metadata = dict(store.read_metadata())
        store.release_writer(
            lease,
            expected_project_commit=int(metadata["current_project_commit"]),
            expected_root_digest=str(metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                metadata["canonical_authority_digest"]
            ),
            lifecycle=RecoveryLifecycle.QUIESCED.value,
        )
    elif not (
        lifecycle == RecoveryLifecycle.QUIESCED.value
        and current_writer_epoch is None
    ):
        raise ValueError(
            "Store root6 prerequisites require the current writer or its exact quiesced replay"
        )

    sealed_metadata = dict(store.read_metadata())
    if (
        str(sealed_metadata["lifecycle"]) != RecoveryLifecycle.QUIESCED.value
        or sealed_metadata["current_writer_epoch"] is not None
    ):
        raise ValueError("Store root6 source writer did not become exactly quiesced")
    logical_sha256 = _read_only_logical_digest(paths.database)
    journal_mode = _sqlite_journal_mode(paths.database)
    if journal_mode == "wal":
        checkpoint = store.checkpoint_wal(
            mode="TRUNCATE",
            expected_project_commit=int(sealed_metadata["current_project_commit"]),
            expected_root_digest=str(sealed_metadata["current_root_digest"]),
            expected_canonical_authority_digest=str(
                sealed_metadata["canonical_authority_digest"]
            ),
        )
        if checkpoint[0] != 0 or checkpoint[2] < checkpoint[1]:
            raise ValueError("Store root6 source WAL did not checkpoint completely")
        connection = sqlite3.connect(
            str(paths.database), isolation_level=None, timeout=0
        )
        try:
            connection.execute("PRAGMA busy_timeout=0")
            connection.execute("PRAGMA synchronous=FULL")
            selected = connection.execute("PRAGMA journal_mode=DELETE").fetchone()
            if selected is None or str(selected[0]).lower() != "delete":
                raise ValueError("Store root6 source did not enter DELETE journal mode")
        finally:
            connection.close()
    elif journal_mode != "delete":
        raise ValueError("Store root6 source has an unsupported journal mode")
    _require_standalone_sqlite(paths.database, location="Store root6 live source")
    with paths.database.open("rb+") as stream:
        os.fsync(stream.fileno())
    _fsync_directory(paths.root)

    # Perform the existing full audit once, on the resulting sealed image.
    # Its metadata and Mission proof remain on that same immutable connection.
    final_metadata, sealed_logical_sha256 = _store_root6_sealed_runtime_facts(
        paths=paths,
        mission_id=mission_id,
    )
    if (
        final_metadata != sealed_metadata
        or sealed_logical_sha256 != logical_sha256
        or _sqlite_journal_mode(paths.database) != "delete"
    ):
        raise ValueError("Store root6 source changed while it was being sealed")
    return store, final_metadata, sealed_logical_sha256


@contextmanager
def _private_preparation_progress(arguments: argparse.Namespace):
    """Opt-in safe diagnostics; stdout remains the one exact final result.

    The Host owns lifetime/cancellation. These observations neither authorize
    work nor assert rollback, liveness, an ETA or a total across repeated passes.
    """
    if not getattr(arguments, "preparation_progress", False):
        yield
        return
    if arguments.verb not in {
        "owner-prepare-store-root6-prerequisites", "owner-prepare-store-root6-transition",
    }:
        raise ValueError("preparation progress is private to the two preparation owners")
    sequence = 0
    previous = None
    emitted_at = 0.0

    def publish(record):
        nonlocal sequence, previous, emitted_at
        now = time.monotonic()
        boundary = (previous is None or record["phase"] != previous["phase"]
                    or record["completed"] < previous["completed"]
                    or (record["total"] is not None and record["completed"] == record["total"]))
        if not boundary and now - emitted_at < 1.0:
            return
        sequence += 1
        frame = {"schema": "mr.preparation_progress.v1", "sequence": sequence, **record}
        sys.stderr.write(json.dumps(frame, sort_keys=True, separators=(",", ":")) + "\n")
        sys.stderr.flush()
        previous, emitted_at = record, now

    with preparation_progress_sink(publish):
        yield
        report_preparation_progress("preparation_complete", 1, 1)


def _run_owner_prepare_store_root6_prerequisites(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    verb = "owner-prepare-store-root6-prerequisites"
    _require_private_store_root6_invocation(options, verb=verb)
    request = _read_request(arguments.request)
    expected_keys = {
        "schema_version",
        "mission_id",
        "workspace_root",
        "source_release_sha",
        "target_release_sha",
        "source_backup_id",
        "migration_id",
        "target_backup_id",
    }
    target_schema_version = _decode_store_root6_request_target(
        request,
        schema_v1=STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION,
        schema_v3=STORE_ROOT6_PREREQUISITES_OWNER_REQUEST_SCHEMA_VERSION_V3,
        expected_keys=expected_keys,
        label="Store root6 prerequisite",
    )
    generation_options = {"target_schema_version": 12} if target_schema_version == 12 else {}
    mission_id = _require_asr0a_mission(request["mission_id"])
    paths = _store_root6_prerequisite_paths(request)
    source_release_sha = _require_store_root6_release(
        request["source_release_sha"], location="request.source_release_sha"
    )
    target_release_sha = _require_store_root6_release(
        request["target_release_sha"], location="request.target_release_sha"
    )
    if source_release_sha == target_release_sha:
        raise ValueError("Store root6 source and target releases must differ")
    if _read_owner_release_commit() != target_release_sha:
        raise ValueError(
            "Store root6 prerequisite target differs from the executing installed release"
        )
    source_backup_id = _require_store_root6_identity(
        request["source_backup_id"], location="request.source_backup_id"
    )
    migration_id = _require_store_root6_identity(
        request["migration_id"], location="request.migration_id"
    )
    target_backup_id = _require_store_root6_identity(
        request["target_backup_id"], location="request.target_backup_id"
    )
    if len({source_backup_id, migration_id, target_backup_id}) != 3:
        raise ValueError("Store root6 prerequisite operation identities must differ")

    try:
        source_path = paths.backups / source_backup_id
        target_path = paths.backups / target_backup_id
        if os.path.lexists(source_path) and os.path.lexists(target_path):
            # Replay has no external manifest selectors. Its existing passed
            # migration pins the source; the protected completed target is
            # matched to that migration's exact database by the same reader
            # used by export and cutover. Do not execute/rebackup it again.
            state = _read_request(str(
                paths.recovery / f"migration-{migration_id}" / "migration_state.json"
            ))
            target_manifest = _read_request(str(target_path / "manifest.json"))
            source, target, _source_portable, _target_portable, migration = (
                _inspect_store_root6_prepared_pair(
                    paths=paths, source_backup_id=source_backup_id,
                    source_manifest_sha256=state.get("backup_manifest_sha256"),
                    target_backup_id=target_backup_id,
                    target_manifest_sha256=target_manifest.get("manifest_sha256"),
                    migration_id=migration_id, target_schema_version=target_schema_version,
                )
            )
            _metadata, live_logical = _store_root6_sealed_runtime_facts(
                paths=paths, mission_id=mission_id,
            )
            if live_logical != migration["pre_logical_sha256"]:
                raise RecoveryError(
                    "migration_source_changed",
                    "Prepared source differs from the exact stopped live Store",
                )
            _verify_installed_release_canonical_archive(
                target.manifest.canonical, REPO_ROOT,
                executing_release_sha=target_release_sha,
            )
            report_preparation_progress("final_invariants", 1, 1)
            return _store_root6_prerequisite_result(
                request=request, paths=paths, source=source, target=target,
                migration=migration, target_schema_version=target_schema_version,
            )
        report_preparation_progress("source_seal", 0, 1)
        store, live_metadata, live_logical_sha256 = (
            _quiesce_and_seal_store_root6_source(
                paths=paths,
                mission_id=mission_id,
                **generation_options,
            )
        )
        report_preparation_progress("source_seal", 1, 1)
        report_preparation_progress("source_backup", 0, 1)
        if os.path.lexists(source_path):
            source, _source_report = inspect_installed_current_backup(
                store=store,
                backup_id=source_backup_id,
                mission_id=mission_id,
                project_id=DOT6_PROJECT_ID,
                installed_release_root=REPO_ROOT,
                executing_release_sha=target_release_sha,
                require_quiesced_current=True,
            )
        else:
            source, _source_report = create_installed_current_backup(
                store=store,
                cas=EvidenceCAS(paths),
                backup_id=source_backup_id,
                mission_id=mission_id,
                project_id=DOT6_PROJECT_ID,
                installed_release_root=REPO_ROOT,
                executing_release_sha=target_release_sha,
                require_quiesced_current=True,
            )
        report_preparation_progress("source_backup", 1, 1)
        report_preparation_progress("source_verify", 0, 1)
        source_portable = _portable_backup_report_from_verified(source)
        source_store = source.manifest.store
        source_database = source.path / source.manifest.sqlite_relative_path
        if (
            source_store.schema_version != int(live_metadata["schema_version"])
            or source_store.root_digest_version
            != int(live_metadata["root_digest_version"])
            or source_store.operating_mode != str(live_metadata["operating_mode"])
            or source_store.writer_lifecycle != str(live_metadata["lifecycle"])
            or source_store.current_writer_epoch
            != live_metadata["current_writer_epoch"]
            or source_store.root_identity != str(live_metadata["root_identity"])
            or source_store.project_commit_id
            != int(live_metadata["current_project_commit"])
            or source_store.project_root_digest
            != str(live_metadata["current_root_digest"])
            or source_store.transition_head
            != live_metadata["transition_head_digest"]
            or source_store.canonical_authority_digest
            != str(live_metadata["canonical_authority_digest"])
            or _read_only_logical_digest(source_database) != live_logical_sha256
        ):
            raise ValueError(
                "Store root6 source BackupSet differs from the exact stopped live Store"
            )
        report_preparation_progress("source_verify", 1, 1)
        report_preparation_progress("migration_prepare", 0, 1)
        plan = _prepare_offline_migration_from_verified(
            backup=source,
            target_schema_version=target_schema_version,
            lifecycle=RecoveryLifecycle.QUIESCED,
        )
        report_preparation_progress("migration_prepare", 1, 1)
        report_preparation_progress("migration_execute", 0, 1)
        migration = execute_offline_migration(
            plan=plan,
            backup=source,
            migration_id=migration_id,
            actor="rh_mission.store_root6_prerequisites",
        )
        report_preparation_progress("migration_execute", 1, 1)
        report_preparation_progress("target_backup", 0, 1)
        target = rebackup_verified_offline_migration(
            source_backup=source,
            migration_result=migration,
            backup_id=target_backup_id,
            authority_repo_root=REPO_ROOT,
            installed_release_sha=target_release_sha,
        )
        report_preparation_progress("target_backup", 1, 1)
        report_preparation_progress("target_verify", 0, 1)
        target_portable = _portable_backup_report_from_verified(target)
        _validate_store_root6_generations(source, target, **generation_options)
        report_preparation_progress("target_verify", 1, 1)
        report_preparation_progress("final_invariants", 0, 1)
        if (
            source.manifest.store.project_commit_id
            != int(live_metadata["current_project_commit"])
            or source.manifest.store.project_root_digest
            != str(live_metadata["current_root_digest"])
            or source.manifest.store.transition_head
            != live_metadata["transition_head_digest"]
            or migration.pre_logical_sha256 != live_logical_sha256
            or (
                source_portable.checkpoint_id,
                source_portable.checkpoint_sha256,
                source_portable.checkpoint_project_commit,
            )
            != (
                target_portable.checkpoint_id,
                target_portable.checkpoint_sha256,
                target_portable.checkpoint_project_commit,
            )
            or _store_root6_cas_inventory_sha256(source)
            != _store_root6_cas_inventory_sha256(target)
            # The logical digest includes every workspace_metadata field;
            # do not reopen this sealed source through an ordinary WAL read.
            or _read_only_logical_digest(paths.database) != live_logical_sha256
            or _sqlite_journal_mode(paths.database) != "delete"
            or _sqlite_journal_mode(
                source_database
            )
            != "delete"
            or _sqlite_journal_mode(
                target.path / target.manifest.sqlite_relative_path
            )
            != "delete"
        ):
            raise ValueError(
                "Store root6 prerequisite artifacts differ from the exact stopped source"
            )
    except (
        MigrationExecutionError,
        RecoveryError,
        ValueError,
        WorkspacePathError,
        WorkspaceStoreError,
        sqlite3.Error,
    ) as exc:
        raise MissionInterfaceError(
            getattr(exc, "code", "store_root6_prerequisites_invalid"), str(exc)
        ) from exc

    report_preparation_progress("final_invariants", 1, 1)
    return _store_root6_prerequisite_result(
        request=request, paths=paths, source=source, target=target,
        migration=migration.to_payload(), target_schema_version=target_schema_version,
    )


def _store_root6_prerequisite_result(
    *, request: Mapping[str, Any], paths: WorkspacePaths, source: Any, target: Any,
    migration: Mapping[str, Any], target_schema_version: int,
) -> Mapping[str, Any]:
    return {
        "schema_version": (
            STORE_ROOT6_PREREQUISITES_RESULT_SCHEMA_VERSION_V3
            if target_schema_version == 12 else STORE_ROOT6_PREREQUISITES_RESULT_SCHEMA_VERSION
        ),
        "status": "prepared",
        "mission_id": request["mission_id"],
        "workspace_root": str(paths.root),
        "source_release_sha": request["source_release_sha"],
        "target_release_sha": request["target_release_sha"],
        "source_backup_id": request["source_backup_id"],
        "source_backup_manifest_sha256": source.manifest.manifest_sha256,
        "migration_id": request["migration_id"],
        "migration_attempt_id": migration["attempt_id"],
        "migration_plan_sha256": migration["plan_sha256"],
        "target_backup_id": request["target_backup_id"],
        "target_backup_manifest_sha256": target.manifest.manifest_sha256,
        "source_schema_version": source.manifest.store.schema_version,
        "source_root_digest_version": source.manifest.store.root_digest_version,
        "target_schema_version": target.manifest.store.schema_version,
        "target_root_digest_version": target.manifest.store.root_digest_version,
        "writer_lifecycle": source.manifest.store.writer_lifecycle,
        "normalized_journal_mode": "delete",
        "mission_start_effect": "none",
        "release_selection_effect": "none",
        "provider_effect": "none",
        "canonical_effect": "none",
    }


def _publish_store_root6_exchange(
    *,
    paths: WorkspacePaths,
    exchange_database: Path,
    target_database: Path,
    target_sha256: str,
    target_length: int,
) -> None:
    recovery = paths.recovery.resolve(strict=True)
    exchange_parent = exchange_database.parent
    if exchange_parent.exists() or exchange_parent.is_symlink():
        if exchange_parent.is_symlink() or not exchange_parent.is_dir():
            raise ValueError("Store root6 exchange parent is not one ordinary directory")
        exchange_parent = exchange_parent.resolve(strict=True)
    else:
        exchange_parent.mkdir(mode=0o700)
        _fsync_directory(recovery)
        exchange_parent = exchange_parent.resolve(strict=True)
    if exchange_parent.parent != recovery:
        raise ValueError("Store root6 exchange parent escaped the fixed recovery root")
    os.chmod(exchange_parent, 0o700)
    pending = exchange_parent / ".workspace.sqlite3.pending"
    final = exchange_parent / "workspace.sqlite3"
    if final != exchange_database.resolve(strict=False):
        raise ValueError("Store root6 exchange database differs from its fixed slot")

    def valid_candidate(candidate: Path, *, expected_links: int = 1) -> bool:
        try:
            if candidate.is_symlink() or not candidate.is_file():
                return False
            metadata = candidate.stat()
            if (
                not metadata.st_size
                or getattr(metadata, "st_nlink", 1) != expected_links
            ):
                return False
            for suffix in ("-journal", "-wal", "-shm"):
                sidecar = Path(str(candidate) + suffix)
                if sidecar.exists() or sidecar.is_symlink():
                    return False
            return (
                _sqlite_file_sha256(candidate) == (target_sha256, target_length)
                and _sqlite_journal_mode(candidate) == "delete"
            )
        except (OSError, sqlite3.Error, ValueError, MigrationExecutionError):
            return False

    if final.exists() or final.is_symlink():
        if pending.exists() or pending.is_symlink():
            if (
                final.is_symlink()
                or pending.is_symlink()
                or not final.is_file()
                or not pending.is_file()
                or (pending.stat().st_dev, pending.stat().st_ino)
                != (final.stat().st_dev, final.stat().st_ino)
                or not valid_candidate(final, expected_links=2)
                or not valid_candidate(pending, expected_links=2)
            ):
                raise ValueError("Store root6 exchange publication is ambiguous")
            pending.unlink()
            _fsync_directory(exchange_parent)
        if not valid_candidate(final):
            raise ValueError("Store root6 exchange slot belongs to another database")
        return

    if pending.exists() or pending.is_symlink():
        if pending.is_symlink() or not pending.is_file():
            raise ValueError("Store root6 exchange pending slot is not one ordinary file")
        if not valid_candidate(pending):
            pending.unlink()
            _fsync_directory(exchange_parent)
    if not pending.exists():
        _copy_verified(
            target_database,
            pending,
            target_sha256,
            target_length,
        )
        os.chmod(pending, 0o600)
    if not valid_candidate(pending):
        pending.unlink(missing_ok=True)
        _fsync_directory(exchange_parent)
        raise ValueError("Store root6 target copy failed exact validation")
    try:
        os.link(pending, final, follow_symlinks=False)
    except TypeError:  # pragma: no cover - older Python compatibility
        os.link(pending, final)
    _fsync_directory(exchange_parent)
    pending.unlink()
    _fsync_directory(exchange_parent)
    if not valid_candidate(final):
        raise ValueError("Store root6 exchange publication changed after linking")


def _run_owner_inspect_prepared_target(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    """Authenticate retained preparation without executing or publishing it."""
    from systems.mathematical_research.packages.operational_backup import contract as framing

    verb = "owner-inspect-prepared-target"
    _require_private_store_root6_invocation(options, verb=verb)
    request = _read_request(arguments.request)
    if set(request) != {"schema_version", "request"} or request["schema_version"] != framing.PREPARED_OWNER_REQUEST_SCHEMA:
        raise ValueError("Prepared target owner request has the wrong closed shape")
    selected = framing.prepared_request(request["request"])
    if _read_owner_release_commit() != selected["inspection_release_sha"]:
        raise ValueError("Prepared inspector differs from the executing installed release")
    paths = _store_root6_prerequisite_paths({
        "workspace_root": str(MISSION_STATE_ROOT / "projects" / selected["mission_id"])
    })
    try:
        source, target, source_portable, target_portable, migration = _inspect_store_root6_prepared_pair(
            paths=paths, source_backup_id=selected["source_backup_id"],
            source_manifest_sha256=selected["source_backup_manifest_sha256"],
            target_backup_id=selected["target_backup_id"],
            target_manifest_sha256=selected["target_backup_manifest_sha256"],
            migration_id=selected["migration_id"], target_schema_version=selected["target_schema_version"],
        )
        if (migration["attempt_id"] != selected["migration_attempt_id"]
                or migration["plan_sha256"] != selected["migration_plan_sha256"]):
            raise RecoveryError("migration_identity_mismatch", "Retained migration attempt or plan differs")
        # Export is a copy of retained historical inputs, not a live cutover.
        # Live logical equality belongs to transition preparation below.
        _binding, bundle_sha, record_sha = _verify_installed_release_canonical_archive(
            target.manifest.canonical, REPO_ROOT, executing_release_sha=selected["inspection_release_sha"],
        )
        if (target.manifest.store.root_digest_version != selected["target_root_digest_version"]
                or _store_root6_cas_inventory_sha256(source) != _store_root6_cas_inventory_sha256(target)):
            raise RecoveryError("migration_identity_mismatch", "Prepared target generation or CAS closure differs")
    except (MigrationExecutionError, RecoveryError, WorkspaceStoreError, sqlite3.Error) as exc:
        raise MissionInterfaceError(getattr(exc, "code", "prepared_target_invalid"), str(exc)) from exc
    return {
        "schema_version": "mathematical_research.prepared_target_owner.v3",
        "request": selected,
        "owner": {
            "executing_release_sha": selected["inspection_release_sha"],
            "installed_release_record_sha256": record_sha,
            "installed_release_bundle_sha256": bundle_sha,
            "canonical_source_commit": target.manifest.canonical.source_commit,
        },
        "source_portable": asdict(source_portable),
        "portable": asdict(target_portable),
    }


def _run_owner_prepare_store_root6_transition(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    verb = "owner-prepare-store-root6-transition"
    _require_private_store_root6_invocation(options, verb=verb)
    request = _read_request(arguments.request)
    expected_keys = {
        "schema_version",
        "operation",
        "mission_id",
        "workspace_root",
        "exchange_database",
        "source_release_sha",
        "target_release_sha",
        "source_backup_id",
        "source_backup_manifest_sha256",
        "migration_id",
        "target_backup_id",
        "target_backup_manifest_sha256",
    }
    target_schema_version = _decode_store_root6_request_target(
        request,
        schema_v1=STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION,
        schema_v3=STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3,
        expected_keys=expected_keys,
        label="Store root6 preparation",
    )
    generation_options = {"target_schema_version": 12} if target_schema_version == 12 else {}
    if request["operation"] != "prepare":
        raise ValueError("Store root6 preparation request schema or operation is invalid")
    mission_id = _require_asr0a_mission(request["mission_id"])
    paths, exchange_database = _store_root6_paths(request)
    source_release_sha = _require_store_root6_release(
        request["source_release_sha"], location="request.source_release_sha"
    )
    target_release_sha = _require_store_root6_release(
        request["target_release_sha"], location="request.target_release_sha"
    )
    if source_release_sha == target_release_sha:
        raise ValueError("Store root6 source and target releases must differ")
    if _read_owner_release_commit() != target_release_sha:
        raise ValueError("Store root6 target differs from the executing installed release")
    source_backup_id = _require_store_root6_identity(
        request["source_backup_id"], location="request.source_backup_id"
    )
    target_backup_id = _require_store_root6_identity(
        request["target_backup_id"], location="request.target_backup_id"
    )
    migration_id = _require_store_root6_identity(
        request["migration_id"], location="request.migration_id"
    )
    if source_backup_id == target_backup_id:
        raise ValueError("Store root6 source and target BackupSets must differ")
    source_manifest_sha256 = _require_store_root6_digest(
        request["source_backup_manifest_sha256"],
        location="request.source_backup_manifest_sha256",
    )
    target_manifest_sha256 = _require_store_root6_digest(
        request["target_backup_manifest_sha256"],
        location="request.target_backup_manifest_sha256",
    )
    try:
        source, target, source_portable, target_portable, migration = _inspect_store_root6_prepared_pair(
            paths=paths, source_backup_id=source_backup_id,
            source_manifest_sha256=source_manifest_sha256,
            target_backup_id=target_backup_id, target_manifest_sha256=target_manifest_sha256,
            migration_id=migration_id, target_schema_version=target_schema_version,
        )
        if (
            source_portable.checkpoint_id is None
            or source_portable.checkpoint_sha256 is None
            or source_portable.checkpoint_project_commit is None
            or (
                target_portable.checkpoint_id,
                target_portable.checkpoint_sha256,
                target_portable.checkpoint_project_commit,
            )
            != (
                source_portable.checkpoint_id,
                source_portable.checkpoint_sha256,
                source_portable.checkpoint_project_commit,
            )
        ):
            raise RecoveryError(
                "checkpoint_invalid",
                "Store root6 target did not preserve the exact latest checkpoint",
            )
        _metadata, live_logical_sha256 = _store_root6_sealed_runtime_facts(
            paths=paths,
            mission_id=mission_id,
        )
        if live_logical_sha256 != migration["pre_logical_sha256"]:
            raise RecoveryError(
                "migration_source_changed",
                "live stopped Store differs from the verified migration source",
            )
        _publish_store_root6_exchange(
            paths=paths,
            exchange_database=exchange_database,
            target_database=target.path / target.manifest.sqlite_relative_path,
            target_sha256=target.manifest.sqlite_sha256,
            target_length=target.manifest.sqlite_length,
        )
    except (MigrationExecutionError, RecoveryError, sqlite3.Error) as exc:
        raise MissionInterfaceError(getattr(exc, "code", "store_root6_invalid"), str(exc)) from exc

    source_store = source.manifest.store
    target_store = target.manifest.store
    return {
        "schema_version": (
            STORE_ROOT6_TRANSITION_PREPARATION_SCHEMA_VERSION_V3
            if target_schema_version == 12 else STORE_ROOT6_TRANSITION_PREPARATION_SCHEMA_VERSION
        ),
        **generation_options,
        "mission_id": mission_id,
        "workspace_root": str(request["workspace_root"]),
        "exchange_database": str(request["exchange_database"]),
        "source_release_sha": source_release_sha,
        "target_release_sha": target_release_sha,
        "source_backup_id": source_backup_id,
        "source_backup_manifest_sha256": source_manifest_sha256,
        "migration_id": migration_id,
        "target_backup_id": target_backup_id,
        "target_backup_manifest_sha256": target_manifest_sha256,
        "source_logical_sha256": migration["pre_logical_sha256"],
        "target_logical_sha256": migration["post_logical_sha256"],
        "source_project_commit": source_store.project_commit_id,
        "target_project_commit": target_store.project_commit_id,
        "source_root_digest": source_store.project_root_digest,
        "target_root_digest": target_store.project_root_digest,
        "source_transition_head": source_store.transition_head,
        "target_transition_head": target_store.transition_head,
        "canonical_authority_digest": target_store.canonical_authority_digest,
        "checkpoint_id": source_portable.checkpoint_id,
        "checkpoint_sha256": source_portable.checkpoint_sha256,
        "checkpoint_project_commit": source_portable.checkpoint_project_commit,
        "cas_inventory_sha256": _store_root6_cas_inventory_sha256(target),
        "normalized_journal_mode": "delete",
    }


def _store_root6_runtime_facts(
    *,
    paths: WorkspacePaths,
    mission_id: str,
) -> tuple[Mapping[str, Any], str]:
    try:
        with closing(open_snapshot_connection(paths.database)) as connection:
            connection.execute("BEGIN")
            return _store_root6_snapshot_facts(
                store=WorkspaceStore(paths, DOT6_PROJECT_ID),
                connection=connection, mission_id=mission_id,
            )
    except sqlite3.Error as exc:
        raise ValueError("selected Store root6 database cannot be inspected") from exc


def _store_root6_sealed_runtime_facts(
    *,
    paths: WorkspacePaths,
    mission_id: str,
) -> tuple[Mapping[str, Any], str]:
    """Read live identity and logical equality for sealed preparation/cutover.

    Integrity of a newly created backup/migration is established by its owning
    operation. Comparing this stopped live image with that retained result does
    not require repeating its semantic audit.
    """

    _require_standalone_sqlite(
        paths.database,
        location="selected Store root6 database",
    )
    if _sqlite_journal_mode(paths.database) != "delete":
        raise ValueError("selected Store root6 source is not sealed in DELETE mode")
    with closing(open_immutable_snapshot_connection(paths.database)) as connection:
        connection.execute("BEGIN")
        metadata, logical_sha256 = _store_root6_snapshot_facts(
            store=WorkspaceStore(paths, DOT6_PROJECT_ID),
            connection=connection, mission_id=mission_id,
        )
    _require_standalone_sqlite(paths.database, location="selected Store root6 database")
    return metadata, logical_sha256


def _store_root6_snapshot_facts(
    *, store: WorkspaceStore, connection: sqlite3.Connection, mission_id: str,
) -> tuple[Mapping[str, Any], str]:
    metadata = dict(store._metadata(connection))
    mission_row = connection.execute(
        "SELECT r.payload_json, r.payload_digest "
        "FROM mission_head AS h "
        "JOIN mission_revision AS r "
        "ON r.object_id = h.object_id AND r.revision = h.revision "
        "WHERE h.object_id = ? AND h.payload_digest = r.payload_digest",
        (mission_id,),
    ).fetchone()
    mission = (
        None if mission_row is None
        else loads_strict_json_object(str(mission_row["payload_json"]))
    )
    if (mission is None or mission.get("mission_id") != mission_id
            or mission.get("project_id") != DOT6_PROJECT_ID):
        raise MissionInterfaceError(
            "mission_interface_identity_mismatch",
            "Expected current Mission owner is absent in the workspace.",
        )
    if (
        str(metadata["lifecycle"]) != RecoveryLifecycle.QUIESCED.value
        or metadata["current_writer_epoch"] is not None
    ):
        raise ValueError(
            "selected Store root6 database is not the exact quiesced target"
        )
    return metadata, _logical_database_digest(connection)


def _run_owner_open_store_root6_runtime(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
    *, _request_override: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    verb = "owner-open-store-root6-runtime"
    _require_private_store_root6_invocation(options, verb=verb)
    request = _read_request(arguments.request) if _request_override is None else _request_override
    expected_keys = {
        "schema_version",
        "operation",
        "mission_id",
        "workspace_root",
        "exchange_database",
        "target_release_sha",
        "target_backup_manifest_sha256",
        "target_logical_sha256",
        "target_project_commit",
        "target_root_digest",
        "target_transition_head",
        "canonical_authority_digest",
    }
    target_schema_version = _decode_store_root6_request_target(
        request,
        schema_v1=STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION,
        schema_v3=STORE_ROOT6_TRANSITION_OWNER_REQUEST_SCHEMA_VERSION_V3,
        expected_keys=expected_keys,
        label="Store root6 runtime",
    )
    if request["operation"] != "runtime":
        raise ValueError("Store root6 runtime request schema or operation is invalid")
    mission_id = _require_asr0a_mission(request["mission_id"])
    paths, exchange_database = _store_root6_paths(request)
    target_release_sha = _require_store_root6_release(
        request["target_release_sha"], location="request.target_release_sha"
    )
    if _read_owner_release_commit() != target_release_sha:
        raise ValueError("Store root6 runtime target differs from the installed release")
    target_backup_manifest_sha256 = _require_store_root6_digest(
        request["target_backup_manifest_sha256"],
        location="request.target_backup_manifest_sha256",
    )
    target_logical_sha256 = _require_store_root6_digest(
        request["target_logical_sha256"], location="request.target_logical_sha256"
    )
    target_root_digest = _require_store_root6_digest(
        request["target_root_digest"], location="request.target_root_digest"
    )
    target_transition_head = _require_store_root6_digest(
        request["target_transition_head"], location="request.target_transition_head"
    )
    canonical_authority_digest = _require_store_root6_digest(
        request["canonical_authority_digest"],
        location="request.canonical_authority_digest",
    )
    target_project_commit = request["target_project_commit"]
    if (
        isinstance(target_project_commit, bool)
        or not isinstance(target_project_commit, int)
        or target_project_commit < 1
    ):
        raise ValueError("request.target_project_commit must be one positive integer")
    _require_standalone_sqlite(exchange_database, location="Store root6 rollback database")
    _require_runtime_sqlite_path(paths.database, location="selected Store root6 database")

    def require_target(metadata: Mapping[str, Any], logical_sha256: str) -> None:
        if (
            int(metadata["schema_version"]) != target_schema_version
            or int(metadata["root_digest_version"]) != 6
            or str(metadata["operating_mode"]) != "mission_runtime"
            or metadata["current_writer_epoch"] is not None
            or int(metadata["current_project_commit"]) != target_project_commit
            or str(metadata["current_root_digest"]) != target_root_digest
            or str(metadata["transition_head_digest"]) != target_transition_head
            or str(metadata["canonical_authority_digest"])
            != canonical_authority_digest
            or logical_sha256 != target_logical_sha256
        ):
            raise ValueError("selected Store root6 database differs from its exact target")

    journal_mode = _sqlite_journal_mode(paths.database)
    if journal_mode not in {"delete", "wal"}:
        raise ValueError("selected Store root6 database has an unsupported journal mode")
    if journal_mode == "delete":
        metadata, logical_sha256 = _store_root6_sealed_runtime_facts(
            paths=paths,
            mission_id=mission_id,
        )
    else:
        metadata, logical_sha256 = _store_root6_runtime_facts(
            paths=paths,
            mission_id=mission_id,
        )
    require_target(metadata, logical_sha256)
    if journal_mode == "delete":
        connection = sqlite3.connect(str(paths.database), isolation_level=None, timeout=0)
        try:
            row = connection.execute("PRAGMA journal_mode=WAL").fetchone()
        finally:
            connection.close()
        if row is None or str(row[0]).lower() != "wal":
            raise ValueError("selected Store root6 database did not enter WAL mode")
    _require_runtime_sqlite_path(paths.database, location="selected Store root6 database")
    # Changing SQLite's journal mode changes no logical rows. The exact live
    # equality above remains applicable; read back the changed property only.
    if _sqlite_journal_mode(paths.database) != "wal":
        raise ValueError("selected Store root6 runtime journal mode is not WAL")
    # Persist the WAL header on both first execution and replay.  A crash may
    # occur after SQLite changes the header but before an earlier process gets
    # to its explicit fsync, so merely observing WAL is not durability proof.
    # Windows requires a writable descriptor; production Linux accepts the
    # same mode after the exact stopped-state checks above.
    with paths.database.open("rb+") as stream:
        os.fsync(stream.fileno())
    _fsync_directory(paths.root)
    return {
        "schema_version": (
            STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION_V3
            if target_schema_version == 12 else STORE_ROOT6_TRANSITION_RUNTIME_READY_SCHEMA_VERSION
        ),
        **({"target_schema_version": 12} if target_schema_version == 12 else {}),
        "mission_id": mission_id,
        "workspace_root": str(request["workspace_root"]),
        "target_release_sha": target_release_sha,
        "target_backup_manifest_sha256": target_backup_manifest_sha256,
        "target_logical_sha256": target_logical_sha256,
        "target_project_commit": target_project_commit,
        "target_root_digest": target_root_digest,
        "target_transition_head": target_transition_head,
        "canonical_authority_digest": canonical_authority_digest,
        "journal_mode": "wal",
        "provider_effect": "none",
    }


def _stopped_owner_store(
    options: Mapping[str, str | None], request: Mapping[str, Any], *, label: str,
) -> tuple[WorkspaceStore, Any]:
    """Use the selector's actual Host lock witness, without another lock owner.

    The existing selector remains responsible for stopped service containment,
    durable start fencing and exact launch preimages. This boundary reobserves
    the live lease and actual native profile before invoking the Store owner.
    """
    from systems.workstation_control.ops.rh_mission_selection import RuntimeLease, SelectionError
    from research_core.native_store import bridge_for
    from research_core.workspace_store import _owner_content_binding_at_cut

    workspace_root, project_id, mission_id = _require_workspace_options(options)
    for key, value in (("project_id", project_id), ("mission_id", mission_id)):
        _require_exact_text(value, location=key)
    release = _require_store_root6_release(request["target_release_sha"], location="request.target_release_sha")
    if release != _read_owner_release_commit():
        raise ValueError(f"{label} target differs from the executing installed release")
    witness = _require_closed_mapping(request["runtime_lease"],
        {"path", "identity", "sha256", "pid", "start_ticks", "uid"}, location="request.runtime_lease")
    _require_exact_text(witness["path"], location="request.runtime_lease.path")
    _require_store_root6_digest(witness["sha256"], location="request.runtime_lease.sha256")
    if (not isinstance(witness["identity"], list) or len(witness["identity"]) != 2
        or any(type(value) is not int or value < 0 for value in witness["identity"])
        or any(type(witness[key]) is not int or witness[key] <= 0 for key in ("pid", "start_ticks"))
        or type(witness["uid"]) is not int or witness["uid"] < 0):
        raise ValueError(f"{label} requires the exact live Host lease witness")
    lease = RuntimeLease(path=witness["path"], identity=tuple(witness["identity"]),
        sha256=witness["sha256"], pid=witness["pid"], start_ticks=witness["start_ticks"], uid=witness["uid"])
    try:
        lease.assert_held()
    except SelectionError as exc:
        raise ValueError(f"{label} Host lease is no longer held") from exc
    paths = WorkspacePaths.from_root(workspace_root)
    paths.revalidate_physical(require_root=True, require_database=True)
    store = WorkspaceStore(paths, project_id)
    # This bounded read authenticates the current native descriptor. A legacy
    # reader cannot silently become the writer needed by the empty native delta.
    with store._connection(read_only=True) as connection:  # noqa: SLF001
        connection.execute("BEGIN")
        metadata = store._metadata(connection)  # noqa: SLF001
        descriptor = _owner_content_binding_at_cut(connection, project_id=project_id,
            source_project_commit=int(metadata["current_project_commit"]))["owner_content_index"]
        bridge_for(connection).admitted_profile_digest(descriptor, for_write=True)
    try:
        lease.assert_held()
    except SelectionError as exc:
        raise ValueError(f"{label} Host lease changed during native admission") from exc
    return store, lease


def _run_owner_stopped_schema13(
    arguments: argparse.Namespace, options: Mapping[str, str | None], *, prepare: bool,
) -> Mapping[str, Any]:
    from systems.workstation_control.ops.rh_mission_selection import SelectionError

    request = _read_request(arguments.request)
    expected = {"schema_version", "target_release_sha", "runtime_lease"} | (
        {"operation_id", "attempt_id"} if prepare else {"mode", "transition_request"})
    _require_closed_mapping(request, expected, location="request")
    schema = ("mathematical_research.stopped_schema13_prepare_owner_request.v1" if prepare
              else "mathematical_research.stopped_schema13_transition_owner_request.v1")
    if request["schema_version"] != schema:
        raise ValueError("stopped schema13 owner request has another schema")
    _, project_id, mission_id = _require_workspace_options(options)
    if prepare:
        for key in ("operation_id", "attempt_id"):
            _require_exact_text(request[key], location=f"request.{key}")
    else:
        if request["mode"] not in {"apply_or_verify", "verify"}:
            raise ValueError("stopped schema13 mode must be apply_or_verify or verify")
        transition = request["transition_request"]
        if (not isinstance(transition, Mapping) or transition.get("schema") != "research-workspace-stopped-schema13.v1"
            or transition.get("project_id") != project_id or transition.get("mission_id") != mission_id):
            raise ValueError("stopped schema13 transition differs from its selected owner")
    store, lease = _stopped_owner_store(options, request, label="stopped schema13")
    if prepare:
        result = store.prepare_stopped_schema13_transition(mission_id=mission_id,
            operation_id=request["operation_id"], attempt_id=request["attempt_id"])
    else:
        result = store.transition_stopped_schema13(request=request["transition_request"], mode=request["mode"])
    try:
        lease.assert_held()
    except SelectionError as exc:
        raise ValueError("stopped schema13 completed with a changed Host lease; reconcile the exact original operation") from exc
    return deep_thaw(result)


def _checkpoint_source_recovery_command_id(
    *,
    mission_id: str,
    executing_release_sha: str,
    backup_id: str,
    backup_manifest_sha256: str,
    source_incarnation: str,
) -> str:
    identity = {
        "backup_id": backup_id,
        "backup_manifest_sha256": backup_manifest_sha256,
        "executing_release_sha": executing_release_sha,
        "mission_id": mission_id,
        "source_incarnation": source_incarnation,
    }
    return "checkpoint-source-recovery." + hashlib.sha256(
        canonical_json_bytes(identity)
    ).hexdigest()


def _run_owner_recover_checkpoint_source(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    verb = "owner-recover-checkpoint-source"
    _require_private_store_root6_invocation(options, verb=verb)
    request = _read_request(arguments.request)
    expected_keys = {
        "schema_version",
        "mission_id",
        "executing_release_sha",
        "backup_id",
        "backup_manifest_sha256",
        "source_incarnation",
        "command_id",
        "backup_materialization",
    }
    if "reuse_completed_verification" in request:
        expected_keys.add("reuse_completed_verification")
    if set(request) != expected_keys:
        raise ValueError("checkpoint-source recovery owner request has the wrong closed shape")
    reuse_completed_verification = request.get("reuse_completed_verification", False)
    if type(reuse_completed_verification) is not bool:
        raise ValueError("checkpoint-source recovery verification reuse must be an explicit boolean")
    if (
        request["schema_version"]
        != CHECKPOINT_SOURCE_TAKEOVER_OWNER_REQUEST_SCHEMA_VERSION
    ):
        raise ValueError("checkpoint-source recovery owner request schema is not current")
    mission_id = _require_asr0a_mission(request["mission_id"])
    executing_release_sha = _require_store_root6_release(
        request["executing_release_sha"],
        location="request.executing_release_sha",
    )
    if _read_owner_release_commit() != executing_release_sha:
        raise ValueError("checkpoint-source recovery differs from the executing release")
    backup_id = _require_exact_text(
        request["backup_id"], location="request.backup_id"
    )
    if not backup_id.startswith("asr0a."):
        raise ValueError("request.backup_id must be one ASR-0A BackupSet identity")
    _require_asr0a_generation(backup_id.removeprefix("asr0a."))
    backup_manifest_sha256 = _require_store_root6_digest(
        request["backup_manifest_sha256"],
        location="request.backup_manifest_sha256",
    )
    source_incarnation = _require_store_root6_digest(
        request["source_incarnation"], location="request.source_incarnation"
    )
    command_id = _require_exact_text(
        request["command_id"], location="request.command_id"
    )
    expected_command_id = _checkpoint_source_recovery_command_id(
        mission_id=mission_id,
        executing_release_sha=executing_release_sha,
        backup_id=backup_id,
        backup_manifest_sha256=backup_manifest_sha256,
        source_incarnation=source_incarnation,
    )
    if command_id != expected_command_id:
        raise ValueError("checkpoint-source recovery command identity is invalid")
    backup_materialization = request["backup_materialization"]
    if backup_materialization not in {"source", "imported"}:
        raise ValueError(
            "checkpoint-source recovery materialization must be source or imported"
        )
    source_root = _selected_mission_workspace_root(
        allow_missing_leaf=backup_materialization == "imported"
    )
    backup_directory = (
        source_root / "backups" / backup_id
        if backup_materialization == "source"
        else MISSION_STATE_ROOT
        / "checkpoint-source-import"
        / mission_id
        / "materialized"
        / backup_id
    )
    target_root = (
        MISSION_STATE_ROOT
        / "recovery"
        / mission_id
        / "checkpoint-source-successor"
    )
    try:
        result = deep_thaw(
            activate_portable_checkpoint_source_takeover_from_owner(
                backup_directory=backup_directory,
                source_root=source_root,
                target_root=target_root,
                installed_release_root=REPO_ROOT,
                executing_release_sha=executing_release_sha,
                expected_manifest_sha256=backup_manifest_sha256,
                mission_id=mission_id,
                command_id=command_id,
                reuse_completed_verification=reuse_completed_verification,
            )
        )
    except RecoveryError as exc:
        raise MissionInterfaceError(exc.code, str(exc)) from exc
    exact_keys = {
        "schema_version",
        "status",
        "disposition",
        "project_id",
        "mission_id",
        "backup_id",
        "backup_manifest_sha256",
        "source_incarnation",
        "source_root_identity",
        "target_root_identity",
        "project_commit",
        "root_digest",
        "transition_head",
        "writer_epoch",
        "writer_owner",
        "command_id",
    }
    if (
        not isinstance(result, dict)
        or set(result) != exact_keys
        or result.get("schema_version")
        != CHECKPOINT_SOURCE_TAKEOVER_OWNER_RESULT_SCHEMA_VERSION
        or result.get("status") != "active"
        or result.get("disposition")
        not in {
            "new_fixed_target",
            "sealed_target_replay",
            "incomplete_activation_replay",
            "active_replay",
        }
        or result.get("project_id") != DOT6_PROJECT_ID
        or result.get("mission_id") != mission_id
        or result.get("backup_id") != backup_id
        or result.get("backup_manifest_sha256") != backup_manifest_sha256
        or result.get("source_incarnation") != source_incarnation
        or result.get("command_id") != command_id
    ):
        raise MissionInterfaceError(
            "checkpoint_source_recovery_result_invalid",
            "checkpoint-source recovery returned a mismatched owner result",
        )
    return result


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


def _run_owner_model_migration(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    if set(request) != {
        "schema_version", "project_id", "mission_id", "workspace_root",
        "target_release_sha", "expected_mission_revision",
        "expected_mission_payload_sha256", "expected_canonical_authority_digest",
    }:
        raise ValueError("owner model migration request has the wrong closed shape")
    if request["schema_version"] != "mathematical_research.mission_model_policy_migration_request.v1":
        raise ValueError("owner model migration request schema is not current")
    for name, selected in (("project_id", project_id), ("mission_id", mission_id)):
        if _require_exact_text(request[name], location=f"request.{name}") != selected:
            raise ValueError(f"owner model migration differs from the {name} selector")
    requested_root = Path(_require_exact_text(request["workspace_root"], location="request.workspace_root"))
    selected_root = Path(workspace_root)
    if not requested_root.is_absolute() or not selected_root.is_absolute():
        raise ValueError("owner model migration workspace root must be absolute")
    if requested_root.resolve(strict=True) != selected_root.resolve(strict=True):
        raise ValueError("owner model migration differs from the workspace selector")
    release = _require_exact_text(request["target_release_sha"], location="request.target_release_sha")
    if _FULL_GIT_COMMIT.fullmatch(release) is None or _read_owner_release_commit() != release:
        raise ValueError("owner model migration target differs from the installed release")
    revision = request["expected_mission_revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("owner model migration requires a positive exact Mission revision")
    for name in ("expected_mission_payload_sha256", "expected_canonical_authority_digest"):
        value = request[name]
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
            raise ValueError(f"request.{name} must be one lowercase SHA-256")
    interface = MissionInterface.open(
        selected_root, expected_project_id=project_id, expected_mission_id=mission_id,
    )
    return interface.migrate_model_policy_from_owner(
        expected_mission_revision=revision,
        expected_mission_payload_sha256=request["expected_mission_payload_sha256"],
        expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
    )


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


def _stopped_transition_request(
    arguments: argparse.Namespace, options: Mapping[str, str | None], *,
    transition_schema: str, owner_schema: str, extra_fields: set[str],
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Select the released domain and exact physical Mission named by the paired owner."""
    if arguments.request == "-":
        raw = sys.stdin.buffer.read((1 << 20) + 1)
        if len(raw) > (1 << 20):
            raise ValueError("owner transition request exceeds its bounded stdin size")
        request = loads_strict_json_object(raw)
    else:
        request = _read_request(arguments.request)
    _require_closed_mapping(request, {"schema_version", "mode", "target_release_sha", "runtime_lease",
                                      "transition_request"}, location="request")
    if request["schema_version"] != owner_schema:
        raise ValueError("owner transition request has another schema")
    mode = request["mode"]
    if mode not in {"validate", "apply_or_verify", "verify"}:
        raise ValueError("owner transition mode must be validate, apply_or_verify or verify")
    transition = _require_closed_mapping(request["transition_request"], {
        "schema", "project_id", "mission_id", "workspace_root", "target_release_sha",
        "workspace_identity", "database_identity", "expected_mission_revision",
        "expected_mission_payload_sha256", "expected_canonical_authority_digest",
        "expected_store_cut",
    } | extra_fields, location="request.transition_request")
    root, project_id, mission_id = _require_workspace_options(options)
    selected_root = Path(root)
    if (transition["schema"] != transition_schema
            or transition["project_id"] != project_id or transition["mission_id"] != mission_id
            or transition["workspace_root"] != str(selected_root)
            or not selected_root.is_absolute() or selected_root.resolve(strict=True) != selected_root
            or transition["target_release_sha"] != request["target_release_sha"]
            or request["target_release_sha"] != _read_owner_release_commit()):
        raise ValueError("owner transition differs from its selected owner, physical root or installed release")
    revision = transition["expected_mission_revision"]
    if type(revision) is not int or revision < 1:
        raise ValueError("owner transition requires an exact positive Mission revision")
    for key in ("expected_mission_payload_sha256", "expected_canonical_authority_digest"):
        _require_store_root6_digest(transition[key], location="transition." + key)
    for key, path in (("workspace_identity", selected_root),
                      ("database_identity", selected_root / "workspace.sqlite3")):
        value = _require_closed_mapping(transition[key], {"device", "inode"}, location="transition." + key)
        actual = path.stat()
        if (any(type(value[name]) is not int or value[name] < 0 for name in ("device", "inode"))
                or value != {"device": actual.st_dev, "inode": actual.st_ino}):
            raise ValueError("owner transition differs from its exact " + key)
    return request, transition


def _run_owner_model_transition(
    arguments: argparse.Namespace, options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    from systems.workstation_control.ops.rh_mission_selection import MODEL_POLICY_TRANSITION, SelectionError

    request, transition = _stopped_transition_request(
        arguments, options, transition_schema=MODEL_POLICY_TRANSITION,
        owner_schema="mathematical_research.mission_model_policy_transition_owner_request.v1",
        extra_fields={"target_selection", "target_profile_sha256"})
    _require_store_root6_digest(transition["target_profile_sha256"], location="transition.target_profile_sha256")
    mission_id = transition["mission_id"]
    mode = request["mode"]
    revision = transition["expected_mission_revision"]
    raw_target = transition["target_selection"]
    selection_keys = {"model", "reasoning_effort"}
    if isinstance(raw_target, Mapping) and "role1_collaboration" in raw_target:
        selection_keys |= {"helper_reasoning_effort", "role1_collaboration"}
    elif isinstance(raw_target, Mapping) and "helper_reasoning_effort" in raw_target:
        selection_keys.add("helper_reasoning_effort")
    target = _require_closed_mapping(raw_target, selection_keys,
                                     location="transition.target_selection")
    target_collaboration = (
        validate_role1_collaboration(
            target["role1_collaboration"], "transition.target_selection.role1_collaboration"
        )
        if "role1_collaboration" in target
        else None
    )
    profile_read = _read_owner_model_profile()
    profile = profile_read["profile"]
    if (profile_read["profile_sha256"] != transition["target_profile_sha256"]
            or profile.get("provider") not in SUPPORTED_EXECUTION_PROVIDERS
            or any(target[key] != profile[key] for key in ("model", "reasoning_effort"))
            or ("helper_reasoning_effort" in target
                and target["helper_reasoning_effort"] != profile.get("helper_reasoning_effort", profile["reasoning_effort"]))):
        raise ValueError("model policy target differs from the exact installed release profile")
    if target_collaboration is not None and target_collaboration["mode"] == "paired":
        peer_profile = profile.get("peer_runtime")
        if (profile.get("schema_version") != "workstation_control.rh_model_runtime_profile.v3"
                or not isinstance(peer_profile, Mapping)):
            raise ValueError("paired role1_collaboration requires an installed v3 release profile with matching peer_runtime")
        if (target_collaboration["peer_provider"] != peer_profile.get("provider")
                or target_collaboration["peer_runtime"] != peer_profile.get("runtime")
                or target_collaboration["peer_model"] != peer_profile.get("model")
                or target_collaboration["peer_reasoning_effort"] != peer_profile.get("reasoning_effort")):
            raise ValueError("model policy target peer collaboration differs from the exact installed release peer_runtime")
    store, lease = _stopped_owner_store(options, request, label="model policy transition")
    if lease.uid != os.geteuid():
        raise ValueError("model policy owner must execute as the actual Host lease principal")
    source = store.get_revision(RevisionRef(TypedWorkspaceId(IdentityKind.MISSION, mission_id), revision))
    if source is None or source.payload_digest != transition["expected_mission_payload_sha256"]:
        raise ValueError("model policy transition original Mission preimage is absent or changed")
    source_policy = source.payload["execution_policy"]
    source_provider = source_policy.get("provider")
    if source_provider not in SUPPORTED_EXECUTION_PROVIDERS or profile["provider"] != source_provider:
        raise ValueError("model policy target provider differs from the source Mission provider; cross-provider migration is unsupported")
    if "runtime" in profile and "runtime" in source_policy and profile["runtime"] != source_policy["runtime"]:
        raise ValueError("model policy target runtime differs from the source Mission runtime; cross-runtime migration is unsupported")
    if "helper_reasoning_effort" not in target:
        # The legacy model-only shape preserves the original helper policy. In
        # v3/v4 that can differ from root effort; never infer it from the new model
        # or quietly select the installed profile's helper setting instead.
        preserved_helper = source_policy.get("helper_reasoning_effort", source_policy["reasoning_effort"])
        if preserved_helper != profile.get("helper_reasoning_effort", profile["reasoning_effort"]):
            raise ValueError("model policy target differs from the exact installed release profile helper effort")
    if "role1_collaboration" not in target:
        preserved_collab = source_policy.get("role1_collaboration")
        if isinstance(preserved_collab, Mapping) and preserved_collab.get("mode") == "paired":
            peer_profile = profile.get("peer_runtime")
            if (profile.get("schema_version") != "workstation_control.rh_model_runtime_profile.v3"
                    or not isinstance(peer_profile, Mapping)
                    or preserved_collab.get("peer_provider") != peer_profile.get("provider")
                    or preserved_collab.get("peer_runtime") != peer_profile.get("runtime")
                    or preserved_collab.get("peer_model") != peer_profile.get("model")
                    or preserved_collab.get("peer_reasoning_effort") != peer_profile.get("reasoning_effort")):
                raise ValueError("model policy target preserves paired role1_collaboration without a matching installed release peer_runtime")
    interface = MissionInterface(store=store, cas=EvidenceCAS(store.paths), expected_mission_id=mission_id)
    inputs = {key: transition[key] for key in ("expected_mission_revision", "expected_mission_payload_sha256",
        "expected_canonical_authority_digest", "expected_store_cut", "target_selection")}
    if mode == "validate":
        result = deep_thaw(interface.validate_model_policy_transition_from_owner(**inputs))
    else:
        applied = None
        if mode == "apply_or_verify":
            applied = interface.transition_model_policy_from_owner(**inputs)
        # An old successful command receipt is not proof of current selection.
        # This read also rejects any intervening writer, even one with no write.
        result = deep_thaw(interface.verify_model_policy_transition_from_owner(**inputs))
        if applied is not None:
            result["transition_replayed"] = applied["replayed"]
    try:
        lease.assert_held()
    except SelectionError as exc:
        raise ValueError("model policy owner lost its Host lease; preserve the fence and reconcile the exact original operation") from exc
    result["model_runtime_profile"] = deep_thaw(profile_read)
    return result


def _run_owner_purpose_transition(
    arguments: argparse.Namespace, options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    from research_core.workspace_paths import stable_principal_owner_binding
    from systems.workstation_control.ops.rh_mission_selection import PURPOSE_TRANSITION, SelectionError

    request, transition = _stopped_transition_request(
        arguments, options, transition_schema=PURPOSE_TRANSITION,
        owner_schema="mathematical_research.mission_purpose_transition_owner_request.v1",
        extra_fields=set())
    store, lease = _stopped_owner_store(options, request, label="scientific purpose transition")
    if lease.uid != os.geteuid():
        raise ValueError("purpose update must execute as the actual Host lease principal")
    attestation = attest_current_principal()
    basis = {key: transition[key] for key in ("project_id", "mission_id", "expected_mission_revision",
        "expected_mission_payload_sha256", "expected_canonical_authority_digest", "expected_store_cut")}
    basis.update(schema_version="mathematical_research.mission_purpose_transition_request.v1",
                 writer_owner=stable_principal_owner_binding(attestation))
    revision = basis["expected_mission_revision"]
    args = dict(mission_id=basis["mission_id"], expected_head_revision=revision,
        expected_head_payload_digest=basis["expected_mission_payload_sha256"],
        expected_canonical_authority_digest=basis["expected_canonical_authority_digest"],
        expected_store_cut=basis["expected_store_cut"], principal_attestation=attestation,
        command_id="owner-purpose-transition:" + hashlib.sha256(canonical_json_bytes(basis)).hexdigest())
    if request["mode"] == "validate":
        result = deep_thaw(store.validate_mission_purpose_transition(**args))
    else:
        args["actor"] = "rh-mission-owner-purpose-transition"
        applied = store.transition_mission_purpose(**args) if request["mode"] == "apply_or_verify" else None
        outcome = store.verify_mission_purpose_transition(**args)
        identity = TypedWorkspaceId(IdentityKind.MISSION, basis["mission_id"])
        source = store.get_revision(RevisionRef(identity, revision))
        target = store.get_revision(RevisionRef(identity, revision + 1))
        if (source is None or target is None or source.payload_digest != basis["expected_mission_payload_sha256"]
                or outcome.changed_heads != (target.reference,)):
            raise WorkspaceIntegrityError("scientific purpose update lost its exact source or target revision")
        result = {
            "schema_version": "mathematical_research.mission_purpose_transition_verification.v1",
            "status": "verified", "current_target_verified": True, "writes": False,
            "project_id": store.project_id, "mission_id": basis["mission_id"], "command_id": outcome.command_id,
            "source_mission_ref": {"revision": revision, "payload_sha256": source.payload_digest},
            "target_mission_ref": {"revision": revision + 1, "payload_sha256": target.payload_digest},
            "source_purpose": deep_thaw(source.payload["purpose"]), "target_purpose": deep_thaw(target.payload["purpose"]),
            "committed_store_cut": {"project_commit": outcome.project_commit, "current_root_digest": outcome.root_digest,
                "transition_head_digest": outcome.transition_digest, "canonical_authority_digest": basis["expected_canonical_authority_digest"]},
        }
        if applied is not None:
            result["transition_replayed"] = applied.replayed
    try:
        lease.assert_held()
    except SelectionError as exc:
        raise ValueError("scientific purpose owner lost its Host lease; reconcile the original operation") from exc
    return result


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
    scientific_keys = {
        "schema_version", "expected_mission_revision", "expected_mission_payload_sha256",
        "expected_canonical_authority_digest", "expected_store_cut", "context_document",
    }
    if set(request) != scientific_keys | {
        "operation", "project_id", "mission_id", "workspace_root", "target_release_sha", "runtime_request",
    } or request["schema_version"] != "mathematical_research.mission_scientific_context_initialization_request.v1":
        raise ValueError("scientific initialization request has the wrong closed shape")
    if request["operation"] not in {"validate", "commit"}:
        raise ValueError("scientific initialization operation is invalid")
    root = Path(workspace_root)
    if (request["project_id"] != project_id or project_id != DOT6_PROJECT_ID
        or request["mission_id"] != mission_id or mission_id != DOT6_MISSION_ID
        or not root.is_absolute() or Path(request["workspace_root"]).resolve(strict=True) != root.resolve(strict=True)
        or _read_owner_release_commit() != request["target_release_sha"]):
        raise ValueError("scientific initialization differs from its selected owner")
    runtime_request = request["runtime_request"]
    if not isinstance(runtime_request, dict) or any(runtime_request.get(key) != request[key] for key in (
        "mission_id", "workspace_root", "target_release_sha",
    )):
        raise ValueError("scientific initialization runtime preimage is not exactly bound")
    cut = request["expected_store_cut"]
    if cut != {
        "project_commit": runtime_request.get("target_project_commit"),
        "current_root_digest": runtime_request.get("target_root_digest"),
        "transition_head_digest": runtime_request.get("target_transition_head"),
        "canonical_authority_digest": runtime_request.get("canonical_authority_digest"),
    }:
        raise ValueError("scientific initialization Store cut differs from the prepared target")
    paths = WorkspacePaths(root)
    store = WorkspaceStore(paths, project_id)
    scientific = {key: request[key] for key in scientific_keys}
    result: dict[str, Any] = {
        "schema_version": "mathematical_research.mission_scientific_context_initialization_owner_result.v1",
        "operation": request["operation"],
        "request_sha256": hashlib.sha256(canonical_json_bytes(scientific)).hexdigest(),
        "initialization": None, "runtime_target": None,
    }
    if request["operation"] == "validate":
        # No WAL header change, writer claim or provider effect occurs before
        # the Host durably closes rollback. This same snapshot authenticates
        # the unchanged prepared image and scientific source qualifications;
        # it need not repeat the completed migration's full integrity audit.
        _require_standalone_sqlite(paths.database, location="scientific initialization target")
        connection = open_immutable_snapshot_connection(paths.database)
        try:
            connection.execute("BEGIN")
            metadata = store._metadata(connection)
            if metadata["current_project_commit"] != cut["project_commit"]:
                raise ValueError("scientific initialization target differs from its prepared image")
            # Reject inadmissible writer/request/source qualifications before
            # scanning the complete logical image. Both checks still use this
            # exact immutable snapshot, and neither authorizes a write.
            store.validate_scientific_context_initialization(
                mission_id=mission_id, expected_head_revision=request["expected_mission_revision"],
                expected_head_payload_digest=request["expected_mission_payload_sha256"],
                context_document=request["context_document"], expected_store_cut=cut,
                expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
                principal_attestation=attest_current_principal(), _connection_override=connection,
            )
            if _logical_database_digest(connection) != runtime_request.get("target_logical_sha256"):
                raise ValueError("scientific initialization target differs from its prepared image")
        finally:
            connection.close()
        return result
    if _sqlite_journal_mode(paths.database) == "delete":
        # Only the already-closed Host command may enter this branch. On
        # lost-ack replay WAL is already open and the Core command's immutable
        # identity, not stale pre-write head guards, selects the original result.
        _run_owner_open_store_root6_runtime(arguments, {key: None for key in options}, _request_override=runtime_request)
    interface = MissionInterface.open(root, expected_project_id=project_id, expected_mission_id=mission_id)
    initialization = interface.initialize_scientific_context_from_owner(
        expected_mission_revision=request["expected_mission_revision"],
        expected_mission_payload_sha256=request["expected_mission_payload_sha256"],
        expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
        expected_store_cut=cut, context_document=request["context_document"],
    )
    metadata, logical = _store_root6_runtime_facts(paths=paths, mission_id=mission_id)
    if (metadata["lifecycle"] != "quiesced" or metadata["current_writer_epoch"] is not None
        or metadata["current_project_commit"] != initialization["project_commit"]
        or metadata["current_root_digest"] != initialization["current_root_digest"]
        or metadata["transition_head_digest"] != initialization["transition_head_digest"]
        or metadata["canonical_authority_digest"] != initialization["canonical_authority_digest"]):
        raise ValueError("scientific initialization no longer owns the stopped post-initialization cut")
    result["initialization"] = initialization
    result["runtime_target"] = {
        "target_logical_sha256": logical, "target_project_commit": initialization["project_commit"],
        "target_root_digest": initialization["current_root_digest"],
        "target_transition_head": initialization["transition_head_digest"],
        "canonical_authority_digest": initialization["canonical_authority_digest"],
    }
    return result


def _run_owner_content_storage_maintenance(
    arguments: argparse.Namespace, options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    if set(request) != {
        "schema_version", "project_id", "mission_id", "workspace_root", "target_release_sha",
        "expected_project_commit", "expected_root_digest", "expected_canonical_authority_digest", "compact",
    } or request["schema_version"] != "mathematical_research.owner_content_storage_maintenance_request.v1":
        raise ValueError("owner content storage maintenance request has the wrong closed shape")
    root = Path(workspace_root)
    requested_root = Path(_require_exact_text(request["workspace_root"], location="request.workspace_root"))
    release = _require_exact_text(request["target_release_sha"], location="request.target_release_sha")
    if ((request["project_id"], request["mission_id"]) != (project_id, mission_id)
        or (project_id, mission_id) not in _ENROLLED_MISSIONS
        or not root.is_absolute() or not requested_root.is_absolute()
        or requested_root.resolve(strict=True) != root.resolve(strict=True)
        or _FULL_GIT_COMMIT.fullmatch(release) is None or _read_owner_release_commit() != release):
        raise ValueError("owner content storage maintenance differs from its selected owner")
    commit = request["expected_project_commit"]
    if type(commit) is not int or commit < 1 or type(request["compact"]) is not bool:
        raise ValueError("owner content storage maintenance requires an exact positive project commit and Boolean compaction selector")
    for name in ("expected_root_digest", "expected_canonical_authority_digest"):
        if not isinstance(request[name], str) or re.fullmatch(r"[0-9a-f]{64}", request[name]) is None:
            raise ValueError(f"request.{name} must be one lowercase SHA-256")
    # The stopped Host retains a suspended Goal's active Store writer. Reissue
    # only that same OS principal's existing capability; do not release/reclaim
    # it or open a Mission. The Store preserves custody and the exact logical
    # cut under its checkpoint-source lock throughout physical maintenance.
    store = WorkspaceStore(WorkspacePaths.from_root(root), project_id)
    metadata = store.read_metadata()
    retained_writer_lease = (
        store.reissue_writer_lease(attest_current_principal())
        if metadata["current_writer_epoch"] is not None else None
    )
    return store.maintain_owner_content_storage(
        expected_project_commit=commit,
        expected_root_digest=request["expected_root_digest"],
        expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
        compact=request["compact"],
        retained_writer_lease=retained_writer_lease,
    ).to_mapping()


def _run_owner_scientific_context_revision(
    arguments: argparse.Namespace, options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    if set(request) != {
        "schema_version", "project_id", "mission_id", "workspace_root", "target_release_sha",
        "expected_mission_revision", "expected_mission_payload_sha256",
        "expected_canonical_authority_digest", "expected_store_cut", "update",
    } or request["schema_version"] != "mathematical_research.mission_scientific_context_revision_request.v1":
        raise ValueError("stopped scientific revision request has the wrong closed shape")
    root = Path(workspace_root)
    requested_root = Path(_require_exact_text(request["workspace_root"], location="request.workspace_root"))
    release = _require_exact_text(request["target_release_sha"], location="request.target_release_sha")
    if ((request["project_id"], request["mission_id"]) != (project_id, mission_id)
        or (project_id, mission_id) not in _ENROLLED_MISSIONS
        or not root.is_absolute() or not requested_root.is_absolute()
        or requested_root.resolve(strict=True) != root.resolve(strict=True)
        or _FULL_GIT_COMMIT.fullmatch(release) is None or _read_owner_release_commit() != release):
        raise ValueError("stopped scientific revision differs from its selected owner")
    revision = request["expected_mission_revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("stopped scientific revision requires a positive exact Mission revision")
    for name in ("expected_mission_payload_sha256", "expected_canonical_authority_digest"):
        if not isinstance(request[name], str) or re.fullmatch(r"[0-9a-f]{64}", request[name]) is None:
            raise ValueError(f"request.{name} must be one lowercase SHA-256")
    update = request["update"]
    if (not isinstance(update, dict) or set(update) != {"context_id", "expected_head", "create", "patch"}
        or update["create"] is not None or not isinstance(update["expected_head"], dict)
        or not isinstance(update["patch"], dict)):
        raise ValueError("stopped scientific revision requires an exact existing Context patch")
    # The current Store owner performs CAS, reference and quiescent-custody
    # checks atomically. Do not fabricate an Epoch, reopen a prepared image,
    # run an audit or inspect newer heads before immutable replay selection.
    interface = MissionInterface.open(root, expected_project_id=project_id, expected_mission_id=mission_id)
    return interface.revise_scientific_context_from_owner(
        expected_mission_revision=revision,
        expected_mission_payload_sha256=request["expected_mission_payload_sha256"],
        expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
        expected_store_cut=request["expected_store_cut"], update=update,
    )


def _run_owner_scientific_context_binding(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    if set(request) != {
        "schema_version", "project_id", "mission_id", "workspace_root",
        "target_release_sha", "expected_mission_revision",
        "expected_mission_payload_sha256", "expected_canonical_authority_digest",
        "context_id", "expected_context_revision", "expected_context_payload_sha256",
    }:
        raise ValueError("owner scientific Context binding request has the wrong closed shape")
    if request["schema_version"] != "mathematical_research.mission_scientific_context_binding_request.v1":
        raise ValueError("owner scientific Context binding request schema is not current")
    for name, selected in (("project_id", project_id), ("mission_id", mission_id)):
        if _require_exact_text(request[name], location=f"request.{name}") != selected:
            raise ValueError(f"owner scientific Context binding differs from the {name} selector")
    requested_root = Path(_require_exact_text(request["workspace_root"], location="request.workspace_root"))
    selected_root = Path(workspace_root)
    if not requested_root.is_absolute() or not selected_root.is_absolute():
        raise ValueError("owner scientific Context binding workspace root must be absolute")
    if requested_root.resolve(strict=True) != selected_root.resolve(strict=True):
        raise ValueError("owner scientific Context binding differs from the workspace selector")
    release = _require_exact_text(request["target_release_sha"], location="request.target_release_sha")
    if _FULL_GIT_COMMIT.fullmatch(release) is None or _read_owner_release_commit() != release:
        raise ValueError("owner scientific Context binding target differs from the installed release")
    for name in ("expected_mission_revision", "expected_context_revision"):
        revision = request[name]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError(f"request.{name} must be one positive exact revision")
    for name in (
        "expected_mission_payload_sha256", "expected_context_payload_sha256",
        "expected_canonical_authority_digest",
    ):
        digest = request[name]
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError(f"request.{name} must be one lowercase SHA-256")
    context_id = TypedWorkspaceId(IdentityKind.CONTEXT, request["context_id"]).value
    if context_id.startswith("context:"):
        raise ValueError("owner scientific Context binding requires a bare Context identity")
    interface = MissionInterface.open(
        selected_root, expected_project_id=project_id, expected_mission_id=mission_id,
    )
    return interface.bind_scientific_context_from_owner(
        expected_mission_revision=request["expected_mission_revision"],
        expected_mission_payload_sha256=request["expected_mission_payload_sha256"],
        expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
        context_id=context_id,
        expected_context_revision=request["expected_context_revision"],
        expected_context_payload_sha256=request["expected_context_payload_sha256"],
    )


def _run_owner_mission_reauthorization(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    request = _read_request(arguments.request)
    if set(request) != {
        "schema_version", "project_id", "mission_id", "workspace_root",
        "target_release_sha", "expected_mission_revision",
        "expected_mission_payload_sha256", "executive_epoch_id", "root_thread_id",
        "expected_terminal_event_sha256", "expected_canonical_authority_digest",
    }:
        raise ValueError("owner Mission reauthorization request has the wrong closed shape")
    if request["schema_version"] != "mathematical_research.mission_reauthorization_request.v1":
        raise ValueError("owner Mission reauthorization request schema is not current")
    for name, selected in (("project_id", project_id), ("mission_id", mission_id)):
        if _require_exact_text(request[name], location=f"request.{name}") != selected:
            raise ValueError(f"owner Mission reauthorization differs from the {name} selector")
    requested_root = Path(_require_exact_text(request["workspace_root"], location="request.workspace_root"))
    selected_root = Path(workspace_root)
    if not requested_root.is_absolute() or not selected_root.is_absolute():
        raise ValueError("owner Mission reauthorization workspace root must be absolute")
    if requested_root.resolve(strict=True) != selected_root.resolve(strict=True):
        raise ValueError("owner Mission reauthorization differs from the workspace selector")
    release = _require_exact_text(request["target_release_sha"], location="request.target_release_sha")
    if _FULL_GIT_COMMIT.fullmatch(release) is None or _read_owner_release_commit() != release:
        raise ValueError("owner Mission reauthorization target differs from the installed release")
    revision = request["expected_mission_revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValueError("owner Mission reauthorization requires a positive exact Mission revision")
    for name in (
        "expected_mission_payload_sha256", "expected_terminal_event_sha256",
        "expected_canonical_authority_digest",
    ):
        value = request[name]
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
            raise ValueError(f"request.{name} must be one lowercase SHA-256")
    for name in ("executive_epoch_id", "root_thread_id"):
        _require_exact_text(request[name], location=f"request.{name}")
    interface = MissionInterface.open(
        selected_root, expected_project_id=project_id, expected_mission_id=mission_id,
    )
    return interface.reauthorize_mission_from_owner(
        expected_mission_revision=revision,
        expected_mission_payload_sha256=request["expected_mission_payload_sha256"],
        executive_epoch_id=request["executive_epoch_id"],
        root_thread_id=request["root_thread_id"],
        expected_terminal_event_sha256=request["expected_terminal_event_sha256"],
        expected_canonical_authority_digest=request["expected_canonical_authority_digest"],
    )


def _dot6_owner_request(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
    *,
    execute: bool,
) -> tuple[Path, str, Path, str, str | None, str | None]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    if project_id != DOT6_PROJECT_ID or mission_id != DOT6_MISSION_ID:
        raise MissionInterfaceError(
            "dot6_successor_binding_mismatch",
            "The specialized successor owner accepts only the retained .6 Mission.",
        )
    request = _read_request(arguments.request)
    expected_keys = {
        "schema_version",
        "mission_id",
        "workspace_root",
        "target_release",
    }
    if execute:
        expected_keys.add("backup_id")
        expected_keys.add("backup_manifest_sha256")
        expected_keys.add("target_release_root")
        expected_keys.add("reconciler_release")
    if set(request) != expected_keys:
        raise MissionInterfaceError(
            "dot6_successor_request_invalid",
            "The specialized successor owner request has the wrong closed shape.",
        )
    expected_schema = (
        DOT6_SUCCESSOR_OWNER_REQUEST_SCHEMA_VERSION
        if execute
        else DOT6_SUCCESSOR_OWNER_STATUS_REQUEST_SCHEMA_VERSION
    )
    if request["schema_version"] != expected_schema:
        raise MissionInterfaceError(
            "dot6_successor_request_invalid",
            "The specialized successor owner request schema is not current.",
        )
    requested_mission = _require_exact_text(
        request["mission_id"], location="request.mission_id"
    )
    requested_workspace = _require_exact_text(
        request["workspace_root"], location="request.workspace_root"
    )
    target_release = _require_exact_text(
        request["target_release"], location="request.target_release"
    )
    if requested_mission != mission_id:
        raise MissionInterfaceError(
            "dot6_successor_binding_mismatch",
            "The specialized successor request names another Mission.",
        )
    selected_root = Path(workspace_root)
    requested_root = Path(requested_workspace)
    if (
        not selected_root.is_absolute()
        or not requested_root.is_absolute()
        or selected_root.resolve(strict=True) != requested_root.resolve(strict=True)
    ):
        raise MissionInterfaceError(
            "dot6_successor_binding_mismatch",
            "The specialized successor request names another Workspace root.",
        )
    if _FULL_GIT_COMMIT.fullmatch(target_release) is None:
        raise MissionInterfaceError(
            "target_release_invalid",
            "The target release must be one lowercase Git commit.",
        )
    target_release_root = REPO_ROOT
    reconciler_release = target_release
    if execute:
        target_release_root_text = _require_exact_text(
            request["target_release_root"], location="request.target_release_root"
        )
        reconciler_release = _require_exact_text(
            request["reconciler_release"], location="request.reconciler_release"
        )
        target_release_root = Path(target_release_root_text)
        if (
            _FULL_GIT_COMMIT.fullmatch(reconciler_release) is None
            or not target_release_root.is_absolute()
            or target_release_root.is_symlink()
            or not target_release_root.is_dir()
        ):
            raise MissionInterfaceError(
                "reconciler_release_invalid",
                "The reconciler and immutable target release root must name exact installed releases.",
            )
        target_release_root = target_release_root.resolve(strict=True)
        if _read_release_commit(target_release_root) != target_release:
            raise MissionInterfaceError(
                "target_release_invalid",
                "The immutable target release root differs from the canonical target release.",
            )
    if _read_owner_release_commit() != reconciler_release:
        raise MissionInterfaceError(
            "reconciler_release_invalid",
            "The reconciler release differs from the executing installed release.",
        )
    if execute and reconciler_release != target_release:
        _require_committed_dot6_reconciliation(selected_root)
    backup_id: str | None = None
    backup_manifest_sha256: str | None = None
    if execute:
        backup_id = _require_exact_text(
            request["backup_id"], location="request.backup_id"
        )
        if BACKUP_ID_RE.fullmatch(backup_id) is None:
            raise MissionInterfaceError(
                "invalid_backup_id",
                "The selected backup ID is not portable.",
            )
        backup_manifest_sha256 = _require_exact_text(
            request["backup_manifest_sha256"],
            location="request.backup_manifest_sha256",
        )
        if _SHA256.fullmatch(backup_manifest_sha256) is None:
            raise MissionInterfaceError(
                "backup_manifest_invalid",
                "The selected backup manifest digest must be lowercase SHA-256.",
            )
    return (
        selected_root,
        target_release,
        target_release_root,
        reconciler_release,
        backup_id,
        backup_manifest_sha256,
    )


def _require_committed_dot6_reconciliation(workspace_root: Path) -> None:
    """Permit cross-release execution only for the exact committed schema9 replay."""

    try:
        paths = WorkspacePaths.from_root(workspace_root)
        paths.revalidate_physical(require_root=True, require_database=True)
        uri = f"{paths.database.resolve(strict=True).as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("PRAGMA query_only = ON")
            schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            row = connection.execute(
                "SELECT request_digest, result_json, result_digest "
                "FROM command_result WHERE command_id = ?",
                (UPGRADE_COMMAND_ID,),
            ).fetchone()
    except (OSError, sqlite3.Error, WorkspacePathError) as exc:
        raise MissionInterfaceError(
            "dot6_reconciliation_target_invalid",
            "The cross-release reconciler could not verify the exact committed .6 target.",
        ) from exc
    if (
        schema_version != 9
        or row is None
        or any(not isinstance(value, str) or not value for value in row)
    ):
        raise MissionInterfaceError(
            "dot6_reconciliation_target_invalid",
            "Cross-release reconciliation requires schema9 with the exact durable .6 command result.",
        )


def _run_owner_prepare_dot6_backup(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    workspace_root, project_id, mission_id = _require_workspace_options(options)
    if project_id != DOT6_PROJECT_ID or mission_id != DOT6_MISSION_ID:
        raise MissionInterfaceError(
            "dot6_predecessor_backup_binding_mismatch",
            "The predecessor backup owner accepts only the retained .6 Mission.",
        )
    request = _read_request(arguments.request)
    if set(request) != {
        "schema_version",
        "mission_id",
        "workspace_root",
        "target_release",
        "source_release",
        "source_release_root",
    }:
        raise MissionInterfaceError(
            "dot6_predecessor_backup_request_invalid",
            "The predecessor backup owner request has the wrong closed shape.",
        )
    if (
        request["schema_version"]
        != DOT6_PREDECESSOR_BACKUP_PREPARE_REQUEST_SCHEMA_VERSION
    ):
        raise MissionInterfaceError(
            "dot6_predecessor_backup_request_invalid",
            "The predecessor backup owner request schema is not current.",
        )
    requested_mission = _require_exact_text(
        request["mission_id"], location="request.mission_id"
    )
    requested_workspace = _require_exact_text(
        request["workspace_root"], location="request.workspace_root"
    )
    target_release = _require_exact_text(
        request["target_release"], location="request.target_release"
    )
    source_release = _require_exact_text(
        request["source_release"], location="request.source_release"
    )
    source_release_root_text = _require_exact_text(
        request["source_release_root"], location="request.source_release_root"
    )
    if requested_mission != mission_id:
        raise MissionInterfaceError(
            "dot6_predecessor_backup_binding_mismatch",
            "The predecessor backup request names another Mission.",
        )
    selected_root = Path(workspace_root)
    requested_root = Path(requested_workspace)
    source_release_root = Path(source_release_root_text)
    if (
        not selected_root.is_absolute()
        or not requested_root.is_absolute()
        or not source_release_root.is_absolute()
        or selected_root.resolve(strict=True) != requested_root.resolve(strict=True)
    ):
        raise MissionInterfaceError(
            "dot6_predecessor_backup_binding_mismatch",
            "The predecessor backup request names another Workspace or a relative release root.",
        )
    if (
        _FULL_GIT_COMMIT.fullmatch(target_release) is None
        or _FULL_GIT_COMMIT.fullmatch(source_release) is None
        or target_release == source_release
    ):
        raise MissionInterfaceError(
            "dot6_predecessor_backup_release_invalid",
            "The predecessor and target must be two different lowercase Git commits.",
        )
    if _read_owner_release_commit() != target_release:
        raise MissionInterfaceError(
            "target_release_invalid",
            "The target release differs from the executing installed release.",
        )
    try:
        result = prepare_dot6_predecessor_backup(
            workspace_root=selected_root,
            source_release_root=source_release_root,
            source_release=source_release,
            target_release=target_release,
            target_release_root=REPO_ROOT,
        )
    except Dot6PredecessorBackupError as exc:
        raise MissionInterfaceError(exc.code, str(exc)) from exc
    return result.to_payload()


def _dot6_backup_candidate(backup: Any) -> dict[str, Any] | None:
    manifest = backup.manifest
    store = manifest.store
    source_release = manifest.canonical.source_commit
    if (
        store.project_id != DOT6_PROJECT_ID
        or store.schema_version != 8
        or store.root_digest_version != 4
        or store.operating_mode != "mission_runtime"
        or store.current_writer_epoch is not None
        or store.writer_lifecycle
        not in {RecoveryLifecycle.OFFLINE.value, RecoveryLifecycle.QUIESCED.value}
        or _FULL_GIT_COMMIT.fullmatch(source_release) is None
    ):
        return None
    return {
        "backup_id": manifest.backup_id,
        "manifest_sha256": manifest.manifest_sha256,
        "source_release": source_release,
        "schema_version": store.schema_version,
        "root_digest_version": store.root_digest_version,
        "project_commit": store.project_commit_id,
        "project_root_digest": store.project_root_digest,
        "lifecycle": store.writer_lifecycle,
        "operating_mode": store.operating_mode,
        "complete": manifest.complete,
        "restore_status": manifest.restore_test.status,
    }


def _verified_dot6_candidates(
    workspace_root: Path,
) -> list[tuple[Any, dict[str, Any]]]:
    try:
        paths = WorkspacePaths.from_root(workspace_root)
        paths.revalidate_physical(require_root=True, require_database=True)
        backup_root = paths.backups
        if not backup_root.is_dir() or backup_root.is_symlink():
            raise WorkspacePathError("Workspace backups root is unavailable or unsafe")
    except (OSError, WorkspacePathError) as exc:
        raise MissionInterfaceError(
            "dot6_successor_workspace_invalid", str(exc)
        ) from exc

    candidates: list[tuple[Any, dict[str, Any]]] = []
    for item in sorted(backup_root.iterdir(), key=lambda value: value.name):
        if item.name.startswith("."):
            continue
        if item.is_symlink() or not item.is_dir():
            raise MissionInterfaceError(
                "dot6_successor_backup_inventory_invalid",
                "The Workspace backup inventory contains a linked or non-directory entry.",
            )
        try:
            backup = verify_backup_set(item)
        except RecoveryError:
            continue
        projection = _dot6_backup_candidate(backup)
        if projection is not None:
            candidates.append((backup, projection))
    return candidates


def _run_owner_upgrade_dot6_status(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    (
        workspace_root,
        target_release,
        _target_release_root,
        _reconciler_release,
        _backup_id,
        _manifest_sha256,
    ) = _dot6_owner_request(
        arguments,
        options,
        execute=False,
    )
    candidates: list[dict[str, Any]] = []
    for backup, projection in _verified_dot6_candidates(workspace_root):
        try:
            inspection = inspect_exact_live_dot6_successor_source(
                backup=backup,
                source_release=str(projection["source_release"]),
            )
        except Dot6SuccessorUpgradeError:
            continue
        if (
            inspection.get("backup_manifest_sha256")
            != projection["manifest_sha256"]
            or inspection.get("source_release") != projection["source_release"]
            or inspection.get("schema_version") != projection["schema_version"]
            or inspection.get("root_digest_version")
            != projection["root_digest_version"]
            or inspection.get("project_commit") != projection["project_commit"]
            or inspection.get("project_root_digest")
            != projection["project_root_digest"]
        ):
            raise MissionInterfaceError(
                "dot6_successor_source_inspection_invalid",
                "The exact-live source inspection differs from its verified BackupSet projection.",
            )
        candidates.append(
            {
                **projection,
                "match": inspection["match"],
                "source_digest": inspection["source_digest"],
            }
        )
    return {
        "schema_version": DOT6_SUCCESSOR_OWNER_STATUS_SCHEMA_VERSION,
        "mission_id": DOT6_MISSION_ID,
        "workspace_root": str(workspace_root.resolve(strict=True)),
        "target_release": target_release,
        "candidates": candidates,
    }


def _run_owner_upgrade_dot6_successor(
    arguments: argparse.Namespace,
    options: Mapping[str, str | None],
) -> Mapping[str, Any]:
    (
        workspace_root,
        target_release,
        target_release_root,
        _reconciler_release,
        backup_id,
        backup_manifest_sha256,
    ) = _dot6_owner_request(
        arguments,
        options,
        execute=True,
    )
    assert backup_id is not None
    assert backup_manifest_sha256 is not None
    matches = [
        (backup, projection)
        for backup, projection in _verified_dot6_candidates(workspace_root)
        if projection["backup_id"] == backup_id
        and projection["manifest_sha256"] == backup_manifest_sha256
    ]
    if len(matches) != 1:
        raise MissionInterfaceError(
            "verified_backup_required",
            "The selected backup ID does not name one exact verified schema8/root4 .6 BackupSet.",
        )
    backup, projection = matches[0]
    source_release = str(projection["source_release"])
    if source_release == target_release:
        raise MissionInterfaceError(
            "target_release_invalid",
            "The successor target release must differ from its verified predecessor source.",
        )
    canonical = load_canonical_snapshot(
        target_release_root,
        source_commit=target_release,
    )
    if not canonical.ok or canonical.value is None:
        message = (
            canonical.failure.message
            if canonical.failure is not None
            else "unknown failure"
        )
        raise MissionInterfaceError(
            "target_canonical_authority_invalid",
            f"Canonical RH state could not be loaded from the target release: {message}",
        )
    try:
        result = upgrade_dot6_successor_in_place(
            backup=backup,
            source_release=source_release,
            target_release=target_release,
            target_canonical_snapshot=canonical.value,
        )
    except (Dot6SuccessorUpgradeError, RecoveryError) as exc:
        raise MissionInterfaceError(exc.code, str(exc)) from exc
    return result.to_payload()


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
        if (not isinstance(request, Mapping) or "mode" not in request
            or set(request) - {"mode", "kind", "id", "revision", "after", "page_size", "participant_id", "request", "action", "materials", "for_operation", "known_proof_progress"}
            or request["mode"] not in {"read", "list", "usage", "inspect", "workspace_binding",
                                       "original_operation", "a1_visible_source", "prepare_operation", "mission_execution", "authorize_execution_control", "calculation_materials"}):
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization read has an invalid closed shape.")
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
        elif request["mode"] in {"original_operation", "a1_visible_source"}:
            if set(request) != {"mode", "id"} or "binding" in payload:
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Original operation lookup is an exact private Host read.")
            _require_host_text(request["id"], location="payload.request.id")
        elif request["mode"] == "prepare_operation":
            if set(request) != {"mode", "request"} or "binding" not in payload:
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization preflight requires its exact operation and actual participant binding.")
            proposed = _require_closed_mapping(request["request"], {"operation_id", "operation", "input"},
                                               location="payload.request.request")
            for key in ("operation_id", "operation"):
                _require_host_text(proposed[key], location=f"payload.request.request.{key}")
            if not isinstance(proposed["input"], Mapping):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization input must be an object.")
        elif request["mode"] == "authorize_execution_control":
            if (set(request) != {"mode", "id", "action"} or "binding" not in payload
                or request["action"] not in {"poll", "write", "interrupt", "terminate", "readOperation"}):
                raise MissionInterfaceError("mission_host_bridge_request_invalid", "Execution control authorization requires an exact authenticated target and action.")
            _require_host_text(request["id"], location="payload.request.id")
        if "action" in request and request["mode"] != "authorize_execution_control":
            raise MissionInterfaceError("mission_host_bridge_request_invalid", "Organization control action is only valid for execution authorization.")
        if "request" in request and request["mode"] != "prepare_operation":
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
    with timing_scope as timings:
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
        # Existing admitted native descendants must be able to finish closure
        # after a guest hold. The Rust owner validates that inherited binding;
        # a fresh direct operator invocation must cross its final dispatch gate.
        if argv is None and verb not in {"usage", "capabilities"} and not _CLI_ITEMS_BY_VERB.get(verb, {}).get("read_only", False):
            from systems.workstation_control.ops.rh_guest_launch import admit_current_entry
            admit_current_entry()
        if verb == "host-bridge":
            response_path = _bridge_response_path(
                arguments.request,
                arguments.response,
            )
            if response_notifier is not None and os.path.lexists(str(response_path) + ".finalizer"):
                raise ValueError("checkpoint finalizer destination already exists")
        if verb == "host-bridge-worker":
            workspace_root, project_id, mission_id = _require_workspace_options(options)
            # This branch precedes runtime admission and every workspace open.
            # The single-threaded parent only warms immutable declarations.
            return run_worker(
                main, workspace_root=workspace_root, project_id=project_id,
                mission_id=mission_id, runtime_dir=arguments.runtime_dir,
                parent_pid=arguments.parent_pid,
            )
        if verb == "usage":
            emit(_usage_contract(options["project_id"] or DOT6_PROJECT_ID))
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
        elif verb == "owner-migrate-model-policy":
            data = _run_owner_model_migration(arguments, options)
        elif verb == "owner-transition-model-policy":
            data = _run_owner_model_transition(arguments, options)
        elif verb == "owner-transition-scientific-purpose":
            data = _run_owner_purpose_transition(arguments, options)
        elif verb == "owner-initialize-scientific-context":
            data = _run_owner_scientific_context_initialization(arguments, options)
        elif verb == "owner-revise-scientific-context":
            data = _run_owner_scientific_context_revision(arguments, options)
        elif verb == "owner-maintain-owner-content-storage":
            data = _run_owner_content_storage_maintenance(arguments, options)
        elif verb == "owner-bind-scientific-context":
            data = _run_owner_scientific_context_binding(arguments, options)
        elif verb == "owner-reauthorize-mission":
            data = _run_owner_mission_reauthorization(arguments, options)
        elif verb == "owner-prepare-dot6-backup":
            data = _run_owner_prepare_dot6_backup(arguments, options)
        elif verb == "owner-upgrade-dot6-status":
            data = _run_owner_upgrade_dot6_status(arguments, options)
        elif verb == "owner-upgrade-dot6-successor":
            data = _run_owner_upgrade_dot6_successor(arguments, options)
        elif verb == "owner-asr0a-preflight":
            data = _run_owner_asr0a_preflight(arguments, options)
        elif verb == "owner-claim-asr0a-source":
            data = _run_owner_claim_asr0a_source(arguments, options)
        elif verb == "owner-create-asr0a-backup":
            data = _run_owner_create_asr0a_backup(arguments, options)
        elif verb == "owner-inspect-asr0a-backup":
            data = _run_owner_create_asr0a_backup(arguments, options, inspect_existing=True)
        elif verb == "owner-finalize-asr0a-source":
            data = _run_owner_finalize_asr0a_source(arguments, options)
        elif verb == "owner-preempt-asr0a-claim":
            data = _run_owner_preempt_asr0a_claim(arguments, options)
        elif verb in {"owner-prepare-asr0a-export", "owner-accept-asr0a-receiver", "owner-finalize-asr0a-export"}:
            data = _run_owner_asr0a_export(arguments, options, action={
                "owner-prepare-asr0a-export": "prepare", "owner-accept-asr0a-receiver": "accept",
                "owner-finalize-asr0a-export": "finalize"}[verb])
        elif verb == "owner-prepare-store-root6-prerequisites":
            with _private_preparation_progress(arguments):
                data = _run_owner_prepare_store_root6_prerequisites(arguments, options)
        elif verb == "owner-inspect-prepared-target":
            data = _run_owner_inspect_prepared_target(arguments, options)
        elif verb == "owner-prepare-store-root6-transition":
            with _private_preparation_progress(arguments):
                report_preparation_progress("transition_prepare", 0, 1)
                data = _run_owner_prepare_store_root6_transition(arguments, options)
                report_preparation_progress("transition_prepare", 1, 1)
        elif verb == "owner-open-store-root6-runtime":
            data = _run_owner_open_store_root6_runtime(arguments, options)
        elif verb in {"owner-prepare-stopped-schema13-transition", "owner-transition-stopped-schema13"}:
            data = _run_owner_stopped_schema13(arguments, options,
                prepare=verb == "owner-prepare-stopped-schema13-transition")
        elif verb == "owner-recover-checkpoint-source":
            data = _run_owner_recover_checkpoint_source(arguments, options)
        elif verb == "host-bridge":
            data = _run_host_bridge(
                arguments, options, warnings=result_warnings,
                owner_stage_timings=owner_stage_timings,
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
