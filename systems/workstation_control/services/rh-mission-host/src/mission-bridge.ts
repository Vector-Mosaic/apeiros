import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { TextDecoder } from 'node:util'

import type { MissionHostConfig } from './config.js'

const BRIDGE_REQUEST_SCHEMA_VERSION = 'mathematical_research.mission_host_bridge_request.v1'
const TOOL_RESULT_SCHEMA_VERSION = 'tool_result.v1'
const TOOL_ID = 'tool.mathematical_research.rh_mission'
const BRIDGE_DIAGNOSTIC_TAIL_CHARACTERS = 32 * 1024
const MISSION_BRIDGE_PATH = '/usr/bin:/bin'


/** A source checkout can bind its exact locally built index. No user config,
 * account variables or executable search path travel into the Core worker. */
function nativeIndexEnvironment(): NodeJS.ProcessEnv {
  const library = process.env.RH_NATIVE_INDEX_LIBRARY
  const digest = process.env.RH_NATIVE_INDEX_SHA256
  if (library === undefined && digest === undefined) return {}
  if (!library || !path.isAbsolute(library) || !digest || !/^[a-f0-9]{64}$/.test(digest)) {
    throw new Error('Native index library and SHA-256 must be supplied together')
  }
  return { RH_NATIVE_INDEX_LIBRARY: library, RH_NATIVE_INDEX_SHA256: digest }
}

function discoveryEnvironment(projectId: string): NodeJS.ProcessEnv {
  const project = process.env.RH_RESEARCH_DISCOVERY_SOCKET
  const shared = process.env.RESEARCH_SHARED_LIBRARY_SOCKET
  // An explicitly enrolled archive belongs only to its receiving project.
  // A missing or invalid route leaves this collection unavailable, without
  // redirecting a read to either existing reader or disabling unrelated work.
  const archive = process.env.RESEARCH_ARCHIVE_SOCKET
  const enrolled = archive && projectId === process.env.RESEARCH_ARCHIVE_TARGET_PROJECT_ID &&
    path.posix.isAbsolute(archive) && archive !== '/' && path.posix.resolve(archive) === archive &&
    Buffer.byteLength(archive) < 108 &&
    ![project, shared].some(reader => reader && path.posix.resolve(reader) === archive)
  return {
    ...(project ? { RH_RESEARCH_DISCOVERY_SOCKET: project } : {}),
    ...(shared ? { RESEARCH_SHARED_LIBRARY_SOCKET: shared } : {}),
    ...(enrolled ? { RESEARCH_ARCHIVE_SOCKET: archive } : {}),
  }
}
const BRIDGE_WORKER_FRAME_BYTES = 256 * 1024
const MISSION_BRIDGE_RUNTIME_FILE =
  /^mission-bridge-(?:request|response)\.[1-9]\d*\.[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.json(?:\.finalizer)?$/

export type JsonObject = Record<string, unknown>
const OWNER_TIMING_STAGES = new Set([
  'bridge_dispatch', 'owner_open', 'host_binding', 'capture_cas',
  'semantic_dispatch', 'transaction', 'current_boundary',
  'research_snapshot', 'read_authority', 'read_selection', 'read_records',
  'read_snapshot_open', 'read_snapshot_held', 'read_discovery_wait',
  'read_discovery_project', 'read_discovery_library', 'read_discovery_archive',
  'read_discovery', 'read_history', 'read_navigation', 'read_search',
  'scientific_validation', 'interpreted_evidence_validation', 'exact_source',
  'context_prepare', 'index_prepare', 'capture_projection', 'index_update',
  'index_event_preimages', 'index_page_pack', 'index_page_persist', 'index_lifetime_edges',
  'index_current_worker_join', 'index_current_worker_accepted', 'index_current_worker_fallback',
  'page_retirement', 'publication_readback', 'history_checkpoint',
  'history_page', 'history_origin', 'history_materialize',
  'native_apply', 'native_finalize', 'native_read',
  'checkpoint_source_handoff', 'checkpoint_source_copy',
  'checkpoint_source_readback', 'checkpoint_source_verify',
])
export type OwnerOperationStageTimings = Record<string, {
  calls: number; failed_calls: number; wall_inclusive_seconds: number; cpu_inclusive_seconds: number
}>
// Mirror research_core.operation_timing's private writer projection. Labels
// are a closed set even when a native library reports other numeric counters.
const OWNER_NATIVE_COUNTERS = new Set([
  'qualified_input_records', 'save_fact_gram_leaves', 'save_gram_resident_rows', 'save_gram_spill_rows',
  'sqlite_cache_write_pages', 'sqlite_cache_write_pages_available',
  'save_sqlite_cache_hits', 'save_sqlite_cache_misses',
  'save_sqlite_cache_used_start_bytes', 'save_sqlite_cache_used_end_bytes',
  'save_sqlite_cache_samples', 'save_sqlite_cache_unavailable',
  'ordinary_inventory_bytes_checked', 'ordinary_inventory_wall_ns',
  'ordinary_inventory_decodes', 'ordinary_inventory_decode_reuses',
  'ordinary_inventory_scope_rejections', 'ordinary_inventory_rejection_reuses',
  'page_read_requests', 'page_callback_cache_hits', 'page_loads', 'page_bytes_loaded',
  'page_writes_staged', 'page_bytes_staged', 'page_retirements_staged',
  'page_rows_flushed', 'page_body_bytes_flushed', 'blob_body_bytes_flushed', 'blob_body_bytes_staged',
  'ordinary_write_page_decodes', 'ordinary_write_page_decoded_bytes', 'ordinary_write_page_expanded_bytes',
  'ordinary_write_page_cache_hits', 'ordinary_write_page_cache_misses', 'ordinary_write_page_cache_evictions',
  'sqlite_cache_spill_pages', 'sqlite_cache_spill_pages_available',
  'sqlite_tempbuf_spill_bytes', 'sqlite_tempbuf_spill_bytes_available',
  'temporal_plan_resident_rows', 'temporal_plan_spill_rows', 'temporal_scratch_peak_bytes',
  'temporal_scratch_read_bytes', 'temporal_scratch_write_bytes',
  'temporal_catalogue_wall_ns', 'temporal_catalogue_page_loads', 'temporal_catalogue_page_bytes_loaded',
  'temporal_catalogue_page_writes_staged', 'temporal_catalogue_terms_selected', 'temporal_catalogue_terms_inserted',
  'temporal_catalogue_owner_keys_selected', 'temporal_catalogue_owner_keys_inserted',
  'temporal_catalogue_targets_selected', 'temporal_catalogue_targets_inserted',
  'temporal_predecessor_absent_new_identity', 'temporal_predecessor_segments', 'temporal_predecessor_both',
  'temporal_head_history_wall_ns', 'temporal_head_history_page_loads', 'temporal_head_history_page_bytes_loaded',
  'temporal_head_history_scopes', 'temporal_head_history_cuts', 'temporal_head_history_incomplete',
  'temporal_overlay_wall_ns', 'temporal_overlay_page_loads', 'temporal_overlay_page_bytes_loaded',
  'temporal_overlay_excluded_cut_windows', 'temporal_overlay_scoped_normal_windows', 'temporal_overlay_scoped_scalar_keys',
  'temporal_overlay_probes', 'temporal_overlay_values', 'temporal_overlay_tombstones',
  'temporal_resolution_wall_ns', 'temporal_resolution_page_loads', 'temporal_resolution_page_bytes_loaded',
  'temporal_frozen_lookups', 'temporal_frozen_opens', 'temporal_frozen_body_loads', 'temporal_frozen_node_cache_hits',
  'temporal_ordered_page_reads', 'temporal_ordered_overlay_gap_hits',
  ...['sources', 'actions', 'used_sources', 'plan', 'positive_refs', 'old_successors',
    'old_targets', 'old_heads', 'occurrences', 'new_heads', 'new_targets', 'build_facts',
    'current', 'events', 'ordinary', 'temporal', 'negative_refs', 'cleanup'].map(phase => `save_apply_${phase}_wall_ns`),
  ...['begin', 'source_begin', 'field_begin', 'field_chunk', 'field_step',
    'source_finish', 'scope_action', 'finish', 'apply_step'].map(action => `save_content_${action}_wall_ns`),
  'save_finalize_wall_ns', 'save_content_apply_step_calls',
  ...['current', 'events', 'ordinary', 'temporal'].flatMap(phase =>
    ['page_bytes_loaded', 'page_bytes_staged', 'page_writes_staged', 'sqlite_cache_spill_pages']
      .map(metric => `save_apply_${phase}_${metric}`)),
  ...['current', 'events'].flatMap(role => [
    'publish_wall_ns', 'frozen_census_admitted_applies', 'frozen_census_unavailable_applies',
    'frozen_census_absent_keys', 'frozen_physical_keys', 'normal_census_gaps',
    'normal_census_windows', 'bloom_probes', 'bloom_rejections',
    'hint_restored_runs', 'hint_probes', 'hint_rejections',
    'identity_restored_runs', 'identity_covered_runs', 'identity_eligible_keys',
    'identity_proved_keys', 'identity_skipped_keys', 'identity_shadow_keys',
    'identity_unproved_keys', 'identity_excluded_windows', 'identity_mixed_windows',
    'identity_overlay_hits', 'identity_base_hits',
    'normal_windows', 'scalar_keys', 'wide_fallback_keys',
  ].map(metric => `ordinary_${role}_${metric}`)),
])
interface OwnerNativeWork {
  apply_calls: number
  successful_finalizations: number
  stats_snapshots: number
  observation_errors: number
  at_connection_close?: 1
  staged?: 0 | 1
  connection_in_transaction?: 0 | 1
  counters?: Record<string, number>
}
export type OwnerOperationTimingObserver = (timings: OwnerOperationStageTimings, nativeWork?: OwnerNativeWork) => void

function validatedOwnerNativeWork(value: unknown): OwnerNativeWork | undefined {
  const count = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0
  if (!isRecord(value) || !count(value.apply_calls) || value.apply_calls === 0 ||
      !count(value.successful_finalizations) || value.successful_finalizations > value.apply_calls ||
      !count(value.stats_snapshots) || value.stats_snapshots > value.apply_calls || !count(value.observation_errors)) return
  const state = { apply_calls: value.apply_calls, successful_finalizations: value.successful_finalizations,
    stats_snapshots: value.stats_snapshots, observation_errors: value.observation_errors }
  if (state.observation_errors || !state.stats_snapshots) return Object.keys(value).length === 4 ? state : undefined
  if (state.stats_snapshots > 1 && (state.stats_snapshots !== state.apply_calls ||
      state.successful_finalizations !== state.apply_calls || value.staged !== 0 || value.connection_in_transaction !== 0)) return
  if (Object.keys(value).length !== 8 || value.at_connection_close !== 1 ||
      (value.staged !== 0 && value.staged !== 1) ||
      (value.connection_in_transaction !== 0 && value.connection_in_transaction !== 1) ||
      !isRecord(value.counters)) return
  const counters: Record<string, number> = {}
  for (const [name, n] of Object.entries(value.counters)) {
    if (!OWNER_NATIVE_COUNTERS.has(name) || !count(n)) return
    counters[name] = n
  }
  return { ...state, at_connection_close: 1, staged: value.staged,
    connection_in_transaction: value.connection_in_transaction, counters }
}

export interface OwnerFailureDiagnostic {
  stage: 'owner_open' | 'host_binding' | 'owner_execution'
  sqlite_errorcode: number
  sqlite_errorname: 'SQLITE_BUSY' | 'SQLITE_BUSY_RECOVERY' | 'SQLITE_BUSY_SNAPSHOT' | 'SQLITE_BUSY_TIMEOUT' | null
}
export type OwnerFailureDiagnosticObserver = (diagnostic: OwnerFailureDiagnostic) => unknown

const PARTICIPANT_COMMANDS = new Set([
  'admit_participant_runtime', 'read_organization', 'execute_organization_operation',
  'participant_orientation', 'original_participant_operation', 'execute_participant_semantic_operation', 'validate_semantic_request',
  'execute_participant_research_read', 'capture_participant_material_observation', 'share_participant_files',
  'issue_participant_formal_grant', 'execute_participant_formal', 'open_participant_admission_case',
  'execute_participant_formal_attempt', 'host_snapshot', 'reconstruct',
  'prepare_recovery_source', 'read_recovery_source', 'reconcile_recovery_source',
])
const ORGANIZATION_READ_MODES = [
  'read', 'list', 'usage', 'inspect', 'authorize_communication', 'formal_correspondence_outcome', 'workspace_binding', 'decision_delivery',
  'original_operation', 'execution_authority', 'a1_visible_source', 'prepare_operation', 'prepare_host_operation', 'mission_execution', 'authorize_execution_control', 'calculation_materials',
] as const
type OrganizationReadMode = typeof ORGANIZATION_READ_MODES[number]

interface OwnerCommandDiagnostic {
  action: string
  mode?: OrganizationReadMode
  owner_failure_diagnostic?: OwnerFailureDiagnostic
}

function validatedOwnerFailureDiagnostic(value: unknown): OwnerFailureDiagnostic | null {
  if (!isRecord(value) || Object.keys(value).sort().join(',') !==
    'sqlite_errorcode,sqlite_errorname,stage') return null
  if (typeof value.stage !== 'string' || !['owner_open', 'host_binding', 'owner_execution'].includes(value.stage) ||
    typeof value.sqlite_errorcode !== 'number' || !Number.isSafeInteger(value.sqlite_errorcode) ||
    value.sqlite_errorcode <= 0 || value.sqlite_errorcode % 256 !== 5) return null
  const names: Record<number, string> = {
    5: 'SQLITE_BUSY', 261: 'SQLITE_BUSY_RECOVERY',
    517: 'SQLITE_BUSY_SNAPSHOT', 773: 'SQLITE_BUSY_TIMEOUT',
  }
  if (value.sqlite_errorname !== null && (typeof value.sqlite_errorname !== 'string' ||
    value.sqlite_errorname !== names[value.sqlite_errorcode])) return null
  return structuredClone(value) as unknown as OwnerFailureDiagnostic
}

/** Private bridge metadata only; scientific payload and public observation schema stay unchanged. */
function validatedOwnerStageTimings(value: unknown): OwnerOperationStageTimings | null {
  if (!isRecord(value) || Object.keys(value).some((stage) => !OWNER_TIMING_STAGES.has(stage))) return null
  const keys = ['calls', 'cpu_inclusive_seconds', 'failed_calls', 'wall_inclusive_seconds']
  for (const row of Object.values(value)) {
    if (!isRecord(row) || Object.keys(row).sort().join(',') !== keys.join(',')) return null
    if (Object.values(row).some((item) => typeof item !== 'number' || !Number.isFinite(item) ||
      item < 0 || item > Number.MAX_SAFE_INTEGER)) return null
    if (!Number.isSafeInteger(row.calls) || Number(row.calls) < 1 ||
      !Number.isSafeInteger(row.failed_calls) || Number(row.failed_calls) > Number(row.calls)) return null
  }
  return structuredClone(value) as OwnerOperationStageTimings
}

export interface MissionBridgeConfig {
  repoRoot: string
  releaseSha: string
  missionWorkspaceRoot: string
  runtimeDir: string
  codexHome: string
  pythonPath: string
  codexCliPath: string
  missionScriptPath: string
  projectId: string
  missionId: string
  pollIntervalMs: number
  permissionProfileId: string
  trustedMcpServerIds: readonly string[]
  trustedAppIds: readonly string[]
}

export interface BridgeCommandOptions {
  cwd: string
  encoding: 'utf8'
  env: NodeJS.ProcessEnv
  shell: false
  windowsHide: true
  signal: AbortSignal
  forceSignal: AbortSignal
}

export interface BridgeCommandResult {
  exitCode: number | null
  terminationSignal: NodeJS.Signals | null
  stdout: string
  stderr: string
  stderrTruncated: boolean
}

export interface BridgeProcessDiagnostic {
  exitCode: number | null
  terminationSignal: NodeJS.Signals | null
  stderrTail: string
  stderrTruncated: boolean
  responseError: string | null
}

export type BridgeCommandRunner = (
  executable: string,
  args: readonly string[],
  options: BridgeCommandOptions,
) => Promise<BridgeCommandResult>

type BridgeRequestWriter = (filePath: string, encoded: string) => Promise<void>

export interface ExecutiveEpochBinding {
  rootThreadId: string
  executiveEpochId: string
}

export interface MissionAuthorizationCut extends JsonObject {
  project_commit: number
  current_root_digest: string
  transition_head_digest: string | null
  canonical_authority_digest: string
}

export interface SuspendedEpochCutInput extends ExecutiveEpochBinding {
  expectedCut: MissionAuthorizationCut
  workspaceRoot: string
}

export interface BindExecutiveEpochInput {
  executiveEpochId: string
  rootThreadId: string
  workspaceRoot: string
}

export interface DirectFailedEpochReconciliation extends JsonObject {
  stage: 'authorization_only' | 'goal_runtime'
  failure_reason: string
}

export interface DirectFailedExecutiveEpochInput {
  executiveEpochId: string
  reconciliation: DirectFailedEpochReconciliation
}

export interface SemanticOperationBinding {
  rootThreadId: string
  executiveEpochId: string
}

export interface CheckpointSourceFailureWarning {
  readonly code:
    | 'checkpoint_source_capture_failed_writer_reacquired'
    | 'checkpoint_source_operation_teardown_failed_writer_revalidated'
    | 'checkpoint_source_snapshot_skipped_writer_preserved'
  readonly reason_code: string
  readonly database_bytes: number | null
  readonly handoff_elapsed_ms: number
  readonly capacity_required_bytes?: number
  readonly capacity_available_bytes?: number
  readonly capacity_reserve_bytes?: number
}

export type CheckpointSourceFailureWarningObserver = (
  warning: CheckpointSourceFailureWarning,
) => unknown

export interface CheckpointSourceProgress {
  phase: 'copy' | 'readback'
  completed: number
  total: number
}
export interface CheckpointSourceFinalizerReceipt {
  status: 'published' | 'cancelled' | 'failed' | 'skipped'
  checkpoint_id: string
  project_commit: number
  reason_code: string | null
}
export interface CheckpointSourceFinalizerObservation {
  receipt: CheckpointSourceFinalizerReceipt | null
  process: BridgeCommandResult
  continuationSafety: 'safe' | 'unsafe' | 'unverified'
  error: Error | null
  ownerStageTimings?: OwnerOperationStageTimings
}
export interface CheckpointSourceObserver {
  progress?(value: CheckpointSourceProgress): unknown
  finalizer?(value: CheckpointSourceFinalizerObservation): unknown
}

export interface RecoverySourceCut extends JsonObject {
  project_commit: number
  root_digest: string
  canonical_authority_digest: string
  source_root_identity: string
}
export interface RecoverySourceRequest {
  operation_id: string
  mission_id: string
  expected_release_sha: string
  expected_workspace_root_identity: string
  protected_cut: RecoverySourceCut | null
  protected_position: Pick<RecoverySourceCut, 'project_commit' | 'root_digest' | 'source_root_identity'> | null
}
export interface RecoverySourceFinalizerObservation {
  result: JsonObject | null
  process: BridgeCommandResult
  continuationSafety: 'safe' | 'unsafe' | 'unverified'
  error: Error | null
  ownerStageTimings?: OwnerOperationStageTimings
}
export interface RecoverySourceObserver {
  /** Only release preemption may ask the exact acquired source worker to cancel its copy. */
  updatePreemption?: AbortSignal
  progress?(value: CheckpointSourceProgress): unknown
  finalizer?(value: RecoverySourceFinalizerObservation): unknown
}

export interface CandidateA1ReviewGrantBinding extends ExecutiveEpochBinding {
  childThreadId: string
  parentThreadId: string
  depth: number
}

export interface ResearchReadBinding extends ExecutiveEpochBinding {
  callerThreadId: string
  parentThreadId: string
  depth: number
}

export interface CandidateA1ReviewBinding extends ExecutiveEpochBinding {
  callerThreadId: string
  parentThreadId: string
  depth: number
  turnId: string
}

export interface AdmissionGrantBinding extends ExecutiveEpochBinding {
  childThreadId: string
  parentThreadId: string
  depth: number
}

export interface AdmissionBinding extends ExecutiveEpochBinding {
  callerThreadId: string
  parentThreadId: string
  depth: number
  turnId: string
}

export interface FormalAttemptRequest {
  selected_bet_sha256: string
  correction_basis: string | null
}

export interface GoalStopContext {
  threadId: string
  reason: string
  containmentScope: 'goal_local' | 'mission_fence'
}

export class MissionBridgeError extends Error {
  // Operator-only. Model-facing errors and JSON.stringify must never carry the native diagnostic.
  readonly #commandDiagnostic: OwnerCommandDiagnostic | undefined
  get commandDiagnostic(): OwnerCommandDiagnostic | undefined { return this.#commandDiagnostic }

  constructor(
    message: string,
    readonly exitCode: number | null,
    readonly ownerErrors: readonly unknown[] = [],
    readonly terminationSignal: NodeJS.Signals | null = null,
    readonly processDiagnostic: BridgeProcessDiagnostic = {
      exitCode,
      terminationSignal,
      stderrTail: '',
      stderrTruncated: false,
      responseError: null,
    },
    command?: OwnerCommandDiagnostic,
  ) {
    super(message)
    this.name = 'MissionBridgeError'
    if (command && PARTICIPANT_COMMANDS.has(command.action)) {
      const failure = validatedOwnerFailureDiagnostic(command.owner_failure_diagnostic)
      this.#commandDiagnostic = Object.freeze({
        action: command.action,
        ...(command.action === 'read_organization' && command.mode && ORGANIZATION_READ_MODES.includes(command.mode)
          ? { mode: command.mode } : {}),
        ...(failure ? { owner_failure_diagnostic: Object.freeze(failure) } : {}),
      })
    }
  }
}

