import assert from 'node:assert/strict'
import path from 'node:path'
import test from 'node:test'

import {
  CodexAppServerBoundary,
  GoalEpochSharedAuthorityLossError,
  ManagedParticipantRecoveryPreflightError,
  boundaryErrorLogFields,
  type CodexAppServerBoundaryOptions,
  type DynamicToolCallResult,
  type GoalEpochOperationContext,
  type GoalProcessConfig,
  type ThreadGoal,
} from './boundary.js'
import { managedRegistrationAdmissionReady, NATIVE_NUL_STARTUP_REFUSAL_EXECUTABLE_SHA256, NATIVE_NUL_STARTUP_REFUSAL_PRODUCERS,
  NATIVE_PRE_EXEC_STARTUP_REFUSAL_EXECUTABLE_SHA256, NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256, projectManagedCapacity, type ManagedParticipantControl, type ManagedParticipantRequest,
  type ManagedParticipantRegisteredCommand, type ManagedParticipantState } from './managed-participant.js'

const READ_ROOT = path.resolve('.')
const MODEL = 'gpt-5.6-sol'
const POLICY: GoalProcessConfig = {
  permissionProfileId: 'rh-managed-test',
  expectedCliVersion: '0.153.4',
  expectedModelProvider: 'openai',
  expectedModel: MODEL,
  reasoningEffort: 'ultra',
  modelCatalogPath: path.join(READ_ROOT, 'codex-model-catalog.0.153.4.json'),
  appServerCwd: path.resolve('..', 'managed-participant-app-server'),
  protectedRoot: path.resolve('..', 'managed-participant-codex-home'),
  readOnlyRoots: [READ_ROOT],
}

const ARGUMENT_LIST_STARTUP_FAILURE = { id: 'refused', type: 'commandExecution', source: 'unifiedExecStartup', status: 'failed',
  processId: null, exitCode: -1, durationMs: 0, aggregatedOutput: 'Failed to create unified exec process: Argument list too long (os error 7)' }

const NUL_STARTUP_FAILURE = { ...ARGUMENT_LIST_STARTUP_FAILURE, command: '<command included NUL byte>',
  aggregatedOutput: 'Failed to create unified exec process: nul byte found in provided data' }

const BSD_NATIVE_SHA256 = '8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b'

type Rpc = { method: string; params: Record<string, unknown> }
type Item = { turnId: string; item: Record<string, unknown> }
type Page = { data: Item[]; nextCursor: string | null; backwardsCursor: string | null }

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {}
}

function managedRequest(
  executionId = 'execution-a',
  overrides: Partial<ManagedParticipantRequest> = {},
): ManagedParticipantRequest {
  return {
    executionId,
    mode: 'goal',
    objective: 'Investigate the assigned mathematical question.',
    developerInstructions: 'Preserve useful results and the actual scope of the assignment.',
    dynamicTools: [],
    ...overrides,
  }
}

/**
 * A native wire fixture, not a fake managed owner. It records the exact calls
 * sent to the pinned App Server routes and emits native lifecycle messages.
 * No process, account, model inference or filesystem operation is performed.
 */
class ManagedWireBoundary extends CodexAppServerBoundary {
  readonly calls: Rpc[] = []
  readonly responses: { id: string | number; result: DynamicToolCallResult }[] = []
  readonly failedMethods = new Set<string>()
  readonly handlers = new Map<string, (params: Record<string, unknown>) => Promise<unknown>>()
  readonly pages = new Map<string, Page>()
  readonly items: Item[] = []
  readonly nativeCommands: ManagedParticipantRegisteredCommand[] = []
  readonly workspace: string
  goal: ThreadGoal | null = null
  activeTurnId: string | null = null
  nextTurnNumber = 1
  freshThreadStatus: unknown = null
  nativeExecutionId: string | null = null
  nativeHeld = true
  compareAndStart = false
  blockedTools = 0
  samplingFailure?: unknown
  private readonly selectedEffort: string
  unresolvedCodeModeExecutions: ManagedParticipantControl['unresolvedCodeModeExecutions'] = []
  get custodyId(): string { return 'native-custody-' + this.threadId }

  constructor(
    readonly threadId = 'native-a',
    options: CodexAppServerBoundaryOptions = {},
  ) {
    const workspace = path.resolve('..', 'managed-participant-' + threadId)
    super('codex', workspace, {
      restartOnUnexpectedExit: false,
      goalPolicy: POLICY,
      onGoalTermination: async () => undefined,
      onMissionFence: async () => undefined,
      onManagedParticipantIdentityMaterialized: async () => undefined,
      ...options,
    })
    this.workspace = workspace
    this.selectedEffort = options.goalPolicy?.reasoningEffort ?? POLICY.reasoningEffort
  }

  protected override async ensureReady(): Promise<void> {}

  protected override respondToServerRequest(
    id: string | number,
    result: DynamicToolCallResult,
  ): void {
    this.responses.push({ id, result })
  }

  private thread(): Record<string, unknown> {
    return {
      id: this.threadId,
      parentThreadId: null,
      ephemeral: false,
      cwd: this.workspace,
      historyMode: 'paginated',
      status: this.freshThreadStatus ?? { type: this.activeTurnId ? 'active' : 'idle' },
      turns: this.activeTurnId
        ? [{ id: this.activeTurnId, status: 'inProgress', items: [] }]
        : [],
    }
  }

  private startedThread(): Record<string, unknown> {
    return {
      thread: this.thread(),
      modelProvider: 'openai',
      model: MODEL,
      reasoningEffort: this.selectedEffort,
      cwd: this.workspace,
      runtimeWorkspaceRoots: [this.workspace],
      approvalPolicy: 'never',
      approvalsReviewer: 'user',
      activePermissionProfile: { id: POLICY.permissionProfileId },
      sandbox: { networkAccess: true },
    }
  }

  private beginTurn(): string {
    const id = this.threadId + '-turn-' + this.nextTurnNumber++
    this.activeTurnId = id
    queueMicrotask(() => {
      void this.deliver({
        method: 'turn/started',
        params: { threadId: this.threadId, turn: { id, status: 'inProgress' } },
      })
    })
    return id
  }

  protected override async request(method: string, input: unknown): Promise<any> {
    const params = record(input)
    this.calls.push({ method, params })
    if (this.failedMethods.has(method)) throw new Error(method + ' unavailable in fixture')
    const handler = this.handlers.get(method)
    if (handler) return handler(params)
    if (method === 'thread/start' || method === 'thread/resume') {
      return { result: this.startedThread() }
    }
    if (method === 'thread/goal/set') {
      this.goal = {
        threadId: this.threadId,
        objective: String(params.objective ?? this.goal?.objective),
        status: params.status as ThreadGoal['status'],
        tokensUsed: 0,
        timeUsedSeconds: 0,
        createdAt: 1,
        updatedAt: (this.goal?.updatedAt ?? 0) + 1,
      }
      if (this.goal.status === 'active' && this.activeTurnId === null) this.beginTurn()
      return { result: { goal: this.goal } }
    }
    if (method === 'thread/goal/get') return { result: { goal: this.goal } }
    if (method === 'thread/managed/control') {
      if (this.nativeExecutionId !== null) assert.equal(params.executionId, this.nativeExecutionId)
      if (params.action === 'bind') this.nativeExecutionId = String(params.executionId)
      if (params.action === 'hold') this.nativeHeld = true
      if (params.action === 'release') this.nativeHeld = false
      return { result: { executionId: this.nativeExecutionId, custodyId: this.custodyId, held: this.nativeHeld,
        ...(this.compareAndStart ? { managedContinuation: 'compare_and_start_v1' } : {}),
        ...(this.samplingFailure === undefined ? {} : { samplingFailure: this.samplingFailure }),
        commandSequence: this.nativeCommands.length,
        admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: this.unresolvedCodeModeExecutions,
        activeInference: 0, activeOwnerOperations: 0, blockedTools: this.blockedTools, waitingInference: 0 } }
    }
    if (method === 'thread/managed/commands') {
      assert.equal(params.custodyId, this.custodyId)
      const after = Number(params.afterCommandSequence)
      const through = Number(params.throughCommandSequence ?? this.nativeCommands.length)
      const commands = this.nativeCommands.filter(command => command.commandSequence > after && command.commandSequence <= through)
        .slice(0, params.limit === undefined ? undefined : Number(params.limit))
      const next = commands.at(-1)?.commandSequence ?? after
      return { result: { executionId: this.nativeExecutionId, custodyId: this.custodyId,
        afterCommandSequence: after, throughCommandSequence: through, nextAfterCommandSequence: next,
        hasMore: next < through, commands } }
    }
    if (method === 'thread/managed/commandStates/read') {
      return { result: { executionId: this.nativeExecutionId, custodyId: this.custodyId,
        commands: (params.commands as { itemId: string; processId: string }[]).map(command => {
          const current = this.nativeCommands.find(row => row.itemId === command.itemId && row.processId === command.processId)
          return current ? { ...command, found: true, turnId: current.turnId,
            exited: ['completed', 'failed', 'declined'].includes(current.status), exitCode: current.exitCode,
            descendantStatus: current.descendantStatus } : { ...command, found: false }
        }) } }
    }
    if (method === 'thread/goal/clear') {
      this.goal = null
      return { result: { cleared: true } }
    }
    if (method === 'thread/read') return { result: { thread: this.thread() } }
    if (method === 'thread/list') return { result: { data: [], nextCursor: null } }
    if (method === 'thread/turns/list') {
      return { result: {
        data: this.activeTurnId
          ? [{ id: this.activeTurnId, status: 'inProgress', items: [] }]
          : [],
        nextCursor: null,
        backwardsCursor: null,
      } }
    }
    if (method === 'thread/items/list') {
      return { result: this.pages.get(String(params.cursor ?? '')) ?? {
        data: this.items,
        nextCursor: null,
        backwardsCursor: null,
      } }
    }
    if (method === 'turn/start') {
      const turnId = this.beginTurn()
      this.items.push({ turnId, item: {
        id: 'user-' + this.items.length,
        type: 'userMessage',
        clientId: params.clientUserMessageId,
        content: params.input,
      } })
      return { result: { turn: { id: turnId, status: 'inProgress' } } }
    }
    if (method === 'turn/steer') {
      assert.equal(params.expectedTurnId, this.activeTurnId)
      this.items.push({ turnId: this.activeTurnId!, item: {
        id: 'user-' + this.items.length,
        type: 'userMessage',
        clientId: params.clientUserMessageId,
        content: params.input,
      } })
      return { result: { turnId: this.activeTurnId } }
    }
    if (method === 'turn/interrupt') {
      const id = this.activeTurnId
      this.activeTurnId = null
      if (id) {
        queueMicrotask(() => void this.deliver({
          method: 'turn/completed',
          params: { threadId: this.threadId, turn: { id, status: 'interrupted' } },
        }))
      }
      return { result: {} }
    }
    if (method === 'thread/inject_items' || method === 'thread/archive') return { result: {} }
    if (method === 'account/read') return { result: { account: { type: 'chatgpt', email: 'fixture@example.test' } } }
    if (method === 'account/rateLimits/read') {
      return { result: {
        rateLimitResetCredits: { availableCount: 3, credits: [{ id: 'private-credit-id' }] },
        rateLimitsByLimitId: { codex: {
          limitId: 'codex',
          primary: { usedPercent: 63, windowDurationMins: 300, resetsAt: 1_800_000_000 },
          secondary: null,
        } },
      } }
    }
    throw new Error('unexpected fixture RPC: ' + method)
  }

  nativeError(method: string, message: string, code = -32600): Promise<never> {
    // Exercise the real response decoder and its private typed error rather than
    // replacing the production error guard with a fixture-only approximation.
    const id = 'fixture-error-' + this.calls.length
    const bridge = this as unknown as { pending: Map<string, {
      method: string; resolve: (value: unknown) => void; reject: (error: unknown) => void; cleanup: () => void
    }> }
    const result = new Promise<never>((resolve, reject) => {
      bridge.pending.set(id, { method, resolve: value => resolve(value as never), reject, cleanup: () => undefined })
    })
    this.dispatchDecodedMessage({ jsonrpc: '2.0', id, error: { code, message } })
    return result
  }

  async deliver(message: unknown): Promise<void> {
    const wire = record(message)
    const params = record(wire.params)
    if (wire.method === 'turn/completed') this.activeTurnId = null
    if (wire.method === 'turn/started') this.activeTurnId = String(record(params.turn).id)
    await this.enqueueRuntimeMessage(message)
  }

  async completeTurn(): Promise<void> {
    const id = this.activeTurnId
    assert.ok(id)
    await this.deliver({
      method: 'turn/completed',
      params: { threadId: this.threadId, turn: { id, status: 'completed' } },
    })
  }
}

test('stopped Goal correction reconciles the original owner after lost delivery and refuses other Goals', async () => {
  const boundary = new ManagedWireBoundary()
  const original = managedRequest()
  const replacement = 'Follow the current Mission-owned mathematical purpose.'
  const before: ThreadGoal = { threadId: boundary.threadId, objective: original.objective, status: 'paused',
    tokenBudget: 700, tokensUsed: 46, timeUsedSeconds: 22, createdAt: 10, updatedAt: 22 }
  boundary.goal = before
  const correct = () => boundary.reconcileStoppedParticipantGoalObjective(boundary.threadId, original, replacement)
  await assert.rejects(correct, /unloaded native thread/)
  boundary.freshThreadStatus = { type: 'notLoaded' }
  for (const status of ['active', 'blocked', 'usageLimited', 'complete'] as const) {
    boundary.goal = { ...before, status }
    await assert.rejects(correct, /exact paused predecessor/)
  }
  boundary.goal = { ...before, objective: 'Separately authored Goal' }
  await assert.rejects(correct, /exact paused predecessor/)
  boundary.goal = null
  await assert.rejects(correct, /wrong shape/)
  assert.equal(boundary.calls.some(call => call.method === 'thread/goal/set'), false)
  boundary.goal = before
  const expected = { ...before, objective: replacement, updatedAt: 25 }
  boundary.handlers.set('thread/goal/set', async params => {
    assert.deepEqual(params, { threadId: boundary.threadId, objective: replacement, status: 'paused', origin: 'automatic' })
    boundary.goal = expected
    throw new Error('Loss of the original reply after commit')
  })
  assert.deepEqual(await correct(), expected)
  assert.deepEqual(await correct(), expected)
  assert.equal(boundary.calls.filter(call => call.method === 'thread/goal/set').length, 1)
  assert.ok(boundary.calls.every(call => ['thread/read', 'thread/goal/get', 'thread/goal/set'].includes(call.method)))
})

test('managed roots preserve confinement and are independent of another participant lifetime', async () => {
  const first = new ManagedWireBoundary('native-first')
  const second = new ManagedWireBoundary('native-second', { goalPolicy: { ...POLICY, publicReasoningSummary: 'auto' } })
  const firstIdentity = await first.startManagedParticipant(managedRequest('execution-first'))
  const secondIdentity = await second.startManagedParticipant(managedRequest('execution-second'))
  assert.deepEqual(firstIdentity, { threadId: 'native-first', executionId: 'execution-first', mode: 'goal' })
  assert.deepEqual(secondIdentity, { threadId: 'native-second', executionId: 'execution-second', mode: 'goal' })
  const start = first.calls.find((call) => call.method === 'thread/start')!
  assert.equal(record(start.params.config).model_reasoning_summary, undefined)
  assert.equal(record(second.calls.find(call => call.method === 'thread/start')?.params.config).model_reasoning_summary, 'auto')
  assert.equal(start.params.model, MODEL)
  assert.equal(start.params.modelProvider, 'openai')
  assert.equal(start.params.allowProviderModelFallback, false)
  assert.equal(start.params.permissions, POLICY.permissionProfileId)
  assert.equal(start.params.historyMode, 'paginated')
  assert.deepEqual(start.params.runtimeWorkspaceRoots, [first.workspace])
  assert.equal(record(start.params.config)['features.multi_agent'], true)
  assert.equal(record(start.params.config)['features.multi_agent_v2.enabled'], true)
  assert.equal('agents.max_threads' in record(start.params.config), false)
  const secondCallCount = second.calls.length
  await first.suspendManagedParticipant(firstIdentity.threadId, 'operator_stop')
  assert.equal(second.calls.length, secondCallCount)
  assert.equal(second.goal?.status, 'active')
  assert.ok(second.activeTurnId)
})

test('a constrained managed role disables internal native helpers explicitly', async () => {
  const boundary = new ManagedWireBoundary('constrained-role')
  await boundary.startManagedParticipant(managedRequest('constrained-execution', { allowInternalHelpers: false }))
  const config = record(boundary.calls.find(call => call.method === 'thread/start')!.params.config)
  assert.equal(config['agents.enabled'], false)
  assert.equal(config['features.multi_agent_v2.enabled'], false)
})

test('current runtime policy callback follows initial context and precedes the first managed release', async () => {
  let observed = 0
  const boundary: ManagedWireBoundary = new ManagedWireBoundary('runtime-policy-order', {
    onManagedParticipantBeforeRelease: async (identity): Promise<void> => {
      observed++
      assert.equal(identity.threadId, boundary.threadId)
      assert.equal(identity.custodyId, boundary.custodyId)
      assert.equal(boundary.nativeHeld, true)
      assert.ok(boundary.calls.some(call => call.method === 'thread/inject_items'))
      assert.equal(boundary.calls.some(call => call.method === 'thread/managed/control' && call.params.action === 'release'), false)
    },
  })
  await boundary.startManagedParticipant(managedRequest('runtime-policy-order-execution', { initialContextText: 'Preserve this original scientific account.' }))
  assert.equal(observed, 1)
  await boundary.holdManagedParticipant(boundary.threadId)
  await boundary.releaseManagedParticipant(boundary.threadId)
  assert.equal(observed, 1, 'ordinary tool-owner admission release does not inject while that tool is admitted')
})

test('failed current runtime policy delivery retains held materialization without first inference', async () => {
  const boundary = new ManagedWireBoundary('runtime-policy-denied', {
    onManagedParticipantBeforeRelease: async () => { throw new Error('current developer policy unconfirmed') },
  })
  await assert.rejects(boundary.startManagedParticipant(managedRequest('runtime-policy-denied-execution')), /current developer policy unconfirmed/)
  assert.equal(boundary.calls.some(call => call.method === 'thread/managed/control' && call.params.action === 'release'), false)
  assert.equal(boundary.calls.some(call => call.method === 'thread/goal/set' && call.params.status === 'active'), false)
  assert.equal(boundary.calls.some(call => call.method === 'turn/start'), false)
})

test('quota holds the same native family with only its registered local command running', async () => {
  const boundary = new ManagedWireBoundary('quota-local')
  const request = managedRequest('quota-execution')
  await boundary.startManagedParticipant(request)
  const target = { executionId: request.executionId, nativeThreadId: boundary.threadId, custodyId: boundary.custodyId,
    turnId: boundary.activeTurnId!, itemId: 'finite-calculation', processId: '72' }
  let familyInference = 0
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    if (params.action === 'release') boundary.nativeHeld = false
    return { result: { executionId: target.executionId, custodyId: target.custodyId, held: boundary.nativeHeld,
      commandSequence: boundary.nativeCommands.length, admittedTools: 0, admittedToolCalls: [],
      unresolvedCodeModeExecutions: [], activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
      helpersCoverage: 'current_family_incarnation', helperGeneration: 0, helperMembers: [], familyAdmittedTools: 0,
      familyActiveInference: familyInference, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } }
  })
  boundary.nativeCommands.push({ commandSequence: 1, turnId: target.turnId, itemId: target.itemId, processId: target.processId,
    cwd: boundary.workspace, status: 'running', exitCode: null, descendantStatus: 'unestablished', sourceCommandMatches: null })
  const hold = () => boundary.parkManagedParticipant(boundary.threadId, 'usage_limited', undefined, [target])
  assert.equal((await hold()).state, 'inference_held_with_local_compute')
  assert.equal(boundary.nativeHeld, true)
  assert.equal(boundary.goal?.status, 'usageLimited')
  const wrongCustody = { ...target, custodyId: 'different-session' }
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'usage_limited', undefined, [wrongCustody])).state,
    'retained_execution')
  familyInference = 1
  assert.equal((await hold()).state, 'retained_execution')
  familyInference = 0
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop', undefined, [target])).state,
    'retained_execution')
  await boundary.resumeManagedParticipant(boundary.threadId, request)
  assert.equal(boundary.nativeHeld, false)
  assert.equal(boundary.goal?.status, 'active')
  const current = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(current.commands.find(command => command.itemId === target.itemId)?.processId, target.processId)
  assert.equal(boundary.calls.filter(call => call.method === 'thread/start').length, 1)
  boundary.nativeCommands.push({ ...boundary.nativeCommands[0]!, commandSequence: 2, itemId: 'unregistered', processId: '73' })
  assert.equal((await hold()).state, 'retained_execution')
})

async function verifyManagedHelperRefusal(expectedCliVersion: string, nativeExecutableSha256: string,
  refusal: typeof ARGUMENT_LIST_STARTUP_FAILURE) {
  const boundary = new ManagedWireBoundary('family-root', { goalPolicy: {
    ...POLICY, expectedCliVersion, nativeExecutableSha256,
  } })
  await boundary.startManagedParticipant(managedRequest('family-execution'))
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  let activeInference = 1
  let present = true
  const helper = { threadId: 'internal-helper', parentThreadId: boundary.threadId, custodyId: 'helper-original-custody' }
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'recover_helpers') throw new Error('cold recovery cannot run over this retained active helper')
    if (params.action === 'hold') boundary.nativeHeld = true
    if (params.action === 'release') boundary.nativeHeld = false
    const root = params.threadId === boundary.threadId
    return { result: { executionId: 'family-execution', custodyId: root ? boundary.custodyId : helper.custodyId,
      held: boundary.nativeHeld, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
      activeInference: root ? 0 : activeInference, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
      ...(root ? { helpersCoverage: 'current_family_incarnation', helperGeneration: 1,
        helperMembers: present ? [helper] : [], familyAdmittedTools: 0, familyActiveInference: activeInference,
        familyWaitingInference: 0, familyActiveOwnerOperations: 0 } : {}) } }
  })
  boundary.handlers.set('thread/read', async params => ({ result: { thread: { id: params.threadId,
    parentThreadId: params.threadId === boundary.threadId ? null : boundary.threadId,
    cwd: boundary.workspace, ephemeral: false, status: { type: 'idle' } } } }))
  boundary.handlers.set('thread/turns/list', async params => ({ result: { data: params.threadId === boundary.threadId
    ? [] : [{ id: 'helper-original-turn', status: 'completed' }] } }))
  boundary.handlers.set('thread/goal/get', async params => ({ result: { goal: params.threadId === boundary.threadId ? boundary.goal : null } }))
  boundary.handlers.set('thread/managed/commands', async params => ({ result: { executionId: 'family-execution',
    custodyId: params.custodyId, afterCommandSequence: 0, throughCommandSequence: 0, nextAfterCommandSequence: 0, hasMore: false, commands: [] } }))
  const blocked = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(blocked.state, 'retained_execution')
  assert.equal(blocked.participant.internalHelpers?.[0]?.threadId, helper.threadId)
  assert.equal(blocked.participant.internalHelpers?.[0]?.control?.custodyId, helper.custodyId)
  assert.equal(blocked.participant.internalHelpers?.[0]?.internalHelperParentThreadId, boundary.threadId)
  await boundary.resumeManagedParticipant(boundary.threadId, managedRequest('family-execution'))
  assert.equal(boundary.calls.some(call => call.method === 'thread/managed/control' && call.params.action === 'recover_helpers'), false)
  assert.equal((await boundary.readManagedParticipantState(boundary.threadId)).internalHelpers?.[0]?.control?.custodyId, helper.custodyId)
  activeInference = 0
  await boundary.deliver({ method: 'item/completed', params: { threadId: helper.threadId, turnId: 'helper-original-turn',
    item: refusal } })
  const parked = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(parked.state, 'parked')
  assert.equal(parked.participant.commands.length, 0)
  assert.equal(parked.participant.internalHelpers?.[0]?.control?.commandSequence, 0)
  assert.deepEqual(parked.participant.internalHelpers?.[0]?.commands, [{ turnId: 'helper-original-turn',
    itemId: 'refused', processId: null, status: 'failed', exitCode: -1, descendantStatus: 'settled' }])
  present = false
  const missing = await boundary.readManagedParticipantState(boundary.threadId)
  assert.notEqual(missing.freshness, 'fresh')
  assert.ok(missing.readErrors.some(error => /disappeared/.test(error.reason)))
}

test('managed helper family custody prevents a false park and preserves each native member', () =>
  verifyManagedHelperRefusal('0.169.0', BSD_NATIVE_SHA256, ARGUMENT_LIST_STARTUP_FAILURE))

test('a helper’s original NUL startup refusal parks the held family without a process registration', async () => {
  for (const { version, sha256 } of NATIVE_NUL_STARTUP_REFUSAL_PRODUCERS) {
    await verifyManagedHelperRefusal(version, sha256, NUL_STARTUP_FAILURE)
  }
})

test('cold helper restoration completes once and survives a failed original recovery', async () => {
  for (const failFirst of [false, true]) {
    const boundary = new ManagedWireBoundary('cold-helper-root-' + String(failFirst))
    const request = managedRequest('cold-helper-execution')
    Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
    let restorations = 0
    boundary.goal = { threadId: boundary.threadId, objective: request.objective, status: 'paused',
      tokensUsed: 1, timeUsedSeconds: 1, createdAt: 1, updatedAt: 1 }
    boundary.handlers.set('thread/managed/control', async params => {
      assert.equal(params.executionId, request.executionId)
      if (params.action === 'bind') boundary.nativeExecutionId = request.executionId
      if (params.action === 'hold') boundary.nativeHeld = true
      if (params.action === 'release') boundary.nativeHeld = false
      if (params.action === 'recover_helpers') {
        assert.equal(boundary.nativeHeld, true)
        restorations++
        if (failFirst && restorations === 1) throw new Error('original helper restoration interrupted')
      }
      return { result: { executionId: request.executionId, custodyId: boundary.custodyId,
        held: boundary.nativeHeld, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
        activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
        helpersCoverage: 'current_family_incarnation', helperGeneration: 0, helperMembers: [],
        familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } }
    })
    if (failFirst) {
      await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, request), /original helper restoration interrupted/)
      assert.equal(boundary.nativeHeld, true)
      assert.equal(boundary.calls.some(call => call.method === 'thread/managed/control' && call.params.action === 'release'), false)
    }
    const recovered = await boundary.recoverManagedParticipant(boundary.threadId, request)
    assert.equal(recovered.control?.custodyId, boundary.custodyId)
    assert.equal(restorations, failFirst ? 2 : 1)
    await boundary.resumeManagedParticipant(boundary.threadId, request)
    assert.equal(restorations, failFirst ? 2 : 1, 'exact retained Session repeated cold helper restoration')
    assert.equal(boundary.calls.filter(call => call.method === 'thread/resume').length, 1)
  }
})

test('retired native family keeps exact custody through final hold read and physical close without reopening research', async () => {
  let effects = 0
  const tool = { type: 'function' as const, name: 'rh_formal_attempt', description: 'Scoped fixture computation.', inputSchema: { type: 'object' } }
  const boundary = new ManagedWireBoundary('retired-family-root', { dynamicToolHandler: async () => {
    effects++; return { success: true, contentItems: [] }
  } })
  const request = managedRequest('retired-family-execution', { dynamicTools: [tool] })
  await boundary.startManagedParticipant(request)
  const rootTurn = boundary.activeTurnId!
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const helper = { threadId: 'retired-family-helper', parentThreadId: boundary.threadId, custodyId: 'retired-family-helper-custody' }
  let activeInference = 0
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    if (params.action === 'release') boundary.nativeHeld = false
    const root = params.threadId === boundary.threadId
    return { result: { executionId: request.executionId, custodyId: root ? boundary.custodyId : helper.custodyId,
      held: boundary.nativeHeld, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
      activeInference: root ? 0 : activeInference, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
      ...(root ? { helpersCoverage: 'current_family_incarnation', helperGeneration: 1, helperMembers: [helper],
        familyAdmittedTools: 0, familyActiveInference: activeInference, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } : {}) } }
  })
  boundary.handlers.set('thread/read', async params => ({ result: { thread: { id: params.threadId,
    parentThreadId: params.threadId === boundary.threadId ? null : boundary.threadId,
    cwd: boundary.workspace, ephemeral: false, status: { type: 'active' } } } }))
  boundary.handlers.set('thread/turns/list', async params => ({ result: { data: [{
    id: params.threadId === boundary.threadId ? rootTurn : 'retired-family-helper-turn', status: 'inProgress',
  }] } }))
  boundary.handlers.set('thread/goal/get', async params => ({ result: { goal: params.threadId === boundary.threadId ? boundary.goal : null } }))
  boundary.handlers.set('thread/managed/commands', async params => ({ result: { executionId: request.executionId,
    custodyId: params.custodyId, afterCommandSequence: 0, throughCommandSequence: 0, nextAfterCommandSequence: 0, hasMore: false, commands: [] } }))
  await boundary.holdManagedParticipant(boundary.threadId)
  await boundary.deliver({ method: 'turn/started', params: { threadId: helper.threadId,
    turn: { id: 'retired-family-helper-turn', status: 'inProgress' } } })
  assert.equal((await boundary.retireManagedParticipant(boundary.threadId)).state, 'retired')
  assert.equal((await boundary.holdManagedParticipant(boundary.threadId)).custodyId, boundary.custodyId)
  const retired = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(retired.freshness, 'fresh')
  assert.equal(retired.lifecycle, 'retired')
  assert.equal(retired.internalHelpers?.[0]?.control?.custodyId, helper.custodyId)
  await assert.rejects(boundary.releaseManagedParticipant(boundary.threadId), /inactive managed participant/)
  await assert.rejects(boundary.resumeManagedParticipant(boundary.threadId, request), /only a retained parked execution/)
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, { deliveryId: 'retired-input', text: 'Do not resume.' })).state, 'unavailable')
  for (const [threadId, turnId] of [[boundary.threadId, rootTurn], [helper.threadId, 'retired-family-helper-turn']]) {
    await boundary.deliver({ id: 'retired-call-' + threadId, method: 'item/tool/call', params: {
      threadId, turnId, callId: 'retired-call-' + threadId, tool: tool.name, arguments: {},
    } })
    assert.equal(boundary.responses.at(-1)?.result.success, false)
  }
  assert.equal(effects, 0)
  const custody = boundary as unknown as { activeGoals: Map<string, unknown> }
  activeInference = 1
  await assert.rejects(boundary.stop(), /physical close requires fresh held quiescent custody/)
  assert.equal(custody.activeGoals.has(boundary.threadId), true, 'failed physical close discarded retained family custody')
  activeInference = 0
  await boundary.stop()
  assert.equal(custody.activeGoals.has(boundary.threadId), false)
  assert.equal(boundary.calls.some(call => ['thread/archive', 'thread/goal/clear', 'turn/interrupt'].includes(call.method)), false)
})

test('native helper retirement retains closure and rejects reopen before original Host custody acknowledgement', async () => {
  const boundary = new ManagedWireBoundary('retirement-root')
  await boundary.startManagedParticipant(managedRequest('retirement-execution'))
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  let helper = { threadId: 'retirement-helper', parentThreadId: boundary.threadId, custodyId: 'retirement-custody', closed: false }
  const operation = { helperThreadId: helper.threadId, expectedCustodyId: helper.custodyId, operationId: 'retire-original-helper' }
  const receipt = { operationId: operation.operationId, threadId: helper.threadId, parentThreadId: boundary.threadId,
    custodyId: helper.custodyId, finalCommandSequence: 0, closed: true, state: 'closed' }
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    if (params.action === 'retire_helper') { helper = { ...helper, closed: true }; return { result: { helperRetirement: receipt } } }
    if (params.action === 'read_helper_retirement') return { result: helper.closed || params.expectedCustodyId === 'retirement-custody' && helper.custodyId !== 'retirement-custody'
      ? { helperRetirement: receipt } : { executionId: 'retirement-execution', custodyId: boundary.custodyId, helperRetirementUnattempted: true } }
    const root = params.threadId === boundary.threadId
    assert.ok(root || !helper.closed, 'closed helpers must not poll an unloaded native Session')
    return { result: { executionId: 'retirement-execution', custodyId: root ? boundary.custodyId : helper.custodyId,
      held: boundary.nativeHeld, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
      activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
      ...(root ? { helpersCoverage: 'current_family_incarnation', helperGeneration: helper.closed ? 2 : 1,
        helperMembers: [{ ...helper, ...(helper.closed ? { retirementOperationId: operation.operationId, finalCommandSequence: 0 } : {}) }],
        familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } : {}) } }
  })
  boundary.handlers.set('thread/read', async params => ({ result: { thread: { id: params.threadId,
    parentThreadId: params.threadId === boundary.threadId ? null : boundary.threadId,
    cwd: boundary.workspace, ephemeral: false, status: { type: 'idle' } } } }))
  boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [{ id: 'retired-helper-turn', status: 'completed' }] } }))
  boundary.handlers.set('thread/goal/get', async params => ({ result: { goal: params.threadId === boundary.threadId ? boundary.goal : null } }))
  boundary.handlers.set('thread/managed/commands', async params => ({ result: { executionId: 'retirement-execution', custodyId: params.custodyId,
    afterCommandSequence: 0, throughCommandSequence: 0, nextAfterCommandSequence: 0, hasMore: false, commands: [] } }))
  await boundary.holdManagedParticipant(boundary.threadId)
  assert.deepEqual(await boundary.readManagedHelperRetirement(boundary.threadId, operation), { unattempted: true })
  await assert.rejects(boundary.readManagedHelperRetirement(boundary.threadId, { ...operation, expectedCustodyId: 'other-custody' }), /not bound/)
  assert.deepEqual(await boundary.retireManagedHelper(boundary.threadId, operation), receipt)
  assert.equal((await boundary.readManagedParticipantState(helper.threadId)).internalHelperClosed, true)
  helper = { ...helper, custodyId: 'reopened-helper-custody', closed: false }
  assert.notEqual((await boundary.readManagedParticipantState(boundary.threadId)).freshness, 'fresh')
  boundary.restoreClosedManagedCustody(helper.threadId, [{ custodyId: operation.expectedCustodyId, executionId: 'retirement-execution',
    nativeThreadId: helper.threadId, finalCommandSequence: 0, commands: [], closedAt: '2026-11-10T00:00:00.000Z' }])
  const reopened = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(reopened.freshness, 'fresh')
  assert.equal(reopened.internalHelpers?.[0]?.control?.custodyId, 'reopened-helper-custody')
  assert.equal(reopened.internalHelpers?.[0]?.internalHelperClosed, undefined)
  assert.deepEqual(await boundary.readManagedHelperRetirement(boundary.threadId, operation), receipt)
})

