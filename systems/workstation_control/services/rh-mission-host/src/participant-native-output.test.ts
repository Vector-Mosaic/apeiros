import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type {
  ManagedParticipantCodeModeExecution, ManagedParticipantCodeModeOperation, ManagedParticipantCodeModeOutcome,
  ManagedParticipantRequest, ManagedParticipantState,
} from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { ParticipantNativeExecution } from './participant-host.js'
import { participantDigest } from './participant-communications.js'
import { ParticipantNativeOutputCustody } from './participant-native-output.js'
import { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import { ParticipantStateStore, type ParticipantCodeModeCollection, type ParticipantExecutionRecord, type ParticipantRecoveryReference } from './participant-state.js'

const hash = (value: string): string => createHash('sha256').update(value).digest('hex')
const binding: ParticipantBinding = { participantId: 'participant-one', executionId: 'execution-one', nativeThreadId: 'native-thread-one' }
const custodyId = 'physical-native-session-one'
const cell: ManagedParticipantCodeModeExecution = { turnId: 'original-turn', callId: 'original-call', cellId: 'original-cell' }
const collectionKey = hash(JSON.stringify([custodyId, cell.turnId, cell.callId, cell.cellId]))
const operationId = (ordinal: number): string => hash(`${binding.executionId}\0host-code-mode:${collectionKey}:${ordinal}`)
const object = (value: unknown): JsonObject => {
  assert.ok(value !== null && typeof value === 'object' && !Array.isArray(value))
  return value as JsonObject
}

function pendingGate() {
  let release!: () => void
  const promise = new Promise<void>(resolve => { release = resolve })
  return { promise, release }
}

function execution(workspaceRoot: string): ParticipantExecutionRecord {
  const request: ManagedParticipantRequest = {
    executionId: binding.executionId, mode: 'goal', objective: 'Retain the actual unfinished scientific computation.',
    developerInstructions: 'Fixture only.', dynamicTools: [], environments: [{ environmentId: 'local', cwd: workspaceRoot }],
  }
  return {
    ...binding, nativeCustodyId: custodyId, nativeCodeModeCollections: {}, closedNativeCustodies: {}, launchId: 'launch-one', dispatchId: 'dispatch-one',
    responsibilityId: 'investigation-one', assignmentId: 'assignment-one', role: 'researcher', workspaceRoot,
    phase: 'suspending', request, originalOperationId: 'original-dispatch', dispatchRequest: {}, formalGrant: null,
    observationIncarnations: [], openingPortions: [], disposition: 'suspend', failure: null, lastNativeState: null,
    createdAt: '2026-10-29T00:00:00.000Z', updatedAt: '2026-10-29T00:00:00.000Z',
  }
}

function nativeOutcome(operation: ManagedParticipantCodeModeOperation, terminal: boolean): ManagedParticipantCodeModeOutcome {
  return {
    executionId: binding.executionId, custodyId, operationId: operation.operationId, state: 'completed', reason: null,
    result: { turnId: operation.turnId, callId: operation.callId, cellId: operation.cellId, source: 'live', terminal,
      runtimeResponse: { content: [{ type: 'text', text: terminal ? 'Exact terminal result: δ > 0 remains required.' : 'Exact partial result: ζ(s), pending continuation.' }],
        phase: terminal ? 'terminal' : 'yielded', retainedQualification: 'This output has not been scientifically adopted.' },
      acknowledged: false },
  }
}

class ControlledNativeOutput {
  actualCustodyId = custodyId
  held = true
  admittedTools = 0
  activeOwnerOperations = 0
  cells: ManagedParticipantCodeModeExecution[] = [cell]
  readonly calls: ManagedParticipantCodeModeOperation[] = []
  readonly originals = new Map<string, ManagedParticipantCodeModeOutcome>()
  readonly terminals: boolean[] = [true]
  onPoll: ((operation: ManagedParticipantCodeModeOperation) => Promise<ManagedParticipantCodeModeOutcome>) | null = null
  beforeAcknowledge: ((operation: ManagedParticipantCodeModeOperation, original: ManagedParticipantCodeModeOutcome) => Promise<void>) | null = null
  afterAcknowledge: (() => Promise<void>) | null = null

  read(): ManagedParticipantState {
    return {
      executionId: binding.executionId, threadId: binding.nativeThreadId, mode: 'goal',
      goal: { threadId: binding.nativeThreadId, objective: 'Exact retained computation.', status: 'paused', tokensUsed: 0, timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 },
      threadStatus: 'idle', activeTurnId: null, descendants: [], nativeMaterialObservations: [],
      freshness: 'fresh', observedAt: new Date().toISOString(), readErrors: [], lifecycle: 'parking',
      pendingOwnerOperations: 0, uncertainInputs: [], commands: [], commandCoverage: 'connection_lifetime', latestTurn: null,
      control: { executionId: binding.executionId, custodyId: this.actualCustodyId, held: this.held,
        commandSequence: 0,
        admittedTools: this.admittedTools,
        admittedToolCalls: this.admittedTools === 0 ? [] : [{ turnId: cell.turnId, callId: cell.callId,
          toolName: 'exec', handler: 'code_mode_execute', cellId: cell.cellId! }],
        unresolvedCodeModeExecutions: this.cells,
        activeInference: 0, activeOwnerOperations: this.activeOwnerOperations, blockedTools: 0, waitingInference: 0 },
    }
  }

  readonly boundary = {
    readManagedParticipantState: async (threadId: string) => { assert.equal(threadId, binding.nativeThreadId); return this.read() },
    controlManagedCodeMode: async (threadId: string, operation: ManagedParticipantCodeModeOperation): Promise<ManagedParticipantCodeModeOutcome> => {
      // Record attempted effects even when an invalid argument assertion throws;
      // the collector legitimately catches native failures as uncertain replies.
      this.calls.push({ ...operation })
      assert.equal(threadId, binding.nativeThreadId)
      assert.equal(operation.custodyId, custodyId)
      assert.equal(operation.turnId, cell.turnId)
      assert.equal(operation.callId, cell.callId)
      assert.equal(operation.cellId, cell.cellId)
      if (operation.action === 'readOperation') {
        return this.originals.get(operation.operationId) ?? {
          executionId: binding.executionId, custodyId, operationId: operation.operationId,
          state: 'absent', reason: 'No retained native original outcome.', result: null,
        }
      }
      if (operation.action === 'poll' || operation.action === 'terminate') {
        const result = this.onPoll ? await this.onPoll(operation) : nativeOutcome(operation, operation.action === 'terminate' ? true : (this.terminals.shift() ?? true))
        this.originals.set(operation.operationId, result)
        return result
      }
      const original = this.originals.get(operation.operationId)
      assert.ok(original?.result, 'acknowledgement requires the actual original native response')
      await this.beforeAcknowledge?.(operation, original)
      const acknowledged = { ...original, result: { ...original.result, acknowledged: true } }
      this.originals.set(operation.operationId, acknowledged)
      if (original.result.terminal) this.cells = this.cells.filter(item => item.cellId !== operation.cellId)
      await this.afterAcknowledge?.()
      return acknowledged
    },
  } as unknown as ParticipantNativeExecution
}

async function fixture(context: test.TestContext) {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-participant-native-output-'))
  context.after(async () => { await fs.promises.rm(directory, { recursive: true, force: true }) })
  const filename = path.join(directory, 'participants.json')
  const state = new ParticipantStateStore(filename, 'mission-rh')
  await state.load()
  await state.update(next => { next.executions[binding.executionId] = execution(directory) })
  const resultDirectory = path.join(directory, 'results'), operationDirectory = path.join(directory, 'operations')
  const results = new ParticipantResultCustody(resultDirectory)
  const operations = new ParticipantOperationCustody(operationDirectory, results)
  const native = new ControlledNativeOutput()
  let available = true
  const boundary = (id: string) => { assert.equal(id, binding.executionId); return available ? native.boundary : undefined }
  const output = new ParticipantNativeOutputCustody(state, operations, boundary)
  const restart = async () => {
    const nextState = new ParticipantStateStore(filename, 'mission-rh')
    await nextState.load()
    const nextOperations = new ParticipantOperationCustody(operationDirectory, new ParticipantResultCustody(resultDirectory))
    return { state: nextState, operations: nextOperations, output: new ParticipantNativeOutputCustody(nextState, nextOperations, boundary) }
  }
  return { filename, state, operations, native, output, restart, setAvailable(value: boolean) { available = value } }
}

function assertPending(value: JsonObject): void {
  assert.equal(value.status, 'pending')
  assert.equal(value.execution_id, binding.executionId)
  assert.ok(Array.isArray(value.pending) && value.pending.length > 0)
}

async function helperFixture(context: test.TestContext) {
  const h = await fixture(context)
  h.native.cells = []
  const threadId = 'organic-helper-thread', helperCustody = 'organic-helper-custody'
  let cells: ManagedParticipantCodeModeExecution[] = [cell]
  let visible = true, losePoll = false
  const calls: ManagedParticipantCodeModeOperation[] = []
  const originals = new Map<string, ManagedParticipantCodeModeOutcome>()
  const helperState = (): ManagedParticipantState => {
    const root = h.native.read()
    return { ...root, threadId, mode: 'turn', goal: null, internalHelperParentThreadId: binding.nativeThreadId,
      control: { ...root.control!, custodyId: helperCustody, unresolvedCodeModeExecutions: cells } }
  }
  const boundary = {
    readManagedParticipantState: async (id: string) => {
      if (id === threadId) {
        if (!visible) throw new Error('Original helper Session is absent')
        return helperState()
      }
      assert.equal(id, binding.nativeThreadId)
      const root = h.native.read()
      return { ...root, internalHelpers: visible ? [helperState()] : [], control: { ...root.control!,
        helpersCoverage: 'current_family_incarnation', helperGeneration: visible ? 1 : 0,
        helperMembers: visible ? [{ threadId, parentThreadId: binding.nativeThreadId, custodyId: helperCustody }] : [],
        familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } }
    },
    controlManagedCodeMode: async (id: string, operation: ManagedParticipantCodeModeOperation) => {
      assert.equal(id, threadId)
      assert.equal(operation.custodyId, helperCustody)
      calls.push({ ...operation })
      if (operation.action === 'poll') {
        if (losePoll) throw new Error('Reply lost after dispatch; original effect unknown')
        const result = { ...nativeOutcome(operation, true), custodyId: helperCustody }
        originals.set(operation.operationId, result)
        return result
      }
      const original = originals.get(operation.operationId)
      if (!original) return { executionId: binding.executionId, custodyId: helperCustody,
        operationId: operation.operationId, state: 'absent', reason: 'Original outcome unavailable', result: null }
      if (operation.action === 'readOperation') return original
      const acknowledged = { ...original, result: { ...original.result!, acknowledged: true } }
      originals.set(operation.operationId, acknowledged)
      cells = []
      return acknowledged
    },
  } as unknown as ParticipantNativeExecution
  return { ...h, threadId, helperCustody, calls, boundary,
    output: new ParticipantNativeOutputCustody(h.state, h.operations, () => boundary),
    setVisible(value: boolean) { visible = value }, setLosePoll(value: boolean) { losePoll = value } }
}

test('organic helper output retains its own native source and custody under the parent execution', async context => {
  const h = await helperFixture(context)
  const outcome = await h.output.collect(binding.executionId)
  assert.equal(outcome.status, 'ready')
  assert.deepEqual(h.calls.map(call => call.action), ['poll', 'acknowledge'])
  const helper = h.state.snapshot().executions[binding.executionId]!.nativeHelpers![h.threadId]!
  const key = hash(JSON.stringify([h.helperCustody, cell.turnId, cell.callId, cell.cellId]))
  assert.equal(helper.nativeCodeModeCollections[key]!.collected, true)
  assert.deepEqual(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections, {})
  const original = await h.operations.read(h.calls[0]!.operationId, { ...binding, nativeThreadId: h.threadId })
  assert.deepEqual(object(original.request).source, { kind: 'host_native_execution_observation',
    execution_id: binding.executionId, native_thread_id: h.threadId, custody_id: h.helperCustody,
    root_native_thread_id: binding.nativeThreadId, parent_native_thread_id: binding.nativeThreadId })
  const restarted = await h.restart()
  assert.deepEqual(restarted.state.snapshot().executions[binding.executionId]!.nativeHelpers![h.threadId], helper)
})

test('live collection preserves member reads and acknowledgement without copying each family control', async context => {
  const h = await helperFixture(context)
  const detached = context.mock.method(h.state, 'readExecution')
  const reads = context.mock.method(h.boundary, 'readManagedParticipantState')
  const previous = h.state.executionForPoll(binding.executionId)!
  const ready = await h.output.collect(binding.executionId)
  assert.equal(ready.status, 'ready')
  assert.deepEqual(reads.mock.calls.map(call => call.arguments[0]),
    [binding.nativeThreadId, binding.nativeThreadId, h.threadId, h.threadId])
  assert.deepEqual(h.calls.map(call => call.action), ['poll', 'acknowledge'])
  assert.equal(previous.nativeHelpers, undefined)
  const published = h.state.executionForPoll(binding.executionId)!
  const key = hash(JSON.stringify([h.helperCustody, cell.turnId, cell.callId, cell.cellId]))
  const head = published.nativeHelpers![h.threadId]!.nativeCodeModeCollections[key]!
  assert.equal(Object.isFrozen(head), true)
  assert.equal(head.collected, true)
  const receipt = object((ready.receipts as JsonObject[])[0])
  assert.equal(receipt.operation_id, head.lastRetainedOperationId)
  receipt.operation_id = 'changed outside'
  assert.equal(head.lastRetainedOperationId, h.calls[0]!.operationId)
  assert.equal(detached.mock.callCount(), 0)
})

test('missing helper or lost original poll never becomes a fresh root-labelled collection', async context => {
  const h = await helperFixture(context)
  h.setLosePoll(true)
  assertPending(await h.output.collect(binding.executionId))
  const restarted = await h.restart()
  const collector = new ParticipantNativeOutputCustody(restarted.state, restarted.operations, () => h.boundary)
  assertPending(await collector.collect(binding.executionId))
  assert.deepEqual(h.calls.map(call => call.action), ['poll', 'readOperation'])
  h.setVisible(false)
  assertPending(await collector.collect(binding.executionId))
  assert.equal(h.calls.length, 2)
  const helper = restarted.state.snapshot().executions[binding.executionId]!.nativeHelpers![h.threadId]!
  assert.equal(Object.values(helper.nativeCodeModeCollections)[0]!.pendingOperationId, h.calls[0]!.operationId)
  assert.deepEqual(helper.closedNativeCustodies, {})
})

test('collection waits for held and drained native admission before retaining a cell head', async context => {
  const h = await fixture(context)
  for (const admission of [
    { held: false, admittedTools: 0, activeOwnerOperations: 0 },
    { held: true, admittedTools: 1, activeOwnerOperations: 0 },
    { held: true, admittedTools: 0, activeOwnerOperations: 1 },
  ]) {
    Object.assign(h.native, admission)
    const outcome = await h.output.collect(binding.executionId)
    assertPending(outcome)
    assert.deepEqual(outcome.pending, [{ reason: 'native_collection_admission_not_settled' }])
    assert.deepEqual(outcome.receipts, [])
    assert.deepEqual(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections, {})
    assert.deepEqual(h.native.calls, [], 'no original poll is admitted from an unstable census')
  }
})

test('settled output history adds no execution rereads when a new cell needs collection', async context => {
  const counts: number[] = []
  for (const settledCount of [0, 64]) {
    const h = await fixture(context)
    await h.state.update(state => {
      const heads = state.executions[binding.executionId]!.nativeCodeModeCollections
      for (let i = 0; i < settledCount; i++) {
        const identity = { custodyId, turnId: 'previous-turn', callId: `previous-call-${i}`, cellId: `previous-cell-${i}` }
        const key = hash(JSON.stringify([custodyId, identity.turnId, identity.callId, identity.cellId]))
        heads[key] = { ...identity, ordinal: 0, pendingOperationId: null, collected: true,
          lastRetainedOperationId: hash(`${binding.executionId}\0host-code-mode:${key}:0`) }
      }
    })
    const roster = context.mock.method(h.state, 'snapshot')
    const detached = context.mock.method(h.state, 'readExecution')
    const scoped = context.mock.method(h.state, 'executionForPoll')
    const reads = context.mock.method(h.native.boundary, 'readManagedParticipantState')
    const outcome = await h.output.collect(binding.executionId)
    assert.equal(outcome.status, 'ready')
    assert.deepEqual(h.native.calls.map(call => [call.action, call.cellId]), [['poll', cell.cellId], ['acknowledge', cell.cellId]])
    assert.deepEqual(reads.mock.calls.map(call => call.arguments[0]), [binding.nativeThreadId, binding.nativeThreadId])
    assert.equal(roster.mock.callCount(), 0)
    assert.equal(detached.mock.callCount(), 0)
    assert.ok(scoped.mock.calls.every(call => call.arguments[0] === binding.executionId))
    counts.push(scoped.mock.callCount())
  }
  assert.ok(counts[0]! > 0)
  assert.equal(counts[1], counts[0])
})

test('ordinary terminal collection during admission drain leaves no stale Host collection or invented receipt', async context => {
  const h = await fixture(context)
  h.native.admittedTools = 1
  assertPending(await h.output.collect(binding.executionId))
  // Native execute/wait retains its ordinary result and clears the terminal
  // cell before dropping its tool admission. The Host never collected it.
  h.native.cells = []
  h.native.admittedTools = 0
  const outcome = await h.output.collect(binding.executionId)
  assert.equal(outcome.status, 'ready')
  assert.deepEqual(outcome.receipts, [])
  assert.deepEqual(h.native.calls, [])
  assert.deepEqual(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections, {})
})

test('a yielded cell remaining after admission drains uses the original retain and acknowledge path', async context => {
  const h = await fixture(context)
  h.native.admittedTools = 1
  assertPending(await h.output.collect(binding.executionId))
  h.native.admittedTools = 0
  const outcome = await h.output.collect(binding.executionId)
  assert.equal(outcome.status, 'ready')
  assert.deepEqual(h.native.calls.map(call => call.action), ['poll', 'acknowledge'])
  const retained = await h.operations.read(operationId(0), binding)
  assert.equal(retained.state, 'completed')
  assert.equal(object(retained.response).state, 'completed')
  assert.equal(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.collected, true)
})

test('partial output is retained before acknowledgement and the next ordinal collects terminal output', async context => {
  const h = await fixture(context)
  h.native.terminals.splice(0, 1, false, true)
  h.native.onPoll = async operation => {
    const durable = await new ParticipantStateStore(h.filename, 'mission-rh').load()
    assert.equal(durable.executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.pendingOperationId, operation.operationId)
    const original = await h.operations.read(operation.operationId, binding)
    assert.equal(original.state, 'pending', 'admit the exact original request before polling native output')
    assert.deepEqual(original.request, { tool: 'host_code_mode_collection',
      source: { kind: 'host_native_execution_observation', execution_id: binding.executionId, native_thread_id: binding.nativeThreadId, custody_id: custodyId },
      operation: { ...operation, action: 'poll' } })
    return nativeOutcome(operation, h.native.terminals.shift()!)
  }
  h.native.beforeAcknowledge = async (operation, response) => {
    const original = await h.operations.read(operation.operationId, binding)
    assert.equal(original.state, 'completed', 'preserve the complete received response before acknowledging it')
    assert.deepEqual(original.response, response)
    assert.equal(original.success, true)
  }
  const partial = await h.output.collect(binding.executionId)
  assertPending(partial)
  assert.deepEqual(h.native.calls.map(call => call.action), ['poll', 'acknowledge'])
  const first = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  assert.equal(first.ordinal, 1)
  assert.equal(first.pendingOperationId, null)
  assert.equal(first.lastRetainedOperationId, operationId(0))
  assert.equal(first.collected, false)
  assert.equal(object((await h.operations.read(operationId(0), binding)).response!.result).terminal, false)
  const terminal = await h.output.collect(binding.executionId)
  assert.equal(terminal.status, 'ready')
  assert.deepEqual(h.native.calls.filter(call => call.action === 'poll').map(call => call.operationId), [operationId(0), operationId(1)])
  const second = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  assert.equal(second.pendingOperationId, null)
  assert.equal(second.lastRetainedOperationId, operationId(1))
  assert.equal(second.collected, true)
  assert.equal(h.native.cells.length, 0)
  assert.ok(Array.isArray(terminal.receipts))
  const receipt = terminal.receipts.map(object).find(item => item.operation_id === operationId(1))
  assert.ok(receipt)
  assert.match(String(receipt.request_digest), /^[0-9a-f]{64}$/)
  assert.notEqual(receipt.reference, undefined)
})

test('concurrent collection of one execution coalesces into one native poll and acknowledgement', async context => {
  const h = await fixture(context)
  const entered = pendingGate(), release = pendingGate()
  context.after(() => release.release())
  h.native.onPoll = async operation => { entered.release(); await release.promise; return nativeOutcome(operation, true) }
  const first = h.output.collect(binding.executionId)
  await Promise.race([entered.promise, first.then(() => { throw new Error('Collection completed without entering the controlled poll.') })])
  const second = h.output.collect(binding.executionId)
  release.release()
  const outcomes = await Promise.all([first, second])
  assert.deepEqual(outcomes.map(item => item.status), ['ready', 'ready'])
  assert.equal(h.native.calls.filter(call => call.action === 'poll').length, 1)
  assert.equal(h.native.calls.filter(call => call.action === 'acknowledge').length, 1)
})

test('a lost first poll reply survives restart and an absent native receipt never licenses another poll', async context => {
  const h = await fixture(context)
  h.native.onPoll = async () => { throw new Error('Lost original poll acknowledgement.') }
  assertPending(await h.output.collect(binding.executionId))
  assert.equal((await h.operations.read(operationId(0), binding)).state, 'pending')
  h.native.cells = []
  const restarted = await h.restart()
  assertPending(await restarted.output.collect(binding.executionId))
  assertPending(await restarted.output.collect(binding.executionId))
  assert.equal(h.native.calls.filter(call => call.action === 'poll').length, 1)
  assert.equal(h.native.calls.filter(call => call.action === 'acknowledge').length, 0)
  assert.ok(h.native.calls.filter(call => call.action === 'readOperation').length >= 1)
  assert.ok(h.native.calls.every(call => call.operationId === operationId(0)))
  assert.equal(restarted.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.pendingOperationId, operationId(0))
  assert.equal(restarted.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.collected, false,
    'a drained empty census does not settle an earlier uncertain original')
})

test('lost acknowledgement is reconciled from the retained head after its terminal cell disappears', async context => {
  const h = await fixture(context)
  h.native.afterAcknowledge = async () => { throw new Error('Native accepted acknowledgement but its reply was lost.') }
  assertPending(await h.output.collect(binding.executionId))
  assert.equal(h.native.cells.length, 0, 'native terminal acknowledgement already removed the cell')
  assert.equal(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.pendingOperationId, operationId(0))
  const retained = await h.operations.read(operationId(0), binding)
  assert.equal(retained.state, 'completed')
  assert.equal(object(retained.response!.result).acknowledged, false, 'the original pre-acknowledgement response remains exact')
  const acknowledged = h.native.originals.get(operationId(0))!
  const reordered = Object.fromEntries(Object.entries(acknowledged.result!.runtimeResponse).reverse())
  assert.notEqual(JSON.stringify(reordered), JSON.stringify(object(retained.response!.result).runtimeResponse))
  h.native.originals.set(operationId(0), { ...acknowledged, result: { ...acknowledged.result!, runtimeResponse: reordered } })
  h.native.afterAcknowledge = null
  const restarted = await h.restart()
  const settled = await restarted.output.collect(binding.executionId)
  assert.equal(settled.status, 'ready')
  assert.equal(h.native.calls.filter(call => call.action === 'poll').length, 1)
  assert.ok(h.native.calls.some(call => call.action === 'readOperation' && call.operationId === operationId(0)))
  const head = restarted.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  assert.equal(head.collected, true)
  assert.equal(head.pendingOperationId, null)
  assert.deepEqual((await restarted.operations.read(operationId(0), binding)).response, retained.response)
})

test('an unresolved start stays pending until native supplies the exact cell for its original turn and call', async context => {
  const h = await fixture(context)
  h.native.cells = [{ ...cell, cellId: null }]
  assertPending(await h.output.collect(binding.executionId))
  assert.equal(h.native.calls.length, 0)
  const unknownKey = hash(JSON.stringify([custodyId, cell.turnId, cell.callId, null]))
  assert.ok(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[unknownKey])
  h.native.cells = [cell]
  assert.equal((await h.output.collect(binding.executionId)).status, 'ready')
  const heads = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections
  assert.equal(heads[unknownKey], undefined)
  assert.equal(heads[collectionKey]!.collected, true)
  assert.deepEqual(h.native.calls.filter(call => call.action === 'poll').map(call => call.operationId), [operationId(0)])
})

test('new output arriving during terminal acknowledgement prevents a ready result', async context => {
  const h = await fixture(context)
  h.native.afterAcknowledge = async () => { h.native.cells = [{ turnId: 'later-turn', callId: 'later-call', cellId: 'later-cell' }] }
  assertPending(await h.output.collect(binding.executionId))
  assert.equal(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.collected, true)
  assert.equal((await h.operations.read(operationId(0), binding)).state, 'completed')
  assert.equal(h.native.calls.filter(call => call.action === 'poll').length, 1)
  assert.equal(h.native.calls.filter(call => call.action === 'acknowledge').length, 1)
})

test('changed physical custody or an unavailable original boundary remains pending', async context => {
  const h = await fixture(context)
  h.native.actualCustodyId = 'different-physical-native-session'
  assertPending(await h.output.collect(binding.executionId))
  assert.equal(h.native.calls.length, 0)
  h.native.actualCustodyId = custodyId
  h.setAvailable(false)
  assertPending(await h.output.collect(binding.executionId))
  assert.equal(h.native.calls.length, 0)
})

test('failed durable result retention never acknowledges away the native output', async context => {
  const h = await fixture(context)
  const completion = context.mock.method(h.operations, 'complete', async () => { throw new Error('Fixture durable response publication failure.') })
  await assert.rejects(h.output.collect(binding.executionId), /Fixture durable response publication failure/)
  completion.mock.restore()
  assert.equal(h.native.calls.filter(call => call.action === 'poll').length, 1)
  assert.equal(h.native.calls.filter(call => call.action === 'acknowledge').length, 0)
  assert.equal(h.native.cells.length, 1)
  assert.equal((await h.operations.read(operationId(0), binding)).state, 'pending')
  const restarted = await h.restart()
  assert.equal((await restarted.output.collect(binding.executionId)).status, 'ready')
  assert.equal(h.native.calls.filter(call => call.action === 'poll').length, 1, 'recover the same native receipt instead of issuing another poll')
  assert.equal(h.native.calls.filter(call => call.action === 'acknowledge').length, 1)
})

test('a returned source or identity mismatch cannot be acknowledged as this cell output', async context => {
  const variants: Array<(value: ManagedParticipantCodeModeOutcome) => ManagedParticipantCodeModeOutcome> = [
    value => ({ ...value, executionId: 'other-execution' }),
    value => ({ ...value, custodyId: 'other-custody' }),
    value => ({ ...value, operationId: 'other-original-operation' }),
    value => ({ ...value, result: { ...value.result!, turnId: 'other-turn' } }),
    value => ({ ...value, result: { ...value.result!, callId: 'other-call' } }),
    value => ({ ...value, result: { ...value.result!, cellId: 'other-cell' } }),
    value => ({ ...value, result: { ...value.result!, source: 'missing' } }),
  ]
  for (const change of variants) {
    const h = await fixture(context)
    h.native.onPoll = async operation => change(nativeOutcome(operation, true))
    assertPending(await h.output.collect(binding.executionId))
    assert.equal(h.native.calls.filter(call => call.action === 'acknowledge').length, 0)
    assert.equal(h.native.cells.length, 1)
  }
})

function terminalRecovery(): ParticipantRecoveryReference {
  return { operationId: 'cold-terminal-recovery', requestDigest: hash('exact rejected poll and retained terminal request'),
    evidence: { handle: 'canonical-terminal-evidence', operationId: 'canonical-terminal-evidence-operation',
      payloadSha256: hash('retained original negative poll and canonical terminal response'), totalBytes: 248 } }
}

test('stopped collection inspection validates its original request without loading writable state or calling native', async context => {
  const h = await fixture(context)
  h.native.onPoll = async () => { throw new Error('Original PREPARE was rejected before collection admission.') }
  assertPending(await h.output.collect(binding.executionId))
  const execution = h.state.snapshot().executions[binding.executionId]!
  const head = execution.nativeCodeModeCollections[collectionKey]!
  const original = await h.operations.read(operationId(0), binding)
  const before = await fs.promises.readFile(h.filename, 'utf8')
  const unopened = new ParticipantStateStore(h.filename, 'mission')
  const reader = new ParticipantNativeOutputCustody(unopened, h.operations, () => { throw new Error('inspection cannot bind native') })
  assert.deepEqual(await reader.validateStoppedCollection(execution, collectionKey, head), original)
  assert.throws(() => unopened.snapshot(), /has not been recovered/)
  assert.equal(await fs.promises.readFile(h.filename, 'utf8'), before)
  assert.equal(h.native.calls.length, 1)
  await assert.rejects(reader.validateStoppedCollection({ ...execution, nativeCodeModeCollections: {} }, collectionKey, head), /cold_binding_invalid/)
  assert.equal(await fs.promises.readFile(h.filename, 'utf8'), before)
})

test('stopped terminal preservation leaves the original poll pending and prevents recollection after restart', async context => {
  const h = await fixture(context)
  h.native.onPoll = async () => { throw new Error('Original poll was not admitted; reply unavailable to Host.') }
  assertPending(await h.output.collect(binding.executionId))
  const expectedHead = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  const original = await h.operations.read(operationId(0), binding)
  assert.equal(original.state, 'pending')
  const request = { executionId: binding.executionId, collectionKey, expectedHead,
    recovery: terminalRecovery(), terminalResultSha256: hash('exact separately preserved terminal result') }
  h.setAvailable(false)
  await h.output.reconcileStoppedCollection(request)
  assert.equal(h.native.calls.length, 1, 'stopped reconciliation does not consult or acknowledge the old native Session')
  assert.deepEqual(await h.operations.read(operationId(0), binding), original, 'a new recovery cannot manufacture the old poll response')
  const recovered = await h.restart()
  const index = await fs.promises.readFile(h.filename, 'utf8')
  await recovered.output.reconcileStoppedCollection(request)
  assert.equal(await fs.promises.readFile(h.filename, 'utf8'), index)
  const head = recovered.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  const { resolution, ...retainedOriginal } = head
  assert.deepEqual(retainedOriginal, expectedHead)
  assert.equal(head.collected, false)
  assert.equal(head.pendingOperationId, operationId(0))
  assert.deepEqual(resolution, { kind: 'not_admitted_terminal_preserved', recovery: request.recovery,
    originalOperationId: operationId(0), terminalResultSha256: request.terminalResultSha256 })
  await recovered.state.update(state => { state.executions[binding.executionId]!.nativeCustodyId = 'successor-native-session' })
  h.native.actualCustodyId = 'successor-native-session'
  h.native.cells = []
  h.setAvailable(true)
  const settled = await recovered.output.collect(binding.executionId)
  assert.equal(settled.status, 'ready', 'a preserved old terminal cannot block a new settled native session')
  assert.deepEqual(settled.receipts, [], 'preservation is not a new collection receipt')
  assert.equal(h.native.calls.length, 1)
  assert.deepEqual(await recovered.operations.read(operationId(0), binding), original)
})

test('stopped terminal preservation requires the exact retained poll request and derived collection identity', async context => {
  const h = await fixture(context)
  h.native.onPoll = async () => { throw new Error('Original reply unavailable.') }
  assertPending(await h.output.collect(binding.executionId))
  const expectedHead = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  const exact = { executionId: binding.executionId, collectionKey, expectedHead,
    recovery: terminalRecovery(), terminalResultSha256: hash('canonical terminal response') }
  const before = await fs.promises.readFile(h.filename, 'utf8')
  for (const changed of [
    { ...exact, collectionKey: hash('different cell') },
    { ...exact, expectedHead: { ...expectedHead, pendingOperationId: 'different original poll' } },
    { ...exact, expectedHead: { ...expectedHead, custodyId: 'different session' } },
    { ...exact, expectedHead: { ...expectedHead, ordinal: 1 } },
    { ...exact, terminalResultSha256: 'not-a-digest' },
  ]) {
    await assert.rejects(h.output.reconcileStoppedCollection(changed), /cold_binding_invalid/)
    assert.equal(await fs.promises.readFile(h.filename, 'utf8'), before)
  }
  const original = await h.operations.read(operationId(0), binding)
  const read = context.mock.method(h.operations, 'read', async () => ({ ...original,
    request: { tool: 'host_code_mode_collection', source: { execution_id: 'different-original-execution' } } }))
  await assert.rejects(h.output.reconcileStoppedCollection(exact), /cold_original_changed/)
  read.mock.restore()
  assert.equal(await fs.promises.readFile(h.filename, 'utf8'), before)
  assert.equal(h.native.calls.length, 1)
})

test('stopped terminal preservation cannot replace an already returned native collection result', async context => {
  const h = await fixture(context)
  h.native.afterAcknowledge = async () => { throw new Error('Actual terminal acknowledgement reply lost.') }
  assertPending(await h.output.collect(binding.executionId))
  const original = await h.operations.read(operationId(0), binding)
  assert.equal(original.state, 'completed')
  const expectedHead = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  const before = await fs.promises.readFile(h.filename, 'utf8')
  await assert.rejects(h.output.reconcileStoppedCollection({ executionId: binding.executionId, collectionKey, expectedHead,
    recovery: terminalRecovery(), terminalResultSha256: hash('another terminal response') }), /cold_original_changed/)
  assert.equal(await fs.promises.readFile(h.filename, 'utf8'), before)
  assert.deepEqual(await h.operations.read(operationId(0), binding), original)
  assert.equal(h.native.calls.length, 2)
})

test('stopped terminal preservation cannot overlap an active ordinary collector', async context => {
  const h = await fixture(context)
  const entered = pendingGate(), release = pendingGate()
  context.after(() => release.release())
  h.native.onPoll = async operation => { entered.release(); await release.promise; return nativeOutcome(operation, true) }
  const collecting = h.output.collect(binding.executionId)
  await Promise.race([entered.promise, collecting.then(() => { throw new Error('Collector never reached its original poll.') })])
  const expectedHead = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  await assert.rejects(h.output.reconcileStoppedCollection({ executionId: binding.executionId, collectionKey, expectedHead,
    recovery: terminalRecovery(), terminalResultSha256: hash('separate terminal') }), /collection_active/)
  release.release()
  assert.equal((await collecting).status, 'ready')
  assert.equal(h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.resolution, undefined)
})

test('closed helper retains yielded originals and an unanswered poll with an interrupted disposition', async context => {
  const h = await helperFixture(context), caller = { ...binding, nativeThreadId:h.threadId }
  await h.state.reconcileNativeHelpers({executionId:binding.executionId, rootNativeThreadId:binding.nativeThreadId,
    rootCustodyId:custodyId, members:[{threadId:h.threadId,parentThreadId:binding.nativeThreadId,custodyId:h.helperCustody}]})
  const key = hash(JSON.stringify([h.helperCustody,cell.turnId,cell.callId,cell.cellId]))
  const polls = [0,1].map(ordinal=>hash(binding.executionId+'\0host-code-mode:'+key+':'+ordinal))
  for (const [ordinal,id] of polls.entries()) {
    const operation = {operationId:id,action:'poll' as const,custodyId:h.helperCustody,
      turnId:cell.turnId,callId:cell.callId,cellId:cell.cellId!}
    const request = {tool:'host_code_mode_collection',source:{kind:'host_native_execution_observation',
      execution_id:binding.executionId,native_thread_id:h.threadId,custody_id:h.helperCustody,
      root_native_thread_id:binding.nativeThreadId,parent_native_thread_id:binding.nativeThreadId},operation}
    await h.operations.begin(id,caller,request)
    if (ordinal === 0) await h.operations.complete(id,caller,request,{executionId:binding.executionId,custodyId:h.helperCustody,
      operationId:id,state:'completed',reason:null,result:{...cell,source:'live',acknowledged:false,terminal:false,
        runtimeResponse:{Yielded:{cell_id:cell.cellId,content_items:[{type:'text',text:'partial'}]}}}})
  }
  const expectedHead = {...cell,custodyId:h.helperCustody,ordinal:1,pendingOperationId:polls[1]!,lastRetainedOperationId:polls[0]!,collected:false}
  await h.state.update(state=>{state.executions[binding.executionId]!.nativeHelpers![h.threadId]!.nativeCodeModeCollections[key] = expectedHead})
  const original = await h.output.readInterruptedYields(h.state.snapshot().executions[binding.executionId]!,h.threadId,key)
  assert.deepEqual(original.map(p=>p.state),['yielded','pending'])
  const recovery = terminalRecovery(), request = {executionId:binding.executionId,nativeThreadId:h.threadId,collectionKey:key,
    expectedHead,originalYieldsSha256:participantDigest(original),recovery}
  await assert.rejects(h.output.reconcileInterruptedCollection({...request,originalYieldsSha256:'0'.repeat(64)}),/yields_changed/)
  await h.output.reconcileInterruptedCollection(request)
  await h.output.reconcileInterruptedCollection(request)
  const result = h.state.snapshot().executions[binding.executionId]!.nativeHelpers![h.threadId]!.nativeCodeModeCollections[key]!
  assert.deepEqual(result,{...expectedHead,resolution:{kind:'interrupted_by_service_closure',recovery,originalYieldsSha256:request.originalYieldsSha256}})
  assert.equal((await h.operations.read(polls[1]!,caller)).state,'pending')
  assert.deepEqual(h.calls,[])
})

function nativeYield(operation: ManagedParticipantCodeModeOperation): ManagedParticipantCodeModeOutcome {
  const outcome = nativeOutcome(operation, false)
  return { ...outcome, result: { ...outcome.result!, runtimeResponse: {
    Yielded: { cell_id: operation.cellId, content_items: [{ type: 'text', text: operation.operationId }] },
  } } }
}

test('closed root preserves each original yield and pending tail without dispatch or acknowledgement', async context => {
  const h = await fixture(context)
  h.native.onPoll = async operation => nativeYield(operation)
  for (let ordinal = 0; ordinal < 2; ordinal++) assertPending(await h.output.collect(binding.executionId))
  const beforeTail = h.state.snapshot().executions[binding.executionId]!
  const prefix = await h.output.readInterruptedYields(beforeTail, binding.nativeThreadId, collectionKey)
  assert.deepEqual(prefix.map(poll => poll.id), [operationId(0), operationId(1)])
  h.native.onPoll = async () => { throw new Error('Poll response unavailable') }
  assertPending(await h.output.collect(binding.executionId))
  const execution = h.state.snapshot().executions[binding.executionId]!
  const expectedHead = execution.nativeCodeModeCollections[collectionKey]!
  const originals = await Promise.all([0, 1, 2].map(ordinal => h.operations.read(operationId(ordinal), binding)))
  const polls = await h.output.readInterruptedYields(execution, binding.nativeThreadId, collectionKey)
  assert.deepEqual(polls, originals.map((original, ordinal) => ({
    ordinal, id: operationId(ordinal), state: ordinal < 2 ? 'yielded' : 'pending', request_digest: original.requestDigest,
    ...(ordinal < 2 ? { response_digest: participantDigest(original.response) } : {}),
  })))
  assert.deepEqual(await h.output.readInterruptedYields(beforeTail, binding.nativeThreadId, collectionKey), polls,
    'an admitted tail is visible even if its head update has not been published')
  assert.equal(expectedHead.collected, false)
  assert.equal(expectedHead.pendingOperationId, operationId(2))
  const originalYieldsSha256 = participantDigest(polls), recovery = terminalRecovery()
  const request = { executionId: binding.executionId, nativeThreadId: binding.nativeThreadId, collectionKey,
    expectedHead, originalYieldsSha256, recovery }
  const nativeCalls = structuredClone(h.native.calls)
  await assert.rejects(h.output.reconcileInterruptedCollection({ ...request, nativeThreadId: 'other-thread' }), /head_changed/)
  await h.output.reconcileInterruptedCollection(request)
  const restarted = await h.restart()
  await restarted.output.reconcileInterruptedCollection(request)
  const stored = restarted.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]
  assert.deepEqual(stored, { ...expectedHead, resolution: { kind: 'interrupted_by_service_closure', originalYieldsSha256, recovery } })
  assert.deepEqual(await Promise.all([0, 1, 2].map(ordinal => restarted.operations.read(operationId(ordinal), binding))), originals)
  assert.deepEqual(h.native.calls, nativeCalls)
})

