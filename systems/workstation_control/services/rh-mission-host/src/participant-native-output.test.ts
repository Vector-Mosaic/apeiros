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
import { ParticipantNativeOutputCustody } from './participant-native-output.js'
import { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import { ParticipantStateStore, type ParticipantExecutionRecord } from './participant-state.js'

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
      control: { executionId: binding.executionId, custodyId: this.actualCustodyId, held: true,
        commandSequence: 0,
        admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: this.cells,
        activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 },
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
      if (operation.action === 'poll') {
        const result = this.onPoll ? await this.onPoll(operation) : nativeOutcome(operation, this.terminals.shift() ?? true)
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
  const restarted = await h.restart()
  assertPending(await restarted.output.collect(binding.executionId))
  assertPending(await restarted.output.collect(binding.executionId))
  assert.equal(h.native.calls.filter(call => call.action === 'poll').length, 1)
  assert.equal(h.native.calls.filter(call => call.action === 'acknowledge').length, 0)
  assert.ok(h.native.calls.filter(call => call.action === 'readOperation').length >= 1)
  assert.ok(h.native.calls.every(call => call.operationId === operationId(0)))
  assert.equal(restarted.state.snapshot().executions[binding.executionId]!.nativeCodeModeCollections[collectionKey]!.pendingOperationId, operationId(0))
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