test('bounded helpers use one ordinary turn and do not create a continuing Goal', async () => {
  const boundary = new ManagedWireBoundary()
  const identity = await boundary.startManagedParticipant(managedRequest('helper-execution', {
    mode: 'turn',
    initialInput: { deliveryId: 'assignment-launch', text: 'Check this bounded implication.' },
  }))
  assert.equal(identity.mode, 'turn')
  assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set'), false)
  const start = boundary.calls.find((call) => call.method === 'thread/start')!
  assert.equal(record(start.params.config)['features.goals'], false)
  const input = boundary.calls.find((call) => call.method === 'turn/start')!
  assert.equal(input.params.clientUserMessageId, 'assignment-launch')
  assert.deepEqual(input.params.input, [{ type: 'text', text: 'Check this bounded implication.', text_elements: [] }])
  await boundary.completeTurn()
  assert.equal(boundary.calls.filter((call) => call.method === 'turn/start').length, 1)
})

const apeirosRequest = (retainedGoal = false) => managedRequest('continuing-execution', {
  mode: 'turn', continuation: { owner: 'apeiros', ...(retainedGoal ? { retainedGoal: true as const } : {}) },
  initialInput: { deliveryId: 'opening', text: 'Develop the assigned question.' },
  initialContextText: 'Original scientific opening.',
})

const nextInput = { deliveryId: 'continued', text: 'Continue the current work.' }

test('persistent Apeiros applies its standing parallel request on actual start and cold resume only where authorized', async () => {
  const hint = 'features.multi_agent_v2.multi_agent_mode_hint_text'
  let expected: string | undefined
  for (const effort of ['persistent', 'ultra']) for (const allowInternalHelpers of [true, false]) {
    for (const cold of [false, true]) {
      const thread = 'parallel-' + [effort, allowInternalHelpers, cold].join('-')
      const boundary = new ManagedWireBoundary(thread, { goalPolicy: { ...POLICY, reasoningEffort: effort } })
      boundary.compareAndStart = true
      const request = { ...apeirosRequest(), allowInternalHelpers }
      if (cold) {
        boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [{ id: 'prior', status: 'completed' }], nextCursor: null } }))
        await boundary.recoverManagedParticipant(thread, request)
      } else await boundary.startManagedParticipant(request)
      const config = record(boundary.calls.find(c => c.method === (cold ? 'thread/resume' : 'thread/start'))!.params.config)
      assert.equal(config['features.multi_agent_v2.enabled'], allowInternalHelpers)
      assert.equal(config['features.goals'], false)
      assert.equal('agents.max_threads' in config, false)
      if (effort === 'persistent' && allowInternalHelpers) {
        assert.match(String(config[hint]), /proactive parallel work/)
        assert.match(String(config[hint]), /Further delegation requires explicit permission in the current Host instructions for this family at your actual depth/)
        assert.doesNotMatch(String(config[hint]), /Do not spawn or delegate further/)
        assert.equal('agents.max_depth' in config, false)
        expected ??= String(config[hint])
        assert.equal(config[hint], expected)
      } else assert.equal(hint in config, false)
    }
  }
})

async function completedApeirosRoot(threadId: string, options?: CodexAppServerBoundaryOptions) {
  const boundary = new ManagedWireBoundary(threadId, options)
  boundary.compareAndStart = true
  const request = apeirosRequest()
  const { executionId } = await boundary.startManagedParticipant(request)
  const turnId = boundary.activeTurnId!
  await boundary.completeTurn()
  boundary.handlers.set('thread/turns/list', async params => {
    assert.equal(params.itemsView, 'notLoaded')
    return { result: { data: [boundary.activeTurnId ? { id: boundary.activeTurnId, status: 'inProgress' }
      : { id: turnId, status: 'completed', error: null }], nextCursor: null } }
  })
  const afterCompletedTurn = { turnId, custodyId: boundary.custodyId, admit: async () => true }
  return { boundary, request, afterCompletedTurn, executionId, turnId }
}

test('Apeiros starts an ordinary turn and authorizes a single exact successor despite concurrent opportunities', async () => {
  const threadId = 'apeiros-exact'
  const { boundary, afterCompletedTurn, executionId, turnId } = await completedApeirosRoot(threadId)
  const { custodyId } = boundary
  const start = boundary.calls.find(c => c.method === 'thread/start')!
  assert.equal(record(start.params.config)['features.goals'], false)
  assert.equal(boundary.calls.some(c => c.method === 'thread/goal/set'), false)
  assert.equal(boundary.calls.filter(c => c.method === 'turn/start').length, 1)
  let admissions = 0
  const claim = { afterCompletedTurn: { ...afterCompletedTurn, admit: async () => { admissions++; return true } } }
  // Delayed notification and a stale terminal page must not let a second claim
  // pass while the first successful reply is already available.
  boundary.handlers.set('turn/start', async () => ({ result: { turn: { id: 'successor', status: 'inProgress' } } }))
  const [first, duplicate, collision] = await Promise.all([
    boundary.presentParticipantInput(threadId, nextInput, claim),
    boundary.presentParticipantInput(threadId, nextInput, claim),
    boundary.presentParticipantInput(threadId, { ...nextInput, deliveryId: 'racing-owner' }, claim),
  ])
  assert.equal(first.state, 'accepted')
  assert.equal(first.nativeTurnId, 'successor')
  assert.deepEqual(duplicate, first)
  assert.equal(collision.state, 'unavailable')
  assert.equal(admissions, 1)
  const starts = boundary.calls.filter(c => c.method === 'turn/start')
  assert.equal(starts.length, 2)
  assert.deepEqual(starts[0]?.params.managedContinuation, { executionId, custodyId, afterTurnId: null })
  assert.deepEqual(starts[1]?.params, { threadId, clientUserMessageId: nextInput.deliveryId,
    input: [{ type: 'text', text: nextInput.text, text_elements: [] }],
    managedContinuation: { executionId, custodyId, afterTurnId: turnId } })
  assert.equal(boundary.calls.some(c => c.method === 'turn/steer'), false)
})

test('Apeiros starts the next root turn while a helper final is still being captured exactly once', async () => {
  const threadId = 'apeiros-capture'
  const helper = { threadId: 'capture-child', parentThreadId: threadId, custodyId: 'capture-custody' }
  let release!: () => void, entered!: () => void
  const writing = new Promise<void>(resolve => { entered = resolve })
  const pending = new Promise<void>(resolve => { release = resolve })
  let captures = 0, settled = false
  const { boundary, afterCompletedTurn, executionId, turnId } = await completedApeirosRoot(threadId, {
    onNativeMaterialObserved: async observation => {
      captures++
      entered()
      assert.equal(observation.childThreadId, helper.threadId)
      assert.equal(observation.materialKind, 'output')
      await pending
      settled = true
      return { status: 'captured', observationId: observation.observationId,
        captureRef: { materialId: 'capture:helper-final', revision: 1 } }
    },
  })
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  boundary.handlers.set('thread/managed/control', async () => ({ result: {
    executionId, custodyId: boundary.custodyId, held: false, managedContinuation: 'compare_and_start_v1',
    commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
    activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
    helpersCoverage: 'current_family_incarnation', helperGeneration: 1, helperMembers: [helper],
    familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0,
  } }))
  await boundary.deliver({ method: 'thread/started', params: { thread: { id: helper.threadId, parentThreadId: threadId,
    source: { subAgent: { thread_spawn: { parent_thread_id: threadId, agent_role: null } } } } } })
  const final = { method: 'item/completed', params: { threadId: helper.threadId, turnId: 'helper-turn',
    item: { id: 'final', type: 'agentMessage', phase: 'final_answer', text: 'A finite check.' } } }
  const first = boundary.deliver(final)
  await writing
  const duplicate = boundary.deliver(final)
  try {
    const next = await boundary.presentParticipantInput(threadId, nextInput, { afterCompletedTurn })
    assert.equal(next.state, 'accepted')
    assert.notEqual(next.nativeTurnId, turnId)
    assert.equal(settled, false)
  } finally {
    release()
    await Promise.all([first, duplicate])
  }
  assert.equal(settled, true)
  assert.equal(captures, 1)
})

test('Apeiros can continue or receive mail after a refused tool, only on a released exact predecessor', async () => {
  for (const mail of [false, true]) {
    const { boundary, afterCompletedTurn, executionId, turnId } = await completedApeirosRoot('refusal-' + mail)
    const { threadId, custodyId } = boundary
    const options = mail ? {} : { afterCompletedTurn }
    await boundary.holdManagedParticipant(threadId)
    boundary.blockedTools = 2
    assert.equal((await boundary.presentParticipantInput(threadId, nextInput, options)).state, 'unavailable')
    await boundary.releaseManagedParticipant(threadId)
    assert.equal((await boundary.presentParticipantInput(threadId, nextInput, options)).state, 'accepted')
    const starts = boundary.calls.filter(c => c.method === 'turn/start')
    assert.equal(starts.length, 2)
    assert.deepEqual(starts[1]!.params.managedContinuation, { executionId, custodyId, afterTurnId: turnId })
    assert.equal(boundary.calls.some(c => ['turn/steer', 'thread/goal/set'].includes(c.method)), false)
  }
})

test('only a definite opening refusal retains the never-submitted proof for the same empty Apeiros thread', async () => {
  for (const refused of [true, false]) {
    const boundary = new ManagedWireBoundary('opening-' + (refused ? 'refused' : 'unknown'))
    const { threadId, custodyId } = boundary
    boundary.compareAndStart = true
    const request = apeirosRequest()
    const executionId = request.executionId
    boundary.handlers.set('turn/start', async params => {
      assert.deepEqual(params.managedContinuation, { executionId, custodyId, afterTurnId: null })
      if (refused) return boundary.nativeError('turn/start', 'managed continuation was not submitted')
      throw new Error('lost opening reply')
    })
    await assert.rejects(boundary.startManagedParticipant(request), refused ? /not submitted/ : /lost opening reply/)
    const parked = await boundary.readManagedParticipantState(threadId)
    assert.equal(parked.control?.held, true)
    assert.equal(!!parked.unsubmittedInitialTurnSha256, refused)
    assert.deepEqual(parked.uncertainInputs, refused ? [] : ['opening'])
    boundary.handlers.delete('turn/start')
    await boundary.resumeManagedParticipant(threadId, request)
    const starts = boundary.calls.filter(c => c.method === 'turn/start')
    assert.equal(starts.length, refused ? 2 : 1)
    assert.deepEqual(starts.at(-1)?.params.managedContinuation, { executionId, custodyId, afterTurnId: null })
    assert.equal(boundary.calls.filter(c => c.method === 'thread/inject_items').length, 1)
  }
})

test('completion needs an idle released Apeiros root, the exact latest turn, custody and native support', async () => {
  const unsupported = new ManagedWireBoundary('old-binary')
  await assert.rejects(unsupported.startManagedParticipant(apeirosRequest()), /cannot admit Apeiros/)
  assert.ok(unsupported.nativeHeld)
  assert.equal(unsupported.calls.some(c => c.method === 'turn/start' || c.params.action === 'release'), false)
  const bounded = new ManagedWireBoundary('ordinary-review')
  await bounded.startManagedParticipant({ ...apeirosRequest(), continuation: undefined })
  const { boundary, afterCompletedTurn, turnId } = await completedApeirosRoot('apeiros-stale')
  const claim = { ...afterCompletedTurn, admit: async () => assert.fail('stale continuation reached Host admission') }
  await assert.rejects(bounded.presentParticipantInput(bounded.threadId, nextInput, { afterCompletedTurn: claim }), /original bounded root/)
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, nextInput,
    { afterCompletedTurn: claim, afterInterruptedTurn: claim }), /original bounded root/)
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, nextInput,
    { afterCompletedTurn: { ...claim, turnId: null } }), /exact predecessor/)
  const attempt = (override = {}) => boundary.presentParticipantInput(boundary.threadId, nextInput,
    { afterCompletedTurn: { ...claim, ...override } })
  assert.equal((await attempt({ custodyId: 'other' })).state, 'unavailable')
  assert.equal((await attempt({ turnId: 'other' })).state, 'unavailable')
  await boundary.holdManagedParticipant(boundary.threadId)
  assert.equal((await attempt()).state, 'unavailable')
  await boundary.releaseManagedParticipant(boundary.threadId)
  boundary.freshThreadStatus = { type: 'active' }
  assert.equal((await attempt()).state, 'unavailable')
  boundary.freshThreadStatus = null
  boundary.compareAndStart = false
  assert.equal((await attempt()).state, 'unavailable')
  boundary.compareAndStart = true
  for (const latest of [{ id: 'other', status: 'completed' }, { id: turnId, status: 'failed' },
    { id: turnId, status: 'interrupted' }, { id: turnId, status: 'completed', error: { codexErrorInfo: 'other' } }]) {
    boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [latest], nextCursor: null } }))
    assert.equal((await attempt()).state, 'unavailable')
  }
  const contradictory = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(contradictory.freshness, 'partial')
  assert.equal(contradictory.latestTurn, null)
  assert.equal(boundary.calls.filter(c => c.method === 'turn/start').length, 1)
})

test('idle correspondence cannot bypass a failed, interrupted or cooling down predecessor and uses the same native comparison', async () => {
  const threadId = 'idle-mail'
  const { boundary, turnId, executionId } = await completedApeirosRoot(threadId)
  const message = { deliveryId: 'mail', text: 'Relevant correspondence.' }
  const clean = { id: turnId, status: 'completed', error: null }
  const quota = { id: turnId, status: 'failed', error: { codexErrorInfo: 'usageLimitExceeded' } }
  const failure = { id: turnId, status: 'failed', error: { codexErrorInfo: 'serverOverloaded' } }
  const cooling = { turnId, kind: 'overload', httpStatus: null, retryAfterMs: 86_400 }
  for (const [latest, receipt] of [
    [undefined], [{ id: turnId, status: 'interrupted' }], [quota], [failure], [failure, cooling],
    [clean, cooling], [clean, { ...cooling, turnId: 'other' }], [{ ...clean, error: quota.error }],
  ]) {
    boundary.handlers.set('thread/turns/list', async () => ({ result: { data: latest ? [latest] : [], nextCursor: null } }))
    boundary.samplingFailure = receipt
    assert.equal((await boundary.presentParticipantInput(threadId, message)).state, 'unavailable')
  }
  assert.equal(boundary.calls.filter(c => c.method === 'turn/start').length, 1)
  boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [clean], nextCursor: null } }))
  boundary.handlers.set('turn/start', async () => boundary.nativeError('turn/start', 'managed continuation was not submitted'))
  assert.equal((await boundary.presentParticipantInput(threadId, message)).state, 'unavailable')
  boundary.handlers.delete('turn/start')
  const delivered = await boundary.presentParticipantInput(threadId, message)
  assert.equal(delivered.state, 'accepted')
  const starts = boundary.calls.filter(c => c.method === 'turn/start').slice(1)
  assert.equal(starts.length, 2)
  for (const { params } of starts) assert.deepEqual(params.managedContinuation,
    { executionId, custodyId: boundary.custodyId, afterTurnId: turnId })
  const steered = await boundary.presentParticipantInput(threadId, { ...message, deliveryId: 'more' })
  assert.equal(steered.nativeTurnId, delivered.nativeTurnId)
  const steer = boundary.calls.find(c => c.method === 'turn/steer')!
  assert.equal(steer.params.expectedTurnId, delivered.nativeTurnId)
  assert.equal(steer.params.managedContinuation, undefined)
})

test('an ordinary command notice can steer only the exact active root, even when a turn ends during admission', async () => {
  const threadId = 'active-advisory'
  const boundary = new ManagedWireBoundary(threadId)
  boundary.compareAndStart = true
  await boundary.startManagedParticipant(apeirosRequest())
  const turnId = boundary.activeTurnId!
  const { custodyId } = boundary
  const announce = (deliveryId: string, override = {}) => boundary.presentParticipantInput(threadId,
    { deliveryId, text: 'Inspect existing work.' }, { requireActiveTurn: { turnId, custodyId, current: () => true, ...override } })
  assert.equal((await announce('wrong-session', { custodyId: 'other' })).state, 'unavailable')
  assert.equal((await announce('wrong-turn', { turnId: 'other' })).state, 'unavailable')
  assert.equal((await announce('old-assignment', { current: () => false })).state, 'unavailable')
  assert.equal((await announce('advice')).nativeTurnId, turnId)
  assert.equal((await announce('advice')).state, 'accepted')
  await boundary.holdManagedParticipant(threadId)
  assert.equal((await announce('held')).state, 'unavailable')
  await boundary.releaseManagedParticipant(threadId)
  boundary.handlers.set('thread/goal/get', async () => {
    await boundary.completeTurn()
    return { result: { goal: null } }
  })
  assert.equal((await announce('racing')).state, 'unavailable')
  boundary.handlers.delete('thread/goal/get')
  assert.equal((await announce('idle')).state, 'unavailable')
  const starts = boundary.calls.filter(c => ['turn/start', 'turn/steer', 'turn/interrupt', 'thread/managed/input'].includes(c.method))
  assert.deepEqual(starts.map(c => c.params.clientUserMessageId), ['opening', 'advice'])
  assert.equal(starts[1]!.params.expectedTurnId, turnId)
})

test('an expired command notice cannot invalidate a concurrent ordinary continuation', async () => {
  const threadId = 'idle-advisory'
  const { boundary, afterCompletedTurn } = await completedApeirosRoot(threadId)
  let announced: Promise<unknown> | undefined
  const next = await boundary.presentParticipantInput(threadId, nextInput, {
    afterCompletedTurn: { ...afterCompletedTurn, admit: async () => {
      announced = boundary.presentParticipantInput(threadId, { deliveryId: 'expired', text: 'Inspect existing work.' },
        { requireActiveTurn: { turnId: afterCompletedTurn.turnId, custodyId: boundary.custodyId, current: () => true } })
      return true
    } },
  })
  assert.equal(next.state, 'accepted')
  assert.equal(record(await announced).state, 'unavailable')
  assert.equal(boundary.calls.some(c => c.params.clientUserMessageId === 'expired'), false)
})

test('only a positive native read reports running processes, while lost process custody remains intact', async () => {
  const { boundary, turnId, executionId } = await completedApeirosRoot('ordinary-command-census')
  const { threadId, custodyId } = boundary
  boundary.nativeCommands.push({ commandSequence: 1, turnId, itemId: 'shell', processId: '72', cwd: boundary.workspace,
    status: 'running', exitCode: null, descendantStatus: 'unestablished', sourceCommandMatches: null })
  const live = await boundary.readManagedParticipantState(threadId)
  assert.equal(live.freshness, 'fresh')
  assert.deepEqual(live.observedRunningCommands?.map(c => c.processId), ['72'])
  boundary.handlers.set('thread/managed/commandStates/read', async () => ({ result: { executionId, custodyId,
    commands: [{ itemId: 'shell', processId: '72', found: false }] } }))
  const stale = await boundary.readManagedParticipantState(threadId)
  assert.equal(stale.freshness, 'fresh')
  assert.equal(stale.commands[0]?.status, 'inProgress')
  assert.equal(stale.observedRunningCommands, undefined)
  boundary.handlers.set('thread/managed/commandStates/read', async () => ({ result: { executionId, custodyId,
    commands: [{ itemId: 'shell', processId: '73', found: true, turnId, exited: false,
      exitCode: null, descendantStatus: 'unestablished' }] } }))
  const partial = await boundary.readManagedParticipantState(threadId)
  assert.equal(partial.freshness, 'partial')
  assert.equal(partial.readErrors.some(error => error.source === 'commands'), true)
  assert.equal(partial.commands[0]?.processId, '72')
  assert.equal(partial.observedRunningCommands, undefined)
  boundary.handlers.delete('thread/managed/commandStates/read')
  boundary.nativeCommands[0] = { ...boundary.nativeCommands[0]!, status: 'completed', exitCode: 0, descendantStatus: 'settled' }
  const ended = await boundary.readManagedParticipantState(threadId)
  assert.equal(ended.commands[0]?.status, 'completed')
  assert.equal(ended.observedRunningCommands, undefined)
})

test('queued mail, hold, stop and restrictions arriving during durable admission all precede an unsent continuation', async () => {
  for (const edge of ['mail', 'hold', 'park', 'restricted', 'native-start', 'denied']) {
    let allowed = true
    const threadId = 'race-' + edge
    const { boundary, afterCompletedTurn } = await completedApeirosRoot(threadId, { mayReleaseManagedParticipant: () => allowed })
    let action: Promise<unknown> | undefined
    const result = await boundary.presentParticipantInput(threadId, nextInput, {
      afterCompletedTurn: { ...afterCompletedTurn, admit: async () => {
        if (edge === 'mail') action = boundary.presentParticipantInput(threadId, { deliveryId: 'mail', text: 'New information.' })
        if (edge === 'hold') action = boundary.holdManagedParticipant(threadId)
        if (edge === 'park') action = boundary.parkManagedParticipant(threadId, 'operator_stop')
        if (edge === 'restricted') allowed = false
        if (edge === 'native-start') await boundary.deliver({ method: 'turn/started', params: { threadId, turn: { id: 'mail-turn' } } })
        return edge !== 'denied'
      } },
    })
    await action
    assert.equal(result.state, 'unavailable', edge)
    assert.equal(result.notSubmitted, edge === 'denied' ? undefined : true, edge)
    const inputs = boundary.calls.filter(c => c.method === 'turn/start' || c.method === 'turn/steer')
    assert.deepEqual(inputs.map(c => c.params.clientUserMessageId), edge === 'mail' ? ['opening', 'mail'] : ['opening'], edge)
    if (edge === 'mail') {
      assert.equal((await boundary.presentParticipantInput(threadId, nextInput, { afterCompletedTurn })).state, 'unavailable')
      assert.equal(boundary.calls.some(c => c.method === 'turn/steer'), false)
    }
  }
})

test('continuation distinguishes exact native non-submission from lost or ambiguous replies and reconciles the original text', async () => {
  for (const response of ['superseded', 'held', 'lookalike', 'wrong-code', 'lost', 'same-id']) {
    const threadId = 'reply-' + response
    const { boundary, afterCompletedTurn } = await completedApeirosRoot(threadId)
    const claim = { afterCompletedTurn }
    const refusal = 'managed continuation was not submitted'
    boundary.handlers.set('turn/start', async params => {
      if (response === 'superseded') return boundary.nativeError('turn/start', refusal)
      if (response === 'held') return boundary.nativeError('turn/start', 'managed participant admission is held')
      if (response === 'lookalike') return boundary.nativeError('turn/start', refusal + ' (unconfirmed)')
      if (response === 'wrong-code') return boundary.nativeError('turn/start', refusal, -32603)
      if (response === 'same-id') return { result: { turn: { id: afterCompletedTurn.turnId } } }
      boundary.items.push({ turnId: 'successor', item: { type: 'userMessage', id: 'stored', clientId: params.clientUserMessageId, content: params.input } })
      throw new Error('synthetic private provider detail')
    })
    const outcome = await boundary.presentParticipantInput(threadId, nextInput, claim)
    const notSubmitted = response === 'superseded' || response === 'held'
    assert.equal(outcome.state, notSubmitted ? 'unavailable' : 'uncertain', response)
    assert.equal(outcome.notSubmitted, notSubmitted ? true : undefined)
    assert.doesNotMatch(outcome.reason!, /private provider/)
    if (!notSubmitted) {
      assert.deepEqual(await boundary.presentParticipantInput(threadId, nextInput, claim), outcome)
      assert.equal((await boundary.presentParticipantInput(threadId, { ...nextInput, deliveryId: 'other' }, claim)).state, 'unavailable')
    }
    const reconciled = await boundary.reconcileParticipantInput(threadId, nextInput.deliveryId, null, undefined, nextInput)
    assert.equal(reconciled.result.state, response === 'lost' ? 'accepted' : outcome.state)
    if (notSubmitted) {
      boundary.handlers.delete('turn/start')
      const changed = { ...nextInput, text: 'Use the current revised direction.' }
      assert.equal((await boundary.presentParticipantInput(threadId, changed, claim)).state, 'accepted')
      await assert.rejects(boundary.presentParticipantInput(threadId, nextInput, claim), /changed its text/)
    }
    if (response === 'lost') {
      assert.equal(reconciled.result.nativeTurnId, 'successor')
      assert.equal(reconciled.result.nativeInputId, 'stored')
      const cold = new ManagedWireBoundary(threadId)
      cold.compareAndStart = true
      await cold.recoverManagedParticipant(threadId, apeirosRequest())
      cold.items.push(...structuredClone(boundary.items))
      const page = await cold.reconcileParticipantInput(threadId, nextInput.deliveryId, null, undefined, nextInput)
      assert.deepEqual(page.result, reconciled.result)
      assert.equal(cold.calls.find(c => c.method === 'thread/items/list')?.params.sortDirection, 'desc')
      const wrong = { ...nextInput, deliveryId: 'other' }
      cold.items.push({ turnId: 'original', item: { type: 'userMessage', id: 'old', clientId: wrong.deliveryId, content: [{ type: 'text', text: 'Other.' }] } })
      assert.equal((await cold.reconcileParticipantInput(threadId, wrong.deliveryId)).result.state, 'accepted')
      cold.pages.set('empty', { data: [], nextCursor: null, backwardsCursor: null })
      assert.equal((await cold.reconcileParticipantInput(threadId, wrong.deliveryId, 'empty', undefined, wrong)).result.state, 'uncertain')
      await assert.rejects(cold.reconcileParticipantInput(threadId, wrong.deliveryId, null, undefined, wrong), /content differs/)
      assert.equal(cold.calls.some(c => c.method === 'turn/start'), false)
    }
    assert.equal(boundary.calls.filter(c => c.method === 'turn/start').length, notSubmitted ? 3 : 2)
  }
})

function legacyGoal(threadId: string, status: ThreadGoal['status'] = 'paused'): ThreadGoal {
  return { threadId, objective: apeirosRequest(true).objective, status, tokensUsed: 23,
    timeUsedSeconds: 17, tokenBudget: 100, createdAt: 1, updatedAt: 2 }
}

test('conversion preserves an inert Goal and native history through held recovery, release, continuation and stop', async () => {
  for (const status of ['paused', 'usageLimited'] as const) {
    const threadId = 'legacy-' + status
    const request = apeirosRequest(true)
    const boundary = new ManagedWireBoundary(threadId)
    boundary.compareAndStart = true
    boundary.goal = legacyGoal(threadId, status)
    const original = structuredClone(boundary.goal)
    const { custodyId } = boundary
    const turnId = status === 'paused' ? 'prior' : null
    boundary.handlers.set('thread/turns/list', async () => ({ result: { data: turnId ? [{ id: turnId, status: 'completed' }] : [], nextCursor: null } }))
    await boundary.listRetainedParticipantItems(threadId, request)
    const held = await boundary.recoverManagedParticipant(threadId, request)
    assert.equal(held.control?.held, true)
    assert.deepEqual(held.goal, original)
    await boundary.resumeManagedParticipant(threadId, request)
    assert.equal(boundary.nativeHeld, false)
    assert.equal(boundary.calls.some(c => c.method === 'turn/start' || c.method === 'thread/inject_items'), false)
    const resume = boundary.calls.find(c => c.method === 'thread/resume')!
    assert.equal(record(resume.params.config)['features.goals'], false)
    if (turnId === null) {
      boundary.blockedTools = 1
      const dirty = await boundary.presentParticipantInput(threadId, nextInput, {
        afterCompletedTurn: { turnId, custodyId, admit: async () => assert.fail('dirty first turn reached admission') },
      })
      assert.equal(dirty.state, 'unavailable')
      boundary.blockedTools = 0
    }
    const continued = await boundary.presentParticipantInput(threadId, nextInput, {
      afterCompletedTurn: { turnId, custodyId, admit: async () => true },
    })
    assert.equal(continued.state, 'accepted')
    assert.deepEqual(boundary.calls.find(c => c.method === 'turn/start')?.params.managedContinuation,
      { executionId: request.executionId, custodyId, afterTurnId: turnId })
    await boundary.deliver({ method: 'thread/goal/updated', params: { threadId, goal: original } })
    const stop = await boundary.suspendManagedParticipant(threadId, status === 'paused' ? 'usage_limited' : 'operator_stop')
    assert.deepEqual(stop.goal, original)
    await boundary.stopBoundedGoalEpoch(threadId, 'operator_stop')
    await assert.rejects(boundary.clearThreadGoal(threadId), /cannot clear/)
    assert.deepEqual(boundary.goal, original)
    assert.equal(boundary.calls.filter(c => c.method === 'thread/resume').length, 1)
    assert.equal(boundary.calls.some(c => ['thread/goal/set', 'thread/goal/clear', 'thread/archive', 'thread/start'].includes(c.method)), false)
  }
})

test('Apeiros cannot silently adopt, create, change or reactivate a native Goal', async () => {
  for (const status of ['active', 'blocked', 'complete', 'absent', 'unknown', 'wrong-thread', 'changed', 'unselected'] as const) {
    const threadId = 'bad-legacy-' + status
    const boundary = new ManagedWireBoundary(threadId)
    const request = apeirosRequest(status !== 'unselected')
    boundary.goal = status === 'absent' ? null : legacyGoal(threadId,
      status === 'active' || status === 'blocked' || status === 'complete' ? status : 'paused')
    if (status === 'changed') boundary.goal = { ...boundary.goal!, objective: 'Other purpose.' }
    if (status === 'wrong-thread') boundary.goal = { ...boundary.goal!, threadId: 'other' }
    if (status === 'unknown') boundary.handlers.set('thread/goal/get', async () => ({ result: {} }))
    await assert.rejects(boundary.recoverManagedParticipant(threadId, request), ManagedParticipantRecoveryPreflightError)
    assert.ok(boundary.calls.every(c => ['thread/read', 'thread/goal/get'].includes(c.method)))
  }
  const first = new ManagedWireBoundary()
  await assert.rejects(first.startManagedParticipant(apeirosRequest(true)), /original thread/)
  await assert.rejects(first.startManagedParticipant({ ...apeirosRequest(), mode: 'goal' }), /Apeiros turn root/)
  assert.equal(first.calls.length, 0)
  const { boundary, request } = await completedApeirosRoot('new-root')
  await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  await assert.rejects(boundary.resumeManagedParticipant(boundary.threadId, { ...request, continuation: undefined }), /original binding/)
  boundary.goal = legacyGoal(boundary.threadId)
  await assert.rejects(boundary.resumeManagedParticipant(boundary.threadId, request), /Goal identity changed/)
  const current = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(current.freshness, 'partial')
  assert.equal(current.readErrors[0]?.source, 'goal')
  assert.equal(boundary.nativeHeld, true)
})

test('cold Apeiros recovery rechecks exact interruption, quota and output-limit causes before claiming each turn', async () => {
  const message = 'Incomplete response returned, reason: max_output_tokens'
  for (const cause of ['interrupted', 'quota', 'incomplete', 'untyped', 'lookalike']) {
    const threadId = 'recovery-' + cause
    const boundary = new ManagedWireBoundary(threadId)
    boundary.compareAndStart = true
    const request = apeirosRequest()
    const turnId = 'original-turn'
    const error = cause === 'quota' ? { codexErrorInfo: 'usageLimitExceeded' }
      : cause === 'untyped' ? { message } : { codexErrorInfo: 'other', message: cause === 'lookalike' ? 'prefix ' + message : message }
    const latest = cause === 'interrupted' ? { id: turnId, status: 'interrupted', error: null } : { id: turnId, status: 'failed', error }
    boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [latest], nextCursor: null } }))
    const actual = await boundary.recoverManagedParticipant(threadId, request)
    assert.equal(!!actual.latestTurn?.quotaFailure, cause === 'quota')
    assert.equal(!!actual.latestTurn?.incompleteOutputFailure, cause === 'incomplete')
    await boundary.resumeManagedParticipant(threadId, request)
    let admitted = 0
    const claim = { turnId, custodyId: boundary.custodyId, admit: async () => { admitted++; return true } }
    const result = await boundary.presentParticipantInput(threadId, nextInput, {
      afterInterruptedTurn: { ...claim, ...(cause === 'interrupted' ? {} : cause === 'quota'
        ? { quotaFailure: true as const } : { incompleteOutputFailure: true as const }) },
    })
    const valid = cause !== 'untyped' && cause !== 'lookalike'
    assert.equal(result.state, valid ? 'accepted' : 'unavailable', cause)
    assert.equal(admitted, valid ? 1 : 0)
    const starts = boundary.calls.filter(c => c.method === 'turn/start')
    assert.equal(starts.length, admitted)
    if (valid) assert.deepEqual(starts[0]!.params.managedContinuation,
      { executionId: request.executionId, custodyId: boundary.custodyId, afterTurnId: turnId })
  }
})

test('sampling recovery requires a matching typed failed turn, trusted native classification and elapsed advice', async () => {
  const gateway = { kind: 'gateway', httpStatus: 502, retryAfterMs: null }
  const overload = { kind: 'overload', httpStatus: null, retryAfterMs: 0 }
  const rateLimited = { kind: 'rateLimited', httpStatus: 429, retryAfterMs: 0 }
  const attempts = (httpStatusCode: number) => ({ responseTooManyFailedAttempts: { httpStatusCode } })
  const cases: [string, object | undefined, unknown, boolean][] = [
    ['gateway', gateway, attempts(502), true],
    ['network', gateway, 'other', true],
    ['overload', overload, 'serverOverloaded', true],
    ['rate', rateLimited, attempts(429), true],
    ['early', { ...rateLimited, retryAfterMs: 1 }, attempts(429), false],
    ['missing', undefined, attempts(429), false],
    ['older', { ...rateLimited, turnId: 'old' }, attempts(429), false],
    ['different', gateway, attempts(503), false],
    ['quota', gateway, 'usageLimitExceeded', false],
    ['ambiguous', { ...rateLimited, retryAfterMs: null }, attempts(429), false],
    ['malformed', { ...overload, retryAfterMs: -1 }, 'serverOverloaded', false],
    ['untrusted', { ...gateway, httpStatus: 401 }, attempts(401), false],
  ]
  for (const [name, receipt, codexErrorInfo, accept] of cases) {
    const threadId = 'sampling-' + name
    const { boundary, turnId, afterCompletedTurn } = await completedApeirosRoot(threadId)
    const latest = { id: turnId, status: 'failed', error: { codexErrorInfo, message: 'synthetic provider detail' } }
    boundary.freshThreadStatus = { type: 'systemError' }
    boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [latest], nextCursor: null } }))
    boundary.samplingFailure = receipt && { turnId, ...receipt }
    const actual = await boundary.readManagedParticipantState(threadId)
    assert.doesNotMatch(JSON.stringify(actual), /synthetic provider detail/)
    if (accept || name === 'early') {
      assert.equal(actual.freshness, 'fresh', name)
      assert.deepEqual(actual.control?.samplingFailure, boundary.samplingFailure, name)
    } else if (name !== 'missing') {
      assert.equal(actual.freshness, 'partial', name)
      assert.equal(actual.control?.samplingFailure, undefined, name)
    }
    let claims = 0
    const attempt = boundary.presentParticipantInput(threadId, nextInput, {
      afterInterruptedTurn: { ...afterCompletedTurn, samplingFailure: true, admit: async () => { claims++; return true } },
    })
    if (!actual.control) await assert.rejects(attempt, /sampling failure/)
    else assert.equal((await attempt).state, accept ? 'accepted' : 'unavailable', name)
    assert.equal(claims, accept ? 1 : 0, name)
    assert.equal(boundary.calls.filter(c => c.method === 'turn/start').length, accept ? 2 : 1, name)
  }
})