for (const variant of ['terminal', 'different cell', 'missing completed payload'] as const) {
  test(`interrupted root rejects a retained ${variant} at the tail`, async context => {
    const h = await fixture(context)
    h.native.onPoll = async operation => nativeYield(operation)
    assertPending(await h.output.collect(binding.executionId))
    const beforeTail = h.state.snapshot().executions[binding.executionId]!
    h.native.onPoll = async operation => {
      if (variant === 'different cell') return nativeYield({ ...operation, cellId: 'changed' })
      if (variant === 'terminal') {
        const outcome = nativeOutcome(operation, true)
        return { ...outcome, result: { ...outcome.result!, runtimeResponse: { Result: { cell_id: cell.cellId, content_items: [] } } } }
      }
      return nativeYield(operation)
    }
    h.native.beforeAcknowledge = async () => { throw new Error('Original acknowledgement unavailable') }
    assertPending(await h.output.collect(binding.executionId))
    if (variant === 'missing completed payload') {
      const owner = hash(JSON.stringify([binding.participantId, binding.executionId, binding.nativeThreadId]))
      const directory = path.dirname(h.filename)
      const receiptPath = path.join(directory, 'operations', owner, `${hash(operationId(1))}.response.json`)
      const receipt = JSON.parse(await fs.promises.readFile(receiptPath, 'utf8'))
      await fs.promises.unlink(path.join(directory, 'results', owner, `${receipt.response.handle}.json-page`))
    }
    await assert.rejects(h.output.readInterruptedYields(beforeTail, binding.nativeThreadId, collectionKey),
      variant === 'missing completed payload' ? /ENOENT/ : /original_not_yielded/)
    const head = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
    assert.equal(head.collected, false)
    assert.equal(head.resolution, undefined)
  })
}

