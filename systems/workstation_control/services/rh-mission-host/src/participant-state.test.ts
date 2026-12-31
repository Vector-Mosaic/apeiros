import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { Worker } from 'node:worker_threads'

import type { ManagedParticipantCommand, ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { continuationRequest, turnScope, type TurnDecision } from './participant-continuation.js'
import type { ParticipantPublication } from './participant-state-files.js'
import { ParticipantStateStore, isCollectionSettled, type ParticipantClosedNativeCustody, type ParticipantCodeModeCollection,
  type ParticipantCodeModeResolution, type ParticipantExecutionRecord, type ParticipantRecoveryReference } from './participant-state.js'

const hash = (text: string): string => createHash('sha256').update(text).digest('hex')

// The filesystem injection tests need to see individual calls. Run the same
// publication body in this isolate for those tests only. All other fixtures
// use the production worker, including physical faults and lost confirmations.
class InspectableStore extends ParticipantStateStore {
  protected override dispatchPublication(publication: ParticipantPublication): Promise<void> {
    return this.writePublication(publication)
  }
}

async function fixture(context: test.TestContext, Store = ParticipantStateStore) {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-participant-state-'))
  context.after(async () => { await fs.promises.rm(directory, { recursive: true, force: true }) })
  const filename = path.join(directory, 'participants.json')
  const store = new Store(filename, 'mission-rh')
  await store.load()
  return { directory, filename, store }
}

function execution(id: string, text = 'Exact scientific working material.'): ParticipantExecutionRecord {
  const workspaceRoot = `/private/execution-${id}`
  const request: ManagedParticipantRequest = {
    executionId: id, mode: 'goal', objective: text, developerInstructions: 'Preserve the exact continuing role.',
    dynamicTools: [], environments: [{ environmentId: 'local', cwd: workspaceRoot }],
  }
  return {
    participantId: `participant-${id}`, executionId: id, nativeThreadId: null, nativeCustodyId: null, nativeCodeModeCollections: {}, closedNativeCustodies: {},
    launchId: `launch-${id}`, dispatchId: `dispatch-${id}`, responsibilityId: 'mission-rh.role1', assignmentId: null,
    role: 'role1', workspaceRoot, phase: 'dispatch_prepared', request,
    originalOperationId: `original-${id}`, dispatchRequest: { operation: 'authorize_dispatch', input: { launch_id: `launch-${id}` } },
    formalGrant: null, observationIncarnations: [], openingPortions: [{ handle: `opening-${id}`, text }],
    disposition: 'prepare', failure: null, lastNativeState: null,
    createdAt: '2026-10-29T00:00:00.000Z', updatedAt: '2026-10-29T00:00:00.000Z',
  }
}

async function filesFor(filename: string, id: string) {
  const index = JSON.parse(await fs.promises.readFile(filename, 'utf8')) as {
    schemaVersion: string; executions: Record<string, { controlSha256: string }>
  }
  assert.equal(index.schemaVersion, 'workstation_control.rh_participant_host_index.v2')
  const directory = path.join(`${filename}.records`, 'executions', hash(id))
  const controlPath = path.join(directory, `control-${index.executions[id]!.controlSha256}.json`)
  const controlText = await fs.promises.readFile(controlPath, 'utf8')
  assert.equal(hash(controlText), index.executions[id]!.controlSha256)
  const control = JSON.parse(controlText) as { immutablePayloadSha256: string; control: Omit<ParticipantExecutionRecord, 'request' | 'openingPortions' | 'dispatchRequest' | 'formalGrant' | 'closedNativeCustodies'> }
  const payloadPath = path.join(directory, `payload-${control.immutablePayloadSha256}.json`)
  const payloadText = await fs.promises.readFile(payloadPath, 'utf8')
  assert.equal(hash(payloadText), control.immutablePayloadSha256)
  return { index, directory, controlPath, control, payloadPath, payloadText }
}

function researcher(id: string): ParticipantExecutionRecord {
  const e = execution(id)
  const request = continuationRequest({ ...e.request, mode: 'turn' }, 'researcher')
  return { ...e, role: 'researcher', assignmentId: 'assignment-' + id, request, continuation: request.continuation,
    phase: 'running', disposition: 'continue', turnProgress: { state: 'active' },
    nativeThreadId: 'thread-' + id, nativeCustodyId: 'session-' + id }
}

function handback(id: string): TurnDecision {
  return { action: 'wait', turnId: 'turn-' + id, scope: turnScope(id), operationId: id,
    requestedAt: '2026-12-30T22:04:00.131Z', authoredReason: 'Private handback for ' + id }
}

async function priorControls(context: test.TestContext, rows: ParticipantExecutionRecord[], Store = ParticipantStateStore) {
  const { directory, store } = await fixture(context, Store)
  const filename = path.join(directory, 'prior.json')
  const old = store.snapshot()
  for (const e of rows) old.executions[e.executionId] = e
  await fs.promises.writeFile(filename, JSON.stringify(old), { mode: 0o600 })
  const recovered = new Store(filename, 'mission-rh')
  await recovered.load()
  return recovered
}

test('all historical waits become inert in one publication without changing holds, threads or receipts', async context => {
  const original = handback('original')
  delete original.requestedAt
  delete original.authoredReason
  const one = researcher('one'), two = researcher('two'), leader = researcher('leader'), executive = researcher('executive')
  one.turnProgress = { state: 'waiting', decision: original }
  one.pendingHandbacks = [handback('other')]
  one.reportedHandback = original.operationId
  one.phase = 'suspended'
  two.turnProgress = { state: 'draining', reason: 'decision_awaits_settled_work', decision: handback('second'), revisionPending: true }
  for (const [e, role] of [[leader, 'role1'], [executive, 'executive']] as const) {
    e.role = role
    e.assignmentId = null
    e.turnProgress = { state: 'waiting', decision: handback(role) }
  }
  const store = await priorControls(context, [one, two, leader, executive])
  const filename = store.filename
  const before = await fs.promises.readFile(filename)
  const held = await new ParticipantStateStore(filename, 'mission-rh').readHeldRecoveryState()
  assert.equal(held.revisions.get('one'), store.executionRevision('one'))
  assert.deepEqual(held.state.executions.one!.turnProgress, one.turnProgress)
  assert.deepEqual((await store.readStoppedRecoveryState()).state.executions.one!.turnProgress, one.turnProgress)
  assert.deepEqual(await fs.promises.readFile(filename), before)
  const publish = context.mock.method(store as unknown as { persist(...args: unknown[]): Promise<void> }, 'persist')
  await store.retireHistoricalWaits()
  await store.retireHistoricalWaits()
  assert.equal(publish.mock.callCount(), 1)
  const recovered = new ParticipantStateStore(filename, 'mission-rh')
  await recovered.load()
  for (const e of [one, two, leader, executive]) {
    const after = recovered.readExecution(e.executionId)!
    assert.deepEqual(after.retainedWait?.decision, e.turnProgress!.decision)
    assert.equal(after.retainedWait?.state, e.turnProgress!.state)
    assert.equal(after.retainedWait?.reason, e.turnProgress!.reason)
    assert.equal(after.retainedWait?.reportedHandback, e.reportedHandback)
    assert.equal(after.reportedHandback, undefined)
    assert.deepEqual(after.pendingHandbacks, e.pendingHandbacks)
    assert.deepEqual(after.turnProgress, e === two ? { state: 'starting', revisionPending: true } : { state: 'starting' })
    assert.equal(after.phase, e.phase)
    assert.equal(after.nativeThreadId, e.nativeThreadId)
    assert.equal(after.nativeCustodyId, e.nativeCustodyId)
    assert.equal(after.updatedAt, e.updatedAt)
  }
  const projection = await recovered.readStoppedRecoverySnapshot()
  assert.doesNotMatch(JSON.stringify(projection), /Private handback|retainedWait|pendingHandbacks|reportedHandback|requestedAt/)
  const current = await fs.promises.readFile(filename)
  await recovered.retireHistoricalWaits()
  assert.deepEqual(await fs.promises.readFile(filename), current)
})

test('archiving a pending choice preserves in-flight work, operational blocks and unresolved custody', async context => {
  const rows = (['active', 'starting', 'uncertain', 'blocked', 'draining'] as const).map(state => {
    const e = researcher(state)
    e.turnProgress = { state, decision: handback(state), reason: 'operational', authorizedResume: 'predecessor' }
    return e
  })
  const store = await priorControls(context, rows)
  await store.retireHistoricalWaits()
  for (const row of rows) {
    const { decision, ...progress } = row.turnProgress!
    const current = store.readExecution(row.executionId)!
    assert.deepEqual(current.turnProgress, progress)
    assert.deepEqual(current.retainedWait?.decision, decision)
  }
})

test('generic state changes cannot create waits or forge, reassign or drop their originals', async context => {
  const e = researcher('one')
  e.turnProgress = { state: 'waiting', decision: handback('first') }
  e.pendingHandbacks = [handback('earlier')]
  const store = await priorControls(context, [e, researcher('two')])
  await assert.rejects(store.updateExecution('one', current => { delete current.turnProgress!.decision }), /retained continuation/)
  await store.retireHistoricalWaits()
  const revision = store.executionRevision('one')
  const attacks: Array<(e: ParticipantExecutionRecord) => void> = [
    current => { delete current.pendingHandbacks },
    current => { current.pendingHandbacks![0]!.scope = turnScope('other') },
    current => { current.pendingHandbacks!.push(handback('another')) },
    current => { current.retainedWait!.decision.authoredReason = 'changed' },
    current => { delete current.retainedWait },
    current => { current.participantId = 'different' },
    current => { current.assignmentId = 'different' },
    current => { current.reportedHandback = 'first' },
  ]
  for (const attack of attacks) await assert.rejects(store.updateExecution('one', attack), /retained continuation/)
  assert.equal(store.executionRevision('one'), revision)
  for (const action of ['wait', 'finish'] as const) {
    const decision = { ...handback('new'), action }
    await assert.rejects(store.updateExecution('two', current => { current.turnProgress!.decision = decision }))
    await assert.rejects(store.update(state => {
      state.executions.three = { ...researcher('three'), turnProgress: { state: 'active', decision } }
    }), /historical continuation/)
  }
})

test('interrupted wait retirement reconciles the published index before retry', async context => {
  for (const replace of [false, true]) {
    const decision = handback('original')
    const store = await priorControls(context, [{ ...researcher('one'), turnProgress: { state: 'waiting', decision } }], InspectableStore)
    const rename = fs.promises.rename.bind(fs.promises)
    const interrupted = context.mock.method(fs.promises, 'rename', async (source: fs.PathLike, target: fs.PathLike) => {
      if (String(target) !== store.filename || replace) await rename(source, target)
      if (String(target) === store.filename) throw new Error('State publication interrupted')
    })
    await assert.rejects(store.retireHistoricalWaits(), /interrupted/)
    interrupted.mock.restore()
    assert.throws(() => store.readExecution('one'), /requires reconciliation/)
    await assert.rejects(store.retireHistoricalWaits(), /requires reconciliation/)
    await store.load()
    assert.equal(store.readExecution('one')!.turnProgress!.state, replace ? 'starting' : 'waiting')
    await store.retireHistoricalWaits()
    assert.deepEqual(store.readExecution('one')!.retainedWait?.decision, decision)
    assert.deepEqual(store.readExecution('one')!.turnProgress, { state: 'starting' })
  }
})

test('bootstrap and cursor identities survive reload without rewriting the index', async context => {
  const { filename, store } = await fixture(context)
  const first = store.snapshot()
  const before = await fs.promises.stat(filename, { bigint: true })
  const recovered = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.equal(recovered.bootstrapOperationId, first.bootstrapOperationId)
  assert.equal(recovered.queryCursorKey, first.queryCursorKey)
  assert.equal((await fs.promises.stat(filename, { bigint: true })).mtimeNs, before.mtimeNs)
  await assert.rejects(store.update(state => { state.queryCursorKey = 'a'.repeat(64) }), /identities cannot change/)
  assert.equal(store.snapshot().queryCursorKey, first.queryCursorKey)
})

test('native helper custody preserves lineage, old Session closure and immutable command storage', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = { ...execution('one'), nativeThreadId: 'root-one', nativeCustodyId: 'root-custody' } })
  const root = { executionId: 'one', rootNativeThreadId: 'root-one', rootCustodyId: 'root-custody' }
  const helper = { threadId: 'helper-one', parentThreadId: 'root-one', custodyId: 'helper-custody' }
  await store.reconcileNativeHelpers({ ...root, members: [helper] })
  await assert.rejects(store.reconcileNativeHelpers({ ...root, members: [{ ...helper, custodyId: 'replacement-custody' }] }), /remains unresolved/)
  await store.reconcileNativeHelpers({ ...root, members: [] })
  assert.equal(store.snapshot().executions.one!.nativeHelpers!['helper-one']!.nativeCustodyId, 'helper-custody',
    'an empty current incarnation does not erase historical custody')
  await assert.rejects(store.update(state => { state.executions.one!.nativeHelpers = {} }), /cannot discard or rewrite/)
  const closed: ParticipantClosedNativeCustody = { executionId: 'one', nativeThreadId: 'helper-one', custodyId: 'helper-custody',
    closedAt: '2026-11-10T12:00:00Z', finalCommandSequence: 0, commands: [] }
  await store.recordClosedNativeHelpers({ ...root, closed: [closed] })
  const before = await filesFor(filename, 'one')
  const diskControl = JSON.parse(await fs.promises.readFile(before.controlPath, 'utf8'))
  assert.equal(diskControl.control.nativeHelpers['helper-one'].closedNativeCustodies, undefined)
  assert.deepEqual(JSON.parse(before.payloadText).payload.nativeHelperClosedCustodies['helper-one'], { 'helper-custody': closed })
  await store.update(state => { state.executions.one!.phase = 'suspended' })
  assert.equal((await filesFor(filename, 'one')).control.immutablePayloadSha256, before.control.immutablePayloadSha256)
  await store.reconcileNativeHelpers({ ...root, members: [{ ...helper, custodyId: 'replacement-custody' }] })
  const reloaded = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.equal(reloaded.executions.one!.nativeHelpers!['helper-one']!.nativeCustodyId, 'replacement-custody')
  assert.deepEqual(reloaded.executions.one!.nativeHelpers!['helper-one']!.closedNativeCustodies['helper-custody'], closed)
  await assert.rejects(store.update(state => {
    state.executions.one!.nativeHelpers!['helper-one']!.closedNativeCustodies = {}
  }), /cannot discard or change closed helper custody/)
})