test('transferred sampling authority requires actual closed native custody and rejects conflicting failure evidence', async () => {
  const threadId = 'cold-sampling'
  const boundary = new ManagedWireBoundary(threadId)
  boundary.compareAndStart = true
  const request = apeirosRequest()
  const turnId = 'previous-failure'
  let codexErrorInfo = 'serverOverloaded'
  boundary.handlers.set('thread/turns/list', async () => ({ result: {
    data: [{ id: turnId, status: 'failed', error: { codexErrorInfo } }], nextCursor: null,
  } }))
  await boundary.recoverManagedParticipant(threadId, request)
  const proof = { executionId: request.executionId, nativeThreadId: threadId, custodyId: 'closed',
    finalCommandSequence: 0, commands: [], closedAt: new Date().toISOString() }
  boundary.restoreClosedManagedCustody(threadId, [proof], proof.custodyId)
  await boundary.resumeManagedParticipant(threadId, request)
  const attempt = (priorSamplingCustodyId: string) => boundary.presentParticipantInput(threadId, nextInput, {
    afterInterruptedTurn: { turnId, custodyId: boundary.custodyId, samplingFailure: true, priorSamplingCustodyId,
      priorSamplingFailure: { kind: 'overload', httpStatus: null }, admit: async () => true },
  })
  assert.equal((await attempt('unproven')).state, 'unavailable')
  await assert.rejects(boundary.presentParticipantInput(threadId, nextInput, {
    afterInterruptedTurn: { turnId, custodyId: boundary.custodyId, samplingFailure: true, priorSamplingCustodyId: 'closed', admit: async () => true },
  }), /exact predecessor/)
  codexErrorInfo = 'other'
  assert.equal((await attempt('closed')).state, 'unavailable')
  codexErrorInfo = 'usageLimitExceeded'
  assert.equal((await attempt('closed')).state, 'unavailable')
  codexErrorInfo = 'serverOverloaded'
  assert.equal((await attempt('closed')).state, 'accepted')
  assert.equal(boundary.calls.some(c => c.method === 'thread/inject_items' || c.method === 'thread/goal/set'), false)
  assert.equal(boundary.calls.filter(c => c.method === 'turn/start').length, 1)
})

test('managed identity is durably bound before activation, and an unbound helper is never started', async () => {
  let boundary!: ManagedWireBoundary
  boundary = new ManagedWireBoundary('identity-root', {
    onManagedParticipantIdentityMaterialized: async (identity) => {
      assert.equal(identity.executionId, 'execution-a')
      assert.equal(identity.threadId, boundary.threadId)
      assert.equal(identity.workspaceRoot, boundary.workspace)
      assert.equal(boundary.calls.some((call) => call.method === 'turn/start' || call.method === 'thread/goal/set'), false)
    },
  })
  await boundary.startManagedParticipant(managedRequest())
  const missingInput = new ManagedWireBoundary('missing-input')
  await assert.rejects(missingInput.startManagedParticipant(managedRequest('helper-missing-input', { mode: 'turn' })))
  assert.equal(missingInput.calls.length, 0)
  const missingBinding = new ManagedWireBoundary('missing-binding', {
    onManagedParticipantIdentityMaterialized: undefined,
    onGoalEpochIdentityMaterialized: undefined,
  })
  await assert.rejects(missingBinding.startManagedParticipant(managedRequest('unbound-execution')))
  assert.equal(missingBinding.calls.length, 0)
})

test('resumption preserves the same managed execution and the pinned model and permissions', async () => {
  const boundary = new ManagedWireBoundary()
  const request = managedRequest()
  const identity = await boundary.startManagedParticipant(request)
  await boundary.suspendManagedParticipant(identity.threadId, 'operator_stop')
  assert.equal(boundary.goal?.status, 'paused')
  const resumed = await boundary.resumeManagedParticipant(identity.threadId, request)
  assert.deepEqual(resumed, identity)
  const call = boundary.calls.find((entry) => entry.method === 'thread/resume')!
  assert.equal(call.params.threadId, identity.threadId)
  assert.equal(call.params.model, MODEL)
  assert.equal(call.params.modelProvider, 'openai')
  assert.equal(call.params.permissions, POLICY.permissionProfileId)
  assert.equal(call.params.excludeTurns, true)
  assert.equal(record(call.params.config)['features.multi_agent'], true)
  assert.equal(boundary.goal?.status, 'active')
  assert.equal((await boundary.readManagedParticipantState(identity.threadId)).commandCoverage, 'connection_lifetime')
})

test('recovery pauses a persisted active Goal before thread resume and binds identity before reactivation', async () => {
  const contextText = 'Resume with the accepted mathematical position and its unresolved assumptions.'
  const request = managedRequest('persisted-execution', { initialContextText: contextText })
  let callbackAt = -1
  let boundary!: ManagedWireBoundary
  boundary = new ManagedWireBoundary('persisted-native-root', {
    onManagedParticipantIdentityMaterialized: async (identity) => {
      callbackAt = boundary.calls.length
      assert.equal(identity.activation, 'resume')
      assert.equal(identity.executionId, request.executionId)
      assert.equal(identity.threadId, boundary.threadId)
      assert.equal(boundary.goal?.status, 'paused')
      assert.equal(boundary.calls.some((call) => call.method === 'thread/resume'), true)
      assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set' && call.params.status === 'active'), false)
    },
  })
  boundary.handlers.set('thread/inject_items', async params => {
    assert.ok(callbackAt >= 0)
    assert.equal(boundary.nativeHeld, true)
    assert.equal(boundary.goal?.status, 'paused')
    assert.deepEqual(params.managedContext, { executionId: request.executionId, custodyId: boundary.custodyId })
    assert.deepEqual(params.items, [{ type: 'message', role: 'assistant', content: [{ type: 'output_text', text: contextText }] }])
    assert.equal(boundary.calls.some(call => call.method === 'turn/start' ||
      (call.method === 'thread/managed/control' && call.params.action === 'release') ||
      (call.method === 'thread/goal/set' && call.params.status === 'active')), false)
    return { result: {} }
  })
  // Surviving native state after a Host loss; this boundary has no local runtime.
  boundary.goal = {
    threadId: boundary.threadId, objective: request.objective, status: 'active',
    tokensUsed: 78, timeUsedSeconds: 12, createdAt: 1, updatedAt: 2,
  }
  const resumed = await boundary.resumeManagedParticipant(boundary.threadId, request)
  assert.deepEqual(resumed, { threadId: boundary.threadId, executionId: request.executionId, mode: 'goal' })
  const pauseAt = boundary.calls.findIndex((call) => call.method === 'thread/goal/set' && call.params.status === 'paused')
  const resumeAt = boundary.calls.findIndex((call) => call.method === 'thread/resume')
  const activateAt = boundary.calls.findIndex((call) => call.method === 'thread/goal/set' && call.params.status === 'active')
  assert.ok(pauseAt >= 0 && pauseAt < resumeAt)
  const appendAt = boundary.calls.findIndex(call => call.method === 'thread/inject_items')
  const releaseAt = boundary.calls.findIndex(call => call.method === 'thread/managed/control' && call.params.action === 'release')
  assert.ok(callbackAt > resumeAt && appendAt >= callbackAt && appendAt < releaseAt && releaseAt < activateAt)
  const append = boundary.calls[appendAt]!
  assert.deepEqual(Buffer.from((append.params.items as any[])[0].content[0].text, 'utf8'), Buffer.from(contextText, 'utf8'))
  assert.equal(boundary.goal?.status, 'active')
  assert.equal(boundary.calls.some((call) => call.method === 'thread/start'), false)
  assert.equal((await boundary.readManagedParticipantState(boundary.threadId)).commandCoverage, 'recovered_partial')
  await boundary.listManagedParticipantItems(boundary.threadId, { sortDirection: 'asc' })
  assert.equal((await boundary.readManagedParticipantState(boundary.threadId)).commandCoverage, 'recovered_partial')
})

test('cold recovery of a blocked Goal after a message preserves accepted input and waits for original execution release', async t => {
  for (const ended of [true, false]) await t.test(ended ? 'message ended' : 'message still open at park', async () => {
    const threadId = 'blocked-root'
    const request = managedRequest('continuing-worker', { initialContextText: 'Original scientific opening.' })
    const original = new ManagedWireBoundary(threadId)
    const identity = await original.startManagedParticipant(request)
    const failed = original.activeTurnId
    assert.ok(failed && original.goal)
    original.goal = { ...original.goal, status: 'blocked' }
    await original.deliver({ method: 'thread/goal/updated', params: { threadId, turnId: failed, goal: original.goal } })
    await original.deliver({ method: 'turn/completed', params: { threadId, turn: { id: failed, status: 'failed',
      error: { message: 'Too Many Requests', codexErrorInfo: { responseTooManyFailedAttempts: { httpStatusCode: 429 } } } } } })
    const message = { deliveryId: 'operator-message', text: 'Report the status of the original investigation.' }
    const accepted = await original.presentParticipantInput(threadId, message)
    assert.equal(accepted.state, 'accepted')
    assert.ok(accepted.nativeTurnId && accepted.nativeTurnId !== failed)
    if (ended) await original.completeTurn()
    assert.equal((await original.readManagedParticipantState(threadId)).goal?.status, 'blocked')
    const parked = await original.parkManagedParticipant(threadId, 'operator_stop')
    assert.equal(parked.state, 'parked')
    assert.equal(parked.participant.control?.held, true)
    assert.equal(parked.participant.activeTurnId, ended ? null : accepted.nativeTurnId)
    assert.equal(parked.participant.goal?.status, 'paused')

    // Cross the Session boundary with only the retained Goal, input history and closed custody.
    const proof = { executionId: identity.executionId, nativeThreadId: threadId, custodyId: original.custodyId,
      finalCommandSequence: 0, commands: [], closedAt: new Date().toISOString() }
    let approved = false
    const cold: ManagedWireBoundary = new class extends ManagedWireBoundary {
      override get custodyId(): string { return 'successor-custody' }
    }(threadId, {
      onManagedParticipantIdentityMaterialized: async binding => {
        assert.equal(binding.executionId, identity.executionId)
        assert.equal(binding.threadId, threadId)
        assert.equal(binding.objective, request.objective)
        assert.equal(binding.custodyId, cold.custodyId)
        if (binding.activation === 'recover') cold.restoreClosedManagedCustody(threadId, [proof], original.custodyId)
      },
      onManagedParticipantBeforeRelease: async binding => {
        assert.deepEqual(binding, { ...identity, custodyId: cold.custodyId })
        assert.equal(cold.nativeHeld, true)
        assert.equal(cold.goal?.status, 'paused')
        assert.equal(cold.activeTurnId, null)
        approved = true
      },
      mayReleaseManagedParticipant: () => approved,
    })
    cold.goal = structuredClone(parked.participant.goal)
    cold.items.push(...structuredClone(original.items))
    cold.nextTurnNumber = original.nextTurnNumber
    const held = await cold.recoverManagedParticipant(threadId, request)
    assert.equal(held.control?.held, true)
    assert.equal(held.activeTurnId, null)
    assert.equal(held.goal?.status, 'paused')
    assert.equal(approved, false)
    const restored = await cold.reconcileParticipantInput(threadId, message.deliveryId)
    assert.equal(restored.result.state, 'accepted')
    assert.equal(restored.result.nativeTurnId, accepted.nativeTurnId)
    assert.deepEqual(await cold.resumeManagedParticipant(threadId, request), identity)
    const running = await cold.readManagedParticipantState(threadId)
    assert.equal(running.control?.held, false)
    assert.equal(running.goal?.objective, request.objective)
    assert.equal(running.goal?.status, 'active')
    assert.ok(running.activeTurnId && running.activeTurnId !== accepted.nativeTurnId && running.activeTurnId !== failed)
    assert.deepEqual(cold.calls.filter(call => call.method === 'thread/resume').map(call => call.params.threadId), [threadId])
    assert.deepEqual(cold.calls.filter(call => call.method === 'thread/goal/set').map(call => call.params),
      [{ threadId, status: 'active' }])
    assert.equal(cold.calls.some(call => ['thread/start', 'thread/inject_items', 'turn/start', 'turn/steer'].includes(call.method)), false)
  })
})

test('managed resume and recovery do not mutate a different original execution workspace', async () => {
  for (const action of ['resume', 'recover'] as const) {
    const boundary = new ManagedWireBoundary('wrong-workspace-' + action)
    const request = managedRequest('wrong-workspace-execution')
    boundary.goal = {
      threadId: boundary.threadId, objective: request.objective, status: 'active',
      tokensUsed: 10, timeUsedSeconds: 20, createdAt: 1, updatedAt: 2,
    }
    boundary.handlers.set('thread/read', async () => ({ result: { thread: {
      id: boundary.threadId, parentThreadId: null, ephemeral: false,
      cwd: path.resolve('..', 'different-execution-workspace'),
    } } }))
    await assert.rejects(action === 'resume'
      ? boundary.resumeManagedParticipant(boundary.threadId, request)
      : boundary.recoverManagedParticipant(boundary.threadId, request))
    assert.equal(boundary.goal.status, 'active')
    assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set' || call.method === 'thread/resume'), false)
  }
})

test('a retained native execution cannot be relabeled as another execution before resume', async () => {
  const boundary = new ManagedWireBoundary()
  const request = managedRequest('original-execution')
  await boundary.startManagedParticipant(request)
  await boundary.suspendManagedParticipant(boundary.threadId, 'operator_stop')
  const before = boundary.calls.length
  await assert.rejects(boundary.resumeManagedParticipant(boundary.threadId, { ...request, executionId: 'different-execution' }))
  assert.equal(boundary.calls.slice(before).some((call) => call.method === 'thread/goal/set' || call.method === 'thread/resume'), false)
  assert.equal(boundary.goal?.status, 'paused')
})

test('bounded turn resumption never replays its assignment and accepts only a separately attributed continuation', async () => {
  const boundary = new ManagedWireBoundary()
  const request = managedRequest('bounded-execution', {
    mode: 'turn', initialInput: { deliveryId: 'original-bounded-input', text: 'Inspect this bounded case.' },
  })
  const identity = await boundary.startManagedParticipant(request)
  await boundary.suspendManagedParticipant(identity.threadId, 'operator_stop')
  const resumed = await boundary.resumeManagedParticipant(identity.threadId, request)
  assert.deepEqual(resumed, identity)
  assert.equal(boundary.calls.some((entry) => entry.method === 'thread/goal/set'), false)
  const resume = boundary.calls.find((entry) => entry.method === 'thread/resume')!
  assert.equal(record(resume.params.config)['features.goals'], false)
  assert.equal(boundary.calls.filter((entry) => entry.method === 'turn/start').length, 1)
  await boundary.presentParticipantInput(identity.threadId, {
    deliveryId: 'resumed-bounded-input', text: 'Continue from the actual saved result.',
  })
  const starts = boundary.calls.filter((entry) => entry.method === 'turn/start')
  assert.deepEqual(starts.map((entry) => entry.params.clientUserMessageId), ['original-bounded-input', 'resumed-bounded-input'])
})

test('fresh boundary resume of a completed bounded root does not duplicate its initial assignment', async () => {
  const boundary = new ManagedWireBoundary('recovered-helper')
  const request = managedRequest('recovered-helper-execution', {
    mode: 'turn', initialInput: { deliveryId: 'original-accepted-input', text: 'Check the preserved case.' },
  })
  boundary.handlers.set('thread/turns/list', async () => ({ result: {
    data: [{ id: 'original-completed-turn', status: 'completed', items: [] }], nextCursor: null,
  } }))
  await boundary.resumeManagedParticipant(boundary.threadId, request)
  assert.equal(boundary.calls.some((entry) => entry.method === 'turn/start'), false)
  const state = await boundary.readManagedParticipantState(boundary.threadId)
  assert.deepEqual(state.latestTurn, { id: 'original-completed-turn', status: 'completed' })
})

test('bounded quota continuation rechecks the exact failed turn and native cause before admitting input', async () => {
  type Prior = { id: string; status: string; error?: { codexErrorInfo?: unknown; message?: string } | null }
  const failure: Prior = { id: 'prior', status: 'failed', error: { codexErrorInfo: 'usageLimitExceeded', message: 'private provider detail' } }
  const interrupted: Prior = { id: 'prior', status: 'interrupted' }
  const cases: { name: string; actual: Prior; quota: boolean; allow: boolean }[] = [
    { name: 'exact-quota', actual: failure, quota: true, allow: true },
    { name: 'different-turn', actual: { ...failure, id: 'intervening' }, quota: true, allow: false },
    { name: 'retryable-server-error', actual: { ...failure, error: { codexErrorInfo: 'internalServerError' } }, quota: true, allow: false },
    { name: 'unclassified-error', actual: { ...failure, error: { message: 'usageLimitExceeded' } }, quota: true, allow: false },
    { name: 'missing-error', actual: { ...failure, error: null }, quota: true, allow: false },
    { name: 'completed', actual: { ...failure, status: 'completed' }, quota: true, allow: false },
    { name: 'wrong-continuation', actual: interrupted, quota: true, allow: false },
    { name: 'no-quota-proof', actual: failure, quota: false, allow: false },
    { name: 'ordinary-interruption', actual: interrupted, quota: false, allow: true },
  ]
  for (const { name, actual, quota, allow } of cases) {
    const boundary = new ManagedWireBoundary(name)
    const request = managedRequest(name, { mode: 'turn',
      initialInput: { deliveryId: 'original', text: 'Check the original assignment.' } })
    let latest = quota ? failure : interrupted
    boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [latest], nextCursor: null } }))
    await boundary.resumeManagedParticipant(boundary.threadId, request)
    const initial = await boundary.readManagedParticipantState(boundary.threadId)
    assert.deepEqual(initial.latestTurn, { id: latest.id, status: latest.status, ...(quota ? { quotaFailure: true } : {}) }, name)
    latest = actual
    let admissions = 0
    const input = { deliveryId: 'continue-' + name, text: 'Continue the same assignment.' }
    const options = { afterInterruptedTurn: { turnId: 'prior', custodyId: boundary.custodyId,
      ...(quota ? { quotaFailure: true as const } : {}), admit: async () => { admissions++; return true } } }
    const result = await boundary.presentParticipantInput(boundary.threadId, input, options)
    assert.equal(result.state, allow ? 'accepted' : 'unavailable', name)
    assert.equal(admissions, allow ? 1 : 0, name)
    if (allow) assert.deepEqual(await boundary.presentParticipantInput(boundary.threadId, input, options), result, name)
    else {
      const updated = await boundary.readManagedParticipantState(boundary.threadId)
      assert.deepEqual(updated.latestTurn, { id: actual.id, status: actual.status,
        ...(actual.status === 'failed' && actual.error?.codexErrorInfo === 'usageLimitExceeded' ? { quotaFailure: true } : {}) }, name)
    }
    assert.deepEqual(boundary.calls.filter(c => c.method === 'turn/start' || c.method === 'turn/steer')
      .map(c => c.params.clientUserMessageId), allow ? [input.deliveryId] : [], name)
  }
})

test('bounded incomplete-output continuation rechecks max_output_tokens failure and rejects contradictory flags', async () => {
  type Prior = { id: string; status: string; error?: { codexErrorInfo?: unknown; message?: string } | null }
  const incomplete: Prior = { id: 'prior', status: 'failed',
    error: { codexErrorInfo: 'other', message: 'Incomplete response returned, reason: max_output_tokens' } }
  const incompleteNoInfo: Prior = { id: 'prior', status: 'failed',
    error: { message: 'Incomplete response returned, reason: max_output_tokens' } }
  const incompleteNullInfo: Prior = { id: 'prior', status: 'failed',
    error: { codexErrorInfo: null, message: 'Incomplete response returned, reason: max_output_tokens' } }
  const quota: Prior = { id: 'prior', status: 'failed',
    error: { codexErrorInfo: 'usageLimitExceeded', message: 'max_output_tokens' } }
  const interrupted: Prior = { id: 'prior', status: 'interrupted' }
  const cases: { name: string; initialTurn: Prior; actual: Prior; flag: 'incomplete' | 'quota' | 'none'; allow: boolean;
    expectFlag?: 'incomplete' | 'quota' }[] = [
    { name: 'exact-other-max-output', initialTurn: incomplete, actual: incomplete, flag: 'incomplete', allow: true, expectFlag: 'incomplete' },
    { name: 'omitted-info-max-output', initialTurn: incompleteNoInfo, actual: incompleteNoInfo, flag: 'incomplete', allow: true, expectFlag: 'incomplete' },
    { name: 'null-info-max-output', initialTurn: incompleteNullInfo, actual: incompleteNullInfo, flag: 'incomplete', allow: true, expectFlag: 'incomplete' },
    { name: 'different-turn', initialTurn: incomplete, actual: { ...incomplete, id: 'intervening' }, flag: 'incomplete', allow: false, expectFlag: 'incomplete' },
    { name: 'server-error-with-text', initialTurn: incomplete, actual: { ...incomplete, error: { codexErrorInfo: 'internalServerError', message: 'max_output_tokens' } }, flag: 'incomplete', allow: false },
    { name: 'quota-error-with-text', initialTurn: incomplete, actual: quota, flag: 'incomplete', allow: false, expectFlag: 'quota' },
    { name: 'other-non-max-output', initialTurn: incomplete, actual: { ...incomplete, error: { codexErrorInfo: 'other', message: 'transient stream failure' } }, flag: 'incomplete', allow: false },
    { name: 'missing-error', initialTurn: incomplete, actual: { ...incomplete, error: null }, flag: 'incomplete', allow: false },
    { name: 'completed-turn', initialTurn: incomplete, actual: { ...incomplete, status: 'completed' }, flag: 'incomplete', allow: false },
    { name: 'interrupted-turn', initialTurn: incomplete, actual: interrupted, flag: 'incomplete', allow: false },
    { name: 'no-incomplete-flag', initialTurn: incomplete, actual: incomplete, flag: 'none', allow: false, expectFlag: 'incomplete' },
    { name: 'wrong-quota-flag', initialTurn: incomplete, actual: incomplete, flag: 'quota', allow: false, expectFlag: 'incomplete' },
  ]
  for (const { name, initialTurn, actual, flag, allow, expectFlag } of cases) {
    const boundary = new ManagedWireBoundary('incomplete-' + name)
    const request = managedRequest('incomplete-' + name, { mode: 'turn',
      initialInput: { deliveryId: 'original', text: 'Check the original assignment.' } })
    let latest = initialTurn
    boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [latest], nextCursor: null } }))
    await boundary.resumeManagedParticipant(boundary.threadId, request)
    const initial = await boundary.readManagedParticipantState(boundary.threadId)
    assert.deepEqual(initial.latestTurn, { id: initialTurn.id, status: initialTurn.status, incompleteOutputFailure: true }, name)
    latest = actual
    let admissions = 0
    const input = { deliveryId: 'continue-' + name, text: 'Continue the same assignment.' }
    const options = { afterInterruptedTurn: { turnId: 'prior', custodyId: boundary.custodyId,
      ...(flag === 'incomplete' ? { incompleteOutputFailure: true as const } : flag === 'quota' ? { quotaFailure: true as const } : {}),
      admit: async () => { admissions++; return true } } }
    const result = await boundary.presentParticipantInput(boundary.threadId, input, options)
    assert.equal(result.state, allow ? 'accepted' : 'unavailable', name)
    assert.equal(admissions, allow ? 1 : 0, name)
    if (allow) assert.deepEqual(await boundary.presentParticipantInput(boundary.threadId, input, options), result, name)
    else {
      const updated = await boundary.readManagedParticipantState(boundary.threadId)
      assert.deepEqual(updated.latestTurn, { id: actual.id, status: actual.status,
        ...(expectFlag === 'quota' ? { quotaFailure: true } : expectFlag === 'incomplete' ? { incompleteOutputFailure: true } : {}) }, name)
    }
    assert.deepEqual(boundary.calls.filter(c => c.method === 'turn/start' || c.method === 'turn/steer')
      .map(c => c.params.clientUserMessageId), allow ? [input.deliveryId] : [], name)
  }
  const contradictory = new ManagedWireBoundary('incomplete-contradictory')
  await contradictory.resumeManagedParticipant(contradictory.threadId, managedRequest('incomplete-contradictory', {
    mode: 'turn', initialInput: { deliveryId: 'original', text: 'Check the original assignment.' } }))
  await assert.rejects(() => contradictory.presentParticipantInput(contradictory.threadId,
    { deliveryId: 'continue-contradictory', text: 'Continue.' }, {
      afterInterruptedTurn: { turnId: 'prior', custodyId: contradictory.custodyId,
        quotaFailure: true, incompleteOutputFailure: true, admit: async () => true },
    }), /original bounded root/)
})

test('materialized binding can refresh scientific content before initial activation', async () => {
  const contextText = 'The assignment revision was accepted before launch.'
  let bindingFinished = false
  const boundary = new ManagedWireBoundary('refreshed-launch', {
    onManagedParticipantIdentityMaterialized: async (identity) => {
      assert.equal(identity.activation, 'initial')
      bindingFinished = true
      return { objective: 'Examine the current revised question.', initialContextText: contextText }
    },
  })
  boundary.handlers.set('thread/inject_items', async params => {
    assert.equal(bindingFinished, true)
    assert.equal(boundary.nativeHeld, true)
    assert.deepEqual(params.managedContext, { executionId: 'refreshed-execution', custodyId: boundary.custodyId })
    assert.deepEqual(params.items, [{ type: 'message', role: 'assistant', content: [{ type: 'output_text', text: contextText }] }])
    assert.equal(boundary.calls.some(call => call.method === 'thread/goal/set' || call.method === 'turn/start' ||
      (call.method === 'thread/managed/control' && call.params.action === 'release')), false)
    return { result: {} }
  })
  await boundary.startManagedParticipant(managedRequest('refreshed-execution'))
  assert.equal(boundary.goal?.objective, 'Examine the current revised question.')
  const appendAt = boundary.calls.findIndex(entry => entry.method === 'thread/inject_items')
  const releaseAt = boundary.calls.findIndex(entry => entry.method === 'thread/managed/control' && entry.params.action === 'release')
  const activateAt = boundary.calls.findIndex(entry => entry.method === 'thread/goal/set' && entry.params.status === 'active')
  assert.ok(appendAt >= 0 && appendAt < releaseAt && releaseAt < activateAt)
  const append = boundary.calls[appendAt]!
  assert.deepEqual(Buffer.from((append.params.items as any[])[0].content[0].text, 'utf8'), Buffer.from(contextText, 'utf8'))
})

test('parking during initial context append wins over subsequent Goal activation', async () => {
  const boundary = new ManagedWireBoundary('park-before-activate')
  boundary.handlers.set('thread/inject_items', async () => {
    const result = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
    assert.equal(result.state, 'parked')
    return { result: {} }
  })
  const identity = await boundary.startManagedParticipant(managedRequest('park-launch', { initialContextText: 'A launch interrupted by maintenance.' }))
  assert.equal(identity.threadId, boundary.threadId)
  assert.equal(boundary.calls.some((entry) => entry.method === 'thread/goal/set' && entry.params.status === 'active'), false)
  assert.equal(boundary.calls.some((entry) => entry.method === 'turn/start' || entry.method === 'turn/interrupt'), false)
  assert.equal((await boundary.readManagedParticipantState(boundary.threadId)).lifecycle, 'suspended')
})

test('a Host fence before or during native release preserves the same held opening without a first activation', async () => {
  for (const timing of ['before', 'during']) {
    let resumed = false
    const boundary: ManagedWireBoundary = new ManagedWireBoundary('crossing-fence-' + timing, {
      mayReleaseManagedParticipant: () => resumed || (timing === 'during' && boundary.nativeHeld),
    })
    const request = managedRequest('held-' + timing, { initialContextText: 'Continue the retained calculation.' })
    const identity = await boundary.startManagedParticipant(request)
    assert.equal(identity.threadId, boundary.threadId)
    assert.equal(boundary.nativeHeld, true)
    assert.equal(boundary.goal, null)
    assert.equal(boundary.calls.some(call => call.method === 'turn/start'), false)
    assert.equal(boundary.calls.filter(call => call.method === 'thread/managed/control' && call.params.action === 'release').length,
      timing === 'during' ? 1 : 0)
    assert.equal(boundary.calls.filter(call => call.method === 'thread/inject_items').length, 1)
    resumed = true
    await boundary.resumeManagedParticipant(boundary.threadId, request)
    assert.equal((await boundary.readManagedParticipantState(boundary.threadId)).goal?.status, 'active')
    assert.equal(boundary.calls.filter(call => call.method === 'thread/start').length, 1)
  }
})

test('parking drains a dispatched activation and does not wait forever for a suppressed first turn', async () => {
  const boundary = new ManagedWireBoundary('activation-in-flight')
  let submitted!: () => void
  const dispatched = new Promise<void>(resolve => { submitted = resolve })
  let acknowledge!: () => void
  const reply = new Promise<void>(resolve => { acknowledge = resolve })
  boundary.handlers.set('thread/goal/set', async params => {
    assert.equal(params.status, 'active')
    submitted()
    await reply
    boundary.handlers.delete('thread/goal/set')
    boundary.goal = { threadId: boundary.threadId, objective: String(params.objective), status: 'active',
      tokensUsed: 0, timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 }
    return { result: { goal: boundary.goal } }
  })
  const started = boundary.startManagedParticipant(managedRequest('activation-in-flight-execution'))
  await dispatched
  const parked = boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  acknowledge()
  assert.equal((await started).threadId, boundary.threadId)
  assert.equal((await parked).state, 'parked')
  assert.equal(boundary.goal?.status, 'paused')
  assert.deepEqual(boundary.calls.filter(entry => entry.method === 'thread/goal/set').map(entry => entry.params.status), ['active', 'paused'])
  assert.equal(boundary.calls.some(entry => entry.method === 'turn/interrupt'), false)
})

test('a repeated calculation RPC receives the public receipt without another native launch', async () => {
  const tool = { type: 'function' as const, name: 'rh_mission_calculation', description: 'Launch calculation.', inputSchema: { type: 'object' } }
  const receipt = { type: 'inputText' as const, text: JSON.stringify({ status: 'launch_requested' }) }
  const directive = { calculation_id: 'example', run_token: 'original-token', command: 'true', cwd: '/work' }
  let admissions = 0
  const boundary = new ManagedWireBoundary('launch-replay', { dynamicToolHandler: async () => {
    admissions++
    return { success: true, contentItems: [receipt], nativeCalculationLaunch: directive }
  } })
  await boundary.startManagedParticipant(managedRequest('launch-execution', { dynamicTools: [tool] }))
  const params = { threadId: boundary.threadId, turnId: boundary.activeTurnId, callId: 'one-call', tool: tool.name,
    arguments: { action: 'launch', plan: { calculationId: 'example' } } }
  await boundary.deliver({ id: 'first', method: 'item/tool/call', params })
  await boundary.deliver({ id: 'retry', method: 'item/tool/call', params })
  assert.equal(admissions, 1)
  assert.deepEqual(boundary.responses[0]?.result.contentItems, [receipt,
    { type: 'inputText', text: JSON.stringify({ managed_calculation_launch: directive }) }])
  assert.deepEqual(boundary.responses[1]?.result.contentItems, [receipt])
})

test('managed native dynamic response carries exact inputImage items after text metadata', async () => {
  const tool = { type: 'function' as const, name: 'rh_mission_research_read', description: 'Read an exact page.', inputSchema: { type: 'object' } }
  const imageUrl = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/oAAAAABJRU5ErkJggg=='
  const expected: DynamicToolCallResult = { success: true, contentItems: [
    { type: 'inputText', text: '{"source_id":"source.fixture","page_number":3}' }, { type: 'inputImage', imageUrl }] }
  const boundary = new ManagedWireBoundary('image-reader', { dynamicToolHandler: async () => expected })
  await boundary.startManagedParticipant(managedRequest('image-reader-execution', { dynamicTools: [tool] }))
  await boundary.deliver({ id: 'exact-page', method: 'item/tool/call', params: {
    threadId: boundary.threadId, turnId: boundary.activeTurnId, callId: 'exact-page', tool: tool.name, arguments: {} } })
  assert.deepEqual(boundary.responses.at(-1), { id: 'exact-page', result: expected })
  // Exercise actual response JSON encoding, not a scientific/model assertion.
  assert.deepEqual(JSON.parse(JSON.stringify(boundary.responses.at(-1)!.result)).contentItems[1], { type: 'inputImage', imageUrl })
})

test('managed root power comes from the Host tool catalog and carries its execution identity', async () => {
  const contexts: GoalEpochOperationContext[] = []
  const tool = {
    type: 'function' as const,
    name: 'rh_formal_attempt',
    description: 'Submit the exact assigned formal work.',
    inputSchema: { type: 'object', properties: {}, additionalProperties: false },
  }
  const boundary = new ManagedWireBoundary('formal-researcher', {
    dynamicToolHandler: async (_call, context) => {
      contexts.push(context)
      return { success: true, contentItems: [{ type: 'inputText', text: 'accepted by the owner' }] }
    },
  })
  await boundary.startManagedParticipant(managedRequest('formal-execution', { dynamicTools: [tool] }))
  const send = (id: string, name: string, turnId = boundary.activeTurnId): Promise<void> => boundary.deliver({
    id,
    method: 'item/tool/call',
    params: { threadId: boundary.threadId, turnId, callId: id, tool: name, arguments: {} },
  })
  await send('authorized-call', tool.name)
  assert.equal(boundary.responses.at(-1)?.result.success, true)
  assert.equal(contexts.length, 1)
  assert.equal(contexts[0]?.executionId, 'formal-execution')
  assert.equal(contexts[0]?.callerThreadId, boundary.threadId)
  assert.equal(contexts[0]?.parentThreadId, null)
  assert.equal(contexts[0]?.depth, 0)
  await send('uncatalogued-call', 'rh_mission')
  await send('stale-turn-call', tool.name, 'former-turn')
  assert.equal(contexts.length, 1)
  assert.equal(boundary.responses.at(-2)?.result.success, false)
  assert.equal(boundary.responses.at(-1)?.result.success, false)
})

test('an organic helper retains parent-scoped tool access between parent turns until the parent is held', async () => {
  const contexts: GoalEpochOperationContext[] = []
  const tool = { type: 'function' as const, name: 'rh_formal_attempt', description: 'Scoped computation.', inputSchema: { type: 'object' } }
  const boundary = new ManagedWireBoundary('parent-between-turns', { dynamicToolHandler: async (_call, context) => {
    contexts.push(context); return { success: true, contentItems: [{ type: 'inputText', text: 'parent-authorized child act' }] }
  } })
  await boundary.startManagedParticipant(managedRequest('parent-between-turns-execution', { dynamicTools: [tool] }))
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  await boundary.completeTurn()
  await boundary.deliver({ method: 'thread/started', params: { thread: { id: 'scoped-child', parentThreadId: boundary.threadId,
    source: { subAgent: { thread_spawn: { parent_thread_id: boundary.threadId, agent_role: null } } } } } })
  await boundary.deliver({ method: 'turn/started', params: { threadId: 'scoped-child', turn: { id: 'child-turn', status: 'inProgress' } } })
  await boundary.deliver({ id: 'child-call', method: 'item/tool/call', params: { threadId: 'scoped-child', turnId: 'child-turn',
    callId: 'child-call', tool: tool.name, arguments: {} } })
  assert.equal(boundary.responses.at(-1)?.result.success, true)
  assert.equal(contexts[0]?.internalHelper, true)
  assert.equal(contexts[0]?.callerThreadId, 'scoped-child')
  assert.equal(contexts[0]?.rootThreadId, boundary.threadId)
  const owner = boundary as unknown as { managedParticipants: Map<string, { lifecycle: string }> }
  owner.managedParticipants.get(boundary.threadId)!.lifecycle = 'parking'
  await boundary.deliver({ id: 'held-child-call', method: 'item/tool/call', params: { threadId: 'scoped-child', turnId: 'child-turn',
    callId: 'held-child-call', tool: tool.name, arguments: {} } })
  assert.equal(boundary.responses.at(-1)?.result.success, false)
  assert.equal(contexts.length, 1)
})