test('interrupted root rejects a poll admitted with helper provenance', async context => {
  const h = await fixture(context)
  h.native.onPoll = async operation => nativeYield(operation)
  assertPending(await h.output.collect(binding.executionId))
  const first = await h.operations.read(operationId(0), binding)
  const request = object(first.request)
  await h.operations.begin(operationId(1), binding, { ...request, operation: { ...object(request.operation), operationId: operationId(1) },
    source: { ...object(request.source), root_native_thread_id: binding.nativeThreadId, parent_native_thread_id: 'other-thread' } })
  await assert.rejects(h.output.readInterruptedYields(h.state.snapshot().executions[binding.executionId]!,
    binding.nativeThreadId, collectionKey), /poll_changed/)
})

test('terminateContinuing retains yielded output first then terminates and acknowledges the continuing cell', async context => {
  const h = await fixture(context)
  h.native.onPoll = async operation => operation.action === 'terminate'
    ? { ...nativeOutcome(operation, true), result: { ...nativeOutcome(operation, true).result!,
      runtimeResponse: { Terminated: { cell_id: operation.cellId, content_items: [{ type: 'input_text', text: 'final terminated output' }] } } } }
    : nativeYield(operation)
  const outcome = await h.output.collect(binding.executionId, { terminateContinuing: true })
  assert.equal(outcome.status, 'ready')
  assert.deepEqual(h.native.calls.map(call => [call.action, call.operationId]), [
    ['poll', operationId(0)],
    ['acknowledge', operationId(0)],
    ['terminate', operationId(1)],
    ['acknowledge', operationId(1)],
  ])
  const head = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  assert.equal(head.collected, true)
  assert.equal(head.pendingOperationId, null)
  assert.equal(head.pendingAction, undefined)
  assert.equal(head.ordinal, 1)
  assert.equal(head.lastRetainedOperationId, operationId(1))
  assert.equal(h.native.cells.length, 0)
  const op0 = await h.operations.read(operationId(0), binding)
  const op1 = await h.operations.read(operationId(1), binding)
  assert.equal(object(object(op0.request).operation).action, 'poll')
  assert.equal(object(object(op1.request).operation).action, 'terminate')
  assert.equal(object(op1.response!.result).terminal, true)
})

