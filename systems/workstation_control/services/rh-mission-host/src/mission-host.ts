import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import type {
  BoundedGoalEpochIdentity,
  BoundedGoalEpochRequest,
  DynamicToolCall,
  DynamicToolCallResult,
  GoalEpochMaterializedIdentity,
  GoalEpochNativeMaterialObservation,
  GoalEpochState,
  GoalEpochStopContext as CodexGoalStopContext,
  GoalEpochStopReason,
  GoalEpochStopResult,
} from '../../../packages/codex-thread-core/dist/index.js'

import type { MissionHostConfig } from './config.js'
import {
  MissionBridgeError,
  type ExecutiveEpochBinding,
  type ExecutiveRole,
  type JsonObject,
  type MissionOwnerBridge,
  type OpenExecutiveEpochInput,
  type SuccessorDisposition,
} from './mission-bridge.js'

export const HOST_STATE_SCHEMA_VERSION = 'workstation_control.rh_mission_host_state.v3'
const MISSION_TOOL_NAME = 'rh_mission'
const SUCCESSOR_DISPOSITION_TOOL_NAME = 'rh_successor_disposition'
const SUCCESSOR_DISPOSITIONS = new Set<SuccessorDisposition>(['adopt', 'revise', 'stop'])
const USAGE_LIMITED_REASON = 'usageLimited'
const BUDGET_LIMITED_REASON = 'budgetLimited'
const WALL_CLOCK_LIMITED_REASON = 'wallClockDeadline'
const USAGE_LIMITED_STOP = 'usage_limited' as GoalEpochStopReason
const BUDGET_LIMITED_STOP = 'budget_limited' as GoalEpochStopReason

