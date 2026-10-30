import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import type { ManagedParticipantRequest, ManagedParticipantState, GoalEpochOperationContext } from '../../../packages/codex-thread-core/dist/index.js'
import type { MissionHostConfig } from './config.js'
import type { JsonObject, ParticipantMissionOwnerBridge } from './mission-bridge.js'
import { ParticipantMissionHost, type ParticipantBoundaryCallbacks, type ParticipantNativeExecution, type ParticipantOperationalControl } from './participant-host.js'
import { ParticipantStateStore, type ParticipantExecutionRecord } from './participant-state.js'
import { ParticipantControl } from './participant-control.js'

type Row = { record_kind: string; record_id: string; revision: number; payload_digest: string; document: JsonObject }
const row = (kind: string, id: string, document: JsonObject): Row => ({ record_kind: kind, record_id: id, revision: 1, payload_digest: 'a'.repeat(64), document: { record_id: id, ...document } })

function nativeState(id: string, request: ManagedParticipantRequest): ManagedParticipantState {
  const threadId = `thread-${id}`
  return { threadId, executionId: id, mode: request.mode, goal: { threadId, objective: request.objective,
    status: 'active', tokensUsed: 0, timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 }, threadStatus: 'idle', activeTurnId: null, latestTurn: null,
    descendants: [], nativeMaterialObservations: [], freshness: 'fresh', observedAt: '2026-10-29T00:00:00Z', readErrors: [], lifecycle: 'active', commands: [], commandCoverage: 'connection_lifetime',
    pendingOwnerOperations: 0, uncertainInputs: [], control: { executionId: id, custodyId: `custody-${id}`, held: false, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [], commandSequence: 0, activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 } } as ManagedParticipantState
}