test('managed helper preparation leaves root and sibling effects independent and rechecks the original turn', { timeout: 5000 }, async t => {
  const tool = { type:'function' as const, name:'rh_mission', description:'Record research.', inputSchema:{type:'object'} }
  for (const endsBeforeDispatch of [false, true]) {
    const helper = 'joining-helper', sibling = 'established-helper', helperTurn = 'original-helper-turn'
    let finishPreparation!: () => void
    const prepared = new Promise<null>(resolve => { finishPreparation = () => resolve(null) })
    let entered!: () => void
    const waiting = new Promise<void>(resolve => { entered = resolve })
    t.signal.addEventListener('abort', finishPreparation, {once:true})
    let preparations = 0
    const handled: string[] = []
    const preparing: string[] = []
    const boundary = new ManagedWireBoundary('helper-preparation-root', {
      isIndependentDynamicToolRead: (call, _context, hasPending) => {
        if (call.callId === 'root') hasPending?.(pending => {
          preparing.push(pending.threadId + '/' + pending.callId)
          return false
        })
        return false
      },
      prepareManagedHelperTool: (call, context) => {
        if (call.threadId !== helper) return null
        assert.equal(context.internalHelper, true)
        assert.equal(context.callerThreadId, helper)
        assert.equal(context.turnId, helperTurn)
        ++preparations
        entered()
        return prepared
      },
      dynamicToolHandler: async call => {
        handled.push(call.callId)
        return {success:true,contentItems:[{type:'inputText',text:call.callId}]}
      },
    })
    await boundary.startManagedParticipant(managedRequest('helper-preparation', {dynamicTools:[tool]}))
    Object.assign(boundary, {nativeHelperPolicy:'parent_owned_family_custody_v1'})
    const rootTurn = boundary.activeTurnId!
    for (const [id, turn] of [[helper,helperTurn],[sibling,'sibling-turn']] as const) {
      await boundary.deliver({method:'thread/started',params:{thread:{id,parentThreadId:boundary.threadId,
        source:{subAgent:{thread_spawn:{parent_thread_id:boundary.threadId,agent_role:null}}}}}})
      await boundary.deliver({method:'turn/started',params:{threadId:id,turn:{id:turn,status:'inProgress'}}})
    }
    boundary.activeTurnId = rootTurn
    const send = (id:string, threadId:string, turnId:string, callId:string) => boundary.deliver({id,method:'item/tool/call',
      params:{threadId,turnId,callId,tool:tool.name,arguments:{}}})
    const original = send('helper-rpc',helper,helperTurn,'original')
    await waiting
    const duplicate = send('helper-rpc-retry',helper,helperTurn,'original')
    try {
      await Promise.all([send('root-rpc',boundary.threadId,rootTurn,'root'),send('sibling-rpc',sibling,'sibling-turn','sibling')])
      assert.deepEqual(handled,['root','sibling'])
      assert.deepEqual(preparing,[helper+'/original'], 'the family sees a single reserved original before helper verification')
      assert.equal(boundary.responses.some(response => response.id === 'helper-rpc'),false)
      assert.equal(preparations,1)
      if (endsBeforeDispatch) {
        await boundary.deliver({method:'turn/completed',params:{threadId:helper,turn:{id:helperTurn,status:'completed'}}})
        await boundary.deliver({method:'turn/started',params:{threadId:helper,turn:{id:'replacement-turn',status:'inProgress'}}})
      }
    } finally {
      finishPreparation()
      await Promise.all([original,duplicate])
      t.signal.removeEventListener('abort',finishPreparation)
    }
    assert.deepEqual(handled,endsBeforeDispatch ? ['root','sibling'] : ['root','sibling','original'])
    const first = boundary.responses.find(r => r.id === 'helper-rpc')!.result
    assert.equal(first.success,!endsBeforeDispatch)
    if (endsBeforeDispatch) {
      assert.deepEqual(JSON.parse(first.contentItems[0]!.text), {
        status: 'not_executed', dispatch_state: 'not_started', reason: 'helper_no_longer_active',
        thread_id: helper, turn_id: helperTurn, call_id: 'original',
      })
    }
    assert.deepEqual(boundary.responses.find(r => r.id === 'helper-rpc-retry')!.result,first)
    assert.equal(preparations,1)
  }
})

test('reopened helper authenticates the first new RPC against live successor custody before any owner callback', { timeout: 5000 }, async t => {
  const tool = { type: 'function' as const, name: 'rh_mission', description: 'Record research.', inputSchema: { type: 'object' } }
  const turnId = 'follow-up', callId = 'first-action', method = 'thread/managed/control'
  for (const scenario of ['successor', 'unacknowledged', 'old-session', 'still-closed', 'held', 'unsupported', 'stale-turn',
    'wrong-handler', 'wrong-tool', 'different-session', 'held-root', 'turn-ended']) {
    const prepared: string[] = [], dispatched: string[] = []
    const contexts: GoalEpochOperationContext[] = []
    const boundary = new ManagedWireBoundary('follow-up-root', {
      prepareManagedHelperTool: async (call, context) => {
        prepared.push(call.callId)
        contexts.push(context)
        return null
      },
      dynamicToolHandler: async (call, context) => {
        dispatched.push(call.callId)
        contexts.push(context)
        return { success: true, contentItems: [{ type: 'inputText', text: call.callId }] }
      },
    })
    boundary.compareAndStart = true
    const request = { ...apeirosRequest(), allowInternalHelpers: true, dynamicTools: [tool] }
    await boundary.startManagedParticipant(request)
    Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
    const { executionId } = request
    const parent = { threadId: 'first-generation', parentThreadId: boundary.threadId, custodyId: 'parent-session' }
    const child = { threadId: 'second-generation', parentThreadId: parent.threadId, custodyId: 'new-session' }
    const retired = { ...child, custodyId: 'old-session', closed: true, retirementOperationId: 'retired', finalCommandSequence: 0 }
    const control = { executionId, custodyId: boundary.custodyId, held: false, commandSequence: 0, admittedTools: 0,
      admittedToolCalls: [], unresolvedCodeModeExecutions: [], activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 }
    const census = { ...control, helpersCoverage: 'current_family_incarnation', helperGeneration: 3, helperMembers: [retired, parent],
      familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } satisfies ManagedParticipantControl
    boundary.handlers.set(method, async () => ({ result: census }))
    await boundary.readManagedHelperMembership(boundary.threadId, t.signal)
    if (scenario !== 'unacknowledged') boundary.restoreClosedManagedCustody(child.threadId, [{
      executionId, nativeThreadId: child.threadId, custodyId: retired.custodyId, commands: [], finalCommandSequence: 0,
      closedAt: '2026-11-10T00:00:00.000Z',
    }])
    // The original private helper has been explicitly followed up. No family poll arrives between its new turn and first call.
    const rootTurn = boundary.activeTurnId
    await boundary.deliver({ method: 'thread/started', params: { thread: { id: child.threadId, parentThreadId: parent.threadId,
      source: { subAgent: { thread_spawn: { parent_thread_id: parent.threadId, agent_role: null } } } } } })
    await boundary.deliver({ method: 'turn/started', params: { threadId: child.threadId, turn: { id: turnId, status: 'inProgress' } } })
    boundary.activeTurnId = rootTurn
    const send = (id: string, original: string) => boundary.deliver({ id, method: 'item/tool/call',
      params: { threadId: child.threadId, turnId, callId: original, tool: tool.name, arguments: {} } })
    const reply = (id: string) => boundary.responses.find(response => response.id === id)!.result
    const denied = (id: string) => {
      assert.equal(reply(id).success, false, scenario)
      const status = JSON.parse(reply(id).contentItems[0]!.text)
      assert.equal(status.status, 'not_executed', scenario)
      assert.equal(status.dispatch_state, 'not_started', scenario)
    }
    let release!: () => void, entered!: () => void
    const pause = new Promise<void>(resolve => { release = resolve })
    const reading = new Promise<void>(resolve => { entered = resolve })
    const reads: unknown[] = []
    boundary.handlers.set(method, async params => {
      reads.push(params)
      if (params.threadId === boundary.threadId) return { result: scenario === 'still-closed' ? census :
        { ...census, held: scenario === 'held-root', helperGeneration: 4, familyAdmittedTools: 1, helperMembers: [child, parent] } }
      if (reads.length === 1 && (scenario === 'successor' || scenario === 'turn-ended')) {
        entered()
        await pause
      }
      return { result: { ...control, held: scenario === 'held', unsupportedReason: scenario === 'unsupported' ? 'fixture' : null,
        custodyId: scenario === 'old-session' ? retired.custodyId : scenario === 'different-session' ? 'other-session' : child.custodyId,
        admittedTools: 1, admittedToolCalls: [{ turnId: scenario === 'stale-turn' ? 'old-turn' : turnId, callId,
          toolName: scenario === 'wrong-tool' ? 'rh_calculation' : tool.name, handler: scenario === 'wrong-handler' ? 'other' : 'dynamic' }] } }
    })
    t.signal.addEventListener('abort', release, { once: true })
    const first = send('first', callId)
    try {
      if (scenario === 'successor' || scenario === 'turn-ended') {
        await Promise.race([reading, first.then(() => assert.fail('first call bypassed successor verification'))])
        if (scenario === 'successor') {
          await send('overlap', 'unadmitted')
          denied('overlap')
        } else await boundary.deliver({ method: 'turn/completed', params: { threadId: child.threadId, turn: { id: turnId, status: 'completed' } } })
        assert.deepEqual(prepared, [])
      }
    } finally {
      release()
      await first
      t.signal.removeEventListener('abort', release)
    }
    if (scenario !== 'successor') {
      denied('first')
      if (scenario === 'different-session' || scenario === 'held-root') {
        await send('subsequent', 'unadmitted')
        denied('subsequent')
      }
      assert.deepEqual(prepared, [], scenario)
      assert.deepEqual(dispatched, [], scenario)
      continue
    }
    assert.equal(reply('first').success, true)
    assert.deepEqual(reads, [child.threadId, child.threadId, boundary.threadId].map(threadId => ({ threadId, executionId, action: 'read' })))
    await send('replay', callId)
    assert.deepEqual(reply('replay'), reply('first'))
    await send('later', 'ordinary')
    assert.equal(reply('later').success, true)
    assert.equal(reads.length, 3, 'an established helper must not poll per call')
    assert.deepEqual(prepared, [callId, 'ordinary'])
    assert.deepEqual(dispatched, prepared)
    for (const context of contexts) {
      assert.equal(context.helperCustodyId, child.custodyId)
      assert.equal(context.rootCustodyId, boundary.custodyId)
      assert.equal(context.callerThreadId, child.threadId)
      assert.equal(context.parentThreadId, parent.threadId)
      assert.equal(context.executionId, executionId)
      assert.equal(context.turnId, turnId)
      assert.equal(context.depth, 2)
    }
  }
})

test('managed helper membership uses one root control read and distinguishes unavailable evidence from conflicting ownership', async () => {
  const boundary = new ManagedWireBoundary('membership-root')
  const executionId = 'membership-execution'
  await boundary.startManagedParticipant(managedRequest(executionId))
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const root = { executionId, custodyId: boundary.custodyId, held: false, commandSequence: 0, admittedTools: 0,
    admittedToolCalls: [], unresolvedCodeModeExecutions: [], activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 }
  const parent = { threadId: 'membership-parent', parentThreadId: boundary.threadId, custodyId: 'parent-session' }
  const child = { threadId: 'membership-child', parentThreadId: parent.threadId, custodyId: 'child-session' }
  const census = { ...root, helpersCoverage: 'current_family_incarnation', helperGeneration: 2, helperMembers: [child, parent],
    familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } satisfies ManagedParticipantControl
  const method = 'thread/managed/control'
  const signal = new AbortController().signal
  const read = async () => {
    const before = boundary.calls.length
    try { return await boundary.readManagedHelperMembership(boundary.threadId, signal) }
    finally {
      assert.deepEqual(boundary.calls.slice(before), [{ method, params: { threadId: boundary.threadId, executionId, action: 'read' } }])
    }
  }
  boundary.failedMethods.add(method)
  assert.equal(await read(), null)
  boundary.failedMethods.delete(method)
  boundary.handlers.set(method, async () => ({ result: root }))
  assert.equal(await read(), null)
  boundary.handlers.set(method, async () => ({ result: census }))
  assert.deepEqual(await read(), census)
  await assert.rejects(boundary.readManagedHelperMembership(child.threadId, signal), /requires its managed root/)
  boundary.handlers.set(method, async () => ({ result: { ...census, executionId: 'foreign-execution' } }))
  await assert.rejects(read, GoalEpochSharedAuthorityLossError)
  boundary.handlers.set(method, async () => ({ result: { ...census, custodyId: 'foreign-root-session' } }))
  await assert.rejects(read, GoalEpochSharedAuthorityLossError)
  for (const message of ['managed execution identity does not match', 'participant is not bound to managed execution']) {
    boundary.handlers.set(method, () => boundary.nativeError(method, message))
    await assert.rejects(read, GoalEpochSharedAuthorityLossError)
  }
})

test('active delivery uses pinned steer identity without interrupting the current turn', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  const originalTurn = boundary.activeTurnId
  const result = await boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: 'communication-1', text: 'The claimed uniform estimate has an additional hypothesis.',
  })
  assert.equal(result.state, 'accepted')
  assert.equal(result.deliveryId, 'communication-1')
  assert.equal(result.nativeTurnId, originalTurn)
  const steer = boundary.calls.find((call) => call.method === 'turn/steer')!
  assert.equal(steer.params.threadId, boundary.threadId)
  assert.equal(steer.params.expectedTurnId, originalTurn)
  assert.equal(steer.params.clientUserMessageId, 'communication-1')
  assert.deepEqual(steer.params.input, [{
    type: 'text', text: 'The claimed uniform estimate has an additional hypothesis.', text_elements: [],
  }])
  assert.equal(boundary.calls.some((call) => call.method === 'turn/interrupt'), false)
  const repeated = await boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: 'communication-1', text: 'The claimed uniform estimate has an additional hypothesis.',
  })
  assert.equal(repeated.state, 'accepted')
  assert.equal(boundary.calls.filter((call) => call.method === 'turn/steer').length, 1)
})

test('idle delivery starts a bounded next turn without restarting the Goal', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  await boundary.completeTurn()
  const activationCount = boundary.calls.filter((call) => call.method === 'thread/goal/set').length
  const result = await boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: 'communication-next', text: 'Examine the preserved consequence before relying on the estimate.',
  })
  assert.equal(result.state, 'accepted')
  const start = boundary.calls.find((call) => call.method === 'turn/start')!
  assert.equal(start.params.clientUserMessageId, 'communication-next')
  assert.equal(boundary.calls.filter((call) => call.method === 'thread/goal/set').length, activationCount)
  assert.equal(boundary.calls.some((call) => call.method === 'turn/interrupt'), false)
})

test('lost delivery acknowledgment is reconciled through original native input, never replayed', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  boundary.handlers.set('turn/steer', async (params) => {
    boundary.items.push({ turnId: boundary.activeTurnId!, item: {
      id: 'retained-user-input', type: 'userMessage', clientId: params.clientUserMessageId, content: params.input,
    } })
    throw new Error('connection ended after native acceptance')
  })
  const input = { deliveryId: 'lost-ack-input', text: 'Preserve this exact attributed concern.' }
  const first = await boundary.presentParticipantInput(boundary.threadId, input)
  assert.equal(first.state, 'uncertain')
  const repeated = await boundary.presentParticipantInput(boundary.threadId, input)
  assert.equal(repeated.state, 'uncertain')
  assert.equal(boundary.calls.filter((call) => call.method === 'turn/steer').length, 1)
  const reconciled = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId)
  assert.equal(reconciled.result.state, 'accepted')
  assert.equal(reconciled.result.nativeInputId, 'retained-user-input')
  assert.equal(reconciled.result.nativeTurnId, boundary.activeTurnId)
  assert.equal(boundary.calls.filter((call) => call.method === 'turn/steer').length, 1)
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: input.deliveryId, text: 'A different message under the same delivery identity.',
  }))
})

test('an empty history page does not convert unknown delivery into permission to retry', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  boundary.failedMethods.add('turn/steer')
  const input = { deliveryId: 'unknown-input', text: 'An input with unknown native disposition.' }
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input)).state, 'uncertain')
  const readback = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId)
  assert.equal(readback.result.state, 'uncertain')
  assert.equal(readback.nextCursor, null)
  boundary.failedMethods.delete('turn/steer')
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input)).state, 'uncertain')
  assert.equal(boundary.calls.filter((call) => call.method === 'turn/steer').length, 1)
})

test('concurrent presentations of one communication cannot create two native inputs', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  let release!: () => void
  const acknowledged = new Promise<void>((resolve) => { release = resolve })
  let started!: () => void
  const submitted = new Promise<void>((resolve) => { started = resolve })
  boundary.handlers.set('turn/steer', async () => {
    started()
    await acknowledged
    return { result: { turnId: boundary.activeTurnId } }
  })
  const input = { deliveryId: 'concurrent-delivery', text: 'One exact shared concern.' }
  const first = boundary.presentParticipantInput(boundary.threadId, input)
  await submitted
  const second = boundary.presentParticipantInput(boundary.threadId, input)
  release()
  const results = await Promise.all([first, second])
  assert.equal(results[0]?.state, 'accepted')
  assert.ok(results[1]?.state === 'accepted' || results[1]?.state === 'uncertain')
  assert.equal(boundary.calls.filter((call) => call.method === 'turn/steer').length, 1)
})

test('an active helper notice uses only its original turn and canonical receipt, including queued and expired outcomes', async () => {
  const threadId = 'same-helper', executionId = 'same-execution', turnId = 'new-helper-turn', custodyId = 'new-helper-custody'
  const turns: unknown[] = []
  const boundary = new ManagedWireBoundary('helper-parent', { onManagedHelperInputOpportunity: event => turns.push(event) })
  await boundary.startManagedParticipant(managedRequest(executionId))
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const member = { threadId, parentThreadId: boundary.threadId, custodyId }
  boundary.handlers.set('thread/managed/control', async params => ({ result: {
    executionId, custodyId: params.threadId === threadId ? custodyId : boundary.custodyId, held: false,
    commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
    activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
    helpersCoverage: 'current_family_incarnation', helperGeneration: 2, helperMembers: [member],
    familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0,
  } }))
  boundary.handlers.set('thread/read', async params => ({ result: { thread: { id: params.threadId,
    parentThreadId: params.threadId === threadId ? boundary.threadId : null, cwd: boundary.workspace, ephemeral: false, status: { type: 'idle' } } } }))
  await boundary.deliver({ method: 'thread/started', params: { thread: { id: threadId, parentThreadId: boundary.threadId,
    source: { subAgent: { thread_spawn: { parent_thread_id: boundary.threadId, agent_role: null } } } } } })
  await boundary.readManagedParticipantState(boundary.threadId)
  await boundary.deliver({ method: 'turn/started', params: { threadId, turn: { id: turnId } } })
  assert.deepEqual(turns, [{ rootThreadId: boundary.threadId, executionId, threadId, parentThreadId: boundary.threadId, turnId }])
  const compaction = { type: 'contextCompaction', id: 'helper-compaction' }
  await boundary.deliver({ method: 'item/completed', params: { threadId, turnId: 'expired', item: compaction } })
  await boundary.deliver({ method: 'item/completed', params: { threadId, turnId, item: compaction } })
  assert.equal(turns.length, 2)
  const input = { deliveryId: 'original-refusal', text: 'Original private read for this helper.' }
  const locator = { version: 1 as const, threadId, executionId, custodyId, deliveryId: input.deliveryId, expectedTurnId: turnId,
    nativeItemId: 'original-native-input', sourceName: 'helper.jsonl', byteOffset: 100, nextOrdinal: 2 }
  const actions: string[] = []
  let saved = false
  boundary.handlers.set('thread/managed/input', async params => {
    assert.equal(params.expectedTurnId, turnId)
    actions.push(params.action as string)
    if (params.action === 'prepare') return { result: { state: 'prepared', locator } }
    assert.ok(saved)
    assert.deepEqual(params.locator, locator)
    return { result: { ...locator, clientId: input.deliveryId, turnId: null, source: 'canonical_history',
      state: params.action === 'append' ? 'queued' : 'absent', originalAppendAbsent: params.action === 'reconcile' } }
  })
  const options = { activeHelperTurn: { turnId, custodyId }, onPrepared: async (original: unknown) => { assert.deepEqual(original, locator); saved = true } }
  const start = boundary.calls.length
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, input, options), /original child/)
  assert.equal((await boundary.presentParticipantInput(threadId, input, { ...options, activeHelperTurn: { turnId: 'old', custodyId } })).state, 'unavailable')
  assert.equal((await boundary.presentParticipantInput(threadId, input, options)).state, 'uncertain')
  assert.equal((await boundary.reconcileParticipantInput(threadId, input.deliveryId, null, { text: input.text, locator })).result.state, 'unavailable')
  assert.deepEqual(actions, ['prepare', 'append', 'reconcile'])
  assert.equal(boundary.calls.slice(start).some(call => ['turn/start', 'turn/steer', 'turn/interrupt'].includes(call.method)), false)
})

test('held owner input retains its original locator before canonical append without admitting cognition', async () => {
  const boundary = new ManagedWireBoundary('held-input')
  await boundary.startManagedParticipant(managedRequest('held-input-execution'))
  const unheld = boundary.calls.length
  const refused = await boundary.presentParticipantInput(boundary.threadId,
    { deliveryId: 'held-direction', text: 'The prior assumption is no longer established.' },
    { requireHeld: true, onPrepared: async () => { assert.fail('unheld root attempted canonical preparation') } })
  assert.equal(refused.state, 'unavailable')
  assert.equal(boundary.calls.slice(unheld).some(call => ['thread/managed/input', 'turn/start', 'turn/steer'].includes(call.method)), false)
  await boundary.holdManagedParticipant(boundary.threadId)
  const turn = boundary.activeTurnId
  const prepared = { version: 1 as const, threadId: boundary.threadId, executionId: 'held-input-execution',
    custodyId: boundary.custodyId, deliveryId: 'held-direction', nativeItemId: 'exact-native-item',
    sourceName: 'original.jsonl', byteOffset: 1024, nextOrdinal: 17 }
  let durable = false
  boundary.handlers.set('thread/managed/input', async params => {
    assert.equal(params.executionId, prepared.executionId)
    assert.equal(params.custodyId, prepared.custodyId)
    assert.equal(params.deliveryId, prepared.deliveryId)
    assert.equal(boundary.nativeHeld, true)
    if (params.action === 'prepare') return { result: { state: 'prepared', locator: prepared } }
    assert.equal(params.action, 'append')
    assert.equal(durable, true)
    assert.deepEqual(params.locator, prepared)
    return { result: { ...prepared, state: 'accepted', clientId: prepared.deliveryId, turnId: null,
      source: 'canonical_history', contextApplied: true, record: { byteOffset: 1024, endByteOffset: 1200, ordinal: 17 } } }
  })
  const originalControl = boundary.calls.filter(call => call.method === 'thread/managed/control' && call.params.action === 'release').length
  const outcome = await boundary.presentParticipantInput(boundary.threadId,
    { deliveryId: prepared.deliveryId, text: 'The prior assumption is no longer established.' },
    { requireHeld: true, onPrepared: async locator => { assert.deepEqual(locator, prepared); durable = true } })
  assert.equal(outcome.state, 'accepted')
  assert.equal(outcome.nativeInputId, prepared.nativeItemId)
  assert.equal(outcome.nativeTurnId, null)
  assert.equal(boundary.activeTurnId, turn)
  assert.equal(boundary.nativeHeld, true)
  assert.equal(boundary.calls.filter(call => call.method === 'thread/managed/control' && call.params.action === 'release').length, originalControl)
  assert.equal(boundary.calls.some(call => ['turn/start', 'turn/steer', 'turn/interrupt'].includes(call.method)), false)
})

test('failed locator custody prevents append and missing canonical acknowledgement uses bounded original reconciliation', async () => {
  const boundary = new ManagedWireBoundary('held-input-recovery')
  await boundary.startManagedParticipant(managedRequest('held-recovery-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'held-recovery-execution',
    custodyId: boundary.custodyId, deliveryId: 'held-original', nativeItemId: 'native-original',
    sourceName: 'original.jsonl', byteOffset: 2048, nextOrdinal: 31 }
  let appends = 0
  let scans = 0
  const continuation = { version: 1, nativeItemId: locator.nativeItemId, sourceName: locator.sourceName,
    byteOffset: 2200, nextOrdinal: 32, endByteOffset: 2400, endOrdinal: 34 }
  boundary.handlers.set('thread/managed/input', async params => {
    if (params.action === 'prepare') return { result: { state: 'prepared', locator } }
    if (params.action === 'append') { appends += 1; throw new Error('reply lost after canonical append') }
    assert.equal(params.action, 'reconcile')
    assert.deepEqual(params.locator, locator)
    const common = { ...locator, clientId: locator.deliveryId, turnId: null, source: 'canonical_history' }
    scans += 1
    if (scans === 1) return { result: { ...common, state: 'more', cursor: continuation, contextApplied: null } }
    assert.deepEqual(params.cursor, continuation)
    return { result: { ...common, state: 'accepted', contextApplied: true,
      record: { byteOffset: 2200, endByteOffset: 2300, ordinal: 32 } } }
  })
  const input = { deliveryId: locator.deliveryId, text: 'Retain this exact original correction.' }
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, input,
    { onPrepared: async () => { throw new Error('durable owner unavailable') } }), /durable owner unavailable/)
  assert.equal(appends, 0)
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input, { prepared: locator })).state, 'uncertain')
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input, { prepared: locator })).state, 'uncertain')
  assert.equal(appends, 1)
  const page = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null, { text: input.text, locator })
  assert.equal(page.result.state, 'uncertain')
  assert.equal(page.nextCursor, JSON.stringify(continuation))
  const result = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, page.nextCursor, { text: input.text, locator })
  assert.equal(result.result.state, 'accepted')
  assert.equal(result.result.nativeInputId, locator.nativeItemId)
  assert.equal(appends, 1)
  assert.equal(boundary.calls.some(call => call.method === 'thread/items/list'), false)
  assert.equal(boundary.nativeHeld, true)
})

test('definitive held-input preparation rejection remains not submitted through reconciliation and park', async () => {
  const boundary = new ManagedWireBoundary('held-input-prepare-rejected')
  await boundary.startManagedParticipant(managedRequest('prepare-rejected-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'prepare-rejected-execution',
    custodyId: boundary.custodyId, deliveryId: 'original-rejected-input', nativeItemId: 'original-input-item',
    sourceName: 'original.jsonl', byteOffset: 900, nextOrdinal: 15 }
  const input = { deliveryId: locator.deliveryId, text: 'Keep this original notice pending until native preparation can accept it.' }
  let eligible = false, prepared = 0, appended = 0
  boundary.handlers.set('thread/managed/input', async params => {
    if (params.action === 'prepare') {
      if (!eligible) return boundary.nativeError('thread/managed/input', 'managed input requires held, settled tool and inference admission')
      return { result: { state: 'prepared', locator } }
    }
    assert.equal(params.action, 'append')
    assert.deepEqual(params.locator, locator)
    assert.equal(params.text, input.text)
    appended++
    return { result: { ...locator, clientId: locator.deliveryId, turnId: null, source: 'canonical_history',
      state: 'accepted', contextApplied: true, record: { byteOffset: 900, endByteOffset: 1000, ordinal: 15 } } }
  })
  const onPrepared = async (value: unknown) => { assert.deepEqual(value, locator); prepared++ }
  const rejected = await boundary.presentParticipantInput(boundary.threadId, input, { onPrepared })
  assert.equal(rejected.state, 'unavailable')
  assert.equal(rejected.reason, 'native managed input preparation was not submitted')
  assert.equal(prepared, 0)
  assert.equal(appended, 0)
  const beforeRead = boundary.calls.length
  assert.deepEqual(await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId), { result: rejected, nextCursor: null })
  assert.equal(boundary.calls.length, beforeRead, 'known preparation rejection needs neither history search nor another native submission')
  const prepares = boundary.calls.filter(call => call.method === 'thread/managed/input').length
  const notAdmitted = await boundary.presentParticipantInput(boundary.threadId, input)
  assert.equal(notAdmitted.state, 'unavailable')
  assert.equal(boundary.calls.filter(call => call.method === 'thread/managed/input').length, prepares)
  assert.deepEqual(await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId), { result: rejected, nextCursor: null },
    'a presentation that never dispatches preparation must retain the original non-submission evidence')
  boundary.handlers.set('thread/managed/control', async () => { throw new Error('control read unavailable before input dispatch') })
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, input, { onPrepared }), /control read unavailable/)
  boundary.handlers.delete('thread/managed/control')
  assert.deepEqual(await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId), { result: rejected, nextCursor: null })
  assert.deepEqual((await boundary.readManagedParticipantState(boundary.threadId)).uncertainInputs, [])
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')).state, 'parked')
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, { ...input, text: 'Changed original notice.' }, { onPrepared }), /changed its text/)
  eligible = true
  const beforePresentation = boundary.calls.length
  const accepted = await boundary.presentParticipantInput(boundary.threadId, input, { onPrepared })
  assert.equal(accepted.state, 'accepted')
  assert.equal(prepared, 1)
  assert.equal(appended, 1)
  assert.equal(boundary.nativeHeld, true)
  assert.equal(boundary.calls.slice(beforePresentation).some(call => ['turn/start', 'turn/steer', 'turn/interrupt'].includes(call.method)), false)
  assert.deepEqual((await boundary.readManagedParticipantState(boundary.threadId)).uncertainInputs, [])
})

test('unrecognized preparation failures and append refusals retain uncertainty without stale non-submission evidence', async () => {
  const rejection = 'managed input requires held, settled tool and inference admission'
  for (const variant of ['transport', 'code', 'method', 'message', 'append'] as const) {
    const boundary = new ManagedWireBoundary(`held-input-${variant}`)
    const executionId = `input-${variant}-execution`
    await boundary.startManagedParticipant(managedRequest(executionId))
    await boundary.holdManagedParticipant(boundary.threadId)
    const locator = { version: 1 as const, threadId: boundary.threadId, executionId,
      custodyId: boundary.custodyId, deliveryId: `input-${variant}`, nativeItemId: 'original-input-item',
      sourceName: 'original.jsonl', byteOffset: 900, nextOrdinal: 15 }
    const input = { deliveryId: locator.deliveryId, text: 'Retain the unknown outcome of this exact input.' }
    boundary.handlers.set('thread/managed/input', async () => boundary.nativeError('thread/managed/input', rejection))
    assert.equal((await boundary.presentParticipantInput(boundary.threadId, input, { onPrepared: async () => undefined })).state, 'unavailable')
    boundary.handlers.set('thread/managed/input', async params => {
      if (variant === 'append' && params.action === 'prepare') return { result: { state: 'prepared', locator } }
      if (variant === 'transport') throw new Error(rejection)
      return boundary.nativeError(variant === 'method' ? 'thread/managed/control' : 'thread/managed/input',
        variant === 'message' ? 'unrecognized native preparation failure' : rejection, variant === 'code' ? -32603 : -32600)
    })
    if (variant === 'append') {
      assert.equal((await boundary.presentParticipantInput(boundary.threadId, input, { onPrepared: async () => undefined })).state, 'uncertain')
    } else {
      await assert.rejects(boundary.presentParticipantInput(boundary.threadId, input, { onPrepared: async () => undefined }))
    }
    const beforeReconcile = boundary.calls.length
    const read = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null,
      variant === 'append' ? { text: input.text, locator } : undefined)
    assert.equal(read.result.state, 'uncertain', variant)
    assert.ok(boundary.calls.length > beforeReconcile, 'the new unknown attempt cannot reuse the earlier non-submission result')
    assert.deepEqual((await boundary.readManagedParticipantState(boundary.threadId)).uncertainInputs, [input.deliveryId])
    assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')).state, 'retained_execution')
    assert.equal(boundary.calls.filter(call => call.method === 'thread/managed/input' && call.params.action === 'append').length,
      variant === 'append' ? 1 : 0, 'no automatic repeat of the input append')
  }
})

test('prepared input reconciliation cannot retain an earlier rejected preparation as non-submission proof', async () => {
  const boundary = new ManagedWireBoundary('held-input-original-reconciliation')
  await boundary.startManagedParticipant(managedRequest('original-reconciliation-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'original-reconciliation-execution',
    custodyId: boundary.custodyId, deliveryId: 'original-reconciled-input', nativeItemId: 'original-input-item',
    sourceName: 'original.jsonl', byteOffset: 900, nextOrdinal: 15 }
  const input = { deliveryId: locator.deliveryId, text: 'Preserve the independently retained original locator.' }
  boundary.handlers.set('thread/managed/input', async () => boundary.nativeError('thread/managed/input',
    'managed input requires held, settled tool and inference admission'))
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input, { onPrepared: async () => undefined })).state, 'unavailable')
  let appends = 0
  boundary.handlers.set('thread/managed/input', async params => {
    if (params.action === 'reconcile') return { result: { ...locator, clientId: locator.deliveryId, turnId: null,
      source: 'canonical_history', state: 'absent', contextApplied: null, originalAppendAbsent: true } }
    assert.equal(params.action, 'append')
    appends++
    throw new Error('reply lost after original append')
  })
  const uncertain = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null, { text: input.text, locator })
  assert.equal(uncertain.result.state, 'uncertain')
  assert.equal(appends, 1)
  assert.equal((await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId)).result.state, 'uncertain')
  assert.deepEqual((await boundary.readManagedParticipantState(boundary.threadId)).uncertainInputs, [input.deliveryId])
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')).state, 'retained_execution')
  assert.equal(appends, 1, 'loss of an original append reply cannot authorize another append')
})

