import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import type {
  BoundedGoalEpochHandle,
  BoundedGoalEpochRequest,
  DynamicToolCall,
  DynamicToolCallResult,
  GoalEpochMaterializedIdentity,
  GoalEpochNativeMaterialObservation,
  GoalEpochModelAttestationSnapshot,
  GoalEpochState,
  GoalEpochStopContext as CodexGoalStopContext,
  GoalEpochStopReason,
  GoalEpochStopResult,
} from '../../../packages/codex-thread-core/dist/index.js'

import {
  PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
  PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
  PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
  qualificationIdForRelease,
  verifyCompatiblePredecessorRelease,
  verifyCompatibleReleaseTransition,
  type CompatiblePredecessorRelease,
  type MissionHostConfig,
} from './config.js'
import {
  MissionBridgeError,
  type ExecutiveEpochBinding,
  type ExecutiveRole,
  type GoalStopContext,
  type JsonObject,
  type MissionOwnerBridge,
  type OpenExecutiveEpochInput,
  type SuccessorDisposition,
} from './mission-bridge.js'

export const LEGACY_HOST_STATE_SCHEMA_VERSION = 'workstation_control.rh_mission_host_state.v1'
export const HOST_STATE_SCHEMA_VERSION = 'workstation_control.rh_mission_host_state.v2'
const MISSION_TOOL_NAME = 'rh_mission'
const SUCCESSOR_DISPOSITION_TOOL_NAME = 'rh_successor_disposition'
const SUCCESSOR_DISPOSITIONS = new Set<SuccessorDisposition>(['adopt', 'revise', 'stop'])
const GOAL_STOP_REASONS = new Set<GoalEpochStopReason>([
  'wall_clock_deadline',
  'operator_stop',
  'boundary_shutdown',
  'turn_start_failure',
  'boundary_failure',
  'shared_authority_loss',
  'unknown_effect',
  'mission_consistency_failure',
  'dead_runner_recovery',
])
const USAGE_LIMITED_REASON = 'usageLimited' as const
const DEAD_RUNNER_RECOVERY_DISPOSITIONS = new Set([
  'active_root_stopped_and_archived',
  'already_archived_verified',
  'pending_root_absent_verified',
])
const NATIVE_ROLE_MARKERS = {
  constructive: '[RH_ROLE:constructive]',
  hostile: '[RH_ROLE:hostile]',
} as const
export type NativeRole = keyof typeof NATIVE_ROLE_MARKERS

export interface CodexEpochBoundary {
  start(): Promise<void>
  stop(): Promise<void>
  startBoundedGoalEpoch(request: BoundedGoalEpochRequest): Promise<BoundedGoalEpochHandle>
  readGoalEpochState(threadId: string): Promise<GoalEpochState>
  stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recovery?: Readonly<{
      phase: 'pending' | 'registered'
      expectedObjective: string
      expectedTokenBudget: number
    }>,
  ): Promise<GoalEpochStopResult>
  finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState>
}

export interface CodexEpochBoundaryCallbacks {
  onDynamicToolCall(call: DynamicToolCall): Promise<DynamicToolCallResult>
  onNativeMaterialObserved(observation: GoalEpochNativeMaterialObservation): Promise<void>
  onGoalTermination(context: CodexGoalStopContext): Promise<void>
  onMissionFence(context: CodexGoalStopContext): Promise<void>
  onEpochIdentityMaterialized(identity: GoalEpochMaterializedIdentity): Promise<void>
}

export interface CodexEpochBoundaryFactory {
  create(goalWorkspaceRoot: string, callbacks: CodexEpochBoundaryCallbacks): CodexEpochBoundary
}

export interface ActiveEpochState {
  role: ExecutiveRole
  phase: 'pending' | 'registered'
  threadId: string
  rootTurnId: string | null
  sessionId: string
  appServerPid: number
  objective: string
  tokenBudget: number
  wallClockMs: number
  maxConcurrentSubagents: number
  workspaceRoot: string
  predecessorCheckpointHandle: string | null
  openingDisposition: 'initial' | SuccessorDisposition | null
  executiveEpochHandle: string | null
  executiveEpochId: string | null
  operational: EpochOperationalState
}

export interface CapturedObservationState {
  observationId: string
  contentSha256: string
  ownerCaptureHandle: string | null
  eventOrdinal: number
}

export interface NativeChildOperationalState {
  childThreadId: string
  role: NativeRole
  assignment: CapturedObservationState
  output: CapturedObservationState | null
  interpretationHandle: string | null
  interpretationEventOrdinal: number | null
}

export interface EpochOperationalState {
  nativeChildren: NativeChildOperationalState[]
  strategyHandle: string | null
  strategyEventOrdinal: number | null
  checkpointIntent: CheckpointIntentState | null
  checkpointHandle: string | null
  checkpointDisposition: string | null
  checkpointEventOrdinal: number | null
}

export interface CheckpointIntentState {
  callId: string
  disposition: string
  eventOrdinal: number
}

export interface CompletedEpochReceipt {
  role: ExecutiveRole
  threadId: string
  rootTurnId: string
  sessionId: string
  appServerPid: number
  openingDisposition: 'initial' | SuccessorDisposition
  predecessorCheckpointHandle: string | null
  executiveEpochHandle: string
  workspaceRoot: string
  workspaceRealPath: string
  goalsRootRealPath: string
  modelAttestation: GoalEpochModelAttestationSnapshot
  nativeDelegationCount: number
  nativeMaterialObservationCount: number
  nativeChildren: NativeChildOperationalState[]
  strategyHandle: string | null
  strategyEventOrdinal: number | null
  checkpointHandle: string | null
  checkpointEventOrdinal: number | null
  ownerContinuityHandle: string
  disposition: string
}

export interface ContinuityState {
  kind: 'checkpoint' | 'executive_epoch' | 'failed_epoch'
  handle: string
  disposition: string | null
  epochThreadId: string
}

export interface ReleaseTransition {
  fromReleaseSha: string
  toReleaseSha: string
  sourceActiveEpochThreadId: string | null
  reconciledContinuity: Readonly<Pick<ContinuityState, 'kind' | 'handle'>> | null
  compatibilityDigest: string
  transitionedAt: string
}

export interface RecoveryTerminalFailureState {
  sourceContinuityHandle: string
  replacementThreadId: string
  reason: GoalEpochStopReason
  ownerFailedContinuityHandle: string | null
}

export interface MissionHostState {
  schemaVersion: typeof HOST_STATE_SCHEMA_VERSION | typeof LEGACY_HOST_STATE_SCHEMA_VERSION
  releaseSha: string
  projectId: string
  missionId: string
  qualificationId: string
  activeEpoch: ActiveEpochState | null
  continuity: ContinuityState | null
  completedEpochReceipts: CompletedEpochReceipt[]
  releaseTransitions?: ReleaseTransition[]
  recoveryTerminalFailure?: RecoveryTerminalFailureState | null
  updatedAt: string
}

export interface MissionHostStateStore {
  load(): Promise<MissionHostState>
  save(state: MissionHostState): Promise<void>
}

export interface MissionHostRunResult {
  status:
    | 'completed_epoch_limit'
    | 'stopped_by_successor'
    | 'recovery_successor_boundary'
    | 'recovery_successor_failed'
    | 'usage_limited'
    | 'operator_stopped'
  completedEpochs: number
  finalContinuity: ContinuityState | null
}

type PendingEpochStart = Readonly<{
  role: ExecutiveRole
  objective: string
  predecessorCheckpointHandle: string | null
  workspaceRoot: string
}>

type Sleep = (milliseconds: number) => Promise<void>
type GoalWorkspaceAllocator = () => Promise<string>
export type MissionOwnerBridgeFactory = (qualificationId: string) => MissionOwnerBridge
type ReleaseCompatibilityVerifier = (
  config: MissionHostConfig,
  predecessorReleaseSha: string,
) => CompatiblePredecessorRelease
type SuccessorOwnerOpenDiagnostic = Readonly<{
  event: 'rh_mission_host.successor_owner_open_failed'
  stage: 'successor_owner_open'
  error_type: 'MissionBridgeError' | 'MissionHostError'
  bridge_exit_code: number | null
  owner_error_count: number | null
}>
type HostDiagnosticSink = (diagnostic: SuccessorOwnerOpenDiagnostic) => void
type EpochMonitorResult =
  | Readonly<{ status: 'completed'; continuity: ContinuityState }>
  | Readonly<{ status: 'usage_limited' }>
  | Readonly<{ status: 'operator_stop' }>
type OwnerOpenHeadAfterFailure =
  | Readonly<{ status: 'unchanged' }>
  | Readonly<{ status: 'advanced'; identity: string; revision: number }>
  | Readonly<{ status: 'ambiguous' }>

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function requiredText(value: unknown, label: string): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error(`${label} must be a non-empty string`)
  }
  return value
}

function exactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  const actual = Object.keys(value).sort()
  const closed = [...expected].sort()
  return actual.length === closed.length && actual.every((key, index) => key === closed[index])
}

function pathKey(value: string): string {
  const resolved = path.resolve(value)
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

function pathIsStrictlyWithin(value: string, parent: string): boolean {
  const relative = path.relative(pathKey(parent), pathKey(value))
  return Boolean(relative) && !relative.startsWith('..') && !path.isAbsolute(relative)
}

function objectiveForRole(config: MissionHostConfig, role: ExecutiveRole): string {
  return role === 'predecessor'
    ? config.objective
    : `${config.objective}\nFresh-successor duty: reconstruct the durable frontier and independently adopt, revise, or stop.`
}

function isSuccessorDisposition(value: unknown): value is SuccessorDisposition {
  return typeof value === 'string' && SUCCESSOR_DISPOSITIONS.has(value as SuccessorDisposition)
}

function hasContinuityHead(reconstruction: JsonObject): boolean {
  if (!Object.hasOwn(reconstruction, 'continuity_head')) {
    throw new Error('Mission reconstruction omitted continuity_head')
  }
  const head = reconstruction.continuity_head
  if (head !== null && !isRecord(head)) {
    throw new Error('Mission reconstruction continuity_head has the wrong shape')
  }
  return head !== null
}

type ParsedContinuityHandle = Readonly<{
  identity: string
  revision: number
  digestSha256: string
}>

function parseContinuityHandle(handle: string): ParsedContinuityHandle | null {
  const match = /^ctxh1\/evidence\/([^/]+)\/([1-9][0-9]*)\/([0-9a-f]{64})$/.exec(handle)
  if (!match) {
    return null
  }
  let identity: string
  try {
    identity = decodeURIComponent(match[1]!)
  } catch {
    return null
  }
  if (encodeURIComponent(identity) !== match[1]) {
    return null
  }
  return {
    identity,
    revision: Number(match[2]),
    digestSha256: match[3]!,
  }
}

function handlesFormExactContinuitySequence(handles: readonly string[]): boolean {
  const parsed = handles.map(parseContinuityHandle)
  if (parsed.some((item) => item === null)) {
    return false
  }
  const rows = parsed as ParsedContinuityHandle[]
  return rows.every(
    (row, index) =>
      row.identity === rows[0]!.identity && (index === 0 || row.revision === rows[index - 1]!.revision + 1),
  )
}

function assertVerifiedDeadRunnerCleanup(
  result: GoalEpochStopResult,
  active: ActiveEpochState,
): void {
  if (
    result.threadId !== active.threadId ||
    result.subtreeVerifiedAbsent !== true ||
    !result.recoveryDisposition ||
    !DEAD_RUNNER_RECOVERY_DISPOSITIONS.has(result.recoveryDisposition) ||
    (result.recoveryDisposition === 'active_root_stopped_and_archived' && result.goalCleared !== true) ||
    (result.recoveryDisposition !== 'active_root_stopped_and_archived' && result.goalCleared !== false) ||
    (active.phase === 'registered' && result.recoveryDisposition === 'pending_root_absent_verified') ||
    (active.phase === 'pending' && result.recoveryDisposition !== 'pending_root_absent_verified')
  ) {
    throw new Error('RH Mission dead-runner cleanup did not verify the exact archived Goal subtree')
  }
}

function defaultState(config: MissionHostConfig): MissionHostState {
  return {
    schemaVersion: HOST_STATE_SCHEMA_VERSION,
    releaseSha: config.releaseSha,
    projectId: config.projectId,
    missionId: config.missionId,
    qualificationId: config.qualificationId,
    activeEpoch: null,
    continuity: null,
    completedEpochReceipts: [],
    releaseTransitions: [],
    recoveryTerminalFailure: null,
    updatedAt: new Date().toISOString(),
  }
}

function assertCapturedObservation(value: unknown): asserts value is CapturedObservationState {
  if (
    !isRecord(value) ||
    !exactKeys(value, ['observationId', 'contentSha256', 'ownerCaptureHandle', 'eventOrdinal']) ||
    typeof value.observationId !== 'string' ||
    !value.observationId ||
    typeof value.contentSha256 !== 'string' ||
    !/^[0-9a-f]{64}$/.test(value.contentSha256) ||
    (value.ownerCaptureHandle !== null &&
      (typeof value.ownerCaptureHandle !== 'string' || !value.ownerCaptureHandle)) ||
    !Number.isSafeInteger(value.eventOrdinal) ||
    (value.eventOrdinal as number) <= 0
  ) {
    throw new Error('RH Mission Host captured observation state is invalid')
  }
}

function assertNativeChildOperational(value: unknown): asserts value is NativeChildOperationalState {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'childThreadId',
      'role',
      'assignment',
      'output',
      'interpretationHandle',
      'interpretationEventOrdinal',
    ]) ||
    typeof value.childThreadId !== 'string' ||
    !value.childThreadId ||
    !['constructive', 'hostile'].includes(String(value.role)) ||
    (value.interpretationHandle !== null &&
      (typeof value.interpretationHandle !== 'string' || !value.interpretationHandle)) ||
    (value.interpretationEventOrdinal !== null &&
      (!Number.isSafeInteger(value.interpretationEventOrdinal) ||
        (value.interpretationEventOrdinal as number) <= 0)) ||
    (value.interpretationHandle === null) !== (value.interpretationEventOrdinal === null)
  ) {
    throw new Error('RH Mission Host native child operational state is invalid')
  }
  assertCapturedObservation(value.assignment)
  if (value.output !== null) {
    assertCapturedObservation(value.output)
  }
}

function assertCheckpointIntent(value: unknown): asserts value is CheckpointIntentState {
  if (
    !isRecord(value) ||
    !exactKeys(value, ['callId', 'disposition', 'eventOrdinal']) ||
    typeof value.callId !== 'string' ||
    !value.callId ||
    typeof value.disposition !== 'string' ||
    !value.disposition ||
    !Number.isSafeInteger(value.eventOrdinal) ||
    (value.eventOrdinal as number) <= 0
  ) {
    throw new Error('RH Mission Host checkpoint intent state is invalid')
  }
}

function assertEpochOperational(value: unknown): asserts value is EpochOperationalState {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'nativeChildren',
      'strategyHandle',
      'strategyEventOrdinal',
      'checkpointIntent',
      'checkpointHandle',
      'checkpointDisposition',
      'checkpointEventOrdinal',
    ]) ||
    !Array.isArray(value.nativeChildren) ||
    value.nativeChildren.length > 2 ||
    (value.strategyHandle !== null && (typeof value.strategyHandle !== 'string' || !value.strategyHandle)) ||
    (value.strategyEventOrdinal !== null &&
      (!Number.isSafeInteger(value.strategyEventOrdinal) || (value.strategyEventOrdinal as number) <= 0)) ||
    (value.strategyHandle === null) !== (value.strategyEventOrdinal === null) ||
    (value.checkpointHandle !== null &&
      (typeof value.checkpointHandle !== 'string' || !value.checkpointHandle)) ||
    (value.checkpointDisposition !== null &&
      (typeof value.checkpointDisposition !== 'string' || !value.checkpointDisposition)) ||
    (value.checkpointEventOrdinal !== null &&
      (!Number.isSafeInteger(value.checkpointEventOrdinal) ||
        (value.checkpointEventOrdinal as number) <= 0)) ||
    new Set([value.checkpointHandle, value.checkpointDisposition, value.checkpointEventOrdinal].map((item) => item === null)).size !== 1
  ) {
    throw new Error('RH Mission Host epoch operational state is invalid')
  }
  if (value.checkpointIntent !== null) {
    assertCheckpointIntent(value.checkpointIntent)
    if (
      value.checkpointHandle !== null ||
      value.checkpointDisposition !== null ||
      value.checkpointEventOrdinal !== null ||
      typeof value.strategyEventOrdinal !== 'number' ||
      value.checkpointIntent.eventOrdinal <= value.strategyEventOrdinal
    ) {
      throw new Error('RH Mission Host checkpoint intent conflicts with terminal checkpoint state')
    }
  }
  for (const child of value.nativeChildren) {
    assertNativeChildOperational(child)
  }
  if (
    new Set(value.nativeChildren.map((child) => child.childThreadId)).size !== value.nativeChildren.length ||
    new Set(value.nativeChildren.map((child) => child.role)).size !== value.nativeChildren.length
  ) {
    throw new Error('RH Mission Host epoch operational child identities or roles are duplicated')
  }
}