test('native helper census rejects cycles and a different parent while preserving the original inventory', async context => {
  const { store } = await fixture(context)
  await store.update(state => { state.executions.one = { ...execution('one'), nativeThreadId: 'root-one', nativeCustodyId: 'root-custody' } })
  const root = { executionId: 'one', rootNativeThreadId: 'root-one', rootCustodyId: 'root-custody' }
  await assert.rejects(store.reconcileNativeHelpers({ ...root, members: [
    { threadId: 'helper-one', parentThreadId: 'helper-two', custodyId: 'helper-one-custody' },
    { threadId: 'helper-two', parentThreadId: 'helper-one', custodyId: 'helper-two-custody' },
  ] }), /Invalid native helper lineage/)
  assert.equal(store.snapshot().executions.one!.nativeHelpers, undefined)
  await store.reconcileNativeHelpers({ ...root, members: [{ threadId: 'helper-one', parentThreadId: 'root-one', custodyId: 'helper-one-custody' }] })
  await assert.rejects(store.reconcileNativeHelpers({ ...root, members: [{ threadId: 'helper-one', parentThreadId: 'other-root', custodyId: 'helper-one-custody' }] }), /original parent changed/)
})

test('an observed empty native helper inventory survives immutable payload publication and reload', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = { ...execution('one'), nativeThreadId: 'root-one', nativeCustodyId: 'root-custody' } })
  await store.reconcileNativeHelpers({ executionId: 'one', rootNativeThreadId: 'root-one', rootCustodyId: 'root-custody', members: [] })
  const reloaded = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(reloaded.executions.one!.nativeHelpers, {})
})

test('status changes reuse exact large input bytes and leave unrelated control records untouched', async context => {
  const { filename, store } = await fixture(context, InspectableStore)
  const large = 'ζ(s): conditional argument; retain the exact assumptions.\n'.repeat(24000)
  await store.update(state => { state.executions.one = execution('one', large); state.executions.two = execution('two', large) })
  const first = await filesFor(filename, 'one')
  const second = await filesFor(filename, 'two')
  const payloadStat = await fs.promises.stat(first.payloadPath, { bigint: true })
  const secondControlStat = await fs.promises.stat(second.controlPath, { bigint: true })
  const originalRead = fs.promises.readFile.bind(fs.promises)
  let payloadReads = 0
  const read = context.mock.method(fs.promises, 'readFile', async (...args: Parameters<typeof fs.promises.readFile>) => {
    if (String(args[0]).includes(`${path.sep}payload-`)) payloadReads++
    return originalRead(...args)
  })
  await store.update(state => { state.executions.one!.phase = 'starting' })
  const snapshot = store.snapshot()
  assert.equal(snapshot.executions.one!.phase, 'starting')
  assert.equal(snapshot.executions.one!.request.objective, large)
  assert.equal(payloadReads, 0)
  read.mock.restore()
  const changed = await filesFor(filename, 'one')
  const untouched = await filesFor(filename, 'two')
  assert.equal(changed.payloadPath, first.payloadPath)
  assert.equal((await fs.promises.stat(changed.payloadPath, { bigint: true })).mtimeNs, payloadStat.mtimeNs)
  assert.notEqual(changed.controlPath, first.controlPath)
  await assert.rejects(fs.promises.lstat(first.controlPath), { code: 'ENOENT' })
  assert.equal(untouched.controlPath, second.controlPath)
  assert.equal((await fs.promises.stat(untouched.controlPath, { bigint: true })).mtimeNs, secondControlStat.mtimeNs)
  assert.ok((await fs.promises.stat(filename)).size < 2048)
  assert.equal((await new ParticipantStateStore(filename, 'mission-rh').load()).executions.one!.request.objective, large)
})

test('snapshots isolate mutable control and share frozen input; explicit input revision retains the original', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const original = await filesFor(filename, 'one')
  const snapshot = store.snapshot()
  snapshot.executions.one!.phase = 'retired'
  snapshot.executions.one!.observationIncarnations.push('caller-only')
  snapshot.materialCustodyFailures.push({ caller_only: true })
  assert.equal(store.snapshot().executions.one!.phase, 'dispatch_prepared')
  assert.deepEqual(store.snapshot().executions.one!.observationIncarnations, [])
  assert.deepEqual(store.snapshot().materialCustodyFailures, [])
  assert.throws(() => { snapshot.executions.one!.request.objective = 'Silently replace the original.' }, TypeError)
  assert.throws(() => { snapshot.executions.one!.openingPortions[0]!.text = 'Omit the qualification.' }, TypeError)
  await store.update(state => {
    const prior = state.executions.one!
    state.executions.one = { ...prior, request: { ...prior.request, objective: 'Revised before activation.' },
      openingPortions: [{ handle: 'opening-revised', text: 'Revised qualified opening.' }] }
  })
  const revised = await filesFor(filename, 'one')
  assert.notEqual(revised.payloadPath, original.payloadPath)
  assert.equal(await fs.promises.readFile(original.payloadPath, 'utf8'), original.payloadText)
  assert.equal((await fs.promises.readdir(revised.directory)).filter(name => name.startsWith('control-')).length, 1)
  assert.equal((await fs.promises.readdir(revised.directory)).filter(name => name.startsWith('payload-')).length, 2)
  const recovered = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.equal(recovered.executions.one!.request.objective, 'Revised before activation.')
  assert.equal(recovered.executions.one!.openingPortions[0]!.text, 'Revised qualified opening.')
  assert.equal(recovered.executions.one!.originalOperationId, 'original-one')
})

test('scoped participant reads detach only the selected mutable control and preserve the cursor and frozen inputs', async context => {
  const { filename, store } = await fixture(context)
  const unloaded = new ParticipantStateStore(filename, 'mission-rh')
  assert.throws(() => unloaded.readExecution('one'), /has not been recovered/)
  assert.throws(() => unloaded.readQueryCursorKey(), /has not been recovered/)
  await store.update(state => {
    state.executions.one = execution('one')
    state.executions.two = execution('two')
  })
  const original = store.snapshot()
  const clone = context.mock.method(globalThis, 'structuredClone')
  assert.equal(store.readQueryCursorKey(), original.queryCursorKey)
  assert.equal(store.readExecution('missing'), null)
  assert.equal(store.readExecution('constructor'), null)
  assert.equal(clone.mock.callCount(), 0)
  const selected = store.readExecution('one')!
  assert.equal(clone.mock.callCount(), 1)
  assert.equal(selected.request, original.executions.one!.request)
  assert.equal(selected.openingPortions, original.executions.one!.openingPortions)
  assert.ok(Object.isFrozen(selected.request))
  assert.equal(selected.nativeHelpers, undefined)
  selected.observationIncarnations.push('private-to-reader')
  assert.deepEqual(store.readExecution('one')!.observationIncarnations, [])
  assert.equal(store.readBootstrapOperationId(), original.bootstrapOperationId)
  const failures = store.readMaterialCustodyFailures()
  assert.deepEqual(failures, original.materialCustodyFailures)
  failures.push({ execution_id: 'not-published' })
  assert.deepEqual(store.readMaterialCustodyFailures(), original.materialCustodyFailures)
})

test('single execution changes isolate mutable aliases and keep unrelated revisions through reload', async context => {
  const { filename, store } = await fixture(context)
  const other = execution('two')
  const pending = ['original']
  other.lastNativeState = { pending }
  await store.update(state => { state.executions.one = execution('one'); state.executions.two = other })
  const revision = store.executionRevision('two')
  other.observationIncarnations.push('external')
  pending.push('external')
  const clones = context.mock.method(globalThis, 'structuredClone')
  const returned = await store.updateExecution('one', row => {
    row.phase = 'starting'
    row.observationIncarnations.push('first')
    return row
  })
  assert.ok(!clones.mock.calls.some(call => (call.arguments[0] as ParticipantExecutionRecord)?.executionId === 'two'))
  clones.mock.restore()
  returned.phase = 'failed'
  returned.observationIncarnations.push('late')
  assert.equal(store.readExecution('one')!.phase, 'starting')
  assert.deepEqual(store.readExecution('one')!.observationIncarnations, ['first'])
  assert.equal(store.executionRevision('two'), revision)
  assert.deepEqual(store.readExecution('two')!.observationIncarnations, [])
  assert.deepEqual(store.readExecution('two')!.lastNativeState, { pending: ['original'] })
  await assert.rejects(store.updateExecution('constructor', () => {}), /Unknown execution/)
  await assert.rejects(store.updateExecution(undefined as unknown as string, () => {}), /Unknown execution/)
  await assert.rejects(store.updateExecution('one', async row => { row.phase = 'failed' }), /synchronous/)
  await assert.rejects(store.updateExecution('one', row => { row.executionId = 'two' }), /identity is invalid/)
  const reopened = new ParticipantStateStore(filename, 'mission-rh')
  assert.deepEqual(await reopened.load(), store.snapshot())
  const coldClones = context.mock.method(globalThis, 'structuredClone')
  await reopened.updateExecution('one', row => { row.phase = 'running' })
  assert.ok(!coldClones.mock.calls.some(call => (call.arguments[0] as ParticipantExecutionRecord)?.executionId === 'two'))
  coldClones.mock.restore()
  assert.equal(reopened.executionRevision('two'), revision)
})

