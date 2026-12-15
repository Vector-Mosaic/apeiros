import { createHash, randomUUID } from 'node:crypto'
import childProcess from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { CodexAppServerBoundary } from '../../../packages/codex-thread-core/dist/index.js'
import { AntigravityAcpBoundary } from '../../../packages/antigravity-acp-core/dist/index.js'

import {
  RESEARCH_LEAN_PIN_RELATIVE_PATH,
  acquireRuntimeLock,
  assertSelectedAccountAvailable,
  readMissionHostConfigFromEnvironment,
  researchGoalProcessConfig,
  type MissionHostConfig,
  type RuntimeLock,
} from './config.js'
import {
  CheckpointCommittedSourceHandoffBridgeError,
  MissionBridgeError,
  PythonMissionBridge,
} from './mission-bridge.js'
import { MissionExecutionObserver, observeMissionProcessSource } from './execution-observer.js'
import { createLogger } from '../../../packages/codex-thread-core/dist/logger.js'
import { InferenceBroker } from './inference-broker.js'
import { createParticipantRuntime } from './participant-runtime.js'
import type { ParticipantControl } from './participant-control.js'
import { ParticipantNotifications } from './participant-notifications.js'
import type { ParticipantBoundaryFactory } from './participant-host.js'
import {
  MissionHost,
  ScientificContentValidationError,
  type CodexEpochBoundaryFactory,
  type MissionOwnerBridgeFactory,
} from './mission-host.js'
import {
  LocalAgentCommunicationsNotificationOutbox,
  clearAgentCommunicationsEnvironmentForChildren,
  readAgentCommunicationsNotificationConfig,
} from './agent-communications.js'

const SAFE_TERMINATION_SIGNALS = new Set<string>(Object.keys(os.constants.signals))
const SAFE_WORKSPACE_OWNER_ERROR_TYPES = new Set([
  'WorkspaceStoreError', 'WorkspaceIntegrityError', 'StaleWriterError',
  'StaleCommandError', 'CommandConflictError', 'OwnerContentStorageMaintenanceError',
])
const SAFE_ERROR_CLASSES = new Set([
  'AggregateError',
  'Error',
  'GoalDelegationDepthError',
  'GoalDelegationParentError',
  'GoalEpochCancelledError',
  'GoalEpochStartEffectUnknownError',
  'MissionSandboxProbeError',
  'ScientificContentValidationError',
  'GoalEpochMissionConsistencyError',
  'GoalEpochSharedAuthorityLossError',
  'JsonRpcResponseError',
  'UnknownError',
])
const SAFE_JSON_RPC_METHODS = new Set([
  'config/read',
  'initialize',
  'thread/archive',
  'thread/goal/clear',
  'thread/goal/get',
  'thread/goal/set',
  'thread/list',
  'thread/read',
  'thread/resume',
  'thread/start',
  'turn/interrupt',
  'turn/start',
])
const FORCE_STOP_PENDING_FILE = 'force-stop.pending'
const CHECKPOINT_STOP_PENDING_FILE = 'checkpoint-stop.pending'
const SINGLE_EPOCH_CANARY_PENDING_FILE = 'single-epoch-canary.pending'
const MAX_LOGGED_ERROR_NODES = 32
const MAX_LOGGED_ERROR_DEPTH = 8
export const SHUTDOWN_WAIT_DIAGNOSTIC_INTERVAL_MS = 30_000
const MAX_SHUTDOWN_DIAGNOSTIC_EXECUTIONS = 32
const SAFE_SCIENTIFIC_CONTENT_FIELDS = new Set([
  'treatment.question',
  'treatment.account',
  'treatment.qualifications',
  'source.why',
  'dependency.change_that_matters',
  'dependency.dependent_judgment',
  'context.purpose',
  'context.question',
  'context.known_omissions',
  'context.restricted_uses',
  'context.restrictions',
])

type PendingForceStopReconciler = Pick<MissionHost, 'reconcilePendingExplicitForceStop'> &
  Partial<Pick<MissionHost, 'close'>>

export async function consumePendingForceStop(
  runtimeDir: string,
  createHost: () => PendingForceStopReconciler,
): Promise<void> {
  const markerPath = path.join(runtimeDir, FORCE_STOP_PENDING_FILE)
  try {
    await fs.promises.lstat(markerPath)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return
    }
    throw error
  }
  const host = createHost()
  let failure: unknown
  let failed = false
  try {
    await host.reconcilePendingExplicitForceStop()
  } catch (error) {
    failed = true
    failure = error
  }
  try {
    await host.close?.()
  } catch (error) {
    failure = failed ? new AggregateError([failure, error], 'force-stop reconciliation and bridge close failed') : error
    failed = true
  }
  if (failed) throw failure
  await fs.promises.unlink(markerPath)
}

async function consumePendingEmptyMarker(
  runtimeDir: string,
  markerName: string,
  invalidMarkerBehavior: 'ignore' | 'reject' = 'ignore',
): Promise<boolean> {
  const markerPath = path.join(runtimeDir, markerName)
  let details: fs.Stats
  try {
    details = await fs.promises.lstat(markerPath)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return false
    }
    throw error
  }
  if (!details.isFile() || details.isSymbolicLink() || details.size !== 0) {
    if (invalidMarkerBehavior === 'reject') {
      throw new Error('single-epoch canary marker must be an empty regular file')
    }
    return false
  }
  try {
    await fs.promises.unlink(markerPath)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
      return false
    }
    throw error
  }
  return true
}

export async function consumePendingCheckpointStop(runtimeDir: string): Promise<boolean> {
  return consumePendingEmptyMarker(runtimeDir, CHECKPOINT_STOP_PENDING_FILE)
}