function assertActiveEpoch(value: unknown, config: MissionHostConfig): asserts value is ActiveEpochState {
  if (!isRecord(value)) {
    throw new Error('RH Mission Host active epoch state is invalid')
  }
  if (
    !exactKeys(value, [
      'role',
      'phase',
      'threadId',
      'rootTurnId',
      'sessionId',
      'appServerPid',
      'objective',
      'tokenBudget',
      'wallClockMs',
      'maxConcurrentSubagents',
      'workspaceRoot',
      'predecessorCheckpointHandle',
      'openingDisposition',
      'executiveEpochHandle',
      'executiveEpochId',
      'operational',
    ]) ||
    !['predecessor', 'fresh_successor'].includes(String(value.role)) ||
    !['pending', 'registered'].includes(String(value.phase)) ||
    typeof value.threadId !== 'string' ||
    !value.threadId ||
    (value.rootTurnId !== null && (typeof value.rootTurnId !== 'string' || !value.rootTurnId)) ||
    typeof value.sessionId !== 'string' ||
    !value.sessionId ||
    !Number.isSafeInteger(value.appServerPid) ||
    (value.appServerPid as number) <= 0 ||
    typeof value.objective !== 'string' ||
    !Number.isSafeInteger(value.tokenBudget) ||
    !Number.isSafeInteger(value.wallClockMs) ||
    !Number.isSafeInteger(value.maxConcurrentSubagents) ||
    typeof value.workspaceRoot !== 'string' ||
    (value.predecessorCheckpointHandle !== null && typeof value.predecessorCheckpointHandle !== 'string') ||
    (value.openingDisposition !== null &&
      value.openingDisposition !== 'initial' &&
      !isSuccessorDisposition(value.openingDisposition)) ||
    (value.executiveEpochHandle !== null && typeof value.executiveEpochHandle !== 'string') ||
    (value.executiveEpochId !== null && typeof value.executiveEpochId !== 'string') ||
    (value.executiveEpochHandle === null) !== (value.executiveEpochId === null)
  ) {
    throw new Error('RH Mission Host active epoch state has the wrong closed values')
  }
  assertEpochOperational(value.operational)
  if (
    value.tokenBudget !== config.tokenBudget ||
    value.wallClockMs !== config.wallClockMs ||
    value.maxConcurrentSubagents !== config.maxConcurrentSubagents ||
    value.objective !== objectiveForRole(config, value.role as ExecutiveRole) ||
    !pathIsStrictlyWithin(String(value.workspaceRoot), config.goalsRoot) ||
    pathKey(String(value.workspaceRoot)) === pathKey(config.missionWorkspaceRoot)
  ) {
    throw new Error('RH Mission Host active epoch state differs from the closed runtime or Goal workspace boundary')
  }
  if (
    (value.phase === 'pending' && value.rootTurnId !== null) ||
    (value.phase === 'registered' && typeof value.rootTurnId !== 'string')
  ) {
    throw new Error('RH Mission Host active epoch phase binding is invalid')
  }
  if (
    (value.role === 'predecessor' &&
      (value.predecessorCheckpointHandle !== null ||
        value.openingDisposition !== 'initial' ||
        (value.phase === 'registered' &&
          (typeof value.executiveEpochHandle !== 'string' || typeof value.executiveEpochId !== 'string')))) ||
    (value.role === 'fresh_successor' &&
      (typeof value.predecessorCheckpointHandle !== 'string' ||
        value.openingDisposition === 'initial' ||
        (value.openingDisposition === null &&
          (value.executiveEpochHandle !== null || value.executiveEpochId !== null))))
  ) {
    throw new Error('RH Mission Host active epoch predecessor binding is invalid')
  }
  if (
    value.operational.checkpointIntent !== null &&
    value.role === 'fresh_successor' &&
    value.operational.checkpointIntent.disposition !== value.openingDisposition
  ) {
    throw new Error('RH Mission Host checkpoint intent differs from successor opening disposition')
  }
}

function assertContinuity(value: unknown): asserts value is ContinuityState {
  if (
    !isRecord(value) ||
    !exactKeys(value, ['kind', 'handle', 'disposition', 'epochThreadId']) ||
    !['checkpoint', 'executive_epoch', 'failed_epoch'].includes(String(value.kind)) ||
    typeof value.handle !== 'string' ||
    !value.handle ||
    (value.disposition !== null && typeof value.disposition !== 'string') ||
    typeof value.epochThreadId !== 'string' ||
    !value.epochThreadId ||
    (value.kind === 'checkpoint' && (typeof value.disposition !== 'string' || !value.disposition)) ||
    (value.kind === 'executive_epoch' && !isSuccessorDisposition(value.disposition)) ||
    (value.kind === 'failed_epoch' && value.disposition !== null)
  ) {
    throw new Error('RH Mission Host continuity state is invalid')
  }
}

function assertRecoveryTerminalFailure(
  value: unknown,
): asserts value is RecoveryTerminalFailureState {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'sourceContinuityHandle',
      'replacementThreadId',
      'reason',
      'ownerFailedContinuityHandle',
    ]) ||
    typeof value.sourceContinuityHandle !== 'string' ||
    parseContinuityHandle(value.sourceContinuityHandle) === null ||
    typeof value.replacementThreadId !== 'string' ||
    !value.replacementThreadId ||
    typeof value.reason !== 'string' ||
    !GOAL_STOP_REASONS.has(value.reason as GoalEpochStopReason) ||
    (value.ownerFailedContinuityHandle !== null &&
      (typeof value.ownerFailedContinuityHandle !== 'string' ||
        parseContinuityHandle(value.ownerFailedContinuityHandle) === null))
  ) {
    throw new Error('RH Mission Host terminal recovery failure state is invalid')
  }
}

function assertCompletedEpochReceipt(
  value: unknown,
  config: MissionHostConfig,
): asserts value is CompletedEpochReceipt {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'role',
      'threadId',
      'rootTurnId',
      'sessionId',
      'appServerPid',
      'openingDisposition',
      'predecessorCheckpointHandle',
      'executiveEpochHandle',
      'workspaceRoot',
      'workspaceRealPath',
      'goalsRootRealPath',
      'modelAttestation',
      'nativeDelegationCount',
      'nativeMaterialObservationCount',
      'nativeChildren',
      'strategyHandle',
      'strategyEventOrdinal',
      'checkpointHandle',
      'checkpointEventOrdinal',
      'ownerContinuityHandle',
      'disposition',
    ]) ||
    !['predecessor', 'fresh_successor'].includes(String(value.role)) ||
    typeof value.threadId !== 'string' ||
    !value.threadId ||
    typeof value.rootTurnId !== 'string' ||
    !value.rootTurnId ||
    typeof value.sessionId !== 'string' ||
    !value.sessionId ||
    !Number.isSafeInteger(value.appServerPid) ||
    (value.appServerPid as number) <= 0 ||
    (value.role === 'predecessor'
      ? value.openingDisposition !== 'initial' || value.predecessorCheckpointHandle !== null
      : !isSuccessorDisposition(value.openingDisposition) ||
        typeof value.predecessorCheckpointHandle !== 'string') ||
    typeof value.executiveEpochHandle !== 'string' ||
    !value.executiveEpochHandle ||
    typeof value.workspaceRoot !== 'string' ||
    !pathIsStrictlyWithin(value.workspaceRoot, config.goalsRoot) ||
    typeof value.workspaceRealPath !== 'string' ||
    typeof value.goalsRootRealPath !== 'string' ||
    !isRecord(value.modelAttestation) ||
    value.modelAttestation.rootThreadId !== value.threadId ||
    value.modelAttestation.cognitivePolicyId !== config.cognitivePolicyId ||
    value.modelAttestation.policyCanonicalSha256 !== config.policyCanonicalSha256 ||
    !Number.isSafeInteger(value.nativeDelegationCount) ||
    !Number.isSafeInteger(value.nativeMaterialObservationCount) ||
    !Array.isArray(value.nativeChildren) ||
    typeof value.ownerContinuityHandle !== 'string' ||
    !value.ownerContinuityHandle ||
    typeof value.disposition !== 'string' ||
    !value.disposition
  ) {
    throw new Error('RH Mission Host completed epoch receipt has the wrong closed values')
  }
  const operational = {
    nativeChildren: value.nativeChildren,
    strategyHandle: value.strategyHandle,
    strategyEventOrdinal: value.strategyEventOrdinal,
    checkpointIntent: null,
    checkpointHandle: value.checkpointHandle,
    checkpointDisposition: value.checkpointHandle === null ? null : value.disposition,
    checkpointEventOrdinal: value.checkpointEventOrdinal,
  }
  assertEpochOperational(operational)
  const stop = value.role === 'fresh_successor' && value.openingDisposition === 'stop'
  if (
    (stop &&
      (value.nativeDelegationCount !== 0 ||
        value.nativeMaterialObservationCount !== 0 ||
        value.nativeChildren.length !== 0 ||
        value.strategyHandle !== null ||
        value.checkpointHandle !== null ||
        value.ownerContinuityHandle !== value.executiveEpochHandle ||
        value.disposition !== 'stop')) ||
    (!stop &&
      (value.nativeDelegationCount !== 2 ||
        value.nativeMaterialObservationCount !== 4 ||
        value.nativeChildren.length !== 2 ||
        value.nativeChildren.some(
          (child) =>
            child.output === null ||
            child.assignment.ownerCaptureHandle === null ||
            child.output.ownerCaptureHandle === null ||
            child.interpretationHandle === null,
        ) ||
        typeof value.strategyHandle !== 'string' ||
        typeof value.checkpointHandle !== 'string' ||
        value.ownerContinuityHandle !== value.checkpointHandle ||
        (value.role === 'fresh_successor' && value.disposition !== value.openingDisposition)))
  ) {
    throw new Error('RH Mission Host completed epoch receipt violates its authority-bearing shape')
  }
}

function assertReleaseTransition(
  value: unknown,
  config: MissionHostConfig,
  verifyFilesystemCompatibility: boolean,
  expectedFromReleaseSha: string,
  expectedToReleaseSha: string,
): asserts value is ReleaseTransition {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'fromReleaseSha',
      'toReleaseSha',
      'sourceActiveEpochThreadId',
      'reconciledContinuity',
      'compatibilityDigest',
      'transitionedAt',
    ]) ||
    typeof value.fromReleaseSha !== 'string' ||
    !/^[0-9a-f]{40}$/.test(value.fromReleaseSha) ||
    value.fromReleaseSha === value.toReleaseSha ||
    value.fromReleaseSha !== expectedFromReleaseSha ||
    value.toReleaseSha !== expectedToReleaseSha ||
    (value.sourceActiveEpochThreadId !== null &&
      (typeof value.sourceActiveEpochThreadId !== 'string' || !value.sourceActiveEpochThreadId)) ||
    typeof value.compatibilityDigest !== 'string' ||
    !/^[0-9a-f]{64}$/.test(value.compatibilityDigest) ||
    typeof value.transitionedAt !== 'string' ||
    !Number.isFinite(Date.parse(value.transitionedAt))
  ) {
    throw new Error('RH Mission Host release transition has the wrong closed identity or shape')
  }
  if (value.reconciledContinuity !== null) {
    if (
      !isRecord(value.reconciledContinuity) ||
      !exactKeys(value.reconciledContinuity, ['kind', 'handle']) ||
      !['checkpoint', 'executive_epoch', 'failed_epoch'].includes(String(value.reconciledContinuity.kind)) ||
      typeof value.reconciledContinuity.handle !== 'string' ||
      !value.reconciledContinuity.handle
    ) {
      throw new Error('RH Mission Host release transition continuity provenance is invalid')
    }
  }
  if (verifyFilesystemCompatibility) {
    const verified = verifyCompatibleReleaseTransition(
      config,
      value.fromReleaseSha,
      value.toReleaseSha,
    )
    if (
      verified.toReleaseSha !== value.toReleaseSha ||
      verified.compatibilityDigest !== value.compatibilityDigest
    ) {
      throw new Error('RH Mission Host release transition compatibility provenance is invalid')
    }
  }
}

function activeEpochHasNoResearchMaterial(active: ActiveEpochState): boolean {
  return (
    active.operational.nativeChildren.length === 0 &&
    active.operational.strategyHandle === null &&
    active.operational.strategyEventOrdinal === null &&
    active.operational.checkpointIntent === null &&
    active.operational.checkpointHandle === null &&
    active.operational.checkpointDisposition === null &&
    active.operational.checkpointEventOrdinal === null
  )
}

function handlesShareIdentityWithRevisionDelta(
  earlierHandle: string,
  laterHandle: string,
  delta: number,
): boolean {
  const earlier = parseContinuityHandle(earlierHandle)
  const later = parseContinuityHandle(laterHandle)
  return (
    earlier !== null &&
    later !== null &&
    earlier.identity === later.identity &&
    later.revision === earlier.revision + delta
  )
}

function handleHasRevision(handle: string, revision: number): boolean {
  return parseContinuityHandle(handle)?.revision === revision
}

