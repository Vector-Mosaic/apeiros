import assert from 'node:assert/strict'
import path from 'node:path'
import test from 'node:test'

import {
  CodexAppServerBoundary,
  goalConfigArgs,
  type BoundedGoalEpochRequest,
  type CodexAppServerBoundaryOptions,
  type DynamicToolCallResult,
  type GoalEpochNativeMaterialObservation,
  type GoalEpochStopContext,
  type GoalProcessConfig,
  type ThreadGoal,
  type ThreadGoalStatus,
} from './boundary.js'

const WORKSPACE = path.resolve('C:\\bounded-goal-workspace')
const READ_ROOT = path.resolve('C:\\bounded-goal-authority')
const ROOT_THREAD_ID = 'root-thread'
const ROOT_TURN_ID = 'root-turn'

const GOAL_POLICY: GoalProcessConfig = {
  permissionProfileId: 'rh-mission-test',
  expectedModelProvider: 'openai',
  expectedModel: 'gpt-5.6-sol',
  reasoningEffort: 'ultra',
  readOnlyRoots: [READ_ROOT],
}

const DYNAMIC_TOOL = {
  type: 'function' as const,
  name: 'preserve_effect',
  description: 'Preserve one bounded effect.',
  inputSchema: {
    type: 'object',
    properties: { value: { type: 'string' } },
    required: ['value'],
    additionalProperties: false,
  },
}

type RpcRecord = Readonly<{
  method: string
  params: Record<string, unknown>
}>

type ServerResponse = Readonly<{
  id: string | number
  result: DynamicToolCallResult
}>

function goal(
  threadId: string,
  status: ThreadGoalStatus = 'active',
  overrides: Partial<ThreadGoal> = {},
): ThreadGoal {
  return {
    threadId,
    objective: 'Advance one bounded mathematical research epoch.',
    status,
    tokensUsed: 0,
    timeUsedSeconds: 0,
    createdAt: 1,
    updatedAt: 1,
    ...overrides,
  }
}

