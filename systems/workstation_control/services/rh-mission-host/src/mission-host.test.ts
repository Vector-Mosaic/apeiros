import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { GoalEpochCancelledError } from '../../../packages/codex-thread-core/dist/index.js'

import type { MissionHostConfig } from './config.js'
import {
  MissionBridgeCancelledError,
  MissionBridgeError,
  type ExecutiveEpochBinding,
  type GoalStopContext,
  type JsonObject,
  type MissionOwnerBridge,
  type OpenExecutiveEpochInput,
  type SemanticOperationBinding,
} from './mission-bridge.js'
import {
  HOST_STATE_SCHEMA_VERSION,
  JsonMissionHostStateStore,
  MissionHost,
  type CodexEpochBoundary,
  type CodexEpochBoundaryCallbacks,
  type CodexEpochBoundaryFactory,
  type ContinuityState,
  type MissionHostState,
  type MissionHostStateStore,
} from './mission-host.js'

type EpochScenario =
  | Readonly<{
      kind: 'checkpoint'
      workerCount: number
      checkpointDisposition: string
      terminalGoalStatus?: 'complete' | 'blocked'
    }>
  | Readonly<{ kind: 'semantic_stop'; terminalGoalStatus?: 'complete' | 'blocked' }>
  | Readonly<{ kind: 'blocked_without_checkpoint' }>
  | Readonly<{ kind: 'usage_limited' }>
  | Readonly<{ kind: 'model_contract_violation' }>
  | Readonly<{ kind: 'large_read' }>
  | Readonly<{ kind: 'large_read_tamper' }>
  | Readonly<{ kind: 'large_read_unconsumed_usage_limited' }>
  | Readonly<{ kind: 'core_cancel_dynamic' }>
  | Readonly<{ kind: 'core_cancel_material' }>
  | Readonly<{ kind: 'recovery'; stoppedStatus?: 'complete' | 'usageLimited' }>

function freshState(config: MissionHostConfig): MissionHostState {
  return {
    schemaVersion: HOST_STATE_SCHEMA_VERSION,
    missionId: config.missionId,
    activeGoal: null,
    continuity: null,
    updatedAt: new Date(0).toISOString(),
  }
}

class MemoryStateStore implements MissionHostStateStore {
  readonly saves: MissionHostState[] = []

  constructor(public state: MissionHostState) {}

  async load(): Promise<MissionHostState> {
    return structuredClone(this.state)
  }

  async save(state: MissionHostState): Promise<void> {
    this.state = structuredClone(state)
    this.saves.push(structuredClone(state))
  }
}

class FakeOwnerBridge implements MissionOwnerBridge {
  readonly opens: OpenExecutiveEpochInput[] = []
  readonly semantics: Array<{ request: unknown; binding: SemanticOperationBinding }> = []
  readonly nativeMaterial: unknown[] = []
  readonly failures: GoalStopContext[] = []
  readonly terminations: GoalStopContext[] = []
  readonly fences: GoalStopContext[] = []
  readonly cancellations: unknown[] = []
  readonly semanticSignals: AbortSignal[] = []
  readonly nativeMaterialSignals: AbortSignal[] = []
  captureFailuresRemaining = 0
  largeReadContent: string | null = null
  blockCheckpointResponse = false
  blockReconstructionResponse = false
  blockSemanticResponse = false
  blockNativeMaterialResponse = false
  onCheckpointCommitted: (() => void) | null = null
  onReconstructStarted: (() => void) | null = null

  private currentCheckpoint: JsonObject | null = null
  private failedEpoch: JsonObject | null = null
  private continuityHead: JsonObject | null = null
  private pendingOwnerOperation: Promise<void> | null = null
  private rejectPendingOwnerOperation: ((error: Error) => void) | null = null

  async cancelOutstanding(reason?: unknown): Promise<void> {
    this.cancellations.push(reason)
    const pending = this.pendingOwnerOperation
    this.rejectPendingOwnerOperation?.(new MissionBridgeCancelledError(reason))
    if (pending) {
      await Promise.allSettled([pending])
    }
  }

  private async waitForCancellation(signal?: AbortSignal): Promise<void> {
    let abortListener: (() => void) | null = null
    const pending = new Promise<void>((_resolve, reject) => {
      this.rejectPendingOwnerOperation = reject
      abortListener = () => reject(new MissionBridgeCancelledError(signal?.reason))
      if (signal?.aborted) {
        abortListener()
      } else {
        signal?.addEventListener('abort', abortListener, { once: true })
      }
    })
    this.pendingOwnerOperation = pending
    try {
      await pending
    } finally {
      if (signal && abortListener) {
        signal.removeEventListener('abort', abortListener)
      }
      this.pendingOwnerOperation = null
      this.rejectPendingOwnerOperation = null
    }
  }

  seedCheckpoint(threadId: string, disposition: string): ContinuityState {
    const executiveEpochId = `epoch.${threadId}`
    const recordId = `evidence:checkpoint.${threadId}`
    this.currentCheckpoint = {
      reference: { kind: 'continuation_checkpoint', id: recordId },
      document: {
        executive_epoch_id: executiveEpochId,
        terminal_fact: { disposition },
      },
    }
    this.failedEpoch = null
    this.continuityHead = { kind: 'continuation_checkpoint' }
    return {
      kind: 'checkpoint',
      ownerId: recordId,
      disposition,
      failureReason: null,
      epochThreadId: threadId,
    }
  }

  seedFailure(threadId: string, reason: string): ContinuityState {
    const executiveEpochId = `epoch.${threadId}`
    this.failedEpoch = {
      document: { executive_epoch_id: executiveEpochId, failure_reason: reason },
    }
    this.currentCheckpoint = null
    this.continuityHead = { kind: 'failed_executive_epoch' }
    return {
      kind: 'failed_epoch',
      ownerId: executiveEpochId,
      disposition: null,
      failureReason: reason,
      epochThreadId: threadId,
    }
  }

  async reconstruct(): Promise<JsonObject> {
    this.onReconstructStarted?.()
    if (this.blockReconstructionResponse) {
      await this.waitForCancellation()
    }
    return {
      continuity_head: this.continuityHead,
      current_checkpoint: this.currentCheckpoint,
      failed_epoch_interval: this.failedEpoch,
      canonical_effect: 'none',
    }
  }

  async openExecutiveEpoch(input: OpenExecutiveEpochInput): Promise<JsonObject> {
    this.opens.push(structuredClone(input))
    const executiveEpochId = `epoch.${input.rootThreadId}`
    return {
      executive_epoch_id: executiveEpochId,
      opening_disposition: input.openingDisposition,
      replayed: false,
      canonical_effect: 'none',
    }
  }