function assertMissionHostState(
  value: unknown,
  config: MissionHostConfig,
  verifyFilesystemCompatibility: boolean,
): asserts value is MissionHostState {
  if (!isRecord(value)) {
    throw new Error('RH Mission Host state identity differs from the configured release/Mission')
  }
  const legacy = value.schemaVersion === LEGACY_HOST_STATE_SCHEMA_VERSION
  const current = value.schemaVersion === HOST_STATE_SCHEMA_VERSION
  const repairOwned =
    current &&
    value.releaseSha === config.releaseSha &&
    config.releaseSha !== PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA &&
    config.releaseSha !== PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA
  if (
    (!legacy && !current) ||
    !exactKeys(
      value,
      legacy
        ? [
            'schemaVersion',
            'releaseSha',
            'projectId',
            'missionId',
            'qualificationId',
            'activeEpoch',
            'continuity',
            'completedEpochReceipts',
            'updatedAt',
          ]
        : [
            'schemaVersion',
            'releaseSha',
            'projectId',
            'missionId',
            'qualificationId',
            'activeEpoch',
            'continuity',
            'completedEpochReceipts',
            'releaseTransitions',
            ...(repairOwned ? ['recoveryTerminalFailure'] : []),
            'updatedAt',
          ],
    ) ||
    value.projectId !== config.projectId ||
    value.missionId !== config.missionId ||
    !Array.isArray(value.completedEpochReceipts) ||
    typeof value.updatedAt !== 'string' ||
    !Number.isFinite(Date.parse(value.updatedAt))
  ) {
    throw new Error('RH Mission Host state identity differs from the configured release/Mission')
  }

  if (legacy) {
    if (
      typeof value.releaseSha !== 'string' ||
      value.releaseSha !== PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA ||
      config.releaseSha !== PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA ||
      value.qualificationId !== qualificationIdForRelease(config.missionId, value.releaseSha)
    ) {
      throw new Error('RH Mission Host v1 state is not one attributable provisional predecessor')
    }
    if (verifyFilesystemCompatibility) {
      verifyCompatiblePredecessorRelease(config, value.releaseSha)
    }
  } else {
    if (
      ![
        config.releaseSha,
        PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
        PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
      ].includes(String(value.releaseSha)) ||
      !Array.isArray(value.releaseTransitions)
    ) {
      throw new Error('RH Mission Host v2 state differs from the active release identity')
    }
    if (value.releaseTransitions.length > 3) {
      throw new Error('RH Mission Host v2 state contains an unsupported release-transition chain')
    }
    if (value.releaseTransitions.length === 0) {
      if (
        value.releaseSha !== config.releaseSha ||
        value.qualificationId !== config.qualificationId ||
        value.recoveryTerminalFailure !== null
      ) {
        throw new Error('RH Mission Host v2 state qualification differs from its active release')
      }
    } else {
      const firstTransition = value.releaseTransitions[0]
      assertReleaseTransition(
        firstTransition,
        config,
        verifyFilesystemCompatibility,
        PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA,
        PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
      )
      if (
        value.qualificationId !==
        qualificationIdForRelease(config.missionId, PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA)
      ) {
        throw new Error('RH Mission Host v2 state qualification differs from its preserved release lineage')
      }
      if (value.releaseTransitions.length === 1) {
        if (value.releaseSha !== PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA) {
          throw new Error('RH Mission Host v2 one-edge lineage does not end at the pinned c11 release')
        }
      } else {
        const secondTransition = value.releaseTransitions[1]
        assertReleaseTransition(
          secondTransition,
          config,
          verifyFilesystemCompatibility,
          PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA,
          PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
        )
        if (value.releaseTransitions.length === 2) {
          if (value.releaseSha !== PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA) {
            throw new Error('RH Mission Host v2 two-edge lineage does not end at the pinned 2ce9 release')
          }
        } else {
          const thirdTransition = value.releaseTransitions[2]
          assertReleaseTransition(
            thirdTransition,
            config,
            verifyFilesystemCompatibility,
            PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA,
            config.releaseSha,
          )
          if (
            config.releaseSha === PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA ||
            config.releaseSha === PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA ||
            value.releaseSha !== config.releaseSha
          ) {
            throw new Error('RH Mission Host v2 three-edge lineage does not end at the active repair release')
          }
        }
      }
    }
  }

  if (value.activeEpoch !== null) {
    assertActiveEpoch(value.activeEpoch, config)
  }
  if (value.continuity !== null) {
    assertContinuity(value.continuity)
  }
  for (const receipt of value.completedEpochReceipts) {
    assertCompletedEpochReceipt(receipt, config)
  }
  if (
    new Set(value.completedEpochReceipts.map((receipt) => receipt.threadId)).size !==
    value.completedEpochReceipts.length
  ) {
    throw new Error('RH Mission Host completed epoch receipt identities are duplicated')
  }
  const validatedTransitions = current
    ? (value.releaseTransitions as unknown as ReleaseTransition[])
    : []

  if (repairOwned && value.recoveryTerminalFailure !== null) {
    assertRecoveryTerminalFailure(value.recoveryTerminalFailure)
  }

  if (
    current &&
    value.releaseSha === PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA &&
    config.releaseSha !== PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA
  ) {
    const firstFailed = validatedTransitions[0]?.reconciledContinuity
    if (
      validatedTransitions.length !== 1 ||
      firstFailed?.kind !== 'failed_epoch' ||
      value.completedEpochReceipts.length !== 0 ||
      value.continuity?.kind !== 'failed_epoch'
    ) {
      throw new Error('RH Mission Host provisional c11 state is not the one direct failed-successor lineage')
    }
    if (value.activeEpoch !== null) {
      if (
        value.activeEpoch.role !== 'fresh_successor' ||
        value.activeEpoch.predecessorCheckpointHandle !== firstFailed.handle ||
        value.continuity.handle !== firstFailed.handle
      ) {
        throw new Error('RH Mission Host provisional c11 active epoch is not the direct recovery successor')
      }
    } else if (value.continuity.handle === firstFailed.handle) {
      throw new Error('RH Mission Host provisional c11 state has no reconciled failed successor')
    }
  }

  if (current && validatedTransitions.length >= 2) {
    const firstFailed = validatedTransitions[0]?.reconciledContinuity
    const secondFailed = validatedTransitions[1]?.reconciledContinuity
    if (
      firstFailed?.kind !== 'failed_epoch' ||
      secondFailed?.kind !== 'failed_epoch' ||
      !handleHasRevision(firstFailed.handle, 2) ||
      !handleHasRevision(secondFailed.handle, 4) ||
      !handlesShareIdentityWithRevisionDelta(firstFailed.handle, secondFailed.handle, 2)
    ) {
      throw new Error('RH Mission Host two-edge recovery lineage is not one failed direct successor')
    }
  }

  if (current && validatedTransitions.length === 2) {
    const latestFailed = validatedTransitions[1]!.reconciledContinuity!
    if (
      value.completedEpochReceipts.length !== 0 ||
      value.continuity?.kind !== 'failed_epoch' ||
      value.continuity.handle !== latestFailed.handle ||
      value.continuity.epochThreadId !== validatedTransitions[1]?.sourceActiveEpochThreadId ||
      value.activeEpoch === null ||
      value.recoveryTerminalFailure !== undefined
    ) {
      throw new Error('RH Mission Host pinned 2ce9 source is not the exact active zero-receipt replacement')
    }
    if (
      value.activeEpoch.role !== 'fresh_successor' ||
      value.activeEpoch.predecessorCheckpointHandle !== latestFailed.handle ||
      value.activeEpoch.openingDisposition !== 'adopt' ||
      !value.activeEpoch.executiveEpochHandle ||
      !value.activeEpoch.executiveEpochId ||
      value.activeEpoch.phase !== 'registered' ||
      value.activeEpoch.threadId === validatedTransitions[1]?.sourceActiveEpochThreadId ||
      !handlesFormExactContinuitySequence([
        latestFailed.handle,
        value.activeEpoch.executiveEpochHandle,
      ]) ||
      !handleHasRevision(value.activeEpoch.executiveEpochHandle, 5) ||
      !activeEpochHasNoResearchMaterial(value.activeEpoch)
    ) {
      throw new Error('RH Mission Host pinned 2ce9 active replacement differs from the retained incident')
    }
  }

  if (current && validatedTransitions.length === 3) {
    const priorFailed = validatedTransitions[1]!.reconciledContinuity!
    const latestFailed = validatedTransitions[2]?.reconciledContinuity
    if (
      latestFailed?.kind !== 'failed_epoch' ||
      !handleHasRevision(latestFailed.handle, 6) ||
      !handlesShareIdentityWithRevisionDelta(priorFailed.handle, latestFailed.handle, 2) ||
      validatedTransitions[2]?.sourceActiveEpochThreadId === null ||
      validatedTransitions[2]?.sourceActiveEpochThreadId ===
        validatedTransitions[1]?.sourceActiveEpochThreadId ||
      value.completedEpochReceipts.length > 1 ||
      value.continuity === null
    ) {
      throw new Error('RH Mission Host three-edge recovery lineage is not the exact failed 2ce9 replacement')
    }
    const terminalFailure = value.recoveryTerminalFailure
    if (terminalFailure !== null) {
      if (terminalFailure !== undefined) {
        assertRecoveryTerminalFailure(terminalFailure)
      }
      if (
        terminalFailure === undefined ||
        value.activeEpoch !== null ||
        value.completedEpochReceipts.length !== 0 ||
        terminalFailure.sourceContinuityHandle !== latestFailed.handle ||
        terminalFailure.replacementThreadId === validatedTransitions[2]?.sourceActiveEpochThreadId
      ) {
        throw new Error('RH Mission Host contextual replacement terminal failure is not attributable')
      }
      if (terminalFailure.ownerFailedContinuityHandle === null) {
        if (value.continuity.kind !== 'failed_epoch' || value.continuity.handle !== latestFailed.handle) {
          throw new Error('RH Mission Host pre-open contextual failure changed owner continuity')
        }
      } else if (
        value.continuity.kind !== 'failed_epoch' ||
        value.continuity.handle !== terminalFailure.ownerFailedContinuityHandle ||
        value.continuity.epochThreadId !== terminalFailure.replacementThreadId ||
        !handleHasRevision(value.continuity.handle, 8) ||
        !handlesShareIdentityWithRevisionDelta(latestFailed.handle, value.continuity.handle, 2)
      ) {
        throw new Error('RH Mission Host contextual replacement failed continuity is not exact')
      }
    } else if (value.activeEpoch !== null) {
      const committedStop =
        value.activeEpoch.openingDisposition === 'stop' &&
        value.activeEpoch.executiveEpochHandle !== null
      if (
        value.completedEpochReceipts.length !== 0 ||
        value.activeEpoch.role !== 'fresh_successor' ||
        value.activeEpoch.predecessorCheckpointHandle !== latestFailed.handle ||
        (committedStop
          ? value.continuity.kind !== 'executive_epoch' ||
            value.continuity.handle !== value.activeEpoch.executiveEpochHandle ||
            value.continuity.disposition !== 'stop' ||
            value.continuity.epochThreadId !== value.activeEpoch.threadId
          : value.continuity.kind !== 'failed_epoch' || value.continuity.handle !== latestFailed.handle) ||
        (value.activeEpoch.executiveEpochHandle !== null &&
          !handlesFormExactContinuitySequence([
            latestFailed.handle,
            value.activeEpoch.executiveEpochHandle,
          ])) ||
        (value.activeEpoch.executiveEpochHandle !== null &&
          !handleHasRevision(value.activeEpoch.executiveEpochHandle, 7))
      ) {
        throw new Error('RH Mission Host contextual replacement is not bound to the latest failed transition')
      }
    } else if (value.completedEpochReceipts.length === 1) {
      const replacement = value.completedEpochReceipts[0]
      if (
        replacement?.role !== 'fresh_successor' ||
        replacement.predecessorCheckpointHandle !== latestFailed.handle ||
        value.continuity.handle !== replacement.ownerContinuityHandle ||
        value.continuity.epochThreadId !== replacement.threadId
      ) {
        throw new Error('RH Mission Host latest recovery successor receipt is not the contextual replacement')
      }
    } else if (value.continuity.kind !== 'failed_epoch' || value.continuity.handle !== latestFailed.handle) {
      throw new Error('RH Mission Host contextual replacement entitlement lost the latest failed continuity')
    }
  }
}

export class JsonMissionHostStateStore implements MissionHostStateStore {
  constructor(private readonly config: MissionHostConfig) {}

  async load(): Promise<MissionHostState> {
    let raw: string
    try {
      raw = await fs.promises.readFile(this.config.statePath, 'utf8')
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
        return defaultState(this.config)
      }
      throw error
    }
    let value: unknown
    try {
      value = JSON.parse(raw)
    } catch (error) {
      throw new Error('RH Mission Host state is not one JSON object', { cause: error })
    }
    assertMissionHostState(value, this.config, true)
    return value as unknown as MissionHostState
  }

  async save(state: MissionHostState): Promise<void> {
    assertMissionHostState(state, this.config, false)
    await fs.promises.mkdir(path.dirname(this.config.statePath), { recursive: true, mode: 0o700 })
    const temporaryPath = `${this.config.statePath}.${process.pid}.${randomUUID()}.tmp`
    const body = `${JSON.stringify({ ...state, updatedAt: new Date().toISOString() })}\n`
    await fs.promises.writeFile(temporaryPath, body, { encoding: 'utf8', flag: 'wx', mode: 0o600 })
    await fs.promises.rename(temporaryPath, this.config.statePath)
  }
}

function defaultSleep(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds))
}

async function allocateEmptyGoalWorkspace(config: MissionHostConfig): Promise<string> {
  await fs.promises.mkdir(config.goalsRoot, { recursive: true, mode: 0o700 })
  const rootStat = await fs.promises.lstat(config.goalsRoot)
  if (
    !rootStat.isDirectory() ||
    rootStat.isSymbolicLink() ||
    (process.platform !== 'win32' && (rootStat.mode & 0o022) !== 0)
  ) {
    throw new Error('RH Goal workspaces root must be one non-symlinked, non-group/world-writable directory')
  }
  const realGoalsRoot = await fs.promises.realpath(config.goalsRoot)
  const realMissionWorkspace = await fs.promises.realpath(config.missionWorkspaceRoot)
  if (
    pathKey(realGoalsRoot) === pathKey(realMissionWorkspace) ||
    pathIsStrictlyWithin(realGoalsRoot, realMissionWorkspace) ||
    pathIsStrictlyWithin(realMissionWorkspace, realGoalsRoot)
  ) {
    throw new Error('RH Goal workspaces root must be separate from the bridge-only Mission workspace')
  }
  const reservedTemp = path.join(config.goalsRoot, 'temp')
  await fs.promises.mkdir(reservedTemp, { recursive: true, mode: 0o700 })
  const tempStat = await fs.promises.lstat(reservedTemp)
  const realReservedTemp = await fs.promises.realpath(reservedTemp)
  if (
    !tempStat.isDirectory() ||
    tempStat.isSymbolicLink() ||
    (process.platform !== 'win32' && (tempStat.mode & 0o022) !== 0) ||
    pathKey(path.dirname(realReservedTemp)) !== pathKey(realGoalsRoot) ||
    pathKey(realReservedTemp) === pathKey(realMissionWorkspace)
  ) {
    throw new Error('RH Goal workspaces temp must be one ordinary private reserved sibling directory')
  }
  const workspaceRoot = path.join(config.goalsRoot, `epoch-${randomUUID()}`)
  await fs.promises.mkdir(workspaceRoot, { recursive: false, mode: 0o700 })
  if ((await fs.promises.readdir(workspaceRoot)).length !== 0) {
    throw new Error('new RH Goal workspace was not empty')
  }
  return workspaceRoot
}

async function requireFreshGoalWorkspace(config: MissionHostConfig, workspaceRoot: string): Promise<void> {
  if (
    !path.isAbsolute(workspaceRoot) ||
    pathKey(path.dirname(workspaceRoot)) !== pathKey(config.goalsRoot) ||
    pathKey(workspaceRoot) === pathKey(config.missionWorkspaceRoot)
  ) {
    throw new Error('RH Goal workspace must be one direct child of the configured Goal workspaces root')
  }
  const stat = await fs.promises.lstat(workspaceRoot)
  if (
    !stat.isDirectory() ||
    stat.isSymbolicLink() ||
    (process.platform !== 'win32' && (stat.mode & 0o022) !== 0)
  ) {
    throw new Error('RH Goal workspace must be one non-symlinked, non-group/world-writable directory')
  }
  const realWorkspace = await fs.promises.realpath(workspaceRoot)
  const realGoalsRoot = await fs.promises.realpath(config.goalsRoot)
  const realMissionWorkspace = await fs.promises.realpath(config.missionWorkspaceRoot)
  const reservedTemp = path.join(config.goalsRoot, 'temp')
  const tempStat = await fs.promises.lstat(reservedTemp)
  const realReservedTemp = await fs.promises.realpath(reservedTemp)
  if (
    !pathIsStrictlyWithin(realWorkspace, realGoalsRoot) ||
    pathKey(realWorkspace) === pathKey(realMissionWorkspace) ||
    pathIsStrictlyWithin(realWorkspace, realMissionWorkspace)
  ) {
    throw new Error('RH Goal workspace resolved outside its isolated Goal root')
  }
  if (
    !tempStat.isDirectory() ||
    tempStat.isSymbolicLink() ||
    (process.platform !== 'win32' && (tempStat.mode & 0o022) !== 0) ||
    pathKey(path.dirname(realReservedTemp)) !== pathKey(realGoalsRoot) ||
    pathKey(realReservedTemp) === pathKey(realWorkspace)
  ) {
    throw new Error('RH Goal workspaces temp is not the required private reserved sibling')
  }
  if ((await fs.promises.readdir(workspaceRoot)).length !== 0) {
    throw new Error('RH Goal workspace must be empty before a fresh boundary starts')
  }
}

function safeDynamicToolFailure(
  error: unknown,
  stage?: 'successor_owner_open',
): DynamicToolCallResult {
  const detail = stage
    ? error instanceof MissionBridgeError
      ? {
          type: error.name,
          message: error.message,
          stage,
          exit_code: error.exitCode,
          owner_error_count: error.ownerErrors.length,
        }
      : {
          type: 'MissionHostError',
          message: 'RH Mission successor owner open failed',
          stage,
        }
    : error instanceof MissionBridgeError
      ? { type: error.name, message: error.message, owner_errors: error.ownerErrors }
      : { type: 'MissionHostError', message: error instanceof Error ? error.message : String(error) }
  return {
    success: false,
    contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'error', error: detail }) }],
  }
}