export async function consumePendingSingleEpochCanary(runtimeDir: string): Promise<boolean> {
  return consumePendingEmptyMarker(runtimeDir, SINGLE_EPOCH_CANARY_PENDING_FILE, 'reject')
}

function safeTerminationSignal(value: unknown): string | null {
  return typeof value === 'string' && SAFE_TERMINATION_SIGNALS.has(value) ? value : null
}

function safeOwnerErrorCodes(ownerErrors: readonly unknown[]): string[] {
  const codes = new Set<string>()
  for (const item of ownerErrors) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) {
      continue
    }
    const code = (item as Record<string, unknown>).code
    if (typeof code === 'string' && /^[a-z][a-z0-9_]{0,95}$/.test(code)) {
      codes.add(code)
    }
  }
  return [...codes]
}

function stderrTailLogFields(value: string): Record<string, unknown> {
  const byteCount = Buffer.byteLength(value, 'utf8')
  return {
    stderr_tail_present: byteCount > 0,
    stderr_tail_character_count: Array.from(value).length,
    stderr_tail_byte_count: byteCount,
    stderr_tail_sha256:
      byteCount === 0
        ? null
        : createHash('sha256').update(value, 'utf8').digest('hex'),
  }
}

function checkpointSourceHandoffLogFields(error: unknown): Record<string, unknown> {
  const cause = error instanceof Error ? Object.getOwnPropertyDescriptor(error, 'cause')?.value : undefined
  const failure = error instanceof CheckpointCommittedSourceHandoffBridgeError
    ? error
    : cause instanceof CheckpointCommittedSourceHandoffBridgeError
      ? cause
      : null
  if (failure === null) return {}
  const checkpointId = failure.checkpoint.checkpoint_id
  const executiveEpochId = failure.checkpoint.executive_epoch_id
  const checkpointState = failure.checkpoint.state
  if (
    typeof checkpointId !== 'string' ||
    !/^checkpoint:[0-9a-f]{64}$/.test(checkpointId) ||
    typeof executiveEpochId !== 'string' ||
    !/^epoch:[0-9a-f]{64}$/.test(executiveEpochId) ||
    checkpointState !== 'checkpointed' ||
    !['unknown', 'published'].includes(failure.sourcePublicationState) ||
    !['safe', 'unsafe', 'unverified'].includes(failure.continuationSafety) ||
    !/^[a-z][a-z0-9_]{0,127}$/.test(failure.sourceHandoffFailureCode)
  ) {
    return {}
  }
  return {
    checkpoint_source_handoff: {
      checkpoint_completed: true,
      checkpoint_id: checkpointId,
      executive_epoch_id: executiveEpochId,
      checkpoint_state: checkpointState,
      source_publication_state: failure.sourcePublicationState,
      source_handoff_failure_code: failure.sourceHandoffFailureCode,
      continuation_safety: failure.continuationSafety,
    },
  }
}

export function serializeErrorForLog(error: unknown): Record<string, unknown> {
  return serializeErrorNodeForLog(error, { ancestors: new Set<Error>(), remaining: MAX_LOGGED_ERROR_NODES }, 0)
}

type ErrorLogTraversal = { ancestors: Set<Error>; remaining: number }

function serializeErrorNodeForLog(
  error: unknown,
  traversal: ErrorLogTraversal,
  depth: number,
): Record<string, unknown> {
  const type = error instanceof Error ? 'Error' : 'UnknownError'
  if (traversal.remaining === 0) return { type, truncated: 'node_limit' }
  traversal.remaining -= 1
  if (depth >= MAX_LOGGED_ERROR_DEPTH) return { type, truncated: 'depth_limit' }
  if (error instanceof Error && traversal.ancestors.has(error)) return { type, truncated: 'cycle' }
  if (error instanceof Error) traversal.ancestors.add(error)
  try {
    const fields = serializeErrorFieldsForLog(error, traversal, depth)
    // Error causes may carry owner/protocol bodies. Apply the same closed
    // projection at every level; never include messages, stacks or raw values.
    const cause = error instanceof Error ? Object.getOwnPropertyDescriptor(error, 'cause') : undefined
    if (cause !== undefined) {
      if (!('value' in cause)) fields.cause_unavailable = 'accessor'
      else if (traversal.remaining === 0) fields.cause_omitted = true
      else fields.cause = serializeErrorNodeForLog(cause.value, traversal, depth + 1)
    }
    return fields
  } finally {
    if (error instanceof Error) traversal.ancestors.delete(error)
  }
}