test('single execution and whole-state edits share the same order and custody checks', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'original', executionId: 'one', nativeThreadId: 'thread',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 0, commands: [] }
  await Promise.all([
    store.update(state => { state.executions.one = { ...execution('one'), nativeThreadId: 'thread',
      closedNativeCustodies: { original: closed } } }),
    store.updateExecution('one', row => { row.phase = 'starting' }),
    store.update(state => {
      assert.equal(state.executions.one!.phase, 'starting')
      state.executions.two = execution('two')
      state.materialCustodyFailures.push({ retained: true })
    }),
    store.updateExecution('one', row => { row.phase = 'running' }),
    store.updateExecution('two', row => { row.formalGrant = { granted: true } }),
  ])
  const previous = store.snapshot()
  assert.equal(previous.executions.one!.phase, 'running')
  assert.deepEqual(previous.executions.two!.formalGrant, { granted: true })
  assert.deepEqual(previous.materialCustodyFailures, [{ retained: true }])
  await assert.rejects(store.updateExecution('one', row => { row.nativeThreadId = 'other' }), /custody binding/)
  await assert.rejects(store.updateExecution('one', row => { row.closedNativeCustodies = {} }), /cannot discard/)
  await assert.rejects(store.updateExecution('two', row => {
    row.nativeThreadId = 'thread'
    row.closedNativeCustodies = previous.executions.one!.closedNativeCustodies
  }), /custody binding/)
  await assert.rejects(store.updateExecution('one', row => {
    row.closedNativeCustodies = { original: { ...closed, finalCommandSequence: null } }
  }), /cannot discard/)
  assert.deepEqual(await new ParticipantStateStore(filename, 'mission-rh').load(), previous)
})

test('worker exit fences the queued writer and never replays an uncertain publication', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const before = await fs.promises.readFile(filename)
  const send = Worker.prototype.postMessage
  let submissions = 0
  const fault = context.mock.method(Worker.prototype, 'postMessage', function (this: Worker, request: { filename?: string }) {
    if (request?.filename !== filename) return send.call(this, request)
    submissions++
    void this.terminate()
  })
  await Promise.all([
    assert.rejects(store.updateExecution('one', e => { e.phase = 'starting' }), /worker exited without confirmation/),
    assert.rejects(store.updateExecution('one', e => { e.phase = 'running' }), /requires reconciliation/),
  ])
  fault.mock.restore()
  assert.equal(submissions, 1)
  assert.throws(() => store.snapshot(), /requires reconciliation/)
  assert.deepEqual(await fs.promises.readFile(filename), before)
  assert.equal((await store.load()).executions.one!.phase, 'dispatch_prepared')
  await store.updateExecution('one', e => { e.phase = 'suspended' })
  assert.deepEqual((await new ParticipantStateStore(filename, 'mission-rh').readStoppedRecoveryState()).state, store.snapshot())
})

test('worker reports failed control cleanup after durable replacement and reload selects the actual index', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const { controlPath, payloadPath } = await filesFor(filename, 'one')
  const original = await fs.promises.readFile(controlPath)
  await fs.promises.writeFile(controlPath, 'fixture corruption')
  await assert.rejects(store.updateExecution('one', e => { e.phase = 'running' }), /retained record content changed/)
  await assert.rejects(store.update(() => {}), /requires reconciliation/)
  const published = await filesFor(filename, 'one')
  assert.notEqual(published.controlPath, controlPath)
  assert.equal(published.control.control.phase, 'running')
  assert.equal(published.payloadPath, payloadPath)
  assert.equal(await fs.promises.readFile(controlPath, 'utf8'), 'fixture corruption')
  await fs.promises.writeFile(controlPath, original)
  assert.equal((await store.load()).executions.one!.phase, 'running')
  await assert.rejects(fs.promises.lstat(controlPath), { code: 'ENOENT' })
})

test('suspending retries preserve the published timestamp only for the same pending hold and binding', async context => {
  const { store, filename } = await fixture(context)
  const original = execution('one')
  original.nativeThreadId = 'root'
  original.nativeCustodyId = 'owner'
  original.phase = 'suspending'
  original.lastNativeState = { state: 'retained_execution', pause_operation_id: 'hold',
    participant: { executionId: 'one', threadId: 'root', control: { executionId: 'one', custodyId: 'owner' } } }
  await store.update(state => { state.executions.one = original })
  const publish = context.mock.method(store as unknown as { persist(...args: unknown[]): Promise<void> }, 'persist')
  const park = (pause = 'hold', owner = 'owner') => store.recordSuspending('one', 'root', owner, pause)
  const before = store.executionForPoll('one')!
  const index = await fs.promises.readFile(filename)
  await park()
  assert.equal(publish.mock.callCount(), 0)
  assert.equal(store.executionForPoll('one'), before)
  assert.equal(before.updatedAt, original.updatedAt)
  assert.deepEqual(await fs.promises.readFile(filename), index)

  const phase = store.updateExecution('one', row => { row.phase = 'suspended' })
  const recheck = park()
  assert.equal(store.executionForPoll('one'), before)
  await Promise.all([phase, recheck])
  assert.equal(publish.mock.callCount(), 2)
  assert.equal(store.executionForPoll('one')!.phase, 'suspending')
  assert.notEqual(store.executionForPoll('one')!.updatedAt, before.updatedAt)
  await park('next')
  await park('hold', 'different-owner')
  assert.equal(publish.mock.callCount(), 4)
  const change = store.updateExecution('one', row => { row.nativeCustodyId = 'replacement' })
  const current = park('hold', 'replacement')
  await Promise.all([change, current])
  assert.equal(publish.mock.callCount(), 6, 'the earlier hold belongs to the old native owner')
  const finish = store.updateExecution('one', row => { row.phase = 'completed' })
  const late = park()
  await Promise.all([finish, late])
  assert.equal(store.executionForPoll('one')!.phase, 'completed')
  await assert.rejects(store.recordSuspending('unknown', 'root', 'owner', 'hold'), /Unknown execution identity/)
})

test('a pending park retry cannot skip the failed-publication fence', async context => {
  const { store } = await fixture(context)
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: 'root', nativeCustodyId: 'owner',
      phase: 'suspending', lastNativeState: { pause_operation_id: 'hold',
        participant: { executionId: 'one', threadId: 'root', control: { executionId: 'one', custodyId: 'owner' } } } }
  })
  context.mock.method(store as unknown as { persist(...args: unknown[]): Promise<void> }, 'persist',
    async () => { throw new Error('unconfirmed publication') })
  const first = store.updateExecution('one', row => { row.phase = 'suspended' })
  const repeat = store.recordSuspending('one', 'root', 'owner', 'hold')
  await Promise.all([assert.rejects(first, /unconfirmed publication/), assert.rejects(repeat, /requires reconciliation/)])
})

test('a single-execution publication fences both writers on either side of an uncertain index replacement', async context => {
  for (const replace of [false, true]) {
    const { filename, store } = await fixture(context, InspectableStore)
    await store.update(state => { state.executions.one = execution('one'); state.executions.two = execution('two') })
    const otherRevision = store.executionRevision('two')
    const rename = fs.promises.rename.bind(fs.promises)
    const interrupted = context.mock.method(fs.promises, 'rename', async (source: fs.PathLike, target: fs.PathLike) => {
      if (String(target) !== filename || replace) await rename(source, target)
      if (String(target) === filename) throw new Error('fixture interruption')
    })
    await assert.rejects(store.updateExecution('one', row => { row.phase = 'running' }), /fixture interruption/)
    interrupted.mock.restore()
    await assert.rejects(store.updateExecution('two', row => { row.phase = 'failed' }), /requires reconciliation/)
    await assert.rejects(store.update(() => {}), /requires reconciliation/)
    const restored = await store.load()
    assert.equal(restored.executions.one!.phase, replace ? 'running' : 'dispatch_prepared')
    assert.equal(store.executionRevision('two'), otherRevision)
    await store.updateExecution('two', row => { row.phase = 'starting' })
    const recovered = await new ParticipantStateStore(filename, 'mission-rh').load()
    assert.equal(recovered.executions.two!.phase, 'starting')
    assert.equal(recovered.executions.one!.phase, restored.executions.one!.phase)
  }
})

test('every indexed control and input is durable before the new index becomes visible', async context => {
  const { filename, store } = await fixture(context, InspectableStore)
  const rename = fs.promises.rename.bind(fs.promises)
  const open = fs.promises.open.bind(fs.promises)
  const synced = new Set<string>()
  const opened = context.mock.method(fs.promises, 'open', async (...args: Parameters<typeof fs.promises.open>) => {
    const file = await open(...args)
    const sync = file.sync.bind(file)
    file.sync = async () => { await sync(); synced.add(String(args[0])) }
    return file
  })
  let checked = false
  const intercepted = context.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    if (String(destination) !== filename) assert.ok(synced.has(String(source)), 'record file must be synced before publication')
    if (String(destination) === filename) {
      assert.ok(synced.has(String(source)), 'index file must be synced before replacement')
      const candidate = JSON.parse(await fs.promises.readFile(source, 'utf8')) as { executions: Record<string, { controlSha256: string }> }
      assert.equal(Object.keys(candidate.executions).length, 2)
      for (const [id, reference] of Object.entries(candidate.executions)) {
        const base = path.join(`${filename}.records`, 'executions', hash(id))
        const controlText = await fs.promises.readFile(path.join(base, `control-${reference.controlSha256}.json`), 'utf8')
        assert.equal(hash(controlText), reference.controlSha256)
        const control = JSON.parse(controlText) as { immutablePayloadSha256: string }
        const payloadText = await fs.promises.readFile(path.join(base, `payload-${control.immutablePayloadSha256}.json`), 'utf8')
        assert.equal(hash(payloadText), control.immutablePayloadSha256)
        if (process.platform !== 'win32') assert.ok(synced.has(base), 'referenced record names must be durable before index publication')
      }
      checked = true
    }
    await rename(source, destination)
  })
  await store.update(state => { state.executions.one = execution('one'); state.executions.two = execution('two') })
  intercepted.mock.restore()
  opened.mock.restore()
  assert.equal(checked, true)
  assert.equal(Object.keys((await new ParticipantStateStore(filename, 'mission-rh').load()).executions).length, 2)
})

test('failure before index publication exposes neither half of a multi-execution change', async context => {
  const { filename, store } = await fixture(context, InspectableStore)
  await store.update(state => { state.executions.one = execution('one'); state.executions.two = execution('two') })
  const before = await fs.promises.readFile(filename, 'utf8')
  const rename = fs.promises.rename.bind(fs.promises)
  const intercepted = context.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    if (String(destination) === filename) throw new Error('fixture interruption before index replacement')
    await rename(source, destination)
  })
  await assert.rejects(store.update(state => { state.executions.one!.phase = 'running'; state.executions.two!.phase = 'running' }), /fixture interruption/)
  intercepted.mock.restore()
  assert.equal(await fs.promises.readFile(filename, 'utf8'), before)
  await assert.rejects(store.update(state => { state.executions.one!.phase = 'suspended' }), /requires reconciliation/)
  const recovered = await store.load()
  assert.equal(recovered.executions.one!.phase, 'dispatch_prepared')
  assert.equal(recovered.executions.two!.phase, 'dispatch_prepared')
  await store.update(state => { state.executions.one!.phase = 'running'; state.executions.two!.phase = 'running' })
  assert.equal((await new ParticipantStateStore(filename, 'mission-rh').load()).executions.two!.phase, 'running')
})

test('an uncertain reply after index replacement recovers the committed state before another update', async context => {
  const { filename, store } = await fixture(context, InspectableStore)
  await store.update(state => { state.executions.one = execution('one') })
  const rename = fs.promises.rename.bind(fs.promises)
  const intercepted = context.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    await rename(source, destination)
    if (String(destination) === filename) throw new Error('fixture interruption after index replacement')
  })
  await assert.rejects(store.update(state => { state.executions.one!.phase = 'running' }), /fixture interruption/)
  intercepted.mock.restore()
  assert.throws(() => store.snapshot(), /requires reconciliation/)
  assert.throws(() => store.readExecution('one'), /requires reconciliation/)
  assert.throws(() => store.readExecution('missing'), /requires reconciliation/)
  assert.throws(() => store.readQueryCursorKey(), /requires reconciliation/)
  await assert.rejects(store.update(state => { state.executions.one!.phase = 'dispatch_prepared' }), /requires reconciliation/)
  const recovered = await store.load()
  assert.equal(recovered.executions.one!.phase, 'running')
  assert.equal(store.readExecution('one')!.phase, 'running')
  assert.equal(store.readQueryCursorKey(), recovered.queryCursorKey)
  await store.update(state => { state.executions.one!.phase = 'suspended' })
  assert.equal((await new ParticipantStateStore(filename, 'mission-rh').load()).executions.one!.phase, 'suspended')
})