test('only serialized same-custody absence completes the original prepared input', async () => {
  const boundary = new ManagedWireBoundary('held-input-unsubmitted')
  await boundary.startManagedParticipant(managedRequest('held-unsubmitted-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'held-unsubmitted-execution',
    custodyId: boundary.custodyId, deliveryId: 'prepared-but-unsubmitted', nativeItemId: 'prepared-original-item',
    sourceName: 'original.jsonl', byteOffset: 900, nextOrdinal: 15 }
  const input = { deliveryId: locator.deliveryId, text: 'Original retained owner input.' }
  let scans = 0
  let appends = 0
  boundary.handlers.set('thread/managed/input', async params => {
    assert.deepEqual(params.locator, locator)
    assert.equal(params.text, input.text)
    assert.equal(params.custodyId, locator.custodyId)
    const common = { ...locator, clientId: locator.deliveryId, turnId: null, source: 'canonical_history' }
    if (params.action === 'reconcile') {
      scans += 1
      return { result: { ...common, state: 'absent', contextApplied: null, originalAppendAbsent: scans === 2 } }
    }
    assert.equal(params.action, 'append')
    assert.equal(scans, 2)
    appends += 1
    return { result: { ...common, state: 'accepted', contextApplied: true,
      record: { byteOffset: 900, endByteOffset: 1000, ordinal: 15 } } }
  })
  assert.equal((await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null,
    { text: input.text, locator })).result.state, 'uncertain')
  assert.equal(appends, 0)
  const continued = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null,
    { text: input.text, locator })
  assert.equal(continued.result.state, 'accepted')
  assert.equal(continued.result.nativeInputId, locator.nativeItemId)
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input, { prepared: locator })).state, 'accepted')
  assert.equal(appends, 1)
  assert.equal(boundary.nativeHeld, true)
})

test('canonical receipt without current context application and changed original custody remain uncertain', async () => {
  const boundary = new ManagedWireBoundary('held-input-context')
  await boundary.startManagedParticipant(managedRequest('held-context-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'held-context-execution',
    custodyId: 'previous-physical-session', deliveryId: 'old-original-input', nativeItemId: 'original-item',
    sourceName: 'original.jsonl', byteOffset: 100, nextOrdinal: 3 }
  let reads = 0
  boundary.handlers.set('thread/managed/input', async params => {
    assert.equal(params.action, 'reconcile')
    assert.equal(params.custodyId, boundary.custodyId)
    reads += 1
    return { result: { ...locator, clientId: locator.deliveryId, turnId: null, source: 'canonical_history',
      state: reads === 1 ? 'absent' : 'accepted', contextApplied: null, originalAppendAbsent: true,
      ...(reads === 1 ? {} : { record: { byteOffset: 100, endByteOffset: 200, ordinal: 3 } }) } }
  })
  const input = { deliveryId: locator.deliveryId, text: 'An original input from the predecessor Session.' }
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input, { prepared: locator })).state, 'uncertain')
  for (let i = 0; i < 2; i += 1) {
    assert.equal((await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null,
      { text: input.text, locator })).result.state, 'uncertain')
  }
  assert.equal(boundary.calls.filter(call => call.method === 'thread/managed/input' && call.params.action === 'append').length, 0)
})

function unmaterializedHistoryMessage(threadId: string): string {
  return `thread ${threadId} is not materialized yet; thread/turns/list is unavailable before first user message`
}

test('a maintenance stop before the first bounded turn preserves the opening and submits the assignment once', async t => {
  for (const disposition of ['warm', 'cold', 'changed_input', 'existing_turn', 'uncertain'] as const) await t.test(disposition, async () => {
    const threadId = 'initial-pause-' + disposition
    const request = managedRequest('assignment-' + disposition, { mode: 'turn', initialContextText: 'Original retained scientific opening.',
      initialInput: { deliveryId: 'first-original', text: 'Check the precise candidate as the independent admitter.' } })
    const original = new ManagedWireBoundary(threadId, { onManagedParticipantIdentityMaterialized: async identity =>
      identity.activation === 'initial' ? { deferInitialActivation: true } : undefined })
    let durable = false
    original.handlers.set('thread/turns/list', async () => durable ? { result: { data: [], nextCursor: null } } :
      original.nativeError('thread/turns/list', unmaterializedHistoryMessage(threadId)))
    original.handlers.set('thread/inject_items', async params => {
      assert.ok(original.nativeHeld)
      assert.equal((params.items as any[])[0].content[0].text, request.initialContextText)
      durable = true
      return { result: {} }
    })
    await original.startManagedParticipant(request)
    const parked = await original.parkManagedParticipant(threadId, 'operator_stop')
    assert.equal(parked.state, 'parked')
    const digest = parked.participant.unsubmittedInitialTurnSha256
    assert.match(digest!, /^[a-f0-9]{64}$/)
    assert.equal(parked.participant.freshness, 'fresh')
    assert.equal(parked.participant.latestTurn, null)
    assert.equal(original.calls.some(call => call.method === 'turn/start' || call.params.action === 'release'), false)
    original.handlers.delete('thread/turns/list')
    const proof = { executionId: request.executionId, nativeThreadId: threadId, custodyId: original.custodyId,
      finalCommandSequence: 0, commands: [], closedAt: new Date().toISOString(), unsubmittedInitialTurnSha256: digest! }
    let boundary = original
    if (disposition !== 'warm') {
      boundary = new class extends ManagedWireBoundary { override get custodyId(): string { return 'second-custody-' + threadId } }(threadId, {
        onManagedParticipantIdentityMaterialized: async identity => {
          if (identity.activation === 'recover') boundary.restoreClosedManagedCustody(threadId, [proof], original.custodyId)
        },
      })
      const held = await boundary.recoverManagedParticipant(threadId, request)
      assert.equal(held.unsubmittedInitialTurnSha256, digest)
    }
    if (disposition === 'existing_turn') boundary.handlers.set('thread/turns/list', async () =>
      ({ result: { data: [{ id: 'existing-turn', status: 'completed' }], nextCursor: null } }))
    if (disposition === 'changed_input' || disposition === 'existing_turn') {
      const selected = disposition === 'changed_input' ? { ...request, initialInput: { ...request.initialInput!, text: 'Another claim.' } } : request
      await assert.rejects(boundary.resumeManagedParticipant(threadId, selected), /differs from the held native turn history/)
      assert.equal(boundary.calls.some(call => call.method === 'turn/start' || call.params.action === 'release'), false)
      return
    }
    if (disposition === 'uncertain') {
      boundary.failedMethods.add('turn/start')
      await assert.rejects(boundary.resumeManagedParticipant(threadId, request), /turn\/start unavailable/)
      const retained = await boundary.parkManagedParticipant(threadId, 'operator_stop')
      assert.equal(retained.state, 'retained_execution')
      assert.equal(retained.participant.unsubmittedInitialTurnSha256, undefined)
      assert.deepEqual(retained.participant.uncertainInputs, ['first-original'])
      return
    }
    await boundary.resumeManagedParticipant(threadId, request)
    const running = await boundary.readManagedParticipantState(threadId)
    assert.ok(running.activeTurnId)
    assert.equal(running.unsubmittedInitialTurnSha256, undefined)
    await boundary.parkManagedParticipant(threadId, 'operator_stop')
    await boundary.resumeManagedParticipant(threadId, request)
    assert.deepEqual(boundary.calls.filter(call => call.method === 'turn/start').map(call => call.params.clientUserMessageId), ['first-original'])
    assert.equal(boundary.calls.filter(call => call.method === 'thread/inject_items').length, disposition === 'warm' ? 1 : 0)
  })
})

test('a newly created held identity has fresh empty state before native history materializes', async () => {
  let boundary!: ManagedWireBoundary
  let inspected = false
  boundary = new ManagedWireBoundary('initial-unmaterialized', {
    onManagedParticipantIdentityMaterialized: async identity => {
      assert.equal(identity.activation, 'initial')
      const state = await boundary.readManagedParticipantState(identity.threadId)
      assert.equal(state.freshness, 'fresh')
      assert.deepEqual(state.readErrors, [])
      assert.equal(state.activeTurnId, null)
      assert.equal(state.latestTurn, null)
      assert.equal(state.goal, null)
      assert.equal(state.control?.held, true)
      assert.equal(state.control?.commandSequence, 0)
      assert.deepEqual(state.commands, [])
      assert.equal(boundary.calls.some(call => ['thread/goal/set', 'thread/inject_items', 'turn/start'].includes(call.method)), false)
      inspected = true
    },
  })
  boundary.handlers.set('thread/turns/list', () => boundary.nativeError('thread/turns/list', unmaterializedHistoryMessage(boundary.threadId)))
  await boundary.startManagedParticipant(managedRequest())
  assert.equal(inspected, true)
  // The identical unavailable-page error is no longer an empty-history proof
  // once the initial binding callback has ended and activation has occurred.
  const active = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(active.freshness, 'partial')
  assert.deepEqual(active.readErrors, [{ source: 'thread', reason: unmaterializedHistoryMessage(boundary.threadId) }])
})

test('initial empty-history recognition requires its exact native error and independent fresh custody', async t => {
  const cases = [
    'wrong_thread', 'wrong_method', 'wrong_code', 'plain_error',
    'metadata_unavailable', 'goal_unavailable', 'control_unavailable', 'census_unavailable', 'not_held', 'existing_goal',
  ] as const
  for (const kind of cases) await t.test(kind, async () => {
    let boundary!: ManagedWireBoundary
    boundary = new ManagedWireBoundary('initial-' + kind, {
      onManagedParticipantIdentityMaterialized: async identity => {
        const failures: Partial<Record<typeof kind, string>> = {
          metadata_unavailable: 'thread/read', goal_unavailable: 'thread/goal/get',
          control_unavailable: 'thread/managed/control', census_unavailable: 'thread/managed/commands',
        }
        const failedMethod = failures[kind]
        if (failedMethod) boundary.failedMethods.add(failedMethod)
        if (kind === 'not_held') boundary.nativeHeld = false
        if (kind === 'existing_goal') boundary.goal = { threadId: boundary.threadId,
          objective: managedRequest().objective, status: 'paused', tokensUsed: 0,
          timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 }
        try {
          const state = await boundary.readManagedParticipantState(identity.threadId)
          assert.equal(state.freshness, 'partial')
          assert.equal(state.readErrors.some(item => item.source === 'thread'), true)
        } finally {
          if (failedMethod) boundary.failedMethods.delete(failedMethod)
          boundary.nativeHeld = true
          boundary.goal = null
        }
      },
    })
    boundary.handlers.set('thread/turns/list', () => {
      const message = unmaterializedHistoryMessage(kind === 'wrong_thread' ? 'another-thread' : boundary.threadId)
      if (kind === 'plain_error') return Promise.reject(new Error(message))
      return boundary.nativeError(kind === 'wrong_method' ? 'thread/read' : 'thread/turns/list',
        message, kind === 'wrong_code' ? -32603 : -32600)
    })
    await boundary.startManagedParticipant(managedRequest())
  })
})

test('recovering an existing empty-looking thread never infers missing history from initial-state rules', async () => {
  let boundary!: ManagedWireBoundary
  let inspected = false
  boundary = new ManagedWireBoundary('recovered-unmaterialized', {
    onManagedParticipantIdentityMaterialized: async identity => {
      assert.equal(identity.activation, 'recover')
      const state = await boundary.readManagedParticipantState(identity.threadId)
      assert.equal(state.freshness, 'partial')
      assert.deepEqual(state.readErrors, [{ source: 'thread', reason: unmaterializedHistoryMessage(identity.threadId) }])
      inspected = true
    },
  })
  boundary.handlers.set('thread/turns/list', () => boundary.nativeError('thread/turns/list', unmaterializedHistoryMessage(boundary.threadId)))
  const recovered = await boundary.recoverManagedParticipant(boundary.threadId, managedRequest())
  assert.equal(inspected, true)
  assert.equal(recovered.freshness, 'partial')
  assert.equal(recovered.goal, null)
  assert.equal(recovered.control?.held, true)
})

test('fresh and failed state reads preserve their different evidential meanings', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  const fresh = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(fresh.freshness, 'fresh')
  assert.equal(fresh.executionId, 'execution-a')
  assert.equal(fresh.activeTurnId, boundary.activeTurnId)
  assert.deepEqual(fresh.readErrors, [])
  assert.ok(boundary.calls.some((call) => call.method === 'thread/turns/list' &&
    call.params.threadId === boundary.threadId && call.params.limit === 1 && call.params.sortDirection === 'desc'))
  boundary.failedMethods.add('thread/read')
  const partial = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(partial.freshness, 'partial')
  assert.ok(partial.readErrors.some((error) => error.source === 'thread'))
  assert.equal(partial.activeTurnId, fresh.activeTurnId)
  boundary.failedMethods.add('thread/goal/get')
  boundary.failedMethods.add('thread/managed/control')
  const commandOnly = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(commandOnly.freshness, 'partial', 'fresh native command custody is independent of the other three failed reads')
  assert.equal(commandOnly.readErrors.length, 3)
  assert.equal(commandOnly.readErrors.some(error => error.source === 'commands'), false)
  boundary.failedMethods.add('thread/managed/commands')
  const cached = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(cached.freshness, 'cached')
  assert.equal(cached.readErrors.length, 4)
  assert.equal(cached.control, null)
  assert.equal(cached.goal?.objective, fresh.goal?.objective)
})

async function verifyNativeStartupRefusal(refused: typeof ARGUMENT_LIST_STARTUP_FAILURE,
  nativeExecutableSha256: string = NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256, expectedCliVersion = '0.169.0') {
  const policy = { ...POLICY, expectedCliVersion, nativeExecutableSha256 }
  const boundary = new ManagedWireBoundary('refusal', { goalPolicy: policy })
  await boundary.startManagedParticipant(managedRequest('refusal-execution'))
  const turnId = boundary.activeTurnId!
  const observe = (item: Record<string, unknown>, method = 'item/completed') =>
    boundary.deliver({ method, params: { threadId: boundary.threadId, turnId, item } })
  await observe(refused)
  const held = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(held.state, 'parked')
  assert.deepEqual(held.participant.commands, [
    { itemId: 'refused', turnId, status: 'failed', processId: null, exitCode: -1, descendantStatus: 'settled' },
  ])
  assert.equal(held.participant.control?.commandSequence, 0)

  for (const [id, different] of Object.entries({
    launched: { processId: '71' }, shell: { source: 'agent' }, timeout: { exitCode: 124 },
    interrupted: { status: 'interrupted' }, delayed: { durationMs: 1 }, missing: { processId: undefined },
    decorated: { aggregatedOutput: refused.aggregatedOutput + '\n' },
    denied: { aggregatedOutput: 'Failed to create unified exec process: Permission denied (os error 13)' },
  })) await observe({ ...refused, id, ...different })
  await observe({ ...refused, id: 'started-only' }, 'item/started')
  boundary.pages.set('prior-history', { data: [{ turnId, item: { ...refused, id: 'older-custody' } }],
    nextCursor: null, backwardsCursor: null })
  await boundary.listManagedParticipantItems(boundary.threadId, { cursor: 'prior-history' })
  const ambiguous = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(ambiguous.state, 'retained_execution')
  assert.equal(ambiguous.participant.commands.length, 11)
  assert.deepEqual(ambiguous.participant.commands.filter(c => c.descendantStatus === 'settled').map(c => c.itemId), ['refused'])

  const unknownProducer = new ManagedWireBoundary('unqualified-native')
  await unknownProducer.startManagedParticipant(managedRequest())
  await unknownProducer.deliver({ method: 'item/completed', params: {
    threadId: unknownProducer.threadId, turnId: unknownProducer.activeTurnId, item: refused,
  } })
  assert.equal((await unknownProducer.parkManagedParticipant(unknownProducer.threadId, 'operator_stop')).state, 'retained_execution')

  // A later actual registration contradicting a no-process result prevents parking.
  boundary.nativeCommands.push({ commandSequence: 1, itemId: 'refused', turnId, processId: '72',
    cwd: boundary.workspace, status: 'running', exitCode: null, descendantStatus: 'unestablished', sourceCommandMatches: null })
  const contradicted = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(contradicted.commandCoverage, 'recovered_partial')
  assert.ok(contradicted.readErrors.some(error => error.source === 'commands'))
}

test('native command custody preserves genuine pre-exec E2BIG failures and rejects ambiguous lookalikes', () =>
  verifyNativeStartupRefusal(ARGUMENT_LIST_STARTUP_FAILURE))

test('NUL launch failure requires the exact producer, original completion and exact native display', async () => {
  for (const { version, sha256 } of NATIVE_NUL_STARTUP_REFUSAL_PRODUCERS) {
    await verifyNativeStartupRefusal(NUL_STARTUP_FAILURE, sha256, version)
  }
  for (const [expectedCliVersion, nativeExecutableSha256, qualified] of [
    ['0.177.2', NATIVE_NUL_STARTUP_REFUSAL_EXECUTABLE_SHA256, true],
    ['0.177.4', NATIVE_NUL_STARTUP_REFUSAL_EXECUTABLE_SHA256, false],
    ['0.177.4', 'f'.repeat(64), false],
  ] as const) {
    const boundary = new ManagedWireBoundary('nul-refusal', { goalPolicy: {
      ...POLICY, expectedCliVersion, nativeExecutableSha256, nativeStartupRefusalQualified: true,
    } })
    await boundary.startManagedParticipant(managedRequest())
    const turnId = boundary.activeTurnId!
    const observe = (item: Record<string, unknown>) =>
      boundary.deliver({ method: 'item/completed', params: { threadId: boundary.threadId, turnId, item } })
    if (!qualified) await observe(NUL_STARTUP_FAILURE)
    for (const [id, command] of Object.entries({ absent: undefined, escaped: 'printf a\\0b', plain: 'printf ok',
      literal: 'printf a\0b', canonicalArray: ['/bin/sh', '-c', 'printf a\0b'] })) await observe({ ...NUL_STARTUP_FAILURE, id, command })
    const command = "printf '%s' '" + NUL_STARTUP_FAILURE.aggregatedOutput + "'; exit 1"
    await observe({ ...NUL_STARTUP_FAILURE, id: 'shell', command, processId: '71', exitCode: 1 })
    boundary.nativeCommands.push({ commandSequence: 1, itemId: 'shell', turnId, processId: '71',
      cwd: boundary.workspace, status: 'failed', exitCode: 1, descendantStatus: 'unestablished', sourceCommandMatches: null })
    const held = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
    assert.equal(held.state, 'retained_execution')
    assert.equal(held.participant.control?.commandSequence, 1)
    assert.ok(held.participant.commands.every(item => item.descendantStatus === 'unestablished'))
    assert.equal(held.participant.commands.find(item => item.itemId === 'shell')?.processId, '71')
  }
})

test('the qualified BSD producer settles its original E2BIG but retains ENOENT', async () => {
  await verifyNativeStartupRefusal(ARGUMENT_LIST_STARTUP_FAILURE, BSD_NATIVE_SHA256)
  const boundary = new ManagedWireBoundary('bsd-enoent', { goalPolicy: {
    ...POLICY, expectedCliVersion: '0.169.0', nativeExecutableSha256: BSD_NATIVE_SHA256,
  } })
  await boundary.startManagedParticipant(managedRequest())
  await boundary.deliver({ method: 'item/completed', params: {
    threadId: boundary.threadId, turnId: boundary.activeTurnId, item: { ...ARGUMENT_LIST_STARTUP_FAILURE,
      aggregatedOutput: 'Failed to create unified exec process: No such file or directory (os error 2)' },
  } })
  const parked = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(parked.state, 'retained_execution')
  assert.equal(parked.participant.commands[0]?.descendantStatus, 'unestablished')
})

test('native command custody preserves genuine pre-exec ENOENT failures and rejects ambiguous lookalikes', () =>
  verifyNativeStartupRefusal({ ...ARGUMENT_LIST_STARTUP_FAILURE,
    aggregatedOutput: 'Failed to create unified exec process: No such file or directory (os error 2)' }))

test('live verified Codex binary and release-qualified policy settle all kernel pre-exec startup refusals while rejecting lookalikes', async () => {
  const preExecDiagnostics = [
    'Failed to create unified exec process: Argument list too long (os error 7)',
    'Failed to create unified exec process: No such file or directory (os error 2)',
    'Failed to create unified exec process: Not a directory (os error 20)',
    'Failed to create unified exec process: Permission denied (os error 13)',
    'Failed to create unified exec process: File name too long (os error 36)',
    'Failed to create unified exec process: Exec format error (os error 8)',
  ]
  const policies = [
    { ...POLICY, expectedCliVersion: '0.169.0', nativeExecutableSha256: NATIVE_PRE_EXEC_STARTUP_REFUSAL_EXECUTABLE_SHA256 },
    { ...POLICY, expectedCliVersion: '0.169.0', nativeExecutableSha256: 'f'.repeat(64), nativeStartupRefusalQualified: true },
  ]
  for (const [policyIndex, policy] of policies.entries()) {
    const boundary = new ManagedWireBoundary(`pre-exec-qualified-${policyIndex}`, { goalPolicy: policy })
    await boundary.startManagedParticipant(managedRequest(`pre-exec-execution-${policyIndex}`))
    const turnId = boundary.activeTurnId!
    const observe = (item: Record<string, unknown>, method = 'item/completed') =>
      boundary.deliver({ method, params: { threadId: boundary.threadId, turnId, item } })
    for (const [idx, diagnostic] of preExecDiagnostics.entries()) {
      await observe({ ...ARGUMENT_LIST_STARTUP_FAILURE, id: `refused-${idx}`, aggregatedOutput: diagnostic })
    }
    const parked = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
    assert.equal(parked.state, 'parked')
    assert.equal(parked.participant.commands.length, preExecDiagnostics.length)
    assert.ok(parked.participant.commands.every(cmd => cmd.descendantStatus === 'settled' && cmd.processId === null))

    // Non-null processId, unknown errno, durationMs !== 0, and historyPage must still remain unestablished!
    for (const [id, bad] of Object.entries({
      launched: { processId: '88' },
      unknownErrno: { aggregatedOutput: 'Failed to create unified exec process: Too many open files (os error 24)' },
      delayed: { durationMs: 1 },
      exitZero: { exitCode: 0 },
      wrongSource: { source: 'agent' },
    })) await observe({ ...ARGUMENT_LIST_STARTUP_FAILURE, id, ...bad })
    boundary.pages.set('prior-history', {
      data: [{ turnId, item: { ...ARGUMENT_LIST_STARTUP_FAILURE, id: 'from-history-page' } }],
      nextCursor: null, backwardsCursor: null,
    })
    await boundary.listManagedParticipantItems(boundary.threadId, { cursor: 'prior-history' })
    const held = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
    assert.equal(held.state, 'retained_execution')
    assert.deepEqual(
      held.participant.commands.filter(c => c.descendantStatus === 'settled').map(c => c.itemId),
      preExecDiagnostics.map((_, idx) => `refused-${idx}`),
    )
  }
})

test('original command control retains uncertainty and reconciles the native operation without repeating stdin', async () => {
  const boundary = new ManagedWireBoundary('command-custody')
  await boundary.startManagedParticipant(managedRequest('command-custody-execution'))
  const turnId = boundary.activeTurnId!
  await boundary.deliver({ method: 'item/started', params: { threadId: boundary.threadId, turnId,
    item: { type: 'commandExecution', id: 'command-item', processId: '42', status: 'inProgress' } } })
  await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  let writes = 0
  boundary.handlers.set('thread/managed/command', async params => {
    assert.equal(params.executionId, 'command-custody-execution')
    if (params.action === 'write') {
      assert.equal(params.itemId, 'command-item')
      assert.equal(params.processId, '42')
      writes += 1
      throw new Error('native reply lost after accepted stdin')
    }
    assert.equal(params.action, 'readOperation')
    assert.equal(params.itemId, undefined)
    assert.equal(params.processId, undefined)
    return { result: { executionId: 'command-custody-execution', custodyId: boundary.custodyId, operationId: params.operationId, state: 'completed',
      result: { itemId: 'command-item', turnId, processId: '42', output: 'saved checkpoint\n', totalOutputBytes: 17,
        omittedOutputBytes: 0, outputScope: 'retained_head_tail_snapshot', snapshotMode: 'operation',
        descendantStatus: 'unestablished', exited: false, exitCode: null, controlApplied: true, sourceCommandMatches: null } } }
  })
  const identity = { operationId: 'checkpoint-input', itemId: 'command-item', processId: '42', custodyId: boundary.custodyId }
  const unknown = await boundary.controlManagedCommand(boundary.threadId, { ...identity, action: 'write', chars: 'checkpoint\n' })
  assert.equal(unknown.state, 'uncertain')
  const reconciled = await boundary.controlManagedCommand(boundary.threadId, { ...identity, action: 'readOperation' })
  assert.equal(reconciled.state, 'completed')
  assert.equal(reconciled.result?.output, 'saved checkpoint\n')
  assert.equal(reconciled.result?.exited, false)
  assert.equal(writes, 1)
  assert.equal(boundary.calls.some(entry => entry.method === 'command/exec' || entry.method === 'turn/interrupt'), false)
})

test('a drained held turn parks without claiming completion and resumes its original Session', async () => {
  const boundary = new ManagedWireBoundary('held-continuation')
  const request = managedRequest('held-continuation-execution')
  await boundary.startManagedParticipant(request)
  const originalTurn = boundary.activeTurnId
  const parked = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(parked.state, 'parked')
  assert.equal(parked.participant.control?.held, true)
  assert.equal(parked.participant.activeTurnId, originalTurn)
  assert.equal(parked.participant.latestTurn?.status, 'inProgress')
  await boundary.resumeManagedParticipant(boundary.threadId, request)
  const continued = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(continued.activeTurnId, originalTurn)
  assert.equal(continued.control?.held, false)
  assert.equal(continued.lifecycle, 'active')
  assert.equal(boundary.calls.filter(entry => entry.method === 'thread/start').length, 1)
  assert.equal(boundary.calls.some(entry => entry.method === 'thread/resume' || entry.method === 'turn/interrupt'), false)
})

test('retained materialization with no Goal recovers without replacing its native root', async () => {
  let first = true
  const boundary = new ManagedWireBoundary('unactivated-root', { onManagedParticipantIdentityMaterialized: async () => {
    if (first) { first = false; throw new Error('binding acknowledgement interrupted') }
  } })
  const request = managedRequest('unactivated-execution')
  await assert.rejects(boundary.startManagedParticipant(request), /binding acknowledgement interrupted/)
  assert.equal(boundary.goal, null)
  assert.equal(boundary.nativeHeld, true)
  await boundary.resumeManagedParticipant(boundary.threadId, request)
  assert.equal((await boundary.readManagedParticipantState(boundary.threadId)).goal?.objective, request.objective)
  assert.equal(boundary.calls.filter(entry => entry.method === 'thread/start').length, 1)
  assert.equal(boundary.calls.some(entry => entry.method === 'thread/resume' || entry.method === 'turn/interrupt'), false)
})

test('cancelled retained resume is held after its dispatched release reply', async () => {
  const boundary = new ManagedWireBoundary('cancel-resume')
  const request = managedRequest('cancel-resume-execution')
  await boundary.startManagedParticipant(request)
  const originalTurn = boundary.activeTurnId
  await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  const controller = new AbortController()
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'release') {
      boundary.nativeHeld = false
      controller.abort()
      boundary.handlers.delete('thread/managed/control')
    }
    return { result: { executionId: request.executionId, custodyId: boundary.custodyId, commandSequence: 0, held: boundary.nativeHeld, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
      activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 } }
  })
  await assert.rejects(boundary.resumeManagedParticipant(boundary.threadId, request, controller.signal))
  const held = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(held.freshness, 'fresh')
  assert.equal(held.control?.held, true)
  assert.equal(held.goal?.status, 'paused')
  assert.equal(held.activeTurnId, originalTurn)
  assert.equal((await boundary.getThreadGoal(boundary.threadId))?.status, 'paused')
  assert.equal(boundary.calls.some(entry => entry.method === 'turn/interrupt'), false)
})

test('historical command receipts cannot erase later settlement and native ambiguity remains uncertainty', async () => {
  const boundary = new ManagedWireBoundary('receipt-state')
  await boundary.startManagedParticipant(managedRequest('receipt-execution'))
  const turnId = boundary.activeTurnId!
  await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  const identity = { itemId: 'receipt-command', processId: '51', custodyId: boundary.custodyId }
  boundary.handlers.set('thread/managed/command', async params => {
    if (params.operationId === 'uncertain-operation') return { result: { executionId: 'receipt-execution', custodyId: boundary.custodyId,
      operationId: params.operationId, state: 'pending', reason: 'pipe reply failed after possible acceptance' } }
    const historical = params.operationId === 'old-operation'
    const failed = params.operationId === 'failed-operation'
    return { result: { executionId: 'receipt-execution', custodyId: boundary.custodyId, operationId: params.operationId, state: 'completed', result: {
      ...identity, turnId, output: '', totalOutputBytes: 0, omittedOutputBytes: 0,
      outputScope: 'retained_head_tail_snapshot', snapshotMode: historical ? 'operation' : 'current',
      descendantStatus: historical ? 'unestablished' : 'settled', exited: !historical, exitCode: historical ? null : 0,
      controlApplied: false, sourceCommandMatches: null, ...(failed ? { error: 'original command is no longer writable' } : {}),
    } } }
  })
  await boundary.controlManagedCommand(boundary.threadId, { ...identity, operationId: 'terminal-poll', action: 'poll' })
  await boundary.controlManagedCommand(boundary.threadId, { ...identity, operationId: 'old-operation', action: 'readOperation' })
  const observed = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(observed.commands[0]?.status, 'completed')
  assert.equal(observed.commands[0]?.descendantStatus, 'settled')
  const uncertain = await boundary.controlManagedCommand(boundary.threadId, { ...identity, operationId: 'uncertain-operation', action: 'readOperation' })
  assert.equal(uncertain.state, 'uncertain')
  assert.equal(uncertain.reason, 'native_command_outcome_unknown')
  const failed = await boundary.controlManagedCommand(boundary.threadId, { ...identity, operationId: 'failed-operation', action: 'write', chars: 'x' })
  assert.equal(failed.state, 'completed')
  assert.equal(failed.result?.controlApplied, false)
  assert.equal(failed.result?.error, 'native_command_control_failed')
})

test('registration admission excludes only its actual callback and non-terminating cell lineage', () => {
  const control: ManagedParticipantControl = { executionId: 'registration-execution', custodyId: 'registration-custody',
    commandSequence: 0, held: true, admittedTools: 2, unresolvedCodeModeExecutions: [], activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
    admittedToolCalls: [
      { turnId: 'turn', callId: 'callback', toolName: 'rh_mission_calculation', handler: 'dynamic', sourceCellId: 'cell' },
      { turnId: 'turn', callId: 'wrapper', toolName: 'exec', handler: 'code_mode_execute', cellId: 'cell' },
    ] }
  const caller = { turnId: 'turn', callId: 'callback' }
  assert.equal(managedRegistrationAdmissionReady(control, caller), true)
  assert.equal(managedRegistrationAdmissionReady({ ...control, held: false }, caller), false)
  assert.equal(managedRegistrationAdmissionReady(control, { ...caller, callId: 'wrong-callback' }), false)
  assert.equal(managedRegistrationAdmissionReady({ ...control, admittedTools: 3, admittedToolCalls: [
    ...control.admittedToolCalls, { turnId: 'turn', callId: 'other-command', toolName: 'exec_command', handler: 'other' },
  ] }, caller), false)
  const waiting: ManagedParticipantControl = { ...control, admittedToolCalls: [control.admittedToolCalls[0]!,
    { turnId: 'turn', callId: 'waiter', toolName: 'wait', handler: 'code_mode_wait', cellId: 'cell', terminatesCell: false }] }
  assert.equal(managedRegistrationAdmissionReady(waiting, caller), true)
  assert.equal(managedRegistrationAdmissionReady({ ...waiting, admittedToolCalls: [waiting.admittedToolCalls[0]!,
    { ...waiting.admittedToolCalls[1]!, terminatesCell: true }] }, caller), false)
})

test('history inspection exposes one actual page and exact continuation without broadening the request', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  const page: Page = {
    data: [{ turnId: 'historical-turn', item: { type: 'agentMessage', id: 'message-7', text: 'The restriction remains conditional.' } }],
    nextCursor: 'next-native-page', backwardsCursor: 'previous-native-page',
  }
  boundary.pages.set('selected-native-page', page)
  const actual = await boundary.listManagedParticipantItems(boundary.threadId, {
    cursor: 'selected-native-page', limit: 3, turnId: 'historical-turn', sortDirection: 'asc',
  })
  assert.deepEqual(actual, page)
  const call = boundary.calls.at(-1)!
  assert.equal(call.method, 'thread/items/list')
  assert.deepEqual(call.params, {
    threadId: boundary.threadId, cursor: 'selected-native-page', limit: 3,
    turnId: 'historical-turn', sortDirection: 'asc',
  })
  const count = boundary.calls.length
  await assert.rejects(boundary.listManagedParticipantItems('another-boundary-thread'))
  assert.equal(boundary.calls.length, count)
})

test('trusted closed custody restores only historical settlement without granting new Session source or control', async () => {
  const command = { itemId: 'old-command', turnId: 'old-turn', processId: '42', status: 'completed', exitCode: 0,
    descendantStatus: 'settled' as const }
  const proof = { custodyId: 'closed-original-session', executionId: 'restored-execution', nativeThreadId: 'restored-native',
    closedAt: '2026-10-29T00:00:00Z', finalCommandSequence: 1, commands: [command] }
  const boundary: ManagedWireBoundary = new ManagedWireBoundary('restored-native', {
    onManagedParticipantIdentityMaterialized: async (): Promise<void> => {
      boundary.restoreClosedManagedCustody(boundary.threadId, [proof], proof.custodyId)
    },
  })
  await boundary.resumeManagedParticipant(boundary.threadId, managedRequest('restored-execution'))
  boundary.pages.set('', { data: [{ turnId: command.turnId, item: { ...command, id: command.itemId, type: 'commandExecution' } }],
    nextCursor: null, backwardsCursor: null })
  await boundary.listManagedParticipantItems(boundary.threadId)
  const state = await boundary.readManagedParticipantState(boundary.threadId)
  assert.deepEqual(state.commands, [command])
  assert.equal(state.commandCoverage, 'closed_custody')
  assert.notEqual(state.control?.custodyId, proof.custodyId)
  const before = boundary.calls.length
  await assert.rejects(boundary.controlManagedCommand(boundary.threadId, { operationId: 'old-source', action: 'poll',
    itemId: command.itemId, processId: command.processId, expectedSourceCommand: 'old original command' }), /closed historical/)
  assert.equal(boundary.calls.length, before)
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [{ ...proof, custodyId: boundary.custodyId }]))
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [proof], 'different-prior-session'))
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [{ ...proof, commands: [
    { ...command, itemId: 'unknown-command', descendantStatus: 'unestablished' },
  ] }]))
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [{ ...proof, commands: [
    { ...command, itemId: 'declined-with-process', status: 'declined', descendantStatus: 'unestablished' },
  ] }]))
  assert.deepEqual((await boundary.readManagedParticipantState(boundary.threadId)).commands, [command])
})