async function harness(admit: ParticipantOperationalControl['admit'] = async callback => callback(),
  settle: ParticipantOperationalControl['settle'] = async callback => callback(), blocked: () => boolean = () => false) {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-participant-coordinator-'))
  const config = { runtimeDir: directory, statePath: path.join(directory, 'legacy.json'), goalsRoot: path.join(directory, 'goals'),
    missionId: 'mission', pollIntervalMs: 10 } as MissionHostConfig
  await fs.promises.mkdir(config.goalsRoot)
  const store = new ParticipantStateStore(path.join(directory, 'participants.json'), 'mission')
  await store.load()
  const rows = new Map<string, Row>()
  const callbacks = new Map<string, ParticipantBoundaryCallbacks>()
  const live = new Map<string, ManagedParticipantState>()
  const calls: Array<{ operation: string; execution: string }> = []
  let semanticCalls = 0
  let semanticFailure = false
  const bridge = {
    admitParticipantRuntime: async () => ({ status: 'admitted', mission_id: 'mission', writer_epoch: 2,
      writer_owner: 'mission-runtime:mission', writer_creation_basis: 'same-principal-continuation',
      project_commit: 7, current_root_digest: 'a'.repeat(64), canonical_authority_digest: 'b'.repeat(64) }),
    readOrganization: async (request: { mode: string; kind?: string; id?: string }) => request.mode === 'mission_execution' ? { mission_id: 'mission', effective: true, lifecycle: 'active', mission_continuation: 'continue', admitted_result: null } : ({ mission_id: 'mission', records: request.mode === 'read'
      ? [rows.get(`${request.kind}:${request.id}`)!] : [...rows.values()], next_after: null }),
    executeOrganizationOperation: async (request: { operation: string; input: JsonObject; operation_id: string }) => {
      calls.push({ operation: request.operation, execution: String(request.input.execution_id ?? '') })
      if (request.operation === 'report_execution') {
        const previous = rows.get(`participant:${request.input.participant_id}`)!
        const changed = { ...previous, revision: previous.revision + 1,
          document: { ...previous.document, execution_state: request.input.execution_state } }
        rows.set(`participant:${request.input.participant_id}`, changed)
        return { status: 'completed', operation_id: request.operation_id, result: {}, changes: [changed] }
      }
      return { status: 'completed', operation_id: request.operation_id, result: request.operation === 'bind_materialization' ? { disposition: 'continue' } : {}, changes: [] }
    },
    executeParticipantSemanticOperation: async () => { semanticCalls++; if (semanticFailure) throw new Error('lost response after committed original effect'); return { status: 'completed', error: null, result: { saved: true } } },
    originalParticipantOperation: async (operationId: string) => ({ state: 'effects_recorded', operation_id: operationId, effects: [{ command_id: 'original-command' }], final_response: 'unavailable' }),
    close: async () => undefined,
  } as unknown as ParticipantMissionOwnerBridge
  const native = (id: string, callback: ParticipantBoundaryCallbacks): ParticipantNativeExecution => ({
    start: async () => undefined, stop: async () => { calls.push({ operation: 'stop-native', execution: id }) },
    waitForFatalBoundaryFence: async () => undefined,
    restoreClosedManagedCustody: () => undefined,
    startManagedParticipant: async (request: ManagedParticipantRequest) => {
      assert.equal(request.executionId, id)
      live.set(id, nativeState(id, request))
      const identity = { threadId: `thread-${id}`, executionId: id, mode: request.mode }
      await callback.onManagedParticipantIdentityMaterialized({ ...identity, custodyId: `custody-${id}`, workspaceRoot: request.environments![0]!.cwd, activation: 'initial', objective: request.objective })
      calls.push({ operation: 'activate', execution: id })
      return identity
    },
    recoverManagedParticipant: async (threadId: string, request: ManagedParticipantRequest) => {
      await callback.onManagedParticipantIdentityMaterialized({ threadId, executionId: id, custodyId: `custody-${id}`, mode: request.mode, workspaceRoot: request.environments![0]!.cwd, activation: 'recover', objective: request.objective })
      const previous = live.get(id)!
      live.set(id, { ...previous, lifecycle: 'parking', control: { ...previous.control!, held: true } })
      return live.get(id)!
    },
    resumeManagedParticipant: async (threadId: string, request: ManagedParticipantRequest) => {
      await callback.onManagedParticipantIdentityMaterialized({ threadId, executionId: id, custodyId: `custody-${id}`, mode: request.mode, workspaceRoot: request.environments![0]!.cwd, activation: 'resume', objective: request.objective })
      const previous = live.get(id)!
      live.set(id, { ...previous, lifecycle: 'active', control: { ...previous.control!, held: false } })
      calls.push({ operation: 'activate', execution: id })
      return { threadId, executionId: id, mode: request.mode }
    },
    findMaterializedManagedParticipant: async () => null,
    readManagedParticipantState: async () => {
      const previous = live.get(id)!
      live.set(id, { ...previous, control: { ...previous.control!, commandSequence: previous.commands.length } })
      return live.get(id)!
    },
    holdManagedParticipant: async () => {
      const previous = live.get(id)!
      live.set(id, { ...previous, control: { ...previous.control!, held: true } })
      return live.get(id)!.control!
    },
    releaseManagedParticipant: async () => {
      const previous = live.get(id)!
      live.set(id, { ...previous, control: { ...previous.control!, held: false } })
      return live.get(id)!.control!
    },
    parkManagedParticipant: async () => ({ state: 'parked', participant: live.get(id)! }),
    retireManagedParticipant: async () => { calls.push({ operation: 'retire', execution: id }); return { state: live.get(id)!.commands.length ? 'retained_execution' : 'retired', participant: live.get(id)!, stopResult: null } },
  } as unknown as ParticipantNativeExecution)
  function createHost() {
    const host = new ParticipantMissionHost(config, bridge, { create(workspace, callback) {
      const id = path.basename(workspace).replace(/^participant-/, '')
      callbacks.set(id, callback)
      return native(id, callback)
    } }, null, store)
    host.installOwners({ inspect: async () => ({}), communicate: async () => ({}), formal: async () => ({}), formalTools: () => [],
      inputOpportunity: async () => undefined, reconcileInput: async () => undefined, responsibilityChanged: async () => undefined, organizationChanged: async () => [], calculation: async () => ({}),
      stopCalculations: async () => ({ status: 'ready' }), calculationMaterials: async () => [] },
    { admit, settle, blocked, pauseOperationIdentity: async () => 'fixture-original-pause', quotaSuspended: async () => undefined, changed: () => undefined })
    return host
  }
  const host = createHost()

  async function add(id: string, responsibility: string, role: ParticipantExecutionRecord['role'], assignmentId: string | null = null) {
    const workspaceRoot = path.join(config.goalsRoot, id)
    await fs.promises.mkdir(workspaceRoot)
    const participantId = `participant-${id}`
    if (!rows.has(`responsibility:${responsibility}`)) rows.set(`responsibility:${responsibility}`, row('responsibility', responsibility, {
      role: role === 'role1' ? 'role1' : 'investigation', parent_responsibility_id: null, lifecycle: 'active', current_holder_participant_id: participantId,
    }))
    if (assignmentId) rows.set(`assignment:${assignmentId}`, row('assignment', assignmentId, { lifecycle: 'active', parent_assignment_id: null, current_holder_participant_id: participantId, responsibility_id: responsibility }))
    rows.set(`participant:${participantId}`, row('participant', participantId, { status: 'active', responsibility_id: responsibility, assignment_id: assignmentId }))
    const request: ManagedParticipantRequest = { executionId: id, mode: 'goal', objective: 'Exact continuing fixture purpose', developerInstructions: 'Fixture only', dynamicTools: [], environments: [{ environmentId: 'local', cwd: workspaceRoot }] }
    const record: ParticipantExecutionRecord = { participantId, executionId: id, nativeThreadId: `thread-${id}`, nativeCustodyId: null, nativeCodeModeCollections: {}, closedNativeCustodies: {}, launchId: `launch-${id}`, dispatchId: `dispatch-${id}`,
      responsibilityId: responsibility, assignmentId, role, workspaceRoot, phase: 'suspended', request, originalOperationId: `dispatch-${id}`, dispatchRequest: {}, formalGrant: null,
      observationIncarnations: [], openingPortions: [], disposition: 'continue', failure: null, lastNativeState: null, createdAt: '2026-10-29T00:00:00Z', updatedAt: '2026-10-29T00:00:00Z' }
    await store.update(state => { state.executions[id] = record })
    live.set(id, nativeState(id, request))
  }
  async function waitFor(predicate: () => boolean) {
    const deadline = Date.now() + 3000
    while (!predicate()) { if (Date.now() >= deadline) throw new Error('fixture state did not arrive'); await new Promise(resolve => setTimeout(resolve, 5)) }
  }
  return { directory, store, rows, callbacks, live, calls, bridge, host, createHost, add, waitFor,
    get semanticCalls() { return semanticCalls }, loseSemanticReply() { semanticFailure = true },
    async cleanup() { await fs.promises.rm(directory, { recursive: true, force: true }) } }
}

