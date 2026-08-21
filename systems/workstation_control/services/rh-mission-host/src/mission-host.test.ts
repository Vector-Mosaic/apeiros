import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type { MissionHostConfig } from './config.js'
import {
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
  | Readonly<{ kind: 'wall_clock_limited' }>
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
  captureFailuresRemaining = 0

  private currentCheckpoint: JsonObject | null = null
  private failedEpoch: JsonObject | null = null
  private continuityHead: JsonObject | null = null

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
  ): Promise<JsonObject> {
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
      return {
        status: 'completed',
        operation,
        result: { record_id: continuity.ownerId },
      }
    }
    return { status: 'completed', operation, result: { accepted: true } }
  }

  async captureNativeMaterialObservation(
    observation: unknown,
    _binding: ExecutiveEpochBinding,
  ): Promise<JsonObject> {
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

  constructor(
    readonly workspaceRoot: string,
    private readonly callbacks: CodexEpochBoundaryCallbacks,
    private readonly scenario: EpochScenario,
    private readonly threadId: string,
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
      wallClockMs: Number(this.request.wallClockMs),
      deadlineAt: new Date(Date.now() + Number(this.request.wallClockMs)).toISOString(),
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

  private async requireSuccessfulToolCall(call: any): Promise<void> {
    const result = await this.callbacks.onDynamicToolCall(call)
    if (!result.success) {
      throw new Error(`scripted dynamic tool call failed: ${JSON.stringify(result.contentItems)}`)
    }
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
    if (this.scenario.kind === 'wall_clock_limited') {
      await this.callbacks.onGoalTermination({
        threadId: this.threadId,
        reason: 'wall_clock_deadline',
        containmentScope: 'goal_local',
      } as any)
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
      })
      await this.callbacks.onNativeMaterialObserved({
        observationId: `output.${childThreadId}`,
        materialKind: 'output',
        content: `Mathematically useful result ${index}`,
        rootThreadId: this.threadId,
        childThreadId,
      })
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
    if (this.scenario.kind === 'usage_limited') {
      return 'usageLimited'
    }
    if (this.scenario.kind === 'wall_clock_limited') {
      return 'active'
    }
    if (this.scenario.kind === 'blocked_without_checkpoint') {
      return 'blocked'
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
  await Promise.all([
    fs.promises.mkdir(repoRoot, { recursive: true }),
    fs.promises.mkdir(missionWorkspaceRoot, { recursive: true }),
    fs.promises.mkdir(goalsRoot, { recursive: true }),
    fs.promises.mkdir(runtimeDir, { recursive: true }),
  ])
  const config: MissionHostConfig = {
    repoRoot,
    releaseSha: 'a'.repeat(40),
    serviceEntrypointPath: path.join(repoRoot, 'dist', 'main.js'),
    runtimeContractPath: path.join(repoRoot, 'runtime.json'),
    missionWorkspaceRoot,
    goalsRoot,
    runtimeDir,
    statePath: path.join(runtimeDir, 'host-state.json'),
    lockPath: path.join(runtimeDir, 'host.lock'),
    pythonPath: '/usr/bin/python3',
    codexCliPath: '/usr/bin/codex',
    missionScriptPath: path.join(repoRoot, 'scripts', 'rh_mission.py'),
    missionModelProjectionPath: path.join(repoRoot, '.vector-mosaic-rh-mission-model-projection.json'),
    missionModelProjection: {
      inputSchema: { type: 'object' },
    },
    projectId: 'project.riemann_hypothesis',
    missionId: 'mission.example.rh.fixture6',
    objective: 'Select and advance the highest-value credible work toward RH.',
    wallClockMs: 21_600_000,
    maxConcurrentSubagents: 2,
    pollIntervalMs: 0,
    bridgeTimeoutMs: 120_000,
    permissionProfileId: 'rh_mission_host',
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
    assert.match(prompt, /Choose whether workers help/)
    assert.match(prompt, /Prioritize useful RH progress/)
    assert.match(prompt, /Retrieve only the exact backing material needed/)
    assert.match(prompt, /natural terminal point/)
    assert.doesNotMatch(prompt, /first substantive|synthesize before|delegation, or wait cycle/i)
    assert.doesNotMatch(prompt, /exactly two|RH_ROLE|citation|attestation|receipt|token budget|token limit/i)
    assert.equal('tokenBudget' in harness.boundaryFactory.requests[0]!, false)
    assert.equal('instructionHierarchy' in harness.boundaryFactory.requests[0]!, false)
    assert.equal('tokenBudget' in harness.bridge.opens[0]!, false)
    assert.equal(harness.bridge.opens[1]?.openingDisposition, 'undecided')
    const successorRequest = harness.boundaryFactory.requests[1]!
    assert.deepEqual(
      (successorRequest.dynamicTools as Array<{ name: string }>).map(({ name }) => name),
      ['rh_mission'],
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

test('wall-clock limit remains a clean bounded halt rather than a generic boundary failure', async () => {
  const harness = await createHarness([{ kind: 'wall_clock_limited' }])
  try {
    const result = await createHost(harness).run()

    assert.equal(result.status, 'wall_clock_limited')
    assert.equal(result.completedEpochs, 0)
    assert.equal(result.finalContinuity?.kind, 'failed_epoch')
    assert.equal(result.finalContinuity?.failureReason, 'wallClockDeadline')
    assert.deepEqual(harness.bridge.terminations.map(({ reason }) => reason), ['wall_clock_deadline'])
    assert.deepEqual(harness.bridge.failures.map(({ reason }) => reason), ['wallClockDeadline'])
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

test('legacy budget-limited failure continuity resumes as an undecided successor', async () => {
  const harness = await createHarness([{ kind: 'semantic_stop' }])
  try {
    const continuity = harness.bridge.seedFailure('thread.legacy-budget', 'budgetLimited')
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