test('cold custody preserves the registered exit and accepts only its qualified canonical startup history', async () => {
  const command = { itemId: 'exec-staging', turnId: 'historical-helper-turn', processId: '41041', status: 'failed',
    exitCode: 137, descendantStatus: 'settled' as const, canonicalStartupFailureSha256: '3'.repeat(64) }
  const item = { type: 'commandExecution', id: command.itemId, processId: command.processId,
    source: 'unifiedExecStartup', status: 'failed', exitCode: -1 }
  const proof = { custodyId: 'original-helper-custody', executionId: 'contained-execution', nativeThreadId: 'cold-helper',
    closedAt: '2026-11-26T20:00:00Z', finalCommandSequence: 1, commands: [command] }
  async function fresh() {
    const boundary = new ManagedWireBoundary(proof.nativeThreadId)
    await boundary.resumeManagedParticipant(proof.nativeThreadId, managedRequest(proof.executionId))
    return boundary
  }
  function page(boundary: ManagedWireBoundary, observed: Record<string, unknown>, turnId = command.turnId) {
    boundary.pages.set('', { data: [{ turnId, item: observed }], nextCursor: null, backwardsCursor: null })
    return boundary.listManagedParticipantItems(boundary.threadId)
  }
  for (const historyFirst of [true, false]) {
    const boundary = await fresh()
    if (historyFirst) await page(boundary, item)
    boundary.restoreClosedManagedCustody(boundary.threadId, [proof], proof.custodyId)
    assert.equal((await page(boundary, item)).data[0]?.item.exitCode, -1)
    assert.deepEqual((await boundary.readManagedParticipantState(boundary.threadId)).commands, [command])
    assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [
      { ...proof, commands: [{ ...command, canonicalStartupFailureSha256: '4'.repeat(64) }] }]), /conflicting original source/)
    await assert.rejects(boundary.controlManagedCommand(boundary.threadId, { operationId: 'forbidden', action: 'poll',
      itemId: command.itemId, processId: command.processId }), /does not grant native Session control/)
    await assert.rejects(page(boundary, { ...item, exitCode: 1 }), /contradicts its closed custody/)
    await assert.rejects(page(boundary, { ...item, source: 'agent' }), /contradicts its closed custody/)
    await assert.rejects(page(boundary, { ...item, processId: 'different' }), /contradicts its original identity/)
    await assert.rejects(page(boundary, item, 'different'), /contradicts its original identity/)
    await assert.rejects(boundary.deliver({ method: 'item/completed', params: {
      threadId: boundary.threadId, turnId: command.turnId, item } }), /contradicts its closed custody/)
  }
  const ordinary = await fresh()
  await page(ordinary, item)
  const { canonicalStartupFailureSha256: _omitted, ...unqualified } = command
  assert.throws(() => ordinary.restoreClosedManagedCustody(ordinary.threadId, [{ ...proof, commands: [unqualified] }]),
    /contradicts a retained command/)
  const different = await fresh()
  await page(different, { ...item, source: 'agent' })
  assert.throws(() => different.restoreClosedManagedCustody(different.threadId, [proof]), /contradicts a retained command/)
})

test('physical exit preserves missing registration history across cold restore and admits only current Session commands', async () => {
  const request = managedRequest('crash-execution'), boundary = new ManagedWireBoundary('crash-original-root')
  await boundary.recoverManagedParticipant(boundary.threadId, request)
  const identity = { executionId: request.executionId, nativeThreadId: boundary.threadId, closedAt: '2026-11-26T23:40:39Z' }
  const lost = { ...identity, custodyId: 'crashed', finalCommandSequence: null, commands: [],
    lostSession: { basis: 'physical_process_exit' as const, evidenceSha256: 'e'.repeat(64) } }
  const good = { itemId: 'earlier-verified', turnId: 'earlier-turn', processId: '11', exitCode: 0,
    status: 'completed', descendantStatus: 'settled' as const }
  const known = { ...identity, custodyId: 'earlier', finalCommandSequence: 1, commands: [good] }
  const pageOnly = { turnId: 'crash-turn', item: { type: 'commandExecution', id: 'unverified-item', processId: '41041',
    status: 'failed', exitCode: -1, source: 'unifiedExecStartup' } }
  const oldPage = async () => {
    boundary.pages.set('', { data: [pageOnly], nextCursor: null, backwardsCursor: null })
    assert.deepEqual((await boundary.listManagedParticipantItems(boundary.threadId)).data, [pageOnly])
  }
  await oldPage()
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId,
    [{ ...lost, lostSession: { ...lost.lostSession, evidenceSha256: 'bad' } }], lost.custodyId))
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [{ ...lost, finalCommandSequence: 0 }], lost.custodyId))
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [{ ...lost, commands: [good] }], lost.custodyId))
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [known], lost.custodyId))
  boundary.restoreClosedManagedCustody(boundary.threadId, [known, lost], lost.custodyId)
  await oldPage()
  const held = await boundary.readManagedParticipantState(boundary.threadId)
  assert.deepEqual(held.commands, [good])
  assert.equal(held.commandCoverage, 'connection_lifetime')
  assert.equal(held.control?.held, true)
  assert.equal(held.control?.commandSequence, 0)
  assert.throws(() => boundary.restoreClosedManagedCustody(boundary.threadId, [
    { ...lost, lostSession: { ...lost.lostSession, evidenceSha256: 'd'.repeat(64) } }], lost.custodyId))
  const oldSelector = { operationId: 'no-replay', itemId: pageOnly.item.id, processId: pageOnly.item.processId, action: 'poll' as const }
  await assert.rejects(boundary.controlManagedCommand(boundary.threadId, { ...oldSelector, custodyId: lost.custodyId }), /historical Session/)
  await assert.rejects(boundary.controlManagedCommand(boundary.threadId, oldSelector), /no registration in the current Session/)
  assert.equal(boundary.calls.some(call => call.method === 'thread/managed/command'), false)
  // Same opaque process number in a later real registration cannot connect the old item to it.
  boundary.nativeCommands.push({ commandSequence: 1, itemId: 'new-current', turnId: 'new-turn', processId: pageOnly.item.processId,
    cwd: boundary.workspace, status: 'completed', exitCode: 0, descendantStatus: 'settled', sourceCommandMatches: null })
  await boundary.listManagedCommands(boundary.threadId, { custodyId: boundary.custodyId, afterCommandSequence: 0 })
  await assert.rejects(boundary.controlManagedCommand(boundary.threadId, oldSelector), /no registration in the current Session/)
  await oldPage()
  const result = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(result.control?.commandSequence, 1)
  assert.equal(result.commands.length, 2)
  assert.equal(result.commands.find(command => command.itemId === 'new-current')?.descendantStatus, 'settled')
  assert.deepEqual(await boundary.captureManagedCommandScope(boundary.threadId), {
    executionId: request.executionId, custodyId: boundary.custodyId, commandSequence: 1 })
  // A subsequent ordinary stop/restore may prove the new interval. The earlier unknown stays unknown.
  const next = new ManagedWireBoundary(boundary.threadId, { onManagedParticipantIdentityMaterialized: async () => undefined })
  await next.recoverManagedParticipant(next.threadId, request)
  const newer = { ...known, custodyId: 'last-normal', commands: result.commands.filter(c => c.itemId === 'new-current') }
  next.restoreClosedManagedCustody(next.threadId, [known, lost, newer], newer.custodyId)
  const again = await next.readManagedParticipantState(next.threadId)
  assert.equal(again.commandCoverage, 'connection_lifetime')
  assert.deepEqual(again.commands, result.commands)

  // Native graph recovery can also reveal a helper that was created after the
  // Host's last inventory. Its original command rows remain readable as history.
  const helper = { threadId: 'rediscovered-after-crash', parentThreadId: next.threadId, custodyId: 'current-child' }
  Object.assign(next, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  next.handlers.set('thread/managed/control', async params => ({ result: {
    executionId: request.executionId, custodyId: params.threadId === next.threadId ? next.custodyId : helper.custodyId,
    held: true, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
    activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
    ...(params.threadId === next.threadId ? { helpersCoverage: 'current_family_incarnation', helperGeneration: 1,
      helperMembers: [helper], familyAdmittedTools: 0, familyActiveInference: 0,
      familyWaitingInference: 0, familyActiveOwnerOperations: 0 } : {}),
  } }))
  await next.holdManagedParticipant(next.threadId)
  next.pages.set('', { data: [pageOnly], nextCursor: null, backwardsCursor: null })
  assert.deepEqual((await next.listManagedParticipantItems(helper.threadId)).data, [pageOnly])
  next.handlers.set('thread/managed/commands', async params => ({ result: { executionId: request.executionId,
    custodyId: params.custodyId, afterCommandSequence: 0, throughCommandSequence: 0,
    nextAfterCommandSequence: 0, hasMore: false, commands: [] } }))
  await assert.rejects(next.controlManagedCommand(helper.threadId, oldSelector), /no registration in the current Session/)
})

test('original command census discovers missing display rows and holds one exact paginated registration interval', async () => {
  const boundary = new ManagedWireBoundary('owner-census')
  await boundary.startManagedParticipant(managedRequest('census-execution'))
  const turnId = boundary.activeTurnId!
  await assert.rejects(boundary.captureManagedCommandScope(boundary.threadId), /held native admission/)
  await boundary.holdManagedParticipant(boundary.threadId)
  assert.deepEqual(await boundary.captureManagedCommandScope(boundary.threadId), {
    executionId: 'census-execution', custodyId: boundary.custodyId, commandSequence: 0,
  })
  const command = (sequence: number): ManagedParticipantRegisteredCommand => ({
    commandSequence: sequence, itemId: 'original-' + sequence, turnId, processId: String(sequence),
    cwd: boundary.workspace, status: 'running', exitCode: null, descendantStatus: 'unestablished', sourceCommandMatches: null,
  })
  boundary.nativeCommands.push(command(1), command(2), command(3))
  const first = await boundary.listManagedCommands(boundary.threadId, { custodyId: boundary.custodyId, afterCommandSequence: 0, limit: 1 })
  assert.equal(first.throughCommandSequence, 3)
  assert.equal(first.nextAfterCommandSequence, 1)
  assert.equal(first.hasMore, true)
  boundary.nativeCommands.push(command(4))
  const second = await boundary.listManagedCommands(boundary.threadId, { custodyId: boundary.custodyId,
    afterCommandSequence: first.nextAfterCommandSequence, throughCommandSequence: first.throughCommandSequence, limit: 2 })
  assert.deepEqual(second.commands.map(row => row.commandSequence), [2, 3])
  assert.equal(second.hasMore, false)
  assert.equal(boundary.items.some(row => row.item.type === 'commandExecution'), false)
  await boundary.completeTurn()
  const parking = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(parking.state, 'retained_execution')
  assert.deepEqual(parking.participant.commands.map(row => row.itemId), ['original-1', 'original-2', 'original-3', 'original-4'])
  assert.equal(parking.participant.control?.commandSequence, 4)
  for (let index = 0; index < boundary.nativeCommands.length; index += 1) {
    boundary.nativeCommands[index] = { ...boundary.nativeCommands[index]!, status: 'completed', exitCode: 0, descendantStatus: 'settled' }
  }
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')).state, 'parked')
  const calls = boundary.calls.length
  await assert.rejects(boundary.listManagedCommands(boundary.threadId, { custodyId: 'lost-original-session', afterCommandSequence: 0 }))
  assert.equal(boundary.calls.length, calls)
})

test('a census gap is unknown custody and cannot become a successful stop', async () => {
  const boundary = new ManagedWireBoundary('census-gap')
  await boundary.startManagedParticipant(managedRequest('census-gap-execution'))
  await boundary.completeTurn()
  boundary.handlers.set('thread/managed/commands', async params => ({ result: {
    executionId: 'census-gap-execution', custodyId: boundary.custodyId,
    afterCommandSequence: params.afterCommandSequence, throughCommandSequence: 1,
    nextAfterCommandSequence: 1, hasMore: false, commands: [],
  } }))
  const parking = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(parking.state, 'retained_execution')
  assert.equal(parking.participant.freshness, 'partial')
  assert.equal(parking.participant.readErrors.some(error => error.source === 'commands'), true)
})

test('retirement retains execution custody while a native command is still unresolved', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  const turnId = boundary.activeTurnId!
  const command = {
    type: 'commandExecution', id: 'calculation-command', processId: 'native-process-9',
    command: 'python calculation.py', cwd: boundary.workspace, status: 'inProgress',
    commandActions: [], aggregatedOutput: null, exitCode: null, durationMs: null,
  }
  await boundary.deliver({ method: 'item/started', params: { threadId: boundary.threadId, turnId, item: command } })
  await boundary.completeTurn()
  const retirement = await boundary.retireManagedParticipant(boundary.threadId)
  assert.equal(retirement.state, 'retained_execution')
  assert.equal(retirement.stopResult, null)
  assert.ok(retirement.participant.commands.some((item) => item.itemId === 'calculation-command'))
  assert.equal(boundary.goal?.status, 'paused')
  assert.equal(boundary.calls.some((call) => call.method === 'turn/interrupt' || call.method === 'thread/archive'), false)
  const message = await boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: 'late-retiring-input', text: 'This must remain with the continuing responsibility.',
  })
  assert.equal(message.state, 'unavailable')
})

test('a yielded cell or an uncertain code-mode start prevents parking and retirement after its turn ends', async () => {
  for (const cellId of ['original-cell', null]) {
    const boundary = new ManagedWireBoundary()
    await boundary.startManagedParticipant(managedRequest())
    boundary.unresolvedCodeModeExecutions = [{ turnId: boundary.activeTurnId!, callId: 'original-execute', cellId }]
    await boundary.completeTurn()
    const parking = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
    assert.equal(parking.state, 'retained_execution')
    assert.equal(parking.participant.control?.admittedTools, 0)
    assert.equal(parking.participant.activeTurnId, null)
    assert.deepEqual(parking.participant.control?.unresolvedCodeModeExecutions, boundary.unresolvedCodeModeExecutions)
    assert.equal((await boundary.retireManagedParticipant(boundary.threadId)).state, 'retained_execution')
    assert.equal(boundary.calls.some(call => call.method === 'turn/interrupt' || call.method === 'thread/archive'), false)
  }
})

test('original cell output collection remains explicit and a lost response is reconciled without polling again', async () => {
  const boundary = new ManagedWireBoundary('cell-owner')
  const request = managedRequest('cell-owner-execution')
  await boundary.startManagedParticipant(request)
  const selectors = { turnId: boundary.activeTurnId!, callId: 'original-execute', cellId: 'original-cell', custodyId: boundary.custodyId }
  boundary.unresolvedCodeModeExecutions = [selectors]
  await boundary.completeTurn()
  await boundary.retireManagedParticipant(boundary.threadId)
  const payload = { Result: { cell_id: selectors.cellId, content_items: [{ type: 'text', text: 'actual retained result' }] } }
  let admittedPolls = 0
  let acknowledged = false
  boundary.handlers.set('thread/managed/codeMode', async params => {
    if (params.action === 'poll') { admittedPolls += 1; throw new Error('lost response after original cell output collection') }
    if (params.action === 'acknowledge') {
      acknowledged = true
      boundary.unresolvedCodeModeExecutions = []
    }
    return { result: { executionId: request.executionId, custodyId: boundary.custodyId, operationId: params.operationId,
      state: 'completed', result: { turnId: selectors.turnId, callId: selectors.callId, cellId: selectors.cellId,
        source: 'live', terminal: true, runtimeResponse: payload, acknowledged } } }
  })
  const original = { ...selectors, operationId: 'collect-original-cell' }
  const unknown = await boundary.controlManagedCodeMode(boundary.threadId, { ...original, action: 'poll' })
  assert.equal(unknown.state, 'uncertain')
  const recovered = await boundary.controlManagedCodeMode(boundary.threadId, { ...original, action: 'readOperation' })
  assert.equal(recovered.state, 'completed')
  assert.deepEqual(recovered.result?.runtimeResponse, payload)
  assert.equal(recovered.result?.acknowledged, false)
  assert.equal(admittedPolls, 1)
  assert.deepEqual(boundary.calls.at(-1)?.params, { threadId: boundary.threadId, executionId: request.executionId,
    custodyId: boundary.custodyId, operationId: original.operationId, action: 'readOperation' })
  assert.equal((await boundary.retireManagedParticipant(boundary.threadId)).state, 'retained_execution')
  const accepted = await boundary.controlManagedCodeMode(boundary.threadId, { ...original, action: 'acknowledge' })
  assert.equal(accepted.result?.acknowledged, true)
  assert.equal((await boundary.retireManagedParticipant(boundary.threadId)).state, 'retired')
  assert.equal(admittedPolls, 1)
})

test('a missing code-mode cell never becomes a terminal collection witness', async () => {
  const boundary = new ManagedWireBoundary('missing-cell')
  await boundary.startManagedParticipant(managedRequest())
  const selectors = { turnId: boundary.activeTurnId!, callId: 'original-execute', cellId: 'missing', custodyId: boundary.custodyId }
  boundary.handlers.set('thread/managed/codeMode', async params => ({ result: {
    executionId: 'execution-a', custodyId: boundary.custodyId, operationId: params.operationId, state: 'completed',
    result: { turnId: selectors.turnId, callId: selectors.callId, cellId: selectors.cellId, source: 'missing', terminal: false,
      runtimeResponse: { Result: { cell_id: selectors.cellId, content_items: [], error_text: 'not found' } }, acknowledged: false },
  } }))
  const outcome = await boundary.controlManagedCodeMode(boundary.threadId, { ...selectors, operationId: 'missing-op', action: 'poll' })
  assert.equal(outcome.state, 'completed')
  assert.equal(outcome.reason, 'native_code_mode_cell_missing')
  assert.equal(outcome.result?.terminal, false)
  assert.equal(outcome.result?.acknowledged, false)
})

test('parking drains an admitted owner operation at its natural stopping point without cancelling it', async () => {
  let ownerEntered!: () => void
  const admitted = new Promise<void>((resolve) => { ownerEntered = resolve })
  let finishOwner!: (result: DynamicToolCallResult) => void
  const ownerResult = new Promise<DynamicToolCallResult>((resolve) => { finishOwner = resolve })
  let operationSignal: AbortSignal | null = null
  const tool = {
    type: 'function' as const, name: 'preserve_effect', description: 'Preserve an admitted effect.',
    inputSchema: { type: 'object', properties: {}, additionalProperties: false },
  }
  const boundary = new ManagedWireBoundary('parking-owner', {
    dynamicToolHandler: async (_call, context) => {
      operationSignal = context.signal
      ownerEntered()
      return ownerResult
    },
  })
  await boundary.startManagedParticipant(managedRequest('parking-execution', { dynamicTools: [tool] }))
  const delivered = boundary.deliver({
    id: 'in-flight-save', method: 'item/tool/call',
    params: { threadId: boundary.threadId, turnId: boundary.activeTurnId,
      callId: 'in-flight-save', tool: tool.name, arguments: {} },
  })
  await admitted
  const pending = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(pending.state, 'retained_execution')
  assert.equal(pending.participant.lifecycle, 'parking')
  assert.equal(pending.participant.pendingOwnerOperations, 1)
  assert.equal((operationSignal as AbortSignal | null)?.aborted, false)
  assert.equal(boundary.goal?.status, 'paused')
  assert.equal(boundary.calls.some((call) => call.method === 'turn/interrupt' || call.method === 'thread/archive'), false)
  finishOwner({ success: true, contentItems: [{ type: 'inputText', text: 'original write committed' }] })
  await delivered
  assert.equal(boundary.responses.at(-1)?.result.success, true)
  await boundary.completeTurn()
  const parked = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(parked.state, 'parked')
  assert.equal(parked.participant.lifecycle, 'suspended')
  assert.equal(parked.participant.pendingOwnerOperations, 0)
  assert.equal(parked.participant.activeTurnId, null)
})

test('managed family snapshots pass unrelated effects and retain the exact caller dependency and one reader on replay',
  { timeout: 5000 }, async t => {
    let releaseSave!: () => void, releaseRead!: () => void
    const saving = new Promise<void>(resolve => { releaseSave = resolve })
    const reading = new Promise<void>(resolve => { releaseRead = resolve })
    const release = () => { releaseSave(); releaseRead() }
    t.signal.addEventListener('abort', release, { once: true })
    const tool = { type: 'function' as const, name: 'rh_mission', description: 'Family fixture.', inputSchema: { type: 'object' } }
    const root = 'snapshot-root', helper = 'snapshot-helper'
    const effects: string[] = [], readers: string[] = []
    let revision = 0
    const boundary = new ManagedWireBoundary(root, {
      isIndependentDynamicToolRead: (call, _context, hasPending) => {
        const target = record(call.arguments).target
        return typeof target === 'string' && hasPending?.(p => p.threadId === target && p.callId === 'save') === false
      },
      preflightDynamicToolCall: async () => null,
      dynamicToolHandler: async call => {
        if (call.callId === 'save') {
          effects.push(call.threadId)
          if (call.threadId === root) await saving
          revision++
        } else {
          readers.push(call.callId)
          if (call.callId === 'old-receipt') await reading
        }
        return { success: true, contentItems: [{ type: 'inputText', text: String(revision) }] }
      },
    })
    await boundary.startManagedParticipant(managedRequest('snapshot-family', { dynamicTools: [tool] }))
    Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
    const rootTurn = boundary.activeTurnId!
    await boundary.deliver({ method: 'thread/started', params: { thread: { id: helper, parentThreadId: root,
      source: { subAgent: { thread_spawn: { parent_thread_id: root, agent_role: null } } } } } })
    await boundary.deliver({ method: 'turn/started', params: { threadId: helper, turn: { id: 'helper-turn', status: 'inProgress' } } })
    boundary.activeTurnId = rootTurn
    const send = (id: string, threadId: string, callId: string, target?: string) => boundary.deliver({
      id, method: 'item/tool/call', params: { threadId, turnId: threadId === root ? rootTurn : 'helper-turn',
        tool: tool.name, callId, arguments: target ? { target } : {} },
    })
    const reply = (id: string) => boundary.responses.find(row => row.id === id)?.result.contentItems[0]?.text
    // Both callers can use the same native call ID. The first is executing
    // and the second is already reserved, even during pure input preflight.
    const writes = [send('first', root, 'save'), send('second', helper, 'save')]
    const dependent = [send('root-status', helper, 'lookup-root', root), send('helper-status', root, 'lookup-helper', helper)]
    const concurrent = [send('read', helper, 'old-receipt', 'other'), send('duplicate', helper, 'old-receipt', 'other')]
    try {
      await send('barrier', root, 'barrier', 'other')
      assert.deepEqual(effects, [root])
      assert.deepEqual(readers, ['old-receipt', 'barrier'])
      assert.equal(reply('barrier'), '0')
      releaseRead()
      await Promise.all(concurrent)
      assert.equal(reply('read'), '0')
      assert.equal(reply('duplicate'), '0')
      assert.equal(reply('root-status'), undefined)
      assert.equal(reply('helper-status'), undefined)
    } finally {
      release()
      await Promise.all([...writes, ...dependent, ...concurrent])
      t.signal.removeEventListener('abort', release)
    }
    assert.deepEqual(effects, [root, helper])
    assert.equal(reply('root-status'), '2')
    assert.equal(reply('helper-status'), '2')
    await send('fresh', helper, 'after-ack', root)
    await send('replay', helper, 'old-receipt', 'other')
    assert.equal(reply('fresh'), '2')
    assert.equal(reply('replay'), '0')
    assert.equal(readers.filter(id => id === 'old-receipt').length, 1)
  })

test('managed input rejection bypasses a held family effect and preserves valid dispatch order', async () => {
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  const writes: string[] = []
  const validations: string[] = []
  const tool = { type: 'function' as const, name: 'rh_mission', description: 'Record research.', inputSchema: { type: 'object' } }
  const boundary = new ManagedWireBoundary('managed-validation', {
    preflightDynamicToolCall: async (call, context) => {
      assert.equal(context.executionId, 'validation')
      validations.push(call.callId)
      if (call.callId === 'unknown') throw new Error('validation transport unavailable')
      if (call.callId === 'invalid') return { success: false, contentItems: [{ type: 'inputText', text: 'retained refusal' }] }
      return null
    },
    dynamicToolHandler: async call => {
      writes.push(call.callId)
      if (call.callId === 'first') await held
      return { success: true, contentItems: [{ type: 'inputText', text: 'settled' }] }
    },
  })
  await boundary.startManagedParticipant(managedRequest('validation', { dynamicTools: [tool] }))
  const send = (id: string, callId = id) => boundary.deliver({ method: 'item/tool/call', id,
    params: { threadId: boundary.threadId, turnId: boundary.activeTurnId, callId, tool: tool.name, arguments: {} } })
  const first = send('first'), second = send('second'), unknown = send('unknown')
  try {
    await Promise.all([send('invalid'), send('duplicate', 'invalid')])
    assert.deepEqual(writes, ['first'])
    assert.deepEqual(validations, ['first', 'second', 'unknown', 'invalid'])
    assert.equal(boundary.responses.find(row => row.id === 'invalid')?.result.success, false)
    assert.deepEqual(boundary.responses.find(row => row.id === 'duplicate')?.result, boundary.responses.find(row => row.id === 'invalid')?.result)
  } finally { release(); await Promise.all([first, second, unknown]) }
  assert.deepEqual(writes, ['first', 'second', 'unknown'])
  await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
})

test('only a planned park that closes an authorized queued root call reports its original arguments once', async () => {
  for (const stop of ['planned', 'ordinary', 'quota', 'turn_ended_first'] as const) {
    const invocationIds: string[] = []
    const noticeIds: string[] = []
    let release!: () => void
    const wait = new Promise<void>(resolve => { release = resolve })
    const tool = { type: 'function' as const, name: 'research', description: 'Record a claim.', inputSchema: { type: 'object' } }
    const args = { statement: 'A public original statement.' }
    let sequence = 0
    const projected = new Map<number, { callId: string | null; contentKey: string; text: string }>()
    const threadId = 'root-park-' + stop
    const boundary = new ManagedWireBoundary(threadId, {
      preflightDynamicToolCall: async () => null,
      dynamicToolHandler: async call => {
        invocationIds.push(call.callId)
        if (['first', 'read'].includes(call.callId)) await wait
        return { success: true, contentItems: [{ type: 'inputText', text: 'owner result' }] }
      },
      isIndependentDynamicToolRead: (call, _context, hasPending) => ['barrier', 'read', 'queued'].includes(call.callId)
        && hasPending?.(pending => call.callId === 'queued' && pending.callId === 'first') === false,
      onExecutionObservation: event => {
        const position = { incarnation: 'observed-source', sequence: ++sequence }
        const arg = event.contents.find(content => content.field === 'arguments')
        if (arg) projected.set(sequence, { callId: event.identity.operation_id, contentKey: arg.content_key, text: arg.text })
        return position
      },
      onManagedToolParkedBeforeDispatch: async (call, context, event) => {
        noticeIds.push(call.callId)
        assert.equal(context.rootThreadId, threadId)
        assert.equal(context.executionId, 'park-test')
        assert.equal(context.turnId, call.turnId)
        assert.equal(event.pauseId, 'global-pause')
        assert.equal(event.argumentsPosition?.incarnation, 'observed-source')
        assert.deepEqual(projected.get(event.argumentsPosition!.sequence), {
          callId: call.callId, contentKey: event.argumentsPosition!.contentKey, text: JSON.stringify(args),
        })
        if (call.callId === 'notice-unavailable') throw new Error('notice writer unavailable')
        if (call.callId === 'unselected') return null
        return { success: false, contentItems: [{ type: 'inputText', text: 'exact parked call ' + call.callId }] }
      },
    })
    await boundary.startManagedParticipant(managedRequest('park-test', { dynamicTools: [tool] }))
    const turn = boundary.activeTurnId!
    const send = (id: string, callId = id) => boundary.deliver({ id, method: 'item/tool/call', params: {
      threadId: boundary.threadId, turnId: turn, callId, tool: tool.name, arguments: args,
    } })
    const operations = ['first', 'queued', 'read', 'notice-unavailable', 'unselected'].map(id => send(id))
    operations.push(send('duplicate', 'queued'))
    operations.push(send('duplicate-read', 'read'))
    await send('barrier')
    assert.deepEqual(invocationIds, ['first', 'read', 'barrier'])
    if (stop === 'turn_ended_first') await boundary.completeTurn()
    await boundary.parkManagedParticipant(boundary.threadId, stop === 'quota' ? 'usage_limited' : 'operator_stop',
      stop === 'planned' || stop === 'turn_ended_first' ? 'global-pause' : undefined)
    release()
    await Promise.all(operations)
    const response = (id: string) => boundary.responses.find(entry => entry.id === id)!.result
    assert.equal(response('first').success, true)
    assert.equal(response('read').success, false)
    assert.deepEqual(response('read'), response('duplicate-read'))
    assert.deepEqual(response('queued'), response('duplicate'))
    assert.deepEqual(invocationIds, ['first', 'read', 'barrier'])
    const inactive = { type: 'inputText', text: 'dynamic tool caller is no longer active' }
    assert.deepEqual(response('unselected').contentItems[0], inactive)
    if (stop === 'planned') {
      assert.deepEqual(noticeIds, ['queued', 'notice-unavailable', 'unselected'])
      assert.deepEqual(response('queued').contentItems[0], { type: 'inputText', text: 'exact parked call queued' })
      const result = response('notice-unavailable').contentItems[0]!
      assert.equal(result.type, 'inputText')
      assert.deepEqual(JSON.parse(result.text), { status: 'not_executed', dispatch_state: 'not_started', reason: 'planned_pause_before_dispatch',
        pause_operation_id: 'global-pause', thread_id: boundary.threadId, turn_id: turn, call_id: 'notice-unavailable', notice_delivery: 'unconfirmed' })
    } else {
      assert.deepEqual(noticeIds, [])
      assert.deepEqual(response('queued').contentItems[0], inactive)
    }
  }
})

test('a naturally completed root turn preserves its queued submission once while the next turn runs', async () => {
  let release!: () => void, entered!: () => void
  const running = new Promise<void>(resolve => { entered = resolve })
  const wait = new Promise<void>(resolve => { release = resolve })
  const calls: string[] = [], notices: string[] = []
  const tool = { type: 'function' as const, name: 'research', description: 'File research', inputSchema: { type: 'object' } }
  const boundary = new ManagedWireBoundary('continuing-author', {
    dynamicToolHandler: async call => {
      calls.push(call.callId)
      if (call.callId === 'in-flight') { entered(); await wait }
      return { success: true, contentItems: [] }
    },
    isIndependentDynamicToolRead: call => call.callId === 'barrier',
    onManagedToolParkedBeforeDispatch: async (call, context, event) => {
      assert.equal(event.pauseId, null)
      assert.equal(context.executionId, 'ongoing')
      assert.equal(context.turnId, call.turnId)
      assert.deepEqual(call.arguments, { statement: 'Exact original.' })
      notices.push(call.callId)
      return { success: false, contentItems: [{ type: 'inputText', text: 'retained for original author' }] }
    },
  })
  await boundary.startManagedParticipant(managedRequest('ongoing', { dynamicTools: [tool] }))
  const turn = boundary.activeTurnId!
  const send = (id: string, callId = id) => boundary.deliver({ id, method: 'item/tool/call', params: {
    threadId: boundary.threadId, turnId: turn, callId, tool: tool.name, arguments: { statement: 'Exact original.' },
  } })
  const inFlight = send('in-flight')
  await running
  const queued = send('queued'), duplicate = send('duplicate', 'queued')
  await send('barrier')
  await boundary.completeTurn()
  await boundary.deliver({ method: 'turn/started', params: { threadId: boundary.threadId, turn: { id: 'next-turn', status: 'inProgress' } } })
  release()
  await Promise.all([inFlight, queued, duplicate])
  const response = (id: string) => boundary.responses.find(entry => entry.id === id)!.result
  assert.deepEqual(calls, ['in-flight', 'barrier'])
  assert.deepEqual(notices, ['queued'])
  assert.equal(response('in-flight').success, true)
  assert.equal(response('queued').success, false)
  assert.deepEqual(response('duplicate'), response('queued'))
})

test('a planned park during managed validation preserves the original notice or its retained refusal', async () => {
  for (const state of ['still-validating', 'saving-refusal'] as const) {
    let releaseEffect!: () => void, releaseCheck!: () => void, beganCheck!: () => void
    const effect = new Promise<void>(resolve => { releaseEffect = resolve })
    const check = new Promise<void>(resolve => { releaseCheck = resolve })
    const checking = new Promise<void>(resolve => { beganCheck = resolve })
    const dispatched: string[] = [], parked: string[] = []
    const tool = { type: 'function' as const, name: 'rh_mission', description: 'Save a claim.', inputSchema: { type: 'object' } }
    const boundary = new ManagedWireBoundary('validation-park-' + state, {
      dynamicToolHandler: async call => {
        dispatched.push(call.callId)
        if (call.callId === 'hold') await effect
        return { success: true, contentItems: [] }
      },
      preflightDynamicToolCall: async call => {
        if (call.callId !== 'original') return null
        beganCheck()
        await check
        return state === 'still-validating' ? null : { success: false, contentItems: [{ type: 'inputText', text: 'retained original rejection' }] }
      },
      onManagedToolParkedBeforeDispatch: async (call, _context, event) => {
        assert.equal(event.pauseId, 'operator-park')
        parked.push(call.callId)
        return { success: false, contentItems: [{ type: 'inputText', text: 'original author notified' }] }
      },
    })
    await boundary.startManagedParticipant(managedRequest('parked-validator', { dynamicTools: [tool] }))
    const send = (id: string) => boundary.deliver({ method: 'item/tool/call', id, params: {
      threadId: boundary.threadId, turnId: boundary.activeTurnId, callId: id, tool: tool.name, arguments: {} } })
    const inFlight = send('hold'), original = send('original')
    try {
      await checking
      await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop', 'operator-park')
    } finally { releaseCheck(); releaseEffect(); await Promise.all([inFlight, original]) }
    assert.deepEqual(dispatched, ['hold'])
    assert.deepEqual(parked, state === 'still-validating' ? ['original'] : [])
    assert.equal(boundary.responses.find(entry => entry.id === 'original')?.result.contentItems[0]?.text,
      state === 'still-validating' ? 'original author notified' : 'retained original rejection')
  }
})

test('a planned root park preserves native helper dispatch and ordinary post-handler suppression', async () => {
  const tool = { type: 'function' as const, name: 'research', description: 'Preserve research.', inputSchema: { type: 'object' } }
  let unblockRoot!: () => void
  let unblockHelper!: () => void
  let helperEntered!: () => void
  const waitRoot = new Promise<void>(resolve => { unblockRoot = resolve })
  const waitHelper = new Promise<void>(resolve => { unblockHelper = resolve })
  const helperInvocation = new Promise<void>(resolve => { helperEntered = resolve })
  const notices: string[] = []
  const boundary = new ManagedWireBoundary('park-helper-root', {
    dynamicToolHandler: async call => {
      if (call.callId === 'blocker') await waitRoot
      if (call.callId === 'helper-call') { helperEntered(); await waitHelper }
      return { success: true, contentItems: [{ type: 'inputText', text: 'original owner result' }] }
    },
    isIndependentDynamicToolRead: call => call.callId === 'barrier',
    onManagedToolParkedBeforeDispatch: async call => { notices.push(call.callId); return null },
  })
  await boundary.startManagedParticipant(managedRequest('park-helper', { dynamicTools: [tool] }))
  const rootTurn = boundary.activeTurnId!
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const helper = 'original-helper'
  const helperMember = { threadId: helper, parentThreadId: boundary.threadId, custodyId: 'helper-custody' }
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    const root = params.threadId === boundary.threadId
    return { result: { executionId: 'park-helper', custodyId: root ? boundary.custodyId : helperMember.custodyId,
      held: boundary.nativeHeld, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
      activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
      ...(root ? { helpersCoverage: 'current_family_incarnation', helperGeneration: 1, helperMembers: [helperMember],
        familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } : {}) } }
  })
  await boundary.deliver({ method: 'thread/started', params: { thread: { id: helper, parentThreadId: boundary.threadId,
    source: { subAgent: { thread_spawn: { parent_thread_id: boundary.threadId, agent_role: null } } } } } })
  await boundary.deliver({ method: 'turn/started', params: { threadId: helper, turn: { id: 'helper-turn', status: 'inProgress' } } })
  boundary.activeTurnId = rootTurn
  const send = (threadId: string, turnId: string, callId: string) => boundary.deliver({ id: callId, method: 'item/tool/call',
    params: { threadId, turnId, callId, tool: tool.name, arguments: {} } })
  const root = send(boundary.threadId, rootTurn, 'blocker')
  const child = send(helper, 'helper-turn', 'helper-call')
  await send(boundary.threadId, rootTurn, 'barrier')
  await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop', 'global-pause')
  unblockRoot()
  await helperInvocation
  await boundary.deliver({ method: 'turn/completed', params: { threadId: helper, turn: { id: 'helper-turn', status: 'completed' } } })
  unblockHelper()
  await Promise.all([root, child])
  assert.deepEqual(notices, [])
  assert.deepEqual(boundary.responses.find(entry => entry.id === 'helper-call')?.result.contentItems[0],
    { type: 'inputText', text: 'parent-owned native helper is no longer active' })
})