test('lost terminate reply persists pendingAction and recovers cleanly via readOperation after restart', async context => {
  const h = await fixture(context)
  let terminateCount = 0
  h.native.onPoll = async operation => {
    if (operation.action === 'poll') return nativeYield(operation)
    terminateCount += 1
    const terminated = { ...nativeOutcome(operation, true), result: { ...nativeOutcome(operation, true).result!,
      runtimeResponse: { Terminated: { cell_id: operation.cellId, content_items: [{ type: 'input_text', text: 'terminated before disconnect' }] } } } }
    h.native.originals.set(operation.operationId, terminated)
    throw new Error('Reply lost after native terminate accepted')
  }
  assertPending(await h.output.collect(binding.executionId, { terminateContinuing: true }))
  assert.equal(terminateCount, 1)
  const pendingHead = h.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  assert.equal(pendingHead.ordinal, 1)
  assert.equal(pendingHead.pendingOperationId, operationId(1))
  assert.equal(pendingHead.pendingAction, 'terminate')
  assert.equal(pendingHead.collected, false)
  // validateStoppedCollection matches the persisted pending terminate request without error.
  const validated = await h.output.validateStoppedCollection(
    h.state.snapshot().executions[binding.executionId]!, collectionKey, pendingHead)
  assert.equal(validated.state, 'pending')
  assert.equal(object(object(validated.request).operation).action, 'terminate')

  const restarted = await h.restart()
  const recovered = await restarted.output.collect(binding.executionId, { terminateContinuing: true })
  assert.equal(recovered.status, 'ready')
  assert.equal(terminateCount, 1, 'must recover pending terminate via readOperation, never issue a second terminate')
  assert.deepEqual(h.native.calls.slice(3).map(call => [call.action, call.operationId]), [
    ['readOperation', operationId(1)],
    ['acknowledge', operationId(1)],
  ])
  const settledHead = restarted.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!
  assert.equal(settledHead.collected, true)
  assert.equal(settledHead.pendingOperationId, null)
  assert.equal(settledHead.pendingAction, undefined)
})