  async executeSemanticOperation(
    request: unknown,
    binding: SemanticOperationBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    if (signal) {
      this.semanticSignals.push(signal)
    }
    this.semantics.push({ request: structuredClone(request), binding: structuredClone(binding) })
    const operation =
      typeof request === 'object' && request !== null && 'operation' in request
        ? String(request.operation)
        : 'unknown'
    if (operation === 'checkpoint') {
      const input =
        typeof request === 'object' && request !== null && 'input' in request &&
        typeof request.input === 'object' && request.input !== null
          ? request.input as Record<string, unknown>
          : {}
      const disposition = String(input.disposition ?? 'continue')
      const continuity = this.seedCheckpoint(binding.rootThreadId, disposition)
      this.onCheckpointCommitted?.()
      if (this.blockCheckpointResponse) {
        await this.waitForCancellation()
      }
      return {
        status: 'completed',
        operation,
        result: { record_id: continuity.ownerId },
      }
    }
    if (operation === 'retrieve' && this.largeReadContent !== null) {
      if (this.blockSemanticResponse) {
        await this.waitForCancellation(signal)
      }
      return {
        status: 'completed',
        operation,
        result: { readable_content: this.largeReadContent },
      }
    }
    return { status: 'completed', operation, result: { accepted: true } }
  }

  async captureNativeMaterialObservation(
    observation: unknown,
    _binding: ExecutiveEpochBinding,
    signal?: AbortSignal,
  ): Promise<JsonObject> {
    if (signal) {
      this.nativeMaterialSignals.push(signal)
    }
    if (this.blockNativeMaterialResponse) {
      await this.waitForCancellation(signal)
    }
    if (this.captureFailuresRemaining > 0) {
      this.captureFailuresRemaining -= 1
      throw new MissionBridgeError('owner rejected one material capture', 2, [
        { code: 'invalid_invocation' },
      ])
    }
    this.nativeMaterial.push(structuredClone(observation))
    return { status: 'completed' }
  }

  async terminateGoal(context: GoalStopContext): Promise<JsonObject> {
    this.terminations.push(structuredClone(context))
    return { status: 'completed' }
  }

  async fenceMission(context: GoalStopContext): Promise<JsonObject> {
    this.fences.push(structuredClone(context))
    return { status: 'completed' }
  }

  async recordFailedExecutiveEpoch(
    context: GoalStopContext,
    binding: ExecutiveEpochBinding,
  ): Promise<JsonObject> {
    this.failures.push(structuredClone(context))
    this.seedFailure(binding.rootThreadId, context.reason)
    return { status: 'completed' }
  }
}

class ScriptedBoundary {
  private request: Record<string, unknown> | null = null
  private acted = false
  private readonly operationController = new AbortController()
  largeReadResult: JsonObject | null = null
  tamperFailureText: string | null = null

  constructor(
    readonly workspaceRoot: string,
    private readonly callbacks: CodexEpochBoundaryCallbacks,
    private readonly scenario: EpochScenario,
    private readonly threadId: string,
    private readonly onLargePageDescriptor: ((handle: string) => Promise<void> | void) | null,
  ) {}

  async start(): Promise<void> {}

  async stop(): Promise<void> {}

  async startBoundedGoalEpoch(request: unknown): Promise<any> {
    this.request = request as Record<string, unknown>
    await this.callbacks.onEpochIdentityMaterialized({
      threadId: this.threadId,
      workspaceRoot: this.workspaceRoot,
      appServerPid: 8000,
    } as any)
    return {
      threadId: this.threadId,
      turnId: `turn.${this.threadId}`,
      workspaceRoot: this.workspaceRoot,
      instructionSources: [],
    }
  }

  private toolCall(tool: string, argumentsValue: Record<string, unknown>, suffix: string): any {
    return {
      threadId: this.threadId,
      turnId: `turn.${this.threadId}`,
      callId: `call.${this.threadId}.${suffix}`,
      tool,
      namespace: null,
      arguments: argumentsValue,
    }
  }

  private async requireSuccessfulToolCall(call: any): Promise<any> {
    const result = await this.callbacks.onDynamicToolCall(call, {
      signal: this.operationController.signal,
    })
    if (!result.success) {
      throw new Error(`scripted dynamic tool call failed: ${JSON.stringify(result.contentItems)}`)
    }
    return result
  }