test('a referenced missing or changed payload is a custody failure, never a fresh empty state', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const files = await filesFor(filename, 'one')
  const index = await fs.promises.readFile(filename, 'utf8')
  await fs.promises.writeFile(files.payloadPath, files.payloadText.replace('Exact scientific', 'Wrong scientific'))
  await assert.rejects(new ParticipantStateStore(filename, 'mission-rh').load(), /content changed/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), index)
  await fs.promises.unlink(files.payloadPath)
  await assert.rejects(new ParticipantStateStore(filename, 'mission-rh').load(), { code: 'ENOENT' })
  assert.equal(await fs.promises.readFile(filename, 'utf8'), index)
})

test('retained records without an index cannot silently bootstrap a different empty Mission', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const files = await filesFor(filename, 'one')
  await fs.promises.unlink(filename)
  await assert.rejects(new ParticipantStateStore(filename, 'mission-rh').load(), /records exist without their index/)
  assert.equal(await fs.promises.readFile(files.payloadPath, 'utf8'), files.payloadText)
  await assert.rejects(fs.promises.lstat(filename), { code: 'ENOENT' })
})

test('single-file draft conversion retains every original execution and exact query identity', async context => {
  const { filename, store } = await fixture(context)
  const draft = { ...store.snapshot(), executions: { one: execution('one'), two: { ...execution('two'), phase: 'completed' as const } },
    materialCustodyFailures: [{ original_unresolved_observation: 'kept' }] }
  await fs.promises.writeFile(filename, JSON.stringify(draft), { mode: 0o600 })
  const upgraded = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(upgraded, draft)
  await filesFor(filename, 'one')
  await filesFor(filename, 'two')
  assert.deepEqual(await new ParticipantStateStore(filename, 'mission-rh').load(), draft)
})

test('legacy single-file records recover missing native custody as unknown without inventing it from the thread', async context => {
  const { filename, store } = await fixture(context)
  const { nativeCustodyId: _missing, nativeCodeModeCollections: _missingCollections, closedNativeCustodies: _missingClosed, ...legacy } = { ...execution('one'), nativeThreadId: 'original-native-thread' }
  const original = store.snapshot()
  const legacyClosed = { custodyId: 'earlier-session-two', executionId: 'two', nativeThreadId: 'native-thread-two',
    closedAt: '2026-10-29T09:00:00.000Z', commands: [] }
  const draft = { ...original, executions: { one: legacy, two: { ...execution('two'), nativeThreadId: legacyClosed.nativeThreadId,
    nativeCustodyId: 'actual-session-two', closedNativeCustodies: { [legacyClosed.custodyId]: legacyClosed } } } }
  await fs.promises.writeFile(filename, JSON.stringify(draft), { mode: 0o600 })
  const recovered = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(recovered.executions.one, { ...legacy, nativeCustodyId: null, nativeCodeModeCollections: {}, closedNativeCustodies: {} })
  assert.equal(recovered.executions.two!.nativeCustodyId, 'actual-session-two')
  assert.deepEqual(recovered.executions.two!.closedNativeCustodies, { [legacyClosed.custodyId]: { ...legacyClosed, finalCommandSequence: null } })
  assert.equal(recovered.bootstrapOperationId, original.bootstrapOperationId)
  assert.equal(recovered.queryCursorKey, original.queryCursorKey)
  assert.deepEqual(await new ParticipantStateStore(filename, 'mission-rh').load(), recovered)
})

test('old indexed records hydrate unknown custody and persist an actual native token without rewriting original inputs', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = { ...execution('one'), nativeThreadId: 'retained-native-thread' } })
  const original = store.snapshot()
  const files = await filesFor(filename, 'one')
  const payloadStat = await fs.promises.stat(files.payloadPath, { bigint: true })
  const legacyControl = JSON.parse(await fs.promises.readFile(files.controlPath, 'utf8')) as { immutablePayloadSha256: string; control: Record<string, unknown> }
  delete legacyControl.control.nativeCustodyId
  delete legacyControl.control.nativeCodeModeCollections
  delete legacyControl.control.closedNativeCustodies
  const legacyPayload = JSON.parse(files.payloadText) as { payload: Record<string, unknown> }
  delete legacyPayload.payload.closedNativeCustodies
  const legacyPayloadText = `${JSON.stringify(legacyPayload)}\n`
  legacyControl.immutablePayloadSha256 = hash(legacyPayloadText)
  const legacyPayloadPath = path.join(files.directory, `payload-${legacyControl.immutablePayloadSha256}.json`)
  await fs.promises.writeFile(legacyPayloadPath, legacyPayloadText, { mode: 0o600 })
  const legacyControlText = `${JSON.stringify(legacyControl)}\n`
  const legacyControlSha = hash(legacyControlText)
  await fs.promises.writeFile(path.join(files.directory, `control-${legacyControlSha}.json`), legacyControlText, { mode: 0o600 })
  files.index.executions.one = { controlSha256: legacyControlSha }
  const legacyIndexText = `${JSON.stringify(files.index)}\n`
  await fs.promises.writeFile(filename, legacyIndexText, { mode: 0o600 })
  const reopened = new ParticipantStateStore(filename, 'mission-rh')
  const recovered = await reopened.load()
  assert.equal(recovered.executions.one!.nativeCustodyId, null)
  assert.deepEqual(recovered.executions.one!.nativeCodeModeCollections, {})
  assert.deepEqual(recovered.executions.one!.closedNativeCustodies, {})
  assert.equal(recovered.executions.one!.nativeThreadId, 'retained-native-thread')
  assert.equal(await fs.promises.readFile(filename, 'utf8'), legacyIndexText)
  const actualCustody = 'native-custody:exact-physical-session-41'
  await reopened.update(state => { state.executions.one!.nativeCustodyId = actualCustody })
  const current = await filesFor(filename, 'one')
  assert.equal(current.payloadPath, files.payloadPath)
  assert.equal(await fs.promises.readFile(current.payloadPath, 'utf8'), files.payloadText)
  assert.equal((await fs.promises.stat(current.payloadPath, { bigint: true })).mtimeNs, payloadStat.mtimeNs)
  assert.equal(await fs.promises.readFile(legacyPayloadPath, 'utf8'), legacyPayloadText)
  const restarted = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.equal(restarted.executions.one!.nativeCustodyId, actualCustody)
  assert.equal(restarted.executions.one!.originalOperationId, original.executions.one!.originalOperationId)
  assert.equal(restarted.bootstrapOperationId, original.bootstrapOperationId)
  assert.equal(restarted.queryCursorKey, original.queryCursorKey)
})

test('new native custody values must be explicit null or an exact nonempty string', async context => {
  const { store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  for (const invalid of [undefined, '', ' padded ', 7]) {
    await assert.rejects(store.update(state => {
      state.executions.one!.nativeCustodyId = invalid as unknown as string | null
    }), /native execution custody identity/)
  }
  assert.equal(store.snapshot().executions.one!.nativeCustodyId, null)
})

test('populated legacy control custody migrates into a new immutable payload only at an actual state update', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: 'original-native-thread' }
    state.executions.two = execution('two')
  })
  const original = store.snapshot()
  const files = await filesFor(filename, 'one')
  const closed: ParticipantClosedNativeCustody = { custodyId: 'original-closed-session', executionId: 'one', nativeThreadId: 'original-native-thread',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: null, commands: [{ itemId: 'original-command', turnId: 'original-turn', processId: 'original-process',
      status: 'completed', exitCode: 0, descendantStatus: 'settled' }] }
  const { finalCommandSequence: _missingSequence, ...legacyClosed } = closed
  const legacyPayload = JSON.parse(files.payloadText) as { payload: Record<string, unknown> }
  delete legacyPayload.payload.closedNativeCustodies
  const legacyPayloadText = `${JSON.stringify(legacyPayload)}\n`
  const legacyPayloadSha = hash(legacyPayloadText)
  const legacyPayloadPath = path.join(files.directory, `payload-${legacyPayloadSha}.json`)
  await fs.promises.writeFile(legacyPayloadPath, legacyPayloadText, { mode: 0o600 })
  const legacyControl = { ...files.control, immutablePayloadSha256: legacyPayloadSha,
    control: { ...files.control.control, closedNativeCustodies: { [closed.custodyId]: legacyClosed } } }
  const legacyControlText = `${JSON.stringify(legacyControl)}\n`
  const legacyControlSha = hash(legacyControlText)
  await fs.promises.writeFile(path.join(files.directory, `control-${legacyControlSha}.json`), legacyControlText, { mode: 0o600 })
  files.index.executions.one = { controlSha256: legacyControlSha }
  const legacyIndexText = `${JSON.stringify(files.index)}\n`
  await fs.promises.writeFile(filename, legacyIndexText, { mode: 0o600 })
  const reopened = new ParticipantStateStore(filename, 'mission-rh')
  const recovered = await reopened.load()
  assert.deepEqual(recovered.executions.one!.closedNativeCustodies, { [closed.custodyId]: closed })
  assert.ok(Object.isFrozen(recovered.executions.one!.closedNativeCustodies))
  assert.equal(await fs.promises.readFile(filename, 'utf8'), legacyIndexText)
  assert.equal((await filesFor(filename, 'one')).control.immutablePayloadSha256, legacyPayloadSha, 'loading does not claim that old bytes cover the closure record')
  await assert.rejects(reopened.updateExecution('two', row => { row.executionId = 'wrong' }), /identity is invalid/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), legacyIndexText)
  await reopened.updateExecution('two', row => { row.phase = 'suspended' })
  const migrated = await filesFor(filename, 'one')
  assert.notEqual(migrated.control.immutablePayloadSha256, legacyPayloadSha)
  assert.equal(Object.hasOwn(migrated.control.control, 'closedNativeCustodies'), false)
  const migratedPayload = JSON.parse(migrated.payloadText) as { payload: { closedNativeCustodies: unknown } }
  assert.deepEqual(migratedPayload.payload.closedNativeCustodies, { [closed.custodyId]: closed })
  assert.equal(await fs.promises.readFile(legacyPayloadPath, 'utf8'), legacyPayloadText)
  const restarted = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(restarted.executions.one!.closedNativeCustodies, { [closed.custodyId]: closed })
  assert.equal(restarted.executions.two!.phase, 'suspended')
  assert.deepEqual(restarted.executions.one!.request, original.executions.one!.request)
  assert.equal(restarted.executions.one!.originalOperationId, original.executions.one!.originalOperationId)
  assert.equal(restarted.queryCursorKey, original.queryCursorKey)
  assert.equal(restarted.bootstrapOperationId, original.bootstrapOperationId)
})

test('conflicting closed custody copies in control and payload fail without selecting or rewriting either', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-session', executionId: 'one', nativeThreadId: 'original-native-thread',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 0, commands: [] }
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: closed.nativeThreadId, closedNativeCustodies: { [closed.custodyId]: closed } }
  })
  const files = await filesFor(filename, 'one')
  const conflicting = { ...files.control, control: { ...files.control.control,
    closedNativeCustodies: { [closed.custodyId]: { ...closed, closedAt: '2026-10-29T10:31:00.000Z' } } } }
  const text = `${JSON.stringify(conflicting)}\n`, sha = hash(text)
  await fs.promises.writeFile(path.join(files.directory, `control-${sha}.json`), text, { mode: 0o600 })
  files.index.executions.one = { controlSha256: sha }
  const indexText = `${JSON.stringify(files.index)}\n`
  await fs.promises.writeFile(filename, indexText, { mode: 0o600 })
  await assert.rejects(new ParticipantStateStore(filename, 'mission-rh').load(), /Conflicting closed native custody records/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), indexText)
  assert.equal(await fs.promises.readFile(files.payloadPath, 'utf8'), files.payloadText)
})