function successorOwnerOpenDiagnostic(error: unknown): SuccessorOwnerOpenDiagnostic {
  return {
    event: 'rh_mission_host.successor_owner_open_failed',
    stage: 'successor_owner_open',
    error_type: error instanceof MissionBridgeError ? 'MissionBridgeError' : 'MissionHostError',
    bridge_exit_code: error instanceof MissionBridgeError ? error.exitCode : null,
    owner_error_count: error instanceof MissionBridgeError ? error.ownerErrors.length : null,
  }
}

const defaultHostDiagnosticSink: HostDiagnosticSink = (diagnostic) => {
  process.stderr.write(`${JSON.stringify({ status: 'diagnostic', diagnostic })}\n`)
}

function checkpointFromCall(
  request: unknown,
  result: JsonObject,
  threadId: string,
): ContinuityState | null {
  if (!isRecord(request) || request.operation !== 'checkpoint' || !isRecord(request.input)) {
    return null
  }
  if (result.status !== 'completed' || result.operation !== 'checkpoint' || !isRecord(result.result)) {
    return null
  }
  const handle = requiredText(result.result.record_handle, 'checkpoint result.record_handle')
  const disposition = requiredText(request.input.disposition, 'checkpoint input.disposition')
  return { kind: 'checkpoint', handle, disposition, epochThreadId: threadId }
}

function operationalContinuity(active: ActiveEpochState): ContinuityState | null {
  if (
    active.operational.checkpointHandle &&
    active.operational.checkpointDisposition &&
    active.operational.checkpointEventOrdinal
  ) {
    return {
      kind: 'checkpoint',
      handle: active.operational.checkpointHandle,
      disposition: active.operational.checkpointDisposition,
      epochThreadId: active.threadId,
    }
  }
  if (
    active.role === 'fresh_successor' &&
    active.openingDisposition === 'stop' &&
    active.executiveEpochHandle
  ) {
    return {
      kind: 'executive_epoch',
      handle: active.executiveEpochHandle,
      disposition: 'stop',
      epochThreadId: active.threadId,
    }
  }
  return null
}

function reconstructionHasExactContinuity(reconstruction: JsonObject, continuity: ContinuityState): boolean {
  const head = reconstruction.continuity_head
  if (!isRecord(head)) {
    return false
  }
  const match = /^ctxh1\/evidence\/([^/]+)\/([1-9][0-9]*)\/([0-9a-f]{64})$/.exec(continuity.handle)
  if (!match) {
    return false
  }
  const expectedKind = continuity.kind === 'checkpoint' ? 'continuation_checkpoint' : continuity.kind
  return head.kind === expectedKind && head.identity === match[1] && head.revision === Number(match[2])
}

function ownerOpenHeadAfterFailure(
  reconstruction: JsonObject,
  predecessor: ContinuityState | null,
  config: MissionHostConfig,
): OwnerOpenHeadAfterFailure {
  if (!predecessor) {
    return { status: 'ambiguous' }
  }
  const predecessorHandle = parseContinuityHandle(predecessor.handle)
  const head = reconstruction.continuity_head
  if (!predecessorHandle || !isRecord(head)) {
    return { status: 'ambiguous' }
  }

  const closedCurrentHead =
    exactKeys(head, [
      'digest_sha256',
      'head_role',
      'identity',
      'kind',
      'owner',
      'project_id',
      'revision',
      'root_identity',
    ]) &&
    head.owner === 'executive_continuity' &&
    head.head_role === 'current' &&
    head.project_id === config.projectId &&
    typeof head.digest_sha256 === 'string' &&
    /^[0-9a-f]{64}$/.test(head.digest_sha256) &&
    typeof head.root_identity === 'string' &&
    /^[0-9a-f]{64}$/.test(head.root_identity)
  const noOwnerEffects =
    reconstruction.canonical_effect === 'none' &&
    reconstruction.mathematical_effect === 'none' &&
    reconstruction.strategy_effect === 'none'

  const expectedPredecessorKind =
    predecessor.kind === 'checkpoint'
      ? 'continuation_checkpoint'
      : predecessor.kind === 'failed_epoch'
        ? 'failed_executive_epoch'
        : 'executive_epoch'
  if (
    head.kind === expectedPredecessorKind &&
    head.identity === predecessorHandle.identity &&
    head.revision === predecessorHandle.revision
  ) {
    const projection =
      predecessor.kind === 'failed_epoch'
        ? reconstruction.failed_epoch_interval
        : predecessor.kind === 'checkpoint'
          ? reconstruction.current_checkpoint
          : null
    const reference = isRecord(projection) ? projection.reference : null
    if (
      !closedCurrentHead ||
      !isRecord(projection) ||
      !exactKeys(projection, ['document', 'record_handle', 'reference']) ||
      projection.record_handle !== predecessor.handle ||
      !isRecord(reference) ||
      !exactKeys(reference, [
        'digest_sha256',
        'head_role',
        'identity',
        'kind',
        'owner',
        'project_id',
        'revision',
        'root_identity',
      ]) ||
      reference.kind !== expectedPredecessorKind ||
      reference.identity !== predecessorHandle.identity ||
      reference.revision !== predecessorHandle.revision ||
      reference.digest_sha256 !== head.digest_sha256 ||
      reference.head_role !== head.head_role ||
      reference.owner !== head.owner ||
      reference.project_id !== head.project_id ||
      reference.root_identity !== head.root_identity ||
      !isRecord(projection.document) ||
      projection.document.kind !== expectedPredecessorKind ||
      projection.document.continuity_evidence_id !== predecessorHandle.identity ||
      projection.document.continuity_revision !== predecessorHandle.revision ||
      (predecessor.kind === 'failed_epoch' &&
        (reconstruction.current_checkpoint !== null ||
          !noOwnerEffects ||
          projection.document.canonical_effect !== 'none' ||
          projection.document.mathematical_effect !== 'none' ||
          !Array.isArray(projection.document.committed_material_references) ||
          projection.document.committed_material_references.length !== 0))
    ) {
      return { status: 'ambiguous' }
    }
    return { status: 'unchanged' }
  }

  if (
    closedCurrentHead &&
    noOwnerEffects &&
    head.kind === 'executive_epoch' &&
    head.identity === predecessorHandle.identity &&
    head.revision === predecessorHandle.revision + 1 &&
    reconstruction.failed_epoch_interval === null &&
    reconstruction.current_checkpoint === null
  ) {
    return {
      status: 'advanced',
      identity: predecessorHandle.identity,
      revision: predecessorHandle.revision + 1,
    }
  }
  return { status: 'ambiguous' }
}

function ownerCommittedCheckpointFromIntent(
  reconstruction: JsonObject,
  active: ActiveEpochState,
): ContinuityState | null {
  const intent = active.operational.checkpointIntent
  if (intent === null) {
    return null
  }
  const head = reconstruction.continuity_head
  if (!isRecord(head) || head.kind !== 'continuation_checkpoint') {
    return null
  }
  const current = reconstruction.current_checkpoint
  if (!isRecord(current) || !exactKeys(current, ['record_handle', 'reference', 'document'])) {
    throw new Error('Mission reconstruction omitted the exact current checkpoint projection')
  }
  const handle = requiredText(current.record_handle, 'current_checkpoint.record_handle')
  const match = /^ctxh1\/evidence\/([^/]+)\/([1-9][0-9]*)\/([0-9a-f]{64})$/.exec(handle)
  const reference = current.reference
  const document = current.document
  if (!match || !isRecord(reference) || !isRecord(document) || !isRecord(document.terminal_fact)) {
    throw new Error('Mission reconstruction current checkpoint has the wrong exact owner shape')
  }
  const revision = Number(match[2])
  if (
    reference.kind !== 'continuation_checkpoint' ||
    reference.identity !== match[1] ||
    reference.revision !== revision ||
    head.identity !== match[1] ||
    head.revision !== revision ||
    document.kind !== 'continuation_checkpoint' ||
    document.continuity_evidence_id !== match[1] ||
    document.continuity_revision !== revision ||
    document.executive_epoch_id !== active.executiveEpochId ||
    document.terminal_fact.disposition !== intent.disposition
  ) {
    throw new Error('Mission reconstruction checkpoint differs from the persisted Executive Epoch intent')
  }
  return {
    kind: 'checkpoint',
    handle,
    disposition: intent.disposition,
    epochThreadId: active.threadId,
  }
}

type OwnerCommittedFailedEpoch = Readonly<{
  continuity: ContinuityState
  reason: GoalEpochStopReason | typeof USAGE_LIMITED_REASON
}>

type PersistedEpochReconciliationResult =
  | Readonly<{ status: 'ready'; reconstruction: JsonObject }>
  | Readonly<{ status: 'usage_limited'; reconstruction: JsonObject }>

function ownerCommittedFailedEpochFromActive(
  reconstruction: JsonObject,
  active: ActiveEpochState,
  config: MissionHostConfig,
  requireExactEmptyIncident: boolean,
): OwnerCommittedFailedEpoch | null {
  const head = reconstruction.continuity_head
  if (!isRecord(head) || head.kind !== 'failed_executive_epoch') {
    return null
  }
  const interval = reconstruction.failed_epoch_interval
  if (!isRecord(interval) || !exactKeys(interval, ['document', 'record_handle', 'reference'])) {
    throw new Error('Mission reconstruction omitted the exact failed Executive Epoch interval')
  }
  const reference = interval.reference
  const document = interval.document
  const handle = typeof interval.record_handle === 'string' ? interval.record_handle : ''
  const parsedHandle = parseContinuityHandle(handle)
  if (
    !isRecord(reference) ||
    !isRecord(document) ||
    parsedHandle === null ||
    !exactKeys(reference, [
      'digest_sha256',
      'head_role',
      'identity',
      'kind',
      'owner',
      'project_id',
      'revision',
      'root_identity',
    ]) ||
    !exactKeys(document, [
      'canonical_effect',
      'committed_material_references',
      'continuity_evidence_id',
      'continuity_revision',
      'correction_eligible',
      'executive_epoch_id',
      'executive_epoch_record_sha256',
      'failed_at',
      'failure_reason',
      'failure_stage',
      'interval_opened_at',
      'kind',
      'last_valid_checkpoint',
      'mathematical_effect',
      'mission_bundle_sha256',
      'mission_id',
      'mission_revision',
      'project_id',
      'qualification_consequence',
      'schema_version',
      'store_preconditions',
      'terminal_scope',
    ])
  ) {
    throw new Error('Mission reconstruction failed Executive Epoch has the wrong closed owner shape')
  }
  const reason = document.failure_reason
  const continuityHandles =
    typeof active.executiveEpochHandle === 'string'
      ? active.predecessorCheckpointHandle === null
        ? [active.executiveEpochHandle, handle]
        : [active.predecessorCheckpointHandle, active.executiveEpochHandle, handle]
      : []
  if (
    !exactKeys(head, [
      'digest_sha256',
      'head_role',
      'identity',
      'kind',
      'owner',
      'project_id',
      'revision',
      'root_identity',
    ]) ||
    Object.keys(reference).some((key) => reference[key] !== head[key]) ||
    reference.kind !== 'failed_executive_epoch' ||
    reference.owner !== 'executive_continuity' ||
    reference.head_role !== 'current' ||
    reference.project_id !== config.projectId ||
    typeof reference.identity !== 'string' ||
    !reference.identity ||
    !Number.isSafeInteger(reference.revision) ||
    (reference.revision as number) <= 0 ||
    typeof reference.digest_sha256 !== 'string' ||
    !/^[0-9a-f]{64}$/.test(reference.digest_sha256) ||
    parsedHandle.identity !== reference.identity ||
    parsedHandle.revision !== reference.revision ||
    typeof reason !== 'string' ||
    (reason !== USAGE_LIMITED_REASON && !GOAL_STOP_REASONS.has(reason as GoalEpochStopReason)) ||
    document.schema_version !== 1 ||
    document.kind !== 'failed_executive_epoch' ||
    document.continuity_evidence_id !== reference.identity ||
    document.continuity_revision !== reference.revision ||
    document.executive_epoch_id !== active.executiveEpochId ||
    document.mission_id !== config.missionId ||
    document.project_id !== config.projectId ||
    document.failure_stage !== 'goal_runtime' ||
    document.terminal_scope !== 'executive_epoch_local' ||
    document.qualification_consequence !== 'epoch_not_checkpointed' ||
    document.canonical_effect !== 'none' ||
    document.mathematical_effect !== 'none' ||
    reconstruction.canonical_effect !== 'none' ||
    reconstruction.mathematical_effect !== 'none' ||
    reconstruction.current_checkpoint !== null ||
    !active.executiveEpochHandle ||
    !handlesFormExactContinuitySequence(continuityHandles)
  ) {
    throw new Error('Mission owner failed continuity differs from the persisted active Executive Epoch')
  }
  if (
    reason === USAGE_LIMITED_REASON &&
    (document.correction_eligible !== true ||
      document.last_valid_checkpoint !== null ||
      !Array.isArray(document.committed_material_references) ||
      document.committed_material_references.length !== 0 ||
      reconstruction.strategy_effect !== 'none' ||
      !activeEpochHasNoResearchMaterial(active))
  ) {
    throw new Error('Mission owner usage-limited interval contains an unsupported semantic or material effect')
  }
  if (
    requireExactEmptyIncident &&
    (reason !== 'dead_runner_recovery' ||
      !handleHasRevision(handle, 6) ||
      document.correction_eligible !== true ||
      document.last_valid_checkpoint !== null ||
      !Array.isArray(document.committed_material_references) ||
      document.committed_material_references.length !== 0 ||
      reconstruction.strategy_effect !== 'none' ||
      !activeEpochHasNoResearchMaterial(active))
  ) {
    throw new Error('Mission owner failed 2ce9 interval contains an unsupported semantic or material effect')
  }
  return {
    continuity: {
      kind: 'failed_epoch',
      handle,
      disposition: null,
      epochThreadId: active.threadId,
    },
    reason: reason as GoalEpochStopReason | typeof USAGE_LIMITED_REASON,
  }
}

export class MissionHost {
  private state: MissionHostState | null = null
  private bridge: MissionOwnerBridge | null
  private pendingStart: PendingEpochStart | null = null
  private pendingCheckpoint: ContinuityState | null = null
  private activeEpoch: ActiveEpochState | null = null
  private activeBoundary: CodexEpochBoundary | null = null
  private recoveringCommittedContinuity = false
  private successorOwnerOpenFatal: Error | null = null

  constructor(
    private readonly config: MissionHostConfig,
    private readonly bridgeSource: MissionOwnerBridge | MissionOwnerBridgeFactory,
    private readonly boundaryFactory: CodexEpochBoundaryFactory,
    private readonly stateStore: MissionHostStateStore = new JsonMissionHostStateStore(config),
    private readonly sleep: Sleep = defaultSleep,
    private readonly allocateGoalWorkspace: GoalWorkspaceAllocator = () => allocateEmptyGoalWorkspace(config),
    private readonly verifyReleaseCompatibility: ReleaseCompatibilityVerifier = verifyCompatiblePredecessorRelease,
    private readonly diagnosticSink: HostDiagnosticSink = defaultHostDiagnosticSink,
  ) {
    this.bridge = typeof bridgeSource === 'function' ? null : bridgeSource
  }

  private requireState(): MissionHostState {
    if (!this.state) {
      throw new Error('RH Mission Host state is unavailable before run()')
    }
    return this.state
  }

  private bindBridge(qualificationId: string): void {
    if (typeof this.bridgeSource === 'function') {
      this.bridge = this.bridgeSource(qualificationId)
    }
    if (!this.bridge) {
      throw new Error('RH Mission owner bridge was not constructed from persisted qualification identity')
    }
  }

  private requireBridge(): MissionOwnerBridge {
    if (!this.bridge) {
      throw new Error('RH Mission owner bridge is unavailable before persisted state is loaded')
    }
    return this.bridge
  }

  private async saveState(): Promise<void> {
    const state = this.requireState()
    state.updatedAt = new Date().toISOString()
    await this.stateStore.save(state)
  }