function request(overrides: Partial<BoundedGoalEpochRequest> = {}): BoundedGoalEpochRequest {
  return {
    objective: 'Advance one bounded mathematical research epoch.',
    developerInstructions: 'Do the bounded work and preserve useful output.',
    dynamicTools: [],
    ...overrides,
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function paramsOf(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {}
}

async function waitUntil(predicate: () => boolean, description: string): Promise<void> {
  const deadline = Date.now() + 2_000
  while (!predicate()) {
    if (Date.now() >= deadline) {
      throw new Error('timed out waiting for ' + description)
    }
    await new Promise<void>((resolve) => setTimeout(resolve, 5))
  }
}

class FakeGoalBoundary extends CodexAppServerBoundary {
  readonly requests: RpcRecord[] = []
  readonly responses: ServerResponse[] = []
  readonly goals = new Map<string, ThreadGoal>()
  readonly childTree = new Map<string, string[]>()
  readonly activeTurns = new Map<string, string>()
  readonly failedMethods = new Set<string>()
  startResultOverrides: Record<string, unknown> = {}
  threadListPageOverride: ((params: Record<string, unknown>) => unknown) | null = null

  constructor(options: CodexAppServerBoundaryOptions = {}) {
    super('codex', WORKSPACE, {
      restartOnUnexpectedExit: false,
      goalPolicy: GOAL_POLICY,
      onGoalTermination: async () => undefined,
      onMissionFence: async () => undefined,
      ...options,
    })
  }

  protected override async ensureReady(): Promise<void> {
    return
  }

  protected override respondToServerRequest(
    requestId: string | number,
    result: DynamicToolCallResult,
  ): void {
    this.responses.push({ id: requestId, result })
  }

  protected override async request(method: string, input: unknown): Promise<any> {
    const params = paramsOf(input)
    this.requests.push({ method, params })
    if (this.failedMethods.has(method)) {
      throw new Error(method + ' failed by test')
    }
    if (method === 'thread/start') {
      return {
        result: {
          thread: { id: ROOT_THREAD_ID, status: { type: 'idle' } },
          modelProvider: 'openai',
          model: 'gpt-5.6-sol',
          reasoningEffort: 'ultra',
          cwd: WORKSPACE,
          activePermissionProfile: { id: 'rh-mission-test' },
          sandbox: { networkAccess: false },
          ...this.startResultOverrides,
        },
      }
    }
    if (method === 'thread/goal/set') {
      const threadId = String(params.threadId)
      const existing = this.goals.get(threadId)
      const next =
        typeof params.objective === 'string'
          ? goal(threadId, 'active', {
              objective: params.objective,
            })
          : {
              ...(existing ?? goal(threadId)),
              status: params.status as ThreadGoalStatus,
              updatedAt: (existing?.updatedAt ?? 1) + 1,
            }
      this.goals.set(threadId, next)
      if (typeof params.objective === 'string') {
        queueMicrotask(() => {
          void this.deliver({
            method: 'turn/started',
            params: { threadId, turn: { id: ROOT_TURN_ID } },
          })
        })
      }
      return { result: { goal: next } }
    }
    if (method === 'thread/goal/get') {
      return { result: { goal: this.goals.get(String(params.threadId)) ?? null } }
    }
    if (method === 'thread/goal/clear') {
      this.goals.delete(String(params.threadId))
      return { result: { cleared: true } }
    }
    if (method === 'thread/list') {
      if (this.threadListPageOverride) {
        return { result: this.threadListPageOverride(params) }
      }
      const parentThreadId = String(params.parentThreadId ?? '')
      const rows = this.childTree.get(parentThreadId) ?? []
      let offset = 0
      if (params.cursor !== undefined) {
        const match = typeof params.cursor === 'string' ? /^offset:(\d+)$/.exec(params.cursor) : null
        if (!match) {
          throw new Error('invalid fake thread/list cursor')
        }
        offset = Number(match[1])
      }
      const limit = Number(params.limit ?? 100)
      const end = Math.min(offset + limit, rows.length)
      return {
        result: {
          data: rows.slice(offset, end).map((id) => ({
            id,
            parentThreadId,
          })),
          nextCursor: end < rows.length ? 'offset:' + end : null,
        },
      }
    }
    if (method === 'thread/read') {
      const threadId = String(params.threadId)
      const activeTurnId = this.activeTurns.get(threadId)
      return {
        result: {
          thread: {
            id: threadId,
            status: { type: activeTurnId ? 'active' : 'idle' },
            turns: activeTurnId ? [{ id: activeTurnId, status: 'active' }] : [],
          },
        },
      }
    }
    if (
      method === 'turn/interrupt' ||
      method === 'thread/archive' ||
      method === 'thread/resume'
    ) {
      return { result: {} }
    }
    if (method === 'config/read') {
      return {
        result: {
          config: {
            model: 'gpt-5.6-sol',
            model_provider: 'openai',
            model_reasoning_effort: 'ultra',
          },
        },
      }
    }
    throw new Error('unexpected RPC method: ' + method)
  }

  async deliver(message: unknown): Promise<void> {
    await this.enqueueRuntimeMessage(message)
  }

  setGoalStatus(
    threadId: string,
    status: ThreadGoalStatus,
    overrides: Partial<ThreadGoal> = {},
  ): ThreadGoal {
    const next = {
      ...(this.goals.get(threadId) ?? goal(threadId)),
      status,
      updatedAt: (this.goals.get(threadId)?.updatedAt ?? 1) + 1,
      ...overrides,
    }
    this.goals.set(threadId, next)
    return next
  }
}

function spawnItem(
  childThreadId: string,
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    method: 'item/completed',
    params: {
      threadId: ROOT_THREAD_ID,
      turnId: ROOT_TURN_ID,
      completedAtMs: 1_800_000_000_000,
      item: {
        type: 'collabAgentToolCall',
        id: 'spawn-call-' + childThreadId,
        tool: 'spawnAgent',
        senderThreadId: ROOT_THREAD_ID,
        receiverThreadIds: [childThreadId],
        prompt: 'Investigate the assigned mathematical route.',
        ...overrides,
      },
    },
  }
}

function waitItem(childThreadId: string, message: string): Record<string, unknown> {
  return {
    method: 'item/completed',
    params: {
      threadId: ROOT_THREAD_ID,
      turnId: ROOT_TURN_ID,
      completedAtMs: 1_800_000_000_100,
      item: {
        type: 'collabAgentToolCall',
        id: 'wait-call-' + childThreadId,
        tool: 'wait',
        senderThreadId: ROOT_THREAD_ID,
        receiverThreadIds: [childThreadId],
        agentsStates: {
          [childThreadId]: { status: 'completed', message },
        },
      },
    },
  }
}

function dynamicToolRequest(
  requestId: string,
  threadId: string,
  callId: string,
  value: string,
): Record<string, unknown> {
  return {
    id: requestId,
    method: 'item/tool/call',
    params: {
      threadId,
      turnId: threadId === ROOT_THREAD_ID ? ROOT_TURN_ID : 'child-turn',
      callId,
      tool: 'preserve_effect',
      namespace: null,
      arguments: { value },
    },
  }
}

test('goalConfigArgs selects launch preferences and enforces process containment', () => {
  const args = goalConfigArgs(GOAL_POLICY, WORKSPACE)
  const joined = args.join('\n')

  assert.equal(args[0], '--strict-config')
  assert.match(joined, /default_permissions="rh-mission-test"/)
  assert.match(joined, /model="gpt-5\.6-sol"/)
  assert.match(joined, /model_provider="openai"/)
  assert.match(joined, /model_reasoning_effort="ultra"/)
  assert.match(joined, /network = \{ enabled = false \}/)
  assert.match(joined, /shell_environment_policy\.inherit="none"/)
  assert.doesNotMatch(joined, /agents\.max_depth|max_concurrent_threads_per_session/)
  assert.doesNotMatch(
    joined,
    /features\.(?:code_mode|code_mode_only|shell_tool|unified_exec)=false/,
  )
  assert.match(joined, /features\.shell_tool=true/)
  assert.doesNotMatch(joined, /features\.(?:code_mode|code_mode_only|unified_exec)=/)
  assert.doesNotMatch(joined, /mcp_servers\./)
  assert.match(joined, /features\.goals=true/)
  assert.match(joined, /features\.multi_agent_v2=true/)
  assert.doesNotMatch(joined, /windows\.sandbox/)
  assert.doesNotMatch(joined, /attestation|sessionId|nickname/)
})

test('start launches one bounded Goal with pinned root policy and simple state', async () => {
  const identities: unknown[] = []
  const boundary = new FakeGoalBoundary({
    onGoalEpochIdentityMaterialized: async (identity) => {
      identities.push(identity)
    },
  })

  const handle = await boundary.startBoundedGoalEpoch(request())
  const startCall = boundary.requests.find((entry) => entry.method === 'thread/start')
  assert.ok(startCall)
  assert.deepEqual(handle, { threadId: ROOT_THREAD_ID })
  assert.deepEqual(identities, [
    { threadId: ROOT_THREAD_ID, workspaceRoot: WORKSPACE },
  ])

  assert.equal(startCall.params.model, 'gpt-5.6-sol')
  assert.equal(startCall.params.modelProvider, 'openai')
  assert.equal(startCall.params.permissions, 'rh-mission-test')
  assert.equal(startCall.params.allowProviderModelFallback, false)
  assert.deepEqual(startCall.params.runtimeWorkspaceRoots, [WORKSPACE])
  const startConfig = startCall.params.config as Record<string, unknown>
  assert.equal('agents.max_depth' in startConfig, false)
  assert.equal('features.multi_agent_v2.max_concurrent_threads_per_session' in startConfig, false)
  assert.equal('features.code_mode' in startConfig, false)
  assert.equal('features.code_mode_only' in startConfig, false)
  assert.equal(startConfig['features.shell_tool'], true)
  assert.equal('features.unified_exec' in startConfig, false)
  assert.equal(
    Object.keys(startConfig).some((key) =>
      key.startsWith('mcp_servers.'),
    ),
    false,
  )
  assert.equal('nickname' in startCall.params, false)
  assert.equal('threadSource' in startCall.params, false)
  assert.equal('sessionId' in startCall.params, false)
  const goalSetCall = boundary.requests.find((entry) => entry.method === 'thread/goal/set')
  assert.ok(goalSetCall)
  assert.equal('tokenBudget' in goalSetCall.params, false)

  const state = await boundary.readGoalEpochState(ROOT_THREAD_ID)
  assert.equal(state.goal?.status, 'active')
  assert.equal(state.activeTurnId, ROOT_TURN_ID)
  assert.deepEqual(state.descendants, [])
  assert.deepEqual(state.nativeMaterialObservations, [])
  assert.equal('modelAttestation' in state, false)
  assert.equal('nativeDelegations' in state, false)

  await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
})

test('Core tracks platform-created children without imposing a local concurrency ceiling', async () => {
  const boundary = new FakeGoalBoundary()
  await boundary.startBoundedGoalEpoch(request())

  await boundary.deliver(spawnItem('child-a'))
  await boundary.deliver(spawnItem('child-b'))
  await boundary.deliver(spawnItem('child-c'))

  const state = await boundary.readGoalEpochState(ROOT_THREAD_ID)
  assert.deepEqual(
    state.descendants.map((entry) => entry.threadId),
    ['child-a', 'child-b', 'child-c'],
  )

  await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
})

test('post-launch model readbacks and reroute notifications do not gate valid work', async () => {
  const boundary = new FakeGoalBoundary()
  boundary.startResultOverrides = {
    modelProvider: 'provider-readback-drift',
    model: 'model-readback-drift',
    reasoningEffort: 'medium',
  }
  const handle = await boundary.startBoundedGoalEpoch(request())

  await boundary.deliver({
    method: 'thread/settings/updated',
    params: {
      threadId: ROOT_THREAD_ID,
      threadSettings: {
        model: 'settings-readback-drift',
        modelProvider: 'provider-readback-drift',
        effort: 'medium',
      },
    },
  })
  await boundary.deliver({
    method: 'model/rerouted',
    params: { threadId: ROOT_THREAD_ID, model: 'rerouted-readback' },
  })

  assert.deepEqual(handle, { threadId: ROOT_THREAD_ID })
  assert.equal((await boundary.readGoalEpochState(ROOT_THREAD_ID)).goal?.status, 'active')
  await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
})

test('early unrelated lifecycle notifications do not invalidate valid work', async () => {
  const boundary = new FakeGoalBoundary()
  await boundary.deliver({
    method: 'thread/started',
    params: { thread: { id: 'unrelated-child', parentThreadId: 'unrelated-root' } },
  })
  await boundary.deliver({
    method: 'turn/started',
    params: { threadId: 'unrelated-child', turn: { id: 'unrelated-turn' } },
  })

  const handle = await boundary.startBoundedGoalEpoch(request())
  await boundary.deliver({
    method: 'model/rerouted',
    params: { threadId: 'unrelated-child', model: 'gpt-other' },
  })
  assert.deepEqual(handle, { threadId: ROOT_THREAD_ID })
  const state = await boundary.readGoalEpochState(ROOT_THREAD_ID)
  assert.equal(state.activeTurnId, ROOT_TURN_ID)
  assert.deepEqual(state.descendants, [])

  await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
})

test('native assignments and completed outputs are preserved once as readable material', async () => {
  const observed: GoalEpochNativeMaterialObservation[] = []
  const boundary = new FakeGoalBoundary({
    onNativeMaterialObserved: async (material) => {
      observed.push(material)
    },
  })
  await boundary.startBoundedGoalEpoch(request())

  await boundary.deliver(spawnItem('child-a'))
  await boundary.deliver(spawnItem('child-a'))
  await boundary.deliver({
    method: 'turn/started',
    params: { threadId: 'child-a', turn: { id: 'child-turn-a' } },
  })
  await boundary.deliver(waitItem('child-a', 'A useful candidate lemma with a precise obstruction.'))

  const active = await boundary.readGoalEpochState(ROOT_THREAD_ID)
  assert.equal(observed.length, 2)
  assert.deepEqual(
    observed.map((entry) => [entry.materialKind, entry.content]),
    [
      ['assignment', 'Investigate the assigned mathematical route.'],
      ['output', 'A useful candidate lemma with a precise obstruction.'],
    ],
  )
  assert.equal(active.descendants[0]?.threadId, 'child-a')
  assert.equal(active.descendants[0]?.status, 'complete')
  assert.equal(active.nativeMaterialObservations.length, 2)
  assert.equal('sha256' in active.nativeMaterialObservations[0], false)
  assert.equal('eventOrdinal' in active.nativeMaterialObservations[0], false)
  assert.equal('custodyStatus' in active.nativeMaterialObservations[0], false)

  const completeGoal = boundary.setGoalStatus(ROOT_THREAD_ID, 'complete')
  await boundary.deliver({
    method: 'thread/goal/updated',
    params: { threadId: ROOT_THREAD_ID, goal: completeGoal },
  })
  const completed = await boundary.finalizeCompletedGoalEpoch(ROOT_THREAD_ID)
  assert.equal(completed.goal?.status, 'complete')
  assert.equal(completed.nativeMaterialObservations.length, 2)
  assert.deepEqual(
    completed.nativeMaterialObservations.map((entry) => entry.content),
    [
      'Investigate the assigned mathematical route.',
      'A useful candidate lemma with a precise obstruction.',
    ],
  )
})

test('completion keeps available child output despite irrelevant thread projection failure', async () => {
  const boundary = new FakeGoalBoundary()
  await boundary.startBoundedGoalEpoch(request())
  await boundary.deliver(spawnItem('child-b'))
  await boundary.deliver(waitItem('child-b', 'Retained completed output.'))
  boundary.failedMethods.add('thread/read')

  const completeGoal = boundary.setGoalStatus(ROOT_THREAD_ID, 'complete')
  await boundary.deliver({
    method: 'thread/goal/updated',
    params: { threadId: ROOT_THREAD_ID, goal: completeGoal },
  })
  const completed = await boundary.finalizeCompletedGoalEpoch(ROOT_THREAD_ID)

  assert.equal(completed.goal?.status, 'complete')
  assert.equal(
    completed.nativeMaterialObservations.some(
      (entry) => entry.materialKind === 'output' && entry.content === 'Retained completed output.',
    ),
    true,
  )
})

test('successful finalization accepts a blocked Goal after its root turn is inactive', async () => {
  const boundary = new FakeGoalBoundary()
  await boundary.startBoundedGoalEpoch(request())
  const blockedGoal = boundary.setGoalStatus(ROOT_THREAD_ID, 'blocked')
  await boundary.deliver({
    method: 'thread/goal/updated',
    params: { threadId: ROOT_THREAD_ID, goal: blockedGoal },
  })
  await boundary.deliver({
    method: 'turn/completed',
    params: {
      threadId: ROOT_THREAD_ID,
      turn: { id: ROOT_TURN_ID, status: 'completed' },
    },
  })

  const observed = await boundary.readGoalEpochState(ROOT_THREAD_ID)
  assert.equal(observed.goal?.status, 'blocked')
  assert.equal(observed.activeTurnId, null)

  const finalized = await boundary.finalizeCompletedGoalEpoch(ROOT_THREAD_ID)
  assert.equal(finalized.goal?.status, 'blocked')
  assert.equal(finalized.activeTurnId, null)
})

test('dynamic root effects are executed once and replayed from the internal dedup cache', async () => {
  const calls: string[] = []
  const boundary = new FakeGoalBoundary({
    dynamicToolHandler: async (call) => {
      calls.push(String(paramsOf(call.arguments).value))
      return {
        success: true,
        contentItems: [{ type: 'inputText', text: 'preserved' }],
      }
    },
  })
  await boundary.startBoundedGoalEpoch(request({ dynamicTools: [DYNAMIC_TOOL] }))

  await boundary.deliver(dynamicToolRequest('server-1', ROOT_THREAD_ID, 'effect-1', 'alpha'))
  await boundary.deliver(dynamicToolRequest('server-2', ROOT_THREAD_ID, 'effect-1', 'alpha'))

  assert.deepEqual(calls, ['alpha'])
  assert.equal(boundary.responses.length, 2)
  assert.deepEqual(boundary.responses[0]?.result, boundary.responses[1]?.result)

  await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
})

test('changed replay identity contains the unknown effect without executing it twice', async () => {
  const calls: string[] = []
  const stopContexts: GoalEpochStopContext[] = []
  const boundary = new FakeGoalBoundary({
    dynamicToolHandler: async (call) => {
      calls.push(String(paramsOf(call.arguments).value))
      return {
        success: true,
        contentItems: [{ type: 'inputText', text: 'preserved' }],
      }
    },
    onMissionFence: async (context) => {
      stopContexts.push(context)
    },
  })
  await boundary.startBoundedGoalEpoch(request({ dynamicTools: [DYNAMIC_TOOL] }))

  await boundary.deliver(dynamicToolRequest('server-1', ROOT_THREAD_ID, 'effect-1', 'alpha'))
  await boundary.deliver(dynamicToolRequest('server-2', ROOT_THREAD_ID, 'effect-1', 'changed'))
  await boundary.waitForFatalBoundaryFence()

  assert.deepEqual(calls, ['alpha'])
  assert.equal(boundary.responses[1]?.result.success, false)
  assert.match(boundary.responses[1]?.result.contentItems[0]?.text ?? '', /changed on replay/)
  assert.equal(stopContexts[0]?.reason, 'unknown_effect')
  assert.equal(stopContexts[0]?.containmentScope, 'mission_fence')
  assert.match(boundary.getReadyReason() ?? '', /contained a fatal condition/)
})

test('a child cannot invoke an effectful root tool', async () => {
  let handlerCalls = 0
  const stopContexts: GoalEpochStopContext[] = []
  const boundary = new FakeGoalBoundary({
    dynamicToolHandler: async () => {
      handlerCalls += 1
      return { success: true, contentItems: [{ type: 'inputText', text: 'unexpected' }] }
    },
    onMissionFence: async (context) => {
      stopContexts.push(context)
    },
  })
  await boundary.startBoundedGoalEpoch(request({ dynamicTools: [DYNAMIC_TOOL] }))
  await boundary.deliver(spawnItem('child-effect'))

  await boundary.deliver(dynamicToolRequest('server-child', 'child-effect', 'effect-child', 'x'))
  await boundary.waitForFatalBoundaryFence()

  assert.equal(handlerCalls, 0)
  assert.equal(boundary.responses[0]?.result.success, false)
  assert.equal(stopContexts[0]?.reason, 'mission_consistency_failure')
})

test('child spawn model metadata does not become a fatal containment gate', async () => {
  const observations: GoalEpochNativeMaterialObservation[] = []
  const boundary = new FakeGoalBoundary({
    onNativeMaterialObserved: async (observation) => {
      observations.push(observation)
    },
  })
  await boundary.startBoundedGoalEpoch(request())

  await boundary.deliver(
    spawnItem('child-model-metadata', {
      model: 'gpt-other',
      reasoningEffort: 'medium',
    }),
  )

  const state = await boundary.readGoalEpochState(ROOT_THREAD_ID)
  assert.equal(state.descendants[0]?.threadId, 'child-model-metadata')
  assert.equal(observations[0]?.materialKind, 'assignment')
  await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
})

test('provider usage limits automatically stop and retain truthful Goal status', async () => {
  const stopContexts: GoalEpochStopContext[] = []
  const boundary = new FakeGoalBoundary({
    onGoalTermination: async (context) => {
      stopContexts.push(context)
    },
  })
  await boundary.startBoundedGoalEpoch(request())
  const limitedGoal = boundary.setGoalStatus(ROOT_THREAD_ID, 'usageLimited', {
    tokensUsed: 500,
  })

  await boundary.deliver({
    method: 'thread/goal/updated',
    params: { threadId: ROOT_THREAD_ID, goal: limitedGoal },
  })
  await waitUntil(() => stopContexts.length === 1, 'usage_limited containment')
  await boundary.waitForFatalBoundaryFence()
  const result = await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
  const state = await boundary.readGoalEpochState(ROOT_THREAD_ID)

  assert.equal(stopContexts[0]?.reason, 'usage_limited')
  assert.equal(stopContexts[0]?.containmentScope, 'goal_local')
  assert.equal(result.goal?.status, 'usageLimited')
  assert.equal(state.goal?.status, 'usageLimited')
})

test('token usage is telemetry and does not stop an active Goal', async () => {
  const stopContexts: GoalEpochStopContext[] = []
  const boundary = new FakeGoalBoundary({
    onGoalTermination: async (context) => {
      stopContexts.push(context)
    },
  })
  await boundary.startBoundedGoalEpoch(request())
  const activeGoal = boundary.setGoalStatus(ROOT_THREAD_ID, 'active', {
    tokensUsed: Number.MAX_SAFE_INTEGER,
  })

  await boundary.deliver({
    method: 'thread/goal/updated',
    params: { threadId: ROOT_THREAD_ID, goal: activeGoal },
  })
  await new Promise<void>((resolve) => setImmediate(resolve))

  assert.equal(stopContexts.length, 0)
  assert.equal((await boundary.readGoalEpochState(ROOT_THREAD_ID)).goal?.status, 'active')
  await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
})

test('stop contains nested descendants deepest-first without subtree receipt proof', async () => {
  const boundary = new FakeGoalBoundary()
  boundary.childTree.set(ROOT_THREAD_ID, ['child'])
  boundary.childTree.set('child', ['grandchild'])
  boundary.childTree.set('grandchild', [])
  await boundary.startBoundedGoalEpoch(request())

  const result = await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
  const archives = boundary.requests
    .filter((entry) => entry.method === 'thread/archive')
    .map((entry) => String(entry.params.threadId))
  const state = await boundary.readGoalEpochState(ROOT_THREAD_ID)

  assert.equal(result.descendantsContained, 2)
  assert.deepEqual(archives.slice(0, 3), ['grandchild', 'child', ROOT_THREAD_ID])
  assert.deepEqual(
    state.descendants.map((entry) => [entry.threadId, entry.status]),
    [
      ['child', 'archived'],
      ['grandchild', 'archived'],
    ],
  )
  assert.equal('subtreeVerifiedAbsent' in result, false)
  assert.equal('recoveryDisposition' in result, false)
  assert.equal('receipt' in result, false)
})

test('dead-runner recovery paginates and contains more than 100 direct descendants', async () => {
  const boundary = new FakeGoalBoundary()
  const descendants = Array.from(
    { length: 205 },
    (_, index) => 'child-' + String(index).padStart(3, '0'),
  )
  boundary.childTree.set(ROOT_THREAD_ID, descendants)

  const result = await boundary.stopBoundedGoalEpoch(
    ROOT_THREAD_ID,
    'dead_runner_recovery',
    {
      phase: 'registered',
      expectedObjective: 'Advance one bounded mathematical research epoch.',
    },
  )
  const rootPages = boundary.requests.filter(
    (entry) =>
      entry.method === 'thread/list' && entry.params.parentThreadId === ROOT_THREAD_ID,
  )
  const archives = new Set(
    boundary.requests
      .filter((entry) => entry.method === 'thread/archive')
      .map((entry) => String(entry.params.threadId)),
  )

  assert.equal(result.descendantsContained, descendants.length)
  assert.deepEqual(
    rootPages.map((entry) => entry.params.cursor ?? null),
    [null, 'offset:100', 'offset:200'],
  )
  assert.deepEqual(rootPages[0]?.params.sourceKinds, [
    'cli',
    'vscode',
    'exec',
    'appServer',
    'subAgent',
    'subAgentReview',
    'subAgentCompact',
    'subAgentThreadSpawn',
    'subAgentOther',
    'unknown',
  ])
  assert.equal(descendants.every((threadId) => archives.has(threadId)), true)
  assert.equal(archives.has(ROOT_THREAD_ID), true)
})

test('malformed descendant pagination fails closed through process containment', async () => {
  const boundary = new FakeGoalBoundary()
  boundary.threadListPageOverride = () => ({ data: [], nextCursor: 42 })
  await boundary.startBoundedGoalEpoch(request())

  const result = await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')

  assert.equal(result.appServerTerminated, true)
  assert.equal(boundary.getReadyReason(), 'Goal containment required process termination')
})

test('non-advancing descendant pagination fails closed through process containment', async () => {
  const boundary = new FakeGoalBoundary()
  boundary.threadListPageOverride = () => ({ data: [], nextCursor: 'stuck' })
  await boundary.startBoundedGoalEpoch(request())

  const result = await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
  const listCalls = boundary.requests.filter((entry) => entry.method === 'thread/list')

  assert.equal(listCalls.length, 2)
  assert.equal(result.appServerTerminated, true)
  assert.equal(boundary.getReadyReason(), 'Goal containment required process termination')
})

test('repeated stop is idempotent and does not require matching stop choreography', async () => {
  const stopContexts: GoalEpochStopContext[] = []
  const boundary = new FakeGoalBoundary({
    onGoalTermination: async (context) => {
      stopContexts.push(context)
    },
  })
  await boundary.startBoundedGoalEpoch(request())

  const first = await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop')
  const second = await boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'boundary_shutdown')

  assert.equal(stopContexts.length, 1)
  assert.equal(first.goal?.status, 'paused')
  assert.equal(second.goal?.status, 'paused')
  assert.equal(second.threadId, first.threadId)
})