test('terminateContinuing arriving during an in-flight non-terminating collect runs a terminating follow-up pass', async context => {
  const h = await fixture(context)
  const entered = pendingGate(), release = pendingGate()
  context.after(() => release.release())
  h.native.onPoll = async operation => {
    if (operation.action === 'poll') { entered.release(); await release.promise; return nativeYield(operation) }
    return { ...nativeOutcome(operation, true), result: { ...nativeOutcome(operation, true).result!,
      runtimeResponse: { Terminated: { cell_id: operation.cellId, content_items: [] } } } }
  }
  const normal = h.output.collect(binding.executionId)
  await entered.promise
  const terminating = h.output.collect(binding.executionId, { terminateContinuing: true })
  release.release()
  const [first, second] = await Promise.all([normal, terminating])
  assert.equal(first.status, 'pending')
  assert.equal(second.status, 'ready')
  assert.deepEqual(h.native.calls.map(call => call.action), ['poll', 'acknowledge', 'poll', 'acknowledge', 'terminate', 'acknowledge'])
})

async function runtimeFailureFixture(context: test.TestContext, helper: boolean, cellId: string | null) {
  const h = await fixture(context)
  const nativeThreadId = helper ? 'helper-thread' : binding.nativeThreadId
  const session = helper ? 'helper-session' : custodyId
  if (helper) await h.state.reconcileNativeHelpers({ executionId: binding.executionId, rootNativeThreadId: binding.nativeThreadId,
    rootCustodyId: custodyId, members: [{ threadId: nativeThreadId, parentThreadId: binding.nativeThreadId, custodyId: session }] })
  const caller = { ...binding, nativeThreadId }
  const key = hash(JSON.stringify([session, cell.turnId, cell.callId, cellId]))
  const id = hash(binding.executionId + '\0host-code-mode:' + key + ':0')
  const head: ParticipantCodeModeCollection = { ...cell, cellId, custodyId: session, ordinal: 0, collected: false,
    pendingOperationId: cellId === null ? null : id, lastRetainedOperationId: null }
  const poll = { tool: 'host_code_mode_collection',
    source: { kind: 'host_native_execution_observation', execution_id: binding.executionId,
      native_thread_id: nativeThreadId, custody_id: session,
      ...(helper ? { root_native_thread_id: binding.nativeThreadId, parent_native_thread_id: binding.nativeThreadId } : {}) },
    operation: { operationId: id, action: 'poll', custodyId: session, ...cell, cellId } }
  const owner = (execution: ParticipantExecutionRecord) => helper ? execution.nativeHelpers![nativeThreadId]! : execution
  await h.state.update(state => { owner(state.executions[binding.executionId]!).nativeCodeModeCollections[key] = head })
  const current = (state = h.state) => state.readExecution(binding.executionId)!
  return { ...h, caller, key, id, poll, head, owner, current }
}