  private async act(): Promise<void> {
    if (this.acted || this.scenario.kind === 'recovery') {
      return
    }
    this.acted = true
    if (
      this.scenario.kind === 'usage_limited' ||
      this.scenario.kind === 'blocked_without_checkpoint'
    ) {
      return
    }
    if (this.scenario.kind === 'model_contract_violation') {
      await this.callbacks.onGoalTermination({
        threadId: this.threadId,
        turnId: `turn.${this.threadId}`,
        reason: 'model_contract_violation',
        containmentScope: 'goal_local',
      })
      throw new Error('simulated model contract violation')
    }
    if (this.scenario.kind === 'large_read_unconsumed_usage_limited') {
      const projected = await this.requireSuccessfulToolCall(
        this.toolCall('rh_mission', { operation: 'retrieve', input: { handle: 'ordinary.large' } }, 'large'),
      )
      const page = JSON.parse(projected.contentItems[0].text) as Record<string, unknown>
      assert.equal(page.transport, 'host_private_json_pages')
      assert.equal(page.complete, false)
      return
    }
    if (this.scenario.kind === 'core_cancel_dynamic') {
      const controller = new AbortController()
      const pending = this.callbacks.onDynamicToolCall(
        this.toolCall('rh_mission', { operation: 'retrieve', input: { handle: 'ordinary.large' } }, 'cancel'),
        { signal: controller.signal },
      )
      controller.abort('core_usage_limited')
      const cancelled = await pending
      assert.equal(cancelled.success, false)
      assert.match(cancelled.contentItems[0]?.text ?? '', /explicitly cancelled/i)
      return
    }
    if (this.scenario.kind === 'core_cancel_material') {
      const controller = new AbortController()
      const pending = this.callbacks.onNativeMaterialObserved({
        observationId: `output.${this.threadId}.cancelled`,
        materialKind: 'output',
        content: 'large native result whose owner capture is still running',
        rootThreadId: this.threadId,
        childThreadId: `${this.threadId}.child.cancelled`,
      }, { signal: controller.signal })
      controller.abort('core_fatal_fence')
      await assert.rejects(pending, MissionBridgeCancelledError)
      return
    }
    if (this.scenario.kind === 'large_read_tamper') {
      const projected = await this.requireSuccessfulToolCall(
        this.toolCall('rh_mission', { operation: 'retrieve', input: { handle: 'ordinary.large' } }, 'large'),
      )
      const page = JSON.parse(projected.contentItems[0].text) as Record<string, unknown>
      assert.equal(page.transport, 'host_private_json_pages')
      await this.onLargePageDescriptor?.(String(page.handle))
      const tampered = await this.callbacks.onDynamicToolCall(
        this.toolCall(
          'rh_mission_page',
          { handle: page.handle, offset: page.next_offset },
          'tampered-page',
        ),
        { signal: this.operationController.signal },
      )
      assert.equal(tampered.success, false)
      this.tamperFailureText = tampered.contentItems.map(({ text }) => text).join('\n')
      await this.requireSuccessfulToolCall(
        this.toolCall('rh_mission', { operation: 'checkpoint', input: { disposition: 'stop' } }, 'checkpoint'),
      )
      return
    }
    if (this.scenario.kind === 'large_read') {
      let projected = await this.requireSuccessfulToolCall(
        this.toolCall('rh_mission', { operation: 'retrieve', input: { handle: 'ordinary.large' } }, 'large'),
      )
      let page = JSON.parse(projected.contentItems[0].text) as Record<string, unknown>
      let encoded = ''
      if (page.transport === 'host_private_json_pages') {
        for (;;) {
          encoded += String(page.content)
          if (page.complete === true) {
            break
          }
          projected = await this.requireSuccessfulToolCall(
            this.toolCall(
              'rh_mission_page',
              { handle: page.handle, offset: page.next_offset },
              `page.${String(page.next_offset)}`,
            ),
          )
          page = JSON.parse(projected.contentItems[0].text) as Record<string, unknown>
        }
      } else {
        encoded = projected.contentItems[0].text
      }
      this.largeReadResult = JSON.parse(encoded) as JsonObject
      await this.requireSuccessfulToolCall(
        this.toolCall('rh_mission', { operation: 'checkpoint', input: { disposition: 'stop' } }, 'checkpoint'),
      )
      return
    }
    if (this.scenario.kind === 'semantic_stop') {
      await this.requireSuccessfulToolCall(
        this.toolCall('rh_mission', { operation: 'checkpoint', input: { disposition: 'stop' } }, 'checkpoint'),
      )
      return
    }
    if (this.scenario.kind !== 'checkpoint') {
      return
    }
    for (let index = 0; index < this.scenario.workerCount; index += 1) {
      const childThreadId = `${this.threadId}.child.${index}`
      await this.callbacks.onNativeMaterialObserved({
        observationId: `assignment.${childThreadId}`,
        materialKind: 'assignment',
        content: `Investigate useful RH route ${index}`,
        rootThreadId: this.threadId,
        childThreadId,
      }, { signal: this.operationController.signal })
      await this.callbacks.onNativeMaterialObserved({
        observationId: `output.${childThreadId}`,
        materialKind: 'output',
        content: `Mathematically useful result ${index}`,
        rootThreadId: this.threadId,
        childThreadId,
      }, { signal: this.operationController.signal })
    }
    await this.requireSuccessfulToolCall(
      this.toolCall(
        'rh_mission',
        { operation: 'interpret_material', input: { summary: 'Use the mathematically relevant material.' } },
        'interpret',
      ),
    )
    await this.requireSuccessfulToolCall(
      this.toolCall(
        'rh_mission',
        { operation: 'record_strategy', input: { strategy: 'Advance the strongest credible route.' } },
        'strategy',
      ),
    )
    await this.requireSuccessfulToolCall(
      this.toolCall(
        'rh_mission',
        { operation: 'checkpoint', input: { disposition: this.scenario.checkpointDisposition } },
        'checkpoint',
      ),
    )
  }

  private state(status: string): any {
    const hasActiveTurn = status !== 'complete' && status !== 'blocked'
    return {
      goal: {
        objective: String(this.request?.objective ?? 'recovery'),
        status,
        workspaceRoot: this.workspaceRoot,
      },
      threadStatus: hasActiveTurn ? 'active' : 'idle',
      activeTurnId: hasActiveTurn ? `turn.${this.threadId}` : null,
      descendants: [],
      nativeMaterialObservations: [],
    }
  }

  private observedGoalStatus(): string {
    if (
      this.scenario.kind === 'usage_limited' ||
      this.scenario.kind === 'large_read_unconsumed_usage_limited' ||
      this.scenario.kind === 'core_cancel_dynamic' ||
      this.scenario.kind === 'core_cancel_material'
    ) {
      return 'usageLimited'
    }
    if (this.scenario.kind === 'blocked_without_checkpoint') {
      return 'blocked'
    }
    if (this.scenario.kind === 'large_read' || this.scenario.kind === 'large_read_tamper') {
      return 'complete'
    }
    if (this.scenario.kind === 'checkpoint' || this.scenario.kind === 'semantic_stop') {
      return this.scenario.terminalGoalStatus ?? 'complete'
    }
    return 'complete'
  }

  async readGoalEpochState(): Promise<any> {
    await this.act()
    return this.state(this.observedGoalStatus())
  }

  async stopBoundedGoalEpoch(): Promise<any> {
    const status = this.scenario.kind === 'recovery' ? this.scenario.stoppedStatus ?? 'complete' : 'complete'
    return {
      threadId: this.threadId,
      goal: this.state(status).goal,
      interruptedTurnId: null,
      goalCleared: true,
      descendantsContained: true,
      appServerTerminated: true,
    }
  }

  async finalizeCompletedGoalEpoch(): Promise<any> {
    return this.state(this.observedGoalStatus())
  }
}

class ScriptedBoundaryFactory implements CodexEpochBoundaryFactory {
  readonly boundaries: ScriptedBoundary[] = []
  readonly requests: Record<string, unknown>[] = []
  onLargePageDescriptor: ((handle: string) => Promise<void> | void) | null = null
  private sequence = 0

  constructor(private readonly scenarios: EpochScenario[]) {}

  create(workspaceRoot: string, callbacks: CodexEpochBoundaryCallbacks): CodexEpochBoundary {
    const scenario = this.scenarios.shift()
    if (!scenario) {
      throw new Error('no scripted Boundary scenario remains')
    }
    const boundary = new ScriptedBoundary(
      workspaceRoot,
      callbacks,
      scenario,
      `thread.${this.sequence++}`,
      this.onLargePageDescriptor,
    )
    this.boundaries.push(boundary)
    const originalStart = boundary.startBoundedGoalEpoch.bind(boundary)
    boundary.startBoundedGoalEpoch = async (request: unknown) => {
      this.requests.push(structuredClone(request as Record<string, unknown>))
      return originalStart(request)
    }
    return boundary as unknown as CodexEpochBoundary
  }
}