test('an older immutable closure without a command sequence remains unknown until its normalized payload is published', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-session', executionId: 'one', nativeThreadId: 'original-native-thread',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: null, commands: [] }
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: closed.nativeThreadId, closedNativeCustodies: { [closed.custodyId]: closed } }
  })
  const original = store.snapshot(), files = await filesFor(filename, 'one')
  const legacyPayload = JSON.parse(files.payloadText) as { payload: { closedNativeCustodies: Record<string, Record<string, unknown>> } }
  delete legacyPayload.payload.closedNativeCustodies[closed.custodyId]!.finalCommandSequence
  const legacyText = `${JSON.stringify(legacyPayload)}\n`, legacySha = hash(legacyText)
  const legacyPath = path.join(files.directory, `payload-${legacySha}.json`)
  await fs.promises.writeFile(legacyPath, legacyText, { mode: 0o600 })
  const controlText = `${JSON.stringify({ ...files.control, immutablePayloadSha256: legacySha })}\n`, controlSha = hash(controlText)
  await fs.promises.writeFile(path.join(files.directory, `control-${controlSha}.json`), controlText, { mode: 0o600 })
  files.index.executions.one = { controlSha256: controlSha }
  const indexText = `${JSON.stringify(files.index)}\n`
  await fs.promises.writeFile(filename, indexText, { mode: 0o600 })
  const reopened = new ParticipantStateStore(filename, 'mission-rh')
  const recovered = await reopened.load()
  assert.deepEqual(recovered.executions.one!.closedNativeCustodies, { [closed.custodyId]: closed })
  assert.equal(recovered.executions.one!.closedNativeCustodies[closed.custodyId]!.finalCommandSequence, null)
  assert.ok(Object.isFrozen(recovered.executions.one!.closedNativeCustodies))
  assert.equal(await fs.promises.readFile(filename, 'utf8'), indexText)
  assert.equal((await filesFor(filename, 'one')).control.immutablePayloadSha256, legacySha)
  assert.equal(await fs.promises.readFile(legacyPath, 'utf8'), legacyText)
  await reopened.update(state => { state.executions.one!.phase = 'suspended' })
  const normalized = await filesFor(filename, 'one')
  assert.notEqual(normalized.control.immutablePayloadSha256, legacySha)
  assert.deepEqual(JSON.parse(normalized.payloadText), JSON.parse(files.payloadText), 'only the normalized unknown fact is added; original payload content is otherwise unchanged')
  assert.equal(await fs.promises.readFile(legacyPath, 'utf8'), legacyText)
  const restarted = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(restarted.executions.one!.closedNativeCustodies, { [closed.custodyId]: closed })
  assert.equal(restarted.queryCursorKey, original.queryCursorKey)
  assert.equal(restarted.bootstrapOperationId, original.bootstrapOperationId)
})

test('code-mode collection heads retain exact pending and collected facts without changing original input payloads', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const original = store.snapshot()
  const files = await filesFor(filename, 'one')
  const payloadStat = await fs.promises.stat(files.payloadPath, { bigint: true })
  const key = 'a'.repeat(64)
  const pending: ParticipantCodeModeCollection = {
    custodyId: 'physical-session-one', turnId: 'original-turn', callId: 'original-call', cellId: null,
    ordinal: 0, pendingOperationId: 'original-collection-operation-0', lastRetainedOperationId: null, collected: false,
  }
  await store.update(state => { state.executions.one!.nativeCodeModeCollections[key] = pending })
  const reopened = new ParticipantStateStore(filename, 'mission-rh')
  assert.deepEqual((await reopened.load()).executions.one!.nativeCodeModeCollections, { [key]: pending })
  const collected = { ...pending, ordinal: 1,
    pendingOperationId: null, lastRetainedOperationId: 'original-collection-operation-0', collected: true }
  await reopened.update(state => { state.executions.one!.nativeCodeModeCollections[key] = collected })
  const current = await filesFor(filename, 'one')
  const restarted = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(restarted.executions.one!.nativeCodeModeCollections, { [key]: collected })
  assert.equal(restarted.executions.one!.nativeCustodyId, null, 'a collection record cannot synthesize current native Session custody')
  assert.equal(restarted.executions.one!.originalOperationId, original.executions.one!.originalOperationId)
  assert.equal(restarted.bootstrapOperationId, original.bootstrapOperationId)
  assert.equal(restarted.queryCursorKey, original.queryCursorKey)
  assert.equal(current.payloadPath, files.payloadPath)
  assert.equal(await fs.promises.readFile(current.payloadPath, 'utf8'), files.payloadText)
  assert.equal((await fs.promises.stat(current.payloadPath, { bigint: true })).mtimeNs, payloadStat.mtimeNs)
})

test('code-mode collection records reject malformed stored facts without imposing collection lifecycle policy', async context => {
  const { store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const key = 'b'.repeat(64)
  const head: ParticipantCodeModeCollection = { custodyId: 'actual-custody', turnId: 'turn', callId: 'call', cellId: 'cell',
    ordinal: 4, pendingOperationId: 'pending-4', lastRetainedOperationId: 'retained-3', collected: false }
  const { cellId: _cell, ...missingField } = head
  const invalid: unknown[] = [
    undefined, null, [], { not_a_hash: head }, { ['B'.repeat(64)]: head }, { [key]: missingField },
    { [key]: { ...head, extra: true } }, { [key]: { ...head, ordinal: -1 } },
    { [key]: { ...head, ordinal: 0.5 } }, { [key]: { ...head, ordinal: Number.MAX_SAFE_INTEGER + 1 } },
    { [key]: { ...head, cellId: 7 } }, { [key]: { ...head, pendingOperationId: '' } },
    { [key]: { ...head, collected: 'true' } }, { [key]: { ...head, custodyId: null } },
  ]
  for (const value of invalid) {
    await assert.rejects(store.update(state => {
      state.executions.one!.nativeCodeModeCollections = value as Record<string, ParticipantCodeModeCollection>
    }), /native code-mode/)
  }
  assert.deepEqual(store.snapshot().executions.one!.nativeCodeModeCollections, {})
  // Current owner facts are retained literally; storage does not decide when
  // terminal collection has been acknowledged or reconcile pending operations.
  const retained = { ...head, collected: true }
  await store.update(state => { state.executions.one!.nativeCodeModeCollections[key] = retained })
  assert.deepEqual(store.snapshot().executions.one!.nativeCodeModeCollections[key], retained)
})

test('closed native custody uses immutable revisions while ordinary phase changes reuse exact original facts', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: 'native-thread-one', nativeCustodyId: 'current-native-session' }
  })
  const original = store.snapshot()
  const files = await filesFor(filename, 'one')
  const payloadStat = await fs.promises.stat(files.payloadPath, { bigint: true })
  const command: ManagedParticipantCommand = { itemId: 'original-command', turnId: 'original-turn', processId: 'original-process',
    status: 'completed', exitCode: 0, descendantStatus: 'settled' }
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-native-session', executionId: 'one', nativeThreadId: 'native-thread-one',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 2, commands: [command, { ...command, turnId: 'different-turn', processId: null, exitCode: null }] }
  await store.update(state => { state.executions.one!.closedNativeCustodies = { ...state.executions.one!.closedNativeCustodies, [closed.custodyId]: closed } })
  const firstClosedFiles = await filesFor(filename, 'one')
  assert.notEqual(firstClosedFiles.payloadPath, files.payloadPath)
  const reopened = new ParticipantStateStore(filename, 'mission-rh')
  const recovered = await reopened.load()
  assert.deepEqual(recovered.executions.one!.closedNativeCustodies, { [closed.custodyId]: closed })
  assert.equal(recovered.executions.one!.nativeCustodyId, 'current-native-session')
  assert.equal(recovered.executions.one!.phase, original.executions.one!.phase, 'retention does not infer a current lifecycle transition')
  const retainedFacts = recovered.executions.one!.closedNativeCustodies
  const firstClosedStat = await fs.promises.stat(firstClosedFiles.payloadPath, { bigint: true })
  assert.ok(Object.isFrozen(retainedFacts) && Object.isFrozen(retainedFacts[closed.custodyId]!.commands))
  await reopened.update(state => { state.executions.one!.phase = 'suspended' })
  assert.equal(reopened.snapshot().executions.one!.closedNativeCustodies, retainedFacts, 'a phase update reuses the immutable facts without copying their commands')
  assert.equal((await filesFor(filename, 'one')).payloadPath, firstClosedFiles.payloadPath)
  assert.equal((await fs.promises.stat(firstClosedFiles.payloadPath, { bigint: true })).mtimeNs, firstClosedStat.mtimeNs)
  // A repeated historical command is not a contradiction when every original
  // captured field agrees. The Host can avoid redundant inclusion itself.
  const later = { ...closed, custodyId: 'later-closed-session', closedAt: '2026-10-29T10:40:00.000Z', finalCommandSequence: 3, commands: [command] }
  await reopened.update(state => {
    state.executions.one!.nativeCustodyId = 'another-current-session'
    state.executions.one!.closedNativeCustodies = { ...state.executions.one!.closedNativeCustodies, [later.custodyId]: later }
  })
  const current = await filesFor(filename, 'one')
  const restarted = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(restarted.executions.one!.closedNativeCustodies, { [closed.custodyId]: closed, [later.custodyId]: later })
  assert.equal(restarted.executions.one!.nativeCustodyId, 'another-current-session')
  assert.equal(restarted.executions.one!.originalOperationId, original.executions.one!.originalOperationId)
  assert.equal(restarted.bootstrapOperationId, original.bootstrapOperationId)
  assert.equal(restarted.queryCursorKey, original.queryCursorKey)
  assert.notEqual(current.payloadPath, firstClosedFiles.payloadPath)
  assert.equal(Object.hasOwn(current.control.control, 'closedNativeCustodies'), false)
  assert.equal(await fs.promises.readFile(files.payloadPath, 'utf8'), files.payloadText)
  assert.equal((await fs.promises.stat(files.payloadPath, { bigint: true })).mtimeNs, payloadStat.mtimeNs)
  assert.deepEqual(restarted.executions.one!.request, original.executions.one!.request)
})

test('closed native custody rejects unresolved, misbound, duplicate and contradictory retained commands', async context => {
  const { store } = await fixture(context)
  await store.update(state => { state.executions.one = { ...execution('one'), nativeThreadId: 'native-thread-one' } })
  const command: ManagedParticipantCommand = { itemId: 'command-one', turnId: 'turn-one', processId: null,
    status: 'completed', exitCode: 0, descendantStatus: 'settled' }
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-one', executionId: 'one', nativeThreadId: 'native-thread-one',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 1, commands: [command] }
  const entry = (change: Record<string, unknown>): unknown => ({ [closed.custodyId]: { ...closed, ...change } })
  const changedCommand = (change: Record<string, unknown>): unknown => entry({ commands: [{ ...command, ...change }] })
  const invalid: unknown[] = [
    undefined, null, [], { 'different-key': closed }, entry({ custodyId: '' }), entry({ executionId: 'other-execution' }),
    entry({ nativeThreadId: 'other-thread' }), entry({ closedAt: '' }), entry({ commands: null }), entry({ extra: true }),
    entry({ finalCommandSequence: undefined }), entry({ finalCommandSequence: -1 }), entry({ finalCommandSequence: 0.5 }),
    entry({ finalCommandSequence: Number.MAX_SAFE_INTEGER + 1 }), entry({ finalCommandSequence: '1' }),
    changedCommand({ status: 'inProgress' }), changedCommand({ descendantStatus: 'unestablished' }),
    changedCommand({ status: 'declined', processId: 'actual-process', descendantStatus: 'unestablished' }),
    changedCommand({ status: 'declined', processId: 'actual-process', descendantStatus: 'settled' }),
    changedCommand({ status: 'invented', descendantStatus: 'settled' }),
    changedCommand({ itemId: '' }), changedCommand({ turnId: 7 }), changedCommand({ processId: false }),
    changedCommand({ exitCode: 0.5 }), changedCommand({ exitCode: undefined }), changedCommand({ extra: true }),
    entry({ commands: [command, { ...command }] }),
    { [closed.custodyId]: closed, 'closed-two': { ...closed, custodyId: 'closed-two', commands: [{ ...command, exitCode: 1 }] } },
    { [closed.custodyId]: closed, 'closed-two': { ...closed, custodyId: 'closed-two', commands: [{ ...command, processId: 'changed-process' }] } },
  ]
  for (const value of invalid) {
    await assert.rejects(store.update(state => {
      state.executions.one!.closedNativeCustodies = value as Record<string, ParticipantClosedNativeCustody>
    }), /closed native custod/)
  }
  assert.deepEqual(store.snapshot().executions.one!.closedNativeCustodies, {})
  await assert.rejects(store.update(state => {
    state.executions.one!.nativeThreadId = null
    state.executions.one!.closedNativeCustodies = { [closed.custodyId]: closed }
  }), /closed native custody binding/)
})