  private async adoptCompatibleRelease(
    compatibility: CompatiblePredecessorRelease,
    sourceActiveEpochThreadId: string | null,
    reconstruction: JsonObject,
  ): Promise<void> {
    const state = this.requireState()
    const priorTransitions = state.releaseTransitions ?? []
    const supportedProvisionalState =
      (state.schemaVersion === LEGACY_HOST_STATE_SCHEMA_VERSION &&
        state.releaseSha === PROVISIONAL_V1_PREDECESSOR_RELEASE_SHA &&
        priorTransitions.length === 0) ||
      (state.schemaVersion === HOST_STATE_SCHEMA_VERSION &&
        state.releaseSha === PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA &&
        priorTransitions.length === 1)
    if (
      !supportedProvisionalState ||
      state.releaseSha !== compatibility.fromReleaseSha ||
      compatibility.toReleaseSha !== this.config.releaseSha ||
      state.activeEpoch !== null
    ) {
      throw new Error('RH Mission Host cannot adopt a release before provisional reconciliation is complete')
    }
    const adoptionCompatibility = this.verifyReleaseCompatibility(this.config, state.releaseSha)
    if (
      adoptionCompatibility.toReleaseSha !== compatibility.toReleaseSha ||
      adoptionCompatibility.compatibilityDigest !== compatibility.compatibilityDigest
    ) {
      throw new Error('RH Mission Host release compatibility changed during provisional reconciliation')
    }
    this.assertReconstructionConsistent(reconstruction)
    const reconciledContinuity = state.continuity
      ? { kind: state.continuity.kind, handle: state.continuity.handle }
      : null
    const transitionedAt = new Date().toISOString()
    const adopted: MissionHostState = {
      ...state,
      schemaVersion: HOST_STATE_SCHEMA_VERSION,
      releaseSha: compatibility.toReleaseSha,
      releaseTransitions: [
        ...priorTransitions,
        {
          fromReleaseSha: compatibility.fromReleaseSha,
          toReleaseSha: compatibility.toReleaseSha,
          sourceActiveEpochThreadId,
          reconciledContinuity,
          compatibilityDigest: compatibility.compatibilityDigest,
          transitionedAt,
        },
      ],
      ...([PROVISIONAL_V2_PREDECESSOR_RELEASE_SHA, PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA].includes(
        compatibility.toReleaseSha,
      )
        ? {}
        : { recoveryTerminalFailure: null }),
      updatedAt: transitionedAt,
    }
    await this.stateStore.save(adopted)
    this.state = adopted
  }

  private isContextualRecoveryReplacement(
    active: ActiveEpochState | null,
    state = this.requireState(),
  ): active is ActiveEpochState {
    if (!active) {
      return false
    }
    const transitions = state.releaseTransitions ?? []
    const latestFailed = transitions.at(-1)?.reconciledContinuity
    return (
      transitions.length === 3 &&
      state.recoveryTerminalFailure === null &&
      state.completedEpochReceipts.length === 0 &&
      latestFailed?.kind === 'failed_epoch' &&
      active.role === 'fresh_successor' &&
      active.predecessorCheckpointHandle === latestFailed.handle
    )
  }

  private contextualRecoveryFailure(
    state: MissionHostState,
    active: ActiveEpochState,
    reason: GoalEpochStopReason,
  ): RecoveryTerminalFailureState | null {
    if (!this.isContextualRecoveryReplacement(active, state)) {
      return null
    }
    const sourceContinuityHandle = state.releaseTransitions!.at(-1)!.reconciledContinuity!.handle
    let ownerFailedContinuityHandle: string | null = null
    if (state.continuity?.epochThreadId === active.threadId) {
      if (state.continuity.kind !== 'failed_epoch') {
        throw new Error('contextual recovery replacement failed without one owner failed continuity')
      }
      ownerFailedContinuityHandle = state.continuity.handle
    } else if (active.executiveEpochHandle !== null) {
      throw new Error('contextual recovery replacement owner interval remained unterminated')
    }
    return {
      sourceContinuityHandle,
      replacementThreadId: active.threadId,
      reason,
      ownerFailedContinuityHandle,
    }
  }

  private async reconcileAndAdoptPinnedV3Incident(
    compatibility: CompatiblePredecessorRelease,
    reconstruction: JsonObject,
  ): Promise<JsonObject> {
    const state = this.requireState()
    assertMissionHostState(state, this.config, false)
    const active = state.activeEpoch
    if (
      state.releaseSha !== PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA ||
      state.releaseTransitions?.length !== 2 ||
      !active ||
      compatibility.fromReleaseSha !== PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA ||
      compatibility.toReleaseSha !== this.config.releaseSha
    ) {
      throw new Error('RH Mission Host repair release requires the exact active 2ce9 incident')
    }
    const ownerFailure = ownerCommittedFailedEpochFromActive(
      reconstruction,
      active,
      this.config,
      true,
    )
    if (!ownerFailure) {
      throw new Error('RH Mission Host 2ce9 incident lacks the exact owner revision-6 failed interval')
    }

    this.activeEpoch = active
    await this.withBoundaryInstance(active.workspaceRoot, async (boundary) => {
      this.recoveringCommittedContinuity = true
      try {
        const stopped = await boundary.stopBoundedGoalEpoch(active.threadId, 'dead_runner_recovery', {
          phase: active.phase,
          expectedObjective: active.objective,
          expectedTokenBudget: active.tokenBudget,
        })
        assertVerifiedDeadRunnerCleanup(stopped, active)
      } finally {
        this.recoveringCommittedContinuity = false
      }
    })

    const verifiedReconstruction = await this.requireBridge().reconstruct('host')
    const verifiedOwnerFailure = ownerCommittedFailedEpochFromActive(
      verifiedReconstruction,
      active,
      this.config,
      true,
    )
    if (
      !verifiedOwnerFailure ||
      verifiedOwnerFailure.continuity.handle !== ownerFailure.continuity.handle ||
      verifiedOwnerFailure.reason !== ownerFailure.reason
    ) {
      throw new Error('Mission owner failed continuity changed during exact 2ce9 Goal cleanup')
    }
    const adoptionCompatibility = this.verifyReleaseCompatibility(this.config, state.releaseSha)
    if (
      adoptionCompatibility.fromReleaseSha !== compatibility.fromReleaseSha ||
      adoptionCompatibility.toReleaseSha !== compatibility.toReleaseSha ||
      adoptionCompatibility.compatibilityDigest !== compatibility.compatibilityDigest
    ) {
      throw new Error('RH Mission Host release compatibility changed during exact 2ce9 reconciliation')
    }

    const transitionedAt = new Date().toISOString()
    const adopted: MissionHostState = {
      ...state,
      releaseSha: compatibility.toReleaseSha,
      activeEpoch: null,
      continuity: verifiedOwnerFailure.continuity,
      releaseTransitions: [
        ...state.releaseTransitions,
        {
          fromReleaseSha: compatibility.fromReleaseSha,
          toReleaseSha: compatibility.toReleaseSha,
          sourceActiveEpochThreadId: active.threadId,
          reconciledContinuity: {
            kind: verifiedOwnerFailure.continuity.kind,
            handle: verifiedOwnerFailure.continuity.handle,
          },
          compatibilityDigest: compatibility.compatibilityDigest,
          transitionedAt,
        },
      ],
      recoveryTerminalFailure: null,
      updatedAt: transitionedAt,
    }
    await this.stateStore.save(adopted)
    this.state = adopted
    this.activeEpoch = null
    this.pendingCheckpoint = null
    return verifiedReconstruction
  }

  private recoverySuccessorReceipt(): CompletedEpochReceipt | null {
    const state = this.requireState()
    const transition = state.releaseTransitions?.at(-1)
    const failed = transition?.reconciledContinuity
    if (!failed || failed.kind !== 'failed_epoch') {
      return null
    }
    const directReceipts = state.completedEpochReceipts.filter(
      (receipt) => receipt.role === 'fresh_successor' && receipt.predecessorCheckpointHandle === failed.handle,
    )
    if (directReceipts.length > 1) {
      throw new Error('RH Mission Host recovery successor boundary contains duplicate direct receipts')
    }
    const receipt = directReceipts[0]
    if (!receipt) {
      return null
    }
    if (
      state.completedEpochReceipts.at(-1)?.threadId !== receipt.threadId ||
      state.continuity?.handle !== receipt.ownerContinuityHandle ||
      state.continuity.epochThreadId !== receipt.threadId
    ) {
      throw new Error('RH Mission Host recovery successor boundary was crossed or lost exact continuity')
    }
    return receipt
  }

  private callbacks(): CodexEpochBoundaryCallbacks {
    return {
      onDynamicToolCall: (call) => this.onDynamicToolCall(call),
      onNativeMaterialObserved: (observation) => this.onNativeMaterialObserved(observation),
      onGoalTermination: (context) => this.onGoalTermination(context),
      onMissionFence: (context) => this.onMissionFence(context),
      onEpochIdentityMaterialized: (identity) => this.onEpochIdentityMaterialized(identity),
    }
  }

  private createBoundary(workspaceRoot: string): CodexEpochBoundary {
    if (this.activeBoundary) {
      throw new Error('RH Mission Host cannot compose two live Codex epoch boundaries')
    }
    const boundary = this.boundaryFactory.create(workspaceRoot, this.callbacks())
    this.activeBoundary = boundary
    return boundary
  }

  private requireBoundary(): CodexEpochBoundary {
    if (!this.activeBoundary) {
      throw new Error('RH Mission Host has no active Codex epoch boundary')
    }
    return this.activeBoundary
  }

  private async withBoundaryInstance<T>(
    workspaceRoot: string,
    operation: (boundary: CodexEpochBoundary) => Promise<T>,
  ): Promise<T> {
    const boundary = this.createBoundary(workspaceRoot)
    let result: T | undefined
    let failure: unknown
    let failed = false
    try {
      await boundary.start()
      result = await operation(boundary)
    } catch (error) {
      failed = true
      failure = error
    }
    try {
      await boundary.stop()
    } catch (error) {
      failure = failed
        ? new AggregateError([failure, error], 'RH Mission epoch failed and its boundary did not stop cleanly')
        : error
      failed = true
    } finally {
      if (this.activeBoundary === boundary) {
        this.activeBoundary = null
      }
    }
    if (failed) {
      throw failure
    }
    return result as T
  }

  private activeBinding(): ExecutiveEpochBinding {
    const active = this.activeEpoch
    if (!active?.executiveEpochHandle) {
      throw new Error('RH Mission owner callback has no active Executive Epoch binding')
    }
    return {
      role: active.role,
      rootThreadId: active.threadId,
      executiveEpochHandle: active.executiveEpochHandle,
    }
  }

  private classifyNativeAssignment(observation: GoalEpochNativeMaterialObservation): NativeRole {
    const matches = (Object.entries(NATIVE_ROLE_MARKERS) as [NativeRole, string][]).filter(([, marker]) =>
      observation.content.startsWith(marker),
    )
    if (matches.length !== 1) {
      throw new Error('predecessor native assignment must begin with one exact RH role marker')
    }
    return matches[0]![0]
  }

  private registerNativeObservation(
    observation: GoalEpochNativeMaterialObservation,
  ): CapturedObservationState {
    const active = this.activeEpoch
    if (!active || observation.rootThreadId !== active.threadId) {
      throw new Error('native material observation is outside the active Executive Epoch')
    }
    if (
      active.role === 'fresh_successor' &&
      (active.openingDisposition !== 'adopt' && active.openingDisposition !== 'revise' ||
        !active.executiveEpochHandle)
    ) {
      throw new Error('fresh successor native delegation requires prior adopt or revise authority')
    }
    if (
      observation.depth !== 1 ||
      observation.parentThreadId !== active.threadId ||
      observation.childThreadId === active.threadId
    ) {
      throw new Error('predecessor native material must belong to one direct child')
    }
    const contentSha256 = createHash('sha256').update(observation.content, 'utf8').digest('hex')
    const existingChild = active.operational.nativeChildren.find(
      (child) => child.childThreadId === observation.childThreadId,
    )
    if (observation.materialKind === 'assignment') {
      const role = this.classifyNativeAssignment(observation)
      if (existingChild) {
        const existing = existingChild.assignment
        if (
          existingChild.role !== role ||
          existing.observationId !== observation.observationId ||
          existing.contentSha256 !== contentSha256 ||
          existing.eventOrdinal !== observation.observedAtEventOrdinal
        ) {
          throw new Error('research child emitted a different or additional native assignment')
        }
        return existing
      }
      if (active.operational.nativeChildren.some((child) => child.role === role)) {
        throw new Error(`research executive assigned the ${role} native role more than once`)
      }
      const assignment = {
        observationId: observation.observationId,
        contentSha256,
        ownerCaptureHandle: null,
        eventOrdinal: observation.observedAtEventOrdinal,
      }
      active.operational.nativeChildren.push({
        childThreadId: observation.childThreadId,
        role,
        assignment,
        output: null,
        interpretationHandle: null,
        interpretationEventOrdinal: null,
      })
      return assignment
    }
    if (!existingChild) {
      throw new Error('research native output arrived before one classified assignment')
    }
    if (existingChild.output) {
      if (
        existingChild.output.observationId !== observation.observationId ||
        existingChild.output.contentSha256 !== contentSha256 ||
        existingChild.output.eventOrdinal !== observation.observedAtEventOrdinal
      ) {
        throw new Error('research child emitted a different or additional native output')
      }
      return existingChild.output
    }
    existingChild.output = {
      observationId: observation.observationId,
      contentSha256,
      ownerCaptureHandle: null,
      eventOrdinal: observation.observedAtEventOrdinal,
    }
    return existingChild.output
  }

  private assertNativeCompletionContract(role: ExecutiveRole, observed: GoalEpochState): void {
    const active = this.activeEpoch
    if (!active) {
      throw new Error('native completion cannot be checked without an active epoch')
    }
    const stop = role === 'fresh_successor' && active.openingDisposition === 'stop'
    if (stop) {
      if (
        active.operational.nativeChildren.length !== 0 ||
        observed.nativeDelegations.length !== 0 ||
        observed.nativeMaterialObservations.length !== 0
      ) {
        throw new Error('stopped fresh successor must contain zero native delegations')
      }
      return
    }

    const assignedRoles = new Set(active.operational.nativeChildren.map((child) => child.role))
    if (
      observed.nativeDelegations.length !== 2 ||
      active.operational.nativeChildren.length !== 2 ||
      assignedRoles.size !== 2 ||
      !assignedRoles.has('constructive') ||
      !assignedRoles.has('hostile')
    ) {
      throw new Error('research completion requires exactly one constructive and one hostile direct child')
    }
    const receipts = new Map(observed.nativeMaterialObservations.map((item) => [item.observationId, item]))
    const expectedObservationIds = new Set<string>()
    for (const delegation of observed.nativeDelegations) {
      const child = active.operational.nativeChildren.find(
        (candidate) => candidate.childThreadId === delegation.childThreadId,
      )
      if (
        !child ||
        !child.output ||
        !child.assignment.ownerCaptureHandle ||
        !child.output.ownerCaptureHandle ||
        delegation.parentThreadId !== this.activeEpoch?.threadId ||
        delegation.depth !== 1 ||
        delegation.terminalStatus !== 'completed' ||
        delegation.completedAt === null ||
        delegation.completionEventOrdinal === null ||
        delegation.outputSha256 === null ||
        delegation.assignmentObservationIds.length !== 1 ||
        delegation.outputObservationIds.length !== 1
      ) {
        throw new Error('predecessor native delegation is incomplete or not one direct completed child')
      }
      const assignmentId = delegation.assignmentObservationIds[0]!
      const outputId = delegation.outputObservationIds[0]!
      const assignment = receipts.get(assignmentId)
      const output = receipts.get(outputId)
      if (
        expectedObservationIds.has(assignmentId) ||
        expectedObservationIds.has(outputId) ||
        assignment?.materialKind !== 'assignment' ||
        output?.materialKind !== 'output' ||
        assignment.childThreadId !== delegation.childThreadId ||
        output.childThreadId !== delegation.childThreadId ||
        assignment.contentSha256 !== child.assignment.contentSha256 ||
        output.contentSha256 !== child.output.contentSha256 ||
        assignment.observedAtEventOrdinal !== child.assignment.eventOrdinal ||
        output.observedAtEventOrdinal !== child.output.eventOrdinal ||
        assignment.custodyStatus !== 'delivered' ||
        output.custodyStatus !== 'delivered'
      ) {
        throw new Error('research native delegation lacks one exact owner-captured assignment and output')
      }
      expectedObservationIds.add(assignmentId)
      expectedObservationIds.add(outputId)
    }
    if (
      observed.nativeMaterialObservations.length !== 4 ||
      receipts.size !== 4 ||
      expectedObservationIds.size !== 4 ||
      [...receipts.keys()].some((observationId) => !expectedObservationIds.has(observationId))
    ) {
      throw new Error('research completion requires exactly one assignment and one output observation per child')
    }
  }