type BoundaryCancellationPhase = 'start' | 'goal_start' | 'goal_start_known' | 'read'

class SignalBlockingBoundary implements CodexEpochBoundary {
  receivedSignal: AbortSignal | undefined
  stopCalls: Array<{ threadId: string; reason: string }> = []
  stopCount = 0

  constructor(
    private readonly workspaceRoot: string,
    private readonly callbacks: CodexEpochBoundaryCallbacks,
    private readonly phase: BoundaryCancellationPhase,
    private readonly entered: () => void,
  ) {}

  private async waitForCancellation(signal: AbortSignal | undefined, phase: string): Promise<never> {
    this.receivedSignal = signal
    this.entered()
    if (!signal) {
      throw new Error(`test ${phase} did not receive the operator signal`)
    }
    return new Promise<never>((_resolve, reject) => {
      const abort = (): void => {
        signal.removeEventListener('abort', abort)
        reject(new GoalEpochCancelledError(phase, signal.reason))
      }
      if (signal.aborted) {
        abort()
      } else {
        signal.addEventListener('abort', abort, { once: true })
      }
    })
  }

  async start(signal?: AbortSignal): Promise<void> {
    if (this.phase === 'start') {
      await this.waitForCancellation(signal, 'test boundary startup')
    }
  }

  async stop(): Promise<void> {
    this.stopCount += 1
  }

  async startBoundedGoalEpoch(
    _request: unknown,
    signal?: AbortSignal,
  ): Promise<any> {
    if (this.phase === 'goal_start') {
      await this.waitForCancellation(signal, 'test Goal start')
    }
    const threadId = 'thread.signal-cancellation'
    await this.callbacks.onEpochIdentityMaterialized({ threadId, workspaceRoot: this.workspaceRoot })
    if (this.phase === 'goal_start_known') {
      await this.waitForCancellation(signal, 'test known-root Goal start')
    }
    return { threadId }
  }

  async readGoalEpochState(_threadId: string, signal?: AbortSignal): Promise<any> {
    if (this.phase === 'read') {
      await this.waitForCancellation(signal, 'test Goal state read')
    }
    throw new Error('unexpected nonblocking Goal state read')
  }

  async stopBoundedGoalEpoch(threadId: string, reason: any): Promise<any> {
    this.stopCalls.push({ threadId, reason })
    await this.callbacks.onGoalTermination({
      threadId,
      turnId: null,
      reason,
      containmentScope: 'goal_local',
    })
    return {
      threadId,
      goal: null,
      interruptedTurnId: null,
      goalCleared: true,
      descendantsContained: 0,
      appServerTerminated: false,
    }
  }

  async finalizeCompletedGoalEpoch(): Promise<any> {
    throw new Error('unexpected Goal finalization')
  }
}

class SignalBlockingBoundaryFactory implements CodexEpochBoundaryFactory {
  boundary: SignalBlockingBoundary | null = null
  readonly entered: Promise<void>
  private resolveEntered!: () => void

  constructor(private readonly phase: BoundaryCancellationPhase) {
    this.entered = new Promise<void>((resolve) => {
      this.resolveEntered = resolve
    })
  }

  create(workspaceRoot: string, callbacks: CodexEpochBoundaryCallbacks): CodexEpochBoundary {
    if (this.boundary) {
      throw new Error('test cancellation factory only supports one boundary')
    }
    this.boundary = new SignalBlockingBoundary(
      workspaceRoot,
      callbacks,
      this.phase,
      this.resolveEntered,
    )
    return this.boundary
  }
}

interface Harness {
  root: string
  config: MissionHostConfig
  bridge: FakeOwnerBridge
  store: MemoryStateStore
  boundaryFactory: ScriptedBoundaryFactory
  allocateWorkspace: () => Promise<string>
}

async function createHarness(scenarios: EpochScenario[]): Promise<Harness> {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-host-lean-'))
  const repoRoot = path.join(root, 'a'.repeat(40))
  const missionWorkspaceRoot = path.join(root, 'mission')
  const goalsRoot = path.join(root, 'goals')
  const runtimeDir = path.join(root, 'runtime')
  const codexHome = path.join(root, 'codex-home')
  await Promise.all([
    fs.promises.mkdir(repoRoot, { recursive: true }),
    fs.promises.mkdir(missionWorkspaceRoot, { recursive: true }),
    fs.promises.mkdir(goalsRoot, { recursive: true }),
    fs.promises.mkdir(runtimeDir, { recursive: true }),
    fs.promises.mkdir(codexHome, { recursive: true }),
  ])
  const config: MissionHostConfig = {
    repoRoot,
    releaseSha: 'a'.repeat(40),
    serviceEntrypointPath: path.join(repoRoot, 'dist', 'main.js'),
    runtimeContractPath: path.join(repoRoot, 'runtime.json'),
    missionWorkspaceRoot,
    goalsRoot,
    runtimeDir,
    codexHome,
    statePath: path.join(runtimeDir, 'host-state.json'),
    lockPath: path.join(runtimeDir, 'host.lock'),
    pythonPath: '/usr/bin/python3',
    codexCliPath: '/usr/bin/codex',
    modelCatalogPath: path.join(repoRoot, 'codex-model-catalog.0.144.1.json'),
    missionScriptPath: path.join(repoRoot, 'scripts', 'rh_mission.py'),
    missionModelProjectionPath: path.join(repoRoot, '.vector-mosaic-rh-mission-model-projection.json'),
    missionModelProjection: {
      inputSchema: { type: 'object' },
    },
    projectId: 'project.riemann_hypothesis',
    missionId: 'mission.example.rh.fixture6',
    objective: 'Select and advance the highest-value credible work toward RH.',
    pollIntervalMs: 0,
    permissionProfileId: 'rh_mission_host',
    expectedCliVersion: '0.144.1',
    expectedModelProvider: 'openai',
    expectedModel: 'gpt-5.6-sol',
    reasoningEffort: 'ultra',
  }
  let workspaceSequence = 0
  const allocateWorkspace = async (): Promise<string> => {
    const workspace = path.join(goalsRoot, `epoch-${workspaceSequence++}`)
    await fs.promises.mkdir(workspace)
    return workspace
  }
  const bridge = new FakeOwnerBridge()
  const store = new MemoryStateStore(freshState(config))
  return {
    root,
    config,
    bridge,
    store,
    boundaryFactory: new ScriptedBoundaryFactory([...scenarios]),
    allocateWorkspace,
  }
}

