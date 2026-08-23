import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { TextDecoder } from 'node:util'

import type {
  BoundedGoalEpochIdentity,
  BoundedGoalEpochRequest,
  DynamicToolCall,
  DynamicToolCallResult,
  GoalEpochMaterializedIdentity,
  GoalEpochNativeMaterialObservation,
  GoalEpochOperationContext,
  GoalEpochState,
  GoalEpochStopContext as CodexGoalStopContext,
  GoalEpochStopReason,
  GoalEpochStopResult,
} from '../../../packages/codex-thread-core/dist/index.js'
import { GoalEpochCancelledError } from '../../../packages/codex-thread-core/dist/index.js'

import type { MissionHostConfig } from './config.js'
import {
  MissionBridgeCancelledError,
  MissionBridgeError,
  type ExecutiveEpochBinding,
  type ExecutiveRole,
  type JsonObject,
  type MissionOwnerBridge,
  type OpenExecutiveEpochInput,
} from './mission-bridge.js'

export const HOST_STATE_SCHEMA_VERSION = 'workstation_control.rh_mission_host_state.v3'
const MISSION_TOOL_NAME = 'rh_mission'
const MISSION_PAGE_TOOL_NAME = 'rh_mission_page'
const INLINE_TOOL_RESULT_BYTES = 512 * 1024
const TOOL_RESULT_PAGE_BYTES = 512 * 1024
const TOOL_RESULT_DIRECTORY = '.rh-mission-owner-results'
const TOOL_RESULT_FILE = /^result\.[0-9a-f]{8}-[0-9a-f]{4}-[4-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.json$/
const USAGE_LIMITED_REASON = 'usageLimited'
const USAGE_LIMITED_STOP = 'usage_limited' as GoalEpochStopReason

export interface CodexEpochBoundary {
  start(signal?: AbortSignal): Promise<void>
  stop(): Promise<void>
  startBoundedGoalEpoch(
    request: BoundedGoalEpochRequest,
    signal?: AbortSignal,
  ): Promise<BoundedGoalEpochIdentity>
  readGoalEpochState(threadId: string, signal?: AbortSignal): Promise<GoalEpochState>
  stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recovery?: Readonly<{
      phase: 'pending' | 'registered'
      expectedObjective: string
    }>,
  ): Promise<GoalEpochStopResult>
  finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState>
}

export interface CodexEpochBoundaryCallbacks {
  onDynamicToolCall(
    call: DynamicToolCall,
    context: GoalEpochOperationContext,
  ): Promise<DynamicToolCallResult>
  onNativeMaterialObserved(
    observation: GoalEpochNativeMaterialObservation,
    context: GoalEpochOperationContext,
  ): Promise<void>
  onGoalTermination(context: CodexGoalStopContext): Promise<void>
  onMissionFence(context: CodexGoalStopContext): Promise<void>
  onEpochIdentityMaterialized(identity: GoalEpochMaterializedIdentity): Promise<void>
}

export interface CodexEpochBoundaryFactory {
  create(goalWorkspaceRoot: string, callbacks: CodexEpochBoundaryCallbacks): CodexEpochBoundary
}

export interface ActiveGoalState {
  role: ExecutiveRole
  phase: 'pending' | 'registered'
  threadId: string
  objective: string
  workspaceRoot: string
  openingDisposition: 'initial' | 'undecided'
  executiveEpochId: string | null
  failureReason: string | null
}

export interface ContinuityState {
  kind: 'checkpoint' | 'executive_epoch' | 'failed_epoch'
  ownerId: string
  disposition: string | null
  failureReason: string | null
  epochThreadId: string
}

export interface MissionHostState {
  schemaVersion: typeof HOST_STATE_SCHEMA_VERSION
  missionId: string
  activeGoal: ActiveGoalState | null
  continuity: ContinuityState | null
  updatedAt: string
}

export interface MissionHostStateStore {
  load(): Promise<MissionHostState>
  save(state: MissionHostState): Promise<void>
}

export interface MissionHostRunResult {
  status:
    | 'stopped_semantically'
    | 'usage_limited'
    | 'operator_stopped'
  completedEpochs: number
  finalContinuity: ContinuityState | null
}

type PendingEpochStart = Readonly<{
  role: ExecutiveRole
  objective: string
  workspaceRoot: string
}>

type Sleep = (milliseconds: number) => Promise<void>
type GoalWorkspaceAllocator = () => Promise<string>
export type MissionOwnerBridgeFactory = () => MissionOwnerBridge
type EpochMonitorResult =
  | Readonly<{ status: 'completed'; continuity: ContinuityState; reconstruction: JsonObject }>
  | Readonly<{ status: 'usage_limited' }>
  | Readonly<{ status: 'operator_stop' }>

type PagedToolResult = Readonly<{
  threadId: string
  filePath: string
  totalBytes: number
  device: number
  inode: number
  modifiedMs: number
  validOffsets: Set<number>
}>

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function requiredText(value: unknown, label: string): string {
  if (typeof value !== 'string' || !value || value.trim() !== value) {
    throw new Error(`${label} must be one non-empty trimmed string`)
  }
  return value
}

function exactKeys(value: Record<string, unknown>, expected: readonly string[]): boolean {
  const actual = Object.keys(value).sort()
  const wanted = [...expected].sort()
  return actual.length === wanted.length && actual.every((key, index) => key === wanted[index])
}