function serializeErrorFieldsForLog(
  error: unknown,
  traversal: ErrorLogTraversal,
  depth: number,
): Record<string, unknown> {
  if (error instanceof ScientificContentValidationError) {
    return {
      type: 'ScientificContentValidationError',
      validation_field: SAFE_SCIENTIFIC_CONTENT_FIELDS.has(error.field) ? error.field : null,
    }
  }
  if (error instanceof MissionSandboxProbeError) {
    return { type: 'MissionSandboxProbeError', exit_code: error.exitCode, termination_signal: error.terminationSignal }
  }
  if (error instanceof AggregateError) {
    const causes: Record<string, unknown>[] = []
    for (const item of error.errors) {
      if (traversal.remaining === 0) break
      causes.push(serializeErrorNodeForLog(item, traversal, depth + 1))
    }
    return {
      type: 'AggregateError',
      cause_count: error.errors.length,
      causes,
      ...(causes.length < error.errors.length ? { causes_omitted: error.errors.length - causes.length } : {}),
    }
  }
  if (error instanceof MissionBridgeError) {
    const ownerErrorCodes = safeOwnerErrorCodes(error.ownerErrors)
    const ownerErrorTypes = [...new Set(error.ownerErrors.flatMap(item => {
      if (!item || typeof item !== 'object' || Array.isArray(item)) return []
      const value = item as Record<string, unknown>
      return value.code === 'workspace_error' && typeof value.owner_error_type === 'string' &&
        SAFE_WORKSPACE_OWNER_ERROR_TYPES.has(value.owner_error_type) ? [value.owner_error_type] : []
    }))]
    return {
      type: 'MissionBridgeError',
      ...(error.commandDiagnostic ? { owner_command: error.commandDiagnostic } : {}),
      process_diagnostic: {
        exit_code: Number.isSafeInteger(error.processDiagnostic.exitCode)
          ? error.processDiagnostic.exitCode
          : null,
        termination_signal: safeTerminationSignal(error.processDiagnostic.terminationSignal),
        ...stderrTailLogFields(error.processDiagnostic.stderrTail),
        stderr_truncated: error.processDiagnostic.stderrTruncated,
        response_error_present:
          typeof error.processDiagnostic.responseError === 'string' &&
          error.processDiagnostic.responseError.length > 0,
      },
      owner_error_count: error.ownerErrors.length,
      owner_error_codes: ownerErrorCodes,
      ...(ownerErrorTypes.length ? { owner_error_types: ownerErrorTypes } : {}),
      ...checkpointSourceHandoffLogFields(error),
    }
  }
  return {
    type: error instanceof Error ? 'Error' : 'UnknownError',
    ...(error instanceof Error && errorClassForLog(error) !== 'Error'
      ? { error_class: errorClassForLog(error), ...jsonRpcErrorFieldsForLog(error) }
      : {}),
    ...checkpointSourceHandoffLogFields(error),
  }
}

export function errorClassForLog(error: unknown): string {
  if (!(error instanceof Error)) {
    return 'UnknownError'
  }
  const constructorName = error.constructor?.name
  return typeof constructorName === 'string' && SAFE_ERROR_CLASSES.has(constructorName)
    ? constructorName
    : 'Error'
}

export function jsonRpcErrorFieldsForLog(error: unknown): Record<string, unknown> {
  if (errorClassForLog(error) !== 'JsonRpcResponseError') {
    return {}
  }
  const responseError = error as Error & {
    jsonRpcCode?: unknown
    jsonRpcMethod?: unknown
  }
  const code = responseError.jsonRpcCode
  const method = responseError.jsonRpcMethod
  return {
    json_rpc_code:
      typeof code === 'number' && Number.isSafeInteger(code) ? code : null,
    json_rpc_code_present: code !== null && code !== undefined,
    ...(typeof method === 'string' && SAFE_JSON_RPC_METHODS.has(method)
      ? { json_rpc_method: method }
      : {}),
  }
}

function safeDiagnosticCode(value: unknown): string | undefined {
  return typeof value === 'string' && /^[a-z][a-z0-9_]{0,95}$/.test(value) ? value : undefined
}

function safeDiagnosticId(value: unknown): string | undefined {
  return typeof value === 'string' && /^[A-Za-z0-9._:-]{1,128}$/.test(value) ? value : undefined
}

function summarizePendingShutdownWait(
  subsystem: 'participant_shutdown' | 'participant_close_wait',
  operationId: string | null,
  participants: Record<string, unknown>,
  currentStatus: Record<string, unknown>,
): Record<string, unknown> {
  const participantsStatus = safeDiagnosticCode(participants.status) ?? 'unknown'
  const participantsReason = safeDiagnosticCode(participants.reason)
  const hostStatus = currentStatus.host && typeof currentStatus.host === 'object' && !Array.isArray(currentStatus.host)
    ? currentStatus.host as Record<string, unknown>
    : null
  const recovery = hostStatus?.recovery && typeof hostStatus.recovery === 'object' && !Array.isArray(hostStatus.recovery)
    ? hostStatus.recovery as Record<string, unknown>
    : null
  const recoveryStatus = safeDiagnosticCode(recovery?.status) ?? 'unknown'
  const pendingRecoveryOperations = Array.isArray(recovery?.operations) ? recovery.operations.length : undefined
  const rawUnresolved = Array.isArray(participants.unresolved_execution_ids) ? participants.unresolved_execution_ids : []
  const unresolvedIds = [...new Set(rawUnresolved.flatMap(value => {
    const id = safeDiagnosticId(value)
    return id ? [id] : []
  }))].sort()
  const unresolvedSet = new Set(unresolvedIds)
  const rawRows = Array.isArray(participants.participants) ? participants.participants : []
  const stopChecks: Record<string, unknown>[] = []
  for (const item of rawRows) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue
    const row = item as Record<string, unknown>
    const executionId = safeDiagnosticId(row.execution_id)
    if (!executionId) continue
    const stopCheck = safeDiagnosticCode(row.stop_check)
    if (unresolvedSet.size > 0 ? !unresolvedSet.has(executionId) : !stopCheck) continue
    const status = safeDiagnosticCode(row.status)
    const state = safeDiagnosticCode(row.state)
    const reason = safeDiagnosticCode(row.reason)
    const calculations = row.calculations && typeof row.calculations === 'object' && !Array.isArray(row.calculations)
      ? row.calculations as Record<string, unknown> : null
    const nativeOutputs = row.nativeOutputs && typeof row.nativeOutputs === 'object' && !Array.isArray(row.nativeOutputs)
      ? row.nativeOutputs as Record<string, unknown> : null
    const calculationsStatus = safeDiagnosticCode(calculations?.status)
    const nativeOutputsStatus = safeDiagnosticCode(nativeOutputs?.status)
    stopChecks.push({
      execution_id: executionId,
      ...(stopCheck ? { stop_check: stopCheck } : {}),
      ...(status ? { status } : {}),
      ...(state ? { state } : {}),
      ...(reason ? { reason } : {}),
      ...(calculationsStatus ? { calculations_status: calculationsStatus } : {}),
      ...(nativeOutputsStatus ? { native_outputs_status: nativeOutputsStatus } : {}),
    })
  }
  stopChecks.sort((a, b) => String(a.execution_id).localeCompare(String(b.execution_id)))
  return {
    status: 'pending',
    subsystem,
    operation_id: operationId,
    participants_status: participantsStatus,
    ...(participantsReason ? { participants_reason: participantsReason } : {}),
    recovery_status: recoveryStatus,
    ...(recoveryStatus !== 'ready' && pendingRecoveryOperations !== undefined
      ? { pending_recovery_operations: pendingRecoveryOperations }
      : {}),
    unresolved_count: unresolvedIds.length,
    unresolved_execution_ids: unresolvedIds.slice(0, MAX_SHUTDOWN_DIAGNOSTIC_EXECUTIONS),
    stop_checks: stopChecks.slice(0, MAX_SHUTDOWN_DIAGNOSTIC_EXECUTIONS),
  }
}

