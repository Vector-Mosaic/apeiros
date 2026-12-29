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
  return { state, operations, binding, effects, reads, restorations, make, retirement: make(), native, rootState, output,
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

// Keep the actual operation, result and index writers. Only the held native
// family and its owner replies are controlled here.
async function familyFixture(t: test.TestContext, parents: Record<string, string>) {
  const h = await fixture(t)
  const receipts = new Map<string, ManagedParticipantHelperRetirement>()
  const missing = new Set<string>(), interrupted = new Set<string>(), ineligible = new Set<string>()
  const publications: string[][] = []
  const names = Object.keys(parents)
  const command = (id: string) => ({ turnId: 'turn-' + id, itemId: 'item-' + id, processId: 'pid-' + id,
    status: 'completed', exitCode: 0, descendantStatus: 'settled' as const })
  const census = (): ManagedParticipantState => {
    const root = h.rootState(), template = root.internalHelpers![0]!
    const helperMembers = names.map(threadId => {
      const receipt = receipts.get(threadId)
      return { threadId, parentThreadId: parents[threadId]!, custodyId: 'custody-' + threadId, closed: !!receipt,
        ...(receipt ? { retirementOperationId: receipt.operationId, finalCommandSequence: receipt.finalCommandSequence } : {}) }
    })
    return { ...root, control: { ...root.control!, helperMembers, helperGeneration: 1 + receipts.size },
      internalHelpers: helperMembers.map(({ threadId, parentThreadId, custodyId, closed }, i): ManagedParticipantState => ({
        ...template, threadId, internalHelperParentThreadId: parentThreadId, internalHelperClosed: closed,
        latestTurn: { id: 'turn-' + threadId, status: ['completed', 'interrupted', 'failed'][i % 3]! },
        lifecycle: closed ? 'retired' : 'active', commands: [command(threadId)],
        commandCoverage: closed && !h.restorations.includes(threadId) ? 'recovered_partial' : 'connection_lifetime',
        control: { ...template.control!, custodyId, commandSequence: 1, helperRetirementEligible: !ineligible.has(threadId) },
      })) }
  }
  h.native.readManagedParticipantState = async () => census()
  h.native.retireManagedHelper = async (root, input) => {
    assert.equal(root, 'root')
    assert.equal(census().control!.held, true)
    const id = input.helperThreadId
    assert.equal(receipts.has(id), false)
    assert.equal(input.expectedCustodyId, 'custody-' + id)
    const original = await h.operations.read(input.operationId, h.binding)
    assert.equal(original.state, 'pending')
    assert.deepEqual((original.request as { basis: unknown }).basis, { executionId: 'execution', nativeThreadId: id,
      custodyId: input.expectedCustodyId, finalCommandSequence: 1, commands: [command(id)] })
    h.effects.push(id)
    const receipt: ManagedParticipantHelperRetirement = { operationId: input.operationId, threadId: id,
      parentThreadId: parents[id]!, custodyId: input.expectedCustodyId, finalCommandSequence: 1, closed: true, state: 'closed' }
    receipts.set(id, receipt)
    if (interrupted.has(id)) throw new Error('Lost native acknowledgement')
    return receipt
  }
  h.native.readManagedHelperRetirement = async (_, input) => {
    h.reads.push(input.helperThreadId)
    const receipt = receipts.get(input.helperThreadId)
    assert.equal(receipt?.operationId, input.operationId)
    return missing.has(input.helperThreadId) ? null : receipt!
  }
  let store = h.state
  const observePublications = () => {
    const record = store.recordClosedNativeHelpers.bind(store)
    store.recordClosedNativeHelpers = async input => {
      publications.push(input.closed.map(proof => proof.nativeThreadId))
      for (const proof of input.closed) {
        const receipt = receipts.get(proof.nativeThreadId)!
        const original = await h.operations.read(receipt.operationId, h.binding)
        assert.equal(original.state, 'completed')
        assert.deepEqual(original.response, { receipt, closed: proof })
      }
      await record(input)
    }
  }
  observePublications()
  h.native.restoreClosedManagedCustody = (threadId, proofs) => {
    const helper = store.readExecution('execution')!.nativeHelpers![threadId]!
    const original = helper.closedNativeCustodies[helper.nativeCustodyId]
    assert.ok(original)
    assert.deepEqual(proofs, [original])
    h.restorations.push(threadId)
  }
  const restart = async () => {
    store = new ParticipantStateStore(store.filename, store.missionId)
    await store.load()
    observePublications()
    h.restorations.length = 0
    return new ParticipantHelperRetirement(store, h.operations, h.output, () => h.native)
  }
  return { ...h, receipts, missing, interrupted, ineligible, publications, restart, census }
}

test('a large recovered family publishes one closure batch and preserves every original command and receipt', async t => {
  const names = Array.from({ length: 18 }, (_, i) => 'helper-' + i)
  const h = await familyFixture(t, Object.fromEntries(names.map(id => [id, 'root'])))
  const first = h.retirement.reconcile('execution')
  assert.equal(h.retirement.reconcile('execution'), first)
  const result = await first
  assert.equal(result.releaseBlocked, false)
  assert.deepEqual(result.closed, names)
  assert.deepEqual(h.effects, names)
  assert.deepEqual(h.restorations, names)
  assert.deepEqual(h.publications, [names])
  const stopped = await h.state.readStoppedRecoverySnapshot()
  const retained = stopped.executions[0]!.nativeHelpers
  assert.equal(retained.length, names.length)
  for (const helper of retained) {
    const receipt = h.receipts.get(helper.nativeThreadId)!
    const record = await h.operations.read(receipt.operationId, h.binding)
    assert.deepEqual(record.response, { receipt, closed: helper.closedNativeCustody })
    assert.equal(helper.closedNativeCustody!.commands[0]!.itemId, 'item-' + helper.nativeThreadId)
  }
})

test('lost helper replies retain their own hold while confirmed siblings publish and recover without replay', async t => {
  const h = await familyFixture(t, { a: 'root', b: 'root', c: 'root', d: 'root', mailbox: 'root' })
  h.interrupted.add('b')
  h.interrupted.add('d')
  h.ineligible.add('mailbox')
  const first = await h.retirement.reconcile('execution')
  assert.equal(first.releaseBlocked, true)
  assert.deepEqual(first.closed, ['a', 'c'])
  assert.deepEqual(h.publications, [['a', 'c']])
  h.missing.add('b')
  const owner = await h.restart()
  const partial = await owner.reconcile('execution')
  assert.equal(partial.releaseBlocked, true)
  assert.deepEqual(partial.closed, ['d'])
  assert.deepEqual(partial.pending, [{ native_thread_id: 'b', reason: 'native_helper_retirement_original_unresolved' }])
  h.missing.clear()
  const settled = await owner.reconcile('execution')
  assert.equal(settled.releaseBlocked, false)
  assert.deepEqual(h.publications, [['a', 'c'], ['d'], ['b']])
  assert.deepEqual(h.effects, ['a', 'b', 'c', 'd'])
  assert.deepEqual(h.reads, ['b', 'd', 'b'])
})

test('restart reconciles exact completed receipts on either side of an interrupted family publication', async t => {
  for (const committed of [false, true]) await t.test(committed ? 'after index commit' : 'before index commit', async child => {
    const h = await familyFixture(child, { a: 'root', b: 'root', c: 'root' })
    const record = h.state.recordClosedNativeHelpers.bind(h.state)
    h.state.recordClosedNativeHelpers = async input => {
      if (committed) await record(input)
      throw new Error('Publication reply unavailable')
    }
    const first = await h.retirement.reconcile('execution')
    assert.equal(first.releaseBlocked, true)
    assert.deepEqual(first.closed, [])
    assert.deepEqual(h.restorations, [])
    const snapshot = await h.state.readStoppedRecoverySnapshot()
    assert.equal(snapshot.executions[0]!.nativeHelpers.filter(x => x.closedNativeCustody).length, committed ? 3 : 0)
    for (const receipt of h.receipts.values()) assert.equal((await h.operations.read(receipt.operationId, h.binding)).state, 'completed')
    const owner = await h.restart()
    const recovered = await owner.reconcile('execution')
    assert.equal(recovered.releaseBlocked, false)
    assert.deepEqual(h.effects, ['a', 'b', 'c'])
    assert.deepEqual(h.reads, committed ? [] : h.effects)
    assert.deepEqual(h.publications, [h.effects])
    assert.deepEqual(h.restorations, h.effects)
  })
})

test('a parent waits for its descendants to be published and restored before retirement', async t => {
  const h = await familyFixture(t, { parent: 'root', one: 'parent', two: 'parent', sibling: 'root' })
  const restore = h.native.restoreClosedManagedCustody
  h.native.restoreClosedManagedCustody = (id, proofs) => {
    if (id === 'one') throw new Error('Original closure not restored')
    restore(id, proofs)
  }
  const pending = await h.retirement.reconcile('execution')
  assert.equal(pending.releaseBlocked, true)
  assert.deepEqual(h.effects, ['one', 'two', 'sibling'])
  assert.deepEqual(h.publications, [['one', 'two'], ['sibling']])
  assert.deepEqual(pending.closed, ['two', 'sibling'])
  h.native.restoreClosedManagedCustody = restore
  const recovered = await (await h.restart()).reconcile('execution')
  assert.equal(recovered.releaseBlocked, false)
  assert.deepEqual(h.effects, ['one', 'two', 'sibling', 'parent'])
  assert.deepEqual(h.publications, [['one', 'two'], ['sibling'], ['parent']])
})
