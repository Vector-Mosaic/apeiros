#!/usr/bin/env python3
"""Run explicitly selected Mathematical Research software, finite-check or Store operations.

Only the named system operations below are executable. Native commands remain
usable independently; this command does not select assurance for its caller.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from dataclasses import asdict, dataclass
from typing import Sequence

# Safe discovery must not create bytecode or depend on the caller's directory.
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from repo_platform.tooling.tool_handshake import (  # noqa: E402
    ToolSelector,
    ToolVerb,
    emit_payload,
    tool_usage_payload,
)
from scripts.tools.bounded_process import run_bounded_process  # noqa: E402

TOOL_ID = 'tool.mathematical_research.run_system_checks'
ENTRYPOINT = 'systems/mathematical_research/checks/run_system_checks.py'
PURPOSE = (
    'Run explicitly selected Mathematical Research software, finite-check or Store '
     'operations.'
)
DOCS = ['docs/systems/mathematical_research/Testing.md']
LIMITS = (
    'Exact and numerical checks retain their scoped mathematical meaning: no green check, '
     'finite computation or successful operation proves or disproves RH. This command does '
     'not replace exact-source remote qualification, required replica order, collection or '
     'no-retry rules.'
)
PREREQUISITES = ['Use the authorized exact-revision remote lane for builds and suites prohibited on '
 'workstation.',
 "Use the repository Python environment with the selected checks' dependencies "
 'installed. The scale operation is deliberate and potentially long-running. Preview '
 'does not install or check dependencies.']
SIDE_EFFECTS = (
    'Runs selected software tests and package compilation, finite exact/numerical '
     'diagnostics, or explicit Store tests. Commands may create bytecode, test outputs and '
     'owned temporary workspaces. No scientific claim promotion or remote dispatch occurs '
     'here.'
)
OPERATIONS = {'software': 'Research-core unittest discovery followed by package compilation.',
 'software-and-finite-checks': 'Software operation followed by the existing exact '
                               'checks and numerical diagnostics.',
 'store': 'Explicit selected Store, recovery, authority and diagnostic tests; no '
          'whole-test-directory expansion.',
 'store-retrieval-scale': 'The explicit nondefault root6 public-retrieval scale '
                          'qualification only.'}


@dataclass(frozen=True)
class Step:
    id: str
    argv: tuple[str, ...]
    cwd: str = "."
    timeout_sec: int = 900


def software_steps() -> tuple[Step, ...]:
    return (
        Step(
            id='validator_tests',
            argv=(
                'python',
                '-m',
                'unittest',
                'discover',
                '-s',
                'systems/mathematical_research/packages/research_core/tests',
                '-p',
                'test_*.py',
            ),
            cwd='.',
            timeout_sec=3600,
        ),
        Step(
            id='package_compile',
            argv=(
                'python',
                '-m',
                'compileall',
                '-q',
                'systems/mathematical_research/packages/research_core/research_core',
            ),
            cwd='.',
            timeout_sec=900,
        ),
    )

def store_steps() -> tuple[Step, ...]:
    return (
        Step(
            id='store_formal_capture_binding',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_formal_session.py',
                '-q',
                'FormalSessionContractTests.test_real_store_never_reads_the_aggregate_origin_and_only_session_advances',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_public_result_compatibility',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_mission_operation_contract.py',
                '-q',
                'MissionOperationContractTests.test_readable_results_accept_text_and_reject_encoded_mechanics',
                'MissionOperationContractTests.test_continuity_change_summary_is_closed_to_mission_and_strategy_roots',
                'MissionOperationContractTests.test_host_projection_has_shared_reads_without_read_grant_commands',
                'MissionOperationContractTests.test_model_cli_and_capability_projections_share_exact_branches',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_strategy_closeout_authority',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_mission_frontier.py',
                '-q',
                'MissionFrontierTests.test_historical_strategy_pause_and_closeout_remain_readable_only',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_strategy_closeout_execution',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_mission_interface_direct.py',
                '-q',
                'DirectMissionInterfaceTests.test_admission_decisions_survive_successor_epoch_roots',
                'DirectMissionInterfaceTests.test_candidate_a1_review_packet_is_exact_but_additional_sources_are_usable',
                'DirectMissionInterfaceTests.test_strategy_authority_precedes_new_semantic_noop_but_not_exact_replay',
                'DirectMissionInterfaceTests.test_explicit_complete_evidence_coverage_clears_pending_without_magic_prose',
                'DirectMissionInterfaceTests.test_checkpoint_capture_failure_completes_and_emits_bounded_warning',
                'DirectMissionInterfaceTests.test_checkpoint_source_integrity_failure_preserves_safe_writer_and_commit',
                'DirectMissionInterfaceTests.test_checkpoint_lock_contention_preserves_saved_checkpoint_and_writer',
                'DirectMissionInterfaceTests.test_checkpoint_operation_teardown_failure_revalidates_and_succeeds',
                'DirectMissionInterfaceTests.test_checkpoint_writer_reacquisition_failure_propagates_fatally',
                'DirectMissionInterfaceTests.test_checkpoint_committed_release_state_unverified_preserves_result',
                'DirectMissionInterfaceTests.test_checkpoint_write_scope_exit_failure_preserves_committed_result',
                'DirectMissionInterfaceTests.test_checkpoint_postcommit_ack_failure_continues_source_handoff',
                'DirectMissionInterfaceTests.test_checkpoint_ack_identity_drift_replays_exact_commit_before_handoff',
                'DirectMissionInterfaceTests.test_checkpoint_ack_identity_drift_does_not_invent_result_when_replay_fails',
                'DirectMissionInterfaceTests.test_checkpoint_successor_ack_failure_reissues_and_completes',
                'DirectMissionInterfaceTests.test_checkpoint_replay_summary_failure_preserves_committed_result',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_direct_import_isolation',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_context_revision.py',
                '-q',
                'DirectContextRevisionTests.test_direct_imports_do_not_load_aggregate_context_or_campaign',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_legacy_remote_result_interpretation',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_remote_research_verification_contract.py',
                '-q',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_context_transfer_orientation',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_executive_orientation.py',
                '-q',
                'ExecutiveOrientationTests.test_postcut_nonroot_change_is_omitted_until_deliberate_retrieval',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_retrieval_and_checkpoint_origin',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_mission_retrieval.py',
                '-q',
                'RootRetrievalTests.test_all_eight_modes_use_owner_dispatch_without_panorama_or_writes',
                'RootRetrievalTests.test_native_inventory_avoids_recovery_materialization_and_reports_native_failure',
                'RootRetrievalTests.test_all_native_collection_modes_reject_exhaustive_reconstruction_fallbacks',
                'RootRetrievalTests.test_checkpoint_sections_pin_exact_cut_and_changes_preserve_advanced_identity',
                'RootRetrievalTests.test_failed_interval_keeps_earlier_output_when_latest_failure_has_none',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_migration_recovery',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_workspace_schema10_migration.py',
                '-q',
                'Schema10MigrationTests.test_schema10_transition_failure_rolls_back_ddl_and_history',
                'Schema10MigrationTests.test_migration_receipt_publication_is_atomic_and_no_replace',
                'Schema10MigrationTests.test_migration_temp_cleanup_requires_exact_artifact_identity',
                'Schema10MigrationTests.test_schema10_post_commit_fault_replays_one_exact_committed_attempt',
                'Schema10MigrationTests.test_attempt_10000_is_rejected_before_artifact_mutation',
                'Schema10MigrationTests.test_attempt_9999_post_commit_replay_finalizes_the_same_attempt',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_operation_lease_rcf001',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_workspace_operation_lease.py',
                '-q',
                'WorkspaceOperationLeaseTests.test_hardlinked_lock_is_rejected_before_metadata_write',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_candidate_a1_audit_scaling',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_workspace_store_local_trust.py',
                '-q',
                'WorkspaceStoreA1LocalScalingTests.test_full_audit_scales_linearly_with_candidate_a1_history',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_capture_coverage_projection',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_mission_evidence.py',
                '-q',
                'MissionNativeEvidenceTests.test_capture_coverage_projection_tracks_distinct_current_coverers',
            ),
            cwd='.',
            timeout_sec=1800,
        ),
        Step(
            id='store_capture_coverage_integrity_and_scaling',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_workspace_store_root6_asymptotics.py',
                '-q',
                'Root6AsymptoticTests.test_native_capture_coverage_work_is_fixed_by_first_page_head_horizon',
                'Root6AsymptoticTests.test_capture_coverage_full_audit_is_linear_for_one_large_source_set',
                'Root6AsymptoticTests.test_capture_coverage_storage_grows_only_with_changed_paths',
                'Root6TamperBoundaryTests.test_capture_coverage_journal_fields_are_physically_authenticated',
                'Root6TamperBoundaryTests.test_capture_coverage_full_audit_rejects_projection_tampering',
                'Root6TamperBoundaryTests.test_capture_coverage_writer_rolls_back_and_replays_at_every_seam',
            ),
            cwd='.',
            timeout_sec=1800,
        ),
        Step(
            id='store_checkpoint_source_and_successor_recovery',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_workspace_recovery.py',
                '-q',
                'WorkspaceRecoveryTests.test_checkpoint_source_latest_replacement_and_preflight_finalize_replay',
                'WorkspaceRecoveryTests.test_checkpoint_source_capture_failure_reacquires_and_reports_measurement',
                'WorkspaceRecoveryTests.test_checkpoint_source_contention_skips_snapshot_and_preserves_writer',
                'WorkspaceRecoveryTests.test_checkpoint_source_measurement_failure_preserves_original_writer',
                'WorkspaceRecoveryTests.test_checkpoint_source_release_failure_requires_exact_writer_readback',
                'WorkspaceRecoveryTests.test_checkpoint_source_committed_release_failure_is_not_preserved',
                'WorkspaceRecoveryTests.test_checkpoint_source_published_validation_failure_retains_publication',
                'WorkspaceRecoveryTests.test_checkpoint_source_ambiguous_successor_claim_reissues_exact_writer',
                'WorkspaceRecoveryTests.test_checkpoint_source_capture_failure_survives_ambiguous_successor_claim',
                'WorkspaceRecoveryTests.test_checkpoint_source_operation_teardown_failure_revalidates_writer',
                'WorkspaceRecoveryTests.test_checkpoint_source_operation_teardown_requires_writer_reproof',
                'WorkspaceRecoveryTests.test_checkpoint_source_capture_and_teardown_emit_one_exact_warning',
                'WorkspaceRecoveryTests.test_checkpoint_source_integrity_and_teardown_preserve_both_failures',
                'WorkspaceRecoveryTests.test_checkpoint_source_writer_corruption_is_never_a_safe_failure',
                'WorkspaceRecoveryTests.test_checkpoint_source_reacquisition_failure_is_fatal_after_checkpoint',
                'WorkspaceRecoveryTests.test_checkpoint_source_stage_replacement_cannot_redirect_sqlite_backup',
                'WorkspaceRecoveryTests.test_checkpoint_source_rejects_hardlinks_before_claim_finalize_or_publish',
                'WorkspaceRecoveryTests.test_portable_restore_revalidates_without_original_workspace_paths',
                'WorkspaceRecoveryTests.test_portable_fixed_target_restore_uses_authenticated_installed_release',
                'WorkspaceRecoveryTests.test_trusted_source_control_verification_cannot_be_caller_issued',
                'WorkspaceRecoveryTests.test_legacy_takeover_preserves_distinct_fenced_predecessor_owner',
                'WorkspaceRecoveryTests.test_takeover_cleanup_faults_fail_closed_release_scope_and_replay',
                'WorkspaceRecoveryTests.test_operational_fence_takeover_contends_recovers_commit_and_activates',
                'WorkspaceRecoveryTests.test_fixed_target_owner_takeover_reissues_after_hard_restart',
                'WorkspaceRecoveryTests.test_fixed_target_owner_takeover_recovers_hard_precommit_journal',
                'WorkspaceRecoveryTests.test_fixed_target_owner_rejects_posix_target_and_parent_aliases',
                'WorkspaceRecoveryTests.test_fixed_target_owner_rejects_windows_target_and_parent_reparse',
            ),
            cwd='.',
            timeout_sec=1800,
        ),
        Step(
            id='asr0a_bounded_prune_replay',
            argv=(
                'python',
                '-m',
                'pytest',
                '-q',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_if_needed_no_newer_checkpoint_replays_exact_pending_prune_and_finalization',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_hard_crash_during_prune_restore_leaves_only_partial_temp_then_exact_replay_converges',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_restore_temp_publication_never_replaces_an_existing_final',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_retained_generation_recovery_authenticates_before_remote_and_preserves_pair',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_retained_generation_recovery_fails_before_remote_on_decrypt_error',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_retained_generation_recovery_rejects_remote_store_identity_drift',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_native_checkpoint_recovery_streams_exact_package_and_closes_children',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_native_checkpoint_recovery_failure_closes_both_children',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_asr0a_backup.py::test_native_checkpoint_recovery_gpg_spawn_failure_closes_ssh',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_bootstrap.py::test_bootstrap_renders_exact_confinement_and_runtime_validation',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_control.py::test_usage_and_parser_expose_exact_checkpoint_recovery_and_root6_preparation',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_control.py::test_profile_is_closed_and_separate_from_batch_compute',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_control.py::test_transport_preserves_unbounded_legacy_ids_and_bounds_new_root6_ids',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_control.py::test_checkpoint_recovery_transport_accepts_only_one_closed_bound_result',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='host_root6_and_recovery_dispatch',
            argv=(
                'python',
                '-m',
                'pytest',
                '-q',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_remote_dispatcher.py',
                '-k',
                'checkpoint_source_recovery or store_root6 or native_rename_exchange',
            ),
            cwd='.',
            timeout_sec=1800,
        ),
        Step(
            id='mission_cli_root6_recovery_and_checkpoint_warning',
            argv=(
                'python',
                '-m',
                'pytest',
                '-q',
                'systems/mathematical_research/packages/research_core/tests/test_rh_mission_cli.py',
                '-k',
                'checkpoint_source_recovery_owner_derives_every_path_and_identity or host_bridge_projects_only_bounded_checkpoint_source_warning or host_bridge_projects_busy_checkpoint_source_as_success_warning or host_bridge_preserves_exact_checkpoint_source_failure_code or host_bridge_reports_committed_checkpoint_on_unsafe_handoff or store_root6',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='store_remote_selector_contract',
            argv=(
                'python',
                'systems/workstation_control/packages/remote_compute/tests/test_research_verification_v2.py',
                '-q',
                'ResearchVerificationV2Tests.test_catalogs_preserve_all_versioned_fixed_selector_families',
                'ResearchVerificationV2Tests.test_current_profile_rejects_mutable_fixed_step_fields',
                'ResearchVerificationV2Tests.test_prepare_uses_exact_source_manifest_not_current_checkout_authority',
                'ResearchVerificationV2Tests.test_current_v4_prepare_binds_each_selector_to_exact_source_authority',
                'ResearchVerificationV2Tests.test_prepare_cannot_borrow_uncommitted_current_contract_authority',
                'ResearchVerificationV2Tests.test_prepared_descriptor_is_exactly_versioned_and_bound',
                'ResearchVerificationV2Tests.test_materialized_request_validates_and_tampering_is_rejected',
                'ResearchVerificationV2Tests.test_current_focused_request_is_v3_and_cross_version_rejected',
                'ResearchVerificationV2Tests.test_current_v4_requests_are_exact_and_cross_selector_rejected',
                'ResearchVerificationV2Tests.test_all_research_schemas_are_valid_and_accept_their_job_request',
                'ResearchVerificationV2Tests.test_failure_receipt_and_manifest_match_all_contract_versions',
                'ResearchVerificationV2Tests.test_v3_receipt_schema_fixes_the_exact_step_command_and_timeout',
                'ResearchVerificationV2Tests.test_v4_schemas_bind_each_selector_to_its_exact_step',
                'ResearchVerificationV2Tests.test_result_binding_rejects_version_swaps_and_research_downgrade',
                'ResearchVerificationV2Tests.test_result_binding_rejects_boolean_research_identity_integers',
                'ResearchVerificationV2Tests.test_v3_result_binds_the_exact_qualification_python_executable',
                'ResearchVerificationV2Tests.test_current_v3_worker_failure_and_collection_instance_are_version_bound',
                'ResearchVerificationV2Tests.test_current_v4_worker_failure_and_collection_are_version_bound',
                'ResearchVerificationV2Tests.test_manifest_collection_shape_is_closed_and_strictly_typed',
                'ResearchVerificationV2Tests.test_collection_rejects_boolean_research_identity_integers',
                'ResearchVerificationV2Tests.test_prior_contract_bytes_and_golden_identities_are_frozen',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_remote_current_job_control',
            argv=(
                'python',
                'systems/workstation_control/packages/remote_compute/tests/test_remote_compute.py',
                '-q',
                'RemoteComputeContractTests.test_current_job_reader_is_argument_free_sanitized_and_read_only',
                'RemoteComputeContractTests.test_versioned_bootstrap_binding_preserves_legacy_receipt_bytes',
                'RemoteComputeContractTests.test_v2_bootstrap_binding_uses_its_retained_environment_authority',
                'RemoteComputeContractTests.test_service_bootstrap_persists_receipts_immutably_by_content',
                'RemoteComputeContractTests.test_idempotent_bootstrap_preserves_legacy_binding_identity',
                'RemoteComputeContractTests.test_content_addressed_receipt_publish_is_atomic_no_replace',
                'RemoteComputeContractTests.test_bootstrap_pointer_uses_a_private_atomic_temporary',
                'RemoteComputeContractTests.test_prelaunch_still_rejects_live_receipt_and_host_drift',
                'RemoteComputeContractTests.test_current_job_observer_requires_coherent_lock_and_unit_snapshots',
                'RemoteComputeContractTests.test_current_job_lock_parser_rejects_anomalous_exact_inode_rows',
                'RemoteComputeContractTests.test_current_job_holder_requires_the_exact_complete_runner_argv',
                'RemoteComputeContractTests.test_current_job_dispatch_is_hash_bound_and_sudo_accepts_no_arguments',
                'RemoteComputeContractTests.test_current_job_cli_returns_only_the_closed_projection_as_data',
                'RemoteComputeContractTests.test_compute_control_cli_routes_the_exact_update_identity',
                'RemoteComputeContractTests.test_usage_declares_every_public_semantic_selector',
                'RemoteComputeContractTests.test_current_job_payload_validation_rejects_unverified_owners',
                'RemoteComputeContractTests.test_current_job_service_authenticates_binding_before_fixed_read',
                'RemoteComputeContractTests.test_public_current_job_authenticates_the_retained_v1_authority',
                'RemoteComputeContractTests.test_control_update_predecessor_probe_uses_transition_authority',
                'RemoteComputeContractTests.test_transport_allows_only_argument_free_current_job',
                'RemoteComputeContractTests.test_worker_execution_receipt_binding_is_exact_and_stable',
                'RemoteComputeContractTests.test_live_bootstrap_binding_hashes_exact_canonical_stdout',
                'RemoteComputeContractTests.test_dispatcher_fails_closed_when_its_live_receipt_hash_is_stale',
                'RemoteComputeContractTests.test_dispatcher_launch_acknowledges_only_bound_worker_state',
                'RemoteComputeContractTests.test_controller_reconciles_unacknowledged_launch_only_from_bound_state',
                'RemoteComputeContractTests.test_generated_bootstrap_python_heredocs_compile',
                'RemoteComputeContractTests.test_isolated_stdin_python_ignores_a_hostile_working_directory',
                'RemoteComputeContractTests.test_compute_control_runtime_has_closed_transition_and_replay_states',
                'RemoteComputeContractTests.test_compute_control_package_is_accepted_by_the_exact_root_runtime',
                'RemoteComputeContractTests.test_compute_control_root_rejects_a_crossed_receipt_authority',
                'RemoteComputeContractTests.test_compute_control_root_rejects_resealed_nested_receipt_changes',
                'RemoteComputeContractTests.test_compute_control_root_rejects_a_crossed_predecessor_receipt',
                'RemoteComputeContractTests.test_compute_control_loader_and_result_are_closed_and_postcommit_advisory',
                'RemoteComputeContractTests.test_fixed_python_loader_command_preserves_source_argv_and_stdin',
                'RemoteComputeContractTests.test_all_fixed_admin_loaders_fit_the_remote_command_bound',
                'RemoteComputeContractTests.test_fixed_python_loader_command_rejects_unsafe_dynamic_arguments',
                'RemoteComputeContractTests.test_node_transport_uses_bounded_fixed_loader_commands',
                'RemoteComputeContractTests.test_recovery_transport_uses_bounded_fixed_loader_commands',
                'RemoteComputeContractTests.test_fixed_python_loader_command_rejects_transport_overflow',
                'RemoteComputeContractTests.test_compute_control_transport_classifies_failure_before_json',
                'RemoteComputeContractTests.test_compute_control_replay_is_host_scoped_and_source_authenticated',
                'RemoteComputeContractTests.test_compute_control_current_authority_closes_executed_repo_imports',
                'RemoteComputeContractTests.test_compute_control_retained_old_source_replay_uses_git_authority',
                'RemoteComputeContractTests.test_compute_control_target_probe_precedes_local_publication',
                'RemoteComputeContractTests.test_literal_replay_loader_extraction_is_closed',
                'RemoteComputeContractTests.test_compute_control_rejects_a_preconstructed_profile_before_transport',
                'RemoteComputeContractTests.test_compute_control_loads_exact_v1_predecessor_with_bounded_read',
                'RemoteComputeContractTests.test_compute_control_replay_rejects_expansion_and_tar_extensions',
                'RemoteComputeContractTests.test_compute_control_admission_census_rejects_stopped_predecessor_runner',
                'RemoteComputeContractTests.test_stopped_target_dispatcher_cannot_reopen_source_gate',
                'RemoteComputeContractTests.test_compute_control_admission_requires_two_empty_censuses',
                'RemoteComputeContractTests.test_compute_control_gates_before_lock_and_classifies_launch_residue',
                'RemoteComputeContractTests.test_compute_control_keeps_admission_gate_closed_for_quiescent_residue',
                'RemoteComputeContractTests.test_compute_control_dispatcher_gate_replay_converges_only_safe_residue',
                'RemoteComputeContractTests.test_compute_control_outer_failure_releases_admin_lock_without_reopening_gate',
                'RemoteComputeContractTests.test_compute_control_admission_census_has_exact_owner_matrix',
                'RemoteComputeContractTests.test_compute_control_admission_rejects_pid_reuse',
                'RemoteComputeContractTests.test_compute_control_attempt_snapshot_detects_admission_owner_mutation',
                'RemoteComputeContractTests.test_compute_control_pending_and_cleanup_replay_are_exact',
                'RemoteComputeContractTests.test_compute_control_target_probe_uses_exact_steady_receipt_bytes',
                'RemoteComputeContractTests.test_result_binding_rejects_swapped_source_and_bootstrap',
                'RemoteComputeContractTests.test_second_bootstrap_uses_only_steady_status',
                'RemoteComputeContractTests.test_bootstrap_receipt_rejects_duplicate_keys',
                'RemoteComputeContractTests.test_bootstrap_v2_schema_matches_transitional_owner_validation',
                'RemoteComputeContractTests.test_compute_control_schema_closes_profile_and_package_values',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_remote_admin_transport_authority',
            argv=(
                'python',
                'systems/workstation_control/packages/remote_compute/tests/test_host_core_verification_v5.py',
                '-q',
                'HostCoreVerificationV5Tests.test_admin_loader_bytes_are_contract_and_selected_source_bound',
                'HostCoreVerificationV5Tests.test_recovery_admin_contract_closes_root_tools_and_code_bytes',
                'HostCoreVerificationV5Tests.test_control_refuses_local_admin_code_drift_from_prepared_source',
                'HostCoreVerificationV5Tests.test_v5_authority_binds_every_new_contract',
                'HostCoreVerificationV5Tests.test_profile_catalog_defines_three_fixed_single_step_selectors',
                'HostCoreVerificationV5Tests.test_all_v5_and_node_closure_schemas_are_valid_and_closed',
                'HostCoreVerificationV5Tests.test_native_result_is_closed_and_binds_identity_candidate_and_scenarios',
                'HostCoreVerificationV5Tests.test_node_and_native_transient_units_have_one_bounded_lifetime',
                'HostCoreVerificationV5Tests.test_job_schema_rejects_cross_selector_authority_and_steps',
                'HostCoreVerificationV5Tests.test_receipt_schema_correlates_partial_authority_and_step_to_selector',
                'HostCoreVerificationV5Tests.test_recovery_runtime_rejects_crossed_transport_authority',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_remote_retained_authority_binding',
            argv=(
                'python',
                'systems/workstation_control/packages/remote_compute/tests/test_source_launch_binding.py',
                '-q',
                'PreparedSourceLaunchBindingTests.test_prepare_and_reload_preserve_retained_receipt_authority',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='store_remote_confinement_coexistence',
            argv=(
                'python',
                'systems/workstation_control/packages/remote_compute/tests/test_environment_security.py',
                '-q',
                'EnvironmentClosureSecurityTests.test_confinement_verifier_allows_only_disabled_or_canonical_root_admin',
                'EnvironmentClosureSecurityTests.test_transport_quotes_metacharacters_and_disables_global_known_hosts',
            ),
            cwd='.',
            timeout_sec=300,
        ),
        Step(
            id='host_diagnostic_index_discovery',
            argv=(
                'python',
                'systems/workstation_control/packages/rh_mission_host_control/tests/test_diagnostic_job_index_unittest.py',
                '-q',
                'DiagnosticJobIndexDiscoveryTests.test_streams_every_exact_index_without_root_cap',
                'DiagnosticJobIndexDiscoveryTests.test_rejects_malformed_owned_index_name',
            ),
            cwd='.',
            timeout_sec=300,
        ),
    )

def store_retrieval_scale_steps() -> tuple[Step, ...]:
    return (
        Step(
            id='store_retrieval_scale',
            argv=(
                'python',
                'systems/mathematical_research/packages/research_core/tests/test_mission_retrieval.py',
                '--root6-public-retrieval-scale-qualification',
                '-q',
                'RootRetrievalTests.test_native_root6_public_retrieval_scale_qualification',
            ),
            cwd='.',
            timeout_sec=12000,
        ),
    )

def software_and_finite_checks_steps() -> tuple[Step, ...]:
    return software_steps() + (
        Step(
            id='rh_exact_checks',
            argv=(
                'python',
                'systems/mathematical_research/checks/riemann_hypothesis/run_exact_checks.py',
            ),
            cwd='.',
            timeout_sec=900,
        ),
        Step(
            id='rh_numerical_diagnostics',
            argv=(
                'python',
                'systems/mathematical_research/checks/riemann_hypothesis/run_numerical_diagnostics.py',
            ),
            cwd='.',
            timeout_sec=900,
        ),
    )

def steps_for_operation(operation: str) -> tuple[Step, ...]:
    if operation == 'software':
        return software_steps()
    if operation == 'software-and-finite-checks':
        return software_and_finite_checks_steps()
    if operation == 'store':
        return store_steps()
    if operation == 'store-retrieval-scale':
        return store_retrieval_scale_steps()
    raise ValueError(f"Unknown operation: {operation}")


def usage_payload() -> dict:
    command = f"python {ENTRYPOINT}"
    selected = next(iter(OPERATIONS))
    return tool_usage_payload(
        tool_id=TOOL_ID,
        purpose=PURPOSE,
        entrypoint=ENTRYPOINT,
        safe_first_calls=[
            {"label": "usage", "cmd": f"{command} usage --format json"},
            {"label": "offline preview", "cmd": f"{command} preview --operation {selected} --format json"},
        ],
        verbs=[
            ToolVerb("usage", "none", "Explain operations, prerequisites, effects and limits; also the no-argument default."),
            ToolVerb("preview", "none", "Show the selected fixed command sequence without checking dependencies or executing it."),
            ToolVerb("run", "local process and build/test outputs", "Execute the explicit operation in order; stop at the first failed or timed-out command."),
        ],
        selectors=[
            ToolSelector("--operation", True, "Required for preview/run: " + ", ".join(OPERATIONS)),
            ToolSelector("--format", False, "usage/preview only: text (default) or json; run streams native output."),
        ],
        output_formats=["text", "json"],
        side_effects={"usage": "none", "preview": "none", "run": SIDE_EFFECTS},
        examples=[
            {"cmd": f"{command}", "summary": "Safe first call; nothing runs."},
            {"cmd": f"{command} preview --operation {selected} --format json", "summary": "Inspect exact argv, cwd and per-command timeout offline."},
            {"cmd": f"{command} run --operation {selected}", "summary": "Run only in a suitable authorized execution environment."},
        ],
        docs=DOCS,
        errors=[
            {"code": "2", "message": "Invalid arguments or a missing command working directory."},
            {"code": "124", "message": "A command timed out; bounded process-tree timeout cleanup was attempted."},
            {"code": "126", "message": "A command could not be launched."},
            {"code": "127", "message": "A required executable was not found."},
            {"code": "command_exit", "message": "Otherwise preserve the first failed child exit; a signal exit maps to 128 plus the signal."},
        ],
        extra={
            "operations": OPERATIONS,
            "prerequisites": PREREQUISITES,
            "limits": LIMITS,
            "execution": "Inherited environment, sequential commands, no automatic retry or resume. Reassess failed/partial work before rerunning.",
        },
    )


def print_usage(output_format: str) -> None:
    payload = usage_payload()
    emit_payload(payload, output_format=output_format, stream=sys.stdout)
    if output_format == "text":
        print("operations:")
        for name, description in OPERATIONS.items():
            print(f"- {name}: {description}")
        print("prerequisites:")
        for requirement in PREREQUISITES:
            print(f"- {requirement}")
        print(f"run effects: {SIDE_EFFECTS}")
        print(f"execution: {payload['execution']}")
        print(f"limits: {LIMITS}")
        print("examples:")
        for example in payload["examples"]:
            print(f"- {example['cmd']}: {example['summary']}")
        print("errors:")
        for error in payload["errors"]:
            print(f"- {error['code']}: {error['message']}")


def preview(operation: str, output_format: str) -> None:
    payload = {
        "operation": operation,
        "description": OPERATIONS[operation],
        "repository": str(ROOT),
        "steps": [asdict(step) for step in steps_for_operation(operation)],
        "environment": "Inherited unchanged; no command-specific overrides or required environment keys.",
        "prerequisites": PREREQUISITES,
        "run_effects": SIDE_EFFECTS,
        "limits": LIMITS,
        "executed": False,
    }
    if output_format == "json":
        print(json.dumps(payload, indent=2))
        return
    print(f"{operation}: {OPERATIONS[operation]}")
    print(f"repository: {ROOT}")
    for index, step in enumerate(payload["steps"], 1):
        print(f"{index}. {step['id']} (cwd={step['cwd']}, timeout={step['timeout_sec']}s)")
        print("   argv: " + json.dumps(step["argv"]))
    print(f"environment: {payload['environment']}")
    print("prerequisites: " + " ".join(PREREQUISITES))
    print(f"run effects: {SIDE_EFFECTS}")
    print(f"limits: {LIMITS}")
    print("Offline preview only; no commands executed or dependencies checked.")


def run_operation(operation: str) -> int:
    steps = steps_for_operation(operation)
    for index, step in enumerate(steps, 1):
        cwd = ROOT / step.cwd
        if not cwd.is_dir():
            print(f"{operation}/{step.id}: working directory is missing: {cwd}", file=sys.stderr)
            return 2
        argv = list(step.argv)
        argv[0] = shutil.which(argv[0]) or argv[0]
        print(f"[{index}/{len(steps)}] {operation}/{step.id}", flush=True)
        print(f"cwd: {cwd}; timeout: {step.timeout_sec}s", flush=True)
        print("argv: " + json.dumps(list(step.argv)), flush=True)
        try:
            result = run_bounded_process(
                argv, cwd=cwd, env=os.environ.copy(), timeout=step.timeout_sec,
            )
        except FileNotFoundError:
            print(f"{operation}/{step.id}: executable not found: {step.argv[0]}", file=sys.stderr)
            return 127
        except OSError as error:
            print(f"{operation}/{step.id}: could not launch command: {error}", file=sys.stderr)
            return 126
        if result.timed_out:
            print(f"{operation}/{step.id}: timed out after {step.timeout_sec}s; operation stopped.", file=sys.stderr)
            return 124
        if result.returncode:
            print(f"{operation}/{step.id}: command exited {result.returncode}; operation stopped.", file=sys.stderr)
            return result.returncode if result.returncode > 0 else 128 - result.returncode
    print(f"Completed {operation}: {len(steps)} selected commands exited zero.")
    print(LIMITS)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=PURPOSE, epilog=LIMITS)
    verbs = parser.add_subparsers(dest="verb")
    usage = verbs.add_parser("usage", help="Safe operation guidance; also the no-argument default.")
    usage.add_argument("--format", choices=("text", "json"), default="text")
    show = verbs.add_parser("preview", help="Offline preview; execute nothing.")
    show.add_argument("--operation", required=True, choices=tuple(OPERATIONS))
    show.add_argument("--format", choices=("text", "json"), default="text")
    run = verbs.add_parser("run", help="Execute exactly one named operation.")
    run.add_argument("--operation", required=True, choices=tuple(OPERATIONS))
    args = parser.parse_args(argv)
    if args.verb in (None, "usage"):
        print_usage(getattr(args, "format", "text"))
        return 0
    if args.verb == "preview":
        preview(args.operation, args.format)
        return 0
    return run_operation(args.operation)


if __name__ == "__main__":
    raise SystemExit(main())