export class CheckpointCommittedSourceHandoffBridgeError extends MissionBridgeError {
  constructor(
    exitCode: number | null,
    ownerErrors: readonly unknown[],
    terminationSignal: NodeJS.Signals | null,
    processDiagnostic: BridgeProcessDiagnostic,
    readonly checkpoint: JsonObject,
    readonly continuationSafety: 'safe' | 'unsafe' | 'unverified',
    readonly sourcePublicationState: 'unknown' | 'published',
    readonly sourceHandoffFailureCode: string,
  ) {
    super(
      'RH Mission checkpoint committed, but post-commit operational handling requires owner-checkpoint containment; do not replay the research or checkpoint',
      exitCode,
      ownerErrors,
      terminationSignal,
      processDiagnostic,
    )
    this.name = 'CheckpointCommittedSourceHandoffBridgeError'
  }
}

export class CheckpointDispositionUnverifiedBridgeError extends MissionBridgeError {
  constructor(
    message: string,
    exitCode: number | null,
    ownerErrors: readonly unknown[],
    terminationSignal: NodeJS.Signals | null,
    processDiagnostic: BridgeProcessDiagnostic,
    readonly rootThreadId: string,
    readonly executiveEpochId: string,
  ) {
    super(message, exitCode, ownerErrors, terminationSignal, processDiagnostic)
    this.name = 'CheckpointDispositionUnverifiedBridgeError'
  }
}

export class MissionBridgeCancelledError extends Error {
  constructor(readonly reason: unknown) {
    super('RH Mission owner operation was explicitly cancelled')
    this.name = 'MissionBridgeCancelledError'
  }
}

/** Host-authenticated execution identity, never supplied by a model tool argument. */
export interface ParticipantBinding {
  participantId: string
  executionId: string
  nativeThreadId: string
}

/** Enter the scientific writer only when this exact pack is ready to publish. */
export type ParticipantPackAdmission = (
  commit: () => Promise<BridgeCommandResult>, waiting?: AbortSignal,
) => Promise<BridgeCommandResult>

export interface OrganizationOperationRequest {
  operation_id: string
  operation: string
  input: JsonObject
}

export interface OrganizationReadRequest {
  mode: OrganizationReadMode
  since?: number
  known_proof_progress?: string
  for_operation?: string
  kind?: string
  id?: string
  revision?: number
  after?: readonly [string, string]
  page_size?: number
  effect?: 'communicate' | 'attention' | 'inspect'
  include_formal_correspondence?: true
  correspondence?: {
    sender: { participant_id: string; execution_id: string; native_thread_id: string }
    sent_at: string
    scope?: JsonObject
  }
  participant_id?: string
  request?: OrganizationOperationRequest
  action?: 'poll' | 'write' | 'interrupt' | 'terminate' | 'readOperation'
  materials?: ReadonlyArray<Readonly<{ reference: string; identity: string; include_text?: boolean }>>
}

export interface OriginalOrganizationInvocation {
  state: 'never_dispatched' | 'reaped' | 'unknown'
  evidence: JsonObject
}

interface OrganizationInvocationRecord {
  privateExecutionReport: boolean
  requestSha256: string
  settled: boolean
  dispatch: JsonObject | null
  terminal: JsonObject | null
}

export interface ParticipantMissionOwnerBridge extends MissionOwnerBridge {
  setWalLifetime?(active: boolean): Promise<void>
  walLifetimeStatus?(): JsonObject
  readRecoverySource(request: RecoverySourceRequest, signal?: AbortSignal): Promise<JsonObject>
  reconcileRecoverySource(request: RecoverySourceRequest, signal?: AbortSignal): Promise<JsonObject>
  prepareRecoverySource(request: RecoverySourceRequest, signal?: AbortSignal, observer?: RecoverySourceObserver,
    timingObserver?: OwnerOperationTimingObserver, failureObserver?: OwnerFailureDiagnosticObserver): Promise<JsonObject>
  issueParticipantFormalGrant(request: unknown, binding: ParticipantBinding, signal?: AbortSignal, retainedGrant?: JsonObject): Promise<JsonObject>
  executeParticipantFormal(request: unknown, grant: JsonObject, binding: ParticipantBinding, signal?: AbortSignal, operationId?: string): Promise<JsonObject>
  openParticipantAdmissionCase(request: unknown, binding: ParticipantBinding, signal?: AbortSignal, operationId?: string): Promise<JsonObject>
  executeParticipantFormalAttempt(request: FormalAttemptRequest, binding: ParticipantBinding, signal?: AbortSignal, operationId?: string): Promise<JsonObject>
  /** Private Host lifecycle admission; never a participant-authored operation. */
  admitParticipantRuntime(signal?: AbortSignal, options?: { closeout: true; admitted_result_digest: string }): Promise<JsonObject>
  readOrganization(request: OrganizationReadRequest, binding?: ParticipantBinding, signal?: AbortSignal): Promise<JsonObject>
  executeOrganizationOperation(request: OrganizationOperationRequest, binding?: ParticipantBinding, hostAction?: boolean, signal?: AbortSignal): Promise<JsonObject>
  originalOrganizationInvocation(operationId: string): Promise<OriginalOrganizationInvocation>
  participantOrientation(binding: ParticipantBinding, signal?: AbortSignal): Promise<JsonObject>
  originalParticipantOperation(operationId: string, binding: ParticipantBinding, signal?: AbortSignal): Promise<JsonObject>
  executeParticipantSemanticOperation(
    request: unknown, binding: ParticipantBinding, signal?: AbortSignal,
    participantQueryContext?: Readonly<{ cursor_mac_key: string }>,
    timingObserver?: OwnerOperationTimingObserver, failureObserver?: OwnerFailureDiagnosticObserver,
    operationId?: string,
  ): Promise<JsonObject>
  executeParticipantResearchRead(
    request: unknown, binding: ParticipantBinding, signal: AbortSignal | undefined,
    participantQueryContext: Readonly<{ cursor_mac_key: string }>, failureObserver?: OwnerFailureDiagnosticObserver,
    timingObserver?: OwnerOperationTimingObserver,
  ): Promise<JsonObject>
  shareParticipantFiles(request: JsonObject, binding: ParticipantBinding, workspaceRoot: string,
    operationId: string, signal?: AbortSignal, timingObserver?: OwnerOperationTimingObserver,
    admitPack?: ParticipantPackAdmission): Promise<JsonObject>
  captureParticipantMaterialObservation(
    observation: unknown, binding: ParticipantBinding, signal?: AbortSignal,
    timingObserver?: OwnerOperationTimingObserver, failureObserver?: OwnerFailureDiagnosticObserver,
  ): Promise<JsonObject>
}