test('runtime admission precedes organization recovery and repeats only for a new Host without resuming paused work', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  let releaseAdmission!: () => void
  const admissionGate = new Promise<void>(resolve => { releaseAdmission = resolve })
  const originalAdmission = h.bridge.admitParticipantRuntime.bind(h.bridge)
  const originalRead = h.bridge.readOrganization.bind(h.bridge)
  const events: string[] = []
  let initializing: Promise<void> | null = null
  h.bridge.admitParticipantRuntime = async () => {
    events.push('admission-enter')
    await admissionGate
    events.push('admission-complete')
    return originalAdmission()
  }
  h.bridge.readOrganization = async (...args) => { events.push('organization-read'); return originalRead(...args) }
  try {
    await h.add('root', 'mission.role1', 'role1')
    const retained = h.store.snapshot()
    initializing = h.host.initialize()
    await h.waitFor(() => events.length === 1)
    assert.deepEqual(events, ['admission-enter'])
    assert.equal(h.callbacks.size, 0)
    assert.deepEqual(h.calls, [])
    releaseAdmission()
    await initializing
    await h.host.initialize()
    assert.deepEqual(events, ['admission-enter', 'admission-complete', 'organization-read'])
    assert.deepEqual(h.store.snapshot(), retained)
    const successor = h.createHost()
    await successor.initialize()
    assert.deepEqual(events, ['admission-enter', 'admission-complete', 'organization-read',
      'admission-enter', 'admission-complete', 'organization-read'])
    assert.deepEqual(h.store.snapshot(), retained)
    assert.deepEqual(h.calls, [])
    assert.equal(h.callbacks.size, 0)
  } finally { releaseAdmission(); await initializing?.catch(() => undefined); await h.cleanup() }
})