export interface CodexEpochBoundary {
  start(): Promise<void>
  stop(): Promise<void>
  startBoundedGoalEpoch(request: BoundedGoalEpochRequest): Promise<BoundedGoalEpochIdentity>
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

export interface ActiveGoalState {
  role: ExecutiveRole
  phase: 'pending' | 'registered'
  threadId: string
  objective: string
  tokenBudget: number
  workspaceRoot: string
  openingDisposition: 'initial' | SuccessorDisposition | null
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
    | 'completed_epoch_limit'
    | 'stopped_by_successor'
    | 'usage_limited'
    | 'budget_limited'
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
  | Readonly<{ status: 'budget_limited' }>
  | Readonly<{ status: 'operator_stop' }>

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

function isSuccessorDisposition(value: unknown): value is SuccessorDisposition {
  return typeof value === 'string' && SUCCESSOR_DISPOSITIONS.has(value as SuccessorDisposition)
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
      'tokenBudget',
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
  if (value.tokenBudget !== config.tokenBudget) {
    throw new Error('RH Mission Host active Goal changed its token budget')
  }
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
    (value.role === 'fresh_successor' && opening !== null && !isSuccessorDisposition(opening))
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

function safeDynamicToolFailure(error: unknown): DynamicToolCallResult {
  const detail =
    error instanceof MissionBridgeError
      ? { type: error.name, message: error.message, owner_errors: error.ownerErrors }
      : { type: 'MissionHostError', message: error instanceof Error ? error.message : String(error) }
  return {
    success: false,
    contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'error', error: detail }) }],
  }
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
  if (
    active?.role === 'fresh_successor' &&
    active.openingDisposition === 'stop' &&
    active.executiveEpochId &&
    isRecord(reconstruction.continuity_head) &&
    reconstruction.continuity_head.kind === 'executive_epoch'
  ) {
    return {
      kind: 'executive_epoch',
      ownerId: active.executiveEpochId,
      disposition: 'stop',
      failureReason: null,
      epochThreadId,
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
    : `${config.objective} Begin by independently deciding whether the durable frontier should be adopted, revised, or stopped.`
}

export class MissionHost {
  private state: MissionHostState | null = null
  private bridge: MissionOwnerBridge | null = null
  private pendingStart: PendingEpochStart | null = null
  private activeGoal: ActiveGoalState | null = null
  private activeBoundary: CodexEpochBoundary | null = null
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

  private callbacks(): CodexEpochBoundaryCallbacks {
    return {
      onDynamicToolCall: (call) => this.onDynamicToolCall(call),
      onNativeMaterialObserved: (observation) => this.onNativeMaterialObserved(observation),
      onGoalTermination: (context) => this.onGoalTermination(context),
      onMissionFence: (context) => this.onMissionFence(context),
      onEpochIdentityMaterialized: (identity) => this.onEpochIdentityMaterialized(identity),
    }
  }

  private async withBoundary<T>(workspaceRoot: string, run: (boundary: CodexEpochBoundary) => Promise<T>): Promise<T> {
    if (this.activeBoundary) {
      throw new Error('RH Mission Host cannot own two Codex boundaries')
    }
    const boundary = this.boundaryFactory.create(workspaceRoot, this.callbacks())
    this.activeBoundary = boundary
    await boundary.start()
    try {
      return await run(boundary)
    } finally {
      this.activeBoundary = null
      await boundary.stop()
    }
  }

  private openInput(active: ActiveGoalState): OpenExecutiveEpochInput {
    if (active.openingDisposition === null) {
      throw new Error('Executive Epoch cannot open before a disposition is bound')
    }
    return {
      role: active.role,
      openingDisposition: active.openingDisposition,
      rootThreadId: active.threadId,
      objective: active.objective,
      tokenBudget: active.tokenBudget,
      wallClockMs: this.config.wallClockMs,
      maxConcurrentSubagents: this.config.maxConcurrentSubagents,
      workspaceRoot: active.workspaceRoot,
    }
  }

  private async openActiveEpoch(active: ActiveGoalState): Promise<JsonObject> {
    const opened = await this.requireBridge().openExecutiveEpoch(this.openInput(active))
    const id = requiredText(opened.executive_epoch_id, 'owner executive_epoch_id')
    if (opened.opening_disposition !== active.openingDisposition || opened.canonical_effect !== 'none') {
      throw new Error('Mission owner returned a different Executive Epoch opening or canonical effect')
    }
    if (active.executiveEpochId && active.executiveEpochId !== id) {
      throw new Error('Mission owner replay returned a different Executive Epoch identity')
    }
    const priorId = active.executiveEpochId
    const priorContinuity = structuredClone(this.requireState().continuity)
    active.executiveEpochId = id
    if (active.role === 'fresh_successor' && active.openingDisposition === 'stop') {
      this.requireState().continuity = {
        kind: 'executive_epoch',
        ownerId: id,
        disposition: 'stop',
        failureReason: null,
        epochThreadId: active.threadId,
      }
    }
    try {
      await this.saveState()
    } catch (error) {
      active.executiveEpochId = priorId
      this.requireState().continuity = priorContinuity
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
      tokenBudget: this.config.tokenBudget,
      workspaceRoot: pending.workspaceRoot,
      openingDisposition: pending.role === 'predecessor' ? 'initial' : null,
      executiveEpochId: null,
      failureReason: null,
    }
    state.activeGoal = active
    this.activeGoal = active
    await this.saveState()
    if (active.role === 'predecessor') {
      await this.openActiveEpoch(active)
    }
  }

  async onDynamicToolCall(call: DynamicToolCall): Promise<DynamicToolCallResult> {
    try {
      const active = this.requireActive()
      if (active.phase !== 'registered' || call.threadId !== active.threadId) {
        throw new Error('dynamic tool call is outside the registered Executive Epoch')
      }
      if (call.tool === SUCCESSOR_DISPOSITION_TOOL_NAME) {
        if (
          active.role !== 'fresh_successor' ||
          !isRecord(call.arguments) ||
          !exactKeys(call.arguments, ['disposition']) ||
          !isSuccessorDisposition(call.arguments.disposition)
        ) {
          throw new Error('successor disposition requires one adopt, revise, or stop choice')
        }
        const disposition = call.arguments.disposition
        if (active.openingDisposition !== null && active.openingDisposition !== disposition) {
          throw new Error('successor disposition replay attempted to change the durable choice')
        }
        if (active.openingDisposition === null) {
          active.openingDisposition = disposition
          await this.saveState()
        }
        const opened = active.executiveEpochId ? { replayed: true } : await this.openActiveEpoch(active)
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
      if (!active.executiveEpochId) {
        throw new Error('Mission semantic call arrived before owner Executive Epoch authority')
      }
      if (
        active.role === 'fresh_successor' &&
        active.openingDisposition !== 'adopt' &&
        active.openingDisposition !== 'revise'
      ) {
        throw new Error('fresh successor semantics require prior adopt or revise authority')
      }
      const result = await this.requireBridge().executeSemanticOperation(call.arguments, {
        role: active.role,
        rootThreadId: active.threadId,
      })
      const checkpoint = checkpointFromCall(call.arguments, result, active.threadId)
      if (checkpoint) {
        const prior = this.requireState().continuity
        if (prior?.epochThreadId === active.threadId && !sameContinuity(prior, checkpoint)) {
          throw new Error('owner checkpoint replay changed terminal continuity')
        }
        this.requireState().continuity = checkpoint
        await this.saveState()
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
    const resourceFailureReason =
      context.reason === 'usage_limited'
        ? USAGE_LIMITED_REASON
        : context.reason === 'budget_limited'
          ? BUDGET_LIMITED_REASON
          : context.reason === 'wall_clock_deadline'
            ? WALL_CLOCK_LIMITED_REASON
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

  private async recordFailedEpoch(active: ActiveGoalState, reason: string): Promise<ContinuityState> {
    await this.requireBridge().recordFailedExecutiveEpoch(
      {
        threadId: active.threadId,
        reason,
        containmentScope: 'goal_local',
      },
      this.activeBinding(active),
    )
    const reconstruction = await this.requireBridge().reconstruct('host')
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
    await boundary.stopBoundedGoalEpoch(active.threadId, stopReason)
    let continuity = this.requireState().continuity
    if (continuity?.epochThreadId !== active.threadId && active.executiveEpochId) {
      continuity = await this.recordFailedEpoch(active, ownerFailureReason)
    }
    this.requireState().continuity = continuity
    this.requireState().activeGoal = null
    this.activeGoal = null
    await this.saveState()
  }

  private goalRequest(
    role: ExecutiveRole,
    objective: string,
    successorReconstruction: JsonObject | null,
  ): BoundedGoalEpochRequest {
    if (role === 'fresh_successor' && successorReconstruction === null) {
      throw new Error('fresh successor requires owner reconstruction')
    }
    const dynamicTools: BoundedGoalEpochRequest['dynamicTools'] = [
      ...(role === 'fresh_successor'
        ? [
            {
              type: 'function' as const,
              name: SUCCESSOR_DISPOSITION_TOOL_NAME,
              description: 'Independently choose whether to adopt, revise, or stop the durable frontier.',
              inputSchema: {
                type: 'object',
                properties: { disposition: { type: 'string', enum: ['adopt', 'revise', 'stop'] } },
                required: ['disposition'],
                additionalProperties: false,
              },
            },
          ]
        : []),
      {
        type: 'function' as const,
        name: MISSION_TOOL_NAME,
        description: 'Owner-projected RH Mission semantic console.',
        inputSchema: this.config.missionModelProjection.inputSchema,
      },
    ]
    const successorInstruction =
      role === 'fresh_successor'
        ? [
            'First use rh_successor_disposition to choose adopt, revise, or stop independently.',
            'If you stop, do not perform Mission semantics. If you adopt or revise, continue useful research in this same Goal.',
            `Read-only owner reconstruction:\n${JSON.stringify(successorReconstruction)}`,
          ]
        : []
    return {
      objective,
      developerInstructions: [
        'Act as the sole coordinating mathematical executive for this bounded epoch.',
        'Prioritize useful RH progress: a credible lemma, a precise obstruction, a falsified route, a resolved dependency, or a concrete next experiment.',
        'Choose whether workers help, how many to use within the concurrency limit, and what roles or questions are productive.',
        'Worker assignments and readable outputs are preserved automatically. Interpret material you rely on through the owner before using it in Strategy.',
        'Use rh_mission as the only Mission semantic console. Retrieve only the exact backing material needed for the next decision; do not fetch both a projection and a claim when one already contains the other.',
        'After the first substantive owner or worker result, synthesize before starting another retrieve, delegation, or wait cycle. A supported partial result or precise obstruction is enough to revise Strategy when warranted and commit a truthful Continuation Checkpoint.',
        'The hard token limit is containment, not a wrap-up phase. Do not defer a useful checkpoint while waiting for an ideal or exhaustive result.',
        'Do not claim that finite work, agreement, or this noncanonical Mission establishes RH.',
        ...successorInstruction,
      ].join('\n'),
      instructionHierarchy: { authorityRoot: this.config.repoRoot, targetPath: this.config.repoRoot },
      tokenBudget: this.config.tokenBudget,
      wallClockMs: this.config.wallClockMs,
      dynamicTools,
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
      const observed = await boundary.readGoalEpochState(identity.threadId)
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
        const reconstruction = await this.requireBridge().reconstruct(
          role,
          role === 'predecessor' ? 'predecessor_complete' : undefined,
        )
        const ownerContinuity = continuityFromReconstruction(reconstruction, active.threadId, active)
        if (!ownerContinuity || !sameContinuity(ownerContinuity, continuity)) {
          throw new Error('Mission owner reconstruction differs from terminal Host continuity')
        }
        const state = this.requireState()
        state.activeGoal = null
        this.completedEpochsThisRun += 1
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
      if (
        observed.goal?.status === 'budgetLimited' ||
        active.failureReason === BUDGET_LIMITED_REASON ||
        active.failureReason === WALL_CLOCK_LIMITED_REASON
      ) {
        const ownerReason = active.failureReason ?? BUDGET_LIMITED_REASON
        active.failureReason = ownerReason
        await this.saveState()
        await this.containActive(boundary, BUDGET_LIMITED_STOP, ownerReason)
        return { status: 'budget_limited' }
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
        identity = await boundary.startBoundedGoalEpoch(this.goalRequest(role, objective, successorReconstruction))
      } catch (error) {
        if (this.activeGoal) {
          try {
            await this.containActive(boundary, 'turn_start_failure', 'turn_start_failure')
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
            await this.containActive(boundary, 'boundary_failure', 'boundary_failure')
          } catch (containmentError) {
            throw new AggregateError([error, containmentError], 'Executive Epoch failed and containment failed')
          }
        }
        throw error
      }
    })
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
  ): Promise<'ready' | 'usage_limited' | 'budget_limited'> {
    const active = this.requireState().activeGoal
    if (!active) {
      return 'ready'
    }
    this.activeGoal = active
    if (!active.executiveEpochId && active.openingDisposition !== null) {
      await this.openActiveEpoch(active)
      reconstruction = await this.requireBridge().reconstruct('host')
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
          expectedTokenBudget: active.tokenBudget,
        })
        if (!stopped.goalCleared) {
          throw new Error('dead Goal recovery did not clear the Goal')
        }
        if (stopped.goal?.status === 'usageLimited') {
          recoveredFailureReason = USAGE_LIMITED_REASON
        } else if (stopped.goal?.status === 'budgetLimited') {
          recoveredFailureReason = BUDGET_LIMITED_REASON
        }
      } finally {
        this.recovering = false
      }
    })

    if (terminal && !this.reconstructionMatches(terminal, reconstruction)) {
      throw new Error('recovered owner continuity differs from persisted Host continuity')
    }
    if (!terminal && active.executiveEpochId) {
      terminal = await this.recordFailedEpoch(active, recoveredFailureReason ?? 'dead_runner_recovery')
    }
    if (terminal && terminal.kind !== 'failed_epoch') {
      this.completedEpochsThisRun += 1
    }
    this.requireState().continuity = terminal ?? this.requireState().continuity
    this.requireState().activeGoal = null
    this.activeGoal = null
    await this.saveState()
    if (terminal?.failureReason === USAGE_LIMITED_REASON || recoveredFailureReason === USAGE_LIMITED_REASON) {
      return 'usage_limited'
    }
    if (
      terminal?.failureReason === BUDGET_LIMITED_REASON ||
      terminal?.failureReason === WALL_CLOCK_LIMITED_REASON ||
      recoveredFailureReason === BUDGET_LIMITED_REASON ||
      recoveredFailureReason === WALL_CLOCK_LIMITED_REASON
    ) {
      return 'budget_limited'
    }
    return 'ready'
  }

  async run(signal?: AbortSignal): Promise<MissionHostRunResult> {
    this.completedEpochsThisRun = 0
    this.state = await this.stateStore.load()
    this.bridge = this.bridgeFactory()
    const hadActiveGoal = this.requireState().activeGoal !== null
    let reconstruction = await this.requireBridge().reconstruct('host')
    const recovered = await this.recoverActiveGoal(reconstruction)
    if (recovered === 'usage_limited') {
      return {
        status: 'usage_limited',
        completedEpochs: this.completedEpochsThisRun,
        finalContinuity: this.requireState().continuity,
      }
    }
    if (recovered === 'budget_limited') {
      return {
        status: 'budget_limited',
        completedEpochs: this.completedEpochsThisRun,
        finalContinuity: this.requireState().continuity,
      }
    }
    if (hadActiveGoal) {
      reconstruction = await this.requireBridge().reconstruct('host')
    }
    const state = this.requireState()
    if (state.continuity) {
      if (!this.reconstructionMatches(state.continuity, reconstruction)) {
        throw new Error('Mission owner and Host continuity disagree')
      }
    } else if (reconstruction.continuity_head !== null && reconstruction.continuity_head !== undefined) {
      throw new Error('Mission owner has continuity absent from the fresh Host state')
    }
    if (state.continuity?.kind === 'executive_epoch' && state.continuity.disposition === 'stop') {
      return {
        status: 'stopped_by_successor',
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
      if (result.status === 'budget_limited') {
        return {
          status: 'budget_limited',
          completedEpochs: this.completedEpochsThisRun,
          finalContinuity: this.requireState().continuity,
        }
      }
      reconstruction = result.reconstruction
      if (role === 'fresh_successor' && result.continuity.disposition === 'stop') {
        return {
          status: 'stopped_by_successor',
          completedEpochs: this.completedEpochsThisRun,
          finalContinuity: result.continuity,
        }
      }
      if (this.completedEpochsThisRun >= this.config.maxEpochsPerRun) {
        return {
          status: 'completed_epoch_limit',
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
}