function pathKey(value: string): string {
  const resolved = path.resolve(value)
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

function pathIsStrictlyWithin(value: string, parent: string): boolean {
  const relative = path.relative(pathKey(parent), pathKey(value))
  return Boolean(relative) && !relative.startsWith('..') && !path.isAbsolute(relative)
}

function defaultState(config: MissionHostConfig): MissionHostState {
  return {
    schemaVersion: HOST_STATE_SCHEMA_VERSION,
    missionId: config.missionId,
    activeGoal: null,
    continuity: null,
    updatedAt: new Date().toISOString(),
  }
}

function assertContinuity(value: unknown): asserts value is ContinuityState {
  if (
    !isRecord(value) ||
    !exactKeys(value, ['kind', 'ownerId', 'disposition', 'failureReason', 'epochThreadId']) ||
    !['checkpoint', 'executive_epoch', 'failed_epoch'].includes(String(value.kind))
  ) {
    throw new Error('RH Mission Host continuity has the wrong lean shape')
  }
  requiredText(value.ownerId, 'continuity ownerId')
  requiredText(value.epochThreadId, 'continuity epochThreadId')
  if (value.disposition !== null && (typeof value.disposition !== 'string' || !value.disposition)) {
    throw new Error('RH Mission Host continuity disposition is invalid')
  }
  if (value.failureReason !== null && (typeof value.failureReason !== 'string' || !value.failureReason)) {
    throw new Error('RH Mission Host continuity failureReason is invalid')
  }
  if (
    (value.kind === 'failed_epoch') !== (value.failureReason !== null) ||
    (value.kind === 'executive_epoch' && value.disposition !== 'stop') ||
    (value.kind === 'failed_epoch' && value.disposition !== null)
  ) {
    throw new Error('RH Mission Host continuity fields disagree with its kind')
  }
}

function assertActiveGoal(value: unknown, config: MissionHostConfig): asserts value is ActiveGoalState {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'role',
      'phase',
      'threadId',
      'objective',
      'workspaceRoot',
      'openingDisposition',
      'executiveEpochId',
      'failureReason',
    ]) ||
    !['predecessor', 'fresh_successor'].includes(String(value.role)) ||
    !['pending', 'registered'].includes(String(value.phase))
  ) {
    throw new Error('RH Mission Host active Goal has the wrong lean shape')
  }
  requiredText(value.threadId, 'active Goal threadId')
  requiredText(value.objective, 'active Goal objective')
  const workspaceRoot = requiredText(value.workspaceRoot, 'active Goal workspaceRoot')
  if (
    !path.isAbsolute(workspaceRoot) ||
    pathKey(path.dirname(workspaceRoot)) !== pathKey(config.goalsRoot) ||
    pathKey(workspaceRoot) === pathKey(config.missionWorkspaceRoot)
  ) {
    throw new Error('RH Mission Host active Goal workspace is outside the configured Goal root')
  }
  const opening = value.openingDisposition
  if (
    (value.role === 'predecessor' && opening !== 'initial') ||
    (value.role === 'fresh_successor' && opening !== 'undecided')
  ) {
    throw new Error('RH Mission Host active Goal opening disposition differs from its role')
  }
  const id = value.executiveEpochId
  if (id !== null) {
    requiredText(id, 'active Goal executiveEpochId')
  }
  if (value.failureReason !== null) {
    requiredText(value.failureReason, 'active Goal failureReason')
  }
}

function assertMissionHostState(value: unknown, config: MissionHostConfig): asserts value is MissionHostState {
  if (
    !isRecord(value) ||
    !exactKeys(value, [
      'schemaVersion',
      'missionId',
      'activeGoal',
      'continuity',
      'updatedAt',
    ]) ||
    value.schemaVersion !== HOST_STATE_SCHEMA_VERSION ||
    value.missionId !== config.missionId ||
    typeof value.updatedAt !== 'string' ||
    !Number.isFinite(Date.parse(value.updatedAt))
  ) {
    throw new Error('RH Mission Host state differs from the lean current schema')
  }
  if (value.activeGoal !== null) {
    assertActiveGoal(value.activeGoal, config)
  }
  if (value.continuity !== null) {
    assertContinuity(value.continuity)
  }
  if (
    value.activeGoal !== null &&
    value.continuity !== null &&
    value.continuity.epochThreadId === value.activeGoal.threadId &&
    value.continuity.kind === 'failed_epoch'
  ) {
    throw new Error('RH Mission Host cannot retain a failed continuity as the same active Goal')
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
    assertMissionHostState(value, this.config)
    return value
  }

  async save(state: MissionHostState): Promise<void> {
    assertMissionHostState(state, this.config)
    await fs.promises.mkdir(path.dirname(this.config.statePath), { recursive: true, mode: 0o700 })
    const temporaryPath = `${this.config.statePath}.${process.pid}.${randomUUID()}.tmp`
    const persisted = { ...state, updatedAt: new Date().toISOString() }
    await fs.promises.writeFile(temporaryPath, `${JSON.stringify(persisted)}\n`, {
      encoding: 'utf8',
      flag: 'wx',
      mode: 0o600,
    })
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
    throw new Error('RH Goal root must be one private ordinary directory')
  }
  const realGoalsRoot = await fs.promises.realpath(config.goalsRoot)
  const realMissionWorkspace = await fs.promises.realpath(config.missionWorkspaceRoot)
  if (
    pathKey(realGoalsRoot) === pathKey(realMissionWorkspace) ||
    pathIsStrictlyWithin(realGoalsRoot, realMissionWorkspace) ||
    pathIsStrictlyWithin(realMissionWorkspace, realGoalsRoot)
  ) {
    throw new Error('RH Goal root must be separate from the owner workspace')
  }
  const workspaceRoot = path.join(config.goalsRoot, `epoch-${randomUUID()}`)
  await fs.promises.mkdir(workspaceRoot, { recursive: false, mode: 0o700 })
  return workspaceRoot
}

async function requireFreshGoalWorkspace(config: MissionHostConfig, workspaceRoot: string): Promise<void> {
  if (
    !path.isAbsolute(workspaceRoot) ||
    pathKey(path.dirname(workspaceRoot)) !== pathKey(config.goalsRoot) ||
    pathKey(workspaceRoot) === pathKey(config.missionWorkspaceRoot)
  ) {
    throw new Error('RH Goal workspace must be a direct child of the configured Goal root')
  }
  const stat = await fs.promises.lstat(workspaceRoot)
  const realWorkspace = await fs.promises.realpath(workspaceRoot)
  const realGoalsRoot = await fs.promises.realpath(config.goalsRoot)
  if (
    !stat.isDirectory() ||
    stat.isSymbolicLink() ||
    (process.platform !== 'win32' && (stat.mode & 0o022) !== 0) ||
    !pathIsStrictlyWithin(realWorkspace, realGoalsRoot) ||
    (await fs.promises.readdir(workspaceRoot)).length !== 0
  ) {
    throw new Error('RH Goal workspace must be a fresh private directory inside the Goal root')
  }
}