export function createShutdownWaitDiagnosticLogger(options: Readonly<{
  subsystem: 'participant_shutdown' | 'participant_close_wait'
  operationId: string | null
  write?: (line: string) => void
  now?: () => number
  intervalMs?: number
  describeFailure?: (error: unknown) => Record<string, unknown>
}>): {
  recordPending: (participants: Record<string, unknown>, currentStatus: Record<string, unknown>) => boolean
  recordError: (error: unknown) => boolean
} {
  const write = options.write ?? ((line: string) => { process.stderr.write(line) })
  const now = options.now ?? (() => Date.now())
  const intervalMs = options.intervalMs ?? SHUTDOWN_WAIT_DIAGNOSTIC_INTERVAL_MS
  let lastKey: string | null = null
  let lastLoggedAt = 0
  let suppressedPolls = 0
  const emit = (payload: Record<string, unknown>): boolean => {
    const key = JSON.stringify(payload)
    const timestamp = now()
    if (lastKey !== null && key === lastKey && timestamp - lastLoggedAt < intervalMs) {
      suppressedPolls += 1
      return false
    }
    const record = suppressedPolls > 0 ? { ...payload, suppressed_polls: suppressedPolls } : payload
    try { write(`${JSON.stringify(record)}\n`) } catch { /* Diagnostic logging cannot interrupt shutdown settlement. */ }
    lastKey = key
    lastLoggedAt = timestamp
    suppressedPolls = 0
    return true
  }
  return {
    recordPending: (participants, currentStatus) =>
      emit(summarizePendingShutdownWait(options.subsystem, options.operationId, participants, currentStatus)),
    recordError: (error) => {
      let failure: Record<string, unknown> | undefined
      if (options.describeFailure) {
        try { failure = options.describeFailure(error) } catch { /* Fall back to closed error projection. */ }
      }
      return emit({
        status: 'error',
        subsystem: options.subsystem,
        operation_id: options.operationId,
        ...(failure ? { failure } : {}),
        error: serializeErrorForLog(error),
      })
    },
  }
}

function isDirectEntryPoint(): boolean {
  if (typeof process.argv[1] !== 'string') {
    return false
  }
  try {
    return fs.realpathSync(process.argv[1]) === fs.realpathSync(fileURLToPath(import.meta.url))
  } catch {
    return false
  }
}

export function parseMissionHostInvocation(argv: readonly string[]): null | Readonly<{
  executiveEpochId: string
  rootThreadId: string
}> {
  if (argv.length === 0) return null
  if (argv.length !== 3 || argv[0] !== '--reconcile-stopped' ||
      !/^epoch:[0-9a-f]{64}$/.test(argv[1]!) ||
      !/^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(argv[2]!)) {
    throw new Error('RH Mission Host accepts only exact historical stopped reconciliation arguments; its runtime bindings are explicit environment settings')
  }
  return { executiveEpochId: argv[1]!, rootThreadId: argv[2]! }
}

export async function reconcileStoppedEpochAndReleaseLock(
  host: Pick<MissionHost, 'reconcileStoppedEpoch'> & Partial<Pick<MissionHost, 'close'>>,
  expected: Parameters<MissionHost['reconcileStoppedEpoch']>[0],
  lock: Readonly<{ release(): Promise<void> }>,
): ReturnType<MissionHost['reconcileStoppedEpoch']> {
  let failed = false
  let failure: unknown
  let result!: Awaited<ReturnType<MissionHost['reconcileStoppedEpoch']>>
  try {
    result = await host.reconcileStoppedEpoch(expected)
  } catch (error) {
    failed = true
    failure = error
  }
  try {
    await host.close?.()
  } catch (error) {
    failure = failed ? new AggregateError([failure, error], 'stopped reconciliation and bridge close failed') : error
    failed = true
  }
  try {
    await lock.release()
  } catch (error) {
    failure = failed
      ? new AggregateError([failure, error], 'RH stopped reconciliation failed and its runtime lock did not release')
      : error
    failed = true
  }
  if (failed) throw failure
  return result
}

type StartupConfig = Pick<MissionHostConfig, 'lockPath' | 'releaseSha' | 'codexHome' | 'codexCliPath' | 'repoRoot'> &
  Partial<Pick<MissionHostConfig, 'expectedModelProvider' | 'agyCliPath' | 'agyHome' | 'agyAuthMode'>>

export class MissionSandboxProbeError extends Error {
  constructor(readonly exitCode: number | null, readonly terminationSignal: NodeJS.Signals | null) {
    super('RH Mission sandbox startup probe did not complete successfully')
  }
}