test('failed runtime admission stops before bootstrap, recovery or native launch and preserves the original bootstrap identity', async () => {
  const h = await harness()
  const failure = new Error('actual writer admission failed')
  let admissions = 0
  let reads = 0
  h.bridge.admitParticipantRuntime = async () => { admissions++; throw failure }
  h.bridge.readOrganization = async () => { reads++; throw new Error('must not reach organization read') }
  try {
    const retained = h.store.snapshot()
    await assert.rejects(h.host.initialize(), error => error === failure)
    assert.equal(admissions, 1)
    assert.equal(reads, 0)
    assert.deepEqual(h.calls, [])
    assert.equal(h.callbacks.size, 0)
    assert.deepEqual(h.store.snapshot(), retained)
  } finally { await h.cleanup() }
})

test('runtime admission must acknowledge the selected Mission before startup continues', async () => {
  const h = await harness()
  h.bridge.admitParticipantRuntime = async () => ({ status: 'admitted', mission_id: 'another-mission' })
  h.bridge.readOrganization = async () => { throw new Error('must not reach organization read') }
  try {
    await assert.rejects(h.host.initialize(), /did not acknowledge the selected Mission/)
    assert.deepEqual(h.calls, [])
    assert.equal(h.callbacks.size, 0)
  } finally { await h.cleanup() }
})

test('investigation retirement preserves independent researcher execution and retains its own outstanding command', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('executive', 'investigation-A', 'executive')
    await h.add('researcher', 'investigation-A', 'researcher', 'assignment-A')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.calls.filter(call => call.operation === 'activate').length === 3)
    h.live.set('executive', { ...h.live.get('executive')!, commands: [{ itemId: 'calculation', turnId: 'old-turn', processId: 'original-process', status: 'inProgress', exitCode: null, descendantStatus: 'unestablished' }] })
    const old = h.rows.get('participant:participant-executive')!
    old.revision++
    old.document.status = 'retired'
    await h.host.freshOrganization({ mode: 'list' })
    await h.waitFor(() => h.host.lookupExecution('executive')?.phase === 'execution_custody')
    assert.equal(h.host.lookupExecution('researcher')!.phase, 'running')
    assert.equal(h.calls.some(call => call.execution === 'researcher' && ['retire', 'stop-native'].includes(call.operation)), false)
    assert.equal(h.calls.some(call => call.execution === 'executive' && call.operation === 'stop-native'), false)
    h.live.set('executive', { ...h.live.get('executive')!, commands: [] })
    h.host.wake()
    await h.waitFor(() => h.host.lookupExecution('executive')?.phase === 'retired')
    assert.equal(h.host.lookupExecution('researcher')!.phase, 'running')
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})

test('a lost scientific reply retains the original operation and never repeats its effect', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('root')?.phase === 'running')
    const callback = h.callbacks.get('root')!
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const call = { threadId: 'thread-root', turnId: 'turn', callId: 'save-one', tool: 'rh_mission', namespace: null,
      arguments: { operation: 'record_context', input: { fixture: 'exact effect request' } } }
    h.loseSemanticReply()
    const first = await callback.onDynamicToolCall(call, context)
    const repeat = await callback.onDynamicToolCall(call, context)
    assert.equal(first.success, false)
    assert.equal(repeat.success, false)
    assert.equal(h.semanticCalls, 1)
    assert.match(repeat.contentItems[0]!.text, /not_confirmed/)
    const id = (JSON.parse(first.contentItems[0]!.text) as { operation_id: string }).operation_id
    const recovered = await callback.onDynamicToolCall({ ...call, callId: 'read-original', tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: id } } }, context)
    assert.match(recovered.contentItems[0]!.text, /effects_recorded/)
    assert.match(recovered.contentItems[0]!.text, /unavailable/)
    assert.equal(h.semanticCalls, 1)
    await assert.rejects(callback.onDynamicToolCall({ ...call, callId: 'forged' }, { ...context, executionId: 'other-execution' } as GoalEpochOperationContext), /authenticated/)
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})


test('concurrent launch and recovery reserve one actual native materialization', async () => {
  const h = await harness()
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.host.initialize()
    const record = h.host.lookupExecution('root')!
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
    await Promise.all([privateHost.startExecution(record, true), privateHost.startExecution(record, true)])
    assert.equal(h.calls.filter(call => call.operation === 'activate' && call.execution === 'root').length, 1)
    await h.host.pause('operator_stop')
    await h.host.close()
  } finally { await h.cleanup() }
})