test('parking retains an uncertain input obligation even after the model turn ends', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  boundary.failedMethods.add('turn/steer')
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: 'uncertain-before-park', text: 'An attributed input whose disposition is unknown.',
  })).state, 'uncertain')
  await boundary.completeTurn()
  const pending = await boundary.parkManagedParticipant(boundary.threadId, 'usage_limited')
  assert.equal(pending.state, 'retained_execution')
  assert.deepEqual(pending.participant.uncertainInputs, ['uncertain-before-park'])
  assert.equal(pending.participant.pendingOwnerOperations, 0)
  assert.equal(boundary.goal?.status, 'usageLimited')
  assert.equal(boundary.calls.some((call) => call.method === 'turn/interrupt'), false)
})

test('recovery binds retained execution without appending context, starting a turn, or activating a Goal', async () => {
  const callbacks: string[] = []
  const boundary = new ManagedWireBoundary('inert-recovery', {
    onManagedParticipantIdentityMaterialized: async (identity) => {
      callbacks.push(identity.executionId)
    },
  })
  const request = managedRequest('recover-inert', { initialContextText: 'This must not be appended again during inspection.' })
  boundary.goal = {
    threadId: boundary.threadId, objective: request.objective, status: 'active',
    tokensUsed: 900, timeUsedSeconds: 40, createdAt: 1, updatedAt: 2,
  }
  const recovered = await boundary.recoverManagedParticipant(boundary.threadId, request)
  assert.deepEqual(callbacks, ['recover-inert'])
  assert.equal(recovered.lifecycle, 'parking')
  assert.equal(recovered.commandCoverage, 'recovered_partial')
  assert.equal(recovered.freshness, 'fresh')
  assert.equal(recovered.goal?.status, 'paused')
  assert.equal(recovered.activeTurnId, null)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/inject_items' || call.method === 'turn/start'), false)
  assert.equal(boundary.calls.some((call) => call.method === 'thread/goal/set' && call.params.status === 'active'), false)
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: 'input-during-recovery', text: 'Must wait until explicit activation.',
  })).state, 'unavailable')
})

test('bounded Goal activation delivers the full larger scientific purpose as initial context', async () => {
  const boundary = new ManagedWireBoundary('full-purpose')
  const purpose = 'P'.repeat(5607)
  const initialContextText = `Actual assigned purpose:\n${JSON.stringify({ instructions: purpose })}`
  const request = managedRequest('full-purpose', {
    objective: 'Carry out the full retained canonical scientific assignment and its qualifications.', initialContextText,
  })
  await boundary.startManagedParticipant(request)
  const contextCalls = boundary.calls.filter(call => call.method === 'thread/inject_items')
  assert.equal(contextCalls.length, 1)
  assert.deepEqual(contextCalls[0]!.params.items, [{ type: 'message', role: 'assistant', content: [{ type: 'output_text', text: initialContextText }] }])
  assert.equal(boundary.goal?.objective, request.objective)
  assert.ok(boundary.calls.indexOf(contextCalls[0]!) < boundary.calls.findIndex(call => call.method === 'thread/goal/set'))
  await boundary.completeTurn()
})

test('held recovery repairs an absent Goal carrier without replacing scientific context or activating it', async () => {
  const original = managedRequest('recover-no-goal', {
    objective: 'Complete original scientific assignment. '.repeat(160),
    initialContextText: 'The complete original scientific context stays exactly here.',
  })
  const carrier = 'Perform the full retained canonical assignment and its exact qualifications.'
  const activations: string[] = []
  const boundary: ManagedWireBoundary = new ManagedWireBoundary('absent-goal', {
    onManagedParticipantIdentityMaterialized: async identity => {
      activations.push(identity.activation)
      assert.equal(boundary.nativeHeld, true)
      if (identity.activation === 'recover') {
        assert.equal(identity.nativeGoalState, 'absent')
        return { objective: carrier }
      }
      assert.equal(identity.objective, carrier)
    },
  })
  const recovered = await boundary.recoverManagedParticipant(boundary.threadId, original)
  assert.equal(recovered.threadId, boundary.threadId)
  assert.equal(recovered.executionId, original.executionId)
  assert.equal(recovered.goal, null)
  assert.equal(recovered.lifecycle, 'parking')
  assert.equal(boundary.nativeHeld, true)
  assert.equal(boundary.calls.some(call => ['thread/inject_items', 'turn/start', 'thread/goal/set'].includes(call.method)), false)
  const resumed = await boundary.resumeManagedParticipant(boundary.threadId, { ...original, objective: carrier })
  assert.equal(resumed.threadId, recovered.threadId)
  assert.equal(boundary.goal?.objective, carrier)
  assert.deepEqual(activations, ['recover', 'resume'])
  assert.equal(boundary.calls.filter(call => call.method === 'thread/resume').length, 1)
  assert.equal(boundary.calls.some(call => call.method === 'thread/inject_items'), false)
  assert.equal(boundary.calls.filter(call => call.method === 'thread/goal/set' && call.params.status === 'active').length, 1)
  await boundary.completeTurn()
})

test('held recovery cannot change an existing native Goal or substitute context for an absent Goal', async () => {
  for (const present of [true, false]) {
    const original = managedRequest('protected-goal', { initialContextText: 'Original scientific context.' })
    const boundary = new ManagedWireBoundary('protected-' + present, {
      onManagedParticipantIdentityMaterialized: async identity => {
        assert.equal(identity.nativeGoalState, present ? 'present' : 'absent')
        return { objective: 'A changed objective.', ...(present ? {} : { initialContextText: 'Replacement context.' }) }
      },
    })
    if (present) boundary.goal = {
      threadId: boundary.threadId, objective: original.objective, status: 'paused',
      tokensUsed: 19, timeUsedSeconds: 2, createdAt: 1, updatedAt: 2,
    }
    await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, original),
      present ? /existing native execution objective cannot be replaced/ : /cannot replace retained scientific content/)
    assert.equal(boundary.goal?.objective ?? null, present ? original.objective : null)
    assert.equal(boundary.nativeHeld, true)
    assert.equal(boundary.calls.some(call => ['thread/inject_items', 'turn/start', 'thread/goal/set'].includes(call.method)), false)
  }
})

test('unknown native Goal presence during held recovery never authorizes carrier repair', async () => {
  for (const failure of ['missing', 'unavailable'] as const) {
    let callbacks = 0
    const boundary = new ManagedWireBoundary('unknown-goal-' + failure, {
      onManagedParticipantIdentityMaterialized: async () => { callbacks++; return { objective: 'Must not be installed.' } },
    })
    let failedRead = false
    boundary.handlers.set('thread/goal/get', async () => {
      // The preceding read-only preflight and resume may find no Goal. It is
      // the actual held binding read that must independently establish absence.
      if (boundary.nativeExecutionId === null || failedRead) return { result: { goal: null } }
      failedRead = true
      if (failure === 'unavailable') throw new Error('fresh Goal read unavailable')
      return { result: {} }
    })
    await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, managedRequest()),
      failure === 'missing' ? /could not establish native Goal presence/ : /fresh Goal read unavailable/)
    assert.equal(callbacks, 0)
    assert.equal(boundary.nativeHeld, true)
    assert.equal(boundary.goal, null)
    assert.equal(boundary.calls.some(call => ['thread/inject_items', 'turn/start', 'thread/goal/set'].includes(call.method)), false)
  }
})

test('retained participant inspection reads the exact original source without binding or resuming it', async () => {
  const boundary = new ManagedWireBoundary('retained-native', {
    onManagedParticipantIdentityMaterialized: async () => {
      assert.fail('read-only retained inspection must not bind a running participant')
    },
  })
  const request = managedRequest('retained-execution')
  boundary.goal = {
    threadId: boundary.threadId, objective: request.objective, status: 'complete',
    tokensUsed: 100, timeUsedSeconds: 25, createdAt: 1, updatedAt: 2,
  }
  const page: Page = {
    data: [{ turnId: 'retained-turn', item: { id: 'result-item', type: 'agentMessage', text: 'The preserved conditional argument.' } }],
    nextCursor: null, backwardsCursor: 'retained-before',
  }
  boundary.pages.set('retained-after', page)
  const actual = await boundary.listRetainedParticipantItems(boundary.threadId, request, {
    cursor: 'retained-after', limit: 1, sortDirection: 'asc',
  })
  assert.deepEqual(actual, page)
  assert.deepEqual(boundary.calls.map((call) => call.method), ['thread/read', 'thread/goal/get', 'thread/items/list'])
  assert.equal(boundary.calls[0]?.params.includeTurns, false)
  await assert.rejects(boundary.listManagedParticipantItems(boundary.threadId))
  assert.equal(boundary.calls.length, 3)
})

test('retained inspection refuses a different original workspace before opening its history', async () => {
  const boundary = new ManagedWireBoundary('retained-wrong-workspace')
  boundary.handlers.set('thread/read', async () => ({ result: { thread: {
    id: boundary.threadId, parentThreadId: null, ephemeral: false,
    cwd: path.resolve('..', 'another-participants-work'),
  } } }))
  await assert.rejects(boundary.listRetainedParticipantItems(boundary.threadId, managedRequest()))
  assert.deepEqual(boundary.calls.map((call) => call.method), ['thread/read'])
})

test('exact retained turn status reads only metadata from the original root or verified helper', async () => {
  const boundary = new ManagedWireBoundary('original-root')
  const request = managedRequest('original-execution')
  let parent = boundary.threadId
  boundary.handlers.set('thread/read', async ({ threadId, includeTurns }) => {
    assert.equal(includeTurns, false)
    const parentThreadId = threadId === boundary.threadId ? null : threadId === 'helper' ? parent : null
    return { result: { thread: { id: threadId, parentThreadId, cwd: boundary.workspace, ephemeral: false } } }
  })
  boundary.handlers.set('thread/turns/list', async ({ itemsView, threadId, cursor }) => {
    assert.equal(itemsView, 'notLoaded')
    assert.ok(threadId === boundary.threadId || threadId === 'helper')
    const id = cursor ? 'original-turn' : 'later-turn'
    return { result: { data: [{ id, itemsView, items: [], status: cursor ? 'completed' : 'inProgress' }],
      nextCursor: cursor ? null : 'earlier' } }
  })
  for (const threadId of [boundary.threadId, 'helper']) {
    assert.equal(await boundary.readRetainedParticipantTurnStatus(boundary.threadId, threadId, request, 'original-turn'), 'completed')
    assert.equal(await boundary.readRetainedParticipantTurnStatus(boundary.threadId, threadId, request, 'absent'), null)
  }
  parent = 'unrelated'
  const calls = boundary.calls.length
  await assert.rejects(boundary.readRetainedParticipantTurnStatus(boundary.threadId, 'helper', request, 'original-turn'))
  assert.ok(boundary.calls.slice(calls).every(({ method }) => method === 'thread/read' || method === 'thread/goal/get'))

  boundary.handlers.set('thread/turns/list', async () => ({ result: { data: [], nextCursor: 'repeated' } }))
  await assert.rejects(boundary.readRetainedParticipantTurnStatus(boundary.threadId, boundary.threadId, request, 'absent'),
    /cursor did not advance/)
})

test('same-connection capacity read preserves unavailable windows and makes no model-acceptance claim', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  const before = boundary.calls.length
  const result = await boundary.readCapacity()
  assert.deepEqual(boundary.calls.slice(before).map((call) => call.method), ['account/rateLimits/read'])
  assert.deepEqual(boundary.calls.at(-1)?.params, {})
  const countOnly = await boundary.readCapacity(undefined, { liveAllowance: true })
  assert.deepEqual(boundary.calls.slice(before + 1).map(call => [call.method, call.params]), [
    ['account/read', { refreshToken: false }],
    ['account/rateLimits/read', { excludeResetCreditDetails: true }],
  ])
  assert.equal(countOnly.resetCreditCount, 3)
  assert.equal(countOnly.signedInEmail, 'fixture@example.test')
  assert.equal(result.modelAcceptance, 'unverified')
  assert.equal(result.resetCreditCount, 3)
  assert.doesNotMatch(JSON.stringify(result), /private-credit-id/)
  assert.equal(result.buckets[0]?.primary?.usedPercent, 63)
  assert.equal(result.buckets[0]?.secondary, null)
  const empty = projectManagedCapacity({
    rateLimits: { primary: { usedPercent: 0 } }, rateLimitsByLimitId: {},
  }, '2026-10-29T00:00:00.000Z')
  assert.deepEqual(empty.buckets, [])
  assert.equal(empty.resetCreditCount, null)
  assert.throws(() => projectManagedCapacity({}, '2026-10-29T00:00:00.000Z'))
  assert.throws(() => projectManagedCapacity({ rateLimits: { primary: { usedPercent: null } } }, '2026-10-29T00:00:00.000Z'))
})

test('live allowance never starts a disconnected native participant transport', async () => {
  const boundary = new CodexAppServerBoundary('no-native-process', process.cwd())
  let started = false
  boundary.start = async () => { started = true; throw Error('unexpected native process start') }
  await assert.rejects(boundary.readCapacity(undefined, { liveAllowance: true }), /boundary stdin is unavailable/)
  assert.equal(started, false)
})

test('reset credit metadata cannot hide or change the observed usage window', () => {
  const meter = { rateLimits: { primary: { usedPercent: 85 } } }
  for (const reset of [null, {}, [], true, { availableCount: '2' }, { availableCount: -1 },
    { availableCount: 1.5 }, { availableCount: Number.MAX_SAFE_INTEGER + 1 }]) {
    const observed = projectManagedCapacity({ ...meter, rateLimitResetCredits: reset }, '2026-11-18T00:00:00Z')
    assert.equal(observed.resetCreditCount, null)
    assert.equal(observed.buckets[0]?.primary?.usedPercent, 85)
  }
  const zero = projectManagedCapacity({ ...meter, rateLimitResetCredits: { availableCount: 0 } }, '2026-11-18T00:00:00Z')
  assert.equal(zero.resetCreditCount, 0)
})


test('physical close preserves a parked managed Goal and its unfinished history', async () => {
  for (const reason of ['operator_stop', 'usage_limited'] as const) {
    const boundary = new ManagedWireBoundary('physical-close-' + reason)
    const request = managedRequest('physical-close-' + reason)
    await boundary.startManagedParticipant(request)
    const originalTurn = boundary.activeTurnId
    assert.ok(originalTurn)
    const parked = await boundary.parkManagedParticipant(boundary.threadId, reason)
    assert.equal(parked.state, 'parked')
    assert.equal(parked.participant.activeTurnId, originalTurn, 'held unfinished turn is not a completed turn')
    assert.equal(parked.participant.control?.held, true)
    const originalGoal = structuredClone(boundary.goal)
    const originalItems = structuredClone(boundary.items)
    const beforeClose = boundary.calls.length

    await boundary.stop()

    const closingCalls = boundary.calls.slice(beforeClose)
    assert.deepEqual(boundary.goal, originalGoal)
    assert.deepEqual(boundary.items, originalItems)
    assert.equal(boundary.activeTurnId, originalTurn)
    assert.equal(closingCalls.some(call => ['thread/goal/clear', 'thread/archive', 'turn/interrupt',
      'thread/start', 'thread/resume', 'thread/inject_items', 'turn/start'].includes(call.method)), false)
    assert.equal(closingCalls.some(call => call.method === 'thread/goal/set'), false)
    assert.equal(boundary.calls.filter(call => call.method === 'thread/start').length, 1)
  }
})

test('physical managed close refuses an active Goal rather than applying terminal cleanup', async () => {
  const boundary = new ManagedWireBoundary('active-close')
  await boundary.startManagedParticipant(managedRequest('active-close'))
  const originalGoal = structuredClone(boundary.goal)
  const beforeClose = boundary.calls.length
  await assert.rejects(boundary.stop())
  assert.deepEqual(boundary.goal, originalGoal)
  assert.equal(boundary.calls.slice(beforeClose).some(call => ['thread/goal/clear', 'thread/archive',
    'thread/goal/set', 'turn/interrupt'].includes(call.method)), false)
})

test('physical managed close checks current custody rather than trusting an earlier parked read', async () => {
  const boundary = new ManagedWireBoundary('late-custody-close')
  await boundary.startManagedParticipant(managedRequest('late-custody-close'))
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')).state, 'parked')
  const originalGoal = structuredClone(boundary.goal)
  boundary.unresolvedCodeModeExecutions = [{ turnId: boundary.activeTurnId!, callId: 'late-execute', cellId: 'retained-cell' }]
  const beforeClose = boundary.calls.length
  await assert.rejects(boundary.stop())
  assert.deepEqual(boundary.goal, originalGoal)
  assert.equal(boundary.calls.slice(beforeClose).some(call => ['thread/goal/clear', 'thread/archive',
    'thread/goal/set', 'turn/interrupt'].includes(call.method)), false)
})

test('managed recovery identifies a failed read-only preflight before native resume dispatch', async () => {
  let materializations = 0
  const boundary = new ManagedWireBoundary('failed-recovery-preflight', {
    onManagedParticipantIdentityMaterialized: async () => { materializations++ },
  })
  boundary.handlers.set('thread/goal/get', () => boundary.nativeError('thread/goal/get', 'thread not found: ' + boundary.threadId))
  await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, managedRequest('failed-recovery-preflight')),
    error => error instanceof ManagedParticipantRecoveryPreflightError)
  assert.equal(materializations, 0)
  assert.equal(boundary.calls.some(call => ['thread/resume', 'thread/start', 'thread/managed/control',
    'thread/inject_items', 'thread/goal/set', 'turn/start'].includes(call.method)), false)
  await boundary.stop()
  assert.equal(boundary.calls.some(call => call.method === 'thread/archive' || call.method === 'thread/goal/clear'), false)
})

test('fresh recovery classifies retained instruction-root validation before any native thread request', async () => {
  let materializations = 0
  const boundary = new ManagedWireBoundary('old-release-instructions', {
    onManagedParticipantIdentityMaterialized: async () => { materializations++ },
  })
  const authorityRoot = path.resolve(READ_ROOT, '..', 'previous-release', 'Instructions')
  const request = managedRequest('old-release-instructions', {
    instructionHierarchy: { authorityRoot, targetPath: path.join(authorityRoot, 'executive', 'role1') },
  })
  boundary.goal = { threadId: boundary.threadId, objective: request.objective, status: 'usageLimited',
    tokensUsed: 0, timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 }
  const originalGoal = structuredClone(boundary.goal)
  await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, request), error => {
    assert.ok(error instanceof ManagedParticipantRecoveryPreflightError)
    assert.deepEqual(boundaryErrorLogFields(error), {
      error_class: 'ManagedParticipantRecoveryPreflightError', recovery_stage: 'request_validation',
      recovery_code: 'instruction_authority_outside_readonly_roots', native_submission_started: false,
    })
    return true
  })
  assert.equal(materializations, 0)
  assert.deepEqual(boundary.calls, [])
  await boundary.stop()
  assert.deepEqual(boundary.calls, [])
  assert.deepEqual(boundary.goal, originalGoal)
})

test('fresh managed-request validation has a safe code without leaking arbitrary cause content', async () => {
  const boundary = new ManagedWireBoundary('invalid-retained-request')
  await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, managedRequest('')), error => {
    assert.ok(error instanceof ManagedParticipantRecoveryPreflightError)
    assert.equal(error.stage, 'request_validation')
    assert.equal(error.code, 'managed_request_validation_failed')
    assert.equal(error.nativeSubmissionStarted, false)
    return true
  })
  assert.deepEqual(boundary.calls, [])
  const safe = boundaryErrorLogFields(new ManagedParticipantRecoveryPreflightError(
    new Error('private-diagnostic-sentinel'), 'native_identity_preflight'))
  assert.deepEqual(safe, { error_class: 'ManagedParticipantRecoveryPreflightError',
    recovery_stage: 'native_identity_preflight', recovery_code: 'native_identity_preflight_failed',
    native_submission_started: false })
  assert.equal(JSON.stringify(safe).includes('private-diagnostic-sentinel'), false)
  assert.equal(new ManagedParticipantRecoveryPreflightError(
    new Error('instructionHierarchy.authorityRoot must be covered by readOnlyRoots'),
    'native_identity_preflight').code, 'native_identity_preflight_failed')
  await boundary.stop()
  assert.deepEqual(boundary.calls, [])
})

test('failed native resume dispatch is not classified as a read-only recovery preflight failure', async () => {
  let materializations = 0
  const boundary = new ManagedWireBoundary('uncertain-native-resume', {
    onManagedParticipantIdentityMaterialized: async () => { materializations++ },
  })
  boundary.handlers.set('thread/resume', () => boundary.nativeError('thread/resume', 'resume response unavailable', -32603))
  await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, managedRequest('uncertain-native-resume')),
    error => error instanceof Error && !(error instanceof ManagedParticipantRecoveryPreflightError))
  assert.equal(materializations, 0)
  assert.equal(boundary.calls.filter(call => call.method === 'thread/resume').length, 1)
  assert.equal(boundary.calls.some(call => ['thread/start', 'thread/goal/clear', 'thread/archive',
    'thread/inject_items', 'turn/start'].includes(call.method)), false)
  // No identity callback populated the maps, but the earlier submission still
  // can own native work. Neither a local rejection nor a later read failure
  // can now authorize disposal as a fresh unsubmitted recovery boundary.
  const beforeValidation = boundary.calls.length
  await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, managedRequest('')),
    error => error instanceof Error && !(error instanceof ManagedParticipantRecoveryPreflightError))
  const authorityRoot = path.resolve(READ_ROOT, '..', 'previous-release', 'Instructions')
  await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, managedRequest('uncertain-native-resume', {
    instructionHierarchy: { authorityRoot, targetPath: authorityRoot },
  })), error => error instanceof Error && !(error instanceof ManagedParticipantRecoveryPreflightError))
  assert.equal(boundary.calls.length, beforeValidation)
  boundary.handlers.set('thread/read', () => boundary.nativeError('thread/read', 'later identity read unavailable', -32603))
  await assert.rejects(boundary.recoverManagedParticipant(boundary.threadId, managedRequest('uncertain-native-resume')),
    error => error instanceof Error && !(error instanceof ManagedParticipantRecoveryPreflightError))
  assert.equal(boundary.calls.filter(call => call.method === 'thread/resume').length, 1)
})

test('an owned participant cannot become fresh preflight when another request fails validation', async () => {
  const boundary = new ManagedWireBoundary('retained-native-owner')
  await boundary.startManagedParticipant(managedRequest('retained-native-owner'))
  const originalGoal = structuredClone(boundary.goal)
  const before = boundary.calls.length
  const authorityRoot = path.resolve(READ_ROOT, '..', 'previous-release', 'Instructions')
  await assert.rejects(boundary.recoverManagedParticipant('another-thread', managedRequest('another-execution', {
    instructionHierarchy: { authorityRoot, targetPath: authorityRoot },
  })), error => error instanceof Error && !(error instanceof ManagedParticipantRecoveryPreflightError))
  assert.equal(boundary.calls.length, before)
  assert.deepEqual(boundary.goal, originalGoal)
})


test('physical close also preserves a parked bounded-turn participant without inventing a Goal', async () => {
  const boundary = new ManagedWireBoundary('helper-physical-close')
  const request = managedRequest('helper-physical-close', {
    mode: 'turn', initialInput: { deliveryId: 'original-helper-input', text: 'Examine the assigned implication.' },
  })
  await boundary.startManagedParticipant(request)
  const originalTurn = boundary.activeTurnId
  const originalItems = structuredClone(boundary.items)
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')).state, 'parked')
  const beforeClose = boundary.calls.length
  await boundary.stop()
  assert.equal(boundary.goal, null)
  assert.equal(boundary.activeTurnId, originalTurn)
  assert.deepEqual(boundary.items, originalItems)
  assert.equal(boundary.calls.slice(beforeClose).some(call => ['thread/goal/set', 'thread/goal/clear',
    'thread/archive', 'turn/interrupt', 'thread/start', 'thread/resume', 'thread/inject_items', 'turn/start'].includes(call.method)), false)
})

test('runtime policy input retains its kind-bound original locator before held append and reconciliation', async () => {
  const boundary = new ManagedWireBoundary('runtime-policy-held')
  await boundary.startManagedParticipant(managedRequest('runtime-policy-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const input = { deliveryId: 'current-runtime-policy', text: 'Current policy: independent roots Ultra; organic helpers Ultra.',
    inputKind: 'runtime_policy' as const }
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'runtime-policy-execution',
    custodyId: boundary.custodyId, deliveryId: input.deliveryId, nativeItemId: 'runtime-policy-native-item',
    sourceName: 'original.jsonl', byteOffset: 4096, nextOrdinal: 40, inputKind: 'runtime_policy' as const }
  let retained = false
  let appended = 0
  let reconciled = 0
  boundary.handlers.set('thread/managed/input', async params => {
    assert.equal(boundary.nativeHeld, true)
    assert.equal(params.inputKind, 'runtime_policy')
    assert.equal(params.text, input.text)
    assert.equal(params.deliveryId, input.deliveryId)
    assert.equal(params.threadId, locator.threadId)
    assert.equal(params.executionId, locator.executionId)
    assert.equal(params.custodyId, locator.custodyId)
    if (params.action === 'prepare') return { result: { state: 'prepared', inputKind: 'runtime_policy', locator } }
    assert.equal(retained, true, 'native append must follow durable original locator retention')
    assert.deepEqual(params.locator, locator)
    if (params.action === 'append') appended++
    else { assert.equal(params.action, 'reconcile'); reconciled++ }
    return { result: { ...locator, state: 'accepted', clientId: input.deliveryId, turnId: null,
      source: 'canonical_history', contextApplied: true,
      record: { byteOffset: 4096, endByteOffset: 4600, ordinal: 40 } } }
  })
  const before = boundary.calls.length
  const accepted = await boundary.presentParticipantInput(boundary.threadId, input, {
    onPrepared: async prepared => { assert.deepEqual(prepared, locator); retained = true },
  })
  assert.equal(accepted.state, 'accepted')
  assert.equal(accepted.nativeInputId, locator.nativeItemId)
  assert.equal(accepted.nativeTurnId, null)
  const read = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null,
    { text: input.text, inputKind: input.inputKind, locator })
  assert.deepEqual(read, { result: accepted, nextCursor: null })
  assert.equal(appended, 1)
  assert.equal(reconciled, 1)
  assert.equal(boundary.nativeHeld, true)
  assert.equal(boundary.calls.slice(before).some(call => ['turn/start', 'turn/steer', 'turn/interrupt'].includes(call.method)), false)
  assert.equal(boundary.calls.slice(before).some(call => call.method === 'thread/managed/control' && call.params.action === 'release'), false)
})

test('runtime policy input cannot enter the unheld user turn or steer route', async () => {
  const boundary = new ManagedWireBoundary('runtime-policy-unheld')
  await boundary.startManagedParticipant(managedRequest('runtime-policy-unheld-execution'))
  assert.equal(boundary.nativeHeld, false)
  const before = boundary.calls.length
  const result = await boundary.presentParticipantInput(boundary.threadId, {
    deliveryId: 'unheld-runtime-policy', text: 'Do not present this as a user instruction.', inputKind: 'runtime_policy',
  }, { onPrepared: async () => { assert.fail('unheld policy prepared a canonical operation') } })
  assert.equal(result.state, 'unavailable')
  assert.match(result.reason!, /held canonical input admission/)
  assert.equal(boundary.calls.slice(before).some(call =>
    ['thread/managed/input', 'turn/start', 'turn/steer'].includes(call.method)), false)
})

test('runtime policy input rejects a user locator and does not accept a user-kind acknowledgement', async () => {
  const boundary = new ManagedWireBoundary('runtime-policy-wrong-kind')
  await boundary.startManagedParticipant(managedRequest('runtime-policy-wrong-kind-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const input = { deliveryId: 'runtime-policy-kind-bound', text: 'This policy requires developer authority.',
    inputKind: 'runtime_policy' as const }
  const userLocator = { version: 1 as const, threadId: boundary.threadId, executionId: 'runtime-policy-wrong-kind-execution',
    custodyId: boundary.custodyId, deliveryId: input.deliveryId, nativeItemId: 'kind-bound-native-item',
    sourceName: 'original.jsonl', byteOffset: 1024, nextOrdinal: 12 }
  let appends = 0
  boundary.handlers.set('thread/managed/input', async params => {
    if (params.action === 'prepare') return { result: { state: 'prepared', inputKind: 'runtime_policy', locator: userLocator } }
    assert.equal(params.action, 'append')
    appends++
    return { result: { ...userLocator, state: 'accepted', clientId: input.deliveryId, turnId: null,
      source: 'canonical_history', contextApplied: true,
      record: { byteOffset: 1024, endByteOffset: 1400, ordinal: 12 } } }
  })
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId, input,
    { onPrepared: async () => { assert.fail('wrong-kind locator reached durable custody') } }), /original locator is invalid/)
  assert.equal(appends, 0)
  const locator = { ...userLocator, inputKind: 'runtime_policy' as const }
  const result = await boundary.presentParticipantInput(boundary.threadId, input, { prepared: locator })
  assert.equal(appends, 1)
  assert.equal(result.state, 'uncertain')
  assert.equal(result.nativeInputId, null)
  assert.match(result.reason!, /different original identity/)
  assert.equal(boundary.nativeHeld, true)
})

test('a retained runtime policy delivery identity cannot be reused for user input or untyped history reconciliation', async () => {
  const boundary = new ManagedWireBoundary('runtime-policy-identity')
  await boundary.startManagedParticipant(managedRequest('runtime-policy-identity-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const input = { deliveryId: 'runtime-policy-original-identity', text: 'The exact policy text.', inputKind: 'runtime_policy' as const }
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'runtime-policy-identity-execution',
    custodyId: boundary.custodyId, deliveryId: input.deliveryId, nativeItemId: 'runtime-policy-identity-item',
    sourceName: 'original.jsonl', byteOffset: 2048, nextOrdinal: 25, inputKind: 'runtime_policy' as const }
  boundary.handlers.set('thread/managed/input', async params => {
    if (params.action === 'prepare') return { result: { state: 'prepared', inputKind: 'runtime_policy', locator } }
    return { result: { ...locator, state: 'accepted', clientId: input.deliveryId, turnId: null,
      source: 'canonical_history', contextApplied: true,
      record: { byteOffset: 2048, endByteOffset: 2500, ordinal: 25 } } }
  })
  assert.equal((await boundary.presentParticipantInput(boundary.threadId, input,
    { onPrepared: async () => undefined })).state, 'accepted')
  const before = boundary.calls.length
  await assert.rejects(boundary.presentParticipantInput(boundary.threadId,
    { deliveryId: input.deliveryId, text: input.text }), /changed its input kind/)
  await assert.rejects(boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId), /requires its original canonical locator/)
  await assert.rejects(boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null,
    { text: input.text, locator }), /changed its retained original kind/)
  assert.equal(boundary.calls.length, before)
})

test('runtime policy reconciliation reapplies the exact prior custody item without appending or releasing', async () => {
  const boundary = new ManagedWireBoundary('runtime-policy-cold')
  await boundary.startManagedParticipant(managedRequest('runtime-policy-cold-execution'))
  await boundary.holdManagedParticipant(boundary.threadId)
  const input = { deliveryId: 'runtime-policy-cold-original', text: 'Current roots Ultra and helpers Max; preserve parent-owned authority.',
    inputKind: 'runtime_policy' as const }
  const locator = { version: 1 as const, threadId: boundary.threadId, executionId: 'runtime-policy-cold-execution',
    custodyId: 'original-closed-native-custody', deliveryId: input.deliveryId, nativeItemId: 'original-policy-native-item',
    sourceName: 'original.jsonl', byteOffset: 8192, nextOrdinal: 75, inputKind: 'runtime_policy' as const }
  const next = { version: 1, sourceName: locator.sourceName, byteOffset: 9000, nextOrdinal: 80, inputKind: 'runtime_policy' }
  let scanned = 0
  boundary.handlers.set('thread/managed/input', async params => {
    assert.equal(params.action, 'reconcile')
    assert.equal(params.inputKind, input.inputKind)
    assert.equal(params.text, input.text)
    assert.equal(params.threadId, locator.threadId)
    assert.equal(params.executionId, locator.executionId)
    assert.equal(params.custodyId, boundary.custodyId, 'application belongs to the current Session')
    assert.notEqual(params.custodyId, locator.custodyId, 'the original receipt keeps its old custody')
    assert.deepEqual(params.locator, locator)
    scanned++
    const common = { ...locator, clientId: input.deliveryId, turnId: null, source: 'canonical_history' }
    if (scanned === 1) return { result: { ...common, state: 'more', cursor: next, contextApplied: null } }
    assert.deepEqual(params.cursor, next)
    return { result: { ...common, state: 'accepted', contextApplied: true,
      record: { byteOffset: 9000, endByteOffset: 9500, ordinal: 80 } } }
  })
  const before = boundary.calls.length
  const prepared = { text: input.text, inputKind: input.inputKind, locator }
  const first = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, null, prepared)
  assert.equal(first.result.state, 'uncertain')
  assert.equal(first.nextCursor, JSON.stringify(next))
  const final = await boundary.reconcileParticipantInput(boundary.threadId, input.deliveryId, first.nextCursor, prepared)
  assert.equal(final.result.state, 'accepted')
  assert.equal(final.result.nativeInputId, locator.nativeItemId)
  assert.equal(final.result.nativeTurnId, null)
  assert.equal(final.nextCursor, null)
  assert.equal(scanned, 2)
  assert.equal(boundary.nativeHeld, true)
  assert.equal(boundary.calls.slice(before).some(call => ['turn/start', 'turn/steer', 'turn/interrupt', 'thread/items/list'].includes(call.method)), false)
  assert.equal(boundary.calls.slice(before).some(call => call.method === 'thread/managed/control' && call.params.action === 'release'), false)
})