test('local containment completes even when the owner stop callback fails', async () => {
  const boundary = new FakeGoalBoundary({
    onGoalTermination: async () => {
      throw new Error('owner unavailable')
    },
  })
  await boundary.startBoundedGoalEpoch(request())

  await assert.rejects(
    boundary.stopBoundedGoalEpoch(ROOT_THREAD_ID, 'operator_stop'),
    /locally contained after its owner stop callback failed/,
  )
  const state = await boundary.readGoalEpochState(ROOT_THREAD_ID)
  assert.equal(state.goal?.status, 'paused')
  assert.equal(
    boundary.requests.some(
      (entry) =>
        entry.method === 'thread/archive' && entry.params.threadId === ROOT_THREAD_ID,
    ),
    true,
  )
})

test('generic thread mutation APIs stay disabled inside the dedicated Goal boundary', async () => {
  const boundary = new FakeGoalBoundary()
  await assert.rejects(boundary.resumeThread('any'), /disabled inside a bounded Goal boundary/)
  await assert.rejects(boundary.createThread('prompt'), /disabled inside a bounded Goal boundary/)
  await assert.rejects(
    boundary.submitPrompt('any', 'prompt'),
    /disabled inside a bounded Goal boundary/,
  )
  assert.equal(boundary.requests.length, 0)
})