test('queued prepared-dispatch reconciliation preserves the actual materialized running execution', async () => {
  const deferred = () => {
    let resolve!: () => void
    const promise = new Promise<void>(accept => { resolve = accept })
    return { promise, resolve }
  }
  const firstDispatch = deferred(), secondAdmission = deferred()
  let admissionTail = Promise.resolve()
  let admissions = 0
  let secondFinished = false
  const h = await harness(<T>(action: () => Promise<T>): Promise<T> => {
    const ordinal = ++admissions
    const pending = admissionTail.then(async () => {
      if (ordinal === 2) await secondAdmission.promise
      try { return await action() }
      finally { if (ordinal === 2) secondFinished = true }
    })
    admissionTail = pending.then(() => undefined, () => undefined)
    return pending
  })
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    h.rows.set('responsibility:mission.role1', row('responsibility', 'mission.role1', {
      role: 'role1', parent_responsibility_id: null, lifecycle: 'active', current_holder_participant_id: 'participant-root',
      mandate: 'Retained actual dispatch fixture purpose',
    }))
    h.rows.set('participant:participant-root', row('participant', 'participant-root', {
      role: 'role1', status: 'active', responsibility_id: 'mission.role1', assignment_id: null,
    }))
    h.rows.set('launch:launch-root', row('launch', 'launch-root', {
      state: 'authorized', participant_id: 'participant-root', target_kind: 'responsibility', target_id: 'mission.role1',
    }))
    // Only the scientific request body is supplied by the fixture. The actual
    // run loop, persisted dispatch, admission, native binding and phase changes run.
    const requestFixture = h.host as unknown as { constructRequest(launch: Row, executionId: string, workspaceRoot: string): Promise<{
      request: ManagedParticipantRequest; role: 'role1'; responsibilityId: string; assignmentId: null; portions: []
    }> }
    requestFixture.constructRequest = async (_launch, executionId, workspaceRoot) => ({
      role: 'role1', responsibilityId: 'mission.role1', assignmentId: null, portions: [],
      request: { executionId, mode: 'goal', objective: 'Retained actual dispatch fixture purpose', developerInstructions: 'Fixture only',
        dynamicTools: [], environments: [{ environmentId: 'local', cwd: workspaceRoot }] },
    })
    const originals = new Map<string, JsonObject>()
    let dispatchEffects = 0, dispatchOriginalReads = 0
    const readOrganization = h.bridge.readOrganization.bind(h.bridge)
    h.bridge.readOrganization = async (request, binding, signal) => {
      if (request.mode === 'original_operation' && h.host.executions().some(item => item.originalOperationId === request.id)) {
        dispatchOriginalReads++
        return originals.get(request.id!) ?? { state: 'not_recorded' }
      }
      return readOrganization(request, binding, signal)
    }
    const executeOrganization = h.bridge.executeOrganizationOperation.bind(h.bridge)
    h.bridge.executeOrganizationOperation = async (request, binding, hostAction, signal) => {
      if (request.operation !== 'authorize_dispatch') return executeOrganization(request, binding, hostAction, signal)
      dispatchEffects++
      await firstDispatch.promise
      const receipt = { result: { disposition: 'dispatch' }, changes: [] }
      originals.set(request.operation_id, { state: 'organization_operation_recorded',
        original_command_result: { result: { organization: receipt } } })
      return { status: 'completed', operation_id: request.operation_id, ...receipt }
    }
    running = h.host.run(controller.signal)
    void running.catch(() => undefined)
    await h.waitFor(() => admissions === 2)
    const prepared = h.host.executions()[0]!
    assert.equal(prepared.phase, 'dispatch_prepared')
    assert.equal(prepared.nativeThreadId, null)
    assert.equal(dispatchEffects, 1)
    firstDispatch.resolve()
    await h.waitFor(() => h.host.lookupExecution(prepared.executionId)?.phase === 'running')
    const materialized = h.host.lookupExecution(prepared.executionId)!
    assert.equal(secondFinished, false, 'the stale reconciliation is still queued behind its admission barrier')
    assert.equal(materialized.nativeThreadId, `thread-${prepared.executionId}`)
    assert.equal(materialized.nativeCustodyId, `custody-${prepared.executionId}`)
    secondAdmission.resolve()
    await h.waitFor(() => secondFinished)
    const settled = h.host.lookupExecution(prepared.executionId)!
    assert.equal(settled.phase, 'running', 'an older queued dispatch must not overwrite actual materialization')
    assert.equal(settled.nativeThreadId, materialized.nativeThreadId)
    assert.equal(settled.nativeCustodyId, materialized.nativeCustodyId)
    assert.equal(settled.originalOperationId, prepared.originalOperationId)
    assert.deepEqual(settled.dispatchRequest, prepared.dispatchRequest)
    assert.ok(originals.has(settled.originalOperationId), 'retain the same actual owner authorization receipt')
    assert.equal(dispatchOriginalReads, 1, 'a settled dispatch needs no new original-operation reconciliation')
    assert.equal(dispatchEffects, 1)
    assert.equal(h.calls.filter(call => call.operation === 'activate').length, 1)
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally {
    firstDispatch.resolve()
    secondAdmission.resolve()
    controller.abort()
    await running?.catch(() => undefined)
    await h.cleanup()
  }
})