test('closed native custody preserves declined commands with no launched process without inventing settlement', async context => {
  const { filename, store } = await fixture(context)
  const command: ManagedParticipantCommand = { itemId: 'declined-command', turnId: 'held-turn', processId: null,
    status: 'declined', exitCode: null, descendantStatus: 'unestablished' }
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-session', executionId: 'one', nativeThreadId: 'native-thread-one',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 0, commands: [command] }
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: closed.nativeThreadId, closedNativeCustodies: { [closed.custodyId]: closed } }
  })
  assert.deepEqual((await new ParticipantStateStore(filename, 'mission-rh').load()).executions.one!.closedNativeCustodies,
    { [closed.custodyId]: closed })
})

test('published closed native custody cannot be deleted or rewritten by an ordinary state update', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-one', executionId: 'one', nativeThreadId: 'native-thread-one',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 1, commands: [{ itemId: 'command', turnId: 'turn', processId: null,
      status: 'completed', exitCode: 0, descendantStatus: 'settled' }] }
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: closed.nativeThreadId, closedNativeCustodies: { [closed.custodyId]: closed } }
  })
  await assert.rejects(store.update(state => { state.executions.one!.closedNativeCustodies = {} }), /cannot discard or change closed native custody originals/)
  await assert.rejects(store.update(state => {
    state.executions.one!.closedNativeCustodies = { [closed.custodyId]: { ...closed, closedAt: '2026-10-29T11:00:00.000Z' } }
  }), /cannot discard or change closed native custody originals/)
  await assert.rejects(store.update(state => {
    state.executions.one!.closedNativeCustodies = { [closed.custodyId]: { ...closed, commands: [{ ...closed.commands[0]!, exitCode: 1 }] } }
  }), /cannot discard or change closed native custody originals/)
  await assert.rejects(store.update(state => {
    state.executions.one!.closedNativeCustodies = { [closed.custodyId]: { ...closed, finalCommandSequence: null } }
  }), /cannot discard or change closed native custody originals/)
  assert.deepEqual((await new ParticipantStateStore(filename, 'mission-rh').load()).executions.one!.closedNativeCustodies, { [closed.custodyId]: closed })
})

test('publishing closed custody detaches the supplied execution, map and command record aliases', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-one', executionId: 'one', nativeThreadId: 'native-thread-one',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 1, commands: [{ itemId: 'command', turnId: 'turn', processId: null,
      status: 'completed', exitCode: 0, descendantStatus: 'settled' }] }
  const retained = structuredClone(closed)
  const suppliedMap = { [closed.custodyId]: closed }
  const suppliedExecution = { ...execution('one'), nativeThreadId: closed.nativeThreadId, closedNativeCustodies: suppliedMap }
  await store.update(state => { state.executions.one = suppliedExecution })
  closed.commands = [{ ...closed.commands[0]!, exitCode: 9 }]
  delete suppliedMap[closed.custodyId]
  suppliedExecution.closedNativeCustodies = {}
  assert.deepEqual(store.snapshot().executions.one!.closedNativeCustodies, { [retained.custodyId]: retained })
  await store.update(state => { state.executions.one!.phase = 'suspended' })
  assert.deepEqual((await new ParticipantStateStore(filename, 'mission-rh').load()).executions.one!.closedNativeCustodies, { [retained.custodyId]: retained })
})

test('concurrent updates serialize and do not erase active or original execution custody', async context => {
  const { filename, store } = await fixture(context)
  await Promise.all([
    store.update(state => { state.executions.one = execution('one') }),
    store.update(state => { state.executions.two = execution('two') }),
  ])
  await store.drain()
  await assert.rejects(store.update(state => { delete state.executions.one }), /cannot discard/)
  const recovered = await new ParticipantStateStore(filename, 'mission-rh').load()
  assert.deepEqual(Object.keys(recovered.executions).sort(), ['one', 'two'])
  assert.equal(recovered.executions.one!.originalOperationId, 'original-one')
})

function stoppedRecoveryReference(): ParticipantRecoveryReference {
  return { operationId: 'stopped-recovery-operation', requestDigest: hash('exact stopped recovery request'),
    evidence: { handle: 'retained-evidence', operationId: 'recovery-evidence-operation',
      payloadSha256: hash('exact original negative response and terminal result'), totalBytes: 182 } }
}

function stoppedCollection() {
  const head: ParticipantCodeModeCollection = { custodyId: 'stopped-custody', turnId: 'original-turn', callId: 'original-call',
    cellId: 'original-cell', ordinal: 3, pendingOperationId: 'rejected-original-poll', lastRetainedOperationId: 'retained-poll-2', collected: false }
  const key = hash(JSON.stringify([head.custodyId, head.turnId, head.callId, head.cellId]))
  const resolution: ParticipantCodeModeResolution = { kind: 'not_admitted_terminal_preserved', recovery: stoppedRecoveryReference(),
    originalOperationId: head.pendingOperationId!, terminalResultSha256: hash('exact canonical terminal response') }
  return { head, key, resolution }
}

test('pending stopped recovery preserves unrelated state and clears only the exact retained admission', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => {
    state.executions.one = { ...execution('one'), phase: 'suspending', nativeThreadId: 'original-thread', nativeCustodyId: 'original-custody' }
    state.executions.two = execution('two')
  })
  const before = store.snapshot()
  const files = await filesFor(filename, 'one')
  const unrelated = await filesFor(filename, 'two')
  const recovery = stoppedRecoveryReference()
  const supplied = structuredClone(recovery)
  await store.markStoppedRecoveryPending('one', supplied)
  supplied.evidence.handle = 'caller-mutation'
  const { pendingStoppedRecovery, updatedAt: _markedAt, ...marked } = store.snapshot().executions.one!
  const { updatedAt: _originalAt, ...original } = before.executions.one!
  assert.deepEqual(pendingStoppedRecovery, recovery)
  assert.deepEqual(marked, original)
  assert.equal((await filesFor(filename, 'one')).payloadPath, files.payloadPath)
  assert.equal((await filesFor(filename, 'two')).controlPath, unrelated.controlPath)
  assert.deepEqual((await store.readStoppedRecoverySnapshot()).executions.find(item => item.executionId === 'one')!.pendingStoppedRecovery, recovery)
  const published = await fs.promises.readFile(filename, 'utf8')
  const restarted = new ParticipantStateStore(filename, 'mission-rh')
  await restarted.load()
  await restarted.markStoppedRecoveryPending('one', recovery)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), published)
  const other = { ...recovery, requestDigest: hash('different admitted recovery') }
  await assert.rejects(restarted.markStoppedRecoveryPending('one', other), /admission changed/)
  await assert.rejects(restarted.clearStoppedRecoveryPending('one', other), /admission changed/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), published)
  await restarted.clearStoppedRecoveryPending('one', recovery)
  const { updatedAt: _clearedAt, ...cleared } = restarted.snapshot().executions.one!
  assert.deepEqual(cleared, original)
  assert.equal((await restarted.readStoppedRecoverySnapshot()).executions.find(item => item.executionId === 'one')!.pendingStoppedRecovery, null)
  const clearedIndex = await fs.promises.readFile(filename, 'utf8')
  const again = new ParticipantStateStore(filename, 'mission-rh')
  await again.load()
  await again.clearStoppedRecoveryPending('one', recovery)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), clearedIndex)
  assert.equal(again.snapshot().queryCursorKey, before.queryCursorKey)
  assert.equal(again.snapshot().bootstrapOperationId, before.bootstrapOperationId)
  assert.equal((await filesFor(filename, 'two')).controlPath, unrelated.controlPath)
})

test('stopped collection recovery retains the original uncollected head and survives exact restart replay', async context => {
  const { filename, store } = await fixture(context)
  const { head, key, resolution } = stoppedCollection()
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: 'original-thread', nativeCustodyId: head.custodyId,
      phase: 'suspending', nativeCodeModeCollections: { [key]: head } }
    state.executions.two = execution('two')
  })
  const before = store.snapshot()
  const originalFiles = await filesFor(filename, 'one')
  const unrelated = await filesFor(filename, 'two')
  const input = { executionId: 'one', collectionKey: key, expectedHead: structuredClone(head), resolution: structuredClone(resolution) }
  await store.reconcileStoppedCollection(input)
  input.resolution.recovery.evidence.handle = 'caller-mutated-after-return'
  input.expectedHead.ordinal = 99
  const settled = store.snapshot().executions.one!
  assert.deepEqual(settled.nativeCodeModeCollections[key], { ...head, resolution })
  assert.equal(settled.nativeCodeModeCollections[key]!.collected, false, 'terminal preservation is not an old native collection acknowledgement')
  assert.equal(isCollectionSettled(settled.nativeCodeModeCollections[key]!), true)
  assert.equal(settled.phase, 'suspending', 'the storage operation does not declare participant or Mission quiescence')
  assert.equal(settled.nativeCustodyId, head.custodyId)
  assert.deepEqual(settled.request, before.executions.one!.request)
  assert.equal((await filesFor(filename, 'one')).payloadPath, originalFiles.payloadPath)
  assert.equal((await filesFor(filename, 'two')).controlPath, unrelated.controlPath)
  const originalIndex = await fs.promises.readFile(filename, 'utf8')
  const restarted = new ParticipantStateStore(filename, 'mission-rh')
  await restarted.load()
  await restarted.reconcileStoppedCollection({ executionId: 'one', collectionKey: key, expectedHead: head, resolution })
  assert.equal(await fs.promises.readFile(filename, 'utf8'), originalIndex, 'same completed recovery is read back without another publication')
  assert.equal((await restarted.readStoppedRecoverySnapshot()).executions.find(item => item.executionId === 'one')!.pendingNativeOutputCollections, 0)
  assert.equal(restarted.snapshot().queryCursorKey, before.queryCursorKey)
  assert.equal(restarted.snapshot().bootstrapOperationId, before.bootstrapOperationId)
})

test('stopped collection recovery rejects changed originals and cannot rewrite published terminal provenance', async context => {
  const { filename, store } = await fixture(context)
  const { head, key, resolution } = stoppedCollection()
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeCustodyId: head.custodyId, nativeCodeModeCollections: { [key]: head } }
  })
  const exact = { executionId: 'one', collectionKey: key, expectedHead: head, resolution }
  const before = await fs.promises.readFile(filename, 'utf8')
  for (const changed of [
    { ...exact, executionId: 'missing-execution' },
    { ...exact, collectionKey: hash('another cell') },
    { ...exact, expectedHead: { ...head, ordinal: head.ordinal + 1 } },
    { ...exact, expectedHead: { ...head, lastRetainedOperationId: 'another retained result' } },
    { ...exact, expectedHead: { ...head, collected: true } },
    { ...exact, resolution: { ...resolution, originalOperationId: 'another poll' } },
    { ...exact, resolution: { ...resolution, terminalResultSha256: 'not-a-digest' } },
    { ...exact, resolution: { ...resolution, recovery: { ...resolution.recovery, requestDigest: 'not-a-digest' } } },
  ]) {
    await assert.rejects(store.reconcileStoppedCollection(changed))
    assert.equal(await fs.promises.readFile(filename, 'utf8'), before)
  }
  await store.reconcileStoppedCollection(exact)
  const published = await fs.promises.readFile(filename, 'utf8')
  await assert.rejects(store.reconcileStoppedCollection({ ...exact,
    resolution: { ...resolution, terminalResultSha256: hash('different terminal result') } }), /original changed/)
  for (const change of [
    (state: ReturnType<ParticipantStateStore['snapshot']>) => { delete state.executions.one!.nativeCodeModeCollections[key] },
    (state: ReturnType<ParticipantStateStore['snapshot']>) => { delete state.executions.one!.nativeCodeModeCollections[key]!.resolution },
    (state: ReturnType<ParticipantStateStore['snapshot']>) => { state.executions.one!.nativeCodeModeCollections[key]!.resolution!.recovery.evidence.handle = 'replacement' },
  ]) await assert.rejects(store.update(change), /terminal preservation originals/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), published)
})