export async function probeMissionSandbox(config: StartupConfig): Promise<void> {
  // This is the former unit ExecStartPre, now inside the Host's runtime lease.
  const child = childProcess.spawn(config.codexCliPath, [
    '-c', 'sandbox_mode="read-only"',
    '-c', 'shell_environment_policy.inherit="none"',
    '-c', 'shell_environment_policy.set.PATH="/usr/bin:/bin"',
    'sandbox', '--', '/usr/bin/true',
  ], {
    cwd: config.repoRoot,
    env: { PATH: '/usr/bin:/bin', CODEX_HOME: config.codexHome, HOME: os.homedir() },
    stdio: 'inherit',
  })
  let interrupted: NodeJS.Signals | null = null
  const interrupt = (signal: NodeJS.Signals) => {
    interrupted = signal
    child.kill(signal)
  }
  const onInterrupt = () => interrupt('SIGINT')
  const onTerminate = () => interrupt('SIGTERM')
  process.on('SIGINT', onInterrupt)
  process.on('SIGTERM', onTerminate)
  try {
    await new Promise<void>((resolve, reject) => {
      let failure: Error | undefined
      child.once('error', (error) => { failure = error })
      child.once('close', (code, signal) => {
        if (failure) reject(failure)
        else if (interrupted !== null || code !== 0 || signal !== null) reject(new MissionSandboxProbeError(code, signal ?? interrupted))
        else resolve()
      })
    })
  } finally {
    process.off('SIGINT', onInterrupt)
    process.off('SIGTERM', onTerminate)
  }
}

export async function acquireMissionStartupLock(
  config: StartupConfig,
  runSandboxProbe: boolean,
  checks: {
    account?: typeof assertSelectedAccountAvailable
    sandbox?: typeof probeMissionSandbox
  } = {},
): Promise<RuntimeLock> {
  const lock = await acquireRuntimeLock(config.lockPath, config.releaseSha)
  try {
    if (config.expectedModelProvider === 'antigravity') {
      if (!config.agyCliPath) {
        throw new Error('Antigravity provider startup requires a verified agyCliPath')
      }
      const cliStat = fs.statSync(config.agyCliPath)
      if (!cliStat.isFile()) {
        throw new Error(`Antigravity CLI is not a regular file: ${config.agyCliPath}`)
      }
      fs.accessSync(config.agyCliPath, fs.constants.X_OK)
      if (config.agyAuthMode !== 'gemini_api_key' && config.agyHome) {
        const homeStat = fs.statSync(config.agyHome)
        if (!homeStat.isDirectory()) {
          throw new Error(`Antigravity isolated home is not a directory: ${config.agyHome}`)
        }
      }
    } else {
      const checkAccount = checks.account ?? assertSelectedAccountAvailable
      checkAccount(config.codexHome)
      if (runSandboxProbe) await (checks.sandbox ?? probeMissionSandbox)(config)
    }
  } catch (error) {
    try {
      await lock.release()
    } catch (releaseError) {
      throw new AggregateError([error, releaseError], 'RH Mission startup failed and its runtime lock did not release')
    }
    throw error
  }
  return lock
}

/** The actual process composition; fixtures replace native/model execution, not the owners under test. */
export interface MissionHostProcessOverrides {
  config?: MissionHostConfig
  participantBoundaries?: ParticipantBoundaryFactory
}