test('an ancestor assignment suspension reaches an independently hosted helper', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('researcher', 'investigation-A', 'researcher', 'assignment-A')
    await h.add('helper', 'investigation-A', 'helper', 'assignment-H')
    h.rows.get('assignment:assignment-H')!.document.parent_assignment_id = 'assignment-A'
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('helper')?.phase === 'running')
    const parent = h.rows.get('assignment:assignment-A')!
    parent.revision++
    parent.document.lifecycle = 'suspended'
    await h.host.freshOrganization({ mode: 'read', kind: 'assignment', id: 'assignment-A' })
    await h.waitFor(() => h.host.lookupExecution('helper')?.phase === 'suspended')
    assert.equal(h.host.lookupExecution('helper')!.disposition, 'suspend')
    assert.equal(h.host.lookupExecution('root')!.phase, 'running')
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})

test('overlapping stop reports share admitted Core writes and cannot revive a later suspended execution', async () => {
  let control!: ParticipantControl
  let blocked = false
  const h = await harness(action => control.admit(action), action => control.settle(action), () => blocked)
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  let releaseWrite!: () => void
  const finishWrite = new Promise<void>(resolve => { releaseWrite = resolve })
  let writeEntered = false, writerActive = false
  const reports: string[] = []
  control = new ParticipantControl({ directory: path.join(h.directory, 'control'),
    binding: { mission_id: 'mission', release_sha: 'a'.repeat(40), workspace_root: h.directory }, accountBinding: 'fixture-account',
    owners: { stop: async () => ({ state: 'completed', result: {} }), prepareResume: async () => ({ ready: true, result: {} }),
      prepareRecoverySource: async () => ({ state: 'completed', result: {} }), reconcileOperation: async () => ({ state: 'unknown', result: {} }),
      readCapacity: async () => { throw new Error('capacity is outside this fixture') } } })
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('executive', 'investigation-A', 'executive')
    running = h.host.run(controller.signal)
    void running.catch(() => undefined)
    await h.waitFor(() => h.host.executions().every(item => item.phase === 'running'))
    const oldRunning = h.host.lookupExecution('root')!
    const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
    h.bridge.executeOrganizationOperation = async (request, binding, hostAction, signal) => {
      assert.equal(writerActive, false, 'an internal report must not collide with another Core write')
      writerActive = true
      try {
        await new Promise(resolve => setImmediate(resolve))
        const result = await execute(request, binding, hostAction, signal)
        if (request.operation === 'report_execution') reports.push(String(request.input.execution_id))
        return result
      } finally { writerActive = false }
    }
    h.bridge.executeParticipantSemanticOperation = async () => {
      assert.equal(writerActive, false)
      writerActive = true; writeEntered = true
      try { await finishWrite; return { status: 'completed', error: null, result: { saved: true } } }
      finally { writerActive = false }
    }
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const save = h.callbacks.get('root')!.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'write-crossing-stop', tool: 'rh_mission', namespace: null,
      arguments: { operation: 'record_context', input: { fixture: 'already admitted write' } } }, context)
    await h.waitFor(() => writeEntered)
    blocked = true
    const firstPause = h.host.pause('operator_stop', 'same-stop')
    const secondPause = h.host.pause('operator_stop', 'same-stop')
    h.host.wake()
    await h.waitFor(() => h.host.executions().every(item => item.phase === 'suspended'))
    await h.host.freshOrganization({ mode: 'read', kind: 'participant', id: 'participant-root' })
    assert.deepEqual(reports, [], 'read access and native parking do not bypass the pending Core write')
    releaseWrite()
    assert.equal((await save).success, true)
    assert.equal((await firstPause).status, 'stopped')
    assert.equal((await secondPause).status, 'stopped')
    assert.deepEqual([...reports].sort(), ['executive', 'root'], 'each actual settled state is reported once across callers')
    const privateHost = h.host as unknown as { reportExecution(record: ParticipantExecutionRecord, state: 'running'): Promise<void> }
    await privateHost.reportExecution(oldRunning, 'running')
    assert.deepEqual([...reports].sort(), ['executive', 'root'])
    assert.equal(h.rows.get('participant:participant-root')!.document.execution_state, 'suspended')
    controller.abort()
    await running; running = null
    await h.host.close()
  } finally {
    releaseWrite(); blocked = true; controller.abort()
    await running?.catch(() => undefined)
    await control.close()
    await h.cleanup()
  }
})