  private assertCausalCompletionContract(active: ActiveEpochState, continuity: ContinuityState): void {
    if (active.role === 'fresh_successor' && active.openingDisposition === 'stop') {
      if (
        active.operational.strategyHandle !== null ||
        active.operational.checkpointHandle !== null ||
        continuity.kind !== 'executive_epoch' ||
        continuity.handle !== active.executiveEpochHandle ||
        continuity.disposition !== 'stop'
      ) {
        throw new Error('stopped successor cannot carry research semantics or checkpoint continuity')
      }
      return
    }
    const children = active.operational.nativeChildren
    const interpretationOrdinals = children.map((child) => child.interpretationEventOrdinal)
    if (
      children.length !== 2 ||
      children.some(
        (child) =>
          !child.output?.ownerCaptureHandle ||
          !child.interpretationHandle ||
          !child.interpretationEventOrdinal ||
          child.interpretationEventOrdinal <= child.output.eventOrdinal,
      ) ||
      new Set(children.map((child) => child.interpretationHandle)).size !== 2 ||
      !active.operational.strategyHandle ||
      !active.operational.strategyEventOrdinal ||
      active.operational.strategyEventOrdinal <= Math.max(...interpretationOrdinals.map((item) => item ?? 0)) ||
      !active.operational.checkpointHandle ||
      !active.operational.checkpointEventOrdinal ||
      active.operational.checkpointEventOrdinal <= active.operational.strategyEventOrdinal ||
      continuity.kind !== 'checkpoint' ||
      continuity.handle !== active.operational.checkpointHandle ||
      continuity.disposition !== active.operational.checkpointDisposition
    ) {
      throw new Error(
        'research completion requires two captured-output interpretations, then a citing Strategy, then a later citing checkpoint',
      )
    }
  }

  private async completedEpochReceipt(
    active: ActiveEpochState,
    finalized: GoalEpochState,
    continuity: ContinuityState,
  ): Promise<CompletedEpochReceipt> {
    if (!active.rootTurnId || !active.executiveEpochHandle || !active.openingDisposition) {
      throw new Error('completed Executive Epoch lacks its exact materialized identity or owner handle')
    }
    if (!finalized.modelAttestation) {
      throw new Error('completed Executive Epoch lacks terminal model attestation')
    }
    const workspaceRealPath = await fs.promises.realpath(active.workspaceRoot)
    const goalsRootRealPath = await fs.promises.realpath(this.config.goalsRoot)
    const receipt: CompletedEpochReceipt = {
      role: active.role,
      threadId: active.threadId,
      rootTurnId: active.rootTurnId,
      sessionId: active.sessionId,
      appServerPid: active.appServerPid,
      openingDisposition: active.openingDisposition,
      predecessorCheckpointHandle: active.predecessorCheckpointHandle,
      executiveEpochHandle: active.executiveEpochHandle,
      workspaceRoot: active.workspaceRoot,
      workspaceRealPath,
      goalsRootRealPath,
      modelAttestation: structuredClone(finalized.modelAttestation),
      nativeDelegationCount: finalized.nativeDelegations.length,
      nativeMaterialObservationCount: finalized.nativeMaterialObservations.length,
      nativeChildren: structuredClone(active.operational.nativeChildren),
      strategyHandle: active.operational.strategyHandle,
      strategyEventOrdinal: active.operational.strategyEventOrdinal,
      checkpointHandle: active.operational.checkpointHandle,
      checkpointEventOrdinal: active.operational.checkpointEventOrdinal,
      ownerContinuityHandle: continuity.handle,
      disposition: continuity.disposition ?? 'stop',
    }
    assertCompletedEpochReceipt(receipt, this.config)
    return receipt
  }

  private assertReconstructionConsistent(reconstruction: JsonObject): void {
    const state = this.requireState()
    if (hasContinuityHead(reconstruction) !== (state.continuity !== null)) {
      throw new Error('Mission owner continuity and Host operational continuity disagree')
    }
  }

  private openInput(active: ActiveEpochState): OpenExecutiveEpochInput {
    if (active.openingDisposition === null) {
      throw new Error('Executive Epoch cannot open before its exact opening disposition is bound')
    }
    return {
      role: active.role,
      openingDisposition: active.openingDisposition,
      rootThreadId: active.threadId,
      objective: active.objective,
      tokenBudget: active.tokenBudget,
      wallClockMs: active.wallClockMs,
      maxConcurrentSubagents: active.maxConcurrentSubagents,
      workspaceRoot: active.workspaceRoot,
      predecessorCheckpointHandle: active.predecessorCheckpointHandle,
    }
  }

  private async openActiveEpoch(
    active: ActiveEpochState,
    expectedOwnerHead?: Readonly<{ identity: string; revision: number }>,
  ): Promise<JsonObject> {
    const openingDisposition = active.openingDisposition
    if (
      openingDisposition === null ||
      (active.role === 'predecessor' && openingDisposition !== 'initial') ||
      (active.role === 'fresh_successor' && !isSuccessorDisposition(openingDisposition))
    ) {
      throw new Error('Executive Epoch opening disposition differs from its role')
    }
    const opened = await this.requireBridge().openExecutiveEpoch(this.openInput(active))
    const executiveEpochHandle = requiredText(
      opened.executive_epoch_handle,
      'open_executive_epoch.executive_epoch_handle',
    )
    const executiveEpochId = requiredText(opened.executive_epoch_id, 'open_executive_epoch.executive_epoch_id')
    if (opened.opening_disposition !== openingDisposition) {
      throw new Error('Mission owner returned a different Executive Epoch opening disposition')
    }
    if (opened.canonical_effect !== 'none') {
      throw new Error('Mission owner Executive Epoch open returned a canonical effect')
    }
    const parsedHandle = parseContinuityHandle(executiveEpochHandle)
    if (
      expectedOwnerHead &&
      (opened.replayed !== true ||
        parsedHandle?.identity !== expectedOwnerHead.identity ||
        parsedHandle.revision !== expectedOwnerHead.revision)
    ) {
      throw new Error('Mission owner replay differs from the reconstructed Executive Epoch head')
    }
    if (active.executiveEpochHandle && active.executiveEpochHandle !== executiveEpochHandle) {
      throw new Error('Mission owner replay returned a different Executive Epoch handle')
    }
    if (active.executiveEpochId && active.executiveEpochId !== executiveEpochId) {
      throw new Error('Mission owner replay returned a different Executive Epoch identity')
    }
    const state = this.requireState()
    const priorExecutiveEpochHandle = active.executiveEpochHandle
    const priorExecutiveEpochId = active.executiveEpochId
    const priorContinuity = structuredClone(state.continuity)
    const priorUpdatedAt = state.updatedAt
    active.executiveEpochHandle = executiveEpochHandle
    active.executiveEpochId = executiveEpochId
    if (active.role === 'fresh_successor' && openingDisposition === 'stop') {
      state.continuity = {
        kind: 'executive_epoch',
        handle: executiveEpochHandle,
        disposition: 'stop',
        epochThreadId: active.threadId,
      }
    }
    try {
      await this.saveState()
    } catch (error) {
      active.executiveEpochHandle = priorExecutiveEpochHandle
      active.executiveEpochId = priorExecutiveEpochId
      state.continuity = priorContinuity
      state.updatedAt = priorUpdatedAt
      throw error
    }
    return opened
  }

  private deferAmbiguousSuccessorOwnerOpen(): void {
    if (this.successorOwnerOpenFatal !== null) {
      return
    }
    const failure = new Error(
      'RH Mission successor owner open outcome is ambiguous and requires restart reconciliation',
    )
    failure.name = 'AmbiguousSuccessorOwnerOpenError'
    this.successorOwnerOpenFatal = failure
  }

  private async reconcileSuccessorOwnerOpenFailure(active: ActiveEpochState): Promise<JsonObject | null> {
    let reconstruction: JsonObject
    try {
      reconstruction = await this.requireBridge().reconstruct('host')
    } catch {
      this.deferAmbiguousSuccessorOwnerOpen()
      return null
    }
    const predecessor = this.requireState().continuity
    if (!predecessor || active.predecessorCheckpointHandle !== predecessor.handle) {
      this.deferAmbiguousSuccessorOwnerOpen()
      return null
    }
    const ownerHead = ownerOpenHeadAfterFailure(reconstruction, predecessor, this.config)
    if (ownerHead.status === 'unchanged') {
      try {
        await this.containActive('boundary_failure')
      } catch {
        this.deferAmbiguousSuccessorOwnerOpen()
      }
      return null
    }
    if (ownerHead.status === 'advanced') {
      try {
        return await this.openActiveEpoch(active, ownerHead)
      } catch {
        this.deferAmbiguousSuccessorOwnerOpen()
        return null
      }
    }
    this.deferAmbiguousSuccessorOwnerOpen()
    return null
  }

  async onEpochIdentityMaterialized(identity: GoalEpochMaterializedIdentity): Promise<void> {
    const state = this.requireState()
    const pending = this.pendingStart
    if (!pending || state.activeEpoch || this.activeEpoch) {
      throw new Error('Codex materialized an Executive Epoch outside one pending Host start')
    }
    if (pathKey(identity.workspaceRoot) !== pathKey(pending.workspaceRoot)) {
      throw new Error('Codex materialized the Executive Epoch in the wrong workspace')
    }
    const active: ActiveEpochState = {
      role: pending.role,
      phase: 'pending',
      threadId: identity.threadId,
      rootTurnId: null,
      sessionId: identity.sessionId,
      appServerPid: identity.appServerPid,
      objective: pending.objective,
      tokenBudget: this.config.tokenBudget,
      wallClockMs: this.config.wallClockMs,
      maxConcurrentSubagents: this.config.maxConcurrentSubagents,
      workspaceRoot: pending.workspaceRoot,
      predecessorCheckpointHandle: pending.predecessorCheckpointHandle,
      openingDisposition: pending.role === 'predecessor' ? 'initial' : null,
      executiveEpochHandle: null,
      executiveEpochId: null,
      operational: {
        nativeChildren: [],
        strategyHandle: null,
        strategyEventOrdinal: null,
        checkpointIntent: null,
        checkpointHandle: null,
        checkpointDisposition: null,
        checkpointEventOrdinal: null,
      },
    }
    state.activeEpoch = active
    this.activeEpoch = active
    await this.saveState()

    if (active.role === 'predecessor') {
      await this.openActiveEpoch(active)
    }
  }

  private interpretationHandles(active: ActiveEpochState): string[] {
    return active.operational.nativeChildren
      .map((child) => child.interpretationHandle)
      .filter((handle): handle is string => typeof handle === 'string')
  }

  private assertExactInterpretationCitations(value: unknown, label: string, active: ActiveEpochState): void {
    const handles = this.interpretationHandles(active)
    if (
      handles.length !== 2 ||
      !Array.isArray(value) ||
      value.length !== 2 ||
      value.some((item) => typeof item !== 'string') ||
      new Set(value).size !== 2 ||
      handles.some((handle) => !value.includes(handle))
    ) {
      throw new Error(`${label} must cite exactly both owner interpretation handles`)
    }
  }

  private assertExactInterpretationReferences(value: unknown, active: ActiveEpochState): void {
    const handles = this.interpretationHandles(active)
    if (
      handles.length !== 2 ||
      !Array.isArray(value) ||
      value.length !== 2 ||
      value.some(
        (item) =>
          !isRecord(item) ||
          !exactKeys(item, ['handle', 'why']) ||
          typeof item.handle !== 'string' ||
          typeof item.why !== 'string' ||
          !item.why,
      )
    ) {
      throw new Error('checkpoint strongest_evidence must contain two exact interpretation references')
    }
    const citedHandles = value.map((item) => (item as JsonObject).handle)
    if (new Set(citedHandles).size !== 2 || handles.some((handle) => !citedHandles.includes(handle))) {
      throw new Error('checkpoint strongest_evidence must cite exactly both owner interpretation handles')
    }
  }

  private prevalidateCausalSemanticOperation(call: DynamicToolCall, active: ActiveEpochState): void {
    if (!isRecord(call.arguments) || !isRecord(call.arguments.input)) {
      return
    }
    const operation = call.arguments.operation
    const input = call.arguments.input
    if (operation === 'interpret_material') {
      const handles = input.captured_material_handles
      if (!Array.isArray(handles) || handles.length !== 1 || typeof handles[0] !== 'string') {
        throw new Error('interpret_material must name exactly one captured native output handle')
      }
      const child = active.operational.nativeChildren.find(
        (candidate) => candidate.output?.ownerCaptureHandle === handles[0],
      )
      if (
        !child?.output ||
        child.interpretationHandle !== null ||
        call.qualificationEventOrdinal <= child.output.eventOrdinal
      ) {
        throw new Error('interpret_material must be the first later interpretation of one exact captured child output')
      }
      return
    }
    if (operation === 'record_strategy') {
      this.assertExactInterpretationCitations(input.evidence_basis, 'record_strategy evidence_basis', active)
      const latestInterpretationOrdinal = Math.max(
        ...active.operational.nativeChildren.map((child) => child.interpretationEventOrdinal ?? 0),
      )
      if (
        active.operational.strategyHandle !== null ||
        latestInterpretationOrdinal <= 0 ||
        call.qualificationEventOrdinal <= latestInterpretationOrdinal
      ) {
        throw new Error('record_strategy must be the first Strategy result after both interpretations')
      }
      return
    }
    if (operation === 'checkpoint') {
      this.assertExactInterpretationReferences(input.strongest_evidence, active)
      if (
        !active.operational.strategyHandle ||
        !active.operational.strategyEventOrdinal ||
        active.operational.checkpointHandle !== null ||
        call.qualificationEventOrdinal <= active.operational.strategyEventOrdinal
      ) {
        throw new Error('checkpoint must be the first checkpoint after the causally grounded Strategy')
      }
    }
  }

  private async persistCheckpointIntent(call: DynamicToolCall, active: ActiveEpochState): Promise<void> {
    if (!isRecord(call.arguments) || call.arguments.operation !== 'checkpoint' || !isRecord(call.arguments.input)) {
      return
    }
    const intent: CheckpointIntentState = {
      callId: requiredText(call.callId, 'checkpoint callId'),
      disposition: requiredText(call.arguments.input.disposition, 'checkpoint disposition'),
      eventOrdinal: call.qualificationEventOrdinal,
    }
    assertCheckpointIntent(intent)
    const persisted = active.operational.checkpointIntent
    if (
      persisted !== null &&
      (persisted.callId !== intent.callId ||
        persisted.disposition !== intent.disposition ||
        persisted.eventOrdinal !== intent.eventOrdinal)
    ) {
      throw new Error('checkpoint retry differs from the persisted owner-call intent')
    }
    if (persisted === null) {
      active.operational.checkpointIntent = intent
      await this.saveState()
    }
  }