export async function runMissionHostProcess(
  env: NodeJS.ProcessEnv = process.env,
  overrides: MissionHostProcessOverrides = {},
): Promise<void> {
  const recovery = parseMissionHostInvocation(process.argv.slice(2))
  const notificationConfiguration = readAgentCommunicationsNotificationConfig(env)
  const config = overrides.config ?? readMissionHostConfigFromEnvironment(env)
  clearAgentCommunicationsEnvironmentForChildren(process.env)
  if (notificationConfiguration.warning !== null) {
    process.stderr.write(`${JSON.stringify({
      status: 'warning',
      subsystem: 'agent_communications',
      event: 'notification_outbox_disabled',
      reason: notificationConfiguration.warning,
    })}\n`)
  }
  const lock = await acquireMissionStartupLock(config, recovery === null)
  const bridgeFactory: MissionOwnerBridgeFactory = () => new PythonMissionBridge(config)
  const boundaryFactory: CodexEpochBoundaryFactory = {
    create(goalWorkspaceRoot, callbacks) {
      return new CodexAppServerBoundary(config.codexCliPath, goalWorkspaceRoot, {
        restartOnUnexpectedExit: false,
        goalPolicy: researchGoalProcessConfig(config),
        trustedMcpServerIds: config.trustedMcpServerIds,
        trustedAppIds: config.trustedAppIds,
        dynamicToolHandler: callbacks.onDynamicToolCall,
        isIndependentDynamicToolRead: callbacks.isIndependentDynamicToolRead,
        preflightDynamicToolCall: callbacks.preflightDynamicToolCall,
        onGoalEpochDiagnostic: callbacks.onGoalEpochDiagnostic,
        onExecutionObservation: callbacks.onExecutionObservation,
        onNativeMaterialObserved: callbacks.onNativeMaterialObserved,
        onGoalTermination: callbacks.onGoalTermination,
        onMissionFence: callbacks.onMissionFence,
        onGoalEpochIdentityMaterialized: callbacks.onEpochIdentityMaterialized,
        onDescendantToolGrantRevoked: callbacks.onDescendantToolGrantRevoked,
      })
    },
  }
  const notificationSink = notificationConfiguration.config === null
    ? null
    : new LocalAgentCommunicationsNotificationOutbox(
        notificationConfiguration.config,
      )
  let executionObserver: MissionExecutionObserver | null = null
  const createHost = () => new MissionHost(
    config,
    bridgeFactory,
    boundaryFactory,
    undefined,
    undefined,
    undefined,
    notificationSink,
    () => consumePendingCheckpointStop(config.runtimeDir),
    () => consumePendingSingleEpochCanary(config.runtimeDir),
    executionObserver,
  )
  if (recovery !== null) {
    // No marker consumption, signal-to-resume handling, or host.run invocation
    // is reachable from this closed operator-only entry.
    const result = await reconcileStoppedEpochAndReleaseLock(createHost(), recovery, lock)
    process.stdout.write(`${JSON.stringify({ status: 'ok', mission_id: config.missionId, result })}\n`)
    return
  }
  const binding = { mission_id: config.missionId, release_sha: config.releaseSha, workspace_root: config.missionWorkspaceRoot }
  const abortController = new AbortController()
  let participantControl: ParticipantControl | null = null
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | null = null
  let shutdownRequested = false
  let shutdownOperationId: string | null = null
  const requestShutdown = () => {
    shutdownRequested = true
    shutdownOperationId ??= randomUUID()
    if (runtime !== null) runtime.beginShutdown(shutdownOperationId)
    else participantControl?.beginShutdown(shutdownOperationId)
    if (!abortController.signal.aborted) abortController.abort('operator_stop')
  }
  // Capture a process shutdown signal during ownership reconstruction too. The
  // in-process shutdown barrier fences admission without persisting an operator pause.
  process.on('SIGINT', requestShutdown)
  process.on('SIGTERM', requestShutdown)
  const rejectOldForceStop = () => process.stderr.write(`${JSON.stringify({ status: 'rejected', reason: 'Use exact participant control; singleton force-stop is retired.' })}\n`)
  process.on('SIGUSR2', rejectOldForceStop)
  const removeSignalHandlers = () => {
    process.off('SIGINT', requestShutdown)
    process.off('SIGTERM', requestShutdown)
    process.off('SIGUSR2', rejectOldForceStop)
  }
  try {
    executionObserver = new MissionExecutionObserver(config, {
      limits: config.observationLimits, source: await observeMissionProcessSource(config),
    })
  } catch {
    createLogger('rh_mission_host').error('rh_mission.observation_health', {
      mission_id: config.missionId, state: 'degraded', error_code: 'initialization_failed',
    })
  }
  let inference: InferenceBroker | undefined
  let participantBridge: PythonMissionBridge | null = null
  const notifications = new ParticipantNotifications(config.missionId, notificationSink, undefined, config.projectId)
  // The singleton class is reachable only above for exact historical stopped
  // execution reconciliation. The current runtime has one shared owner and
  // independently managed participant lifetimes.
  const quiescencePath = path.join(config.runtimeDir, 'participant-quiescence.json')
  try {
    await consumePendingForceStop(config.runtimeDir, createHost)
    try {
      await fs.promises.lstat(path.join(config.runtimeDir, SINGLE_EPOCH_CANARY_PENDING_FILE))
      throw new Error('An unresolved legacy single-epoch canary requires its original operator reconciliation before independent participant activation')
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    if (!overrides.participantBoundaries && config.expectedModelProvider !== 'antigravity') {
      const account = assertSelectedAccountAvailable(config.codexHome)
      const logger = createLogger('rh_mission_host')
      const scope = account && { deployment: account.deployment_id, selection: account.selection_revision,
        mission: config.missionId, release: config.releaseSha, invocation: process.env.INVOCATION_ID ?? '' }
      await fs.promises.mkdir(config.runtimeDir, { recursive: true, mode: 0o700 })
      inference = await InferenceBroker.open(config.runtimeDir, (event, data) => logger.info(event,
        { mission_id: config.missionId, selection_revision: scope?.selection, ...data }), scope)
    }
    const participantBoundaries: ParticipantBoundaryFactory = overrides.participantBoundaries ?? {
      create(workspaceRoot, callbacks, exclusions) {
        if (config.expectedModelProvider === 'antigravity') {
          if (!config.agyCliPath) {
            throw new Error('Antigravity provider requires config.agyCliPath')
          }
          const readOnlyRoots: string[] = [config.repoRoot]
          let shellBinPath: string | undefined
          try {
            const lean = JSON.parse(
              fs.readFileSync(path.join(config.repoRoot, RESEARCH_LEAN_PIN_RELATIVE_PATH), 'utf8'),
            ) as { install_root?: unknown }
            if (typeof lean.install_root === 'string' && path.isAbsolute(lean.install_root)) {
              readOnlyRoots.push(lean.install_root)
              shellBinPath = path.join(lean.install_root, 'bin')
            }
          } catch {
            // Optional Lean pin on non-Lean test fixtures.
          }
          return new AntigravityAcpBoundary(config.agyCliPath, workspaceRoot, {
            expectedBinarySha256: config.agyCliSha256,
            expectedModel: config.expectedModel,
            reasoningEffort: config.reasoningEffort,
            helperReasoningEffort: config.helperReasoningEffort,
            authMode: config.agyAuthMode ?? 'oauth_personal',
            agyHome: config.agyHome,
            geminiApiKey: config.agyGeminiApiKey,
            geminiBaseUrl: config.agyGeminiBaseUrl,
            readOnlyRoots,
            shellBinPath,
            pythonModulePath: path.join(config.repoRoot, 'native', 'research-python'),
            ...(exclusions ? { managedDynamicToolExclusions: exclusions } : {}),
            dynamicToolHandler: callbacks.onDynamicToolCall,
            onManagedToolParkedBeforeDispatch: callbacks.onManagedToolParkedBeforeDispatch,
            prepareManagedHelperTool: callbacks.prepareManagedHelperTool,
            preflightDynamicToolCall: callbacks.preflightDynamicToolCall,
            isIndependentDynamicToolRead: callbacks.isIndependentDynamicToolRead,
            onGoalEpochDiagnostic: callbacks.onGoalEpochDiagnostic,
            onExecutionObservation: callbacks.onExecutionObservation,
            onNativeMaterialObserved: callbacks.onNativeMaterialObserved,
            onGoalTermination: callbacks.onGoalTermination,
            onMissionFence: callbacks.onMissionFence,
            onManagedParticipantIdentityMaterialized: callbacks.onManagedParticipantIdentityMaterialized,
            onManagedParticipantBeforeRelease: callbacks.onManagedParticipantBeforeRelease,
            mayReleaseManagedParticipant: callbacks.mayReleaseManagedParticipant,
            onParticipantInputOpportunity: callbacks.onParticipantInputOpportunity,
            onManagedHelperInputOpportunity: callbacks.onManagedHelperInputOpportunity,
          })
        }
        return new CodexAppServerBoundary(config.codexCliPath, workspaceRoot, {
          managedInferenceSocket: inference?.address,
          restartOnUnexpectedExit: false,
          ...(exclusions ? { managedDynamicToolExclusions: exclusions } : {}),
          goalPolicy: researchGoalProcessConfig(config),
          trustedMcpServerIds: config.trustedMcpServerIds, trustedAppIds: config.trustedAppIds,
          dynamicToolHandler: callbacks.onDynamicToolCall,
          onManagedToolParkedBeforeDispatch: callbacks.onManagedToolParkedBeforeDispatch,
          prepareManagedHelperTool: callbacks.prepareManagedHelperTool,
          preflightDynamicToolCall: callbacks.preflightDynamicToolCall,
          isIndependentDynamicToolRead: callbacks.isIndependentDynamicToolRead,
          onGoalEpochDiagnostic: callbacks.onGoalEpochDiagnostic,
          onExecutionObservation: callbacks.onExecutionObservation,
          onNativeMaterialObserved: callbacks.onNativeMaterialObserved,
          onGoalTermination: callbacks.onGoalTermination, onMissionFence: callbacks.onMissionFence,
          onManagedParticipantIdentityMaterialized: callbacks.onManagedParticipantIdentityMaterialized,
          onManagedParticipantBeforeRelease: async identity => {
            await callbacks.onManagedParticipantBeforeRelease(identity)
            inference?.register(identity.threadId, identity.executionId, callbacks.participantRole ?? 'unknown')
          },
          mayReleaseManagedParticipant: callbacks.mayReleaseManagedParticipant,
          onParticipantInputOpportunity: callbacks.onParticipantInputOpportunity,
          onManagedHelperInputOpportunity: callbacks.onManagedHelperInputOpportunity,
        })
      },
    }
    participantBridge = new PythonMissionBridge(config)
    // Initialization reconstructs ownership only. No native participant starts
    // until host.run below, so this failure path has no created native work.
    runtime = await createParticipantRuntime(config, participantBridge, participantBoundaries, executionObserver, notifications, async control => {
      participantControl = control
      if (shutdownRequested) {
        control.beginShutdown(shutdownOperationId!)
        if (!abortController.signal.aborted) abortController.abort('operator_stop')
      }
    }, {
      onBeforeAdmission: async () => {
        try { await fs.promises.unlink(quiescencePath) }
        catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
      },
    })
    await runtime.server.start()
  } catch (error) {
    const failures: unknown[] = [error]
    await inference?.close().catch(e => failures.push(e))
    // Initialization is no longer accepting signals. Close initialized owners
    // before releasing this process's runtime lease.
    removeSignalHandlers()
    let closed = false
    try {
      if (runtime !== null) await runtime.close()
      else {
        await participantBridge?.close()
        await (participantControl as ParticipantControl | null)?.close()
      }
      closed = true
    } catch (closeError) { failures.push(closeError) }
    // No native run has started on this path. Still, a failed owner close is
    // not permission to release its lease or publish a quiescence assertion.
    if (closed) {
      await executionObserver?.close().catch(() => undefined)
      try { await lock.release() } catch (releaseError) { failures.push(releaseError) }
    }
    throw failures.length === 1 ? error : new AggregateError(failures, 'Participant Host initialization and cleanup failed')
  }
  let failure: unknown
  let failed = false
  let legacyStopOperationId: string | null = null
  try {
    if (shutdownRequested) requestShutdown()
    const oldCheckpointMarker = path.join(config.runtimeDir, CHECKPOINT_STOP_PENDING_FILE)
    try {
      const marker = await fs.promises.lstat(oldCheckpointMarker)
      if (!marker.isFile() || marker.isSymbolicLink() || marker.size !== 0) throw new Error('Legacy stop marker is not an empty regular file')
      // Preserve an already-issued explicit stop across the deployment transition;
      // do not wait for or manufacture a scientific terminal checkpoint.
      legacyStopOperationId = randomUUID()
      await runtime.control.execute({ operation_id: legacyStopOperationId, operation: 'pause', binding,
        input: { reason: 'operator', detail: 'Native operator requested this Host to stop.' } })
      if (!abortController.signal.aborted) abortController.abort('operator_stop')
      await fs.promises.unlink(oldCheckpointMarker)
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    const result = await runtime.host.run(abortController.signal)
    process.stdout.write(`${JSON.stringify({ status: 'ok', mission_id: config.missionId, result })}\n`)
  } catch (error) {
    failed = true
    failure = error
    requestShutdown()
    process.stderr.write(`${JSON.stringify({ status: 'error', subsystem: 'participant_run', operation_id: shutdownOperationId,
      failure: runtime.host.describeFailure(error) })}\n`)
    if (shutdownOperationId !== null) notifications.hostFailure(shutdownOperationId, error)
  }
  // Keep the control socket and runtime lease while any calculation, source
  // finalizer or unknown original operation prevents an actual stopping point.
  // Operator readback exposes the pending reason; elapsed time is not containment.
  if (legacyStopOperationId !== null) {
    while (true) {
      const original = await runtime.control.execute({ operation_id: randomUUID(), operation: 'operation', binding, input: { operation_id: legacyStopOperationId } })
      const operation = original.operation as Record<string, unknown> | undefined
      if (operation?.state === 'completed') break
      await new Promise<void>(resolve => setTimeout(resolve, config.pollIntervalMs))
    }
  }
  if (shutdownOperationId !== null) {
    const shutdownDiagnostics = createShutdownWaitDiagnosticLogger({
      subsystem: 'participant_shutdown',
      operationId: shutdownOperationId,
      describeFailure: error => runtime.host.describeFailure(error),
    })
    while (true) {
      try {
        const participants = await runtime.host.pause('operator_stop')
        const current = await runtime.control.execute({ operation_id: randomUUID(), operation: 'status', binding, input: {} })
        if (participants.status === 'stopped'
            && (current.host as { recovery?: { status?: string } } | undefined)?.recovery?.status === 'ready') break
        shutdownDiagnostics.recordPending(participants, current)
      } catch (error) {
        shutdownDiagnostics.recordError(error)
        /* Keep the socket and lease until participants and recovery settle. */
      }
      await new Promise<void>(resolve => setTimeout(resolve, config.pollIntervalMs))
    }
  }
  let stoppedStatus = await runtime.control.execute({ operation_id: randomUUID(), operation: 'status', binding, input: {} })
  while ((stoppedStatus.host as { recovery?: { status?: string } } | undefined)?.recovery?.status !== 'ready') {
    await new Promise<void>(resolve => setTimeout(resolve, config.pollIntervalMs))
    stoppedStatus = await runtime.control.execute({ operation_id: randomUUID(), operation: 'status', binding, input: {} })
  }
  let firstCloseFailure: unknown = null
  const closeWaitDiagnostics = createShutdownWaitDiagnosticLogger({
    subsystem: 'participant_close_wait',
    operationId: shutdownOperationId ?? legacyStopOperationId ?? null,
    describeFailure: error => runtime.host.describeFailure(error),
  })
  while (true) {
    try { await runtime.close(); break }
    catch (error) {
      if (firstCloseFailure === null) {
        firstCloseFailure = error
        failure = failed ? new AggregateError([failure, error], 'Participant failure and incomplete owner close') : error
        failed = true
        process.stderr.write(`${JSON.stringify({ status: 'pending', subsystem: 'participant_close', error: serializeErrorForLog(error) })}\n`)
      }
    }
    // An unfinished close retains its socket and lease. Revisit it only after
    // the actual stopping and source owners again establish their readiness;
    // a prior completed pause receipt alone is not fresh containment evidence.
    while (true) {
      await new Promise<void>(resolve => setTimeout(resolve, config.pollIntervalMs))
      try {
        const participants = await runtime.host.pause('operator_stop', shutdownOperationId ?? legacyStopOperationId ?? undefined)
        stoppedStatus = await runtime.control.execute({ operation_id: randomUUID(), operation: 'status', binding, input: {} })
        if (participants.status === 'stopped'
            && (stoppedStatus.host as { recovery?: { status?: string } } | undefined)?.recovery?.status === 'ready') break
        closeWaitDiagnostics.recordPending(participants, stoppedStatus)
      } catch (error) {
        closeWaitDiagnostics.recordError(error)
        /* The affected owner remains unresolved and visible through control. */
      }
    }
  }
  await inference?.close()
  // The socket has now stopped accepting operations and its accepted work has
  // drained. Retain that final control state, not a snapshot taken before close.
  stoppedStatus = await runtime.control.execute({ operation_id: randomUUID(), operation: 'status', binding, input: {} })
  if ((stoppedStatus.host as { recovery?: { status?: string } } | undefined)?.recovery?.status !== 'ready') {
    throw new Error('Participant recovery did not remain settled through Host close')
  }
  removeSignalHandlers()
  const quiescence = { schema_version: 'workstation_control.rh_participant_quiescence.v1',
    ...binding, runtime_dir: config.runtimeDir, completed_at: new Date().toISOString(), status: 'quiescent',
    host_status: stoppedStatus.host, control_state: stoppedStatus.state }
  const temporary = `${quiescencePath}.${randomUUID()}.tmp`
  const handle = await fs.promises.open(temporary, 'wx', 0o600)
  try { await handle.writeFile(JSON.stringify(quiescence)); await handle.sync() } finally { await handle.close() }
  await fs.promises.rename(temporary, quiescencePath)
  const parentDirectory = await fs.promises.open(config.runtimeDir, 'r')
  try { await parentDirectory.sync() } finally { await parentDirectory.close() }

  // Research and required containment have finished; diagnostic drain is bounded
  // independently and cannot turn their outcome into a Mission failure.
  let observationDrainTimer: NodeJS.Timeout | undefined
  await Promise.race([
    executionObserver?.close().catch(() => undefined) ?? Promise.resolve(),
    new Promise<void>((resolve) => { observationDrainTimer = setTimeout(resolve, 2000) }),
  ])
  if (observationDrainTimer) clearTimeout(observationDrainTimer)
  try {
    await lock.release()
  } catch (error) {
    failure = failed
      ? new AggregateError([failure, error], 'RH Mission Host failed and its runtime lock did not release')
      : error
    failed = true
  }
  if (failed) {
    throw failure
  }
}

if (isDirectEntryPoint()) {
  runMissionHostProcess().catch((error: unknown) => {
    process.stderr.write(`${JSON.stringify({
      status: 'error',
      error_class: errorClassForLog(error),
      ...jsonRpcErrorFieldsForLog(error),
      error: serializeErrorForLog(error),
    })}\n`)
    process.exitCode = error instanceof MissionSandboxProbeError && error.exitCode !== null && error.exitCode > 0
      ? error.exitCode : 1
  })
}