test('runtime failure recovery preserves an absent or unresolved first poll for the exact root or helper across restart', async context => {
  for (const helper of [false, true]) for (const runtimeFailure of ['start_rejected', 'stream_closed', 'session_closed', 'replaced_after_yield'] as const) {
    const h = await runtimeFailureFixture(context, helper, runtimeFailure === 'start_rejected' ? null : helper ? 'g2:17' : '5')
    const { caller, key, id, head, poll } = h
    const read = () => h.output.readInterruptedYields(h.current(), caller.nativeThreadId, key, { runtimeFailure })
    const before = await fs.promises.readFile(h.filename)
    if (runtimeFailure !== 'start_rejected') {
      await assert.rejects(read(), /poll_changed/)
      await h.operations.begin(id, caller, poll)
    }
    const original = await h.operations.readIfAdmitted(id, caller)
    const polls = await read()
    assert.deepEqual(polls, runtimeFailure === 'start_rejected' ? []
      : [{ ordinal: 0, id, state: 'pending', request_digest: original!.requestDigest }])
    await assert.rejects(h.output.readInterruptedYields(h.current(), caller.nativeThreadId, key), /head_changed/)
    await assert.rejects(h.output.readInterruptedYields(h.current(), 'other-thread', key, { runtimeFailure }), /head_changed/)
    const request = { executionId: binding.executionId, nativeThreadId: caller.nativeThreadId, collectionKey: key,
      expectedHead: head, recovery: terminalRecovery(), originalYieldsSha256: participantDigest(polls), runtimeFailure }
    await assert.rejects(h.output.reconcileInterruptedCollection({ ...request, interruptedMissingCell: true }), /head_changed/)
    await assert.rejects(h.output.reconcileInterruptedCollection({ ...request, originalYieldsSha256: hash('wrong') }), /yields_changed/)
    assert.deepEqual(await fs.promises.readFile(h.filename), before)

    await h.output.reconcileInterruptedCollection(request)
    await assert.rejects(read(), /head_changed/, 'a resolved head cannot be selected again as a fresh interruption')
    const published = await fs.promises.readFile(h.filename)
    const restarted = await h.restart()
    const snapshot = restarted.state.executionForPoll(binding.executionId)!
    await restarted.output.reconcileInterruptedCollection(request)
    const stored = h.owner(h.current(restarted.state)).nativeCodeModeCollections[key]
    assert.deepEqual(h.owner(snapshot).nativeCodeModeCollections[key], stored)
    assert.deepEqual(stored, { ...head, resolution: { kind: 'interrupted_by_service_closure', runtimeFailure,
      originalYieldsSha256: request.originalYieldsSha256, recovery: request.recovery } })
    assert.deepEqual(await restarted.operations.readIfAdmitted(id, caller), original)
    await assert.rejects(restarted.output.reconcileInterruptedCollection({ ...request,
      recovery: { ...request.recovery, requestDigest: hash('different') } }), /head_changed/)
    // A late admission or response invalidates even an otherwise exact replay.
    if (runtimeFailure === 'start_rejected') await restarted.operations.begin(id, caller, poll)
    else await restarted.operations.complete(id, caller, poll, { late: true }, false)
    await assert.rejects(restarted.output.reconcileInterruptedCollection(request), /poll_changed/)
    assert.deepEqual(await fs.promises.readFile(h.filename), published)
    assert.deepEqual(h.native.calls, [])
  }
})