  private async recordCausalSemanticResult(
    call: DynamicToolCall,
    result: JsonObject,
    active: ActiveEpochState,
  ): Promise<void> {
    if (
      !isRecord(call.arguments) ||
      !isRecord(call.arguments.input) ||
      result.status !== 'completed' ||
      result.operation !== call.arguments.operation ||
      !isRecord(result.result)
    ) {
      return
    }
    const operation = call.arguments.operation
    if (operation === 'interpret_material') {
      const materialHandles = call.arguments.input.captured_material_handles
      const records = result.result.records
      if (
        !Array.isArray(materialHandles) ||
        materialHandles.length !== 1 ||
        !Array.isArray(records) ||
        records.length !== 1 ||
        !isRecord(records[0])
      ) {
        throw new Error('owner interpret_material result did not return one exact interpretation record')
      }
      const child = active.operational.nativeChildren.find(
        (candidate) => candidate.output?.ownerCaptureHandle === materialHandles[0],
      )
      if (!child) {
        throw new Error('owner interpretation result is not bound to one captured child output')
      }
      child.interpretationHandle = requiredText(records[0].record_handle, 'interpretation record_handle')
      child.interpretationEventOrdinal = call.qualificationEventOrdinal
    } else if (operation === 'record_strategy') {
      active.operational.strategyHandle = requiredText(result.result.record_handle, 'Strategy record_handle')
      active.operational.strategyEventOrdinal = call.qualificationEventOrdinal
    } else if (operation === 'checkpoint') {
      const intent = active.operational.checkpointIntent
      if (
        intent === null ||
        intent.callId !== call.callId ||
        intent.eventOrdinal !== call.qualificationEventOrdinal ||
        intent.disposition !== call.arguments.input.disposition
      ) {
        throw new Error('owner checkpoint result differs from the persisted owner-call intent')
      }
      active.operational.checkpointHandle = requiredText(result.result.record_handle, 'checkpoint record_handle')
      active.operational.checkpointDisposition = requiredText(
        call.arguments.input.disposition,
        'checkpoint disposition',
      )
      active.operational.checkpointEventOrdinal = call.qualificationEventOrdinal
      active.operational.checkpointIntent = null
    }
    await this.saveState()
  }

  async onDynamicToolCall(call: DynamicToolCall): Promise<DynamicToolCallResult> {
    try {
      const active = this.activeEpoch
      if (
        !active ||
        active.phase !== 'registered' ||
        !active.rootTurnId ||
        call.threadId !== active.threadId ||
        call.turnId !== active.rootTurnId
      ) {
        throw new Error('dynamic tool call is outside the registered Executive Epoch')
      }
      if (call.tool === SUCCESSOR_DISPOSITION_TOOL_NAME) {
        if (
          active.role !== 'fresh_successor' ||
          !isRecord(call.arguments) ||
          !exactKeys(call.arguments, ['disposition']) ||
          !isSuccessorDisposition(call.arguments.disposition)
        ) {
          throw new Error('successor disposition tool requires one exact adopt, revise, or stop choice')
        }
        const disposition = call.arguments.disposition
        if (active.openingDisposition !== null && active.openingDisposition !== disposition) {
          throw new Error('successor disposition replay attempted to change the durable choice')
        }
        if (active.openingDisposition === null) {
          active.openingDisposition = disposition
          await this.saveState()
        }
        let opened: JsonObject
        try {
          opened = await this.openActiveEpoch(active)
        } catch (error) {
          const failure = safeDynamicToolFailure(error, 'successor_owner_open')
          try {
            this.diagnosticSink(successorOwnerOpenDiagnostic(error))
          } catch {
            // A diagnostic sink cannot reopen or delay the already-failed owner boundary.
          }
          const reconciled = await this.reconcileSuccessorOwnerOpenFailure(active)
          if (reconciled === null) {
            return failure
          }
          opened = reconciled
        }
        return {
          success: true,
          contentItems: [
            {
              type: 'inputText',
              text: JSON.stringify({
                status: 'completed',
                operation: 'successor_disposition',
                disposition,
                semantic_authority: disposition !== 'stop',
                owner_result: opened,
              }),
            },
          ],
        }
      }
      if (call.tool !== MISSION_TOOL_NAME) {
        throw new Error('unknown RH Mission Host dynamic tool')
      }
      if (!active.executiveEpochHandle) {
        throw new Error('Mission semantic tool call arrived before owner Executive Epoch authority')
      }
      if (
        active.role === 'fresh_successor' &&
        active.openingDisposition !== 'adopt' &&
        active.openingDisposition !== 'revise'
      ) {
        throw new Error('fresh successor Mission semantics require prior adopt or revise authority')
      }
      if (
        active.role === 'fresh_successor' &&
        isRecord(call.arguments) &&
        call.arguments.operation === 'checkpoint' &&
        (!isRecord(call.arguments.input) || call.arguments.input.disposition !== active.openingDisposition)
      ) {
        throw new Error('fresh successor checkpoint disposition must equal its durable opening choice')
      }
      this.prevalidateCausalSemanticOperation(call, active)
      await this.persistCheckpointIntent(call, active)
      const result = await this.requireBridge().executeSemanticOperation(call.arguments, {
        role: active.role,
        rootThreadId: active.threadId,
        rootTurnId: active.rootTurnId,
        callId: call.callId,
        boundaryEventOrdinal: call.qualificationEventOrdinal,
      })
      await this.recordCausalSemanticResult(call, result, active)
      const checkpoint = checkpointFromCall(call.arguments, result, active.threadId)
      if (checkpoint) {
        if (
          this.pendingCheckpoint?.epochThreadId === checkpoint.epochThreadId &&
          (this.pendingCheckpoint.handle !== checkpoint.handle ||
            this.pendingCheckpoint.disposition !== checkpoint.disposition)
        ) {
          throw new Error('checkpoint identity replayed with different pending Host continuity')
        }
        this.pendingCheckpoint = checkpoint
        if (active.operational.checkpointHandle !== checkpoint.handle) {
          throw new Error('owner checkpoint result differs from the recorded causal checkpoint handle')
        }
      }
      return {
        success: true,
        contentItems: [{ type: 'inputText', text: JSON.stringify(result) }],
      }
    } catch (error) {
      return safeDynamicToolFailure(error)
    }
  }

  async onNativeMaterialObserved(observation: GoalEpochNativeMaterialObservation): Promise<void> {
    const receipt = this.registerNativeObservation(observation)
    await this.saveState()
    const captured = await this.requireBridge().captureNativeMaterialObservation(observation, this.activeBinding())
    const ownerCaptureHandle = requiredText(
      captured.material_handle,
      'capture_native_material_observation.material_handle',
    )
    if (receipt.ownerCaptureHandle && receipt.ownerCaptureHandle !== ownerCaptureHandle) {
      throw new Error('native observation replay returned a different owner capture handle')
    }
    receipt.ownerCaptureHandle = ownerCaptureHandle
    await this.saveState()
  }

  async onGoalTermination(context: CodexGoalStopContext): Promise<void> {
    const active = this.activeEpoch
    if (!active || context.threadId !== active.threadId || context.containmentScope !== 'goal_local') {
      throw new Error('Goal-local containment callback differs from the active Executive Epoch')
    }
    const state = this.requireState()
    if (
      state.continuity?.epochThreadId === active.threadId &&
      state.continuity.kind !== 'executive_epoch'
    ) {
      return
    }
    if (this.recoveringCommittedContinuity) {
      return
    }
    if (!active.executiveEpochHandle) {
      return
    }
    await this.requireBridge().terminateGoal(context as GoalStopContext, this.activeBinding())
  }

  async onMissionFence(context: CodexGoalStopContext): Promise<void> {
    const active = this.activeEpoch
    if (!active || context.threadId !== active.threadId || context.containmentScope !== 'mission_fence') {
      throw new Error('Mission-fence callback differs from the active Executive Epoch')
    }
    await this.requireBridge().fenceMission(context as GoalStopContext, this.activeBinding())
  }

  private async recordFailedEpoch(active: ActiveEpochState, context: GoalStopContext): Promise<ContinuityState> {
    const state = this.requireState()
    if (
      state.continuity?.epochThreadId === active.threadId &&
      state.continuity.kind !== 'executive_epoch'
    ) {
      return state.continuity
    }
    const failed = await this.requireBridge().recordFailedExecutiveEpoch(context, this.activeBinding())
    return {
      kind: 'failed_epoch',
      handle: requiredText(failed.failed_epoch_handle, 'failed Executive Epoch handle'),
      disposition: null,
      epochThreadId: active.threadId,
    }
  }

  private async stopAndVerifyOwnerCommittedFailedEpoch(
    active: ActiveEpochState,
    expected: OwnerCommittedFailedEpoch,
  ): Promise<Readonly<{ reconstruction: JsonObject; ownerFailure: OwnerCommittedFailedEpoch }>> {
    await this.withBoundaryInstance(active.workspaceRoot, async (boundary) => {
      this.recoveringCommittedContinuity = true
      try {
        const stopped = await boundary.stopBoundedGoalEpoch(active.threadId, 'dead_runner_recovery', {
          phase: active.phase,
          expectedObjective: active.objective,
          expectedTokenBudget: active.tokenBudget,
        })
        assertVerifiedDeadRunnerCleanup(stopped, active)
      } finally {
        this.recoveringCommittedContinuity = false
      }
    })
    const verifiedReconstruction = await this.requireBridge().reconstruct('host')
    const verifiedOwnerFailure = ownerCommittedFailedEpochFromActive(
      verifiedReconstruction,
      active,
      this.config,
      false,
    )
    if (
      !verifiedOwnerFailure ||
      verifiedOwnerFailure.continuity.handle !== expected.continuity.handle ||
      verifiedOwnerFailure.reason !== expected.reason
    ) {
      throw new Error('Mission owner failed continuity changed during Goal cleanup')
    }
    return { reconstruction: verifiedReconstruction, ownerFailure: verifiedOwnerFailure }
  }

  private async reconcilePersistedEpoch(
    reconstruction: JsonObject,
  ): Promise<PersistedEpochReconciliationResult> {
    const state = this.requireState()
    const active = state.activeEpoch
    if (!active) {
      this.assertReconstructionConsistent(reconstruction)
      return { status: 'ready', reconstruction }
    }

    this.activeEpoch = active
    const ownerFailure =
      active.executiveEpochHandle !== null
      ? ownerCommittedFailedEpochFromActive(reconstruction, active, this.config, false)
      : null
    if (ownerFailure?.reason === USAGE_LIMITED_REASON) {
      const verified = await this.stopAndVerifyOwnerCommittedFailedEpoch(active, ownerFailure)
      const candidate = structuredClone(state)
      candidate.continuity = verified.ownerFailure.continuity
      const terminalFailure = this.contextualRecoveryFailure(candidate, active, 'boundary_failure')
      if (terminalFailure !== null) {
        candidate.recoveryTerminalFailure = terminalFailure
      }
      candidate.activeEpoch = null
      candidate.updatedAt = new Date().toISOString()
      await this.stateStore.save(candidate)
      this.state = candidate
      this.activeEpoch = null
      this.pendingCheckpoint = null
      this.assertReconstructionConsistent(verified.reconstruction)
      return { status: 'usage_limited', reconstruction: verified.reconstruction }
    }

    const contextualOwnerFailure = this.isContextualRecoveryReplacement(active)
      ? ownerFailure
      : null
    if (ownerFailure && !contextualOwnerFailure) {
      throw new Error('Mission owner committed a non-usage-limited failure outside contextual recovery')
    }
    if (contextualOwnerFailure) {
      const verified = await this.stopAndVerifyOwnerCommittedFailedEpoch(active, contextualOwnerFailure)
      const verifiedOwnerFailure = verified.ownerFailure
      if (verifiedOwnerFailure.reason === USAGE_LIMITED_REASON) {
        throw new Error('Mission owner contextual failure changed to usageLimited during Goal cleanup')
      }
      state.continuity = verifiedOwnerFailure.continuity
      state.recoveryTerminalFailure = this.contextualRecoveryFailure(
        state,
        active,
        verifiedOwnerFailure.reason,
      )
      state.activeEpoch = null
      this.activeEpoch = null
      this.pendingCheckpoint = null
      await this.saveState()
      return { status: 'ready', reconstruction: verified.reconstruction }
    }

    let contextualPreHandleOwnerHead: OwnerOpenHeadAfterFailure | null = null
    if (
      this.isContextualRecoveryReplacement(active) &&
      active.executiveEpochHandle === null &&
      active.openingDisposition !== null
    ) {
      const predecessor = state.continuity
      if (!predecessor || active.predecessorCheckpointHandle !== predecessor.handle) {
        contextualPreHandleOwnerHead = { status: 'ambiguous' }
      } else {
        contextualPreHandleOwnerHead = ownerOpenHeadAfterFailure(reconstruction, predecessor, this.config)
      }
      if (contextualPreHandleOwnerHead.status === 'ambiguous') {
        this.deferAmbiguousSuccessorOwnerOpen()
        throw this.successorOwnerOpenFatal!
      }
    }

    const persistedContinuity = operationalContinuity(active)
    let committedContinuity =
      persistedContinuity && reconstructionHasExactContinuity(reconstruction, persistedContinuity)
        ? persistedContinuity
        : null
    if (committedContinuity === null && active.operational.checkpointIntent !== null) {
      const recovered = ownerCommittedCheckpointFromIntent(reconstruction, active)
      if (recovered !== null) {
        active.operational.checkpointHandle = recovered.handle
        active.operational.checkpointDisposition = recovered.disposition
        active.operational.checkpointEventOrdinal = active.operational.checkpointIntent.eventOrdinal
        active.operational.checkpointIntent = null
        await this.saveState()
        committedContinuity = recovered
      }
    }
    if (committedContinuity?.kind === 'checkpoint') {
      this.assertCausalCompletionContract(active, committedContinuity)
      this.pendingCheckpoint = committedContinuity
    } else {
      this.pendingCheckpoint = null
    }
    await this.withBoundaryInstance(active.workspaceRoot, async (boundary) => {
      if (
        !active.executiveEpochHandle &&
        active.openingDisposition !== null &&
        contextualPreHandleOwnerHead?.status !== 'unchanged'
      ) {
        await this.openActiveEpoch(
          active,
          contextualPreHandleOwnerHead?.status === 'advanced' ? contextualPreHandleOwnerHead : undefined,
        )
      }

      const recoveryContinuity =
        committedContinuity ??
        (active.role === 'fresh_successor' && active.openingDisposition === 'stop'
          ? operationalContinuity(active)
          : null)

      const mayConserveCommittedContinuity = recoveryContinuity !== null

      this.recoveringCommittedContinuity = mayConserveCommittedContinuity
      try {
        await boundary.stopBoundedGoalEpoch(active.threadId, 'dead_runner_recovery', {
          phase: active.phase,
          expectedObjective: active.objective,
          expectedTokenBudget: active.tokenBudget,
        })
      } finally {
        this.recoveringCommittedContinuity = false
      }

      if (mayConserveCommittedContinuity && recoveryContinuity) {
        const recovered = await boundary.readGoalEpochState(active.threadId)
        this.assertNativeCompletionContract(active.role, recovered)
        this.assertCausalCompletionContract(active, recoveryContinuity)
        const receipt = await this.completedEpochReceipt(active, recovered, recoveryContinuity)
        if (state.completedEpochReceipts.some((candidate) => candidate.threadId === active.threadId)) {
          throw new Error('recovered Executive Epoch receipt identity already exists')
        }
        state.continuity = recoveryContinuity
        state.completedEpochReceipts.push(receipt)
        state.activeEpoch = null
        this.activeEpoch = null
        this.pendingCheckpoint = null
        await this.saveState()
        return
      }

      const alreadyTerminal =
        state.continuity?.epochThreadId === active.threadId &&
        state.continuity.kind !== 'executive_epoch'
      if (!alreadyTerminal && active.executiveEpochHandle) {
        state.continuity = await this.recordFailedEpoch(active, {
          threadId: active.threadId,
          turnId: active.rootTurnId,
          reason: 'dead_runner_recovery',
          containmentScope: 'goal_local',
        })
      }
      state.recoveryTerminalFailure = this.contextualRecoveryFailure(state, active, 'dead_runner_recovery')
      state.activeEpoch = null
      this.activeEpoch = null
      this.pendingCheckpoint = null
      await this.saveState()
    })
    return { status: 'ready', reconstruction: await this.requireBridge().reconstruct('host') }
  }