function dynamicToolFailurePayload(error: unknown): JsonObject {
  const detail =
    error instanceof MissionBridgeError
      ? { type: error.name, message: error.message, owner_errors: error.ownerErrors }
      : { type: 'MissionHostError', message: error instanceof Error ? error.message : String(error) }
  return { status: 'error', error: detail }
}

function isLocalMaterialCaptureRejection(error: unknown): boolean {
  if (!(error instanceof MissionBridgeError) || error.ownerErrors.length === 0) {
    return false
  }
  const localCodes = new Set([
    'invalid_invocation',
    'mission_host_bridge_request_invalid',
    'mission_operation_request_invalid',
    'stale_command',
  ])
  return error.ownerErrors.every(
    (item) => isRecord(item) && typeof item.code === 'string' && localCodes.has(item.code),
  )
}

function checkpointFromCall(request: unknown, result: JsonObject, threadId: string): ContinuityState | null {
  if (
    !isRecord(request) ||
    request.operation !== 'checkpoint' ||
    !isRecord(request.input) ||
    result.status !== 'completed' ||
    result.operation !== 'checkpoint' ||
    !isRecord(result.result)
  ) {
    return null
  }
  return {
    kind: 'checkpoint',
    ownerId: requiredText(result.result.record_id, 'checkpoint result.record_id'),
    disposition: requiredText(request.input.disposition, 'checkpoint input.disposition'),
    failureReason: null,
    epochThreadId: threadId,
  }
}

function continuityFromReconstruction(
  reconstruction: JsonObject,
  epochThreadId: string,
  active?: ActiveGoalState,
): ContinuityState | null {
  if (reconstruction.canonical_effect !== 'none') {
    throw new Error('Mission owner reconstruction reported a canonical effect')
  }
  const headKind = isRecord(reconstruction.continuity_head)
    ? reconstruction.continuity_head.kind
    : null
  const checkpoint = reconstruction.current_checkpoint
  if (headKind === 'continuation_checkpoint' && isRecord(checkpoint) && isRecord(checkpoint.document)) {
    const terminalFact = checkpoint.document.terminal_fact
    const executiveEpochId = checkpoint.document.executive_epoch_id
    if (
      isRecord(terminalFact) &&
      isRecord(checkpoint.reference) &&
      typeof checkpoint.reference.id === 'string' &&
      checkpoint.reference.id &&
      typeof executiveEpochId === 'string' &&
      executiveEpochId &&
      (!active?.executiveEpochId || executiveEpochId === active.executiveEpochId)
    ) {
      return {
        kind: 'checkpoint',
        ownerId: checkpoint.reference.id,
        disposition: requiredText(terminalFact.disposition, 'checkpoint terminal disposition'),
        failureReason: null,
        epochThreadId,
      }
    }
  }
  const failed = reconstruction.failed_epoch_interval
  if (headKind === 'failed_executive_epoch' && isRecord(failed) && isRecord(failed.document)) {
    const executiveEpochId = failed.document.executive_epoch_id
    const failureReason = failed.document.failure_reason
    if (
      typeof executiveEpochId === 'string' &&
      executiveEpochId &&
      typeof failureReason === 'string' &&
      failureReason &&
      (!active?.executiveEpochId || executiveEpochId === active.executiveEpochId)
    ) {
      return {
        kind: 'failed_epoch',
        ownerId: executiveEpochId,
        disposition: null,
        failureReason,
        epochThreadId,
      }
    }
  }
  return null
}

function sameContinuity(left: ContinuityState, right: ContinuityState): boolean {
  return (
    left.kind === right.kind &&
    left.ownerId === right.ownerId &&
    left.disposition === right.disposition &&
    left.failureReason === right.failureReason
  )
}

function objectiveForRole(config: MissionHostConfig, role: ExecutiveRole): string {
  return role === 'predecessor'
    ? config.objective
    : `${config.objective} Continue from the reconstructed durable frontier using independent mathematical judgment.`
}

function operationSignal(
  operatorSignal: AbortSignal | undefined,
  context: GoalEpochOperationContext,
): AbortSignal {
  if (!operatorSignal || operatorSignal === context.signal) {
    return context.signal
  }
  return AbortSignal.any([operatorSignal, context.signal])
}

export class MissionHost {
  private state: MissionHostState | null = null
  private bridge: MissionOwnerBridge | null = null
  private pendingStart: PendingEpochStart | null = null
  private activeGoal: ActiveGoalState | null = null
  private activeBoundary: CodexEpochBoundary | null = null
  private operatorSignal: AbortSignal | undefined
  private readonly pagedToolResults = new Map<string, PagedToolResult>()
  private recovering = false
  private completedEpochsThisRun = 0

  constructor(
    private readonly config: MissionHostConfig,
    private readonly bridgeFactory: MissionOwnerBridgeFactory,
    private readonly boundaryFactory: CodexEpochBoundaryFactory,
    private readonly stateStore: MissionHostStateStore = new JsonMissionHostStateStore(config),
    private readonly sleep: Sleep = defaultSleep,
    private readonly allocateGoalWorkspace: GoalWorkspaceAllocator = () => allocateEmptyGoalWorkspace(config),
  ) {}

  private requireState(): MissionHostState {
    if (!this.state) {
      throw new Error('RH Mission Host state is not loaded')
    }
    return this.state
  }

  private requireBridge(): MissionOwnerBridge {
    if (!this.bridge) {
      throw new Error('RH Mission owner bridge is not bound')
    }
    return this.bridge
  }

  private requireActive(): ActiveGoalState {
    if (!this.activeGoal) {
      throw new Error('RH Mission Host has no active Goal')
    }
    return this.activeGoal
  }

  private activeBinding(active = this.requireActive()): ExecutiveEpochBinding {
    if (!active.executiveEpochId) {
      throw new Error('RH Mission owner Executive Epoch is not open')
    }
    return {
      role: active.role,
      rootThreadId: active.threadId,
      executiveEpochId: active.executiveEpochId,
    }
  }

  private async saveState(): Promise<void> {
    const state = this.requireState()
    state.updatedAt = new Date().toISOString()
    assertMissionHostState(state, this.config)
    await this.stateStore.save(structuredClone(state))
  }