function createHost(harness: Harness): MissionHost {
  return new MissionHost(
    harness.config,
    () => harness.bridge,
    harness.boundaryFactory,
    harness.store,
    async () => {},
    harness.allocateWorkspace,
  )
}

async function cleanup(harness: Harness): Promise<void> {
  await fs.promises.rm(harness.root, { recursive: true, force: true })
}

test('productive epoch preserves useful worker material without prescribing worker choreography', async () => {
  const harness = await createHarness([
    { kind: 'checkpoint', workerCount: 1, checkpointDisposition: 'continue' },
    { kind: 'semantic_stop' },
  ])
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(result.completedEpochs, 2)
    assert.equal(harness.bridge.nativeMaterial.length, 2)
    assert.deepEqual(Object.keys(harness.bridge.nativeMaterial[0] as Record<string, unknown>).sort(), [
      'childThreadId',
      'content',
      'materialKind',
      'observationId',
      'rootThreadId',
    ])
    assert.deepEqual(
      harness.bridge.semantics.map(({ request }) => (request as Record<string, unknown>).operation),
      ['interpret_material', 'record_strategy', 'checkpoint', 'checkpoint'],
    )
    const prompt = String(harness.boundaryFactory.requests[0]?.developerInstructions)
    assert.match(prompt, /noncanonical research epoch/)
    assert.doesNotMatch(prompt, /bounded epoch/)
    assert.match(prompt, /Choose whether workers help/)
    assert.match(prompt, /Prioritize useful RH progress/)
    assert.match(prompt, /Retrieve only the exact backing material needed/)
    assert.match(prompt, /natural terminal point/)
    assert.doesNotMatch(prompt, /first substantive|synthesize before|delegation, or wait cycle/i)
    assert.doesNotMatch(prompt, /exactly two|RH_ROLE|citation|attestation|receipt|token budget|token limit/i)
    assert.doesNotMatch(prompt, /concurrency limit/i)
    assert.equal('tokenBudget' in harness.boundaryFactory.requests[0]!, false)
    assert.equal('wallClockMs' in harness.boundaryFactory.requests[0]!, false)
    assert.equal('instructionHierarchy' in harness.boundaryFactory.requests[0]!, false)
    assert.deepEqual(harness.boundaryFactory.requests[0]?.environments, [
      {
        environmentId: 'local',
        cwd: harness.boundaryFactory.boundaries[0]?.workspaceRoot,
      },
    ])
    assert.deepEqual(harness.boundaryFactory.requests[0]?.selectedCapabilityRoots, [])
    assert.equal('tokenBudget' in harness.bridge.opens[0]!, false)
    assert.equal('wallClockMs' in harness.bridge.opens[0]!, false)
    assert.equal('maxConcurrentSubagents' in harness.bridge.opens[0]!, false)
    assert.equal(harness.bridge.opens[1]?.openingDisposition, 'undecided')
    const successorRequest = harness.boundaryFactory.requests[1]!
    assert.deepEqual(successorRequest.environments, [
      {
        environmentId: 'local',
        cwd: harness.boundaryFactory.boundaries[1]?.workspaceRoot,
      },
    ])
    assert.deepEqual(successorRequest.selectedCapabilityRoots, [])
    assert.deepEqual(
      (successorRequest.dynamicTools as Array<{ name: string }>).map(({ name }) => name),
      ['rh_mission', 'rh_mission_page'],
    )
    assert.match(String(successorRequest.developerInstructions), /read-only owner reconstruction/i)
    assert.doesNotMatch(
      String(successorRequest.developerInstructions),
      /first use|before owner Executive Epoch authority/i,
    )
  } finally {
    await cleanup(harness)
  }
})

test('a predecessor stop checkpoint terminates without forcing a successor', async () => {
  const harness = await createHarness([{ kind: 'semantic_stop' }])
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(result.completedEpochs, 1)
    assert.equal(result.finalContinuity?.kind, 'checkpoint')
    assert.equal(result.finalContinuity?.disposition, 'stop')
    assert.equal(harness.boundaryFactory.requests.length, 1)
    assert.equal(harness.bridge.opens.length, 1)
    assert.equal(harness.bridge.opens[0]?.role, 'predecessor')
    assert.equal(harness.bridge.opens[0]?.openingDisposition, 'initial')
  } finally {
    await cleanup(harness)
  }
})

test('ordinary owner reads larger than four MiB remain fully available through Host-private pages', async () => {
  const harness = await createHarness([{ kind: 'large_read' }])
  const large = 'large mathematical read:' + 'x'.repeat(5 * 1024 * 1024)
  harness.bridge.largeReadContent = large
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    const projected = harness.boundaryFactory.boundaries[0]?.largeReadResult
    assert.equal(projected?.operation, 'retrieve')
    assert.equal(
      ((projected?.result as Record<string, unknown>)?.readable_content),
      large,
    )
    assert.equal(
      fs.existsSync(path.join(harness.config.runtimeDir, '.rh-mission-owner-results')),
      false,
    )
    assert.deepEqual(
      (harness.boundaryFactory.requests[0]?.dynamicTools as Array<{ name: string }>).map(({ name }) => name),
      ['rh_mission', 'rh_mission_page'],
    )
  } finally {
    await cleanup(harness)
  }
})

test('an active Host page replacement never exposes the replacement target', async () => {
  const harness = await createHarness([{ kind: 'large_read_tamper' }])
  harness.bridge.largeReadContent = 'private mathematical read:' + 'x'.repeat(5 * 1024 * 1024)
  const externalPath = path.join(harness.root, 'external-owner-secret.txt')
  const externalContent = 'replacement target must never be returned to the Goal'
  await fs.promises.writeFile(externalPath, externalContent)
  let replacementKind: 'symlink' | 'ordinary-file' = 'symlink'
  harness.boundaryFactory.onLargePageDescriptor = async (handle) => {
    const pagePath = path.join(
      harness.config.runtimeDir,
      '.rh-mission-owner-results',
      `${handle}.json`,
    )
    await fs.promises.unlink(pagePath)
    try {
      await fs.promises.symlink(externalPath, pagePath, 'file')
    } catch (error) {
      if (!['EPERM', 'EACCES'].includes(String((error as NodeJS.ErrnoException).code))) {
        throw error
      }
      replacementKind = 'ordinary-file'
      await fs.promises.copyFile(externalPath, pagePath)
    }
  }
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    const failure = harness.boundaryFactory.boundaries[0]?.tamperFailureText ?? ''
    assert.match(failure, /result page changed after Host storage/i)
    assert.doesNotMatch(failure, new RegExp(externalContent))
    assert.equal(await fs.promises.readFile(externalPath, 'utf8'), externalContent)
    assert.ok(['symlink', 'ordinary-file'].includes(replacementKind))
    assert.equal(
      fs.existsSync(path.join(harness.config.runtimeDir, '.rh-mission-owner-results')),
      false,
    )
  } finally {
    await cleanup(harness)
  }
})