export interface MissionOwnerBridge {
  cancelOutstanding(reason?: unknown): Promise<void>
  /** Dispose this Host's transport after its final owner operation has settled. */
  close?(): Promise<void>
  assertHealthy?(): void
  reconstruct(signal?: AbortSignal): Promise<JsonObject>
  hostSnapshot(signal?: AbortSignal): Promise<JsonObject>
  authorizeExecutiveEpoch(expectedCut: MissionAuthorizationCut, signal?: AbortSignal): Promise<JsonObject>
  validateSuspendedEpochCut(input: SuspendedEpochCutInput, signal?: AbortSignal): Promise<JsonObject>
  bindExecutiveEpoch(input: BindExecutiveEpochInput, signal?: AbortSignal): Promise<JsonObject>
  validateSemanticRequest(request: unknown, signal?: AbortSignal, participant?: true): Promise<void>
  executeSemanticOperation(
    request: unknown,
    binding: SemanticOperationBinding,
    signal?: AbortSignal,
    rootQueryContext?: Readonly<{ cursor_mac_key: string }>,
    warningObserver?: CheckpointSourceFailureWarningObserver,
    timingObserver?: OwnerOperationTimingObserver,
    failureObserver?: OwnerFailureDiagnosticObserver,
    sourceObserver?: CheckpointSourceObserver,
  ): Promise<JsonObject>
  executeResearchRead(
    request: unknown,
    binding: ResearchReadBinding,
    signal: AbortSignal | undefined,
    researchQueryContext: Readonly<{ cursor_mac_key: string }>,
    failureObserver?: OwnerFailureDiagnosticObserver,
  ): Promise<JsonObject>
  issueCandidateA1ReviewGrant(
    request: unknown,
    binding: CandidateA1ReviewGrantBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  executeCandidateA1Review(
    request: unknown,
    grant: JsonObject,
    binding: CandidateA1ReviewBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  openCompleteClaimAdmissionCase(
    request: unknown,
    binding: SemanticOperationBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  issueAdmissionReviewGrant(
    request: unknown,
    binding: AdmissionGrantBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  issueAdmissionDecisionGrant(
    request: unknown,
    binding: AdmissionGrantBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  executeAdmissionReview(
    request: unknown,
    grant: JsonObject,
    binding: AdmissionBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  executeAdmissionDecision(
    request: unknown,
    grant: JsonObject,
    binding: AdmissionBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  executeFormalAttempt(
    request: FormalAttemptRequest,
    binding: ExecutiveEpochBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject>
  captureNativeMaterialObservation(
    observation: unknown,
    binding: ExecutiveEpochBinding,
    signal?: AbortSignal,
    timingObserver?: OwnerOperationTimingObserver,
    failureObserver?: OwnerFailureDiagnosticObserver,
  ): Promise<JsonObject>
  fenceMission(context: GoalStopContext, binding: ExecutiveEpochBinding, signal?: AbortSignal): Promise<JsonObject>
  recordDirectFailedExecutiveEpoch(
    input: DirectFailedExecutiveEpochInput,
    signal?: AbortSignal,
  ): Promise<JsonObject>
}

function isRecord(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function participantWireBinding(binding: ParticipantBinding): JsonObject {
  if (!isRecord(binding) || Object.keys(binding).sort().join(',') !== 'executionId,nativeThreadId,participantId' ||
      [binding.participantId, binding.executionId, binding.nativeThreadId].some(
        value => typeof value !== 'string' || value.length === 0 || value !== value.trim(),
      )) {
    throw new Error('Authenticated participant binding has an invalid closed shape')
  }
  return { participant_id: binding.participantId, execution_id: binding.executionId, native_thread_id: binding.nativeThreadId }
}

function participantQueryPayload(context: Readonly<{ cursor_mac_key: string }>): JsonObject {
  if (!isRecord(context) || Object.keys(context).join(',') !== 'cursor_mac_key' ||
      typeof context.cursor_mac_key !== 'string' || !/^[0-9a-f]{64}$/.test(context.cursor_mac_key)) {
    throw new Error('Private participant query signing context is invalid')
  }
  return { cursor_mac_key: context.cursor_mac_key }
}

function recoverySourceCut(value: unknown): RecoverySourceCut {
  if (!isRecord(value) || Object.keys(value).sort().join(',') !== 'canonical_authority_digest,project_commit,root_digest,source_root_identity' ||
      !Number.isSafeInteger(value.project_commit) || (value.project_commit as number) < 0 ||
      ['root_digest', 'canonical_authority_digest', 'source_root_identity'].some(
        key => typeof value[key] !== 'string' || !/^[0-9a-f]{64}$/.test(value[key] as string),
      )) throw new Error('Recovery source cut is invalid')
  return value as RecoverySourceCut
}

function recoverySourceResult(value: unknown, request: JsonObject, acquired: boolean): JsonObject {
  if (!acquired && isRecord(value) && value.status === 'outcome_unresolved') {
    if (Object.keys(value).sort().join(',') !== 'operation_id,phase,recovery_cut,status' ||
        value.operation_id !== request.operation_id || !['admitted', 'acquired'].includes(String(value.phase)) ||
        recoverySourceCut(value.recovery_cut).source_root_identity !== request.expected_workspace_root_identity) {
      throw new Error('Recovery source readback differs from its original operation')
    }
    return value
  }
  if (!isRecord(value) || value.operation_id !== request.operation_id ||
      !['acquired', 'published', 'source_available', 'no_newer_cut', 'safe_skip', 'unsafe_failure'].includes(String(value.status)) ||
      (acquired ? value.status !== 'acquired' : value.status === 'acquired') ||
      Object.keys(value).some(key => !['operation_id', 'status', 'recovery_cut', 'source_binding', 'failure'].includes(key)) ||
      !Object.hasOwn(value, 'recovery_cut')) throw new Error('Recovery source result differs from its exact operation')
  const cut = recoverySourceCut(value.recovery_cut)
  if (cut.source_root_identity !== request.expected_workspace_root_identity) throw new Error('Recovery source result changed workspace identity')
  if (acquired && Object.keys(value).length !== 3) throw new Error('Recovery source acquisition has an invalid closed shape')
  if (value.status === 'published' && !isRecord(value.source_binding)) throw new Error('Published recovery source has no binding')
  return value
}

function recoveryReadAction(action: string): boolean {
  return ['reconstruct', 'host_snapshot', 'fence_mission', 'record_direct_failed_executive_epoch',
    'read_organization', 'participant_orientation', 'original_participant_operation', 'read_recovery_source',
    'reconcile_recovery_source'].includes(action)
}

function exactCheckpointInvocation(
  action: string,
  payload: JsonObject,
): Readonly<{ rootThreadId: string; executiveEpochId: string }> | null {
  const request = isRecord(payload.request) ? payload.request : null
  const binding = isRecord(payload.binding) ? payload.binding : null
  if (
    action !== 'execute_semantic_operation' ||
    request === null ||
    Object.keys(request).sort().join(',') !== 'input,operation,schema_version' ||
    request.schema_version !== 'mathematical_research.mission_semantic_request.v1' ||
    request.operation !== 'checkpoint' ||
    !isRecord(request.input) ||
    Object.keys(request.input).length !== 0 ||
    binding === null ||
    Object.keys(binding).sort().join(',') !== 'executiveEpochId,rootThreadId' ||
    typeof binding.rootThreadId !== 'string' ||
    binding.rootThreadId.length === 0 ||
    typeof binding.executiveEpochId !== 'string' ||
    binding.executiveEpochId.length === 0
  ) {
    return null
  }
  return {
    rootThreadId: binding.rootThreadId,
    executiveEpochId: binding.executiveEpochId,
  }
}

function completedCheckpointResult(
  value: JsonObject,
  processResult: BridgeCommandResult,
  action: string,
  payload: JsonObject,
  durableResponseBeforeExit = false,
): JsonObject | null {
  const invocation = exactCheckpointInvocation(action, payload)
  const data = value.data
  const checkpoint = isRecord(data) && isRecord(data.result) ? data.result : null
  if (
    invocation === null ||
    (!durableResponseBeforeExit && processResult.exitCode !== 0) ||
    processResult.terminationSignal !== null ||
    value.status !== 'ok' ||
    (value.errors as unknown[]).length !== 0 ||
    !isRecord(data) ||
    Object.keys(data).sort().join(',') !== 'error,operation,result,schema_version,status' ||
    data.schema_version !== 'mathematical_research.mission_semantic_result.v1' ||
    data.operation !== 'checkpoint' ||
    data.status !== 'completed' ||
    data.error !== null ||
    checkpoint === null ||
    Object.keys(checkpoint).sort().join(',') !== 'checkpoint_id,executive_epoch_id,state' ||
    typeof checkpoint.checkpoint_id !== 'string' ||
    checkpoint.checkpoint_id.length === 0 ||
    checkpoint.executive_epoch_id !== invocation.executiveEpochId ||
    checkpoint.state !== 'checkpointed'
  ) {
    return null
  }
  return checkpoint
}

function rejectedCheckpointResult(
  value: JsonObject,
  processResult: BridgeCommandResult,
  action: string,
  payload: JsonObject,
): JsonObject | null {
  const invocation = exactCheckpointInvocation(action, payload)
  const data = value.data
  const error = isRecord(data) && isRecord(data.error) ? data.error : null
  const errorKeys = error === null ? [] : Object.keys(error).sort()
  const requiredErrorKeys = ['code', 'correction', 'failure_scope', 'message', 'property']
  const checkpointErrors = new Map<string, readonly [string, string, string]>([
    ['mission_operation_request_invalid', ['request_shape', 'call', 'revise_request']],
    ['mission_operation_owner_fact_forbidden', ['authority_separation', 'call', 'remove_owner_fact']],
    ['mission_operation_not_allowed', ['operation_authorization', 'call', 'choose_authorized_operation']],
    ['mission_operation_state_conflict', ['current_owner_state', 'call', 'refresh_then_rejudge_if_semantics_changed']],
    ['mission_operation_unavailable', ['interface_availability', 'operation', 'repair_owner_interface']],
    ['executive_epoch_unavailable', ['executive_authority', 'goal', 'authorize_fresh_goal']],
    ['mission_authorization_expired', ['mission_authority', 'operation', 'renew_mission_authorization']],
    ['mission_fenced', ['shared_operational_safety', 'mission', 'owner_reconciliation_required']],
    ['mission_checkpoint_rejected', ['checkpoint_domain_invariants', 'call', 'continue_epoch_before_checkpoint']],
  ])
  const exactError = error === null || typeof error.code !== 'string'
    ? undefined
    : checkpointErrors.get(error.code)
  const errorShapeValid =
    error !== null &&
    (errorKeys.join(',') === requiredErrorKeys.join(',') ||
      errorKeys.join(',') === [...requiredErrorKeys, 'location'].sort().join(',')) &&
    typeof error.message === 'string' &&
    error.message.length > 0 &&
    exactError !== undefined &&
    error.property === exactError[0] &&
    error.failure_scope === exactError[1] &&
    error.correction === exactError[2] &&
    (!Object.hasOwn(error, 'location') ||
      (typeof error.location === 'string' && error.location.length > 0))
  if (
    invocation === null ||
    processResult.exitCode !== 0 ||
    processResult.terminationSignal !== null ||
    value.status !== 'ok' ||
    (value.errors as unknown[]).length !== 0 ||
    !isRecord(data) ||
    Object.keys(data).sort().join(',') !== 'error,operation,result,schema_version,status' ||
    data.schema_version !== 'mathematical_research.mission_semantic_result.v1' ||
    data.operation !== 'checkpoint' ||
    (data.status !== 'rejected' && data.status !== 'unavailable') ||
    data.result !== null ||
    !errorShapeValid
  ) {
    return null
  }
  return data
}

export const defaultCommandRunner: BridgeCommandRunner = (executable, args, options) =>
  new Promise((resolve) => {
    const child = spawn(executable, [...args], {
      cwd: options.cwd,
      env: options.env,
      shell: options.shell,
      windowsHide: options.windowsHide,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    let stderr = ''
    let stderrTruncated = false
    const appendStderr = (chunk: string): void => {
      const combined = `${stderr}${chunk}`
      if (combined.length > BRIDGE_DIAGNOSTIC_TAIL_CHARACTERS) {
        stderrTruncated = true
      }
      stderr = combined.slice(-BRIDGE_DIAGNOSTIC_TAIL_CHARACTERS)
    }
    const requestStop = (): void => {
      child.kill('SIGTERM')
    }
    const requestForceStop = (): void => {
      child.kill(process.platform !== 'win32' ? 'SIGUSR2' : 'SIGTERM')
    }
    if (options.signal.aborted) {
      requestStop()
    } else {
      options.signal.addEventListener('abort', requestStop, { once: true })
    }
    if (options.forceSignal.aborted) {
      requestForceStop()
    } else {
      options.forceSignal.addEventListener('abort', requestForceStop, { once: true })
    }
    child.stdout.resume()
    child.stderr.setEncoding('utf8')
    child.stderr.on('data', (chunk: string) => appendStderr(chunk))
    child.on('error', (error) => {
      appendStderr(`${error.name}: ${error.message}`)
    })
    child.on('close', (code, signal) => {
      options.signal.removeEventListener('abort', requestStop)
      options.forceSignal.removeEventListener('abort', requestForceStop)
      resolve({
        exitCode: code,
        terminationSignal: signal,
        stdout: '',
        stderr,
        stderrTruncated,
      })
    })
  })

const defaultRequestWriter: BridgeRequestWriter = async (filePath, encoded) => {
  await fs.promises.writeFile(filePath, encoded, { encoding: 'utf8', flag: 'wx', mode: 0o600 })
}

type BridgeWorkerSpawn = (
  executable: string,
  args: readonly string[],
  options: {
    cwd: string; env: NodeJS.ProcessEnv; shell: false; windowsHide: true
    stdio: ['pipe', 'pipe', 'pipe']
  },
) => ChildProcessWithoutNullStreams

interface WalAttachment {
  child: ChildProcessWithoutNullStreams
  ready: boolean
  closed: Promise<void>
  retiringAt: number | null
  retirement: NodeJS.Timeout | null
}

/** Optional SQLite lifecycle only. Never a request worker, fork parent or readiness gate. */
export class MissionWalLifetime {
  private active = false
  private current: WalAttachment | null = null
  private retry: NodeJS.Timeout | null = null
  private backoffMs = 1_000
  private starts = 0
  private failures = 0
  private lastFailure: 'launch' | 'opening' | 'lost' | 'retirement' | null = null
  private openMs: number | null = null
  private retireMs: number | null = null

  constructor(
    private readonly config: MissionBridgeConfig,
    private readonly spawnWorker: BridgeWorkerSpawn = (executable, args, options) => spawn(executable, [...args], options),
  ) {}

  status(): JsonObject {
    const entry = this.current
    return {
      state: !entry ? (this.active ? 'unavailable' : 'off')
        : entry.retiringAt !== null ? 'retiring' : entry.ready ? 'idle' : 'opening',
      pid: entry?.child.pid ?? null, starts: this.starts, failures: this.failures,
      last_failure: this.lastFailure,
      last_open_ms: this.openMs, last_retire_ms: this.retireMs,
    }
  }

  setActive(active: boolean): Promise<void> {
    this.active = active
    if (active) {
      if (!this.current && !this.retry) this.start()
      return Promise.resolve()
    }
    if (this.retry) clearTimeout(this.retry)
    this.retry = null
    this.backoffMs = 1_000
    const entry = this.current
    if (!entry) return Promise.resolve()
    if (entry.retiringAt === null) {
      entry.retiringAt = performance.now()
      // EOF retires even an attachment still starting. Never leave a wedged
      // optional read-only child behind across a stopped-source boundary.
      entry.retirement = setTimeout(() => this.terminate(entry), 2_000).unref()
      entry.child.stdin?.end()
    }
    return entry.closed
  }

  private terminate(entry: WalAttachment): void {
    const child = entry.child
    if (this.current === entry && child.pid && !child.killed && child.exitCode === null && child.signalCode === null) {
      child.kill('SIGKILL')
    }
  }

  private unavailable(stage: NonNullable<MissionWalLifetime['lastFailure']>): void {
    this.failures++
    this.lastFailure = stage
    if (!this.active) return
    // Back off only this optional process. Neither requests nor admission
    // depend on its existence or wait for a retry.
    this.retry = setTimeout(() => {
      this.retry = null
      if (this.active && !this.current) this.start()
    }, this.backoffMs).unref()
    this.backoffMs = Math.min(this.backoffMs * 2, 60_000)
  }

  private start(): void {
    const config = this.config
    const started = performance.now()
    this.starts++
    let child: ChildProcessWithoutNullStreams
    try {
      child = this.spawnWorker(config.pythonPath, [
        config.missionScriptPath, 'host-wal-lifetime',
        '--workspace-root', config.missionWorkspaceRoot,
        '--project-id', config.projectId, '--mission-id', config.missionId,
        '--parent-pid', String(process.pid), '--format', 'json',
      ], {
        cwd: config.repoRoot,
        env: { PATH: MISSION_BRIDGE_PATH, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1', ...nativeIndexEnvironment() },
        shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
      })
    } catch { this.unavailable('launch'); return }
    let resolve!: () => void
    const entry: WalAttachment = { child, ready: false, closed: new Promise(done => { resolve = done }),
      retiringAt: null, retirement: null }
    this.current = entry
    // A failed OS spawn can return a child object without a PID or pipes.
    child.on('error', () => { /* spawn failure is collected by close */ })
    child.stdout?.on('data', (chunk: Buffer) => {
      if (entry.ready || chunk.length !== 1 || chunk[0] !== 0x52) return this.terminate(entry)
      entry.ready = true
      this.openMs = performance.now() - started
      this.backoffMs = 1_000
    })
    child.stderr?.on('error', () => this.terminate(entry))
    child.stderr?.resume()
    child.stdin?.on('error', () => this.terminate(entry))
    child.stdout?.on('error', () => this.terminate(entry))
    child.once('close', (code, signal) => {
      if (entry.retirement) clearTimeout(entry.retirement)
      this.current = null
      if (entry.retiringAt !== null) this.retireMs = performance.now() - entry.retiringAt
      resolve()
      if (entry.retiringAt === null || code !== 0 || signal) {
        this.unavailable(!child.pid ? 'launch' : entry.retiringAt !== null ? 'retirement' : entry.ready ? 'lost' : 'opening')
      } else if (this.active) this.start() // A release raced an earlier retirement.
    })
  }
}

type WorkerResponse = Readonly<{ kind: 'response' }> |
  Readonly<{ kind: 'pack_ready'; release: (allowed: boolean) => void }> |
  Readonly<{ kind: 'terminal'; result: BridgeCommandResult }>

interface WorkerInvocation {
  ordinal: number
  responseSeen: boolean
  allowEarlyResponse: boolean
  deferPack: boolean
  cancelled: boolean
  response: (value: WorkerResponse) => void
  resolve: (result: BridgeCommandResult) => void
  reject: (error: Error) => void
  detach: () => void
  terminal: Promise<BridgeCommandResult>
  progress?: (value: CheckpointSourceProgress) => void
  lastProgress: CheckpointSourceProgress | null
}

/** One pristine preloader, with a fresh OS child for every invocation. No owner state is pooled. */
export class ForkedMissionBridgeWorker {
  private readonly child: ChildProcessWithoutNullStreams
  private readonly ready: Promise<void>
  private readonly closed: Promise<void>
  private readyResolve!: () => void
  private readyReject!: (error: Error) => void
  private closedResolve!: () => void
  private closedReject!: (error: Error) => void
  private readonly pending = new Map<string, WorkerInvocation>()
  private frame = Buffer.alloc(0)
  private readySeen = false
  private lastOrdinal = 0
  private closing = false
  private closeOperation: Promise<void> | null = null
  private failure: Error | null = null
  private stderr = ''
  private stderrTruncated = false

  constructor(
    config: MissionBridgeConfig,
    spawnWorker: BridgeWorkerSpawn = (executable, args, options) => spawn(executable, [...args], options),
  ) {
    this.ready = new Promise((resolve, reject) => { this.readyResolve = resolve; this.readyReject = reject })
    this.closed = new Promise((resolve, reject) => { this.closedResolve = resolve; this.closedReject = reject })
    // Startup failure can precede the first caller attaching its continuation.
    void this.ready.catch(() => undefined)
    void this.closed.catch(() => undefined)
    this.child = spawnWorker(config.pythonPath, [
      config.missionScriptPath, 'host-bridge-worker',
      '--workspace-root', config.missionWorkspaceRoot,
      '--project-id', config.projectId, '--mission-id', config.missionId,
      '--runtime-dir', config.runtimeDir, '--parent-pid', String(process.pid), '--format', 'json',
    ], {
      cwd: config.repoRoot,
      env: { PATH: MISSION_BRIDGE_PATH, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1', ...nativeIndexEnvironment(),
        ...discoveryEnvironment(config.projectId) },
      shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
    })
    this.child.stdout.on('data', (chunk: Buffer) => this.readFrames(chunk))
    this.child.stdout.on('error', () => this.fail('worker control output failed'))
    this.child.stdout.on('end', () => {
      if (this.frame.length !== 0 || !this.closing || this.pending.size !== 0) {
        this.fail('worker control output ended before its collected shutdown')
      }
    })
    this.child.stdin.on('error', () => this.fail('worker control input failed'))
    this.child.stderr.setEncoding('utf8')
    this.child.stderr.on('data', (chunk: string) => {
      const combined = `${this.stderr}${chunk}`
      this.stderrTruncated ||= combined.length > BRIDGE_DIAGNOSTIC_TAIL_CHARACTERS
      this.stderr = combined.slice(-BRIDGE_DIAGNOSTIC_TAIL_CHARACTERS)
    })
    this.child.on('error', () => this.fail('worker process could not start'))
    this.child.on('close', (code, signal) => {
      if (this.frame.length !== 0) this.failure ??= new Error('RH Mission worker ended with a partial control frame')
      if (!this.closing || !this.readySeen || this.pending.size !== 0 || code !== 0 || signal !== null) {
        this.failure ??= new MissionBridgeError('RH Mission worker ended unexpectedly', code, [], signal, {
          exitCode: code, terminationSignal: signal, stderrTail: this.stderr,
          stderrTruncated: this.stderrTruncated,
          responseError: 'worker_process_lifetime_unverified',
        })
      }
      if (this.failure !== null) {
        this.readyReject(this.failure)
        for (const invocation of this.pending.values()) {
          invocation.detach()
          invocation.reject(this.failure)
        }
        this.pending.clear()
        this.closedReject(this.failure)
      } else {
        this.closedResolve()
      }
    })
  }

  private fail(message: string): void {
    if (this.failure !== null) return
    this.failure = new Error(`RH Mission worker protocol failed: ${message}`)
    // EOF is the supervisor's stop-admissions, terminate-and-reap boundary.
    // Do not resolve a request while its owner child may still be using its files.
    this.child.stdin.end()
  }

  private send(frame: Record<string, unknown>): void {
    if (this.failure !== null) throw this.failure
    const encoded = `${JSON.stringify(frame)}\n`
    if (Buffer.byteLength(encoded, 'utf8') > BRIDGE_WORKER_FRAME_BYTES) {
      this.fail('outgoing frame exceeds its bound')
      throw this.failure
    }
    this.child.stdin.write(encoded, 'utf8', (error) => {
      if (error) this.fail('worker control write failed')
    })
  }

  private readFrames(chunk: Buffer): void {
    if (this.failure !== null) return
    let start = 0
    while (start < chunk.length) {
      const newline = chunk.indexOf(10, start)
      const end = newline === -1 ? chunk.length : newline
      if (this.frame.length + end - start + 1 > BRIDGE_WORKER_FRAME_BYTES) {
        this.fail('incoming frame exceeds its bound')
        return
      }
      this.frame = Buffer.concat([this.frame, chunk.subarray(start, end)])
      if (newline === -1) return
      const encoded = this.frame
      this.frame = Buffer.alloc(0)
      try {
        this.acceptFrame(JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(encoded)))
      } catch {
        this.fail('invalid control frame')
        return
      }
      if (this.failure !== null) return
      start = newline + 1
    }
  }

  private acceptFrame(value: unknown): void {
    if (!isRecord(value)) throw new Error('control frame is not an object')
    const keys = Object.keys(value).sort().join(',')
    if (value.type === 'ready' && keys === 'type' && !this.readySeen && this.pending.size === 0) {
      this.readySeen = true
      this.readyResolve()
      return
    }
    if (!this.readySeen || typeof value.id !== 'string') throw new Error('unbound control frame')
    const invocation = this.pending.get(value.id)
    if (invocation === undefined || value.ordinal !== invocation.ordinal) throw new Error('unknown or already completed invocation')
    if (value.type === 'pack_ready' && keys === 'id,ordinal,type' && invocation.deferPack && !invocation.responseSeen) {
      invocation.responseSeen = true
      if (invocation.cancelled || this.closing) return
      const id = value.id
      let released = false
      invocation.response({ kind: 'pack_ready', release: (allowed) => {
        if (released) throw new Error('File pack admission already decided')
        released = true
        // A queued decision can outlive a cancellation or even the child.
        // A later invocation with the same ID never inherits its authority.
        if (this.pending.get(id) !== invocation || invocation.cancelled || this.closing || this.failure !== null) return
        this.send({ type: 'pack_decision', id, ordinal: invocation.ordinal, allowed: allowed === true })
      } })
      return
    }
    if (value.type === 'progress' && keys === 'completed,id,ordinal,phase,total,type' &&
        invocation.allowEarlyResponse && invocation.responseSeen &&
        (value.phase === 'copy' || value.phase === 'readback') &&
        Number.isSafeInteger(value.completed) && Number(value.completed) >= 0 &&
        Number.isSafeInteger(value.total) && Number(value.total) >= Number(value.completed)) {
      const progress: CheckpointSourceProgress = {
        phase: value.phase, completed: Number(value.completed), total: Number(value.total),
      }
      const previous = invocation.lastProgress
      if (previous !== null && ((previous.phase === 'readback' && progress.phase === 'copy') ||
          (previous.phase === progress.phase &&
            (previous.total !== progress.total || previous.completed > progress.completed)))) {
        throw new Error('source finalizer progress regressed')
      }
      invocation.lastProgress = progress
      try { invocation.progress?.(progress) } catch { /* Optional progress does not own the checkpoint. */ }
      return
    }
    if (value.type === 'response' && keys === 'id,ordinal,type' && invocation.allowEarlyResponse && !invocation.responseSeen) {
      invocation.responseSeen = true
      invocation.response({ kind: 'response' })
      return
    }
    if (value.type !== 'complete' || keys !== 'code,id,ordinal,signal,stderr,stderrTruncated,stdout,type' ||
        value.stdout !== '' || typeof value.stderr !== 'string' ||
        Array.from(value.stderr).length > BRIDGE_DIAGNOSTIC_TAIL_CHARACTERS ||
        typeof value.stderrTruncated !== 'boolean' ||
        !(value.code === null || (Number.isInteger(value.code) && Number(value.code) >= 0 && Number(value.code) <= 255)) ||
        !(value.signal === null || (typeof value.signal === 'string' && Object.hasOwn(os.constants.signals, value.signal))) ||
        ((value.code === null) === (value.signal === null))) throw new Error('invalid child terminal')
    const result: BridgeCommandResult = {
      exitCode: value.code as number | null, terminationSignal: value.signal as NodeJS.Signals | null,
      stdout: '', stderr: value.stderr, stderrTruncated: value.stderrTruncated,
    }
    invocation.detach()
    this.pending.delete(value.id)
    invocation.response({ kind: 'terminal', result })
    invocation.resolve(result)
  }

  async start(
    requestPath: string,
    responsePath: string,
    options: BridgeCommandOptions,
    allowEarlyResponse = false,
    progress?: (value: CheckpointSourceProgress) => void,
    admit?: () => void,
    dispatch?: (identity: Readonly<{ id: string; ordinal: number; supervisorPid: number | null }>) => void,
    deferPack = false,
  ): Promise<Readonly<{ response: Promise<WorkerResponse>; terminal: Promise<BridgeCommandResult> }>> {
    if (deferPack && allowEarlyResponse) throw new Error('File pack admission cannot release an early response')
    if (this.closing) throw new Error('RH Mission worker is closing')
    await this.ready
    if (this.failure !== null) throw this.failure
    if (this.closing) throw new Error('RH Mission worker is closing')
    admit?.()
    if (options.forceSignal.aborted) throw new MissionBridgeCancelledError(options.forceSignal.reason)
    if (options.signal.aborted) throw new MissionBridgeCancelledError(options.signal.reason)
    const prefix = `mission-bridge-request.${process.pid}.`
    const basename = path.basename(requestPath)
    const id = basename.slice(prefix.length, -5)
    if (!basename.startsWith(prefix) || !MISSION_BRIDGE_RUNTIME_FILE.test(basename) ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(id) ||
        path.dirname(responsePath) !== path.dirname(requestPath) ||
        path.basename(responsePath) !== `mission-bridge-response.${process.pid}.${id}.json` ||
        this.pending.has(id)) throw new Error('RH Mission worker invocation paths are not exact')
    if (this.lastOrdinal === Number.MAX_SAFE_INTEGER) throw new Error('RH Mission worker ordinal is exhausted')
    const ordinal = ++this.lastOrdinal
    let resolveResponse!: (value: WorkerResponse) => void
    let rejectResponse!: (error: Error) => void
    const response = new Promise<WorkerResponse>((resolve, reject) => { resolveResponse = resolve; rejectResponse = reject })
    let resolveTerminal!: (result: BridgeCommandResult) => void
    let rejectTerminal!: (error: Error) => void
    const terminal = new Promise<BridgeCommandResult>((resolve, reject) => { resolveTerminal = resolve; rejectTerminal = reject })
    void response.catch(() => undefined)
    void terminal.catch(() => undefined)
    const signal = (name: 'SIGTERM' | 'SIGUSR2'): void => {
      const invocation = this.pending.get(id)
      if (invocation?.ordinal !== ordinal || this.failure !== null) return
      invocation.cancelled = true
      try { this.send({ type: 'signal', id, ordinal, signal: name }) } catch { /* close handles an uncertain transport */ }
    }
    const stop = (): void => signal('SIGTERM')
    const force = (): void => signal('SIGUSR2')
    const detach = (): void => {
      options.signal.removeEventListener('abort', stop)
      options.forceSignal.removeEventListener('abort', force)
    }
    // The caller may retain this exact dispatch identity. This is deliberately
    // before send: failed or uncertain control delivery cannot become proof
    // that no child was admitted by the supervisor.
    dispatch?.({ id, ordinal, supervisorPid: this.child.pid ?? null })
    this.pending.set(id, {
      ordinal, responseSeen: false, allowEarlyResponse, deferPack, cancelled: false, response: resolveResponse, resolve: resolveTerminal,
      reject: (error) => { rejectResponse(error); rejectTerminal(error) }, detach, terminal,
      ...(progress === undefined ? {} : { progress }), lastProgress: null,
    })
    options.signal.addEventListener('abort', stop, { once: true })
    options.forceSignal.addEventListener('abort', force, { once: true })
    try { this.send({ type: 'invoke', id, ordinal, requestPath, responsePath, ...(deferPack ? { deferPack: true } : {}) }) }
    catch { /* The registered invocation settles only after supervisor shutdown/reap. */ }
    if (options.forceSignal.aborted) force()
    else if (options.signal.aborted) stop()
    return { response, terminal }
  }

  async run(requestPath: string, responsePath: string, options: BridgeCommandOptions): Promise<BridgeCommandResult> {
    return (await this.start(requestPath, responsePath, options)).terminal
  }

  close(): Promise<void> {
    return this.closeWorker()
  }

  async stopOutstanding(): Promise<void> {
    const active = [...this.pending.entries()]
    for (const [id, invocation] of active) {
      if (this.failure !== null) break
      invocation.cancelled = true
      try { this.send({ type: 'signal', id, ordinal: invocation.ordinal, signal: 'SIGUSR2' }) }
      catch { /* Actual supervisor close/reap owns an uncertain signal outcome. */ }
    }
    await Promise.allSettled(active.map(([, invocation]) => invocation.terminal))
  }

  private closeWorker(): Promise<void> {
    if (this.closeOperation !== null) return this.closeOperation
    this.closing = true
    this.closeOperation = (async () => {
      try {
        await this.ready
        if (this.failure === null) this.send({ type: 'close' })
      } catch {
        // Failure is reported by closed, only after the process has reaped its children.
      } finally {
        this.child.stdin.end()
      }
      await this.closed
    })()
    return this.closeOperation
  }
}

function processDiagnostic(
  result: BridgeCommandResult,
  responseError: string | null = null,
): BridgeProcessDiagnostic {
  return {
    exitCode: result.exitCode,
    terminationSignal: result.terminationSignal,
    stderrTail: result.stderr,
    stderrTruncated: result.stderrTruncated,
    responseError,
  }
}

function assertClosedToolResult(
  value: unknown,
  result: BridgeCommandResult,
): asserts value is JsonObject {
  if (!isRecord(value)) {
    throw new MissionBridgeError(
      'RH Mission bridge emitted no JSON result object',
      result.exitCode,
      [],
      result.terminationSignal,
      processDiagnostic(result, 'invalid_owner_envelope'),
    )
  }
  const expectedKeys = ['data', 'errors', 'schema_version', 'status', 'summary', 'tool_id', 'verb', 'warnings']
  const actualKeys = Object.keys(value).filter((key) =>
    key !== 'owner_stage_timings' && key !== 'owner_native_work' && key !== 'owner_failure_diagnostic').sort()
  if (
    actualKeys.length !== expectedKeys.length ||
    actualKeys.some((key, index) => key !== expectedKeys[index]) ||
    value.schema_version !== TOOL_RESULT_SCHEMA_VERSION ||
    value.tool_id !== TOOL_ID ||
    value.verb !== 'host-bridge' ||
    !['ok', 'error'].includes(String(value.status)) ||
    typeof value.summary !== 'string' ||
    !isRecord(value.data) ||
    !Array.isArray(value.warnings) ||
    !Array.isArray(value.errors) ||
    (value.status === 'ok' && value.errors.length !== 0)
  ) {
    throw new MissionBridgeError(
      'RH Mission bridge emitted the wrong closed result envelope',
      result.exitCode,
      [],
      result.terminationSignal,
      processDiagnostic(result, 'invalid_owner_envelope'),
    )
  }
}

function invalidWarningEnvelope(result: BridgeCommandResult): MissionBridgeError {
  return new MissionBridgeError(
    'RH Mission bridge emitted the wrong closed result envelope',
    result.exitCode,
    [],
    result.terminationSignal,
    processDiagnostic(result, 'invalid_owner_envelope'),
  )
}

function checkpointSourceFailureWarning(
  value: JsonObject,
  result: BridgeCommandResult,
  action: string,
  payload: JsonObject,
): CheckpointSourceFailureWarning | null {
  const warnings = value.warnings as unknown[]
  if (warnings.length === 0) return null
  const request = isRecord(payload.request) ? payload.request : null
  const binding = isRecord(payload.binding) ? payload.binding : null
  const data = value.data
  const checkpoint = isRecord(data) && isRecord(data.result) ? data.result : null
  const warning = warnings.length === 1 && isRecord(warnings[0]) ? warnings[0] : null
  const warningCode = warning?.code
  const reasonCode = warning?.reason_code
  const capacitySkip = reasonCode === 'checkpoint_source_insufficient_capacity'
  const capacityKeys = ['capacity_available_bytes', 'capacity_required_bytes', 'capacity_reserve_bytes']
  const expectedKeys = [
    ...(capacitySkip ? capacityKeys : []), 'code', 'database_bytes', 'handoff_elapsed_ms', 'reason_code',
  ]
  const actualKeys = warning === null ? [] : Object.keys(warning).sort()
  const writerPreserved = warningCode === 'checkpoint_source_snapshot_skipped_writer_preserved'
  const preservedWriterReasons = new Set([
    'checkpoint_source_busy',
    'checkpoint_source_measurement_unavailable',
    'checkpoint_source_insufficient_capacity',
    'checkpoint_source_writer_release_failed',
  ])
  const teardownReasons = new Set([
    'checkpoint_source_published',
    'checkpoint_source_capture_failed',
    ...preservedWriterReasons,
  ])
  const warningCodeValid =
    warningCode === 'checkpoint_source_capture_failed_writer_reacquired' ||
    warningCode === 'checkpoint_source_operation_teardown_failed_writer_revalidated' ||
    writerPreserved
  const reasonCodeValid =
    (writerPreserved && preservedWriterReasons.has(String(reasonCode))) ||
    (warningCode === 'checkpoint_source_capture_failed_writer_reacquired' &&
      reasonCode === 'checkpoint_source_capture_failed') ||
    (warningCode === 'checkpoint_source_operation_teardown_failed_writer_revalidated' &&
      teardownReasons.has(String(reasonCode)))
  const nullableMeasurement =
    writerPreserved ||
    (warningCode === 'checkpoint_source_operation_teardown_failed_writer_revalidated' &&
      preservedWriterReasons.has(String(reasonCode)))
  const databaseMeasurementValid =
    (nullableMeasurement && warning?.database_bytes === null) ||
    (Number.isSafeInteger(warning?.database_bytes) && Number(warning?.database_bytes) > 0)
  const capacityMeasurementValid = !capacitySkip || (
    capacityKeys.every(key => Number.isSafeInteger(warning?.[key]) && Number(warning?.[key]) >= 0) &&
    Number.isSafeInteger(warning?.database_bytes) && Number(warning?.database_bytes) > 0 &&
    warning?.capacity_reserve_bytes === 2 * 1024 ** 3 &&
    warning?.capacity_required_bytes === Number(warning?.database_bytes) + Number(warning?.capacity_reserve_bytes) &&
    Number(warning?.capacity_available_bytes) < Number(warning?.capacity_required_bytes)
  )
  if (
    action !== 'execute_semantic_operation' ||
    request === null ||
    Object.keys(request).sort().join(',') !== 'input,operation,schema_version' ||
    request.schema_version !== 'mathematical_research.mission_semantic_request.v1' ||
    request.operation !== 'checkpoint' ||
    !isRecord(request.input) ||
    Object.keys(request.input).length !== 0 ||
    binding === null ||
    Object.keys(binding).sort().join(',') !== 'executiveEpochId,rootThreadId' ||
    typeof binding.rootThreadId !== 'string' ||
    binding.rootThreadId.length === 0 ||
    typeof binding.executiveEpochId !== 'string' ||
    binding.executiveEpochId.length === 0 ||
    value.status !== 'ok' ||
    !isRecord(data) ||
    Object.keys(data).sort().join(',') !== 'error,operation,result,schema_version,status' ||
    data.schema_version !== 'mathematical_research.mission_semantic_result.v1' ||
    data.operation !== 'checkpoint' ||
    data.status !== 'completed' ||
    data.error !== null ||
    checkpoint === null ||
    Object.keys(checkpoint).sort().join(',') !== 'checkpoint_id,executive_epoch_id,state' ||
    typeof checkpoint.checkpoint_id !== 'string' ||
    checkpoint.checkpoint_id.length === 0 ||
    checkpoint.executive_epoch_id !== binding.executiveEpochId ||
    checkpoint.state !== 'checkpointed' ||
    warning === null ||
    actualKeys.length !== expectedKeys.length ||
    actualKeys.some((key, index) => key !== expectedKeys[index]) ||
    !warningCodeValid ||
    typeof reasonCode !== 'string' ||
    !reasonCodeValid ||
    !databaseMeasurementValid ||
    !capacityMeasurementValid ||
    !Number.isSafeInteger(warning.handoff_elapsed_ms) ||
    (warning.handoff_elapsed_ms as number) < 0
  ) {
    throw invalidWarningEnvelope(result)
  }
  return {
    code: warningCode as CheckpointSourceFailureWarning['code'],
    reason_code: reasonCode as string,
    database_bytes: warning.database_bytes as number | null,
    handoff_elapsed_ms: warning.handoff_elapsed_ms as number,
    ...(capacitySkip ? {
      capacity_required_bytes: warning.capacity_required_bytes as number,
      capacity_available_bytes: warning.capacity_available_bytes as number,
      capacity_reserve_bytes: warning.capacity_reserve_bytes as number,
    } : {}),
  }
}

function checkpointCommittedSourceHandoffFailure(
  value: JsonObject,
  result: BridgeCommandResult,
  action: string,
  payload: JsonObject,
): Readonly<{
  checkpoint: JsonObject
  continuationSafety: 'safe' | 'unsafe' | 'unverified'
  sourcePublicationState: 'unknown' | 'published'
  sourceHandoffFailureCode: string
}> | null {
  const data = value.data
  const errors = value.errors as unknown[]
  const error = errors.length === 1 && isRecord(errors[0]) ? errors[0] : null
  const claimsCommittedCheckpoint = (
    isRecord(data) && data.checkpoint_completed === true
  ) || error?.code === 'checkpoint_committed_source_handoff_failed'
  if (!claimsCommittedCheckpoint) return null

  const request = isRecord(payload.request) ? payload.request : null
  const binding = isRecord(payload.binding) ? payload.binding : null
  const checkpoint = isRecord(data) && isRecord(data.checkpoint) ? data.checkpoint : null
  const dataKeys = isRecord(data) ? Object.keys(data).sort().join(',') : ''
  const errorKeys = error === null ? '' : Object.keys(error).sort().join(',')
  const publicationState = isRecord(data) ? data.source_publication_state : null
  const continuationSafety = isRecord(data) ? data.continuation_safety : null
  if (
    action !== 'execute_semantic_operation' ||
    value.status !== 'error' ||
    (value.warnings as unknown[]).length !== 0 ||
    request === null ||
    Object.keys(request).sort().join(',') !== 'input,operation,schema_version' ||
    request.schema_version !== 'mathematical_research.mission_semantic_request.v1' ||
    request.operation !== 'checkpoint' ||
    !isRecord(request.input) ||
    Object.keys(request.input).length !== 0 ||
    binding === null ||
    Object.keys(binding).sort().join(',') !== 'executiveEpochId,rootThreadId' ||
    typeof binding.rootThreadId !== 'string' ||
    binding.rootThreadId.length === 0 ||
    typeof binding.executiveEpochId !== 'string' ||
    binding.executiveEpochId.length === 0 ||
    dataKeys !== 'canonical_effect,checkpoint,checkpoint_completed,continuation_safety,mathematical_effect,source_handoff_failure_code,source_publication_state' ||
    !isRecord(data) ||
    data.canonical_effect !== 'none' ||
    data.mathematical_effect !== 'none' ||
    data.checkpoint_completed !== true ||
    !['unknown', 'published'].includes(String(publicationState)) ||
    !['safe', 'unsafe', 'unverified'].includes(String(continuationSafety)) ||
    typeof data.source_handoff_failure_code !== 'string' ||
    !/^[a-z][a-z0-9_]{0,127}$/.test(data.source_handoff_failure_code) ||
    checkpoint === null ||
    Object.keys(checkpoint).sort().join(',') !== 'checkpoint_id,executive_epoch_id,state' ||
    typeof checkpoint.checkpoint_id !== 'string' ||
    checkpoint.checkpoint_id.length === 0 ||
    checkpoint.executive_epoch_id !== binding.executiveEpochId ||
    checkpoint.state !== 'checkpointed' ||
    error === null ||
    errorKeys !== 'checkpoint_completed,checkpoint_id,checkpoint_state,code,continuation_safety,executive_epoch_id,message,reason_code,source_publication_state' ||
    error.code !== 'checkpoint_committed_source_handoff_failed' ||
    typeof error.message !== 'string' ||
    error.message.length === 0 ||
    error.reason_code !== data.source_handoff_failure_code ||
    error.checkpoint_completed !== true ||
    error.checkpoint_id !== checkpoint.checkpoint_id ||
    error.executive_epoch_id !== checkpoint.executive_epoch_id ||
    error.checkpoint_state !== checkpoint.state ||
    error.source_publication_state !== publicationState ||
    error.continuation_safety !== continuationSafety
  ) {
    throw invalidWarningEnvelope(result)
  }
  return {
    checkpoint,
    continuationSafety: continuationSafety as 'safe' | 'unsafe' | 'unverified',
    sourcePublicationState: publicationState as 'unknown' | 'published',
    sourceHandoffFailureCode: data.source_handoff_failure_code as string,
  }
}

export class PythonMissionBridge implements ParticipantMissionOwnerBridge {
  private readonly config: MissionBridgeConfig
  private readonly wal: MissionWalLifetime | null
  private worker: ForkedMissionBridgeWorker | null = null
  private closing = false
  private closeOperation: Promise<void> | null = null
  private staleFileReconciliation: Promise<void> | null = null
  private nonSourceBackgroundFailure: Error | null = null
  private readonly recoverySourceFailures = new Map<string, Error>()
  private readonly bridgeInstanceId = randomUUID()
  private readonly organizationInvocations = new Map<string, OrganizationInvocationRecord>()
  private get backgroundFailure(): Error | null {
    return this.nonSourceBackgroundFailure ?? this.recoverySourceFailures.values().next().value ?? null
  }
  private readonly finalizerNotifications = new Set<Promise<void>>()
  private readonly activeInvocations = new Set<Readonly<{
    cancelController: AbortController
    forceController: AbortController
    pending: Promise<unknown>
    semantic: Promise<unknown>
    acquired: () => boolean
  }>>()

  constructor(
    config: MissionBridgeConfig | MissionHostConfig,
    private readonly run: BridgeCommandRunner | undefined = undefined,
    private readonly writeRequest: BridgeRequestWriter = defaultRequestWriter,
  ) {
    this.config = {
      repoRoot: config.repoRoot,
      releaseSha: config.releaseSha,
      missionWorkspaceRoot: config.missionWorkspaceRoot,
      runtimeDir: config.runtimeDir,
      codexHome: config.codexHome,
      pythonPath: config.pythonPath,
      codexCliPath: config.codexCliPath,
      missionScriptPath: config.missionScriptPath,
      projectId: config.projectId,
      missionId: config.missionId,
      pollIntervalMs: config.pollIntervalMs,
      permissionProfileId: config.permissionProfileId,
      trustedMcpServerIds: config.trustedMcpServerIds,
      trustedAppIds: config.trustedAppIds,
    }
    this.wal = run === undefined && process.platform === 'linux' ? new MissionWalLifetime(this.config) : null
  }

  setWalLifetime(active: boolean): Promise<void> {
    return this.wal?.setActive(active && !this.closing) ?? Promise.resolve()
  }

  walLifetimeStatus(): JsonObject {
    return this.wal?.status() ?? { state: 'off' }
  }

  async cancelOutstanding(reason: unknown = 'operator_stop'): Promise<void> {
    const active = [...this.activeInvocations]
    for (const invocation of active) {
      if (reason === 'explicit_force_stop') {
        invocation.forceController.abort(reason)
      } else if (!invocation.acquired()) {
        invocation.cancelController.abort(reason)
      }
    }
    await Promise.allSettled(active.map((invocation) =>
      reason === 'explicit_force_stop' ? invocation.pending : invocation.semantic))
  }

  assertHealthy(): void {
    if (this.backgroundFailure !== null) throw this.backgroundFailure
  }

  close(): Promise<void> {
    if (this.closeOperation !== null) return this.closeOperation
    this.closing = true
    this.closeOperation = (async () => {
      const detached = this.setWalLifetime(false)
      // Keep the supervisor available for exact fence/readback if a stopping
      // finalizer reports a fatal owner outcome. Close it only after observers.
      let closeFailure: unknown
      try { await this.worker?.stopOutstanding() } catch (error) { closeFailure = error }
      await Promise.allSettled([...this.activeInvocations].map(({ pending }) => pending))
      await Promise.allSettled([...this.finalizerNotifications])
      try { await this.worker?.close() } catch (error) { closeFailure ??= error }
      await detached
      if (this.backgroundFailure !== null) throw this.backgroundFailure
      if (closeFailure !== undefined) throw closeFailure
    })()
    return this.closeOperation
  }

  private prepareRuntimeAndStaleFileReconciliation(mayStart: boolean): Promise<void> {
    if (this.staleFileReconciliation === null && mayStart) {
      // Assign synchronously before the first await so concurrent invocations
      // cannot create live request files ahead of this one-time stale scan.
      this.staleFileReconciliation = (async () => {
        await fs.promises.mkdir(this.config.runtimeDir, { recursive: true, mode: 0o700 })
        await this.reconcileStaleBridgeFilesOnce()
      })()
    }
    return this.staleFileReconciliation ?? Promise.resolve()
  }

  private async reconcileStaleBridgeFilesOnce(): Promise<void> {
    for (const entry of await fs.promises.readdir(this.config.runtimeDir, { withFileTypes: true })) {
      if (
        !entry.isFile() ||
        entry.isSymbolicLink() ||
        !MISSION_BRIDGE_RUNTIME_FILE.test(entry.name)
      ) {
        continue
      }
      const filePath = path.join(this.config.runtimeDir, entry.name)
      let stat: fs.Stats
      try {
        stat = await fs.promises.lstat(filePath)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
          continue
        }
        throw error
      }
      if (!stat.isFile() || stat.isSymbolicLink()) {
        continue
      }
      try {
        await fs.promises.unlink(filePath)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
          throw error
        }
      }
    }
  }

  private invoke(
    action: string,
    payload: JsonObject,
    callerSignal?: AbortSignal,
    warningObserver?: CheckpointSourceFailureWarningObserver,
    timingObserver?: OwnerOperationTimingObserver,
    failureObserver?: OwnerFailureDiagnosticObserver,
    sourceObserver?: CheckpointSourceObserver,
    recoveryObserver?: RecoverySourceObserver,
    admitPack?: ParticipantPackAdmission,
  ): Promise<JsonObject> {
    const recoveryAction = recoveryReadAction(action)
    if (this.closing && !recoveryAction) return Promise.reject(new Error('RH Mission bridge is closed'))
    if (this.backgroundFailure !== null && !recoveryAction) return Promise.reject(this.backgroundFailure)
    if (callerSignal?.aborted) {
      return Promise.reject(new MissionBridgeCancelledError(callerSignal.reason))
    }
    const runtimeReady = this.prepareRuntimeAndStaleFileReconciliation(
      this.activeInvocations.size === 0,
    )
    const cancelController = new AbortController()
    const forceController = new AbortController()
    const relayAbort = (): void => {
      if (callerSignal?.reason === 'explicit_force_stop') {
        forceController.abort(callerSignal.reason)
      } else {
        cancelController.abort(callerSignal?.reason)
      }
    }
    if (callerSignal?.aborted) {
      relayAbort()
    } else {
      callerSignal?.addEventListener('abort', relayAbort, { once: true })
    }
    let invocation: Readonly<{
      cancelController: AbortController
      forceController: AbortController
      pending: Promise<unknown>
      semantic: Promise<unknown>
      acquired: () => boolean
    }>
    let retained: Promise<unknown> = Promise.resolve()
    let acquired = false
    let notification: (() => Promise<void>) | null = null
    const semantic = this.invokeOnce(
      action,
      payload,
      cancelController.signal,
      forceController.signal,
      warningObserver,
      runtimeReady,
      timingObserver,
      failureObserver,
      sourceObserver,
      (lifetime) => { retained = lifetime },
      () => { acquired = true },
      (notify) => { notification = notify },
      recoveryObserver,
      admitPack,
    )
    const pending = semantic.then(() => undefined, () => undefined).then(() => retained).finally(() => {
      callerSignal?.removeEventListener('abort', relayAbort)
      this.activeInvocations.delete(invocation)
    })
    // Remove the reaped child before a fatal observer can invoke containment:
    // containment's cancellation must never await the callback that called it.
    const notify = pending.then(async () => { if (notification !== null) await notification() })
      .catch((error: unknown) => {
        this.nonSourceBackgroundFailure ??= error instanceof Error ? error : new Error('checkpoint finalizer observation failed')
      })
    this.finalizerNotifications.add(notify)
    void notify.finally(() => this.finalizerNotifications.delete(notify))
    invocation = { cancelController, forceController, pending, semantic, acquired: () => acquired }
    this.activeInvocations.add(invocation)
    return semantic
  }

  private async invokeOnce(
    action: string,
    payload: JsonObject,
    signal: AbortSignal,
    forceSignal: AbortSignal,
    warningObserver?: CheckpointSourceFailureWarningObserver,
    runtimeReady: Promise<void> = Promise.resolve(),
    timingObserver?: OwnerOperationTimingObserver,
    failureObserver?: OwnerFailureDiagnosticObserver,
    sourceObserver?: CheckpointSourceObserver,
    retainUntil: (lifetime: Promise<unknown>) => void = () => undefined,
    markAcquired: () => void = () => undefined,
    notifyAfterLifetime: (notify: () => Promise<void>) => void = () => undefined,
    recoveryObserver?: RecoverySourceObserver,
    admitPack?: ParticipantPackAdmission,
  ): Promise<JsonObject> {
    let preserveCheckpointOutcome = false
    let durableResponseBeforeExit = false
    let childTerminal: Promise<BridgeCommandResult> | null = null
    let earlyCheckpoint: JsonObject | null = null
    let earlyRecovery: JsonObject | null = null
    const recoveryAction = recoveryReadAction(action)
    const sourceRequest = action === 'prepare_recovery_source' && isRecord(payload.request) ? payload.request : null
    const updatePreemption = sourceRequest ? recoveryObserver?.updatePreemption : undefined
    const copyStop = updatePreemption ? new AbortController() : undefined
    const stopCopy = () => copyStop?.abort()
    const checkpointInvocation = exactCheckpointInvocation(action, payload)
    const organizationInvocation = action === 'execute_organization_operation' && isRecord(payload.request)
      ? this.organizationInvocations.get(String(payload.request.operation_id)) : undefined
    const participantCommand = PARTICIPANT_COMMANDS.has(action)
    const request = {
      schema_version: BRIDGE_REQUEST_SCHEMA_VERSION,
      action,
      binding: {
        project_id: this.config.projectId,
        mission_id: this.config.missionId,
      },
      payload,
      ...(timingObserver ? { include_owner_stage_timings: true } : {}),
      ...(failureObserver || participantCommand ? { include_owner_failure_diagnostic: true } : {}),
    }
    const encoded = `${JSON.stringify(request)}\n`
    await runtimeReady
    if (this.closing && !recoveryAction) {
      throw new Error('RH Mission bridge closed before owner dispatch')
    }
    if (this.backgroundFailure !== null && !recoveryAction) throw this.backgroundFailure
    if (forceSignal.aborted) {
      throw new MissionBridgeCancelledError(forceSignal.reason)
    }
    if (signal.aborted) {
      throw new MissionBridgeCancelledError(signal.reason)
    }
    const invocationId = `${process.pid}.${randomUUID()}`
    const requestPath = path.join(
      this.config.runtimeDir,
      `mission-bridge-request.${invocationId}.json`,
    )
    const responsePath = path.join(this.config.runtimeDir, `mission-bridge-response.${invocationId}.json`)
    try {
      await this.writeRequest(requestPath, encoded)
      if (this.closing && !recoveryAction) {
        throw new Error('RH Mission bridge closed before owner dispatch')
      }
      if (this.backgroundFailure !== null && !recoveryAction) throw this.backgroundFailure
      if (forceSignal.aborted) {
        throw new MissionBridgeCancelledError(forceSignal.reason)
      }
      if (signal.aborted) {
        throw new MissionBridgeCancelledError(signal.reason)
      }
      const args = [
        this.config.missionScriptPath,
        'host-bridge',
        '--workspace-root',
        this.config.missionWorkspaceRoot,
        '--project-id',
        this.config.projectId,
        '--mission-id',
        this.config.missionId,
        '--request',
        requestPath,
        '--response',
        responsePath,
        '--format',
        'json',
      ] as const
      // Once an exact checkpoint owner call starts, ordinary cancellation must
      // wait for its exact owner disposition. SIGTERM could otherwise land
      // after the durable checkpoint (or writer release) but before successor
      // ownership and the closed result are emitted. Explicit force-stop remains wired.
      const commandSignal = checkpointInvocation === null && sourceRequest === null
        ? signal
        : copyStop?.signal ?? new AbortController().signal
      let result: BridgeCommandResult
      try {
        const commandOptions: BridgeCommandOptions = {
          cwd: this.config.repoRoot,
          encoding: 'utf8',
          env: {
            PATH: MISSION_BRIDGE_PATH,
            PYTHONUTF8: '1',
            PYTHONDONTWRITEBYTECODE: '1',
            ...nativeIndexEnvironment(),
            ...discoveryEnvironment(this.config.projectId),
          },
          shell: false,
          windowsHide: true,
          signal: commandSignal,
          forceSignal,
        }
        if (this.run !== undefined) {
          // Keep the existing injected one-shot seam; production always uses the
          // pristine fork supervisor rather than a mutable interpreter pool.
          if (organizationInvocation !== undefined) {
            organizationInvocation.dispatch = { transport: 'command_runner', invocation_id: invocationId }
          }
          const run = this.run
          const dispatch = () => run(this.config.pythonPath, args, commandOptions)
          // The injected one-shot runner cannot suspend a fork. Serialize
          // the entire invocation rather than starting an ungated pack.
          result = await (admitPack ? admitPack(dispatch, commandSignal) : dispatch())
        } else {
          this.worker ??= new ForkedMissionBridgeWorker(this.config)
          const child = await this.worker.start(requestPath, responsePath, commandOptions,
            checkpointInvocation !== null || sourceRequest !== null,
            (progress) => {
              const observation = sourceRequest === null ? sourceObserver?.progress?.(progress) : recoveryObserver?.progress?.(progress)
              if (observation && typeof (observation as Promise<unknown>).then === 'function') {
                void Promise.resolve(observation).catch(() => undefined)
              }
            }, () => {
              if (!recoveryAction && this.closing) throw new Error('RH Mission bridge closed before owner dispatch')
              if (!recoveryAction && this.backgroundFailure !== null) throw this.backgroundFailure
            }, (identity) => {
              if (organizationInvocation !== undefined) {
                organizationInvocation.dispatch = {
                  transport: 'forked_worker', invocation_id: invocationId,
                  worker_invocation_id: identity.id, ordinal: identity.ordinal,
                  supervisor_pid: identity.supervisorPid,
                }
              }
            }, admitPack !== undefined)
          childTerminal = child.terminal
          retainUntil(child.terminal.then(() => undefined, () => undefined))
          const response = await child.response
          if (response.kind === 'terminal') result = response.result
          else if (response.kind === 'pack_ready') {
            // Never admit a continuation of a different child. Reaping the
            // original invocation cancels an unsatisfied queue entry, including
            // during supervisor shutdown. A declined callback still drains it.
            let granted = false
            const waiting = new AbortController()
            const withdraw = () => { if (!granted) waiting.abort(new Error('File pack owner stopped before admission')) }
            void child.terminal.then(withdraw, withdraw)
            try {
              if (!admitPack) throw new Error('Unexpected file pack owner admission request')
              result = await admitPack(() => {
                waiting.signal.throwIfAborted()
                if (this.closing) throw new Error('RH Mission bridge closed before file pack admission')
                if (this.backgroundFailure !== null) throw this.backgroundFailure
                granted = true
                response.release(true)
                return child.terminal
              }, waiting.signal)
            } finally {
              if (!granted) response.release(false)
            }
          }
          else {
            durableResponseBeforeExit = true
            markAcquired()
            // No synthetic exit0: the semantic owner response is independently
            // verified while the exact source child remains alive and tracked.
            result = { exitCode: null, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false }
          }
        }
      } catch (error) {
        if (forceSignal.aborted) {
          if (checkpointInvocation !== null) preserveCheckpointOutcome = true
          throw new MissionBridgeCancelledError(forceSignal.reason)
        }
        if (checkpointInvocation !== null) {
          preserveCheckpointOutcome = true
          const responseError =
            error instanceof Error && 'code' in error
              ? String((error as NodeJS.ErrnoException).code)
              : error instanceof Error
                ? error.name
                : 'unknown_runner_error'
          throw new CheckpointDispositionUnverifiedBridgeError(
            'RH Mission checkpoint runner ended without a verifiable owner disposition',
            null,
            [],
            null,
            {
              exitCode: null,
              terminationSignal: null,
              stderrTail: '',
              stderrTruncated: false,
              responseError,
            },
            checkpointInvocation.rootThreadId,
            checkpointInvocation.executiveEpochId,
          )
        }
        if (signal.aborted) {
          throw new MissionBridgeCancelledError(signal.reason)
        }
        throw error
      }
      // The production result is accepted only from the supervisor's exact
      // collected child terminal. A runner rejection, closed supervisor or
      // absent active entry does not establish this disposition.
      if (organizationInvocation !== undefined &&
          ((Number.isInteger(result.exitCode) && Number(result.exitCode) >= 0 && Number(result.exitCode) <= 255 && result.terminationSignal === null) ||
           (result.exitCode === null && typeof result.terminationSignal === 'string' && Object.hasOwn(os.constants.signals, result.terminationSignal)))) {
        organizationInvocation.terminal = {
          exit_code: result.exitCode, termination_signal: result.terminationSignal,
        }
      }
      const unverifiedCheckpointDisposition = (
        message: string,
        responseError: string,
        ownerErrors: readonly unknown[] = [],
      ): CheckpointDispositionUnverifiedBridgeError => {
        if (checkpointInvocation === null) {
          throw new Error('checkpoint disposition error requires an exact checkpoint invocation')
        }
        preserveCheckpointOutcome = true
        return new CheckpointDispositionUnverifiedBridgeError(
          message,
          result.exitCode,
          ownerErrors,
          result.terminationSignal,
          processDiagnostic(result, responseError),
          checkpointInvocation.rootThreadId,
          checkpointInvocation.executiveEpochId,
        )
      }
      let parsed: unknown
      let ownerFailure: OwnerFailureDiagnostic | null = null
      let warning: CheckpointSourceFailureWarning | null
      let committedCheckpoint: ReturnType<typeof checkpointCommittedSourceHandoffFailure>
      let completedCheckpoint: JsonObject | null
      let rejectedCheckpoint: JsonObject | null
      try {
        parsed = JSON.parse(await fs.promises.readFile(responsePath, 'utf8'))
        assertClosedToolResult(parsed, result)
        // Optional diagnostics never weaken the scientific envelope and never
        // replace its result. Invalid/unavailable timing metadata is omitted.
        if (timingObserver && Object.hasOwn(parsed, 'owner_stage_timings')) {
          try {
            const timings = validatedOwnerStageTimings(parsed.owner_stage_timings)
            if (timings !== null) timingObserver(timings, validatedOwnerNativeWork(parsed.owner_native_work))
          }
          catch { /* Diagnostic delivery does not own scientific success. */ }
        }
        if ((participantCommand || failureObserver) && parsed.status === 'error' && Object.hasOwn(parsed, 'owner_failure_diagnostic')) {
          try {
            ownerFailure = validatedOwnerFailureDiagnostic(parsed.owner_failure_diagnostic)
            if (ownerFailure !== null && failureObserver) {
              const observation = failureObserver(structuredClone(ownerFailure))
              if (observation && typeof (observation as Promise<unknown>).then === 'function') {
                void Promise.resolve(observation).catch(() => undefined)
              }
            }
          } catch { /* Private observation cannot replace the original public rejection. */ }
        }
        warning = checkpointSourceFailureWarning(parsed, result, action, payload)
        committedCheckpoint = checkpointCommittedSourceHandoffFailure(
          parsed,
          result,
          action,
          payload,
        )
        completedCheckpoint = completedCheckpointResult(parsed, result, action, payload, durableResponseBeforeExit)
        if (durableResponseBeforeExit) {
          if (sourceRequest !== null) {
            if (parsed.status !== 'ok') throw new Error('Recovery source acquisition was rejected')
            earlyRecovery = recoverySourceResult(parsed.data, sourceRequest, true)
            // The native owner installs its cooperative signal handler before reporting
            // this milestone. Ordinary caller cancellation never interrupts acquisition.
            if (updatePreemption?.aborted) stopCopy()
            else updatePreemption?.addEventListener('abort', stopCopy, { once: true })
          } else {
            if (completedCheckpoint === null) throw new Error('early response did not prove the exact completed checkpoint')
            earlyCheckpoint = completedCheckpoint
          }
        }
        rejectedCheckpoint = rejectedCheckpointResult(parsed, result, action, payload)
      } catch (error) {
        if (forceSignal.aborted) {
          if (checkpointInvocation !== null) preserveCheckpointOutcome = true
          throw new MissionBridgeCancelledError(forceSignal.reason)
        }
        if (checkpointInvocation !== null) {
          const responseError =
            error instanceof MissionBridgeError
              ? error.processDiagnostic.responseError ?? error.name
              : error instanceof Error && 'code' in error
                ? String((error as NodeJS.ErrnoException).code)
                : error instanceof Error
                  ? error.name
                  : 'unknown_response_error'
          throw unverifiedCheckpointDisposition(
            'RH Mission checkpoint process settled without a verifiable owner disposition',
            responseError,
          )
        }
        if (signal.aborted) {
          throw new MissionBridgeCancelledError(signal.reason)
        }
        if (error instanceof MissionBridgeError) throw error
        throw new MissionBridgeError(
          'RH Mission bridge response file was not one JSON object',
          result.exitCode,
          [],
          result.terminationSignal,
          processDiagnostic(
            result,
            error instanceof Error && 'code' in error
              ? String((error as NodeJS.ErrnoException).code)
              : error instanceof Error
                ? error.name
                : 'unknown_response_error',
          ),
        )
      }
      if (committedCheckpoint !== null) {
        preserveCheckpointOutcome = true
        throw new CheckpointCommittedSourceHandoffBridgeError(
          result.exitCode,
          parsed.errors as readonly unknown[],
          result.terminationSignal,
          processDiagnostic(result),
          committedCheckpoint.checkpoint,
          committedCheckpoint.continuationSafety,
          committedCheckpoint.sourcePublicationState,
          committedCheckpoint.sourceHandoffFailureCode,
        )
      }
      if (completedCheckpoint !== null || earlyRecovery !== null) {
        preserveCheckpointOutcome = true
      } else if (forceSignal.aborted) {
        if (checkpointInvocation !== null) preserveCheckpointOutcome = true
        throw new MissionBridgeCancelledError(forceSignal.reason)
      } else if (
        checkpointInvocation !== null &&
        rejectedCheckpoint === null
      ) {
        throw unverifiedCheckpointDisposition(
          'RH Mission checkpoint process settled without the exact completed or precommit owner disposition',
          'checkpoint_disposition_unverified',
          parsed.errors as readonly unknown[],
        )
      } else if (signal.aborted) {
        if (checkpointInvocation !== null) preserveCheckpointOutcome = true
        throw new MissionBridgeCancelledError(signal.reason)
      } else if (rejectedCheckpoint !== null) {
        // This is the one exact owner-proven precommit result; it may remain a
        // normal model-facing rejection/unavailability when not cancelled.
      }
      if ((!durableResponseBeforeExit && result.exitCode !== 0) || parsed.status !== 'ok') {
        throw new MissionBridgeError(
          `RH Mission owner rejected host action ${action}`,
          result.exitCode,
          parsed.errors as readonly unknown[],
          result.terminationSignal,
          processDiagnostic(result),
          participantCommand ? {
            action,
            ...(action === 'read_organization' && isRecord(payload.request)
              ? { mode: payload.request.mode as OrganizationReadMode } : {}),
            ...(ownerFailure ? { owner_failure_diagnostic: ownerFailure } : {}),
          } : undefined,
        )
      }
      if (sourceRequest !== null && !durableResponseBeforeExit) {
        const sourceResult = recoverySourceResult(parsed.data, sourceRequest, false)
        if (sourceResult.status === 'unsafe_failure') {
          this.recoverySourceFailures.set(String(sourceRequest.operation_id), new Error('Recovery source owner could not verify safe continuation'))
        } else if (sourceResult.status === 'outcome_unresolved') {
          this.recoverySourceFailures.set(String(sourceRequest.operation_id), new Error('Recovery source requires original-outcome reconciliation'))
        }
      }
      if (warning !== null && warningObserver !== undefined) {
        try {
          const observation = warningObserver(warning)
          if (observation && typeof (observation as Promise<unknown>).then === 'function') {
            void Promise.resolve(observation).catch(() => undefined)
          }
        } catch { /* operational visibility cannot reject a completed checkpoint */ }
      }
      return parsed.data as JsonObject
    } finally {
      const cleanupPaths = [requestPath, responsePath, `${responsePath}.finalizer`]
      const cleanupFiles = async (): Promise<void> => {
      const cleanup = await Promise.allSettled(
        cleanupPaths.map(async (filePath) => {
          try {
            await fs.promises.unlink(filePath)
          } catch (error) {
            if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
              throw error
            }
          }
        }),
      )
      const cleanupFailure = cleanup.find(
        (result): result is PromiseRejectedResult => result.status === 'rejected',
      )
      if (cleanupFailure !== undefined) {
        this.staleFileReconciliation = null
        if (preserveCheckpointOutcome) {
          // Re-arm the existing exact-pattern startup reconciler. Calls already
          // active never rescan; the next call that begins while idle owns it.
        } else {
          throw cleanupFailure.reason
        }
      }
      }
      if (durableResponseBeforeExit && childTerminal !== null && sourceRequest !== null) {
        let observation: RecoverySourceFinalizerObservation | null = null
        const lifetime = childTerminal.then(async terminal => {
          observation = await this.readRecoverySourceFinalizer(`${responsePath}.finalizer`, terminal, sourceRequest, earlyRecovery)
        }, (error: unknown) => {
          observation = { result: null, continuationSafety: 'unverified',
            process: { exitCode: null, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false },
            error: error instanceof Error ? error : new Error('Recovery source child lifetime was not collected') }
        }).then(() => {
          updatePreemption?.removeEventListener('abort', stopCopy)
          if (observation?.continuationSafety !== 'safe' && observation?.error) {
            this.recoverySourceFailures.set(String(sourceRequest.operation_id), observation.error)
          }
        }).finally(cleanupFiles).catch((error: unknown) => {
          this.nonSourceBackgroundFailure ??= error instanceof Error ? error : new Error('Recovery source finalizer cleanup failed')
        })
        retainUntil(lifetime)
        notifyAfterLifetime(async () => { if (observation !== null) await recoveryObserver?.finalizer?.(observation) })
      } else if (durableResponseBeforeExit && childTerminal !== null) {
        let observation: CheckpointSourceFinalizerObservation | null = null
        const lifetime = childTerminal.then(async (terminal) => {
          observation = await this.readCheckpointFinalizer(
            `${responsePath}.finalizer`, terminal, action, payload, earlyCheckpoint,
          )
        }, (error: unknown) => {
          observation = {
            receipt: null, continuationSafety: 'unverified',
            process: { exitCode: null, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false },
            error: error instanceof Error ? error : new Error('checkpoint child lifetime was not collected'),
          }
        }).then(() => {
          if (observation?.continuationSafety !== 'safe' && observation?.error !== null && observation?.error !== undefined) {
            this.nonSourceBackgroundFailure ??= observation.error
          }
        }).finally(cleanupFiles).catch((error: unknown) => {
          const failure = error instanceof Error ? error : new Error('checkpoint finalizer cleanup failed')
          this.nonSourceBackgroundFailure ??= failure
          observation = {
            receipt: observation?.receipt ?? null, continuationSafety: 'unverified', error: failure,
            ...(observation?.ownerStageTimings === undefined ? {} : { ownerStageTimings: observation.ownerStageTimings }),
            process: observation?.process ?? {
              exitCode: null, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false,
            },
          }
        })
        retainUntil(lifetime)
        notifyAfterLifetime(async () => {
          if (observation !== null) await sourceObserver?.finalizer?.(observation)
        })
      } else {
        if (childTerminal !== null) await childTerminal.catch(() => undefined)
        await cleanupFiles()
      }
    }
  }

  private async readRecoverySourceFinalizer(
    finalizerPath: string, terminal: BridgeCommandResult, request: JsonObject, acquired: JsonObject | null,
  ): Promise<RecoverySourceFinalizerObservation> {
    let result: JsonObject | null = null
    let ownerStageTimings: OwnerOperationStageTimings | null = null
    try {
      const envelope: unknown = JSON.parse(await fs.promises.readFile(finalizerPath, 'utf8'))
      assertClosedToolResult(envelope, terminal)
      if (envelope.status !== 'ok' || terminal.exitCode !== 0) throw new Error('Recovery source finalizer did not complete normally')
      result = recoverySourceResult(envelope.data, request, false)
      if (result.status === 'outcome_unresolved') throw new Error('Recovery source finalizer has no terminal original outcome')
      ownerStageTimings = validatedOwnerStageTimings(envelope.owner_stage_timings)
      const acquiredCut = acquired?.recovery_cut
      const finalCut = result.recovery_cut
      if (!isRecord(acquiredCut) || !isRecord(finalCut) ||
          Object.keys(acquiredCut).some(key => acquiredCut[key] !== finalCut[key])) {
        throw new Error('Recovery source finalizer changed its acquired cut')
      }
      if (result.status === 'unsafe_failure') {
        return { result, process: terminal, continuationSafety: 'unsafe', error: new Error('Recovery source owner could not verify safe continuation'),
          ...(ownerStageTimings === null ? {} : { ownerStageTimings }) }
      }
      return { result, process: terminal, continuationSafety: 'safe', error: null,
        ...(ownerStageTimings === null ? {} : { ownerStageTimings }) }
    } catch (error) {
      return { result, process: terminal, continuationSafety: 'unverified',
        error: error instanceof Error ? error : new Error('Recovery source finalizer is unverified'),
        ...(ownerStageTimings === null ? {} : { ownerStageTimings }) }
    }
  }

  private async readCheckpointFinalizer(
    finalizerPath: string,
    terminal: BridgeCommandResult,
    action: string,
    payload: JsonObject,
    earlyCheckpoint: JsonObject | null,
  ): Promise<CheckpointSourceFinalizerObservation> {
    let receipt: CheckpointSourceFinalizerReceipt | null = null
    let ownerStageTimings: OwnerOperationStageTimings | null = null
    try {
      const value: unknown = JSON.parse(await fs.promises.readFile(finalizerPath, 'utf8'))
      if (!isRecord(value)) throw new Error('checkpoint finalizer is not an object')
      const { checkpoint_source_finalizer: rawReceipt, ...envelope } = value
      assertClosedToolResult(envelope, terminal)
      // This is the actual terminal invocation timing, including asynchronous
      // source work; it is not the earlier semantic acknowledgement latency.
      ownerStageTimings = validatedOwnerStageTimings(envelope.owner_stage_timings)
      const completed = completedCheckpointResult(envelope, terminal, action, payload)
      const committedFailure = checkpointCommittedSourceHandoffFailure(envelope, terminal, action, payload)
      if (rawReceipt !== undefined) {
        if (!isRecord(rawReceipt) || Object.keys(rawReceipt).sort().join(',') !==
            'checkpoint_id,project_commit,reason_code,status' ||
            !['published', 'cancelled', 'failed', 'skipped'].includes(String(rawReceipt.status)) ||
            rawReceipt.checkpoint_id !== earlyCheckpoint?.checkpoint_id ||
            !Number.isSafeInteger(rawReceipt.project_commit) || Number(rawReceipt.project_commit) < 0 ||
            !(rawReceipt.reason_code === null || (typeof rawReceipt.reason_code === 'string' &&
              /^[a-z][a-z0-9_]{0,127}$/.test(rawReceipt.reason_code)))) {
          throw new Error('checkpoint finalizer receipt differs from its exact owner call')
        }
        receipt = rawReceipt as unknown as CheckpointSourceFinalizerReceipt
      }
      if (committedFailure !== null) {
        if (committedFailure.checkpoint.checkpoint_id !== earlyCheckpoint?.checkpoint_id) {
          throw new Error('post-response checkpoint failure names another checkpoint')
        }
        const error = new CheckpointCommittedSourceHandoffBridgeError(
          terminal.exitCode, envelope.errors as readonly unknown[], terminal.terminationSignal,
          processDiagnostic(terminal), committedFailure.checkpoint, committedFailure.continuationSafety,
          committedFailure.sourcePublicationState, committedFailure.sourceHandoffFailureCode,
        )
        return { receipt, process: terminal, continuationSafety: committedFailure.continuationSafety,
          error, ...(ownerStageTimings === null ? {} : { ownerStageTimings }) }
      }
      if (receipt === null || completed === null || completed.checkpoint_id !== earlyCheckpoint?.checkpoint_id) {
        throw new Error('checkpoint finalizer has no exact terminal owner disposition')
      }
      // A receipt, not exit0 or the semantic response, owns publication status.
      return { receipt, process: terminal, continuationSafety: 'safe', error: null,
        ...(ownerStageTimings === null ? {} : { ownerStageTimings }) }
    } catch (error) {
      return { receipt, process: terminal, continuationSafety: 'unverified',
        error: error instanceof Error ? error : new Error('checkpoint finalizer result is unverified'),
        ...(ownerStageTimings === null ? {} : { ownerStageTimings }) }
    }
  }

  reconstruct(signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('reconstruct', {}, signal)
  }

  prepareRecoverySource(
    request: RecoverySourceRequest, signal?: AbortSignal, observer?: RecoverySourceObserver,
    timingObserver?: OwnerOperationTimingObserver, failureObserver?: OwnerFailureDiagnosticObserver,
  ): Promise<JsonObject> {
    if (request.mission_id !== this.config.missionId || request.expected_release_sha !== this.config.releaseSha) {
      throw new Error('Recovery source request differs from the selected Host binding')
    }
    return this.invoke('prepare_recovery_source', { request }, signal, undefined, timingObserver, failureObserver, undefined, observer)
  }

  readRecoverySource(request: RecoverySourceRequest, signal?: AbortSignal): Promise<JsonObject> {
    if (request.mission_id !== this.config.missionId || request.expected_release_sha !== this.config.releaseSha) {
      throw new Error('Recovery source request differs from the selected Host binding')
    }
    return this.invoke('read_recovery_source', { request }, signal).then(result => {
      return recoverySourceResult(result, { ...request }, false)
    })
  }

  async reconcileRecoverySource(request: RecoverySourceRequest, signal?: AbortSignal): Promise<JsonObject> {
    if (request.mission_id !== this.config.missionId || request.expected_release_sha !== this.config.releaseSha) {
      throw new Error('Recovery source request differs from the selected Host binding')
    }
    // This owner reconciles the recorded source and original writer lineage.
    // It never invokes preparation again or supplies general resume permission.
    const result = recoverySourceResult(await this.invoke('reconcile_recovery_source', { request }, signal), { ...request }, false)
    if (['published', 'source_available', 'no_newer_cut', 'safe_skip'].includes(String(result.status))) {
      this.recoverySourceFailures.delete(request.operation_id)
    }
    return result
  }

  issueParticipantFormalGrant(request: unknown, binding: ParticipantBinding, signal?: AbortSignal, retainedGrant?: JsonObject): Promise<JsonObject> {
    return this.invoke('issue_participant_formal_grant', { request, binding: participantWireBinding(binding),
      ...(retainedGrant === undefined ? {} : { retained_grant: retainedGrant }) }, signal)
  }

  executeParticipantFormal(request: unknown, grant: JsonObject, binding: ParticipantBinding, signal?: AbortSignal, operationId?: string): Promise<JsonObject> {
    if (operationId !== undefined && (typeof operationId !== 'string' || !operationId || operationId !== operationId.trim())) {
      throw new Error('Participant operation identity must be one exact nonempty string')
    }
    return this.invoke('execute_participant_formal', { request, grant, binding: participantWireBinding(binding),
      ...(operationId === undefined ? {} : { operation_id: operationId }) }, signal)
  }

  openParticipantAdmissionCase(request: unknown, binding: ParticipantBinding, signal?: AbortSignal, operationId?: string): Promise<JsonObject> {
    if (operationId !== undefined && (typeof operationId !== 'string' || !operationId || operationId !== operationId.trim())) {
      throw new Error('Participant operation identity must be one exact nonempty string')
    }
    return this.invoke('open_participant_admission_case', { request, binding: participantWireBinding(binding),
      ...(operationId === undefined ? {} : { operation_id: operationId }) }, signal)
  }

  executeParticipantFormalAttempt(request: FormalAttemptRequest, binding: ParticipantBinding, signal?: AbortSignal, operationId?: string): Promise<JsonObject> {
    if (operationId !== undefined && (typeof operationId !== 'string' || !operationId || operationId !== operationId.trim())) {
      throw new Error('Participant operation identity must be one exact nonempty string')
    }
    return this.invoke('execute_participant_formal_attempt', {
      request, binding: participantWireBinding(binding), runtime: this.formalAttemptRuntime(),
      ...(operationId === undefined ? {} : { operation_id: operationId }),
    }, signal)
  }

  private formalAttemptRuntime(): JsonObject {
    return {
      release_root: this.config.repoRoot,
      release_commit: this.config.releaseSha,
      state_root: path.join(this.config.runtimeDir, 'formal-attempt'),
      codex_executable: this.config.codexCliPath,
      codex_home: this.config.codexHome,
      outer_containment_id: this.config.permissionProfileId,
      trusted_mcp_server_ids: [...this.config.trustedMcpServerIds],
      trusted_app_ids: [...this.config.trustedAppIds],
      polling_cadence_seconds: this.config.pollIntervalMs / 1000,
    }
  }

  admitParticipantRuntime(signal?: AbortSignal, options?: { closeout: true; admitted_result_digest: string }): Promise<JsonObject> {
    return this.invoke('admit_participant_runtime', options ?? {}, signal)
  }

  readOrganization(request: OrganizationReadRequest, binding?: ParticipantBinding, signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('read_organization', {
      request, ...(binding === undefined ? {} : { binding: participantWireBinding(binding) }),
    }, signal)
  }

  executeOrganizationOperation(
    request: OrganizationOperationRequest, binding?: ParticipantBinding, hostAction = false, signal?: AbortSignal,
  ): Promise<JsonObject> {
    if (typeof hostAction !== 'boolean' || hostAction === (binding !== undefined)) {
      throw new Error('Organization execution requires either participant authority or the private Host route')
    }
    if (typeof request.operation_id !== 'string' || !request.operation_id || request.operation_id !== request.operation_id.trim()) {
      throw new Error('Organization operation identity must be one exact nonempty string')
    }
    const payload = structuredClone({
      request, host_action: hostAction,
      ...(binding === undefined ? {} : { binding: participantWireBinding(binding) }),
    })
    const id = request.operation_id
    const invocation: OrganizationInvocationRecord = {
      privateExecutionReport: hostAction && request.operation === 'report_execution',
      requestSha256: createHash('sha256').update(JSON.stringify(payload)).digest('hex'),
      settled: false, dispatch: null, terminal: null,
    }
    const prior = this.organizationInvocations.get(id)
    if (prior && (!invocation.privateExecutionReport || !prior.privateExecutionReport
        || prior.requestSha256 !== invocation.requestSha256 || !prior.settled
        || (prior.dispatch !== null && prior.terminal === null))) {
      throw new Error('Original organization operation has already been invoked; recover its original outcome without dispatching it again')
    }
    // Reserve this identity before the asynchronous Core read. A report writes
    // only to Core. Reconcile even a reaped rejection against its actual journal;
    // a missing response alone cannot authorize another dispatch.
    this.organizationInvocations.set(id, invocation)
    const run = async (): Promise<JsonObject> => {
      if (prior) {
        try {
          const original = await this.readOrganization({ mode: 'original_operation', id }, undefined, signal)
          if (original.state !== 'no_committed_effects' || original.mission_id !== this.config.missionId || original.operation_id !== id) {
            throw new Error('Original private execution report has no matching verified absence of Core effects')
          }
        } catch (error) {
          this.organizationInvocations.set(id, prior)
          throw error
        }
      }
      try { return await this.invoke('execute_organization_operation', payload, signal) }
      finally { invocation.settled = true }
    }
    return run()
  }

  async originalOrganizationInvocation(operationId: string): Promise<OriginalOrganizationInvocation> {
    if (typeof operationId !== 'string' || !operationId || operationId !== operationId.trim()) {
      throw new Error('Organization operation identity must be one exact nonempty string')
    }
    const original = this.organizationInvocations.get(operationId)
    const evidence: JsonObject = {
      operation_id: operationId, bridge_instance_id: this.bridgeInstanceId,
      host_pid: process.pid, mission_id: this.config.missionId,
      release_sha: this.config.releaseSha,
    }
    if (original === undefined) {
      return { state: 'unknown', evidence: { ...evidence, reason: 'original_invocation_not_retained_in_this_bridge' } }
    }
    evidence.request_sha256 = original.requestSha256
    evidence.invocation_settled = original.settled
    evidence.dispatch = original.dispatch === null ? null : structuredClone(original.dispatch)
    evidence.terminal = original.terminal === null ? null : structuredClone(original.terminal)
    if (original.privateExecutionReport) {
      // Private physical status is reconciled with the Core journal under its
      // original ID. It cannot provide a permanent non-dispatch witness for a
      // participant-authored scientific direction.
      return { state: 'unknown', evidence: { ...evidence, reason: 'private_execution_report_requires_core_reconciliation',
        same_instance_redispatch_excluded: false } }
    }
    // The retained ID also excludes all future dispatch of this same original
    // operation by this instance. It proves nothing about an earlier instance.
    evidence.same_instance_redispatch_excluded = true
    const state = !original.settled ? 'unknown' : original.terminal !== null ? 'reaped'
      : original.dispatch === null ? 'never_dispatched' : 'unknown'
    return { state, evidence }
  }

  participantOrientation(binding: ParticipantBinding, signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('participant_orientation', { binding: participantWireBinding(binding) }, signal)
  }

  originalParticipantOperation(operationId: string, binding: ParticipantBinding, signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('original_participant_operation', { operation_id: operationId, binding: participantWireBinding(binding) }, signal)
  }

  executeParticipantSemanticOperation(
    request: unknown, binding: ParticipantBinding, signal?: AbortSignal,
    participantQueryContext?: Readonly<{ cursor_mac_key: string }>,
    timingObserver?: OwnerOperationTimingObserver, failureObserver?: OwnerFailureDiagnosticObserver,
    operationId?: string,
  ): Promise<JsonObject> {
    if (operationId !== undefined && (typeof operationId !== 'string' || !operationId || operationId !== operationId.trim())) {
      throw new Error('Participant operation identity must be one exact nonempty string')
    }
    return this.invoke('execute_participant_semantic_operation', {
      request, binding: participantWireBinding(binding),
      ...(operationId === undefined ? {} : { operation_id: operationId }),
      ...(participantQueryContext === undefined ? {} : { participant_query_context: participantQueryPayload(participantQueryContext) }),
    }, signal, undefined, timingObserver, failureObserver)
  }

  executeParticipantResearchRead(
    request: unknown, binding: ParticipantBinding, signal: AbortSignal | undefined,
    participantQueryContext: Readonly<{ cursor_mac_key: string }>, failureObserver?: OwnerFailureDiagnosticObserver,
    timingObserver?: OwnerOperationTimingObserver,
  ): Promise<JsonObject> {
    return this.invoke('execute_participant_research_read', {
      request, binding: participantWireBinding(binding), participant_query_context: participantQueryPayload(participantQueryContext),
    }, signal, undefined, timingObserver, failureObserver)
  }

  captureParticipantMaterialObservation(
    observation: unknown, binding: ParticipantBinding, signal?: AbortSignal,
    timingObserver?: OwnerOperationTimingObserver, failureObserver?: OwnerFailureDiagnosticObserver,
  ): Promise<JsonObject> {
    return this.invoke('capture_participant_material_observation', {
      observation, binding: participantWireBinding(binding),
    }, signal, undefined, timingObserver, failureObserver)
  }

  shareParticipantFiles(request: JsonObject, binding: ParticipantBinding, workspaceRoot: string,
    operationId: string, signal?: AbortSignal, timingObserver?: OwnerOperationTimingObserver,
    admitPack?: ParticipantPackAdmission): Promise<JsonObject> {
    if (admitPack && request.operation !== 'pack_files') throw new Error('Only a file pack can defer writer admission')
    return this.invoke('share_participant_files', {
      request, binding: participantWireBinding(binding), workspace_root: workspaceRoot, operation_id: operationId,
    }, signal, undefined, timingObserver, undefined, undefined, undefined, admitPack)
  }

  hostSnapshot(signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('host_snapshot', {}, signal)
  }

  authorizeExecutiveEpoch(expectedCut: MissionAuthorizationCut, signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('authorize_executive_epoch', { expected_cut: expectedCut }, signal)
  }

  validateSuspendedEpochCut(input: SuspendedEpochCutInput, signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('validate_suspended_epoch_cut', {
      expected_cut: input.expectedCut,
      executiveEpochId: input.executiveEpochId,
      rootThreadId: input.rootThreadId,
      workspaceRoot: input.workspaceRoot,
    }, signal)
  }

  bindExecutiveEpoch(input: BindExecutiveEpochInput, signal?: AbortSignal): Promise<JsonObject> {
    return this.invoke('bind_executive_epoch', {
      executiveEpochId: input.executiveEpochId,
      rootThreadId: input.rootThreadId,
      workspaceRoot: input.workspaceRoot,
    }, signal)
  }

  async validateSemanticRequest(request: unknown, signal?: AbortSignal, participant?: true): Promise<void> {
    const result = await this.invoke('validate_semantic_request', participant ? { request, participant } : { request }, signal)
    if (Object.keys(result).length !== 1 || result.valid !== true) {
      throw new Error('Mission input validation returned an invalid result')
    }
  }

  executeSemanticOperation(
    request: unknown,
    binding: SemanticOperationBinding,
    signal?: AbortSignal,
    rootQueryContext?: Readonly<{ cursor_mac_key: string }>,
    warningObserver?: CheckpointSourceFailureWarningObserver,
    timingObserver?: OwnerOperationTimingObserver,
    failureObserver?: OwnerFailureDiagnosticObserver,
    sourceObserver?: CheckpointSourceObserver,
  ): Promise<JsonObject> {
    if (rootQueryContext !== undefined && !/^[0-9a-f]{64}$/.test(rootQueryContext.cursor_mac_key)) {
      throw new Error('Private root query signing context is invalid')
    }
    return this.invoke('execute_semantic_operation', {
      request,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
      },
      ...(rootQueryContext === undefined ? {} : { root_query_context: rootQueryContext }),
    }, signal, warningObserver, timingObserver, failureObserver, sourceObserver)
  }

  issueCandidateA1ReviewGrant(
    request: unknown,
    binding: CandidateA1ReviewGrantBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('issue_candidate_a1_review_grant', {
      request,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
        childThreadId: binding.childThreadId,
        parentThreadId: binding.parentThreadId,
        depth: binding.depth,
      },
    }, signal)
  }

  executeResearchRead(
    request: unknown,
    binding: ResearchReadBinding,
    signal: AbortSignal | undefined,
    researchQueryContext: Readonly<{ cursor_mac_key: string }>,
    failureObserver?: OwnerFailureDiagnosticObserver,
  ): Promise<JsonObject> {
    return this.invoke('execute_research_read', {
      request,
      research_query_context: { cursor_mac_key: researchQueryContext.cursor_mac_key },
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
        callerThreadId: binding.callerThreadId,
        parentThreadId: binding.parentThreadId,
        depth: binding.depth,
      },
    }, signal, undefined, undefined, failureObserver)
  }

  executeCandidateA1Review(
    request: unknown,
    grant: JsonObject,
    binding: CandidateA1ReviewBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('execute_candidate_a1_review', {
      request,
      grant,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
        callerThreadId: binding.callerThreadId,
        parentThreadId: binding.parentThreadId,
        depth: binding.depth,
        turnId: binding.turnId,
      },
    }, signal)
  }

  openCompleteClaimAdmissionCase(
    request: unknown,
    binding: SemanticOperationBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('open_complete_claim_admission_case', {
      request,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
      },
    }, signal)
  }

  issueAdmissionReviewGrant(
    request: unknown,
    binding: AdmissionGrantBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('issue_admission_review_grant', {
      request,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
        childThreadId: binding.childThreadId,
        parentThreadId: binding.parentThreadId,
        depth: binding.depth,
      },
    }, signal)
  }

  issueAdmissionDecisionGrant(
    request: unknown,
    binding: AdmissionGrantBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('issue_admission_decision_grant', {
      request,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
        childThreadId: binding.childThreadId,
        parentThreadId: binding.parentThreadId,
        depth: binding.depth,
      },
    }, signal)
  }

  executeAdmissionReview(
    request: unknown,
    grant: JsonObject,
    binding: AdmissionBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('execute_admission_review', {
      request,
      grant,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
        callerThreadId: binding.callerThreadId,
        parentThreadId: binding.parentThreadId,
        depth: binding.depth,
        turnId: binding.turnId,
      },
    }, signal)
  }