  private async requirePrivateToolResultDirectory(): Promise<string> {
    const runtimeStat = await fs.promises.lstat(this.config.runtimeDir)
    const directory = path.join(this.config.runtimeDir, TOOL_RESULT_DIRECTORY)
    const directoryStat = await fs.promises.lstat(directory)
    const realRuntime = await fs.promises.realpath(this.config.runtimeDir)
    const realDirectory = await fs.promises.realpath(directory)
    const realGoalsRoot = await fs.promises.realpath(this.config.goalsRoot)
    if (
      !runtimeStat.isDirectory() ||
      runtimeStat.isSymbolicLink() ||
      !directoryStat.isDirectory() ||
      directoryStat.isSymbolicLink() ||
      !pathIsStrictlyWithin(realDirectory, realRuntime) ||
      pathKey(realRuntime) === pathKey(realGoalsRoot) ||
      pathIsStrictlyWithin(realRuntime, realGoalsRoot) ||
      pathIsStrictlyWithin(realGoalsRoot, realRuntime) ||
      (process.platform !== 'win32' && (directoryStat.mode & 0o022) !== 0)
    ) {
      throw new Error('RH Mission result transport requires one private Host runtime directory')
    }
    return directory
  }

  private async removePagedToolResult(handle: string, result: PagedToolResult): Promise<void> {
    const directory = path.join(this.config.runtimeDir, TOOL_RESULT_DIRECTORY)
    if (
      !TOOL_RESULT_FILE.test(`${handle}.json`) ||
      pathKey(path.dirname(result.filePath)) !== pathKey(directory) ||
      path.basename(result.filePath) !== `${handle}.json`
    ) {
      throw new Error('RH Mission result transport file escaped its owned directory')
    }
    try {
      const stat = await fs.promises.lstat(result.filePath)
      if (stat.isDirectory()) {
        throw new Error('RH Mission result transport path became a directory before cleanup')
      }
      await fs.promises.unlink(result.filePath)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') {
        throw error
      }
    }
    this.pagedToolResults.delete(handle)
    try {
      await fs.promises.rmdir(directory)
    } catch (error) {
      if (!['ENOENT', 'ENOTEMPTY'].includes(String((error as NodeJS.ErrnoException).code))) {
        throw error
      }
    }
  }

  private async cleanupPagedToolResults(threadId: string): Promise<void> {
    for (const [handle, result] of this.pagedToolResults) {
      if (result.threadId === threadId) {
        await this.removePagedToolResult(handle, result)
      }
    }
  }

  private async cleanupStalePagedToolResults(): Promise<void> {
    let directoryStat: fs.Stats
    const directory = path.join(this.config.runtimeDir, TOOL_RESULT_DIRECTORY)
    try {
      directoryStat = await fs.promises.lstat(directory)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') {
        return
      }
      throw error
    }
    if (
      !directoryStat.isDirectory() ||
      directoryStat.isSymbolicLink()
    ) {
      return
    }
    const realRuntime = await fs.promises.realpath(this.config.runtimeDir)
    const realDirectory = await fs.promises.realpath(directory)
    if (!pathIsStrictlyWithin(realDirectory, realRuntime)) {
      throw new Error('RH Mission stale-result directory escaped its Host runtime')
    }
    for (const entry of await fs.promises.readdir(directory, { withFileTypes: true })) {
      if (
        (!entry.isFile() && !entry.isSymbolicLink()) ||
        !TOOL_RESULT_FILE.test(entry.name)
      ) {
        continue
      }
      const filePath = path.join(directory, entry.name)
      const stat = await fs.promises.lstat(filePath)
      if (!stat.isDirectory()) {
        await fs.promises.unlink(filePath)
      }
    }
    try {
      await fs.promises.rmdir(directory)
    } catch (error) {
      if (!['ENOENT', 'ENOTEMPTY'].includes(String((error as NodeJS.ErrnoException).code))) {
        throw error
      }
    }
  }

  private async readToolResultPage(
    active: ActiveGoalState,
    argumentsValue: unknown,
  ): Promise<JsonObject> {
    if (!isRecord(argumentsValue) || !exactKeys(argumentsValue, ['handle', 'offset'])) {
      throw new Error('RH Mission result page request has the wrong closed shape')
    }
    const handle = requiredText(argumentsValue.handle, 'result page handle')
    const offset = argumentsValue.offset
    if (!Number.isSafeInteger(offset) || (offset as number) < 0) {
      throw new Error('result page offset must be one non-negative integer')
    }
    const result = this.pagedToolResults.get(handle)
    if (!result || result.threadId !== active.threadId) {
      throw new Error('result page handle is not owned by the active Goal')
    }
    if (!result.validOffsets.has(offset as number)) {
      throw new Error('result page offset must continue from a previously returned page')
    }
    const expectedDirectory = path.join(this.config.runtimeDir, TOOL_RESULT_DIRECTORY)
    if (
      pathKey(path.dirname(result.filePath)) !== pathKey(expectedDirectory) ||
      path.basename(result.filePath) !== `${handle}.json`
    ) {
      throw new Error('RH Mission result page escaped Host-private runtime storage')
    }
    const pathStat = await fs.promises.lstat(result.filePath)
    if (
      !pathStat.isFile() ||
      pathStat.isSymbolicLink() ||
      pathStat.dev !== result.device ||
      pathStat.ino !== result.inode ||
      pathStat.size !== result.totalBytes ||
      pathStat.mtimeMs !== result.modifiedMs
    ) {
      throw new Error('RH Mission result page changed after Host storage')
    }
    const pageLength = Math.min(TOOL_RESULT_PAGE_BYTES, result.totalBytes - (offset as number))
    const buffer = Buffer.alloc(pageLength)
    const file = await fs.promises.open(
      result.filePath,
      fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW,
    )
    let bytesRead = 0
    try {
      const openedStat = await file.stat()
      if (
        openedStat.dev !== result.device ||
        openedStat.ino !== result.inode ||
        openedStat.size !== result.totalBytes ||
        openedStat.mtimeMs !== result.modifiedMs
      ) {
        throw new Error('RH Mission result page identity changed while opening')
      }
      if (pageLength > 0) {
        const read = await file.read(buffer, 0, pageLength, offset as number)
        bytesRead = read.bytesRead
      }
    } finally {
      await file.close()
    }
    let safeLength = bytesRead
    let content = ''
    for (;;) {
      try {
        content = new TextDecoder('utf-8', { fatal: true }).decode(buffer.subarray(0, safeLength))
        break
      } catch (error) {
        safeLength -= 1
        if (safeLength < Math.max(0, bytesRead - 3)) {
          throw new Error('stored RH Mission result is not valid UTF-8', { cause: error })
        }
      }
    }
    const nextOffset = (offset as number) + safeLength
    result.validOffsets.add(nextOffset)
    const page = {
      transport: 'host_private_json_pages',
      handle,
      encoding: 'utf-8',
      offset,
      content,
      next_offset: nextOffset,
      total_bytes: result.totalBytes,
      complete: nextOffset === result.totalBytes,
    }
    if (page.complete) {
      await this.removePagedToolResult(handle, result)
    }
    return page
  }

  private async projectDynamicToolResult(
    active: ActiveGoalState,
    payload: JsonObject,
    success: boolean,
  ): Promise<DynamicToolCallResult> {
    const encoded = JSON.stringify(payload)
    if (Buffer.byteLength(encoded, 'utf8') <= INLINE_TOOL_RESULT_BYTES) {
      return {
        success,
        contentItems: [{ type: 'inputText', text: encoded }],
      }
    }
    const directory = path.join(this.config.runtimeDir, TOOL_RESULT_DIRECTORY)
    await fs.promises.mkdir(directory, { recursive: true, mode: 0o700 })
    await this.requirePrivateToolResultDirectory()
    const handle = `result.${randomUUID()}`
    const filePath = path.join(directory, `${handle}.json`)
    await fs.promises.writeFile(filePath, encoded, { encoding: 'utf8', flag: 'wx', mode: 0o600 })
    const stored = await fs.promises.lstat(filePath)
    if (!stored.isFile() || stored.isSymbolicLink()) {
      throw new Error('RH Mission result transport did not create an ordinary private file')
    }
    this.pagedToolResults.set(handle, {
      threadId: active.threadId,
      filePath,
      totalBytes: stored.size,
      device: stored.dev,
      inode: stored.ino,
      modifiedMs: stored.mtimeMs,
      validOffsets: new Set([0]),
    })
    const firstPage = await this.readToolResultPage(active, { handle, offset: 0 })
    return {
      success,
      contentItems: [{ type: 'inputText', text: JSON.stringify(firstPage) }],
    }
  }

  private callbacks(): CodexEpochBoundaryCallbacks {
    return {
      onDynamicToolCall: (call, context) => this.onDynamicToolCall(call, context),
      onNativeMaterialObserved: (observation, context) =>
        this.onNativeMaterialObserved(observation, context),
      onGoalTermination: (context) => this.onGoalTermination(context),
      onMissionFence: (context) => this.onMissionFence(context),
      onEpochIdentityMaterialized: (identity) => this.onEpochIdentityMaterialized(identity),
    }
  }

  private async withBoundary<T>(
    workspaceRoot: string,
    run: (boundary: CodexEpochBoundary) => Promise<T>,
    signal?: AbortSignal,
  ): Promise<T> {
    if (this.activeBoundary) {
      throw new Error('RH Mission Host cannot own two Codex boundaries')
    }
    const boundary = this.boundaryFactory.create(workspaceRoot, this.callbacks())
    this.activeBoundary = boundary
    try {
      await boundary.start(signal)
      return await run(boundary)
    } finally {
      this.activeBoundary = null
      await boundary.stop()
    }
  }

  private openInput(active: ActiveGoalState): OpenExecutiveEpochInput {
    return {
      role: active.role,
      openingDisposition: active.openingDisposition,
      rootThreadId: active.threadId,
      objective: active.objective,
      workspaceRoot: active.workspaceRoot,
    }
  }

  private async openActiveEpoch(active: ActiveGoalState, signal?: AbortSignal): Promise<JsonObject> {
    const opened = await this.requireBridge().openExecutiveEpoch(this.openInput(active), signal)
    const id = requiredText(opened.executive_epoch_id, 'owner executive_epoch_id')
    if (opened.opening_disposition !== active.openingDisposition || opened.canonical_effect !== 'none') {
      throw new Error('Mission owner returned a different Executive Epoch opening or canonical effect')
    }
    if (active.executiveEpochId && active.executiveEpochId !== id) {
      throw new Error('Mission owner replay returned a different Executive Epoch identity')
    }
    const priorId = active.executiveEpochId
    active.executiveEpochId = id
    try {
      await this.saveState()
    } catch (error) {
      active.executiveEpochId = priorId
      throw error
    }
    return opened
  }

  async onEpochIdentityMaterialized(identity: GoalEpochMaterializedIdentity): Promise<void> {
    const pending = this.pendingStart
    const state = this.requireState()
    if (!pending || state.activeGoal || this.activeGoal) {
      throw new Error('Codex materialized a Goal outside one pending Host start')
    }
    if (pathKey(identity.workspaceRoot) !== pathKey(pending.workspaceRoot)) {
      throw new Error('Codex materialized the Goal in the wrong workspace')
    }
    const active: ActiveGoalState = {
      role: pending.role,
      phase: 'pending',
      threadId: identity.threadId,
      objective: pending.objective,
      workspaceRoot: pending.workspaceRoot,
      openingDisposition: pending.role === 'predecessor' ? 'initial' : 'undecided',
      executiveEpochId: null,
      failureReason: null,
    }
    state.activeGoal = active
    this.activeGoal = active
    await this.saveState()
    await this.openActiveEpoch(active, this.operatorSignal)
  }

  async onDynamicToolCall(
    call: DynamicToolCall,
    context: GoalEpochOperationContext,
  ): Promise<DynamicToolCallResult> {
    try {
      const active = this.requireActive()
      if (active.phase !== 'registered' || call.threadId !== active.threadId) {
        throw new Error('dynamic tool call is outside the registered Executive Epoch')
      }
      if (call.tool === MISSION_PAGE_TOOL_NAME) {
        const page = await this.readToolResultPage(active, call.arguments)
        return {
          success: true,
          contentItems: [{ type: 'inputText', text: JSON.stringify(page) }],
        }
      }
      if (call.tool !== MISSION_TOOL_NAME) {
        throw new Error('unknown RH Mission Host dynamic tool')
      }
      if (!active.executiveEpochId) {
        throw new Error('Mission semantic call arrived before owner Executive Epoch authority')
      }
      const result = await this.requireBridge().executeSemanticOperation(call.arguments, {
        role: active.role,
        rootThreadId: active.threadId,
      }, operationSignal(this.operatorSignal, context))
      const checkpoint = checkpointFromCall(call.arguments, result, active.threadId)
      if (checkpoint) {
        const prior = this.requireState().continuity
        if (prior?.epochThreadId === active.threadId && !sameContinuity(prior, checkpoint)) {
          throw new Error('owner checkpoint replay changed terminal continuity')
        }
        this.requireState().continuity = checkpoint
        await this.saveState()
      }
      return this.projectDynamicToolResult(active, result, true)
    } catch (error) {
      const active = this.activeGoal
      if (!active) {
        return {
          success: false,
          contentItems: [{ type: 'inputText', text: JSON.stringify(dynamicToolFailurePayload(error)) }],
        }
      }
      return this.projectDynamicToolResult(active, dynamicToolFailurePayload(error), false)
    }
  }

  async onNativeMaterialObserved(
    observation: GoalEpochNativeMaterialObservation,
    context: GoalEpochOperationContext,
  ): Promise<void> {
    const active = this.requireActive()
    if (observation.rootThreadId !== active.threadId || !active.executiveEpochId) {
      throw new Error('native material arrived outside an owner-open Executive Epoch')
    }
    try {
      await this.requireBridge().captureNativeMaterialObservation(
        {
          observationId: observation.observationId,
          materialKind: observation.materialKind,
          content: observation.content,
          rootThreadId: observation.rootThreadId,
          childThreadId: observation.childThreadId,
        },
        this.activeBinding(active),
        operationSignal(this.operatorSignal, context),
      )
    } catch (error) {
      if (!isLocalMaterialCaptureRejection(error)) {
        throw error
      }
      console.error(JSON.stringify({
        timestamp: new Date().toISOString(),
        level: 'warn',
        event: 'rh_mission.material_capture_rejected',
        observationId: observation.observationId,
        materialKind: observation.materialKind,
      }))
    }
  }

  async onGoalTermination(context: CodexGoalStopContext): Promise<void> {
    const active = this.requireActive()
    if (context.threadId !== active.threadId || context.containmentScope !== 'goal_local') {
      throw new Error('Goal containment callback differs from the active Executive Epoch')
    }
    await this.requireBridge().cancelOutstanding(context.reason)
    const resourceFailureReason =
      context.reason === 'usage_limited'
        ? USAGE_LIMITED_REASON
        : context.reason === 'model_contract_violation'
          ? context.reason
          : null
    if (resourceFailureReason && active.failureReason === null) {
      active.failureReason = resourceFailureReason
      await this.saveState()
    }
    if (
      this.recovering ||
      !active.executiveEpochId ||
      this.requireState().continuity?.epochThreadId === active.threadId
    ) {
      return
    }
    await this.requireBridge().terminateGoal(
      {
        threadId: context.threadId,
        reason: context.reason,
        containmentScope: context.containmentScope,
      },
      this.activeBinding(active),
    )
  }

  async onMissionFence(context: CodexGoalStopContext): Promise<void> {
    const active = this.requireActive()
    if (context.threadId !== active.threadId || context.containmentScope !== 'mission_fence') {
      throw new Error('Mission fence callback differs from the active Executive Epoch')
    }
    await this.requireBridge().cancelOutstanding(context.reason)
    if (!this.recovering && active.executiveEpochId) {
      await this.requireBridge().fenceMission(
        {
          threadId: context.threadId,
          reason: context.reason,
          containmentScope: context.containmentScope,
        },
        this.activeBinding(active),
      )
    }
  }

  private async recordFailedEpoch(
    active: ActiveGoalState,
    reason: string,
    signal?: AbortSignal,
  ): Promise<ContinuityState> {
    await this.requireBridge().recordFailedExecutiveEpoch(
      {
        threadId: active.threadId,
        reason,
        containmentScope: 'goal_local',
      },
      this.activeBinding(active),
      signal,
    )
    const reconstruction = await this.requireBridge().reconstruct('host', signal)
    const continuity = continuityFromReconstruction(reconstruction, active.threadId, active)
    if (!continuity || continuity.kind !== 'failed_epoch' || continuity.failureReason !== reason) {
      throw new Error('Mission owner did not expose the recorded failed Executive Epoch')
    }
    return continuity
  }

  private async containActive(
    boundary: CodexEpochBoundary,
    stopReason: GoalEpochStopReason,
    ownerFailureReason: string,
  ): Promise<void> {
    const active = this.requireActive()
    await this.requireBridge().cancelOutstanding(stopReason)
    await boundary.stopBoundedGoalEpoch(active.threadId, stopReason)
    let continuity = this.requireState().continuity
    if (!active.executiveEpochId) {
      await this.openActiveEpoch(active)
    }
    const reconstruction = await this.requireBridge().reconstruct('host')
    const ownerContinuity = continuityFromReconstruction(reconstruction, active.threadId, active)
    if (
      continuity?.epochThreadId === active.threadId &&
      ownerContinuity &&
      !sameContinuity(continuity, ownerContinuity)
    ) {
      throw new Error('owner continuity changed while containing the active Goal')
    }
    if (ownerContinuity) {
      continuity = ownerContinuity
    }
    if (continuity?.epochThreadId !== active.threadId) {
      continuity = await this.recordFailedEpoch(active, ownerFailureReason)
    }
    this.requireState().continuity = continuity
    this.requireState().activeGoal = null
    await this.cleanupPagedToolResults(active.threadId)
    this.activeGoal = null
    await this.saveState()
  }

  private goalRequest(
    role: ExecutiveRole,
    objective: string,
    successorReconstruction: JsonObject | null,
    workspaceRoot: string,
  ): BoundedGoalEpochRequest {
    if (role === 'fresh_successor' && successorReconstruction === null) {
      throw new Error('fresh successor requires owner reconstruction')
    }
    const dynamicTools: BoundedGoalEpochRequest['dynamicTools'] = [
      {
        type: 'function' as const,
        name: MISSION_TOOL_NAME,
        description: 'Owner-projected RH Mission semantic console.',
        inputSchema: this.config.missionModelProjection.inputSchema,
      },
      {
        type: 'function' as const,
        name: MISSION_PAGE_TOOL_NAME,
        description: 'Continue reading a large RH Mission JSON result from Host-private transport storage.',
        inputSchema: {
          type: 'object',
          properties: {
            handle: { type: 'string', minLength: 1 },
            offset: { type: 'integer', minimum: 0 },
          },
          required: ['handle', 'offset'],
          additionalProperties: false,
        },
      },
    ]
    const successorInstruction =
      role === 'fresh_successor'
        ? [
            'Use the read-only owner reconstruction below to understand the durable frontier.',
            'Exercise independent mathematical judgment through ordinary research, Strategy, and Continuation Checkpoint semantics; adopt, revise, redirect, or stop only as warranted by the work.',
            `Read-only owner reconstruction:\n${JSON.stringify(successorReconstruction)}`,
          ]
        : []
    return {
      objective,
      developerInstructions: [
        'Act as the sole coordinating mathematical executive for this noncanonical research epoch.',
        'Prioritize useful RH progress: a credible lemma, a precise obstruction, a falsified route, a resolved dependency, or a concrete next experiment.',
        'Choose whether workers help, how many to use, and what roles or questions are productive.',
        'Worker assignments and readable outputs are preserved automatically. Interpret material you rely on through the owner before using it in Strategy.',
        'Use rh_mission as the only Mission semantic console. Retrieve only the exact backing material needed for the next decision; do not fetch both a projection and a claim when one already contains the other.',
        'When a large owner result uses host_private_json_pages, continue with rh_mission_page at each exact next_offset until complete; concatenate content in order as one JSON result.',
        'At a natural terminal point, commit a truthful Continuation Checkpoint that preserves the useful mathematical frontier.',
        'Do not claim that finite work, agreement, or this noncanonical Mission establishes RH.',
        ...successorInstruction,
      ].join('\n'),
      dynamicTools,
      environments: [{ environmentId: 'local', cwd: workspaceRoot }],
      selectedCapabilityRoots: [],
    } as BoundedGoalEpochRequest
  }

  private async monitorEpoch(
    role: ExecutiveRole,
    identity: BoundedGoalEpochIdentity,
    boundary: CodexEpochBoundary,
    signal?: AbortSignal,
  ): Promise<EpochMonitorResult> {
    for (;;) {
      if (signal?.aborted) {
        await this.containActive(boundary, 'operator_stop', 'operator_stop')
        return { status: 'operator_stop' }
      }
      const observed = await boundary.readGoalEpochState(identity.threadId, signal)
      const active = this.requireActive()
      const continuity = this.requireState().continuity
      const hasTerminalOwnerContinuity =
        continuity?.epochThreadId === active.threadId && continuity.kind !== 'failed_epoch'
      if (
        hasTerminalOwnerContinuity &&
        observed.activeTurnId === null &&
        (observed.goal?.status === 'complete' || observed.goal?.status === 'blocked')
      ) {
        await boundary.finalizeCompletedGoalEpoch(identity.threadId)
        const reconstruction = await this.requireBridge().reconstruct(role, this.operatorSignal)
        const ownerContinuity = continuityFromReconstruction(reconstruction, active.threadId, active)
        if (!ownerContinuity || !sameContinuity(ownerContinuity, continuity)) {
          throw new Error('Mission owner reconstruction differs from terminal Host continuity')
        }
        const state = this.requireState()
        state.activeGoal = null
        this.completedEpochsThisRun += 1
        await this.cleanupPagedToolResults(active.threadId)
        this.activeGoal = null
        await this.saveState()
        return { status: 'completed', continuity, reconstruction }
      }
      if (observed.goal?.status === 'complete' && observed.activeTurnId === null) {
        throw new Error('Executive Epoch completed without truthful terminal owner continuity')
      }
      if (observed.goal?.status === 'usageLimited' || active.failureReason === USAGE_LIMITED_REASON) {
        active.failureReason = USAGE_LIMITED_REASON
        await this.saveState()
        await this.containActive(boundary, USAGE_LIMITED_STOP, USAGE_LIMITED_REASON)
        return { status: 'usage_limited' }
      }
      if (!observed.goal || ['paused', 'blocked'].includes(observed.goal.status)) {
        throw new Error(`Executive Epoch reached non-success terminal ${observed.goal?.status ?? 'goal_absent'}`)
      }
      await this.sleep(this.config.pollIntervalMs)
    }
  }

  private async runEpoch(
    role: ExecutiveRole,
    successorReconstruction: JsonObject | null,
    signal?: AbortSignal,
  ): Promise<EpochMonitorResult> {
    const objective = objectiveForRole(this.config, role)
    const workspaceRoot = await this.allocateGoalWorkspace()
    await requireFreshGoalWorkspace(this.config, workspaceRoot)
    return this.withBoundary(workspaceRoot, async (boundary) => {
      this.pendingStart = { role, objective, workspaceRoot }
      let identity: BoundedGoalEpochIdentity
      try {
        identity = await boundary.startBoundedGoalEpoch(
          this.goalRequest(role, objective, successorReconstruction, workspaceRoot),
          signal,
        )
      } catch (error) {
        if (this.activeGoal) {
          try {
            const reason = signal?.aborted ? 'operator_stop' : 'turn_start_failure'
            await this.containActive(boundary, reason, reason)
          } catch (containmentError) {
            throw new AggregateError([error, containmentError], 'Goal start failed and containment failed')
          }
        }
        throw error
      } finally {
        this.pendingStart = null
      }
      const active = this.requireActive()
      if (active.threadId !== identity.threadId || active.phase !== 'pending') {
        throw new Error('Codex Goal start returned without the materialized Host identity')
      }
      active.phase = 'registered'
      await this.saveState()
      try {
        return await this.monitorEpoch(role, identity, boundary, signal)
      } catch (error) {
        if (this.activeGoal) {
          try {
            if (signal?.aborted) {
              await this.containActive(boundary, 'operator_stop', 'operator_stop')
              return { status: 'operator_stop' }
            }
            const retainedReason = this.requireActive().failureReason
            const failureReason =
              retainedReason === 'model_contract_violation'
                ? retainedReason
                : 'boundary_failure'
            await this.containActive(boundary, failureReason, failureReason)
          } catch (containmentError) {
            throw new AggregateError([error, containmentError], 'Executive Epoch failed and containment failed')
          }
        }
        throw error
      }
    }, signal)
  }

  private reconstructionMatches(continuity: ContinuityState, reconstruction: JsonObject): boolean {
    if (reconstruction.canonical_effect !== 'none') {
      throw new Error('Mission owner reconstruction reported a canonical effect')
    }
    if (continuity.kind === 'executive_epoch') {
      return isRecord(reconstruction.continuity_head) && reconstruction.continuity_head.kind === 'executive_epoch'
    }
    const projected = continuityFromReconstruction(reconstruction, continuity.epochThreadId)
    return projected !== null && sameContinuity(projected, continuity)
  }

  private async recoverActiveGoal(
    reconstruction: JsonObject,
    signal?: AbortSignal,
  ): Promise<'ready' | 'usage_limited'> {
    const active = this.requireState().activeGoal
    if (!active) {
      return 'ready'
    }
    this.activeGoal = active
    if (!active.executiveEpochId) {
      await this.openActiveEpoch(active, signal)
      reconstruction = await this.requireBridge().reconstruct('host', signal)
    }
    let terminal =
      this.requireState().continuity?.epochThreadId === active.threadId
        ? this.requireState().continuity
        : continuityFromReconstruction(reconstruction, active.threadId, active)
    let recoveredFailureReason = active.failureReason

    await this.withBoundary(active.workspaceRoot, async (boundary) => {
      this.recovering = true
      try {
        const stopped = await boundary.stopBoundedGoalEpoch(active.threadId, 'dead_runner_recovery', {
          phase: active.phase,
          expectedObjective: active.objective,
        })
        if (!stopped.goalCleared) {
          throw new Error('dead Goal recovery did not clear the Goal')
        }
        if (stopped.goal?.status === 'usageLimited') {
          recoveredFailureReason = USAGE_LIMITED_REASON
        }
      } finally {
        this.recovering = false
      }
    }, signal)

    if (terminal && !this.reconstructionMatches(terminal, reconstruction)) {
      throw new Error('recovered owner continuity differs from persisted Host continuity')
    }
    if (!terminal && active.executiveEpochId) {
      terminal = await this.recordFailedEpoch(active, recoveredFailureReason ?? 'dead_runner_recovery', signal)
    }
    if (terminal && terminal.kind !== 'failed_epoch') {
      this.completedEpochsThisRun += 1
    }
    this.requireState().continuity = terminal ?? this.requireState().continuity
    this.requireState().activeGoal = null
    await this.cleanupPagedToolResults(active.threadId)
    this.activeGoal = null
    await this.saveState()
    if (terminal?.failureReason === USAGE_LIMITED_REASON || recoveredFailureReason === USAGE_LIMITED_REASON) {
      return 'usage_limited'
    }
    return 'ready'
  }

  private async runLoop(signal?: AbortSignal): Promise<MissionHostRunResult> {
    this.completedEpochsThisRun = 0
    this.state = await this.stateStore.load()
    await this.cleanupStalePagedToolResults()
    this.bridge = this.bridgeFactory()
    const hadActiveGoal = this.requireState().activeGoal !== null
    let reconstruction = await this.requireBridge().reconstruct('host', signal)
    const recovered = await this.recoverActiveGoal(reconstruction, signal)
    if (recovered === 'usage_limited') {
      return {
        status: 'usage_limited',
        completedEpochs: this.completedEpochsThisRun,
        finalContinuity: this.requireState().continuity,
      }
    }
    if (hadActiveGoal) {
      reconstruction = await this.requireBridge().reconstruct('host', signal)
    }
    const state = this.requireState()
    if (state.continuity) {
      if (!this.reconstructionMatches(state.continuity, reconstruction)) {
        throw new Error('Mission owner and Host continuity disagree')
      }
    } else if (reconstruction.continuity_head !== null && reconstruction.continuity_head !== undefined) {
      throw new Error('Mission owner has continuity absent from the fresh Host state')
    }
    if (
      state.continuity?.disposition === 'stop' &&
      ['checkpoint', 'executive_epoch'].includes(state.continuity.kind)
    ) {
      return {
        status: 'stopped_semantically',
        completedEpochs: this.completedEpochsThisRun,
        finalContinuity: state.continuity,
      }
    }
    let role: ExecutiveRole = state.continuity ? 'fresh_successor' : 'predecessor'
    while (!signal?.aborted) {
      const result = await this.runEpoch(role, role === 'fresh_successor' ? reconstruction : null, signal)
      if (result.status === 'operator_stop') {
        return {
          status: 'operator_stopped',
          completedEpochs: this.completedEpochsThisRun,
          finalContinuity: this.requireState().continuity,
        }
      }
      if (result.status === 'usage_limited') {
        return {
          status: 'usage_limited',
          completedEpochs: this.completedEpochsThisRun,
          finalContinuity: this.requireState().continuity,
        }
      }
      reconstruction = result.reconstruction
      if (result.continuity.disposition === 'stop') {
        return {
          status: 'stopped_semantically',
          completedEpochs: this.completedEpochsThisRun,
          finalContinuity: result.continuity,
        }
      }
      role = 'fresh_successor'
    }
    return {
      status: 'operator_stopped',
      completedEpochs: this.completedEpochsThisRun,
      finalContinuity: this.requireState().continuity,
    }
  }

  async run(signal?: AbortSignal): Promise<MissionHostRunResult> {
    this.operatorSignal = signal
    const cancelActiveOwnerOperation = (): void => {
      if (this.bridge) {
        void this.bridge.cancelOutstanding('operator_stop')
      }
    }
    signal?.addEventListener('abort', cancelActiveOwnerOperation, { once: true })
    try {
      return await this.runLoop(signal)
    } catch (error) {
      if (
        signal?.aborted &&
        (error instanceof MissionBridgeCancelledError || error instanceof GoalEpochCancelledError)
      ) {
        return {
          status: 'operator_stopped',
          completedEpochs: this.completedEpochsThisRun,
          finalContinuity: this.state?.continuity ?? null,
        }
      }
      throw error
    } finally {
      signal?.removeEventListener('abort', cancelActiveOwnerOperation)
      if (signal?.aborted && this.bridge) {
        await this.bridge.cancelOutstanding('operator_stop')
      }
      this.operatorSignal = undefined
    }
  }
}
