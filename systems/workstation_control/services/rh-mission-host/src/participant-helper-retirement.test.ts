import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type { ManagedParticipantHelperRetirement, ManagedParticipantHelperRetirementRequest, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantNativeExecution } from './participant-host.js'
import type { ParticipantNativeOutputCustody } from './participant-native-output.js'
import { ParticipantHelperRetirement } from './participant-helper-retirement.js'
import { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import { ParticipantStateStore, type ParticipantExecutionRecord } from './participant-state.js'

async function fixture(context: test.TestContext) {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-helper-retirement-'))
  context.after(() => fs.promises.rm(directory, { recursive: true, force: true }))
  const state = new ParticipantStateStore(path.join(directory, 'participants.json'), 'mission-rh')
  await state.load()
  const execution: ParticipantExecutionRecord = { participantId: 'participant', executionId: 'execution',
    nativeThreadId: 'root', nativeCustodyId: 'root-custody', nativeCodeModeCollections: {}, closedNativeCustodies: {},
    launchId: 'launch', dispatchId: 'dispatch', responsibilityId: 'responsibility', assignmentId: 'assignment',
    role: 'researcher', workspaceRoot: directory, phase: 'running',
    request: { executionId: 'execution', mode: 'goal', objective: 'Actual continuing responsibility',
      developerInstructions: 'Fixture only', dynamicTools: [] }, originalOperationId: 'dispatch-operation', dispatchRequest: {},
    formalGrant: null, observationIncarnations: [], openingPortions: [], disposition: 'continue', failure: null,
    lastNativeState: null, createdAt: '2026-11-10T12:00:00Z', updatedAt: '2026-11-10T12:00:00Z' }
  await state.update(next => { next.executions.execution = execution })
  const binding = { participantId: 'participant', executionId: 'execution', nativeThreadId: 'root' }
  const operations = new ParticipantOperationCustody(path.join(directory, 'operations'), new ParticipantResultCustody(path.join(directory, 'results')))
  let held = false, nativeClosed = false, restored = false, loseReply = false, rejectBeforeClose = false
  let rootPending = 0, holds = 0
  let eligible: boolean | undefined, confirmedUnattempted = false
  let commandSequence = 0
  let receipt: ManagedParticipantHelperRetirement | null = null
  const effects: string[] = [], reads: string[] = [], restorations: string[] = []
  const member = () => ({ threadId: 'helper', parentThreadId: 'root', custodyId: 'helper-custody',
    closed: nativeClosed, ...(receipt ? { retirementOperationId: receipt.operationId, finalCommandSequence: receipt.finalCommandSequence } : {}) })
  const helperState = (): ManagedParticipantState => ({ executionId: 'execution', threadId: 'helper', mode: 'turn', goal: null,
    internalHelperParentThreadId: 'root', internalHelperClosed: nativeClosed, threadStatus: 'idle', activeTurnId: null,
    descendants: [], nativeMaterialObservations: [], freshness: nativeClosed && !restored ? 'partial' : 'fresh',
    observedAt: new Date().toISOString(), readErrors: [], lifecycle: nativeClosed ? 'retired' : 'active',
    commands: [], commandCoverage: nativeClosed && !restored ? 'recovered_partial' : 'connection_lifetime',
    latestTurn: { id: 'helper-turn', status: 'completed' }, pendingOwnerOperations: 0, uncertainInputs: [],
    control: { executionId: 'execution', custodyId: 'helper-custody', commandSequence, helperRetirementEligible: eligible, held,
      admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [], activeInference: 0,
      activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 } })
  const rootState = (): ManagedParticipantState => ({ ...helperState(), threadId: 'root', mode: 'goal',
    internalHelperParentThreadId: undefined, internalHelperClosed: undefined,
    goal: { threadId: 'root', objective: execution.request.objective, status: 'active', tokensUsed: 0,
      timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 }, lifecycle: 'active',
    internalHelpers: [helperState()], commandCoverage: 'connection_lifetime', pendingOwnerOperations: rootPending,
    control: { ...helperState().control!, custodyId: 'root-custody', helpersCoverage: 'current_family_incarnation',
      helperGeneration: nativeClosed ? 2 : 1, helperMembers: [member()], familyAdmittedTools: 0,
      familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } })
  const native = {
    readManagedParticipantState: async (threadId: string) => threadId === 'root' ? rootState() : helperState(),
    holdManagedParticipant: async () => { holds++; held = true; return rootState().control! },
    restoreClosedManagedCustody: (threadId: string) => { assert.equal(threadId, 'helper'); restored = true; restorations.push(threadId) },
    retireManagedHelper: async (threadId: string, input: ManagedParticipantHelperRetirementRequest) => {
      assert.equal(threadId, 'root'); assert.equal(held, true)
      const retained = await operations.read(input.operationId, binding)
      assert.equal(retained.state, 'pending', 'original close basis must be durable before the native effect')
      effects.push(input.operationId)
      if (rejectBeforeClose || eligible === false) throw new Error('Original effect unestablished')
      nativeClosed = true
      receipt = { operationId: input.operationId, threadId: input.helperThreadId, parentThreadId: 'root',
        custodyId: input.expectedCustodyId, finalCommandSequence: commandSequence, closed: true, state: 'closed' }
      if (loseReply) throw new Error('Original native close reply lost')
      return receipt
    },
    readManagedHelperRetirement: async (_threadId: string, input: ManagedParticipantHelperRetirementRequest) => {
      reads.push(input.operationId); return receipt ?? (confirmedUnattempted ? { unattempted: true } : null)
    },
  } as unknown as ParticipantNativeExecution
  const output = { collect: async () => ({ status: 'ready', execution_id: 'execution', receipts: [], pending: [] }) } as unknown as ParticipantNativeOutputCustody
  const make = () => new ParticipantHelperRetirement(state, operations, output, () => native)
  return { state, operations, binding, effects, reads, restorations, make, retirement: make(), native, rootState,
    setLoseReply(value: boolean) { loseReply = value }, setRejectBeforeClose(value: boolean) { rejectBeforeClose = value },
    setRootPending(value: number) { rootPending = value }, holds: () => holds,
    setEligibility(value: boolean) { eligible = value }, setConfirmedUnattempted() { confirmedUnattempted = true },
    setCommandSequence(value: number) { commandSequence = value },
    async seedPriorHostPending() {
      const id = createHash('sha256').update(JSON.stringify(['host-native-helper-retirement-v1', 'execution', 'helper', 'helper-custody'])).digest('hex')
      await operations.begin(id, binding, { tool: 'host_native_helper_retirement', source: { execution_id: 'execution',
        root_native_thread_id: 'root', root_custody_id: 'root-custody', native_thread_id: 'helper',
        parent_native_thread_id: 'root', custody_id: 'helper-custody' }, basis: { executionId: 'execution',
        nativeThreadId: 'helper', custodyId: 'helper-custody', finalCommandSequence: 0, commands: [] } })
      await state.update(next => { next.executions.execution!.lastNativeState = { helper_retirement: {
        releaseBlocked: true, pending: [{ native_thread_id: 'helper', reason: 'native_helper_retirement_outcome_unresolved' }] } } })
      return id
    } }
}

test('helper retirement retains its exact pre-effect basis and restores only the completed native custody', async context => {
  const h = await fixture(context)
  const outcome = await h.retirement.reconcile('execution')
  assert.equal(outcome.status, 'ready'); assert.equal(outcome.releaseBlocked, false)
  assert.equal(h.effects.length, 1)
  const helper = h.state.snapshot().executions.execution!.nativeHelpers!.helper!
  assert.equal(helper.closedNativeCustodies['helper-custody']!.nativeThreadId, 'helper')
  assert.equal((await h.operations.read(h.effects[0]!, h.binding)).state, 'completed')
  assert.deepEqual(h.restorations, ['helper'])
  assert.equal((await h.make().reconcile('execution')).status, 'ready')
  assert.equal(h.effects.length, 1, 'already reconciled native closure never retires twice')
})

test('cold helper closure joins the native receipt to the original retained basis after a lost reply', async context => {
  const h = await fixture(context)
  h.setLoseReply(true)
  const first = await h.retirement.reconcile('execution')
  assert.equal(first.status, 'pending'); assert.equal(first.releaseBlocked, true)
  assert.equal((await h.operations.read(h.effects[0]!, h.binding)).state, 'pending')
  assert.deepEqual(h.state.snapshot().executions.execution!.nativeHelpers!.helper!.closedNativeCustodies, {})
  const recovered = await h.make().reconcile('execution')
  assert.equal(recovered.status, 'ready')
  assert.equal(h.effects.length, 1)
  assert.deepEqual(h.reads, [h.effects[0]])
  assert.deepEqual(h.restorations, ['helper'])
  assert.equal((await h.operations.read(h.effects[0]!, h.binding)).state, 'completed')
})

test('an absent original retirement result preserves the hold without repeating the effect', async context => {
  const h = await fixture(context)
  h.setRejectBeforeClose(true)
  assert.equal((await h.retirement.reconcile('execution')).releaseBlocked, true)
  assert.equal((await h.make().reconcile('execution')).releaseBlocked, true)
  assert.equal(h.effects.length, 1)
  assert.deepEqual(h.reads, [h.effects[0]])
  assert.deepEqual(h.state.snapshot().executions.execution!.nativeHelpers!.helper!.closedNativeCustodies, {})
})

test('pending parent-owned material prevents a new helper retirement effect', async context => {
  const h = await fixture(context)
  h.setRootPending(1)
  assert.equal((await h.retirement.reconcile('execution')).releaseBlocked, true)
  assert.deepEqual(h.effects, [])
})

test('native mailbox work keeps a completed-turn helper and its family running', async context => {
  const h = await fixture(context)
  h.setEligibility(false)
  assert.equal((await h.retirement.reconcile('execution')).releaseBlocked, false)
  assert.equal(h.holds(), 0)
  assert.deepEqual(h.effects, [])
  h.setEligibility(true)
  assert.equal((await h.retirement.reconcile('execution')).releaseBlocked, false)
  assert.equal(h.effects.length, 1)
})

test('cold original pending from the earlier Host needs exact native absence to release and retry', async context => {
  const h = await fixture(context)
  const original = await h.seedPriorHostPending()
  h.setEligibility(false)
  assert.equal((await h.make().reconcile('execution')).releaseBlocked, true)
  h.setConfirmedUnattempted()
  assert.equal((await h.make().reconcile('execution')).releaseBlocked, false)
  assert.deepEqual(h.effects, [])
  assert.deepEqual(h.reads, [original, original])
  h.setEligibility(true)
  assert.equal((await h.make().reconcile('execution')).releaseBlocked, false)
  assert.deepEqual(h.effects, [original])
  assert.equal((await h.operations.read(original, h.binding)).state, 'completed')
})

test('new command activity after a natively deferred old retirement uses its current cut', async context => {
  const h = await fixture(context)
  const old = await h.seedPriorHostPending()
  h.setEligibility(true)
  h.setConfirmedUnattempted()
  h.setCommandSequence(1)
  assert.equal((await h.make().reconcile('execution')).releaseBlocked, false)
  assert.deepEqual(h.reads, [old])
  assert.equal(h.effects.length, 1)
  assert.notEqual(h.effects[0], old)
  assert.equal(h.state.snapshot().executions.execution!.nativeHelpers!.helper!.closedNativeCustodies['helper-custody']!.finalCommandSequence, 1)
})

test('materialization reuses only a complete idle held family without possible retirement effects', async t => {
  const f = await fixture(t)
  const settled = (family: ManagedParticipantState) => f.retirement.heldCensusSettled('execution', f.native, family)
  f.setEligibility(false)
  assert.equal(settled(f.rootState()), false)
  await f.native.holdManagedParticipant('root')
  const held = f.rootState()
  assert.equal(settled(held), true)
  assert.equal(settled({ ...held, freshness: 'partial' }), false)
  assert.equal(settled({ ...held, internalHelpers: [] }), false)
  assert.equal(settled({ ...held, control: { ...held.control!, familyActiveInference: 1 } }), false)
  assert.equal(settled({ ...held, control: { ...held.control!, custodyId: 'other' } }), false)
  assert.equal(settled({ ...held, internalHelpers: [{ ...held.internalHelpers![0]!, commandCoverage: 'recovered_partial' }] }), false)
  assert.equal(settled({ ...held, internalHelpers: [], control: { ...held.control!, helperMembers: [] } }), true)
  f.setEligibility(true)
  assert.equal(settled(f.rootState()), false)
  assert.equal((await f.retirement.reconcile('execution')).status, 'ready')
  assert.equal(f.effects.length, 1)
})