  executeAdmissionDecision(
    request: unknown,
    grant: JsonObject,
    binding: AdmissionBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('execute_admission_decision', {
      request,
      grant,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
        callerThreadId: binding.callerThreadId,
        parentThreadId: binding.parentThreadId,
        depth: binding.depth,
        turnId: binding.turnId,
      },
    }, signal)
  }

  executeFormalAttempt(
    request: FormalAttemptRequest,
    binding: ExecutiveEpochBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('execute_formal_attempt', {
      request,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
      },
      runtime: this.formalAttemptRuntime(),
    }, signal)
  }

  captureNativeMaterialObservation(
    observation: unknown,
    binding: ExecutiveEpochBinding,
    signal?: AbortSignal,
    timingObserver?: OwnerOperationTimingObserver,
    failureObserver?: OwnerFailureDiagnosticObserver,
  ): Promise<JsonObject> {
    return this.invoke('capture_native_material_observation', {
      observation,
      binding: {
        rootThreadId: binding.rootThreadId,
        executiveEpochId: binding.executiveEpochId,
      },
    }, signal, undefined, timingObserver, failureObserver)
  }

  fenceMission(
    context: GoalStopContext,
    binding: ExecutiveEpochBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('fence_mission', {
      context,
      binding: {
        executiveEpochId: binding.executiveEpochId,
      },
    }, signal)
  }

  recordDirectFailedExecutiveEpoch(
    input: DirectFailedExecutiveEpochInput,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    return this.invoke('record_direct_failed_executive_epoch', {
      executiveEpochId: input.executiveEpochId,
      reconciliation: input.reconciliation,
    }, signal)
  }
}
