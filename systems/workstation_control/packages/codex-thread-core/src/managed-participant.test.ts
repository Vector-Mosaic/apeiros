import assert from 'node:assert/strict'
import path from 'node:path'
import test from 'node:test'

import {
  CodexAppServerBoundary,
  ManagedParticipantRecoveryPreflightError,
  boundaryErrorLogFields,
  type CodexAppServerBoundaryOptions,
  type DynamicToolCallResult,
  type GoalEpochOperationContext,
  type GoalProcessConfig,
  type ThreadGoal,
} from './boundary.js'
import { managedRegistrationAdmissionReady, projectManagedCapacity, type ManagedParticipantControl, type ManagedParticipantRequest,
  type ManagedParticipantRegisteredCommand } from './managed-participant.js'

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
      reasoningEffort: 'ultra',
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
        commandSequence: this.nativeCommands.length,
        admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: this.unresolvedCodeModeExecutions,
        activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 } }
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
    if (method === 'account/rateLimits/read') {
      return { result: { rateLimitsByLimitId: { codex: {
        limitId: 'codex',
        primary: { usedPercent: 63, windowDurationMins: 300, resetsAt: 1_800_000_000 },
        secondary: null,
      } } } }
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

test('managed roots preserve confinement and are independent of another participant lifetime', async () => {
  const first = new ManagedWireBoundary('native-first')
  const second = new ManagedWireBoundary('native-second')
  const firstIdentity = await first.startManagedParticipant(managedRequest('execution-first'))
  const secondIdentity = await second.startManagedParticipant(managedRequest('execution-second'))
  assert.deepEqual(firstIdentity, { threadId: 'native-first', executionId: 'execution-first', mode: 'goal' })
  assert.deepEqual(secondIdentity, { threadId: 'native-second', executionId: 'execution-second', mode: 'goal' })
  const start = first.calls.find((call) => call.method === 'thread/start')!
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

test('managed helper family custody prevents a false park and preserves each native member', async () => {
  const boundary = new ManagedWireBoundary('family-root')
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
  assert.equal((await boundary.parkManagedParticipant(boundary.threadId, 'operator_stop')).state, 'parked')
  present = false
  const missing = await boundary.readManagedParticipantState(boundary.threadId)
  assert.notEqual(missing.freshness, 'fresh')
  assert.ok(missing.readErrors.some(error => /disappeared/.test(error.reason)))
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
    if (params.action === 'read_helper_retirement') return { result: { helperRetirement: receipt } }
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

test('held owner input retains its original locator before canonical append without admitting cognition', async () => {
  const boundary = new ManagedWireBoundary('held-input')
  await boundary.startManagedParticipant(managedRequest('held-input-execution'))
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
    { onPrepared: async locator => { assert.deepEqual(locator, prepared); durable = true } })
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

test('same-connection capacity read preserves unavailable windows and makes no model-acceptance claim', async () => {
  const boundary = new ManagedWireBoundary()
  await boundary.startManagedParticipant(managedRequest())
  const before = boundary.calls.length
  const result = await boundary.readCapacity()
  assert.deepEqual(boundary.calls.slice(before).map((call) => call.method), ['account/rateLimits/read'])
  assert.equal(result.modelAcceptance, 'unverified')
  assert.equal(result.buckets[0]?.primary?.usedPercent, 63)
  assert.equal(result.buckets[0]?.secondary, null)
  const empty = projectManagedCapacity({
    rateLimits: { primary: { usedPercent: 0 } }, rateLimitsByLimitId: {},
  }, '2026-10-29T00:00:00.000Z')
  assert.deepEqual(empty.buckets, [])
  assert.throws(() => projectManagedCapacity({}, '2026-10-29T00:00:00.000Z'))
  assert.throws(() => projectManagedCapacity({ rateLimits: { primary: { usedPercent: null } } }, '2026-10-29T00:00:00.000Z'))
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