test('live interrupt binds the requester separately from the command and never confers sibling control', async () => {
  const boundary = new ManagedWireBoundary('live-root')
  const request = managedRequest('live-owner-execution')
  await boundary.startManagedParticipant(request)
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const member = { threadId: 'helper-A', parentThreadId: boundary.threadId, custodyId: 'A-original' }
  const sibling = { threadId: 'helper-B', parentThreadId: boundary.threadId, custodyId: 'B-original' }
  boundary.handlers.set('thread/managed/control', async () => ({ result: {
    executionId: request.executionId, custodyId: boundary.custodyId, held: false,
    commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
    activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
    helpersCoverage: 'current_family_incarnation', helperGeneration: 2, helperMembers: [member, sibling],
    familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0,
  } }))
  await boundary.readManagedHelperMembership(boundary.threadId, new AbortController().signal)
  const requester = { threadId: boundary.threadId, custodyId: boundary.custodyId, turnId: boundary.activeTurnId!, callId: 'stop-from-root' }
  const operation = { action: 'interruptOwned' as const, itemId: 'first', processId: '9182',
    custodyId: member.custodyId, operationId: 'stop-op', requester }
  await assert.rejects(boundary.controlManagedCommand(member.threadId, { ...operation,
    requester: { ...requester, custodyId: 'old' } }), /launching member or current root/)
  await assert.rejects(boundary.controlManagedCommand(member.threadId, { ...operation,
    requester: { ...requester, threadId: sibling.threadId, custodyId: sibling.custodyId } }), /launching member or current root/)
  await assert.rejects(boundary.controlManagedCommand(member.threadId, { ...operation, custodyId: 'old' }), /launching member or current root/)
  await assert.rejects(boundary.controlManagedCommand(member.threadId, { ...operation, action: 'interrupt' }), /exclusive to interruptOwned/)
  await assert.rejects(boundary.controlManagedCommand(member.threadId, { ...operation,
    requester: { ...requester, callId: '' } }), /requester.callId/)
  assert.equal(boundary.calls.some(call => call.method === 'thread/managed/command'), false)
  const received: unknown[] = []
  boundary.handlers.set('thread/managed/command', async params => {
    received.push(params)
    return { result: { executionId: request.executionId, custodyId: member.custodyId, operationId: operation.operationId,
      state: 'completed', result: { itemId: operation.itemId, processId: operation.processId, turnId: 'launch-turn',
        output: 'partial', totalOutputBytes: 7, omittedOutputBytes: 0,
        outputScope: 'retained_head_tail_snapshot', snapshotMode: 'operation',
        descendantStatus: 'unestablished', exited: false, exitCode: null, controlApplied: true, sourceCommandMatches: null } } }
  })
  const outcome = await boundary.controlManagedCommand(member.threadId, operation)
  assert.equal(outcome.result?.controlApplied, true)
  assert.equal(outcome.result?.exited, false)
  assert.equal(outcome.result?.output, 'partial')
  assert.deepEqual(received, [{ ...operation, threadId: member.threadId, executionId: request.executionId }])
  assert.equal(boundary.nativeHeld, false)
  assert.equal(boundary.calls.some(call => call.method === 'turn/interrupt'), false)
})

test('managed command sigterm requires custodyId, rejects chars, and records settled exit', async () => {
  const boundary = new ManagedWireBoundary('sigterm-owner')
  const request = managedRequest('sigterm-execution')
  await boundary.startManagedParticipant(request)
  const turnId = boundary.activeTurnId!
  const identity = { operationId: 'sigterm-op', itemId: 'cmd-1', processId: '42', custodyId: boundary.custodyId }
  await assert.rejects(boundary.controlManagedCommand(boundary.threadId,
    { ...identity, action: 'sigterm', custodyId: '' }), /custodyId/)
  await assert.rejects(boundary.controlManagedCommand(boundary.threadId,
    { ...identity, action: 'sigterm', chars: 'nope' }), /chars are only valid for managed command write/)
  boundary.handlers.set('thread/managed/command', async params => {
    assert.equal(params.action, 'sigterm')
    assert.equal(params.custodyId, boundary.custodyId)
    assert.equal(params.itemId, identity.itemId)
    assert.equal(params.processId, identity.processId)
    return { result: {
      executionId: request.executionId, custodyId: boundary.custodyId, operationId: params.operationId,
      state: 'completed', result: {
        itemId: identity.itemId, turnId, processId: identity.processId,
        output: 'terminated cleanly\n', totalOutputBytes: 19, omittedOutputBytes: 0,
        outputScope: 'retained_head_tail_snapshot', snapshotMode: 'operation',
        descendantStatus: 'settled', exited: true, exitCode: 143,
        controlApplied: true, sourceCommandMatches: null, error: null,
      },
    } }
  })
  const outcome = await boundary.controlManagedCommand(boundary.threadId, { ...identity, action: 'sigterm' })
  assert.equal(outcome.state, 'completed')
  assert.equal(outcome.reason, null)
  assert.equal(outcome.result?.controlApplied, true)
  assert.equal(outcome.result?.exited, true)
  assert.equal(outcome.result?.exitCode, 143)
  assert.equal(outcome.result?.descendantStatus, 'settled')
  const state = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(state.commands.find(cmd => cmd.itemId === identity.itemId)?.descendantStatus, 'settled')
})

test('managed code-mode terminate returns a terminal live Terminated outcome and settles on acknowledge', async () => {
  const boundary = new ManagedWireBoundary('code-mode-terminate')
  const request = managedRequest('code-mode-terminate-execution')
  await boundary.startManagedParticipant(request)
  const selectors = { turnId: boundary.activeTurnId!, callId: 'exec-1', cellId: 'cell-1', custodyId: boundary.custodyId }
  boundary.unresolvedCodeModeExecutions = [selectors]
  await boundary.completeTurn()
  const payload = { Terminated: { cell_id: selectors.cellId, content_items: [{ type: 'input_text', text: 'final output before termination' }] } }
  let acknowledged = false
  boundary.handlers.set('thread/managed/codeMode', async params => {
    assert.ok(params.action === 'terminate' || params.action === 'acknowledge')
    if (params.action === 'acknowledge') {
      acknowledged = true
      boundary.unresolvedCodeModeExecutions = []
    }
    return { result: {
      executionId: request.executionId, custodyId: boundary.custodyId, operationId: params.operationId,
      state: 'completed', result: {
        turnId: selectors.turnId, callId: selectors.callId, cellId: selectors.cellId,
        source: 'live', terminal: true, runtimeResponse: payload, acknowledged,
      },
    } }
  })
  const terminated = await boundary.controlManagedCodeMode(boundary.threadId, { ...selectors, operationId: 'term-1', action: 'terminate' })
  assert.equal(terminated.state, 'completed')
  assert.equal(terminated.reason, null)
  assert.equal(terminated.result?.terminal, true)
  assert.equal(terminated.result?.acknowledged, false)
  assert.deepEqual(terminated.result?.runtimeResponse, payload)
  const ack = await boundary.controlManagedCodeMode(boundary.threadId, { ...selectors, operationId: 'term-1', action: 'acknowledge' })
  assert.equal(ack.result?.acknowledged, true)
  assert.equal((await boundary.retireManagedParticipant(boundary.threadId)).state, 'retired')
})

test('helper member census reads open helpers with bounded concurrency in exact member order and detects mid-census family drift', async () => {
  const boundary = new ManagedWireBoundary('concurrent-helper-census-root')
  const request = managedRequest('concurrent-helper-execution')
  await boundary.startManagedParticipant(request)
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const helpers = Array.from({ length: 12 }, (_, i) => ({
    threadId: `internal-helper-${String(i).padStart(2, '0')}`,
    parentThreadId: boundary.threadId,
    custodyId: `helper-custody-${String(i).padStart(2, '0')}`,
  }))
  const helperByThread = new Map(helpers.map(h => [h.threadId, h]))
  let generation = 1
  let bumpGenerationMidCensus = false
  let inFlight = 0
  let maxInFlight = 0

  boundary.handlers.set('thread/managed/control', async params => {
    const root = params.threadId === boundary.threadId
    const member = helperByThread.get(String(params.threadId))
    return { result: {
      executionId: request.executionId,
      custodyId: root ? boundary.custodyId : member!.custodyId,
      held: true, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
      activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
      ...(root ? {
        helpersCoverage: 'current_family_incarnation',
        helperGeneration: generation,
        helperMembers: helpers,
        familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0,
      } : {}),
    } }
  })
  boundary.handlers.set('thread/read', async params => {
    const id = String(params.threadId)
    const isHelper = helperByThread.has(id)
    if (isHelper) {
      inFlight += 1
      maxInFlight = Math.max(maxInFlight, inFlight)
      // Reverse completion timing so later helpers finish before earlier helpers.
      const idx = Number(id.slice(-2))
      await new Promise(resolve => setTimeout(resolve, (12 - idx) * 5))
      if (bumpGenerationMidCensus && idx === 3) {
        bumpGenerationMidCensus = false
        generation += 1
      }
      inFlight -= 1
    }
    return { result: { thread: {
      id,
      parentThreadId: isHelper ? boundary.threadId : null,
      cwd: boundary.workspace, ephemeral: false, status: { type: 'idle' },
    } } }
  })
  boundary.handlers.set('thread/turns/list', async params => ({
    result: { data: params.threadId === boundary.threadId ? [] : [{ id: `turn-${String(params.threadId)}`, status: 'completed' }] },
  }))
  boundary.handlers.set('thread/goal/get', async params => ({
    result: { goal: params.threadId === boundary.threadId ? boundary.goal : null },
  }))
  boundary.handlers.set('thread/managed/commands', async params => ({
    result: { executionId: request.executionId, custodyId: params.custodyId,
      afterCommandSequence: 0, throughCommandSequence: 0, nextAfterCommandSequence: 0, hasMore: false, commands: [] },
  }))

  const state = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(state.freshness, 'fresh')
  assert.ok(maxInFlight > 1, `expected concurrent helper reads, observed maxInFlight=${maxInFlight}`)
  assert.ok(maxInFlight <= 8, `expected bounded concurrency <= 8, observed maxInFlight=${maxInFlight}`)
  assert.deepEqual(state.internalHelpers?.map(h => h.threadId), helpers.map(h => h.threadId))
  assert.deepEqual(state.internalHelpers?.map(h => h.control?.custodyId), helpers.map(h => h.custodyId))

  // Mid-census generation drift must still be caught by the post-census control read.
  bumpGenerationMidCensus = true
  const drifted = await boundary.readManagedParticipantState(boundary.threadId)
  assert.notEqual(drifted.freshness, 'fresh')
  assert.ok(drifted.readErrors.some(err => /native helper family changed during the member census/.test(err.reason)))
})

test('parkManagedParticipant marks open helpers suspended, preserves retired helpers, and matches subsequent native readback', async () => {
  const boundary = new ManagedWireBoundary('park-open-helper-root')
  const request = managedRequest('park-open-helper-execution')
  await boundary.startManagedParticipant(request)
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const openHelper = { threadId: 'park-open-helper-1', parentThreadId: boundary.threadId, custodyId: 'open-helper-custody', closed: false }
  const closedHelper = { threadId: 'park-closed-helper-2', parentThreadId: boundary.threadId, custodyId: 'closed-helper-custody',
    closed: true, retirementOperationId: 'retire-closed-helper-2', finalCommandSequence: 0 }
  let openHelperActiveInference = 1
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    const root = params.threadId === boundary.threadId
    assert.ok(root || params.threadId === openHelper.threadId, 'closed helper must not be polled')
    const helperInference = root ? 0 : openHelperActiveInference
    return { result: { executionId: request.executionId, custodyId: root ? boundary.custodyId : openHelper.custodyId,
      held: boundary.nativeHeld, commandSequence: 0, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [],
      activeInference: helperInference, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0,
      ...(root ? { helpersCoverage: 'current_family_incarnation', helperGeneration: 2, helperMembers: [openHelper, closedHelper],
        familyAdmittedTools: 0, familyActiveInference: openHelperActiveInference, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } : {}) } }
  })
  boundary.handlers.set('thread/read', async params => ({ result: { thread: { id: params.threadId,
    parentThreadId: params.threadId === boundary.threadId ? null : boundary.threadId,
    cwd: boundary.workspace, ephemeral: false, status: { type: 'idle' } } } }))
  boundary.handlers.set('thread/turns/list', async params => ({ result: { data: params.threadId === boundary.threadId
    ? [] : [{ id: 'open-helper-turn', status: 'completed' }] } }))
  boundary.handlers.set('thread/goal/get', async params => ({ result: { goal: params.threadId === boundary.threadId ? boundary.goal : null } }))
  boundary.handlers.set('thread/managed/commands', async params => ({ result: { executionId: request.executionId, custodyId: params.custodyId,
    afterCommandSequence: 0, throughCommandSequence: 0, nextAfterCommandSequence: 0, hasMore: false, commands: [] } }))

  // Restore original closed custody for the already-retired helper so the family census is fresh.
  await boundary.readManagedParticipantState(boundary.threadId)
  boundary.restoreClosedManagedCustody(closedHelper.threadId, [{
    custodyId: closedHelper.custodyId, executionId: request.executionId, nativeThreadId: closedHelper.threadId,
    finalCommandSequence: 0, commands: [], closedAt: '2026-12-03T00:00:00.000Z',
  }])

  // While open helper still has active inference, park returns retained_execution with lifecycle 'parking'.
  const retaining = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(retaining.state, 'retained_execution')
  assert.equal(retaining.participant.lifecycle, 'parking')
  const retainingOpen = retaining.participant.internalHelpers?.find(h => h.threadId === openHelper.threadId)
  const retainingClosed = retaining.participant.internalHelpers?.find(h => h.threadId === closedHelper.threadId)
  assert.equal(retainingOpen?.lifecycle, 'parking')
  assert.equal(retainingClosed?.lifecycle, 'retired')
  assert.equal(retainingClosed?.internalHelperClosed, true)

  // Once open helper settles, park transitions both root and open helper to 'suspended' while keeping closed helper 'retired'.
  openHelperActiveInference = 0
  const parked = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(parked.state, 'parked')
  assert.equal(parked.participant.lifecycle, 'suspended')
  const parkedOpen = parked.participant.internalHelpers?.find(h => h.threadId === openHelper.threadId)
  const parkedClosed = parked.participant.internalHelpers?.find(h => h.threadId === closedHelper.threadId)
  assert.equal(parkedOpen?.lifecycle, 'suspended')
  assert.equal(parkedOpen?.internalHelperClosed, undefined)
  assert.equal(parkedClosed?.lifecycle, 'retired')
  assert.equal(parkedClosed?.internalHelperClosed, true)

  const internalMap = (boundary as unknown as { managedParticipants: Map<string, { lifecycle: string }> }).managedParticipants
  assert.equal(internalMap.get(boundary.threadId)?.lifecycle, 'suspended')
  assert.equal(internalMap.get(openHelper.threadId)?.lifecycle, 'suspended')
  assert.equal(internalMap.get(closedHelper.threadId)?.lifecycle, 'retired')

  // A subsequent fresh readback matches the parked snapshot after stripping observedAt (enabling park receipt reuse).
  const fresh = await boundary.readManagedParticipantState(boundary.threadId)
  const stripObservedAt = (state: ManagedParticipantState): Record<string, unknown> => {
    const { observedAt: _ignored, internalHelpers, ...rest } = state
    return internalHelpers === undefined ? rest : { ...rest, internalHelpers: internalHelpers.map(stripObservedAt) }
  }
  assert.deepEqual(stripObservedAt(fresh), stripObservedAt(parked.participant))
})

test('parkManagedParticipant interrupts pure-timer clocksleep on a held internal helper and parks cleanly', async () => {
  for (const reason of ['operator_stop', 'usage_limited'] as const) {
    const boundary = new ManagedWireBoundary('park-helper-clocksleep-' + reason)
    const request = managedRequest('park-helper-clocksleep-' + reason)
    await boundary.startManagedParticipant(request)
    Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
    const helper = { threadId: 'helper-sleeping-' + reason, parentThreadId: boundary.threadId, custodyId: 'helper-sleep-custody-' + reason, closed: false }
    const helperTurnId = 'helper-sleep-turn-1'
    let helperAdmittedCalls: ManagedParticipantControl['admittedToolCalls'] = [
      { turnId: helperTurnId, callId: 'sleep-call-1', toolName: 'clocksleep', handler: 'other' },
      { turnId: helperTurnId, callId: 'sleep-call-2', toolName: 'clocksleep', handler: 'other' },
    ]
    const settledHelperCommand: ManagedParticipantRegisteredCommand = {
      commandSequence: 1, itemId: 'helper-finished-cmd', turnId: helperTurnId, processId: '41',
      cwd: boundary.workspace, status: 'completed', exitCode: 0, descendantStatus: 'settled', sourceCommandMatches: null,
    }
    boundary.handlers.set('thread/managed/control', async params => {
      if (params.action === 'hold') boundary.nativeHeld = true
      const root = params.threadId === boundary.threadId
      return { result: {
        executionId: request.executionId,
        custodyId: root ? boundary.custodyId : helper.custodyId,
        held: boundary.nativeHeld,
        commandSequence: root ? 0 : 1,
        admittedTools: root ? 0 : helperAdmittedCalls.length,
        admittedToolCalls: root ? [] : helperAdmittedCalls,
        unresolvedCodeModeExecutions: [],
        activeInference: 0,
        activeOwnerOperations: 0,
        blockedTools: 0,
        waitingInference: 0,
        ...(root ? {
          helpersCoverage: 'current_family_incarnation',
          helperGeneration: 1,
          helperMembers: [helper],
          familyAdmittedTools: helperAdmittedCalls.length,
          familyActiveInference: 0,
          familyWaitingInference: 0,
          familyActiveOwnerOperations: 0,
        } : {}),
      } }
    })
    boundary.handlers.set('thread/read', async params => ({ result: { thread: {
      id: params.threadId,
      parentThreadId: params.threadId === boundary.threadId ? null : boundary.threadId,
      cwd: boundary.workspace,
      ephemeral: false,
      status: { type: params.threadId === helper.threadId && helperAdmittedCalls.length > 0 ? 'active' : 'idle' },
    } } }))
    boundary.handlers.set('thread/turns/list', async params => ({ result: {
      data: params.threadId === boundary.threadId
        ? []
        : [{ id: helperTurnId, status: helperAdmittedCalls.length > 0 ? 'inProgress' : 'interrupted' }],
    } }))
    boundary.handlers.set('thread/goal/get', async params => ({
      result: { goal: params.threadId === boundary.threadId ? boundary.goal : null },
    }))
    boundary.handlers.set('thread/managed/commands', async params => {
      const isHelper = params.threadId === helper.threadId
      const after = Number(params.afterCommandSequence)
      const commands = isHelper && after < 1 ? [settledHelperCommand] : []
      return { result: {
        executionId: request.executionId,
        custodyId: params.custodyId,
        afterCommandSequence: after,
        throughCommandSequence: isHelper ? 1 : 0,
        nextAfterCommandSequence: isHelper ? 1 : 0,
        hasMore: false,
        commands,
      } }
    })
    boundary.handlers.set('turn/interrupt', async params => {
      assert.deepEqual(params, { threadId: helper.threadId, turnId: helperTurnId })
      helperAdmittedCalls = []
      return { result: {} }
    })

    const parked = await boundary.parkManagedParticipant(boundary.threadId, reason)
    assert.equal(parked.state, 'parked')
    assert.equal(parked.participant.lifecycle, 'suspended')
    const parkedHelper = parked.participant.internalHelpers?.find(item => item.threadId === helper.threadId)
    assert.equal(parkedHelper?.lifecycle, 'suspended')
    assert.equal(parkedHelper?.control?.admittedTools, 0)
    assert.deepEqual(parkedHelper?.control?.admittedToolCalls, [])
    assert.deepEqual(
      boundary.calls.filter(call => call.method === 'turn/interrupt').map(call => call.params),
      [{ threadId: helper.threadId, turnId: helperTurnId }],
    )
  }
})

test('parkManagedParticipant interrupts pure-timer clocksleep on a held root, handles delayed settle and already-completed race', async () => {
  // Delayed clear (clears on second readback poll after turn/interrupt).
  const delayed = new ManagedWireBoundary('park-root-clocksleep-delayed')
  const delayedRequest = managedRequest('park-root-clocksleep-delayed')
  await delayed.startManagedParticipant(delayedRequest)
  const rootTurnId = delayed.activeTurnId!
  let remainingPollsBeforeClear = 2
  let interrupted = false
  let rootAdmittedCalls: ManagedParticipantControl['admittedToolCalls'] = [
    { turnId: rootTurnId, callId: 'root-sleep-1', toolName: 'clocksleep', handler: 'other' },
  ]
  delayed.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') delayed.nativeHeld = true
    if (interrupted && rootAdmittedCalls.length > 0) {
      remainingPollsBeforeClear -= 1
      if (remainingPollsBeforeClear <= 0) rootAdmittedCalls = []
    }
    return { result: {
      executionId: delayedRequest.executionId,
      custodyId: delayed.custodyId,
      held: delayed.nativeHeld,
      commandSequence: 0,
      admittedTools: rootAdmittedCalls.length,
      admittedToolCalls: rootAdmittedCalls,
      unresolvedCodeModeExecutions: [],
      activeInference: 0,
      activeOwnerOperations: 0,
      blockedTools: 0,
      waitingInference: 0,
    } }
  })
  delayed.handlers.set('turn/interrupt', async params => {
    assert.deepEqual(params, { threadId: delayed.threadId, turnId: rootTurnId })
    interrupted = true
    return { result: {} }
  })
  const parked = await delayed.parkManagedParticipant(delayed.threadId, 'operator_stop')
  assert.equal(parked.state, 'parked')
  assert.equal(parked.participant.lifecycle, 'suspended')
  assert.equal(parked.participant.control?.admittedTools, 0)
  assert.deepEqual(
    delayed.calls.filter(call => call.method === 'turn/interrupt').map(call => call.params),
    [{ threadId: delayed.threadId, turnId: rootTurnId }],
  )

  // Benign race: turn completes naturally between readback and turn/interrupt.
  const raced = new ManagedWireBoundary('park-root-clocksleep-race')
  const racedRequest = managedRequest('park-root-clocksleep-race')
  await raced.startManagedParticipant(racedRequest)
  const racedTurnId = raced.activeTurnId!
  let racedCalls: ManagedParticipantControl['admittedToolCalls'] = [
    { turnId: racedTurnId, callId: 'root-sleep-race', toolName: 'clocksleep', handler: 'other' },
  ]
  raced.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') raced.nativeHeld = true
    return { result: {
      executionId: racedRequest.executionId,
      custodyId: raced.custodyId,
      held: raced.nativeHeld,
      commandSequence: 0,
      admittedTools: racedCalls.length,
      admittedToolCalls: racedCalls,
      unresolvedCodeModeExecutions: [],
      activeInference: 0,
      activeOwnerOperations: 0,
      blockedTools: 0,
      waitingInference: 0,
    } }
  })
  raced.handlers.set('turn/interrupt', async () => {
    racedCalls = []
    return raced.nativeError('turn/interrupt', 'no active turn to interrupt')
  })
  const racedParked = await raced.parkManagedParticipant(raced.threadId, 'usage_limited')
  assert.equal(racedParked.state, 'parked')
  assert.equal(racedParked.participant.lifecycle, 'suspended')
})

test('parkManagedParticipant never interrupts clocksleep when any other real work or restriction exists on that member', async () => {
  const cases: ReadonlyArray<{
    name: string
    setup: (boundary: ManagedWireBoundary, turnId: string) => Partial<ManagedParticipantControl> & {
      addUnsettledCommand?: boolean
      addPendingOwnerOperation?: boolean
      addUncertainInput?: boolean
    }
  }> = [
    {
      name: 'clocksleep plus non-clocksleep other tool (exec_command)',
      setup: (_boundary, turnId) => ({
        admittedTools: 2,
        admittedToolCalls: [
          { turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' },
          { turnId, callId: 'exec-1', toolName: 'exec_command', handler: 'other' },
        ],
      }),
    },
    {
      name: 'clocksleep plus dynamic tool (rh_mission)',
      setup: (_boundary, turnId) => ({
        admittedTools: 2,
        admittedToolCalls: [
          { turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' },
          { turnId, callId: 'dyn-1', toolName: 'rh_mission', handler: 'dynamic' },
        ],
      }),
    },
    {
      name: 'clocksleep with non-other handler',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [
          { turnId, callId: 'sleep-dyn', toolName: 'clocksleep', handler: 'dynamic' },
        ],
      }),
    },
    {
      name: 'clocksleep with unsettled command',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [{ turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' }],
        addUnsettledCommand: true,
      }),
    },
    {
      name: 'clocksleep with activeInference > 0',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [{ turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' }],
        activeInference: 1,
      }),
    },
    {
      name: 'clocksleep with activeOwnerOperations > 0',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [{ turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' }],
        activeOwnerOperations: 1,
      }),
    },
    {
      name: 'clocksleep with unresolvedCodeModeExecutions',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [{ turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' }],
        unresolvedCodeModeExecutions: [{ turnId, callId: 'code-1', cellId: 'cell-1' }],
      }),
    },
    {
      name: 'clocksleep with unsupportedReason',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [{ turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' }],
        unsupportedReason: 'unsupported_side_effect',
      }),
    },
    {
      name: 'clocksleep with uncertain input',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [{ turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' }],
        addUncertainInput: true,
      }),
    },
    {
      name: 'clocksleep with pending owner operation',
      setup: (_boundary, turnId) => ({
        admittedTools: 1,
        admittedToolCalls: [{ turnId, callId: 'sleep-1', toolName: 'clocksleep', handler: 'other' }],
        addPendingOwnerOperation: true,
      }),
    },
  ]

  for (const [index, entry] of cases.entries()) {
    let releaseOwner!: () => void
    let ownerEntered!: () => void
    const ownerReady = new Promise<void>(resolve => { ownerEntered = resolve })
    const ownerDone = new Promise<DynamicToolCallResult>(resolve => {
      releaseOwner = () => resolve({ success: true, contentItems: [{ type: 'inputText', text: 'done' }] })
    })
    const tool = {
      type: 'function' as const, name: 'hold_owner_op', description: 'Hold an in-flight owner op.',
      inputSchema: { type: 'object', properties: {}, additionalProperties: false },
    }
    const boundary = new ManagedWireBoundary('park-no-interrupt-' + index, {
      dynamicToolHandler: async () => {
        ownerEntered()
        return ownerDone
      },
    })
    const request = managedRequest('park-no-interrupt-' + index, { dynamicTools: [tool] })
    await boundary.startManagedParticipant(request)
    const turnId = boundary.activeTurnId!
    const spec = entry.setup(boundary, turnId)
    let pendingDelivery: Promise<void> | null = null
    if (spec.addUnsettledCommand) {
      boundary.nativeCommands.push({
        commandSequence: 1, itemId: 'running-cmd', turnId, processId: '99',
        cwd: boundary.workspace, status: 'running', exitCode: null, descendantStatus: 'unestablished', sourceCommandMatches: null,
      })
    }
    if (spec.addUncertainInput) {
      boundary.failedMethods.add('turn/steer')
      const uncertain = await boundary.presentParticipantInput(boundary.threadId, {
        deliveryId: 'uncertain-clocksleep', text: 'Pending input prevents clocksleep interrupt.',
      })
      assert.equal(uncertain.state, 'uncertain')
    }
    if (spec.addPendingOwnerOperation) {
      pendingDelivery = boundary.deliver({
        id: 'pending-op-' + index, method: 'item/tool/call',
        params: { threadId: boundary.threadId, turnId, callId: 'pending-op-' + index, tool: tool.name, arguments: {} },
      })
      await ownerReady
    }
    boundary.handlers.set('thread/managed/control', async params => {
      if (params.action === 'hold') boundary.nativeHeld = true
      return { result: {
        executionId: request.executionId,
        custodyId: boundary.custodyId,
        held: boundary.nativeHeld,
        commandSequence: boundary.nativeCommands.length,
        admittedTools: spec.admittedTools ?? 0,
        admittedToolCalls: spec.admittedToolCalls ?? [],
        unresolvedCodeModeExecutions: spec.unresolvedCodeModeExecutions ?? [],
        activeInference: spec.activeInference ?? 0,
        activeOwnerOperations: spec.activeOwnerOperations ?? 0,
        blockedTools: 0,
        waitingInference: 0,
        ...(spec.unsupportedReason !== undefined ? { unsupportedReason: spec.unsupportedReason } : {}),
      } }
    })

    try {
      const result = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
      assert.equal(result.state, 'retained_execution', entry.name)
      assert.equal(boundary.calls.some(call => call.method === 'turn/interrupt'), false, entry.name)
    } finally {
      releaseOwner()
      if (pendingDelivery) await pendingDelivery
    }
  }
})

test('parkManagedParticipant propagates non-race turn/interrupt RPC failures without claiming parked', async () => {
  const boundary = new ManagedWireBoundary('park-clocksleep-rpc-error')
  const request = managedRequest('park-clocksleep-rpc-error')
  await boundary.startManagedParticipant(request)
  const turnId = boundary.activeTurnId!
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    return { result: {
      executionId: request.executionId,
      custodyId: boundary.custodyId,
      held: boundary.nativeHeld,
      commandSequence: 0,
      admittedTools: 1,
      admittedToolCalls: [{ turnId, callId: 'sleep-rpc-fail', toolName: 'clocksleep', handler: 'other' }],
      unresolvedCodeModeExecutions: [],
      activeInference: 0,
      activeOwnerOperations: 0,
      blockedTools: 0,
      waitingInference: 0,
    } }
  })
  boundary.failedMethods.add('turn/interrupt')
  await assert.rejects(boundary.parkManagedParticipant(boundary.threadId, 'operator_stop'), /turn\/interrupt unavailable in fixture/)
  const after = await boundary.readManagedParticipantState(boundary.threadId)
  assert.equal(after.lifecycle, 'parking')
})

test('parkManagedParticipant fails closed with retained_execution when turn/interrupt does not clear clocksleep', async () => {
  const boundary = new ManagedWireBoundary('park-stuck-clocksleep')
  const request = managedRequest('park-stuck-clocksleep')
  await boundary.startManagedParticipant(request)
  const turnId = boundary.activeTurnId!
  const stuckCalls: ManagedParticipantControl['admittedToolCalls'] = [
    { turnId, callId: 'stuck-sleep', toolName: 'clocksleep', handler: 'other' },
  ]
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    return { result: {
      executionId: request.executionId,
      custodyId: boundary.custodyId,
      held: boundary.nativeHeld,
      commandSequence: 0,
      admittedTools: stuckCalls.length,
      admittedToolCalls: stuckCalls,
      unresolvedCodeModeExecutions: [],
      activeInference: 0,
      activeOwnerOperations: 0,
      blockedTools: 0,
      waitingInference: 0,
    } }
  })
  boundary.handlers.set('turn/interrupt', async () => ({ result: {} }))

  const result = await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')
  assert.equal(result.state, 'retained_execution')
  assert.equal(result.participant.lifecycle, 'parking')
  assert.equal(result.participant.control?.admittedTools, 1)
  assert.deepEqual(
    boundary.calls.filter(call => call.method === 'turn/interrupt').map(call => call.params),
    [{ threadId: boundary.threadId, turnId }],
  )
})

test('parkManagedParticipant under usage_limited interrupts sleeping helper while preserving continuing local compute on root', async () => {
  const boundary = new ManagedWireBoundary('park-quota-sleep-plus-local')
  const request = managedRequest('park-quota-sleep-plus-local')
  await boundary.startManagedParticipant(request)
  Object.assign(boundary, { nativeHelperPolicy: 'parent_owned_family_custody_v1' })
  const rootTurnId = boundary.activeTurnId!
  const helper = { threadId: 'helper-sleep-quota', parentThreadId: boundary.threadId, custodyId: 'helper-sleep-quota-custody', closed: false }
  const helperTurnId = 'helper-sleep-quota-turn'
  let helperCalls: ManagedParticipantControl['admittedToolCalls'] = [
    { turnId: helperTurnId, callId: 'quota-sleep', toolName: 'clocksleep', handler: 'other' },
  ]
  const localTarget = {
    executionId: request.executionId,
    nativeThreadId: boundary.threadId,
    custodyId: boundary.custodyId,
    turnId: rootTurnId,
    itemId: 'finite-calc',
    processId: '77',
  }
  boundary.nativeCommands.push({
    commandSequence: 1, itemId: localTarget.itemId, turnId: rootTurnId, processId: localTarget.processId,
    cwd: boundary.workspace, status: 'running', exitCode: null, descendantStatus: 'unestablished', sourceCommandMatches: null,
  })
  boundary.handlers.set('thread/managed/control', async params => {
    if (params.action === 'hold') boundary.nativeHeld = true
    const root = params.threadId === boundary.threadId
    return { result: {
      executionId: request.executionId,
      custodyId: root ? boundary.custodyId : helper.custodyId,
      held: boundary.nativeHeld,
      commandSequence: root ? boundary.nativeCommands.length : 0,
      admittedTools: root ? 0 : helperCalls.length,
      admittedToolCalls: root ? [] : helperCalls,
      unresolvedCodeModeExecutions: [],
      activeInference: 0,
      activeOwnerOperations: 0,
      blockedTools: 0,
      waitingInference: 0,
      ...(root ? {
        helpersCoverage: 'current_family_incarnation',
        helperGeneration: 1,
        helperMembers: [helper],
        familyAdmittedTools: helperCalls.length,
        familyActiveInference: 0,
        familyWaitingInference: 0,
        familyActiveOwnerOperations: 0,
      } : {}),
    } }
  })
  boundary.handlers.set('thread/read', async params => ({ result: { thread: {
    id: params.threadId,
    parentThreadId: params.threadId === boundary.threadId ? null : boundary.threadId,
    cwd: boundary.workspace,
    ephemeral: false,
    status: { type: 'idle' },
  } } }))
  boundary.handlers.set('thread/turns/list', async params => ({ result: {
    data: params.threadId === boundary.threadId
      ? [{ id: rootTurnId, status: 'inProgress' }]
      : [{ id: helperTurnId, status: helperCalls.length > 0 ? 'inProgress' : 'interrupted' }],
  } }))
  boundary.handlers.set('thread/goal/get', async params => ({
    result: { goal: params.threadId === boundary.threadId ? boundary.goal : null },
  }))
  boundary.handlers.set('thread/managed/commands', async params => {
    const isRoot = params.threadId === boundary.threadId
    const after = Number(params.afterCommandSequence)
    const commands = isRoot ? boundary.nativeCommands.filter(c => c.commandSequence > after) : []
    return { result: {
      executionId: request.executionId,
      custodyId: params.custodyId,
      afterCommandSequence: after,
      throughCommandSequence: isRoot ? boundary.nativeCommands.length : 0,
      nextAfterCommandSequence: isRoot ? boundary.nativeCommands.length : 0,
      hasMore: false,
      commands,
    } }
  })
  boundary.handlers.set('turn/interrupt', async params => {
    assert.deepEqual(params, { threadId: helper.threadId, turnId: helperTurnId })
    helperCalls = []
    return { result: {} }
  })

  const held = await boundary.parkManagedParticipant(boundary.threadId, 'usage_limited', undefined, [localTarget])
  assert.equal(held.state, 'inference_held_with_local_compute')
  assert.deepEqual(
    boundary.calls.filter(call => call.method === 'turn/interrupt').map(call => call.params),
    [{ threadId: helper.threadId, turnId: helperTurnId }],
  )
})