test('a missing stop-report reply recovers its original report without repeating the effect', async () => {
  let tail = Promise.resolve()
  const serialize = <T>(action: () => Promise<T>): Promise<T> => {
    const pending = tail.then(action)
    tail = pending.then(() => undefined, () => undefined)
    return pending
  }
  const h = await harness(serialize, serialize)
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.host.initialize()
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
    await privateHost.startExecution(h.host.lookupExecution('root')!, true)
    const originals = new Map<string, JsonObject>()
    const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
    const read = h.bridge.readOrganization.bind(h.bridge)
    let effects = 0
    h.bridge.executeOrganizationOperation = async (request, binding, hostAction, signal) => {
      const response = await execute(request, binding, hostAction, signal)
      if (request.operation === 'report_execution' && request.input.execution_state === 'suspended') {
        effects++
        originals.set(request.operation_id, { state: 'organization_operation_recorded', original_command_result: {
          result: { organization: { result: response.result, changes: response.changes } },
        } })
        throw new Error('reply lost after original suspended report committed')
      }
      return response
    }
    h.bridge.readOrganization = async (request, binding, signal) => {
      if (request.mode === 'original_operation' && originals.has(request.id!)) return originals.get(request.id!)!
      return read(request, binding, signal)
    }
    await assert.rejects(h.host.pause('operator_stop', 'original-stop'), /reply lost/)
    assert.equal(effects, 1)
    assert.equal((await h.host.pause('operator_stop', 'original-stop')).status, 'stopped')
    assert.equal(effects, 1)
    assert.equal(originals.size, 1)
    assert.equal(h.rows.get('participant:participant-root')!.document.execution_state, 'suspended')
    await h.host.close()
  } finally { await h.cleanup() }
})

test('a successor receives the retained original response under fresh owner authorization', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('successor', 'mission.role1', 'role1')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('successor')?.phase === 'running')
    const context = (id: string) => ({ signal: new AbortController().signal, rootThreadId: `thread-${id}`, callerThreadId: `thread-${id}`,
      parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: id, mode: 'goal' }) as GoalEpochOperationContext
    const first = await h.callbacks.get('root')!.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'save', tool: 'rh_mission', namespace: null,
      arguments: { operation: 'record_context', input: { fixture: 'original saved response' } } }, context('root'))
    assert.equal(first.success, true)
    const operationId = (await import('node:crypto')).createHash('sha256').update(`root${String.fromCharCode(0)}save`).digest('hex')
    h.bridge.originalParticipantOperation = async () => ({ operation_id: operationId, state: 'effects_recorded', original_binding: {
      participant_id: 'participant-root', execution_id: 'root', native_thread_id: 'thread-root',
    } })
    const recovered = await h.callbacks.get('successor')!.onDynamicToolCall({ threadId: 'thread-successor', turnId: 'turn', callId: 'recover', tool: 'rh_mission_organization', namespace: null,
      arguments: { operation: 'original_operation', input: { operation_id: operationId } } }, context('successor'))
    assert.equal(recovered.success, true)
    assert.match(recovered.contentItems[0]!.text, /exact_host_retained_response/)
    assert.match(recovered.contentItems[0]!.text, /"saved":true/)
    assert.equal(h.semanticCalls, 1)
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})