test('runtime failure receipts keep distinct ordinal-zero shapes and cannot assert an acknowledgement', () => {
  for (const runtimeFailure of ['start_rejected', 'stream_closed', 'session_closed'] as const) {
    const rejected = runtimeFailure === 'start_rejected'
    const head: ParticipantCodeModeCollection = { custodyId: 'session', turnId: 'turn', callId: 'call',
      cellId: rejected ? null : 'g2:7', ordinal: 0, collected: false,
      pendingOperationId: rejected ? null : hash('poll'), lastRetainedOperationId: null }
    const resolution = { kind: 'interrupted_by_service_closure' as const, recovery: stoppedRecoveryReference(),
      runtimeFailure, originalYieldsSha256: hash(rejected ? '[]' : 'pending poll') }
    assert.equal(isCollectionSettled(head), false)
    assert.equal(isCollectionSettled({ ...head, resolution }), true)
    for (const invalid of [
      { ...head, ordinal: 1 }, { ...head, collected: true }, { ...head, lastRetainedOperationId: hash('retained') },
      { ...head, cellId: rejected ? '7' : null }, { ...head, cellId: 'unknown' },
      { ...head, pendingAction: 'poll' as const }, { ...head, pendingAction: 'terminate' as const },
      { ...head, pendingOperationId: rejected ? hash('poll') : null }, { ...head, pendingOperationId: 'wrong-id' },
    ]) assert.throws(() => isCollectionSettled({ ...invalid, resolution }), /Invalid interrupted native collection/)
    for (const invalid of [
      { ...resolution, interruptedMissingCell: true as const },
      { ...resolution, runtimeFailure: 'unknown' as typeof runtimeFailure },
      { ...resolution, originalYieldsSha256: 'wrong-digest' },
      { ...resolution, originalYieldsSha256: hash(rejected ? 'pending poll' : '[]') },
    ]) assert.throws(() => isCollectionSettled({ ...head, resolution: invalid }), /Invalid interrupted native collection/)
    assert.throws(() => isCollectionSettled({ ...head, resolution: {
      ...resolution, recovery: { ...resolution.recovery, requestDigest: 'bad reference' },
    } }), /Invalid participant recovery/)
  }
})

test('interruptedMissingCell resolution requires exact ordinal-0 missing-cell head and rejects drift', async context => {
  const { filename, store } = await fixture(context)
  const helperThread = 'helper-thread', helperCustody = 'helper-custody'
  const head: ParticipantCodeModeCollection = {
    custodyId: helperCustody, turnId: 'interrupted-turn', callId: 'call-10',
    cellId: 'g2:10', ordinal: 0, pendingOperationId: hash('one\0host-code-mode:k:0'),
    lastRetainedOperationId: null, collected: false,
  }
  const key = hash(JSON.stringify([head.custodyId, head.turnId, head.callId, head.cellId]))
  const resolution: ParticipantCodeModeResolution = {
    kind: 'interrupted_by_service_closure',
    recovery: stoppedRecoveryReference(),
    originalYieldsSha256: hash('missing-cell-poll-0'),
    interruptedMissingCell: true,
  }
  await store.update(state => {
    state.executions.one = {
      ...execution('one'), nativeThreadId: 'root-thread', nativeCustodyId: 'root-custody', phase: 'suspending',
      nativeHelpers: {
        [helperThread]: {
          nativeThreadId: helperThread, parentThreadId: 'root-thread', nativeCustodyId: helperCustody,
          nativeCodeModeCollections: { [key]: head }, closedNativeCustodies: {},
        },
      },
    }
  })
  const exact = { executionId: 'one', nativeThreadId: helperThread, collectionKey: key, expectedHead: head, resolution }
  const before = await fs.promises.readFile(filename, 'utf8')
  for (const invalid of [
    { ...exact, resolution: { kind: 'interrupted_by_service_closure' as const, recovery: resolution.recovery, originalYieldsSha256: resolution.originalYieldsSha256 } },
    { ...exact, resolution: { ...resolution, interruptedMissingCell: false as unknown as true } },
    { ...exact, resolution: { ...resolution, interruptedMissingCell: undefined } },
    { ...exact, resolution: { ...resolution, extra: true } as unknown as ParticipantCodeModeResolution },
    { ...exact, resolution: { ...resolution, originalYieldsSha256: 'not-a-digest' } },
    { ...exact, expectedHead: { ...head, ordinal: 1 } },
    { ...exact, expectedHead: { ...head, lastRetainedOperationId: 'poll-0' } },
    { ...exact, expectedHead: { ...head, pendingOperationId: null } },
    { ...exact, expectedHead: { ...head, pendingAction: 'poll' as const } },
    { ...exact, expectedHead: { ...head, pendingAction: 'terminate' as const } },
    { ...exact, expectedHead: { ...head, collected: true } },
    { ...exact, expectedHead: { ...head, cellId: null } },
  ]) {
    await assert.rejects(store.reconcileStoppedCollection(invalid))
    assert.equal(await fs.promises.readFile(filename, 'utf8'), before)
  }
  assert.throws(() => isCollectionSettled({ ...head, resolution: { ...resolution, interruptedMissingCell: false as unknown as true } }))
  await store.reconcileStoppedCollection(exact)
  const published = await fs.promises.readFile(filename, 'utf8')
  const restarted = new ParticipantStateStore(filename, 'mission-rh')
  await restarted.load()
  await restarted.reconcileStoppedCollection(exact)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), published)
  const settled = restarted.snapshot().executions.one!.nativeHelpers![helperThread]!.nativeCodeModeCollections[key]!
  assert.deepEqual(settled, { ...head, resolution })
  assert.equal(isCollectionSettled(settled), true)
  assert.equal((await restarted.readStoppedRecoverySnapshot()).executions[0]!.nativeHelpers[0]!.pendingNativeOutputCollections, 0)
  await assert.rejects(restarted.update(state => {
    delete state.executions.one!.nativeHelpers![helperThread]!.nativeCodeModeCollections[key]!.resolution
  }), /helper terminal preservation originals/)
  await assert.rejects(restarted.update(state => {
    const res = state.executions.one!.nativeHelpers![helperThread]!.nativeCodeModeCollections[key]!.resolution
    if (res && res.kind === 'interrupted_by_service_closure') delete res.interruptedMissingCell
  }), /Invalid interrupted native collection|helper terminal preservation originals/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), published)
})

test('external custody closure preserves command originals with separate immutable recovery provenance', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'stopped-custody', executionId: 'one', nativeThreadId: 'original-thread',
    closedAt: '2026-11-03T00:00:00.000Z', finalCommandSequence: 2,
    commands: [{ itemId: 'original-command', turnId: 'original-turn', processId: 'original-process',
      status: 'completed', exitCode: 0, descendantStatus: 'settled' }] }
  const recovery = stoppedRecoveryReference()
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: closed.nativeThreadId, nativeCustodyId: closed.custodyId, phase: 'suspending' }
  })
  const original = store.snapshot()
  const input = { executionId: 'one', nativeThreadId: closed.nativeThreadId, custodyId: closed.custodyId,
    closed: structuredClone(closed), recovery: structuredClone(recovery) }
  await store.reconcileStoppedNativeCustody(input)
  input.closed.commands[0] = { ...input.closed.commands[0]!, exitCode: 9 }
  input.recovery.evidence.handle = 'caller-mutated'
  const restarted = new ParticipantStateStore(filename, 'mission-rh')
  await restarted.load()
  const published = await fs.promises.readFile(filename, 'utf8')
  await restarted.reconcileStoppedNativeCustody({ ...input, closed, recovery })
  assert.equal(await fs.promises.readFile(filename, 'utf8'), published)
  const recovered = restarted.snapshot().executions.one!
  assert.deepEqual(recovered.closedNativeCustodies, { [closed.custodyId]: closed })
  assert.deepEqual(recovered.closedNativeCustodyRecovery, { [closed.custodyId]: { kind: 'external_containment_reconciled', recovery } })
  assert.equal(recovered.phase, original.executions.one!.phase)
  assert.equal(recovered.nativeCustodyId, closed.custodyId)
  assert.deepEqual(recovered.request, original.executions.one!.request)
  const projected = (await restarted.readStoppedRecoverySnapshot()).executions[0]!
  assert.deepEqual(projected.closedNativeCustody, closed)
  assert.deepEqual(projected.closedNativeCustodyRecovery, { kind: 'external_containment_reconciled', recovery })
  await assert.rejects(restarted.update(state => { state.executions.one!.closedNativeCustodyRecovery = {} }), /cannot discard or change cold custody recovery/)
  await assert.rejects(restarted.reconcileStoppedNativeCustody({ ...input, closed,
    recovery: { ...recovery, operationId: 'different-recovery' } }), /original changed/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), published)
})

test('split participant state retains an externally evidenced missing Session frontier across restart', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'crashed-custody', executionId: 'one', nativeThreadId: 'original-thread',
    closedAt: '2026-11-26T23:40:39Z', finalCommandSequence: null, commands: [],
    lostSession: { basis: 'physical_process_exit', evidenceSha256: hash('stopped original scope') } }
  const recovery = stoppedRecoveryReference()
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: closed.nativeThreadId, nativeCustodyId: closed.custodyId, phase: 'suspending' }
  })
  await store.reconcileStoppedNativeCustody({ executionId: 'one', nativeThreadId: closed.nativeThreadId,
    custodyId: closed.custodyId, closed, recovery })
  const restarted = new ParticipantStateStore(filename, 'mission-rh')
  const retained = (await restarted.readStoppedRecoverySnapshot()).executions[0]!
  assert.deepEqual(retained.closedNativeCustody, closed)
  assert.deepEqual(retained.closedNativeCustodyRecovery?.recovery, recovery)
  await restarted.load()
  await assert.rejects(restarted.update(state => {
    state.executions.one!.closedNativeCustodies[closed.custodyId] = { ...closed, lostSession: undefined }
  }))
})

test('external custody closure cannot substitute another session or unsettled command history', async context => {
  const { filename, store } = await fixture(context)
  const closed: ParticipantClosedNativeCustody = { custodyId: 'stopped-custody', executionId: 'one', nativeThreadId: 'original-thread',
    closedAt: '2026-11-03T00:00:00.000Z', finalCommandSequence: 1,
    commands: [{ itemId: 'original-command', turnId: 'original-turn', processId: 'original-process',
      status: 'completed', exitCode: 0, descendantStatus: 'settled' }] }
  await store.update(state => {
    state.executions.one = { ...execution('one'), nativeThreadId: closed.nativeThreadId, nativeCustodyId: closed.custodyId }
  })
  const before = await fs.promises.readFile(filename, 'utf8')
  const exact = { executionId: 'one', nativeThreadId: closed.nativeThreadId, custodyId: closed.custodyId, closed, recovery: stoppedRecoveryReference() }
  for (const changed of [
    { ...exact, nativeThreadId: 'other-thread' },
    { ...exact, custodyId: 'other-custody', closed: { ...closed, custodyId: 'other-custody' } },
    { ...exact, closed: { ...closed, commands: [{ ...closed.commands[0]!, descendantStatus: 'unestablished' as const }] } },
    { ...exact, recovery: { ...exact.recovery, evidence: { ...exact.recovery.evidence, operationId: exact.recovery.operationId } } },
  ]) {
    await assert.rejects(store.reconcileStoppedNativeCustody(changed))
    assert.equal(await fs.promises.readFile(filename, 'utf8'), before)
  }
  await store.update(state => { state.executions.one!.closedNativeCustodies = { [closed.custodyId]: closed } })
  const ordinaryClosure = await fs.promises.readFile(filename, 'utf8')
  await assert.rejects(store.reconcileStoppedNativeCustody(exact), /original changed/)
  assert.equal(store.snapshot().executions.one!.closedNativeCustodyRecovery?.[closed.custodyId], undefined,
    'an existing ordinary closure cannot acquire invented external-containment provenance')
  assert.equal(await fs.promises.readFile(filename, 'utf8'), ordinaryClosure)
})