test('Goal containment removes an unconsumed large-result transport file', async () => {
  const harness = await createHarness([{ kind: 'large_read_unconsumed_usage_limited' }])
  harness.bridge.largeReadContent = 'unconsumed mathematical read:' + 'x'.repeat(5 * 1024 * 1024)
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'usage_limited')
    assert.equal(
      fs.existsSync(path.join(harness.config.runtimeDir, '.rh-mission-owner-results')),
      false,
    )
  } finally {
    await cleanup(harness)
  }
})

test('startup removes only stale Host page files and never follows paging symlinks', async () => {
  const harness = await createHarness([])
  try {
    const unrelatedRuntimePath = path.join(harness.config.runtimeDir, 'mission-host-state.keep')
    const transportDirectory = path.join(harness.config.runtimeDir, '.rh-mission-owner-results')
    const stalePath = path.join(
      transportDirectory,
      'result.feedface-74cb-45cc-859a-c8216972b6de.json',
    )
    await fs.promises.mkdir(transportDirectory, { mode: 0o700 })
    await fs.promises.writeFile(unrelatedRuntimePath, 'keep')
    await fs.promises.writeFile(stalePath, 'x'.repeat(1024 * 1024))

    const externalDirectory = await fs.promises.mkdtemp(path.join(harness.root, 'external-pages-'))
    const externalPath = path.join(externalDirectory, 'external.json')
    await fs.promises.writeFile(externalPath, 'external must remain')
    const linkedPath = path.join(
      transportDirectory,
      'result.feedface-8613-4806-81ab-e7698286dd36.json',
    )
    let fileSymlinkCreated = false
    try {
      await fs.promises.symlink(externalPath, linkedPath, 'file')
      fileSymlinkCreated = true
    } catch (error) {
      if (!['EPERM', 'EACCES'].includes(String((error as NodeJS.ErrnoException).code))) {
        throw error
      }
    }

    const continuity = harness.bridge.seedCheckpoint('thread.stopped.cleanup', 'stop')
    harness.store.state = { ...freshState(harness.config), continuity }
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(fs.existsSync(stalePath), false)
    assert.equal(await fs.promises.readFile(unrelatedRuntimePath, 'utf8'), 'keep')
    assert.equal(await fs.promises.readFile(externalPath, 'utf8'), 'external must remain')
    if (fileSymlinkCreated) {
      assert.equal(fs.existsSync(linkedPath), false)
    }

    const externalTransportDirectory = await fs.promises.mkdtemp(path.join(harness.root, 'external-dir-'))
    const externalTransportFile = path.join(externalTransportDirectory, 'external.json')
    await fs.promises.writeFile(externalTransportFile, 'external directory must remain')
    let directorySymlinkCreated = false
    try {
      await fs.promises.symlink(
        externalTransportDirectory,
        transportDirectory,
        process.platform === 'win32' ? 'junction' : 'dir',
      )
      directorySymlinkCreated = true
    } catch (error) {
      if (!['EPERM', 'EACCES'].includes(String((error as NodeJS.ErrnoException).code))) {
        throw error
      }
    }
    if (directorySymlinkCreated) {
      const second = await createHost(harness).run()
      assert.equal(second.status, 'stopped_semantically')
      assert.equal(
        await fs.promises.readFile(externalTransportFile, 'utf8'),
        'external directory must remain',
      )
      assert.equal((await fs.promises.lstat(transportDirectory)).isSymbolicLink(), true)
    }
  } finally {
    await cleanup(harness)
  }
})

test('Core Goal cancellation aborts and drains an active owner semantic operation', async () => {
  const harness = await createHarness([{ kind: 'core_cancel_dynamic' }])
  harness.bridge.largeReadContent = 'owner result that remains pending until Core cancellation'
  harness.bridge.blockSemanticResponse = true
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'usage_limited')
    assert.equal(harness.bridge.semanticSignals.length, 1)
    assert.equal(harness.bridge.semanticSignals[0]?.aborted, true)
    assert.equal(harness.bridge.semanticSignals[0]?.reason, 'core_usage_limited')
  } finally {
    await cleanup(harness)
  }
})

test('Core Goal cancellation aborts and drains an active native-material owner capture', async () => {
  const harness = await createHarness([{ kind: 'core_cancel_material' }])
  harness.bridge.blockNativeMaterialResponse = true
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'usage_limited')
    assert.equal(harness.bridge.nativeMaterialSignals.length, 1)
    assert.equal(harness.bridge.nativeMaterialSignals[0]?.aborted, true)
    assert.equal(harness.bridge.nativeMaterialSignals[0]?.reason, 'core_fatal_fence')
    assert.equal(harness.bridge.nativeMaterial.length, 0)
  } finally {
    await cleanup(harness)
  }
})

test('operator cancellation drains a blocked initial reconstruction without starting a Goal', async () => {
  const harness = await createHarness([])
  harness.bridge.blockReconstructionResponse = true
  let started!: () => void
  const reconstructStarted = new Promise<void>((resolve) => {
    started = resolve
  })
  harness.bridge.onReconstructStarted = started
  const controller = new AbortController()
  try {
    const running = createHost(harness).run(controller.signal)
    await reconstructStarted
    controller.abort('operator_stop')
    const result = await running

    assert.equal(result.status, 'operator_stopped')
    assert.equal(result.completedEpochs, 0)
    assert.equal(result.finalContinuity, null)
    assert.equal(harness.bridge.opens.length, 0)
    assert.equal(harness.boundaryFactory.requests.length, 0)
    assert.equal(harness.store.state.activeGoal, null)
    assert.ok(harness.bridge.cancellations.length >= 1)
  } finally {
    await cleanup(harness)
  }
})