test('stream closure rejects a different original action, source, cell or poll identity', async context => {
  for (const drift of ['action', 'source', 'cell', 'poll', 'answered']) {
    const h = await runtimeFailureFixture(context, true, 'g2:5')
    const { caller, key, id, poll } = h
    if (drift === 'action') poll.operation.action = 'terminate'
    if (drift === 'source') poll.source.parent_native_thread_id = 'unrelated'
    if (drift === 'cell') poll.operation.cellId = '5'
    await h.operations.begin(id, caller, poll)
    if (drift === 'answered') await h.operations.complete(id, caller, poll, { state: 'completed' })
    const current = h.current()
    if (drift === 'poll') h.owner(current).nativeCodeModeCollections[key]!.pendingOperationId = hash('other')
    for (const runtimeFailure of ['stream_closed', 'session_closed'] as const) {
      await assert.rejects(h.output.readInterruptedYields(current, caller.nativeThreadId, key, { runtimeFailure }), /poll_changed/)
    }
    assert.deepEqual(h.native.calls, [])
  }
})

test('readInterruptedYields and reconcileInterruptedCollection settle an ordinal-0 interruptedMissingCell poll and reject drift', async context => {
  for (const [cellId, expectedBareId] of [['g2:10', '10'], ['5', '5']] as const) {
    const h = await helperFixture(context), caller = { ...binding, nativeThreadId: h.threadId }
    await h.state.reconcileNativeHelpers({
      executionId: binding.executionId, rootNativeThreadId: binding.nativeThreadId,
      rootCustodyId: custodyId, members: [{ threadId: h.threadId, parentThreadId: binding.nativeThreadId, custodyId: h.helperCustody }],
    })
    const missingCell = { turnId: 'interrupted-turn', callId: 'call-' + expectedBareId, cellId }
    const key = hash(JSON.stringify([h.helperCustody, missingCell.turnId, missingCell.callId, missingCell.cellId]))
    const op0 = hash(`${binding.executionId}\0host-code-mode:${key}:0`)
    const makeRequest = (action: 'poll' | 'terminate' = 'poll') => ({
      tool: 'host_code_mode_collection',
      source: {
        kind: 'host_native_execution_observation', execution_id: binding.executionId,
        native_thread_id: h.threadId, custody_id: h.helperCustody,
        root_native_thread_id: binding.nativeThreadId, parent_native_thread_id: binding.nativeThreadId,
      },
      operation: {
        operationId: op0, action, custodyId: h.helperCustody,
        turnId: missingCell.turnId, callId: missingCell.callId, cellId: missingCell.cellId,
      },
    })
    const missingResponse = {
      executionId: binding.executionId, custodyId: h.helperCustody, operationId: op0,
      state: 'completed', reason: 'native_code_mode_cell_missing',
      result: {
        ...missingCell, source: 'missing', terminal: false, acknowledged: false,
        runtimeResponse: { Result: { cell_id: cellId, error_text: `exec cell ${expectedBareId} not found`, content_items: [] } },
      },
    }
    const pollReq = makeRequest('poll')
    await h.operations.begin(op0, caller, pollReq)
    await h.operations.complete(op0, caller, pollReq, missingResponse)
    const expectedHead: ParticipantCodeModeCollection = {
      ...missingCell, custodyId: h.helperCustody, ordinal: 0,
      pendingOperationId: op0, lastRetainedOperationId: null, collected: false,
    }
    await h.state.update(state => {
      state.executions[binding.executionId]!.nativeHelpers![h.threadId]!.nativeCodeModeCollections[key] = expectedHead
    })
    const exec = () => h.state.snapshot().executions[binding.executionId]!

    // Normal readInterruptedYields still rejects ordinal-0 heads without interruptedMissingCell.
    await assert.rejects(h.output.readInterruptedYields(exec(), h.threadId, key), /head_changed/)

    const polls = await h.output.readInterruptedYields(exec(), h.threadId, key, { interruptedMissingCell: true })
    const storedOp = await h.operations.read(op0, caller)
    assert.deepEqual(polls, [{
      ordinal: 0, id: op0, state: 'missing_cell',
      request_digest: storedOp.requestDigest, response_digest: participantDigest(storedOp.response),
    }])

    // Negative head invariants fail closed.
    const mutateHead = (changes: Partial<typeof expectedHead>) => ({
      ...exec(),
      nativeHelpers: {
        ...exec().nativeHelpers,
        [h.threadId]: {
          ...exec().nativeHelpers![h.threadId]!,
          nativeCodeModeCollections: { [key]: { ...expectedHead, ...changes } },
        },
      },
    })
    await assert.rejects(h.output.readInterruptedYields(mutateHead({ ordinal: 1 }), h.threadId, key, { interruptedMissingCell: true }), /head_changed/)
    await assert.rejects(h.output.readInterruptedYields(mutateHead({ lastRetainedOperationId: op0 }), h.threadId, key, { interruptedMissingCell: true }), /head_changed/)
    await assert.rejects(h.output.readInterruptedYields(mutateHead({ pendingAction: 'poll' }), h.threadId, key, { interruptedMissingCell: true }), /head_changed/)
    await assert.rejects(h.output.readInterruptedYields(mutateHead({ pendingOperationId: null }), h.threadId, key, { interruptedMissingCell: true }), /poll_changed/)
    await assert.rejects(h.output.readInterruptedYields(mutateHead({ pendingOperationId: hash('other') }), h.threadId, key, { interruptedMissingCell: true }), /poll_changed/)

    const recovery = terminalRecovery()
    const request = {
      executionId: binding.executionId, nativeThreadId: h.threadId, collectionKey: key,
      expectedHead, originalYieldsSha256: participantDigest(polls), recovery, interruptedMissingCell: true as const,
    }
    await assert.rejects(h.output.reconcileInterruptedCollection({ ...request, interruptedMissingCell: false as unknown as true }), /head_changed/)
    await assert.rejects(h.output.reconcileInterruptedCollection({ ...request, originalYieldsSha256: '0'.repeat(64) }), /yields_changed/)

    await h.output.reconcileInterruptedCollection(request)
    await h.output.reconcileInterruptedCollection(request)
    const settled = h.state.snapshot().executions[binding.executionId]!.nativeHelpers![h.threadId]!.nativeCodeModeCollections[key]!
    assert.deepEqual(settled, {
      ...expectedHead,
      resolution: { kind: 'interrupted_by_service_closure', recovery, originalYieldsSha256: request.originalYieldsSha256, interruptedMissingCell: true },
    })
    assert.deepEqual(h.calls, [])
  }
})