  private goalRequest(
    role: ExecutiveRole,
    objective: string,
    successorReconstruction: JsonObject | null,
  ): BoundedGoalEpochRequest {
    if (role === 'fresh_successor' && successorReconstruction === null) {
      throw new Error('fresh successor requires one exact owner reconstruction')
    }
    const roleInstructions =
      role === 'predecessor'
        ? 'Delegate exactly two independent direct native children and no others: exactly one constructive analysis whose assignment begins with [RH_ROLE:constructive], and exactly one hostile analysis whose assignment begins with [RH_ROLE:hostile]. Use each marker exactly once. After the Host preserves exactly one assignment and one completed output for each child, call interpret_material exactly once for each output capture. Then record one later Strategy whose evidence_basis is exactly both interpretation handles. Then record one later truthful checkpoint whose strongest_evidence is exactly both interpretation references. The next fresh executive, not this Host, will decide whether to adopt, revise, or stop.'
        : 'Use the exact owner reconstruction below without predecessor transcript or workspace. First call rh_successor_disposition exactly once with your independent adopt, revise, or stop choice. Do not call rh_mission or delegate before adopt or revise authority is returned. If you choose stop, make no Mission semantic call, delegate no child, and complete the Goal. If you choose adopt or revise, this same Goal becomes the full research executive: delegate exactly two independent direct native children and no others, using assignment prefixes [RH_ROLE:constructive] and [RH_ROLE:hostile] exactly once; preserve and interpret exactly one completed output from each; record one later Strategy whose evidence_basis is exactly both interpretation handles; then record one later checkpoint whose strongest_evidence is exactly both interpretation references and whose disposition equals the opening choice.'
    const reconstructionInstructions =
      role === 'fresh_successor'
        ? `Exact read-only Mission owner reconstruction JSON:\n${JSON.stringify(successorReconstruction)}`
        : null
    const dynamicTools: BoundedGoalEpochRequest['dynamicTools'] = [
      ...(role === 'fresh_successor'
        ? [
            {
              type: 'function' as const,
              name: SUCCESSOR_DISPOSITION_TOOL_NAME,
              description:
                'Bind the fresh successor independent disposition before any Mission semantic authority exists.',
              inputSchema: {
                type: 'object',
                properties: {
                  disposition: { type: 'string', enum: ['adopt', 'revise', 'stop'] },
                },
                required: ['disposition'],
                additionalProperties: false,
              },
            },
          ]
        : []),
      {
        type: 'function' as const,
        name: MISSION_TOOL_NAME,
        description:
          role === 'predecessor'
            ? 'Owner-projected six-operation RH Mission semantic console.'
            : 'Owner-projected RH Mission semantic console; Host denies it until adopt or revise authority exists.',
        inputSchema: this.config.missionModelProjection.inputSchema,
      },
    ]
    return {
      objective,
      developerInstructions: [
        'Act as the sole coordinating mathematical executive for this bounded epoch.',
        'Use the rh_mission tool as the only Mission semantic console. Owners derive identity, authority, time, custody, and persistence facts.',
        'Choose mathematical Strategy and Context yourself. Interpret only native material already preserved synchronously by the Host.',
        'Do not claim that finite computation, worker agreement, or this noncanonical Mission establishes RH.',
        role === 'predecessor'
          ? 'Do not fabricate a checkpoint or mark the Goal complete until the checkpoint operation returns completed.'
          : 'For adopt or revise, do not fabricate a checkpoint or mark the Goal complete until the checkpoint operation returns completed. Stop is closed by the disposition owner call and requires no checkpoint.',
        roleInstructions,
        ...(reconstructionInstructions === null ? [] : [reconstructionInstructions]),
      ].join('\n'),
      instructionHierarchy: {
        authorityRoot: this.config.repoRoot,
        targetPath: this.config.repoRoot,
      },
      readOnlyRoots: [this.config.repoRoot],
      tokenBudget: this.config.tokenBudget,
      wallClockMs: this.config.wallClockMs,
      maxConcurrentSubagents: this.config.maxConcurrentSubagents,
      disabledMcpServerNames: this.config.disabledMcpServerNames,
      permissionProfileId: this.config.permissionProfileId,
      expectedModelProvider: this.config.expectedModelProvider,
      expectedModel: this.config.expectedModel,
      reasoningEffort: this.config.reasoningEffort,
      cognitivePolicyId: this.config.cognitivePolicyId,
      policyCanonicalSha256: this.config.policyCanonicalSha256,
      dynamicTools,
    }
  }

  private roleObjective(role: ExecutiveRole): string {
    return objectiveForRole(this.config, role)
  }

  private async containActive(
    reason: GoalEpochStopReason,
    boundary = this.requireBoundary(),
    failedEpochReason: string = reason,
  ): Promise<void> {
    const state = this.requireState()
    const active = this.activeEpoch
    if (!active) {
      return
    }
    await boundary.stopBoundedGoalEpoch(active.threadId, reason)
    let nextContinuity = state.continuity
    if (
      active.executiveEpochHandle &&
      (state.continuity?.epochThreadId !== active.threadId || state.continuity.kind === 'executive_epoch')
    ) {
      nextContinuity = await this.recordFailedEpoch(active, {
        threadId: active.threadId,
        turnId: active.rootTurnId,
        reason: failedEpochReason,
        containmentScope: ['shared_authority_loss', 'unknown_effect', 'mission_consistency_failure'].includes(reason)
          ? 'mission_fence'
          : 'goal_local',
      })
    }
    const candidate = structuredClone(state)
    candidate.continuity = structuredClone(nextContinuity)
    const terminalFailure = this.contextualRecoveryFailure(candidate, active, reason)
    if (terminalFailure !== null) {
      candidate.recoveryTerminalFailure = terminalFailure
    }
    candidate.activeEpoch = null
    candidate.updatedAt = new Date().toISOString()
    await this.stateStore.save(candidate)
    this.state = candidate
    this.activeEpoch = null
    this.pendingCheckpoint = null
  }

  private async monitorEpoch(
    role: ExecutiveRole,
    handle: BoundedGoalEpochHandle,
    boundary: CodexEpochBoundary,
    signal?: AbortSignal,
  ): Promise<EpochMonitorResult> {
    for (;;) {
      if (this.successorOwnerOpenFatal !== null) {
        throw this.successorOwnerOpenFatal
      }
      if (signal?.aborted) {
        return { status: 'operator_stop' }
      }
      const observed = await boundary.readGoalEpochState(handle.threadId)
      if (this.successorOwnerOpenFatal !== null) {
        throw this.successorOwnerOpenFatal
      }
      if (observed.goal?.status === 'complete' && observed.activeTurnId === null) {
        this.assertNativeCompletionContract(role, observed)
        const active = this.activeEpoch
        if (!active || active.threadId !== handle.threadId || active.role !== role) {
          throw new Error('completed Codex Goal differs from the active Executive Epoch')
        }
        let continuity: ContinuityState
        if (role === 'fresh_successor' && active.openingDisposition === 'stop') {
          if (
            this.pendingCheckpoint !== null ||
            !active.executiveEpochHandle ||
            this.requireState().continuity?.epochThreadId !== handle.threadId ||
            this.requireState().continuity?.kind !== 'executive_epoch'
          ) {
            throw new Error('stopped fresh successor must have one owner-closed epoch and no semantic checkpoint')
          }
          continuity = this.requireState().continuity as ContinuityState
        } else {
          continuity = this.pendingCheckpoint as ContinuityState
          if (!continuity || continuity.kind !== 'checkpoint' || continuity.epochThreadId !== handle.threadId) {
            throw new Error('Codex completed an Executive Epoch without one owner-accepted checkpoint')
          }
          if (
            role === 'fresh_successor' &&
            (active.openingDisposition !== 'adopt' && active.openingDisposition !== 'revise' ||
              continuity.disposition !== active.openingDisposition)
          ) {
            throw new Error('fresh successor checkpoint differs from its adopt or revise opening disposition')
          }
        }
        this.assertCausalCompletionContract(active, continuity)
        const finalized = await boundary.finalizeCompletedGoalEpoch(handle.threadId)
        this.assertNativeCompletionContract(role, finalized)
        const receipt = await this.completedEpochReceipt(active, finalized, continuity)
        const state = this.requireState()
        if (state.completedEpochReceipts.some((candidate) => candidate.threadId === active.threadId)) {
          throw new Error('completed Executive Epoch receipt identity already exists')
        }
        state.continuity = continuity
        state.completedEpochReceipts.push(receipt)
        state.activeEpoch = null
        this.activeEpoch = null
        this.pendingCheckpoint = null
        await this.saveState()
        return { status: 'completed', continuity }
      }
      if (observed.goal?.status === 'usageLimited') {
        return { status: 'usage_limited' }
      }
      if (!observed.goal || ['paused', 'blocked', 'budgetLimited'].includes(observed.goal.status)) {
        throw new Error(`Executive Epoch reached a non-success terminal: ${observed.goal?.status ?? 'goal_absent'}`)
      }
      await this.sleep(this.config.pollIntervalMs)
    }
  }

  private async runEpoch(
    role: ExecutiveRole,
    predecessorCheckpointHandle: string | null,
    successorReconstruction: JsonObject | null,
    signal?: AbortSignal,
  ): Promise<EpochMonitorResult> {
    const objective = this.roleObjective(role)
    this.pendingCheckpoint = null
    const workspaceRoot = await this.allocateGoalWorkspace()
    await requireFreshGoalWorkspace(this.config, workspaceRoot)
    return this.withBoundaryInstance(workspaceRoot, async (boundary) => {
      let handle: BoundedGoalEpochHandle
      this.pendingStart = { role, objective, predecessorCheckpointHandle, workspaceRoot }
      try {
        handle = await boundary.startBoundedGoalEpoch(
          this.goalRequest(role, objective, successorReconstruction),
        )
      } catch (error) {
        if (this.successorOwnerOpenFatal !== null) {
          throw error
        }
        if (
          this.activeEpoch?.executiveEpochHandle ||
          this.isContextualRecoveryReplacement(this.activeEpoch)
        ) {
          try {
            await this.containActive('boundary_failure', boundary)
          } catch (containmentError) {
            throw new AggregateError(
              [error, containmentError],
              'Executive Epoch start failed and containment did not complete',
            )
          }
        }
        throw error
      } finally {
        this.pendingStart = null
      }
      const active = this.activeEpoch
      if (!active || active.threadId !== handle.threadId || active.phase !== 'pending') {
        throw new Error('Codex epoch start returned without the exact materialized Host identity')
      }
      active.rootTurnId = handle.turnId
      active.phase = 'registered'
      await this.saveState()

      let containmentAttempted = false
      try {
        const monitored = await this.monitorEpoch(role, handle, boundary, signal)
        if (monitored.status === 'operator_stop') {
          containmentAttempted = true
          await this.containActive('operator_stop', boundary)
          return monitored
        }
        if (monitored.status === 'usage_limited') {
          containmentAttempted = true
          await this.containActive('boundary_failure', boundary, 'usageLimited')
          return monitored
        }
        return monitored
      } catch (error) {
        if (this.successorOwnerOpenFatal !== null) {
          throw error
        }
        if (this.activeEpoch && !containmentAttempted) {
          try {
            await this.containActive('boundary_failure', boundary)
          } catch (containmentError) {
            throw new AggregateError([error, containmentError], 'Executive Epoch failed and containment did not complete')
          }
        }
        throw error
      }
    })
  }

  async run(signal?: AbortSignal): Promise<MissionHostRunResult> {
    this.successorOwnerOpenFatal = null
    this.state = await this.stateStore.load()
    const provisionalCompatibility =
      this.state.releaseSha !== this.config.releaseSha
        ? this.verifyReleaseCompatibility(this.config, this.state.releaseSha)
        : null
    const sourceActiveEpochThreadId = provisionalCompatibility
      ? this.state.activeEpoch?.threadId ?? this.state.continuity?.epochThreadId ?? null
      : null
    this.bindBridge(this.state.qualificationId)
    let reconstruction = await this.requireBridge().reconstruct('host')
    if (
      provisionalCompatibility &&
      this.state.releaseSha === PROVISIONAL_V3_PREDECESSOR_RELEASE_SHA
    ) {
      reconstruction = await this.reconcileAndAdoptPinnedV3Incident(
        provisionalCompatibility,
        reconstruction,
      )
    } else {
      const reconciliation = await this.reconcilePersistedEpoch(reconstruction)
      reconstruction = reconciliation.reconstruction
      if (reconciliation.status === 'usage_limited') {
        return {
          status: 'usage_limited',
          completedEpochs: 0,
          finalContinuity: this.requireState().continuity,
        }
      }
      if (provisionalCompatibility) {
        await this.adoptCompatibleRelease(
          provisionalCompatibility,
          sourceActiveEpochThreadId,
          reconstruction,
        )
      }
    }
    this.assertReconstructionConsistent(reconstruction)

    let completedEpochs = 0
    const atCompletedEpochLimit = (): boolean => {
      const completedReceiptCount = this.requireState().completedEpochReceipts.length
      if (completedReceiptCount > this.config.maxCompletedEpochs) {
        throw new Error('RH Mission Host completed epoch receipts exceed the configured acceptance limit')
      }
      return completedReceiptCount === this.config.maxCompletedEpochs
    }
    const atLimitAtStart = atCompletedEpochLimit()
    if (this.requireState().recoveryTerminalFailure) {
      return {
        status: 'recovery_successor_failed',
        completedEpochs,
        finalContinuity: this.requireState().continuity,
      }
    }
    const recoveryReceiptAtStart = this.recoverySuccessorReceipt()
    if (
      [2, 3].includes(this.requireState().releaseTransitions?.length ?? 0) &&
      recoveryReceiptAtStart
    ) {
      return {
        status: 'recovery_successor_boundary',
        completedEpochs,
        finalContinuity: this.requireState().continuity,
      }
    }
    if (
      this.requireState().continuity?.kind === 'executive_epoch' &&
      this.requireState().continuity?.disposition === 'stop'
    ) {
      return {
        status: 'stopped_by_successor',
        completedEpochs,
        finalContinuity: this.requireState().continuity,
      }
    }
    if (recoveryReceiptAtStart) {
      return {
        status: 'recovery_successor_boundary',
        completedEpochs,
        finalContinuity: this.requireState().continuity,
      }
    }
    if (atLimitAtStart) {
      return {
        status: 'completed_epoch_limit',
        completedEpochs,
        finalContinuity: this.requireState().continuity,
      }
    }
    let role: ExecutiveRole = this.requireState().continuity ? 'fresh_successor' : 'predecessor'
    while (!signal?.aborted) {
      const predecessorHandle = this.requireState().continuity?.handle ?? null
      let epochResult: EpochMonitorResult
      try {
        epochResult = await this.runEpoch(
          role,
          predecessorHandle,
          role === 'fresh_successor' ? reconstruction : null,
          signal,
        )
      } catch (error) {
        if (this.requireState().recoveryTerminalFailure) {
          return {
            status: 'recovery_successor_failed',
            completedEpochs,
            finalContinuity: this.requireState().continuity,
          }
        }
        throw error
      }
      if (epochResult.status === 'operator_stop') {
        if (this.requireState().recoveryTerminalFailure) {
          return {
            status: 'recovery_successor_failed',
            completedEpochs,
            finalContinuity: this.requireState().continuity,
          }
        }
        return {
          status: 'operator_stopped',
          completedEpochs,
          finalContinuity: this.requireState().continuity,
        }
      }
      if (epochResult.status === 'usage_limited') {
        return {
          status: 'usage_limited',
          completedEpochs,
          finalContinuity: this.requireState().continuity,
        }
      }
      const continuity = epochResult.continuity
      completedEpochs += 1
      reconstruction = await this.requireBridge().reconstruct(
        role,
        role === 'predecessor' ? 'predecessor_complete' : undefined,
      )
      this.assertReconstructionConsistent(reconstruction)
      const atLimitAfterEpoch = atCompletedEpochLimit()
      const recoveryReceiptAfterEpoch = this.recoverySuccessorReceipt()
      if (
        [2, 3].includes(this.requireState().releaseTransitions?.length ?? 0) &&
        recoveryReceiptAfterEpoch
      ) {
        return { status: 'recovery_successor_boundary', completedEpochs, finalContinuity: continuity }
      }
      if (role === 'fresh_successor' && continuity.disposition === 'stop') {
        return { status: 'stopped_by_successor', completedEpochs, finalContinuity: continuity }
      }
      if (recoveryReceiptAfterEpoch) {
        return { status: 'recovery_successor_boundary', completedEpochs, finalContinuity: continuity }
      }
      if (atLimitAfterEpoch) {
        return { status: 'completed_epoch_limit', completedEpochs, finalContinuity: continuity }
      }
      role = 'fresh_successor'
    }
    return {
      status: 'operator_stopped',
      completedEpochs,
      finalContinuity: this.requireState().continuity,
    }
  }
}