test('operator cancellation reaches boundary startup and pre-identity Goal startup', async (t) => {
  for (const phase of ['start', 'goal_start'] as const) {
    await t.test(phase, async () => {
      const harness = await createHarness([])
      const boundaryFactory = new SignalBlockingBoundaryFactory(phase)
      const controller = new AbortController()
      const host = new MissionHost(
        harness.config,
        () => harness.bridge,
        boundaryFactory,
        harness.store,
        async () => {},
        harness.allocateWorkspace,
      )
      try {
        const running = host.run(controller.signal)
        await boundaryFactory.entered
        assert.equal(boundaryFactory.boundary?.receivedSignal, controller.signal)

        controller.abort('operator_stop')
        const result = await running

        assert.equal(result.status, 'operator_stopped')
        assert.equal(result.completedEpochs, 0)
        assert.equal(result.finalContinuity, null)
        assert.equal(boundaryFactory.boundary?.stopCount, 1)
        assert.deepEqual(boundaryFactory.boundary?.stopCalls, [])
        assert.equal(harness.bridge.opens.length, 0)
        assert.equal(harness.store.state.activeGoal, null)
      } finally {
        await cleanup(harness)
      }
    })
  }
})

test('operator cancellation interrupts Goal-state reads and contains the materialized root', async () => {
  const harness = await createHarness([])
  const boundaryFactory = new SignalBlockingBoundaryFactory('read')
  const controller = new AbortController()
  const host = new MissionHost(
    harness.config,
    () => harness.bridge,
    boundaryFactory,
    harness.store,
    async () => {},
    harness.allocateWorkspace,
  )
  try {
    const running = host.run(controller.signal)
    await boundaryFactory.entered
    assert.equal(boundaryFactory.boundary?.receivedSignal, controller.signal)
    assert.equal(harness.bridge.opens.length, 1)

    controller.abort('operator_stop')
    const result = await running

    assert.equal(result.status, 'operator_stopped')
    assert.equal(result.completedEpochs, 0)
    assert.equal(result.finalContinuity?.kind, 'failed_epoch')
    assert.equal(result.finalContinuity?.failureReason, 'operator_stop')
    assert.deepEqual(boundaryFactory.boundary?.stopCalls, [
      { threadId: 'thread.signal-cancellation', reason: 'operator_stop' },
    ])
    assert.equal(boundaryFactory.boundary?.stopCount, 1)
    assert.equal(harness.store.state.activeGoal, null)
  } finally {
    await cleanup(harness)
  }
})

test('operator cancellation during known-root Goal startup preserves the operator-stop reason', async () => {
  const harness = await createHarness([])
  const boundaryFactory = new SignalBlockingBoundaryFactory('goal_start_known')
  const controller = new AbortController()
  const host = new MissionHost(
    harness.config,
    () => harness.bridge,
    boundaryFactory,
    harness.store,
    async () => {},
    harness.allocateWorkspace,
  )
  try {
    const running = host.run(controller.signal)
    await boundaryFactory.entered
    assert.equal(boundaryFactory.boundary?.receivedSignal, controller.signal)
    assert.equal(harness.bridge.opens.length, 1)

    controller.abort('operator_stop')
    const result = await running

    assert.equal(result.status, 'operator_stopped')
    assert.equal(result.finalContinuity?.kind, 'failed_epoch')
    assert.equal(result.finalContinuity?.failureReason, 'operator_stop')
    assert.deepEqual(boundaryFactory.boundary?.stopCalls, [
      { threadId: 'thread.signal-cancellation', reason: 'operator_stop' },
    ])
    assert.equal(harness.store.state.activeGoal, null)
  } finally {
    await cleanup(harness)
  }
})

test('operator cancellation after an owner checkpoint commit reconciles without a duplicate write on restart', async () => {
  const harness = await createHarness([{ kind: 'semantic_stop' }])
  harness.bridge.blockCheckpointResponse = true
  let committed!: () => void
  const ownerCommitted = new Promise<void>((resolve) => {
    committed = resolve
  })
  harness.bridge.onCheckpointCommitted = committed
  const controller = new AbortController()
  try {
    const running = createHost(harness).run(controller.signal)
    await ownerCommitted
    controller.abort('operator_stop')
    const cancelled = await running

    assert.equal(cancelled.status, 'operator_stopped')
    assert.equal(cancelled.finalContinuity?.kind, 'checkpoint')
    assert.equal(cancelled.finalContinuity?.disposition, 'stop')
    assert.equal(harness.bridge.failures.length, 0)
    assert.ok(harness.bridge.cancellations.length >= 1)
    assert.equal(harness.store.state.activeGoal, null)

    harness.bridge.blockCheckpointResponse = false
    const restarted = await createHost(harness).run()
    assert.equal(restarted.status, 'stopped_semantically')
    assert.equal(harness.bridge.opens.length, 1)
    assert.equal(harness.boundaryFactory.requests.length, 1)
    assert.equal(harness.bridge.failures.length, 0)
  } finally {
    await cleanup(harness)
  }
})

test('one rejected material capture does not discard the rest of a productive epoch', async () => {
  const harness = await createHarness([
    { kind: 'checkpoint', workerCount: 1, checkpointDisposition: 'continue' },
    { kind: 'semantic_stop' },
  ])
  harness.bridge.captureFailuresRemaining = 1
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(result.completedEpochs, 2)
    assert.equal(harness.bridge.nativeMaterial.length, 1)
    assert.equal(
      (harness.bridge.nativeMaterial[0] as Record<string, unknown>).materialKind,
      'output',
    )
    assert.deepEqual(
      harness.bridge.semantics.map(({ request }) => (request as Record<string, unknown>).operation),
      ['interpret_material', 'record_strategy', 'checkpoint', 'checkpoint'],
    )
  } finally {
    await cleanup(harness)
  }
})

test('checkpoint redirect to a blocked idle Goal completes from owner continuity and starts a fresh successor', async () => {
  const harness = await createHarness([
    {
      kind: 'checkpoint',
      workerCount: 0,
      checkpointDisposition: 'redirect',
      terminalGoalStatus: 'blocked',
    },
    { kind: 'semantic_stop', terminalGoalStatus: 'blocked' },
  ])
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(result.completedEpochs, 2)
    assert.deepEqual(harness.bridge.opens.map(({ role }) => role), ['predecessor', 'fresh_successor'])
    assert.equal(harness.boundaryFactory.requests.length, 2)
    assert.equal(harness.bridge.failures.length, 0)
    assert.equal(result.finalContinuity?.kind, 'checkpoint')
    assert.equal(result.finalContinuity?.disposition, 'stop')
  } finally {
    await cleanup(harness)
  }
})

test('blocked idle Goal without owner continuity remains fatal', async () => {
  const harness = await createHarness([{ kind: 'blocked_without_checkpoint' }])
  try {
    await assert.rejects(
      createHost(harness).run(),
      /Executive Epoch reached non-success terminal blocked/,
    )

    assert.equal(harness.store.state.activeGoal, null)
    assert.equal(harness.store.state.continuity?.kind, 'failed_epoch')
    assert.equal(harness.store.state.continuity?.failureReason, 'boundary_failure')
    assert.deepEqual(harness.bridge.failures.map(({ reason }) => reason), ['boundary_failure'])
  } finally {
    await cleanup(harness)
  }
})