test('stopped recovery read requires an existing v2 index and never initializes or migrates', async context => {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-stopped-state-read-'))
  context.after(async () => { await fs.promises.rm(directory, { recursive: true, force: true }) })
  const filename = path.join(directory, 'participants.json')
  const reader = new ParticipantStateStore(filename, 'mission-rh')
  await assert.rejects(reader.readStoppedRecoverySnapshot(), { code: 'ENOENT' })
  assert.deepEqual(await fs.promises.readdir(directory), [])
  const legacy = { schemaVersion: 'workstation_control.rh_participant_host_state.v1', missionId: 'mission-rh',
    queryCursorKey: 'a'.repeat(64), bootstrapOperationId: 'original-bootstrap', executions: {},
    materialCustodyFailures: [], updatedAt: '2026-10-29T00:00:00Z' }
  const text = JSON.stringify(legacy)
  await fs.promises.writeFile(filename, text, { mode: 0o600 })
  await assert.rejects(reader.readStoppedRecoverySnapshot(), /existing participant v2 index/)
  assert.equal(await fs.promises.readFile(filename, 'utf8'), text)
  assert.deepEqual(await fs.promises.readdir(directory), ['participants.json'])
  assert.throws(() => reader.snapshot(), /has not been recovered/)
})

test('stopped recovery projects actual current custody without exposing scientific inputs or claiming readiness', async context => {
  const { filename, store } = await fixture(context)
  const text = 'PRIVATE scientific objective ζ; must never appear in the projection.'
  const command: ManagedParticipantCommand = { itemId: 'command', turnId: 'original-turn', processId: 'original-process',
    status: 'completed', exitCode: 0, descendantStatus: 'settled' }
  const closed: ParticipantClosedNativeCustody = { custodyId: 'closed-one', executionId: 'one', nativeThreadId: 'native-one',
    closedAt: '2026-10-29T10:30:00.000Z', finalCommandSequence: 1, commands: [command] }
  await store.update(state => {
    state.executions.one = { ...execution('one', text), phase: 'unknown', nativeThreadId: 'native-one', nativeCustodyId: 'closed-one',
      closedNativeCustodies: { 'closed-one': closed }, observationIncarnations: ['original-observer'],
      failure: { error_class: 'JsonRpcResponseError', outcome: 'unresolved' }, lastNativeState: { state: 'parked' },
      nativeCodeModeCollections: { ['d'.repeat(64)]: { custodyId: 'closed-one', turnId: 'original-turn', callId: 'original-cell',
        cellId: 'cell', ordinal: 1, pendingOperationId: 'original-poll', lastRetainedOperationId: null, collected: false } } }
    state.executions.two = { ...execution('two'), nativeThreadId: 'native-two', nativeCustodyId: 'unproven-current' }
    state.materialCustodyFailures = [{ reason: 'retained original notice' }]
  })
  const raw = await fs.promises.readFile(filename)
  const reader = new ParticipantStateStore(filename, 'mission-rh')
  const snapshot = await reader.readStoppedRecoverySnapshot()
  assert.equal(snapshot.schema_version, 'workstation_control.rh_stopped_participant_custody.v1')
  assert.equal(snapshot.mission_id, 'mission-rh')
  assert.equal(snapshot.participant_index_sha256, createHash('sha256').update(raw).digest('hex'))
  assert.equal(snapshot.material_custody_failures_count, 1)
  assert.equal(snapshot.material_custody_failures_sha256, hash(JSON.stringify(store.snapshot().materialCustodyFailures)))
  const one = snapshot.executions.find(value => value.executionId === 'one')!
  assert.equal(one.phase, 'unknown', 'valid retained closure does not itself settle a later recovery failure')
  assert.deepEqual(one.closedNativeCustody, closed)
  assert.equal(one.pendingNativeOutputCollections, 1)
  assert.equal(one.requestMode, 'goal')
  assert.equal(one.requestObjectiveSha256, hash(text))
  assert.deepEqual(one.failure, { error_class: 'JsonRpcResponseError', outcome: 'unresolved' })
  assert.deepEqual(one.observationIncarnations, ['original-observer'])
  assert.deepEqual(one.lastNativeState, { state: 'parked' })
  assert.equal(snapshot.executions.find(value => value.executionId === 'two')!.closedNativeCustody, null)
  const projected = JSON.stringify(snapshot)
  assert.equal(projected.includes(text), false)
  for (const forbidden of ['queryCursorKey', 'developerInstructions', 'openingPortions', 'dispatchRequest', 'formalGrant']) {
    assert.equal(projected.includes('"' + forbidden + '"'), false)
  }
  assert.equal(Object.hasOwn(snapshot, 'ready'), false)
  assert.throws(() => reader.snapshot(), /has not been recovered/)
})

test('stopped recovery read does not prune candidates, fsync, publish or acquire writable state', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const files = await filesFor(filename, 'one')
  const leftover = path.join(files.directory, `control-${'f'.repeat(64)}.json`)
  await fs.promises.writeFile(leftover, 'retained unfinished candidate', { mode: 0o600 })
  const names = await fs.promises.readdir(files.directory)
  const originalIndex = await fs.promises.readFile(filename)
  const originalControl = await fs.promises.readFile(files.controlPath)
  const originalPayload = await fs.promises.readFile(files.payloadPath)
  const reader = new ParticipantStateStore(filename, 'mission-rh')
  const writes = reader as unknown as {
    confirmIndexDurability(): Promise<void>; persist(value: unknown): Promise<void>; removeControl(id: string, sha: string): Promise<void>
  }
  context.mock.method(writes, 'confirmIndexDurability', async () => { assert.fail('read-only recovery must not fsync the writer index') })
  context.mock.method(writes, 'persist', async () => { assert.fail('read-only recovery must not publish state') })
  context.mock.method(writes, 'removeControl', async () => { assert.fail('read-only recovery must not remove retained candidates') })
  const decoded = await reader.readStoppedRecoveryState()
  assert.deepEqual(decoded.state, store.snapshot(), 'internal recovery receives the exact retained state, not the public projection')
  assert.equal(decoded.participantIndexSha256, createHash('sha256').update(originalIndex).digest('hex'))
  decoded.state.executions.one!.phase = 'retired'
  assert.equal((await reader.readStoppedRecoveryState()).state.executions.one!.phase, 'dispatch_prepared')
  await reader.readStoppedRecoverySnapshot()
  assert.deepEqual(await fs.promises.readdir(files.directory), names)
  assert.deepEqual(await fs.promises.readFile(filename), originalIndex)
  assert.deepEqual(await fs.promises.readFile(files.controlPath), originalControl)
  assert.deepEqual(await fs.promises.readFile(files.payloadPath), originalPayload)
  assert.equal(await fs.promises.readFile(leftover, 'utf8'), 'retained unfinished candidate')
  assert.throws(() => reader.snapshot(), /has not been recovered/)
})

test('stopped recovery exposes only request path bindings and content digests', async context => {
  const { filename, store } = await fixture(context)
  const retained = execution('one', 'private objective')
  retained.request.instructionHierarchy = { authorityRoot: '/old-release/Instructions', targetPath: '/old-release/Instructions/role1' }
  retained.request.developerInstructions = 'private developer body'
  retained.request.initialContextText = 'private scientific inheritance'
  retained.request.environments = [{ environmentId: 'local', cwd: retained.workspaceRoot }]
  retained.request.selectedCapabilities = { localRoots: [{ kind: 'skill', id: 'fixture-skill',
    location: { type: 'environment', environmentId: 'local', path: '/old-release/skill' } }],
    mcpServers: [{ id: 'fixture-server', enabledTools: ['private-tool-selection'] }], apps: [], browser: null }
  await store.update(state => { state.executions.one = retained })
  const before = await fs.promises.readFile(filename)
  const snapshot = await new ParticipantStateStore(filename, 'mission-rh').readStoppedRecoverySnapshot()
  const metadata = snapshot.executions[0]!.requestBindingMetadata
  assert.deepEqual(metadata.instructionHierarchy, { ...retained.request.instructionHierarchy, instructionFileName: 'AGENTS.md' })
  assert.deepEqual(metadata.environments, retained.request.environments)
  assert.deepEqual(metadata.capabilityRoots, retained.request.selectedCapabilities.localRoots)
  assert.equal(metadata.developerInstructionsSha256, hash(retained.request.developerInstructions))
  assert.equal(metadata.initialContextTextSha256, hash(retained.request.initialContextText))
  const projected = JSON.stringify(snapshot)
  for (const privateText of ['private objective', 'private developer body', 'private scientific inheritance', 'private-tool-selection']) {
    assert.equal(projected.includes(privateText), false)
  }
  assert.deepEqual(await fs.promises.readFile(filename), before)
})

test('stopped recovery rejects altered or missing indexed records without manufacturing empty state', async context => {
  for (const damage of ['control', 'payload', 'missing-payload'] as const) {
    const { filename, store } = await fixture(context)
    await store.update(state => { state.executions.one = execution('one') })
    const files = await filesFor(filename, 'one')
    const originalIndex = await fs.promises.readFile(filename)
    if (damage === 'missing-payload') await fs.promises.unlink(files.payloadPath)
    else await fs.promises.appendFile(damage === 'control' ? files.controlPath : files.payloadPath, 'changed')
    const reader = new ParticipantStateStore(filename, 'mission-rh')
    await assert.rejects(reader.readStoppedRecoverySnapshot())
    assert.deepEqual(await fs.promises.readFile(filename), originalIndex)
    assert.throws(() => reader.snapshot(), /has not been recovered/)
  }
})

test('stopped recovery rejects an index that changes during decoding', async context => {
  const { filename, store } = await fixture(context)
  await store.update(state => { state.executions.one = execution('one') })
  const originalRead = fs.promises.readFile.bind(fs.promises)
  const originalWrite = fs.promises.writeFile.bind(fs.promises)
  let indexReads = 0
  const changed = JSON.parse(await originalRead(filename, 'utf8'))
  changed.updatedAt = '2026-10-30T00:00:00Z'
  context.mock.method(fs.promises, 'readFile', async (...args: Parameters<typeof fs.promises.readFile>) => {
    if (String(args[0]) === filename && ++indexReads === 2) {
      await originalWrite(filename, JSON.stringify(changed), { mode: 0o600 })
    }
    return originalRead(...args)
  })
  const reader = new ParticipantStateStore(filename, 'mission-rh')
  await assert.rejects(reader.readStoppedRecoverySnapshot(), /index changed during stopped recovery read/)
  assert.equal(indexReads, 2)
  assert.throws(() => reader.snapshot(), /has not been recovered/)
})

test('held observer retains exactly the selected controls when the live writer publishes during payload hydration', async context => {
  const {filename,store} = await fixture(context)
  await store.update(state=>{state.executions.one=execution('one');state.executions.two=execution('two')})
  const former = store.snapshot(), old = await filesFor(filename,'two')
  const reader = new ParticipantStateStore(filename,'mission-rh'), originalRead = fs.promises.readFile.bind(fs.promises)
  let published = false
  context.mock.method(fs.promises,'readFile',async (...args:Parameters<typeof fs.promises.readFile>)=>{
    if (!published && String(args[0]).includes(path.sep+'payload-')) {
      published=true
      await store.update(state=>{state.executions.two!.phase='starting'})
    }
    return originalRead(...args)
  })
  const original = await reader.readHeldRecoveryState(), later = await reader.readHeldRecoveryState()
  assert.ok(published)
  assert.deepEqual(original.state,former)
  assert.deepEqual(later.state,store.snapshot())
  assert.notEqual(original.revisions.get('two'),later.revisions.get('two'))
  assert.equal(original.revisions.get('one'),later.revisions.get('one'))
  await assert.rejects(fs.promises.lstat(old.controlPath),{code:'ENOENT'})
  const current=await filesFor(filename,'two')
  await fs.promises.unlink(current.controlPath)
  await assert.rejects(reader.readHeldRecoveryState(),/participant_live_control_original_missing/)
  assert.throws(()=>reader.snapshot(),/has not been recovered/)
})