test('readInterruptedYields with interruptedMissingCell rejects non-missing poll outcomes and malformed runtimeResponse', async context => {
  const cases: Array<{ name: string; cellId?: string; action?: 'poll' | 'terminate'; response: Record<string, unknown>; error: RegExp }> = [
    {
      name: 'live source instead of missing',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'live', terminal: false, acknowledged: false, runtimeResponse: { Result: { cell_id: 'g2:10', error_text: 'exec cell 10 not found', content_items: [] } } },
      },
      error: /original_not_missing/,
    },
    {
      name: 'terminal true',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'missing', terminal: true, acknowledged: false, runtimeResponse: { Result: { cell_id: 'g2:10', error_text: 'exec cell 10 not found', content_items: [] } } },
      },
      error: /original_not_missing/,
    },
    {
      name: 'acknowledged true',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'missing', terminal: false, acknowledged: true, runtimeResponse: { Result: { cell_id: 'g2:10', error_text: 'exec cell 10 not found', content_items: [] } } },
      },
      error: /original_not_missing/,
    },
    {
      name: 'wrong reason',
      response: {
        state: 'completed', reason: null,
        result: { source: 'missing', terminal: false, acknowledged: false, runtimeResponse: { Result: { cell_id: 'g2:10', error_text: 'exec cell 10 not found', content_items: [] } } },
      },
      error: /original_not_missing/,
    },
    {
      name: 'wrong error_text keeping prefix',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'missing', terminal: false, acknowledged: false, runtimeResponse: { Result: { cell_id: 'g2:10', error_text: 'exec cell g2:10 not found', content_items: [] } } },
      },
      error: /original_not_missing/,
    },
    {
      name: 'extra key in runtimeResponse',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'missing', terminal: false, acknowledged: false, runtimeResponse: { Result: { cell_id: 'g2:10', error_text: 'exec cell 10 not found', content_items: [] }, Extra: {} } },
      },
      error: /original_not_missing/,
    },
    {
      name: 'Yielded instead of Result',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'missing', terminal: false, acknowledged: false, runtimeResponse: { Yielded: { cell_id: 'g2:10', error_text: 'exec cell 10 not found', content_items: [] } } },
      },
      error: /original_not_missing/,
    },
    {
      name: 'terminate request action instead of poll',
      action: 'terminate',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'missing', terminal: false, acknowledged: false, runtimeResponse: { Result: { cell_id: 'g2:10', error_text: 'exec cell 10 not found', content_items: [] } } },
      },
      error: /poll_changed/,
    },
    {
      name: 'invalid cellId format',
      cellId: 'not-a-cell',
      response: {
        state: 'completed', reason: 'native_code_mode_cell_missing',
        result: { source: 'missing', terminal: false, acknowledged: false, runtimeResponse: { Result: { cell_id: 'not-a-cell', error_text: 'exec cell not-a-cell not found', content_items: [] } } },
      },
      error: /head_changed/,
    },
  ]
  for (const c of cases) {
    const h = await helperFixture(context), caller = { ...binding, nativeThreadId: h.threadId }
    await h.state.reconcileNativeHelpers({
      executionId: binding.executionId, rootNativeThreadId: binding.nativeThreadId,
      rootCustodyId: custodyId, members: [{ threadId: h.threadId, parentThreadId: binding.nativeThreadId, custodyId: h.helperCustody }],
    })
    const cellId = c.cellId ?? 'g2:10'
    const missingCell = { turnId: 'interrupted-turn', callId: 'call-10', cellId }
    const key = hash(JSON.stringify([h.helperCustody, missingCell.turnId, missingCell.callId, missingCell.cellId]))
    const op0 = hash(`${binding.executionId}\0host-code-mode:${key}:0`)
    const req = {
      tool: 'host_code_mode_collection',
      source: {
        kind: 'host_native_execution_observation', execution_id: binding.executionId,
        native_thread_id: h.threadId, custody_id: h.helperCustody,
        root_native_thread_id: binding.nativeThreadId, parent_native_thread_id: binding.nativeThreadId,
      },
      operation: {
        operationId: op0, action: c.action ?? 'poll', custodyId: h.helperCustody,
        turnId: missingCell.turnId, callId: missingCell.callId, cellId: missingCell.cellId,
      },
    }
    const resp = {
      executionId: binding.executionId, custodyId: h.helperCustody, operationId: op0,
      ...c.response,
      result: { ...missingCell, ...(c.response.result as Record<string, unknown>) },
    }
    await h.operations.begin(op0, caller, req)
    await h.operations.complete(op0, caller, req, resp)
    await h.state.update(state => {
      state.executions[binding.executionId]!.nativeHelpers![h.threadId]!.nativeCodeModeCollections[key] = {
        ...missingCell, custodyId: h.helperCustody, ordinal: 0,
        pendingOperationId: op0, lastRetainedOperationId: null, collected: false,
      }
    })
    await assert.rejects(
      h.output.readInterruptedYields(h.state.snapshot().executions[binding.executionId]!, h.threadId, key, { interruptedMissingCell: true }),
      c.error, c.name,
    )
  }
})