test('Host continues through checkpoints until one checkpoint semantically stops', async () => {
  const harness = await createHarness([
    { kind: 'checkpoint', workerCount: 0, checkpointDisposition: 'continue' },
    {
      kind: 'checkpoint',
      workerCount: 1,
      checkpointDisposition: 'revise',
    },
    { kind: 'semantic_stop' },
  ])
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(result.completedEpochs, 3)
    assert.equal(harness.bridge.nativeMaterial.length, 2)
    assert.equal(harness.bridge.opens[1]?.openingDisposition, 'undecided')
    assert.deepEqual(Object.keys(harness.store.state).sort(), [
      'activeGoal',
      'continuity',
      'missionId',
      'schemaVersion',
      'updatedAt',
    ])

    assert.equal(harness.boundaryFactory.requests.length, 3)
  } finally {
    await cleanup(harness)
  }
})

test('provider usage limit is a clean bounded halt with durable owner failure continuity', async () => {
  const harness = await createHarness([{ kind: 'usage_limited' }])
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'usage_limited')
    assert.equal(result.completedEpochs, 0)
    assert.equal(result.finalContinuity?.kind, 'failed_epoch')
    assert.equal(result.finalContinuity?.failureReason, 'usageLimited')
    assert.equal(harness.store.state.activeGoal, null)
    assert.deepEqual(harness.bridge.failures.map(({ reason }) => reason), ['usageLimited'])
  } finally {
    await cleanup(harness)
  }
})

test('model contract violation retains its exact durable failure cause', async () => {
  const harness = await createHarness([{ kind: 'model_contract_violation' }])
  try {
    await assert.rejects(createHost(harness).run(), /simulated model contract violation/)

    assert.equal(harness.store.state.activeGoal, null)
    assert.equal(harness.store.state.continuity?.kind, 'failed_epoch')
    assert.equal(
      harness.store.state.continuity?.failureReason,
      'model_contract_violation',
    )
    assert.deepEqual(
      harness.bridge.terminations.map(({ reason }) => reason),
      ['model_contract_violation'],
    )
    assert.deepEqual(
      harness.bridge.failures.map(({ reason }) => reason),
      ['model_contract_violation'],
    )
  } finally {
    await cleanup(harness)
  }
})

test('crash recovery trusts matching owner checkpoint continuity and resumes with a fresh successor', async () => {
  const harness = await createHarness([{ kind: 'recovery' }, { kind: 'semantic_stop' }])
  try {
    const threadId = 'thread.crashed'
    const workspaceRoot = await harness.allocateWorkspace()
    const continuity = harness.bridge.seedCheckpoint(threadId, 'continue')
    harness.store.state = {
      ...freshState(harness.config),
      activeGoal: {
        role: 'predecessor',
        phase: 'registered',
        threadId,
        objective: harness.config.objective,
        workspaceRoot,
        openingDisposition: 'initial',
        executiveEpochId: `epoch.${threadId}`,
        failureReason: null,
      },
      continuity,
    }

    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(result.completedEpochs, 2)
    assert.equal(harness.boundaryFactory.requests.length, 1)
    assert.equal(harness.bridge.opens.at(-1)?.role, 'fresh_successor')
  } finally {
    await cleanup(harness)
  }
})

test('restart after a durable stop checkpoint starts no new Goal or owner epoch', async () => {
  const harness = await createHarness([])
  try {
    const continuity = harness.bridge.seedCheckpoint('thread.stopped', 'stop')
    harness.store.state = {
      ...freshState(harness.config),
      continuity,
    }

    const result = await createHost(harness).run()

    assert.equal(result.status, 'stopped_semantically')
    assert.equal(result.completedEpochs, 0)
    assert.deepEqual(result.finalContinuity, continuity)
    assert.equal(harness.boundaryFactory.requests.length, 0)
    assert.equal(harness.bridge.opens.length, 0)
  } finally {
    await cleanup(harness)
  }
})

test('legacy quota-limited failure continuity resumes as an undecided successor', async () => {
  for (const failureReason of ['budgetLimited', 'wallClockDeadline']) {
    const harness = await createHarness([{ kind: 'semantic_stop' }])
    try {
      const continuity = harness.bridge.seedFailure(`thread.legacy.${failureReason}`, failureReason)
      harness.store.state = {
        ...freshState(harness.config),
        continuity,
      }

      const result = await createHost(harness).run()

      assert.equal(result.status, 'stopped_semantically')
      assert.equal(result.completedEpochs, 1)
      assert.equal(harness.boundaryFactory.requests.length, 1)
      assert.equal(harness.bridge.opens.length, 1)
      assert.equal(harness.bridge.opens[0]?.role, 'fresh_successor')
      assert.equal(harness.bridge.opens[0]?.openingDisposition, 'undecided')
      assert.equal(result.finalContinuity?.kind, 'checkpoint')
      assert.equal(result.finalContinuity?.disposition, 'stop')
    } finally {
      await cleanup(harness)
    }
  }
})

test('crash recovery derives usage limit from the stopped Goal when Host persistence lost the status', async () => {
  const harness = await createHarness([{ kind: 'recovery', stoppedStatus: 'usageLimited' }])
  try {
    const threadId = 'thread.usage-crash'
    const workspaceRoot = await harness.allocateWorkspace()
    harness.store.state = {
      ...freshState(harness.config),
      activeGoal: {
        role: 'predecessor',
        phase: 'registered',
        threadId,
        objective: harness.config.objective,
        workspaceRoot,
        openingDisposition: 'initial',
        executiveEpochId: `epoch.${threadId}`,
        failureReason: null,
      },
    }

    const result = await createHost(harness).run()

    assert.equal(result.status, 'usage_limited')
    assert.equal(result.completedEpochs, 0)
    assert.equal(result.finalContinuity?.failureReason, 'usageLimited')
    assert.equal(harness.boundaryFactory.requests.length, 0)
    assert.equal(harness.store.state.activeGoal, null)
  } finally {
    await cleanup(harness)
  }
})

test('JSON state store rejects unsupported state schemas', async () => {
  const harness = await createHarness([])
  try {
    await fs.promises.writeFile(
      harness.config.statePath,
      JSON.stringify({
        schemaVersion: 'workstation_control.rh_mission_host_state.v2',
        missionId: harness.config.missionId,
      }),
    )
    const store = new JsonMissionHostStateStore(harness.config)
    await assert.rejects(store.load(), /lean current schema/)
  } finally {
    await cleanup(harness)
  }
})
