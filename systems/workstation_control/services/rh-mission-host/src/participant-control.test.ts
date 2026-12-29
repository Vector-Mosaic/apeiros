import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { Worker } from 'node:worker_threads'

import {
  ParticipantAdmissionDeniedError, ParticipantControl, ParticipantControlServer,
  type ParticipantCapacityObservation, type ParticipantControlEffect, type ParticipantControlOwners,
  type ParticipantControlRequest, type ParticipantControlOperationRecord,
} from './participant-control.js'
import { readControlRecord } from './participant-control-files.js'
import { ParticipantStateFiles } from './participant-state-files.js'
import { ParticipantTimings } from './participant-timing.js'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((accept) => { resolve = accept })
  return { promise, resolve }
}

async function fixture(t: test.TestContext, overrides: Partial<ParticipantControlOwners> = {}, socket = false,
  Control: typeof ParticipantControl = ParticipantControl) {
  // The staging recipe's private TMPDIR can exceed Linux sun_path by itself.
  // Socket fixtures own a short private root and remove it in their normal hook.
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'ac-'))
  const binding = { mission_id: 'rh', release_sha: 'a'.repeat(40), workspace_root: path.join(root, 'workspace') }
  const events: string[] = []
  const owners: ParticipantControlOwners = {
    async stop(pause) { events.push(`stop:${pause.operation_id}`); return { state: 'completed', result: { stopped: true } } },
    async prepareResume() { events.push('resume-check'); return { ready: true, result: { eligible: true } } },
    async prepareRecoverySource(request) { events.push(`source:${request.operation_id}`); return { state: 'completed', result: { status: 'published', operation_id: request.operation_id } } },
    async reconcileOperation() { events.push('reconcile'); return { state: 'unknown', result: { reason: 'unresolved' } } },
    async readCapacity() { return { account_binding: 'current-account-home', observation_id: 'capacity-restored', observed_at: '2026-10-29T02:00:00Z', fresh: true, availability: 'available' } },
    async readAllowance() { events.push('read-allowance'); return { status: 'observed', meters: [] } },
    now: () => new Date('2026-10-29T01:00:00Z'),
    ...overrides,
  }
  const options = { directory: path.join(root, 'control'), binding, accountBinding: 'current-account-home', owners }
  const control = new Control(options)
  const request = (operation: ParticipantControlRequest['operation'], input: Record<string, unknown>, operationId: string = operation): ParticipantControlRequest => ({
    operation_id: operationId, operation, binding, input,
  })
  const quota: ParticipantCapacityObservation = { account_binding: options.accountBinding, observation_id: 'quota-one', observed_at: '2026-10-29T01:00:00Z', fresh: true, availability: 'unavailable', reset_at: '2026-10-29T02:00:00Z' }
  t.after(async () => { await control.close(); await fs.promises.rm(root, { recursive: true, force: true }) })
  return { root, binding, options, owners, control, request, quota, events }
}

test('the private worker transfer read only accepts the original execution and cannot direct selection', async t => {
  const proof = { transfer: { operation_id: 'committed' }, idle_sample: { turn_id: 'turn' } }
  const c = await fixture(t, { readWorkerTransfer: async id => id === 'old' ? proof : null })
  const read = (v: Record<string, unknown>) => c.control.execute(c.request('worker_transfer', v))
  assert.deepEqual(await read({ execution_id: 'old' }), { binding: c.binding, ...proof })
  assert.deepEqual(await read({ execution_id: 'unknown' }), { binding: c.binding, transfer: null })
  await assert.rejects(read({ execution_id: 'old', current_execution_id: 'new' }), /fields_invalid/)
  assert.deepEqual(c.events, [])
})

test('worker transfer preserves parked order, rejects ambiguous selections and requires the requested proof', async t => {
  const transfer = { transfer: { operation_id: 'committed' }, idle_sample: { turn_id: 'turn' } }
  const extra = { helper_recovery: { locator: { version: 1, nativeItemId: 'item' }, text_sha256: 'a'.repeat(64) } }
  const calls: unknown[] = []
  const c = await fixture(t, { readWorkerTransfer: async (id, parked) => {
    calls.push(parked)
    return id === 'old' ? { ...transfer, ...extra } : transfer
  } })
  const read = (input: Record<string, unknown>) => c.control.execute(c.request('worker_transfer', input))
  const first = { thread_id: 'z', turn_id: 'turn-z', custody_id: 'z1' }
  const last = { thread_id: 'a', turn_id: 'turn-a', custody_id: 'a1' }
  const waits = { root_custody_id: 'parent', turns: [first, last] }
  assert.deepEqual(await read({ execution_id: 'old' }), { binding: c.binding, ...transfer })
  assert.deepEqual(await read({ execution_id: 'old', parked_waits: waits }), { binding: c.binding, ...transfer, ...extra })
  assert.deepEqual(calls[1], { rootCustodyId: 'parent', turns: [
    { threadId: 'z', turnId: 'turn-z', custodyId: 'z1' }, { threadId: 'a', turnId: 'turn-a', custodyId: 'a1' }] })
  assert.deepEqual(await read({ execution_id: 'no-proof', parked_waits: waits }), { binding: c.binding, transfer: null })
  for (const bad of [null, {}, { ...waits, root_custody_id: ' ' }, { ...waits, delivery_id: 'override' },
    ...[[], {}, [null], [first, first], [{ ...first, agent_path: 'override' }], [{ ...first, turn_id: '' }],
      [{ ...first, custody_id: 'parent' }], [{ ...first, thread_id: ' z' }], [first, { ...last, thread_id: 'z' }],
      [first, { ...last, custody_id: 'z1' }], [first, { ...last, turn_id: 'turn-z' }]].map(turns => ({ ...waits, turns }))]) {
    await assert.rejects(read({ execution_id: 'old', parked_waits: bad }), /participant_control_/)
  }
  assert.equal(calls.length, 3)
  assert.deepEqual(c.events, [])
})

test('a bound allowance read preserves quota and operator pauses without reconciliation or recorded operations', async t => {
  const context = await fixture(t)
  await context.control.execute(context.request('pause', { reason: 'operator', detail: 'retain this hold' }, 'explicit'))
  await context.control.recordQuotaSuspension({ operation_id: 'quota', detail: 'retained quota hold', evidence: context.quota })
  await context.control.close() // Settle the previously admitted stop before measuring the observer read.
  const before = await context.control.snapshot()
  const files = await fs.promises.readdir(context.options.directory)
  const actions = [...context.events]
  const request = context.request('allowance', {})
  await assert.rejects(context.control.execute({ ...request, binding: { ...context.binding, mission_id: 'other' } }), /binding_mismatch/)
  await assert.rejects(context.control.execute({ ...request, input: { account_id: 'caller-selection' } }), /fields_invalid/)
  assert.deepEqual(await context.control.execute(request), { binding: context.binding, allowance: { status: 'observed', meters: [] } })
  assert.deepEqual(await context.control.snapshot(), before)
  assert.deepEqual(await fs.promises.readdir(context.options.directory), files)
  assert.deepEqual(context.events, [...actions, 'read-allowance'])
})

test('a requested pause is durable and closes new admission before stopping starts', async (t) => {
  const stopEntered = deferred<void>()
  const finishStop = deferred<ParticipantControlEffect>()
  const context = await fixture(t, {
    async stop() { stopEntered.resolve(); return finishStop.promise },
  })
  const action = context.control.execute(context.request('pause', { reason: 'maintenance', detail: 'selected software maintenance' }, 'maintenance-one'))
  await stopEntered.promise
  const recovered = new ParticipantControl(context.options)
  assert.equal((await recovered.snapshot()).pauses[0].operation_id, 'maintenance-one')
  await assert.rejects(context.control.admit(async () => 'new launch'), /participant_execution_paused/)
  finishStop.resolve({ state: 'completed', result: { stopped: true } })
  assert.equal((await action).state, 'completed')
  assert.equal((await context.control.snapshot()).pauses.length, 1)
})

test('an already admitted dispatch belongs to the stop; a later dispatch cannot pass it', async (t) => {
  const entered = deferred<void>()
  const admitted = deferred<void>()
  const context = await fixture(t)
  const first = context.control.admit(async () => { entered.resolve(); await admitted.promise; return 'original-launch' })
  await entered.promise
  const pause = context.control.execute(context.request('pause', { reason: 'operator', detail: 'pause until explicitly released' }, 'pause-one'))
  admitted.resolve()
  assert.equal(await first, 'original-launch')
  await pause
  await assert.rejects(context.control.admit(async () => 'late-launch'), /participant_execution_paused/)
  assert.deepEqual(context.events, ['stop:pause-one'])
})

test('settlement shares admitted Core ordering and remains possible after a pause without reopening admission', async (t) => {
  const entered = deferred<void>(), finish = deferred<void>()
  const context = await fixture(t)
  const order: string[] = []
  const admitted = context.control.admit(async () => {
    order.push('write-enter'); entered.resolve(); await finish.promise; order.push('write-complete')
  })
  await entered.promise
  const pause = context.control.execute(context.request('pause', { reason: 'maintenance', detail: 'retain current work' }, 'settlement-pause'))
  const first = context.control.settle(async () => { order.push('settle-first'); await new Promise(resolve => setImmediate(resolve)); order.push('settle-first-complete') })
  const second = context.control.settle(async () => { order.push('settle-second') })
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(order, ['write-enter'])
  finish.resolve()
  await Promise.all([admitted, pause, first, second])
  assert.deepEqual(order, ['write-enter', 'write-complete', 'settle-first', 'settle-first-complete', 'settle-second'])
  assert.equal(await context.control.settle(async () => 'retained-result-recorded'), 'retained-result-recorded')
  await assert.rejects(context.control.admit(async () => 'new research'), /participant_execution_paused/)
  assert.deepEqual((await context.control.snapshot()).pauses.map(item => item.operation_id), ['settlement-pause'])
})

test('writer timing ends at the actual dequeue and restriction check before the next owner starts', async t => {
  const { control } = await fixture(t)
  const entered = deferred<void>(), release = deferred<void>()
  let clock = 0
  const timings = new ParticipantTimings(() => clock)
  const first = control.admit(async () => { entered.resolve(); await release.promise })
  await entered.promise
  const second = control.admit(async () => {
    const cut = timings.snapshot()
    assert.deepEqual(cut.writer_queue, { calls: 1, failed_calls: 0, wall_inclusive_seconds: 2.5 })
    assert.deepEqual(cut.writer_admission, { calls: 1, failed_calls: 0, wall_inclusive_seconds: 0 })
    clock += 3000
    return 'recorded'
  }, 'scientific_material', timings)
  const settlement = new ParticipantTimings(() => clock)
  const third = control.settle(async () => {
    assert.deepEqual(settlement.snapshot(), { writer_queue: { calls: 1, failed_calls: 0, wall_inclusive_seconds: 5.5 } })
    return 'settled'
  }, 'scientific_material', settlement)
  const empty = timings.snapshot()
  clock += 2500
  release.resolve()
  await first
  assert.deepEqual(empty, {})
  assert.equal(await second, 'recorded')
  assert.equal(await third, 'settled')
  assert.equal(timings.snapshot().writer_admission?.wall_inclusive_seconds, 0)
  const broken = new ParticipantTimings(() => { throw new Error('unavailable clock') })
  assert.equal(await control.admit(async () => 'admitted', 'ordered', broken), 'admitted')
  assert.deepEqual(broken.snapshot(), {})
})

test('a terminated pack leaves the queue immediately but an admitted commit retains the writer through terminal', async t => {
  const { control } = await fixture(t)
  const entered = deferred<void>(), release = deferred<void>()
  const running = new AbortController(), waiting = new AbortController()
  const first = control.admit(async () => {
    entered.resolve()
    await release.promise
    return 'settled'
  }, 'scientific_material', undefined, running.signal)
  await entered.promise
  const timings = new ParticipantTimings()
  const next = control.admit(async () => assert.fail('dead pack reached publication'), 'scientific_material',
    timings, waiting.signal)
  assert.equal(control.writerActivity().waiting, 1)
  assert.notEqual(control.writerActivity().running_ms, null)
  const withdrawn = assert.rejects(next, /child terminated/)
  waiting.abort(new Error('child terminated'))
  await withdrawn
  assert.equal(control.writerActivity().waiting, 0)
  assert.equal(control.writerActivity().refused_while_waiting, 1)
  await assert.rejects(control.admit(async () => assert.fail('pre-cancelled owner ran'),
    'scientific_material', undefined, waiting.signal), /child terminated/)
  running.abort()
  let overtook = false
  const last = control.admit(async () => { overtook = true })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(overtook, false)
  release.resolve()
  assert.equal(await first, 'settled')
  await last
  assert.equal(overtook, true)
  assert.equal(timings.snapshot().writer_queue?.calls, 1)
  assert.equal(timings.snapshot().writer_queue?.failed_calls, 1)
  assert.equal(timings.snapshot().writer_admission, undefined)
})

test('calculation visits split writer wait from each other and from service and plan checks', async t => {
  const { control } = await fixture(t)
  let clock = 0
  const timings = new ParticipantTimings(() => clock)
  for (const [queue, wait] of [['calculation_hold_queue', 2500], ['calculation_publication_queue', 750]] as const) {
    const entered = deferred<void>(), release = deferred<void>()
    const filing = control.admit(async () => { entered.resolve(); await release.promise }, 'scientific_material')
    await entered.promise
    const visit = control.admit(async () => { clock += 4000 }, 'ordered', timings.calculationWriter(queue))
    clock += wait
    release.resolve()
    await Promise.all([filing, visit])
    clock += 12000
  }
  const cut = timings.snapshot()
  assert.deepEqual(cut.calculation_hold_queue, { calls: 1, failed_calls: 0, wall_inclusive_seconds: 2.5 })
  assert.deepEqual(cut.calculation_publication_queue, { calls: 1, failed_calls: 0, wall_inclusive_seconds: 0.75 })
  assert.deepEqual(cut.writer_queue, { calls: 2, failed_calls: 0, wall_inclusive_seconds: 3.25 })
  assert.deepEqual(cut.writer_admission, { calls: 2, failed_calls: 0, wall_inclusive_seconds: 0 })
})

test('pause persists and refuses waiting admissions before the active writer completes', async t => {
  const entered = deferred<void>(), finish = deferred<void>(), fenced = deferred<void>()
  const signals: string[] = []
  const context = await fixture(t, {
    restrictionsChanged: state => { if (state.pauses.length) fenced.resolve() },
    closeNativeAdmission: id => { signals.push(id) },
  })
  const first = context.control.admit(async () => { entered.resolve(); await finish.promise; return 'complete' }, 'scientific_material')
  await entered.promise
  assert.equal(await context.control.admitTurn(async () => true), true, 'an existing scientific save cannot serialize a new model turn')
  const timings = new ParticipantTimings()
  const waiting = context.control.admit(async () => assert.fail('queued work reached the owner'), 'scientific_material', timings)
  const refused = assert.rejects(waiting, { code: 'participant_execution_paused', plannedPauseId: 'pause-now' })
  const registration = new ParticipantTimings()
  const publication = assert.rejects(context.control.admit(async () => assert.fail('registration published'), 'ordered',
    registration.calculationWriter('calculation_publication_queue')), { code: 'participant_execution_paused', plannedPauseId: 'pause-now' })
  const cut = assert.rejects(context.control.acquireRecoverySource(async () => assert.fail('queued cut started')), /recovery_source_paused/)
  const pause = context.control.execute(context.request('pause', { reason: 'operator', detail: 'stop the family' }, 'pause-now'))
  try {
    await fenced.promise
    assert.equal(await context.control.admitTurn(async () => assert.fail('paused turn reached native admission')), false)
    await Promise.all([refused, cut, publication])
    assert.deepEqual(signals, ['pause-now'], 'loaded families fenced without waiting for the admitted writer')
    const stopped = registration.snapshot()
    assert.equal(stopped.calculation_publication_queue?.failed_calls, 1)
    assert.deepEqual(stopped.writer_queue, stopped.calculation_publication_queue)
    assert.equal(stopped.writer_admission, undefined)
    assert.equal(timings.snapshot().writer_queue?.failed_calls, 1)
    assert.equal(timings.snapshot().writer_admission, undefined)
    assert.equal(context.control.activationBlocked(), true)
    const reopened = new ParticipantControl(context.options)
    assert.deepEqual((await reopened.snapshot()).pauses.map(p => p.operation_id), ['pause-now'])
    assert.deepEqual(context.events, [])
  } finally { finish.resolve() }
  assert.equal(await first, 'complete')
  assert.equal((await pause).state, 'completed')
  await context.control.execute(context.request('resume', { pause_operation_ids: ['pause-now'] }))
  assert.equal(context.control.activationBlocked(), false)
  assert.equal(await context.control.admit(async () => 'new call'), 'new call')
})

test('an exact held materialization passes only trailing ordinary material on the single writer', async t => {
  const entered = deferred<void>(), finish = deferred<void>(), events: string[] = []
  const { control } = await fixture(t)
  const first = control.admit(async () => { entered.resolve(); await finish.promise; events.push('active') }, 'scientific_material')
  await entered.promise
  const record = (name: string) => async () => { events.push(name) }
  const queued = [
    control.admit(record('before withdrawal'), 'scientific_material'),
    control.admit(record('withdrawal')),
    control.admit(record('before cut'), 'scientific_material'),
    control.acquireRecoverySource(record('cut')),
    control.admit(record('evidence'), 'scientific_material'),
    control.settle(record('capture'), 'scientific_material'),
    control.settle(record('bind 1'), 'materialization'),
    control.admit(record('candidate'), 'scientific_material'),
    control.settle(record('bind 2'), 'materialization'),
    control.settle(record('other settlement')),
  ]
  assert.deepEqual(events, [])
  finish.resolve()
  await Promise.all([first, ...queued])
  assert.deepEqual(events, ['active', 'before withdrawal', 'withdrawal', 'before cut', 'cut',
    'bind 1', 'bind 2', 'evidence', 'capture', 'candidate', 'other settlement'])
})

test('uncertain pause publication keeps admission held until its original restriction is recovered', async t => {
  const signals: string[] = []
  const context = await fixture(t, {
    async reconcileOperation() { return { state: 'not_started', result: {} } },
    closeNativeAdmission: id => { signals.push(id); throw new Error('a native gate needs reconciliation') },
  })
  const pause = context.request('pause', { reason: 'maintenance', detail: 'preserve active work' }, 'crossing-publication')
  const rename = fs.promises.rename.bind(fs.promises)
  const fault = t.mock.method(fs.promises, 'rename', async (from: fs.PathLike, to: fs.PathLike) => {
    await rename(from, to)
    if (String(to) === path.join(context.options.directory, 'state.json')) throw new Error('uncertain after rename')
  })
  await assert.rejects(context.control.execute(pause), /uncertain after rename/)
  assert.equal(context.control.activationBlocked(), true)
  assert.deepEqual(context.events, [])
  fault.mock.restore()
  const recovered = await context.control.pendingOperations()
  assert.equal(recovered[0]!.request.operation_id, pause.operation_id)
  await assert.rejects(context.control.execute({ ...pause, input: { reason: 'operator', detail: 'different original' } }), /operation_reused/)
  await assert.rejects(context.control.admit(async () => assert.fail('uncertain pause admitted work')), /execution_paused/)
  assert.equal((await context.control.execute(pause)).state, 'completed')
  assert.deepEqual(context.events, ['stop:crossing-publication'])
  assert.deepEqual(signals, ['crossing-publication'])
  assert.equal((await context.control.execute(pause)).state, 'completed')
  assert.deepEqual(signals, ['crossing-publication'], 'the same completed pause does not park later work')
  await context.control.execute(context.request('resume', { pause_operation_ids: [pause.operation_id] }))
  assert.equal(context.control.activationBlocked(), false)
})

test('fresh same-account capacity recovery preserves independent maintenance and user pauses', async (t) => {
  const context = await fixture(t)
  await context.control.recordQuotaSuspension({ operation_id: 'quota-stop', detail: 'native quota denial', evidence: context.quota })
  assert.equal(context.control.quotaOnlyBlocked(), true)
  await assert.rejects(context.control.admit(async () => assert.fail('quota admitted work')),
    (error: unknown) => error instanceof ParticipantAdmissionDeniedError && error.quotaOnly)
  await context.control.execute(context.request('pause', { reason: 'maintenance', detail: 'maintenance while capacity is unavailable' }, 'maintenance'))
  assert.equal(context.control.quotaOnlyBlocked(), false)
  await assert.rejects(context.control.admit(async () => assert.fail('mixed hold admitted work')),
    (error: unknown) => error instanceof ParticipantAdmissionDeniedError && !error.quotaOnly)
  await context.control.execute(context.request('pause', { reason: 'operator', detail: 'Operator explicitly paused' }, 'user-pause'))
  const recovery = await context.control.checkCapacity()
  assert.deepEqual(recovery.cleared_pause_operation_ids, ['quota-stop'])
  assert.deepEqual((await context.control.snapshot()).pauses.map((pause) => pause.operation_id), ['maintenance', 'user-pause'])
  await assert.rejects(context.control.admit(async () => null), /participant_execution_paused/)
  await context.control.execute(context.request('resume', { pause_operation_ids: ['maintenance'] }, 'resume-maintenance'))
  assert.deepEqual((await context.control.snapshot()).pauses.map((pause) => pause.operation_id), ['user-pause'])
  await context.control.execute(context.request('resume', { pause_operation_ids: ['user-pause'] }, 'resume-user'))
  assert.equal(await context.control.admit(async () => 'eligible-existing-work'), 'eligible-existing-work')
  assert.equal(context.control.quotaOnlyBlocked(), false)
})


test('a different provider account cannot lift a quota hold', async t => {
  const context = await fixture(t)
  const { owners, control } = context
  await control.recordQuotaSuspension({ operation_id: 'denied', detail: 'quota',
    evidence: { ...context.quota, native_account_id: 'original' } })
  const capacity = await owners.readCapacity()
  owners.readCapacity = async () => ({ ...capacity, native_account_id: 'different' })
  await assert.rejects(control.checkCapacity(), /native_account_changed/)
  assert.deepEqual((await control.snapshot()).pauses.map(p => p.operation_id), ['denied'])
})

function canonicalJson(value: unknown): string {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return JSON.stringify(value)
  if (typeof value === 'number' && Number.isFinite(value)) return JSON.stringify(value)
  if (Array.isArray(value)) return '[' + value.map(canonicalJson).join(',') + ']'
  return '{' + Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b))
    .map(([key, entry]) => JSON.stringify(key) + ':' + canonicalJson(entry)).join(',') + '}'
}

function canonicalDigest(value: unknown): string {
  return createHash('sha256').update(canonicalJson(value)).digest('hex')
}

async function seedLegacyPendingQuotaPauses(
  directory: string,
  binding: { mission_id: string; release_sha: string; workspace_root: string },
  quotaBase: ParticipantCapacityObservation,
  entries: Array<{ operation_id: string; detail: string; native_account_id: string | null; observation_id?: string }>,
) {
  const statePath = path.join(directory, 'state.json')
  const state = JSON.parse(await fs.promises.readFile(statePath, 'utf8')) as {
    schema_version: 1; mission_id: string; workspace_root: string; revision: number; pauses: Array<Record<string, unknown>>
  }
  const now = '2026-10-29T01:00:00.000Z'
  for (const entry of entries) {
    const evidence: ParticipantCapacityObservation = {
      ...quotaBase,
      observation_id: entry.observation_id ?? entry.operation_id,
      native_account_id: entry.native_account_id,
    }
    const request: ParticipantControlRequest = {
      operation_id: entry.operation_id, operation: 'pause', binding: structuredClone(binding),
      input: { reason: 'quota', detail: entry.detail, evidence },
    }
    const requestDigest = canonicalDigest(request)
    state.pauses.push({
      operation_id: entry.operation_id, reason: 'quota', detail: entry.detail, requested_at: now,
      account_binding: evidence.account_binding, observation_id: evidence.observation_id,
      observed_at: evidence.observed_at, reset_at: evidence.reset_at ?? null,
      native_account_id: evidence.native_account_id ?? null, original_request: request,
    })
    const opRecord: ParticipantControlOperationRecord = {
      schema_version: 1, request, request_digest: requestDigest, state: 'pending',
      result: { status: 'pending', reason: 'command_output_outstanding' }, created_at: now, updated_at: now,
    }
    await fs.promises.writeFile(
      path.join(directory, `operation.${canonicalDigest(entry.operation_id)}.json`),
      canonicalJson(opRecord) + '\n',
      { mode: 0o600 },
    )
  }
  state.revision += 1
  await fs.promises.writeFile(statePath, canonicalJson(state) + '\n', { mode: 0o600 })
}

async function pendingQuotaReset(t: test.TestContext, nativeAccounts: string[]) {
  const context = await fixture(t, {
    async stop(pause) {
      return pause.reason === 'quota'
        ? { state: 'pending', result: { status: 'pending', reason: 'command_output_outstanding' } }
        : { state: 'completed', result: { status: 'stopped' } }
    },
  })
  await context.control.execute(context.request('pause', { reason: 'operator', detail: 'independent hold' }, 'operator-hold'))
  await context.control.close()
  // Seed legacy pre-coalescing multi-pause state on disk to verify upgrade settlement via settleQuotaStops.
  await seedLegacyPendingQuotaPauses(
    context.options.directory,
    context.binding,
    context.quota,
    nativeAccounts.map((native, i) => ({
      operation_id: `quota-${i}`, detail: `native denial ${i}`,
      observation_id: `denial-${i}`, native_account_id: native,
    })),
  )
  const seeded = new ParticipantControl(context.options)
  const originals = await seeded.pendingOperations()
  await seeded.close()
  assert.equal(originals.length, nativeAccounts.length)
  const binding = { ...context.binding, release_sha: 'b'.repeat(40) }
  const options = { ...context.options, binding }
  const recovered = new ParticipantControl(options)
  t.after(() => recovered.close())
  const observation: ParticipantCapacityObservation = { ...context.quota, availability: 'available', observation_id: 'capacity-now',
    observed_at: '2026-10-29T02:00:00Z', native_account_id: 'account-native' }
  context.owners.readCapacity = async () => observation
  const readOriginal = async (control: ParticipantControl, id: string) => {
    const readback = await control.execute({ ...context.request('operation', { operation_id: id }), binding })
    assert.equal(readback.status, 'found')
    return readback.operation as ParticipantControlOperationRecord
  }
  // This is the runtime's per-original readiness contract: look up the original
  // through the current binding and require completion before releasing its pause.
  context.owners.prepareResume = async (_request, pauses) => {
    for (const pause of pauses) {
      if ((await readOriginal(recovered, pause.operation_id)).state !== 'completed') return { ready: false, result: {} }
    }
    return { ready: true, result: {} }
  }
  return { context, options, recovered, observation, originals, readOriginal }
}

test('capacity return shares one stopped-owner result across thirty originals after an upgrade', async t => {
  const { context, options, recovered, observation, originals, readOriginal } = await pendingQuotaReset(t, Array(30).fill('account-native'))
  const oldReceipts = new Map(originals.map(record => [record.request.operation_id, record]))
  const stops: string[] = []
  const participants = { original_native_command: 'command-held-by-leader', status: 'stopped' }
  const recovery = { operations: [], status: 'ready' }
  const ownerDigest = createHash('sha256').update(JSON.stringify({ participants, recovery, status: 'stopped' })).digest('hex')
  const stopEntered = deferred<void>()
  const finishStop = deferred<void>()
  context.owners.stop = async pause => {
    if (pause.operation_id === 'later-denial') return { state: 'pending', result: { status: 'pending' } }
    stops.push(pause.operation_id)
    if (stops.length === 1) {
      await recovered.recordQuotaSuspension({
        operation_id: 'later-denial', detail: 'fresh denial during stopping', evidence: { ...context.quota,
          observed_at: '2026-10-29T03:00:00Z', observation_id: 'denial-later', native_account_id: observation.native_account_id },
      })
      stopEntered.resolve()
      await finishStop.promise
    }
    return { state: 'completed', result: { status: 'stopped', participants, recovery } }
  }
  // The runtime normally re-enters its stop owner when individually reading
  // an unsettled pause. Count that cost too if the shared result was not used.
  context.owners.reconcileOperation = async record => {
    const pause = (await recovered.snapshot()).pauses.find(p => p.operation_id === record.request.operation_id)
    assert.ok(pause)
    return context.owners.stop(pause)
  }
  const checks = Promise.all([recovered.checkCapacity(), recovered.checkCapacity()])
  await stopEntered.promise
  let closed = false
  const close = recovered.close().then(() => { closed = true })
  try {
    await new Promise<void>(resolve => setImmediate(resolve))
    assert.equal(closed, false)
  } finally { finishStop.resolve() }
  const [result, concurrent] = await checks
  assert.deepEqual(concurrent, result)
  assert.deepEqual(new Set(result.cleared_pause_operation_ids), new Set(oldReceipts.keys()))
  assert.equal(stops.length, 1)
  await close
  const reopened = new ParticipantControl(options)
  t.after(() => reopened.close())
  for (const [id, original] of oldReceipts) {
    const current = await readOriginal(reopened, id)
    assert.deepEqual(current.request, original.request)
    assert.equal(current.request_digest, original.request_digest)
    assert.deepEqual(current.original_result, original.result)
    assert.equal(current.state, 'completed')
    const shared = current.result?.shared_quota_stop as Record<string, unknown>
    assert.equal(shared.leader_operation_id, stops[0])
    assert.equal(shared.original_request_digest, original.request_digest)
    assert.equal(shared.performing_release_sha, options.binding.release_sha)
    assert.equal(shared.capacity_observation_id, observation.observation_id)
    assert.equal(shared.owner_result_sha256, ownerDigest)
    if (id === stops[0]) {
      assert.deepEqual(current.result?.participants, participants)
      assert.deepEqual(current.result?.recovery, recovery)
    } else {
      assert.equal(current.result?.participants, undefined)
    }
  }
  assert.deepEqual((await reopened.pendingOperations()).map(record => record.request.operation_id), ['later-denial'])
  assert.deepEqual((await reopened.snapshot()).pauses.map(pause => pause.operation_id), ['operator-hold', 'later-denial'])
  assert.deepEqual((await reopened.checkCapacity()).cleared_pause_operation_ids, [])
  await assert.rejects(reopened.admit(async () => 'cannot resume'), /participant_execution_paused/)
  assert.equal(stops.length, 1)
})

test('a shared quota stop needs positive participant closure and recovery for the same native account', async t => {
  const { context, options, recovered, observation, originals } = await pendingQuotaReset(t, ['account-native', 'account-native'])
  let calls = 0
  let outcome: ParticipantControlEffect = { state: 'unknown', result: { reason: 'stop unavailable' } }
  let throwOnStop = true
  context.owners.stop = async () => {
    calls++
    if (throwOnStop) throw new Error('native stop interrupted')
    return outcome
  }
  context.owners.readCapacity = async () => ({ ...observation, native_account_id: 'different-account' })
  await assert.rejects(recovered.checkCapacity(), /native_account_changed/)
  assert.equal(calls, 0)
  context.owners.readCapacity = async () => observation
  const interrupted = await recovered.checkCapacity()
  assert.equal(interrupted.state, 'pending')
  assert.equal(interrupted.reason, 'quota_stop_unresolved')
  assert.deepEqual(interrupted.cleared_pause_operation_ids, [])
  throwOnStop = false
  for (const effect of [
    outcome,
    { state: 'completed', result: { status: 'stopped', owner_closed: true } },
    { state: 'pending', result: { status: 'pending', participants: { status: 'pending', reason: 'native_output_outstanding' }, recovery: { status: 'ready' } } },
    { state: 'pending', result: { status: 'pending', participants: { status: 'stopped' }, recovery: { status: 'pending' } } },
  ] satisfies ParticipantControlEffect[]) {
    outcome = effect
    const before: number = calls
    assert.deepEqual((await recovered.checkCapacity()).cleared_pause_operation_ids, [])
    assert.equal(calls, before + 1)
    const pending = await recovered.pendingOperations()
    assert.deepEqual(new Set(pending.map(record => record.request_digest)), new Set(originals.map(record => record.request_digest)))
    assert.ok(pending.every(record => record.state !== 'completed'))
  }
  const reopened = new ParticipantControl(options)
  t.after(() => reopened.close())
  assert.deepEqual((await reopened.snapshot()).pauses.map(pause => pause.operation_id), ['operator-hold', 'quota-0', 'quota-1'])
  await assert.rejects(reopened.admit(async () => 'cannot resume'), /participant_execution_paused/)
  await reopened.recordQuotaSuspension({ operation_id: 'other-native', detail: 'another native account in this home',
    evidence: { ...context.quota, observation_id: 'foreign', native_account_id: 'other-native' } })
  await reopened.close()
  const before = calls
  await assert.rejects(reopened.checkCapacity(), /native_account_changed/)
  assert.equal(calls, before)
  assert.equal((await reopened.pendingOperations()).length, 3)
})

test('restored capacity does not override an unresolved stop or stale account evidence', async (t) => {
  const context = await fixture(t, { async prepareResume() { return { ready: false, result: { reason: 'original_cancellation_unresolved' } } } })
  await context.control.recordQuotaSuspension({ operation_id: 'quota-stop', detail: 'native denial', evidence: context.quota })
  assert.deepEqual((await context.control.checkCapacity()).cleared_pause_operation_ids, [])
  context.owners.prepareResume = async () => ({ ready: true, result: {} })
  context.owners.readCapacity = async () => ({ ...context.quota, availability: 'available', fresh: false })
  assert.deepEqual((await context.control.checkCapacity()).cleared_pause_operation_ids, [])
  context.owners.readCapacity = async () => ({ ...context.quota, availability: 'available', observation_id: 'later-id-with-old-time' })
  assert.deepEqual((await context.control.checkCapacity()).cleared_pause_operation_ids, [])
  context.owners.readCapacity = async () => ({ ...context.quota, availability: 'available', account_binding: 'a-different-home' })
  await assert.rejects(context.control.checkCapacity(), /participant_control_account_changed/)
  assert.equal((await context.control.snapshot()).pauses.length, 1)
})

test('a new quota denial arriving during the capacity check remains effective', async (t) => {
  const checking = deferred<void>()
  const completeCheck = deferred<ParticipantCapacityObservation>()
  const context = await fixture(t, { async readCapacity() { checking.resolve(); return completeCheck.promise } })
  await context.control.recordQuotaSuspension({ operation_id: 'quota-old', detail: 'old denial', evidence: context.quota })
  const check = context.control.checkCapacity()
  await checking.promise
  await context.control.recordQuotaSuspension({ operation_id: 'quota-new', detail: 'new denial', evidence: { ...context.quota, observation_id: 'new-denial', observed_at: '2026-10-29T03:00:00Z' } })
  completeCheck.resolve({ ...context.quota, availability: 'available', observation_id: 'earlier-availability', observed_at: '2026-10-29T02:00:00Z' })
  assert.deepEqual((await check).cleared_pause_operation_ids, ['quota-old'])
  assert.deepEqual((await context.control.snapshot()).pauses.map((pause) => pause.operation_id), ['quota-new'])
})

test('closing admission during an explicit resume readiness check retains the original pause', async (t) => {
  let admissionOpen = true
  const checking = deferred<void>()
  const finish = deferred<{ ready: boolean; result: Record<string, unknown> }>()
  const context = await fixture(t, {
    canReleaseAdmission: () => admissionOpen,
    async prepareResume() { checking.resolve(); return finish.promise },
  })
  await context.control.execute(context.request('pause', { reason: 'operator', detail: 'explicit pause' }, 'pause-to-keep'))
  const resume = context.control.execute(context.request('resume', { pause_operation_ids: ['pause-to-keep'] }, 'crossing-resume'))
  await checking.promise
  admissionOpen = false
  finish.resolve({ ready: true, result: { participants: 'ready' } })
  const outcome = await resume
  assert.equal(outcome.state, 'pending')
  assert.equal((outcome.result as Record<string, unknown>).reason, 'participant_control_admission_closed')
  assert.deepEqual((await context.control.snapshot()).pauses.map(pause => pause.operation_id), ['pause-to-keep'])
  const restarted = new ParticipantControl(context.options)
  assert.deepEqual((await restarted.snapshot()).pauses.map(pause => pause.operation_id), ['pause-to-keep'])
  await assert.rejects(context.control.admit(async () => 'new work'), /participant_control_admission_closed/)
})

test('a lifecycle closure stops queued dispatch admission even without an operational pause', async (t) => {
  let admissionOpen = true
  const entered = deferred<void>()
  const finish = deferred<void>()
  const context = await fixture(t, { canReleaseAdmission: () => admissionOpen })
  const original = context.control.admit(async () => { entered.resolve(); await finish.promise; return 'already-admitted' })
  await entered.promise
  let lateExecuted = false
  const late = context.control.admit(async () => { lateExecuted = true; return 'late' })
  const rejected = assert.rejects(late, /participant_control_admission_closed/)
  admissionOpen = false
  finish.resolve()
  assert.equal(await original, 'already-admitted')
  await rejected
  assert.equal(lateExecuted, false)
  assert.deepEqual((await context.control.snapshot()).pauses, [])
})

test('closing admission during quota resume readiness preserves the same-account pause', async (t) => {
  let admissionOpen = true
  const checking = deferred<void>()
  const finish = deferred<{ ready: boolean; result: Record<string, unknown> }>()
  const context = await fixture(t, {
    canReleaseAdmission: () => admissionOpen,
    async prepareResume() { checking.resolve(); return finish.promise },
  })
  await context.control.recordQuotaSuspension({ operation_id: 'quota-to-keep', detail: 'native denial', evidence: context.quota })
  await context.control.close()
  const capacity = context.control.checkCapacity()
  await checking.promise
  admissionOpen = false
  finish.resolve({ ready: true, result: { participants: 'ready' } })
  const outcome = await capacity
  assert.equal(outcome.state, 'pending')
  assert.equal(outcome.reason, 'participant_control_admission_closed')
  assert.deepEqual(outcome.cleared_pause_operation_ids, [])
  assert.deepEqual((await context.control.snapshot()).pauses.map(pause => pause.operation_id), ['quota-to-keep'])
})

test('a closed lifecycle blocks new source and resume work while preserving stops and original reconciliation', async (t) => {
  let admissionOpen = true
  const context = await fixture(t, {
    canReleaseAdmission: () => admissionOpen,
    async prepareRecoverySource(request) { context.events.push(`source:${request.operation_id}`); return { state: 'unknown', result: { status: 'outcome_unresolved' } } },
    async reconcileOperation(original) {
      context.events.push(`reconcile:${original.request.operation_id}`)
      return { state: 'completed', result: { status: 'published', operation_id: original.request.operation_id } }
    },
  })
  await context.control.execute(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'original-source'))
  admissionOpen = false
  await context.control.execute(context.request('pause', { reason: 'maintenance', detail: 'finish closing' }, 'closed-pause'))
  const resume = await context.control.execute(context.request('resume', { pause_operation_ids: ['closed-pause'] }, 'closed-resume'))
  assert.equal(resume.state, 'pending')
  assert.equal((resume.result as Record<string, unknown>).reason, 'participant_control_admission_closed')
  await assert.rejects(context.control.execute(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'new-source')), /participant_control_admission_closed/)
  const original = await context.control.execute(context.request('operation', { operation_id: 'original-source' }))
  assert.equal((original.operation as ParticipantControlOperationRecord).state, 'completed')
  assert.equal((await context.control.execute(context.request('operation', { operation_id: 'new-source' }))).status, 'not_found')
  assert.deepEqual(context.events, ['source:original-source', 'stop:closed-pause', 'reconcile:original-source'])
  assert.deepEqual((await context.control.snapshot()).pauses.map(pause => pause.operation_id), ['closed-pause'])
})

test('already closed admission avoids quota resume preparation without discarding fresh capacity evidence', async (t) => {
  const context = await fixture(t, { canReleaseAdmission: () => false })
  await context.control.recordQuotaSuspension({ operation_id: 'quota-closed', detail: 'native denial', evidence: context.quota })
  await context.control.close()
  const outcome = await context.control.checkCapacity()
  assert.equal(outcome.state, 'pending')
  assert.equal(outcome.observation.availability, 'available')
  assert.deepEqual(outcome.cleared_pause_operation_ids, [])
  assert.deepEqual(context.events, ['stop:quota-closed'])
  assert.deepEqual((await context.control.snapshot()).pauses.map(pause => pause.operation_id), ['quota-closed'])
})

test('an uncertain preparation reconciles its original identity and never repeats the copy', async (t) => {
  const context = await fixture(t, {
    async prepareRecoverySource() { context.events.push('source-start'); throw new Error('lost owner response') },
    async reconcileOperation(original) {
      context.events.push(`read:${original.request.operation_id}`)
      return { state: 'completed', result: { status: 'published', operation_id: original.request.operation_id, recovery_cut: { project_commit: 123 } } }
    },
  })
  const request = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'source-one')
  assert.equal((await context.control.execute(request)).state, 'unknown')
  const restarted = new ParticipantControl(context.options)
  const original = await restarted.execute(request)
  assert.equal(original.state, 'completed')
  assert.deepEqual(context.events, ['source-start', 'read:source-one'])
  assert.equal((await restarted.execute(request)).state, 'completed')
  assert.deepEqual(context.events, ['source-start', 'read:source-one'])
  await assert.rejects(restarted.execute({ ...request, input: { protected_cut: { project_commit: 122, root_digest: 'root', canonical_authority_digest: 'authority', source_root_identity: 'source' }, protected_position: null } }), /participant_control_operation_reused/)
})

test('status read can collect source finalization without launching a new source', async (t) => {
  const context = await fixture(t, {
    async prepareRecoverySource() { context.events.push('source-start'); return { state: 'pending', result: { status: 'acquired', operation_id: 'source-one' } } },
    async reconcileOperation() { context.events.push('source-read'); return { state: 'completed', result: { status: 'published', operation_id: 'source-one' } } },
  })
  await context.control.execute(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'source-one'))
  const response = await context.control.execute(context.request('operation', { operation_id: 'source-one' }, 'read-one'))
  assert.equal((response.operation as ParticipantControlOperationRecord).state, 'completed')
  assert.deepEqual(context.events, ['source-start', 'source-read'])
})

test('not-started evidence from a status read does not itself authorize dispatch', async (t) => {
  const context = await fixture(t, {
    async prepareRecoverySource() { context.events.push('source-start'); throw new Error('unknown call') },
    async reconcileOperation() { return { state: 'not_started', result: { original_admission: 'positively_absent' } } },
  })
  const request = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'source-one')
  await context.control.execute(request)
  const status = await context.control.execute(context.request('operation', { operation_id: 'source-one' }, 'read-original'))
  assert.equal((status.operation as ParticipantControlOperationRecord).state, 'unknown')
  assert.deepEqual(context.events, ['source-start'])
})

test('preempting an undelivered backup demand retains its exact receipt and fences late delivery across restart', async t => {
  const context = await fixture(t)
  const demand = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'late-backup')
  const preempt = { ...demand, operation: 'preempt_recovery_source_for_update' }
  const skipped = await context.control.execute(preempt)
  assert.equal(skipped.state, 'completed')
  assert.deepEqual(skipped.request, demand)
  assert.deepEqual(skipped.result, { operation_id: demand.operation_id, status: 'safe_skip', recovery_cut: null,
    failure: { code: 'recovery_source_preempted_before_dispatch' } })
  const reopened = new ParticipantControl(context.options)
  assert.deepEqual(await reopened.execute(demand), skipped)
  assert.deepEqual(await reopened.execute(preempt), skipped)
  const retained = await reopened.execute(context.request('operation', { operation_id: demand.operation_id }))
  assert.deepEqual(retained.operation, skipped)
  assert.deepEqual(context.events, [])
})

test('update preemption targets only its exact source and waits for the actual original owner result', async t => {
  const entered = deferred<void>(), stopped = deferred<void>(), terminal = deferred<ParticipantControlEffect>()
  const context = await fixture(t, {
    async prepareRecoverySource(_request, preemption) {
      assert.ok(preemption)
      preemption.addEventListener('abort', () => stopped.resolve(), { once: true })
      entered.resolve()
      return terminal.promise
    },
  })
  const demand = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'copying-backup')
  const running = context.control.execute(demand)
  await entered.promise
  const preempt = { ...demand, operation: 'preempt_recovery_source_for_update' }
  await assert.rejects(context.control.execute({ ...preempt, input: { protected_cut: null,
    protected_position: { project_commit: 10, root_digest: 'different', source_root_identity: 'different' } } }), /operation_reused/)
  let returned = false
  const cancelling = context.control.execute(preempt).then(record => { returned = true; return record })
  await stopped.promise
  assert.equal(returned, false)
  const published = { operation_id: demand.operation_id, status: 'published' }
  terminal.resolve({ state: 'completed', result: published })
  const retained = await running
  assert.deepEqual(await cancelling, retained)
  assert.deepEqual((await context.control.execute(preempt)).result, published)
})

test('concurrent duplicates share one owner effect and changed requests cannot reuse its id', async (t) => {
  const entered = deferred<void>()
  const finish = deferred<ParticipantControlEffect>()
  const context = await fixture(t, { async prepareRecoverySource() { context.events.push('copy'); entered.resolve(); return finish.promise } })
  const request = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'one')
  const first = context.control.execute(request)
  await entered.promise
  const duplicate = context.control.execute(request)
  const conflict = context.control.execute({ ...request, operation: 'pause', input: { reason: 'operator', detail: 'different request' } })
  const rejected = assert.rejects(conflict, /participant_control_operation_reused/)
  finish.resolve({ state: 'completed', result: { status: 'published' } })
  assert.deepEqual(await first, await duplicate)
  await rejected
  assert.deepEqual(context.events, ['copy'])
})

test('83 overlapping same-account denials retain both reads, status and one stop during file contention', async t => {
  // Compare the same checks under the same control lock. The inline arm
  // runs every filesystem callback on the Host, as in the prior control.
  class Inline extends ParticipantControl {
    protected override readDenialFile(name: string) { return readControlRecord(this.options.directory, name, true) }
  }
  class ConcurrentPublication extends ParticipantStateFiles {
    publish(index: string) { return this.dispatchPublication({ records: [], index, obsolete: [] }) }
  }
  const run = async (Control: typeof ParticipantControl) => {
    const entered = deferred<void>(), finish = deferred<void>()
    let stops = 0
    const ctx = await fixture(t, {
      async stop() {
        stops++
        entered.resolve()
        await finish.promise
        return { state: 'completed', result: { status: 'stopped' } }
      },
      async reconcileOperation() { assert.fail('status must not reconcile the held pause') },
    }, false, Control)
    ctx.owners.status = async () => ({ recovering: await ctx.control.pendingOperations('prepare_recovery_source') })
    const deny = (id: string) => ctx.control.recordQuotaSuspension({ operation_id: id, detail: 'denied',
      evidence: { ...ctx.quota, observation_id: id, native_account_id: 'same' } })
    const file = new ConcurrentPublication(path.join(ctx.root, 'synthetic-index.json'))
    await deny('leader')
    await entered.promise
    try {
      await file.publish('seed')
      await deny('warm')
      const scans = t.mock.method(fs.promises, 'lstat')
      const sends = t.mock.method(Worker.prototype, 'postMessage')
      const sample = Array.from({ length: 128 }, (_, i) => ({ thread: i, command: 'x'.repeat(256) }))
      let turns = 0, next: NodeJS.Immediate
      const busy = () => {
        // Charge ordinary Host-side control serialization on successive turns.
        JSON.stringify(structuredClone(sample))
        turns++
        next = setImmediate(busy)
      }
      busy()
      try {
        const began = performance.now()
        const status = async () => {
          const value = await ctx.control.execute(ctx.request('status', {}))
          assert.deepEqual(value.host, { recovering: [] })
          assert.deepEqual((value.state as { pauses: { operation_id: string }[] }).pauses.map(p => p.operation_id), ['leader'])
          return performance.now() - began
        }
        const publications = (async () => {
          for (let i = 0; i < 8; i++) await file.publish('publication-' + i)
        })()
        const first = Array.from({ length: 41 }, (_, i) => deny('first-' + i))
        const mid = status()
        const second = Array.from({ length: 42 }, (_, i) => deny('second-' + i))
        const end = status()
        const [results, middleMs, statusMs] = await Promise.all([Promise.all([...first, ...second]), mid, end, publications])
        const elapsed = performance.now() - began
        assert.equal(stops, 1)
        assert.equal(await fs.promises.readFile(file.filename, 'utf8'), 'publication-7')
        assert.deepEqual(await fs.promises.readdir(ctx.options.directory).then(names => names.sort()),
          ['operation.' + canonicalDigest('leader') + '.json', 'state.json'])
        for (const outcome of results) assert.deepEqual(outcome,
          { state: 'pending', result: { status: 'stop_requested', coalesced_into_operation_id: 'leader' } })
        const names = sends.mock.calls.flatMap(call => {
          const data = call.arguments[0] as { directory?: string; receipt?: string }
          return data?.directory === ctx.options.directory && data.receipt ? [data.receipt] : []
        })
        const inlineDirectoryChecks = scans.mock.calls.filter(call => call.arguments[0] === ctx.options.directory).length
        const observations = { milliseconds: Math.round(elapsed), middle_status_ms: Math.round(middleMs),
          final_status_ms: Math.round(statusMs), turns, host_directory_checks: inlineDirectoryChecks, worker_reads: names.length }
        t.diagnostic(Control.name + ' ' + JSON.stringify(observations))
        if (Control === Inline) {
          assert.equal(inlineDirectoryChecks, 2 * results.length)
          assert.equal(names.length, 0)
        } else {
          assert.equal(inlineDirectoryChecks, 0)
          const ids = [...first.map((_, i) => 'first-' + i), ...second.map((_, i) => 'second-' + i)]
          assert.deepEqual(names, ids.flatMap(id => [id, 'leader'].map(value => 'operation.' + canonicalDigest(value) + '.json')))
        }
        return results
      } finally {
        clearImmediate(next!)
        scans.mock.restore()
        sends.mock.restore()
      }
    } finally {
      finish.resolve()
      await ctx.control.close()
    }
  }
  assert.deepEqual(await run(Inline), await run(ParticipantControl))
})

test('source-only readback detaches selected operations without cloning pending fleet evidence', async t => {
  const ctx = await fixture(t, {
    async prepareRecoverySource() { return { state: 'unknown', result: { status: 'outcome_unresolved' } } },
    async stop() { return { state: 'pending', result: { status: 'pending', fleet: 'x'.repeat(1024 * 1024) } } },
  })
  await ctx.control.execute(ctx.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'pending-source'))
  await ctx.control.recordQuotaSuspension({ operation_id: 'pending-quota', detail: 'quota', evidence: ctx.quota })
  await ctx.control.close()
  const full = await ctx.control.pendingOperations()
  const serialize = t.mock.method(JSON, 'stringify')
  const selected = await ctx.control.pendingOperations('prepare_recovery_source')
  const copiedFleet = serialize.mock.calls.some(call => Array.isArray(call.arguments[0])
    && call.arguments[0].some(row => row?.request?.operation_id === 'pending-quota'))
  serialize.mock.restore()
  assert.equal(copiedFleet, false)
  assert.equal(full.length, 2)
  assert.deepEqual(selected, full.filter(row => row.request.operation_id === 'pending-source'))
  assert.equal(selected.length, 1)
  selected[0]!.request.input.protected_cut = 'caller mutation'
  assert.deepEqual(await ctx.control.pendingOperations(), full)
  assert.ok(Buffer.byteLength(JSON.stringify(full)) > 1024 * 1024)
  assert.ok(Buffer.byteLength(JSON.stringify(selected)) < 2048)
})

test('an observed quota receipt cannot be replaced by a pending, missing or damaged version', async t => {
  const entered = deferred<void>(), finish = deferred<void>()
  let stops = 0
  const ctx = await fixture(t, {
    async stop() {
      stops++
      entered.resolve()
      await finish.promise
      return { state: 'completed', result: { status: 'stopped' } }
    },
  })
  const deny = (id: string, owner = ctx.control) => owner.recordQuotaSuspension({
    operation_id: id, detail: 'native denial', evidence: { ...ctx.quota, observation_id: id } })
  const name = (id: string) => path.join(ctx.options.directory, 'operation.' + canonicalDigest(id) + '.json')
  await deny('original')
  await entered.promise
  const file = name('original')
  let pending: Buffer
  try { pending = await fs.promises.readFile(file) } finally { finish.resolve() }
  await ctx.control.close()
  const terminal = await fs.promises.readFile(file)
  const reopened = new ParticipantControl(ctx.options)
  t.after(() => reopened.close())
  assert.deepEqual(await reopened.snapshot(), await ctx.control.snapshot())
  for (const owner of [ctx.control, reopened]) {
    await fs.promises.writeFile(file, pending)
    await assert.rejects(deny('stale', owner), /participant_control_file_changed/)
    await fs.promises.writeFile(file, terminal.subarray(0, terminal.length - 10))
    await assert.rejects(deny('torn', owner), /participant_control_file_changed/)
    await fs.promises.unlink(file)
    await assert.rejects(deny('missing', owner), /participant_control_file_changed/)
    await fs.promises.writeFile(file, terminal, { mode: 0o600 })
    await fs.promises.link(file, name('other'))
    await assert.rejects(deny('linked', owner), /participant_control_file_invalid/)
    await fs.promises.unlink(name('other'))
    await fs.promises.writeFile(name('foreign-id'), terminal, { mode: 0o600 })
    await assert.rejects(deny('foreign-id', owner), /participant_control_operation_record_invalid/)
    await fs.promises.unlink(name('foreign-id'))
    const actual = await deny('current', owner)
    assert.deepEqual(actual, { state: 'completed', result: { status: 'stopped', coalesced_into_operation_id: 'original' } })
    assert.equal(owner.activationBlocked(), true)
    assert.equal(stops, 1)
    assert.deepEqual(await fs.promises.readFile(file), terminal)
  }
})

test('a named control receipt must still designate the opened file after the read', async t => {
  const ctx = await fixture(t)
  await ctx.control.snapshot()
  const name = 'operation.' + canonicalDigest('original') + '.json'
  const filename = path.join(ctx.options.directory, name)
  const other = filename + '.replacement'
  for (const f of [filename, other]) await fs.promises.writeFile(f, '{}\n', { mode: 0o600 })
  let replaced = false
  const checks = t.mock.method(fs.promises, 'lstat', new Proxy(fs.promises.lstat, {
    apply(target, self, args) {
      if (!replaced && args[0] === filename) {
        fs.renameSync(other, filename)
        replaced = true
      }
      return Reflect.apply(target, self, args)
    },
  }))
  try { await assert.rejects(readControlRecord(ctx.options.directory, name, true), /participant_control_file_changed/) }
  finally { checks.mock.restore() }
  assert.equal(replaced, true)
})

test('loss of the receipt worker fails the denial read without a second stop or a made-up reply', async t => {
  const ctx = await fixture(t)
  const deny = (id: string) => ctx.control.recordQuotaSuspension({
    operation_id: id, detail: 'native denial', evidence: { ...ctx.quota, observation_id: id } })
  await deny('first')
  await ctx.control.close()
  const send = Worker.prototype.postMessage
  let reads = 0
  const fault = t.mock.method(Worker.prototype, 'postMessage', function (this: Worker, request: { directory?: string }) {
    if (request?.directory !== ctx.options.directory) return send.call(this, request)
    reads++
    void this.terminate()
  })
  try { await assert.rejects(deny('interrupted'), /worker exited without confirmation/) }
  finally { fault.mock.restore() }
  assert.equal(reads, 1)
  assert.equal(ctx.control.activationBlocked(), true)
  assert.deepEqual(ctx.events, ['stop:first'])
  assert.equal((await deny('independent')).result.coalesced_into_operation_id, 'first')
  assert.deepEqual((await ctx.control.snapshot()).pauses.map(pause => pause.operation_id), ['first'])
})

test('repeated quota notification does not repeat a completed stop', async (t) => {
  const context = await fixture(t)
  const denial = { operation_id: 'quota-stop', detail: 'native denial', evidence: context.quota }
  await context.control.recordQuotaSuspension(denial)
  await context.control.recordQuotaSuspension(denial)
  await context.control.close()
  assert.deepEqual(context.events, ['stop:quota-stop'])
  assert.equal((await context.control.snapshot()).pauses.length, 1)
})

for (const status of ['stopped', 'inference_held'] as const) {
test(`thirty overlapping same-account quota denials coalesce to one pause and one stop (${status})`, async t => {
  const entered = deferred<void>(), finish = deferred<void>()
  const stops: string[] = []
  const result = { participants: { status }, recovery: { status: 'ready' }, status }
  const ctx = await fixture(t, {
    async readCapacity() {
      return {
        account_binding: 'current-account-home',
        observation_id: 'capacity-restored',
        observed_at: '2026-10-29T02:00:00Z',
        fresh: true,
        availability: 'available',
        native_account_id: 'acct-1',
      }
    },
    async stop(pause) {
      stops.push(pause.operation_id)
      entered.resolve()
      await finish.promise
      return { state: 'completed', result }
    },
    async reconcileOperation() { assert.fail('pending original status initiated another stop') },
  })
  const denials = Array.from({ length: 30 }, (_, i) => ({
    operation_id: 'quota-stop-' + i, detail: 'native denial ' + i,
    evidence: { ...ctx.quota, observation_id: 'denial-' + i, native_account_id: 'acct-1' },
  }))
  const leaderId = denials[0]!.operation_id
  const leaderEffect = await ctx.control.recordQuotaSuspension(denials[0]!)
  assert.equal(leaderEffect.result.coalesced_into_operation_id, undefined)
  await entered.promise
  try {
    const followers = await Promise.all(denials.slice(1).map(d => ctx.control.recordQuotaSuspension(d)))
    for (const effect of followers) {
      assert.equal(effect.result.coalesced_into_operation_id, leaderId)
    }
    // Exact replay of leader succeeds; reused leader id with changed body still fails closed.
    const leaderReplay = await ctx.control.recordQuotaSuspension(denials[0]!)
    assert.equal(leaderReplay.result.coalesced_into_operation_id, undefined)
    await assert.rejects(ctx.control.recordQuotaSuspension({ ...denials[0]!, detail: 'changed' }), /operation_reused/)
    const onDisk = new ParticipantControl(ctx.options)
    const holds = (await onDisk.snapshot()).pauses
    assert.deepEqual(holds.map(pause => pause.operation_id), [leaderId])
    assert.deepEqual((await onDisk.pendingOperations()).map(r => r.request.operation_id), [leaderId])
    const opFiles = (await fs.promises.readdir(ctx.options.directory)).filter(name => /^operation\.[a-f0-9]{64}\.json$/.test(name))
    assert.equal(opFiles.length, 1)
    await onDisk.close()
    await assert.rejects(ctx.control.admit(async () => assert.fail('admitted during quota stop')), /execution_paused/)
    assert.deepEqual(stops, [leaderId])
  } finally { finish.resolve() }
  await ctx.control.close()
  const reopened = new ParticipantControl(ctx.options)
  t.after(() => reopened.close())
  assert.deepEqual((await reopened.snapshot()).pauses.map(pause => pause.operation_id), [leaderId])
  const original = (await reopened.execute(ctx.request('operation', { operation_id: leaderId }))).operation as ParticipantControlOperationRecord
  assert.deepEqual(original.request.input.evidence, denials[0]!.evidence)
  assert.equal(original.state, 'completed')
  assert.deepEqual(original.result, result)
  // Another denial arriving after leader completed still coalesces into the completed leader.
  const late = await reopened.recordQuotaSuspension({
    operation_id: 'quota-stop-late', detail: 'late denial',
    evidence: { ...ctx.quota, observation_id: 'denial-late', native_account_id: 'acct-1' },
  })
  assert.equal(late.state, 'completed')
  assert.equal(late.result.coalesced_into_operation_id, leaderId)
  assert.deepEqual((await reopened.checkCapacity()).cleared_pause_operation_ids, [leaderId])
  assert.deepEqual(stops, [leaderId])
})
}

test('unattributed followed by attributed records attribution while attributed followed by unattributed coalesces', async t => {
  const ctx = await fixture(t)
  const unattributedFirst = await ctx.control.recordQuotaSuspension({
    operation_id: 'quota-null-1', detail: 'unattributed denial',
    evidence: { ...ctx.quota, observation_id: 'obs-null-1', native_account_id: null },
  })
  assert.equal(unattributedFirst.result.coalesced_into_operation_id, undefined)
  // Another unattributed denial coalesces into the first unattributed pause.
  const unattributedDup = await ctx.control.recordQuotaSuspension({
    operation_id: 'quota-null-2', detail: 'duplicate unattributed denial',
    evidence: { ...ctx.quota, observation_id: 'obs-null-2', native_account_id: null },
  })
  assert.equal(unattributedDup.result.coalesced_into_operation_id, 'quota-null-1')
  assert.equal((await ctx.control.snapshot()).pauses.length, 1)

  // Attributed denial after unattributed MUST NOT coalesce so account attribution is recorded.
  const attributed = await ctx.control.recordQuotaSuspension({
    operation_id: 'quota-acct-1', detail: 'attributed denial',
    evidence: { ...ctx.quota, observation_id: 'obs-acct-1', native_account_id: 'acct-1' },
  })
  assert.equal(attributed.result.coalesced_into_operation_id, undefined)
  assert.deepEqual((await ctx.control.snapshot()).pauses.map(p => p.operation_id), ['quota-null-1', 'quota-acct-1'])

  // Fresh control where attributed arrives FIRST: unattributed MUST coalesce into attributed.
  const ctx2 = await fixture(t)
  const firstAttr = await ctx2.control.recordQuotaSuspension({
    operation_id: 'quota-attr-leader', detail: 'attributed leader',
    evidence: { ...ctx2.quota, observation_id: 'obs-attr-leader', native_account_id: 'acct-1' },
  })
  assert.equal(firstAttr.result.coalesced_into_operation_id, undefined)
  const unattrAfterAttr = await ctx2.control.recordQuotaSuspension({
    operation_id: 'quota-null-after-attr', detail: 'unattributed after attributed',
    evidence: { ...ctx2.quota, observation_id: 'obs-null-after', native_account_id: null },
  })
  assert.equal(unattrAfterAttr.result.coalesced_into_operation_id, 'quota-attr-leader')
  assert.deepEqual((await ctx2.control.snapshot()).pauses.map(p => p.operation_id), ['quota-attr-leader'])
  await ctx.control.close()
  await ctx2.control.close()
})

test('initial quota parking coalesces same-account followers and serializes distinct accounts separately', async t => {
  const entered = deferred<void>(), finish = deferred<void>()
  const calls: string[] = []
  let active = 0, maxActive = 0
  const ctx = await fixture(t, {
    async stop(pause) {
      calls.push(pause.operation_id)
      maxActive = Math.max(maxActive, ++active)
      try {
        entered.resolve()
        await finish.promise
        if (pause.native_account_id === 'first') throw new Error('interrupted')
        return { state: 'completed', result: { status: 'stopped', owner_closed: true } }
      } finally { active-- }
    },
    async reconcileOperation() { return { state: 'not_started', result: {} } },
  })
  async function deny(id: string, native: string) {
    return ctx.control.recordQuotaSuspension({ operation_id: id, detail: 'quota denied',
      evidence: { ...ctx.quota, native_account_id: native, observation_id: 'denied-' + id } })
  }
  await deny('first-leader', 'first')
  await entered.promise
  try {
    const [firstFollower, otherLeader, otherFollower] = await Promise.all([
      deny('first-follower', 'first'), deny('other-leader', 'other'), deny('other-follower', 'other'),
    ])
    assert.equal(firstFollower.result.coalesced_into_operation_id, 'first-leader')
    assert.equal(otherLeader.result.coalesced_into_operation_id, undefined)
    assert.equal(otherFollower.result.coalesced_into_operation_id, 'other-leader')
    assert.deepEqual(calls, ['first-leader'])
  } finally { finish.resolve() }
  await ctx.control.close()
  assert.deepEqual(calls, ['first-leader', 'other-leader'])
  assert.equal(maxActive, 1)
  const pending = await ctx.control.pendingOperations()
  assert.equal(pending.find(r => r.request.operation_id === 'first-leader')?.state, 'unknown')
  assert.deepEqual((await ctx.control.snapshot()).pauses.map(p => p.operation_id), ['first-leader', 'other-leader'])
  await assert.rejects(ctx.control.admit(async () => assert.fail('unavailable account admitted')), /execution_paused/)

  // After restart while leader is pending/unknown, a coalesced denial re-schedules the leader stop.
  let restartStops = 0
  const restarted = new ParticipantControl({
    ...ctx.options,
    owners: {
      ...ctx.owners,
      async stop(pause) {
        restartStops += 1
        assert.equal(pause.operation_id, 'first-leader')
        return { state: 'completed', result: { status: 'stopped', participants: { status: 'stopped' }, recovery: { status: 'ready' } } }
      },
    },
  })
  t.after(() => restarted.close())
  const retriggered = await restarted.recordQuotaSuspension({
    operation_id: 'first-after-restart', detail: 'post-restart denial',
    evidence: { ...ctx.quota, native_account_id: 'first', observation_id: 'denied-restart' },
  })
  assert.equal(retriggered.result.coalesced_into_operation_id, 'first-leader')
  await restarted.close()
  assert.equal(restartStops, 1)
})

test('beginShutdown blocks admission and rejects queued writers without writing a durable operator pause', async t => {
  let wakeCalls = 0
  const entered = deferred<void>()
  const finish = deferred<void>()
  const ctx = await fixture(t, { onShutdown: () => { wakeCalls += 1 } })
  // Load initial empty state.
  assert.deepEqual((await ctx.control.snapshot()).pauses, [])
  assert.equal(ctx.control.activationBlocked(), false)
  const active = ctx.control.admit(async () => { entered.resolve(); await finish.promise; return 'in-flight' })
  await entered.promise
  let queuedRan = false
  const queued = ctx.control.admit(async () => { queuedRan = true; return 'queued' })
  const queuedRejected = assert.rejects(queued, (err: unknown) =>
    err instanceof ParticipantAdmissionDeniedError && err.code === 'participant_control_admission_closed')
  const shutdownId = ctx.control.beginShutdown('shutdown-barrier-1')
  assert.equal(shutdownId, 'shutdown-barrier-1')
  assert.equal(ctx.control.isShuttingDown(), true)
  assert.equal(ctx.control.shutdownOperationId(), 'shutdown-barrier-1')
  assert.equal(ctx.control.activationBlocked(), true)
  assert.equal(ctx.control.quotaOnlyBlocked(), false)
  assert.equal(wakeCalls, 1)
  // Queued admission rejects immediately before the active writer finishes!
  await queuedRejected
  assert.equal(queuedRan, false)
  await assert.rejects(ctx.control.admit(async () => 'after-shutdown'), /participant_control_admission_closed/)
  finish.resolve()
  assert.equal(await active, 'in-flight')
  // Zero durable pauses written to disk!
  assert.deepEqual((await ctx.control.snapshot()).pauses, [])
  const reopened = new ParticipantControl(ctx.options)
  t.after(() => reopened.close())
  assert.deepEqual((await reopened.snapshot()).pauses, [])
})

test('settlePauseStops reconciles 0 times when completed and at most once across 3 unresolved pauses with non-quota leader', async t => {
  let stopCalls: Array<{ id: string; reason: string }> = []
  let reconcileCalls = 0
  let finishStops = false
  const ctx = await fixture(t, {
    async stop(pause) {
      stopCalls.push({ id: pause.operation_id, reason: pause.reason })
      if (!finishStops) return { state: 'pending', result: { status: 'pending', reason: 'still_stopping' } }
      return { state: 'completed', result: { status: 'stopped', participants: { status: 'stopped' }, recovery: { status: 'ready' } } }
    },
    async reconcileOperation(original) {
      reconcileCalls += 1
      return ctx.owners.stop({
        operation_id: original.request.operation_id,
        reason: original.request.input.reason as 'operator' | 'maintenance' | 'quota',
        detail: String(original.request.input.detail),
        requested_at: original.created_at,
        account_binding: null, observation_id: null, observed_at: null, reset_at: null,
      })
    },
  })
  await ctx.control.recordQuotaSuspension({ operation_id: 'q-unresolved', detail: 'quota', evidence: ctx.quota })
  await ctx.control.execute(ctx.request('pause', { reason: 'operator', detail: 'op-1' }, 'op-unresolved'))
  await ctx.control.execute(ctx.request('pause', { reason: 'maintenance', detail: 'maint-1' }, 'maint-unresolved'))
  await ctx.control.close()

  const pauses = (await ctx.control.snapshot()).pauses
  assert.equal(pauses.length, 3)
  stopCalls = []
  reconcileCalls = 0
  finishStops = true

  // Releasing 3 unresolved pauses (quota first in array) must pick a non-quota leader and invoke stop ONCE.
  const unresolved = await ctx.control.settlePauseStops(pauses)
  assert.deepEqual(unresolved, [])
  assert.equal(stopCalls.length, 1)
  assert.equal(reconcileCalls, 0)
  assert.equal(stopCalls[0]!.reason, 'operator')
  assert.equal(stopCalls[0]!.id, 'op-unresolved')

  // All 3 operation receipts are now completed with shared_pause_stop referencing op-unresolved and preserved digests.
  for (const pause of pauses) {
    const readback = await ctx.control.execute(ctx.request('operation', { operation_id: pause.operation_id }))
    const op = readback.operation as ParticipantControlOperationRecord
    assert.equal(op.state, 'completed')
    const shared = op.result?.shared_pause_stop as Record<string, unknown>
    assert.equal(shared.leader_operation_id, 'op-unresolved')
    assert.equal(shared.original_request_digest, op.request_digest)
  }

  // Re-running settlePauseStops when all 3 are already completed makes ZERO stop/reconcile calls.
  stopCalls = []
  reconcileCalls = 0
  assert.deepEqual(await ctx.control.settlePauseStops(pauses), [])
  assert.equal(stopCalls.length, 0)
  assert.equal(reconcileCalls, 0)
})

test('native quota callback returns after durable restriction without recursively parking its own boundary', async (t) => {
  let callbackReturned = false
  const stopped = deferred<void>()
  const context = await fixture(t, { async stop() {
    assert.equal(callbackReturned, true)
    stopped.resolve()
    return { state: 'completed', result: { status: 'stopped' } }
  } })
  const recorded = await context.control.recordQuotaSuspension({ operation_id: 'native-denial', detail: 'native quota', evidence: context.quota })
  assert.equal(recorded.state, 'pending')
  assert.equal((await context.control.snapshot()).pauses.length, 1)
  callbackReturned = true
  await stopped.promise
  await context.control.close()
  const original = await context.control.execute(context.request('operation', { operation_id: 'native-denial' }))
  assert.equal((original.operation as ParticipantControlOperationRecord).state, 'completed')
})

test('a failed source can gain a proved original reconciliation while retaining its first outcome', async (t) => {
  const originalFailure = { operation_id: 'source-failed', status: 'unsafe_failure', failure: { code: 'interrupted_after_publication' } }
  const context = await fixture(t, {
    async prepareRecoverySource() { context.events.push('copy'); return { state: 'completed', result: originalFailure } },
    async reconcileOperation() { context.events.push('reconcile-original'); return { state: 'completed', result: {
      operation_id: 'source-failed', status: 'published', recovery_cut: { project_commit: 123 },
    } } },
  })
  const request = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'source-failed')
  const original = await context.control.execute(request)
  assert.deepEqual(original.result, originalFailure)
  assert.equal((await context.control.pendingOperations()).length, 1)
  const reconciled = await context.control.execute(request)
  assert.deepEqual(reconciled.original_result, originalFailure)
  assert.equal((reconciled.result as Record<string, unknown>).status, 'published')
  assert.equal((await context.control.pendingOperations()).length, 0)
  assert.deepEqual(context.events, ['copy', 'reconcile-original'])
  assert.deepEqual(await context.control.execute(request), reconciled)
})

test('recovery reconstructs a missing stop receipt from its durable exact pause intent', async (t) => {
  const context = await fixture(t)
  await context.control.execute(context.request('pause', { reason: 'maintenance', detail: 'accepted pause' }, 'pause-before-receipt'))
  const filename = (await fs.promises.readdir(context.options.directory)).find(name => name.startsWith('operation.'))!
  await fs.promises.unlink(path.join(context.options.directory, filename))
  const recovered = new ParticipantControl(context.options)
  const pending = await recovered.pendingOperations()
  assert.equal(pending.length, 1)
  assert.equal(pending[0].request.operation_id, 'pause-before-receipt')
  assert.equal(pending[0].state, 'pending')
  assert.equal(pending[0].result?.recovered_from_durable_pause, true)
  const state = await recovered.snapshot()
  assert.equal(state.pauses[0].operation_id, 'pause-before-receipt')
  const original = await recovered.execute(context.request('operation', { operation_id: 'pause-before-receipt' }))
  assert.equal((original.operation as ParticipantControlOperationRecord).request.input.detail, 'accepted pause')
  assert.equal((original.operation as ParticipantControlOperationRecord).state, 'unknown')
  await assert.rejects(recovered.admit(async () => 'new work'), /participant_execution_paused/)
})

test('pending readback scans retained receipts once per Host and tracks original outcome updates', async (t) => {
  const context = await fixture(t, {
    async prepareRecoverySource(request) {
      return { state: 'completed', result: { status: request.operation_id === 'failed-source' ? 'unsafe_failure' : 'published', operation_id: request.operation_id } }
    },
    async reconcileOperation(original) { return { state: 'completed', result: { status: 'published', operation_id: original.request.operation_id } } },
  })
  const scans = t.mock.method(fs.promises, 'readdir')
  await context.control.execute(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'retained-source'))
  await context.control.execute(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'failed-source'))
  assert.deepEqual((await context.control.pendingOperations()).map(record => record.request.operation_id), ['failed-source'])
  assert.equal(scans.mock.callCount(), 1)
  const exposed = await context.control.pendingOperations()
  exposed[0].request.operation_id = 'caller-mutation'
  await context.control.snapshot()
  assert.deepEqual((await context.control.pendingOperations()).map(record => record.request.operation_id), ['failed-source'])
  assert.equal(scans.mock.callCount(), 1)
  await context.control.execute(context.request('operation', { operation_id: 'failed-source' }))
  assert.deepEqual(await context.control.pendingOperations(), [])
  assert.equal(scans.mock.callCount(), 1)

  const stopEntered = deferred<void>()
  const finishStop = deferred<ParticipantControlEffect>()
  context.owners.stop = async () => { stopEntered.resolve(); return finishStop.promise }
  await context.control.recordQuotaSuspension({ operation_id: 'quota-pending', detail: 'native denial', evidence: context.quota })
  await stopEntered.promise
  assert.deepEqual((await context.control.pendingOperations()).map(record => record.request.operation_id), ['quota-pending'])
  const restarted = new ParticipantControl(context.options)
  assert.deepEqual((await restarted.pendingOperations()).map(record => record.request.operation_id), ['quota-pending'])
  assert.equal(scans.mock.callCount(), 2)
  finishStop.resolve({ state: 'completed', result: { stopped: true } })
  await context.control.close()
  assert.deepEqual(await context.control.pendingOperations(), [])
  const afterCompletion = new ParticipantControl(context.options)
  assert.deepEqual(await afterCompletion.pendingOperations(), [])
  assert.equal(scans.mock.callCount(), 3)
  const retained = await afterCompletion.execute(context.request('operation', { operation_id: 'retained-source' }))
  assert.equal((retained.operation as ParticipantControlOperationRecord).result?.status, 'published')
  const reconciled = await afterCompletion.execute(context.request('operation', { operation_id: 'failed-source' }))
  assert.equal((reconciled.operation as ParticipantControlOperationRecord).original_result?.status, 'unsafe_failure')
  assert.equal((reconciled.operation as ParticipantControlOperationRecord).result?.status, 'published')
  assert.equal(scans.mock.callCount(), 3)
})

test('an uncertain operation receipt write invalidates the pending index before another source admission', async (t) => {
  const context = await fixture(t)
  const rename = fs.promises.rename
  let interruptReceipt = true
  t.mock.method(fs.promises, 'rename', async (from: fs.PathLike, to: fs.PathLike): Promise<void> => {
    await rename(from, to)
    if (interruptReceipt && path.basename(String(to)).startsWith('operation.')) {
      interruptReceipt = false
      throw new Error('receipt durability outcome unknown')
    }
  })
  const source = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'uncertain-admission')
  await assert.rejects(context.control.execute(source), /receipt durability outcome unknown/)
  const pending = await context.control.pendingOperations()
  assert.deepEqual(pending.map(record => record.request.operation_id), ['uncertain-admission'])
  assert.equal(pending[0].state, 'prepared')
  await assert.rejects(context.control.execute(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'later-source')), /participant_control_previous_source_unresolved/)
  assert.deepEqual(context.events, [])
})

test('a later source cannot replace unresolved original evidence or enter after deliberate stop admission closes', async (t) => {
  const context = await fixture(t, {
    async prepareRecoverySource(request) { context.events.push(`copy:${request.operation_id}`); return { state: 'unknown', result: { status: 'outcome_unresolved' } } },
    async reconcileOperation(original) { return { state: 'completed', result: { operation_id: original.request.operation_id, status: 'published' } } },
  })
  await context.control.execute(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'first-source'))
  const later = context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'later-source')
  await assert.rejects(context.control.execute(later), /participant_control_previous_source_unresolved/)
  assert.equal((await context.control.execute(context.request('operation', { operation_id: 'later-source' }))).status, 'not_found')
  await context.control.execute(context.request('operation', { operation_id: 'first-source' }))
  await context.control.execute(context.request('pause', { reason: 'maintenance', detail: 'close owner admission' }, 'maintenance-stop'))
  await assert.rejects(context.control.execute(later), /participant_control_recovery_source_paused/)
  assert.deepEqual(context.events, ['copy:first-source', 'stop:maintenance-stop'])
})

test('operator requests cannot fabricate capacity evidence or target another release', async (t) => {
  const context = await fixture(t)
  await assert.rejects(context.control.execute(context.request('pause', { reason: 'quota', detail: 'model supplied claim' })), /participant_control_pause_reason_invalid/)
  await assert.rejects(context.control.execute({ ...context.request('status', {}), binding: { ...context.binding, release_sha: 'b'.repeat(40) } }), /participant_control_binding_mismatch/)
  await assert.rejects(context.control.execute({ ...context.request('status', {}), input: { ignore_pause: true } }), /participant_control_fields_invalid/)
})

test('operator socket is private and disconnecting a client does not cancel its source preparation', { skip: process.platform === 'win32' }, async (t) => {
  const entered = deferred<void>()
  const finish = deferred<ParticipantControlEffect>()
  const context = await fixture(t, { async prepareRecoverySource() { entered.resolve(); return finish.promise } }, true)
  const socketPath = path.join(context.options.directory, 'owner.sock')
  const server = new ParticipantControlServer({ socketPath, exclusiveRuntimeLockHeld: true, control: context.control })
  await server.start()
  t.after(() => server.close())
  assert.equal((await fs.promises.stat(socketPath)).mode & 0o777, 0o600)
  const client = net.createConnection(socketPath)
  client.on('error', () => undefined)
  await new Promise<void>((resolve) => client.once('connect', resolve))
  client.write(JSON.stringify(context.request('prepare_recovery_source', { protected_cut: null, protected_position: null }, 'source-disconnected')) + '\n')
  await entered.promise
  client.destroy()
  finish.resolve({ state: 'completed', result: { status: 'published', operation_id: 'source-disconnected' } })
  await context.control.close()
  const readback = await context.control.execute(context.request('operation', { operation_id: 'source-disconnected' }, 'read-disconnected'))
  assert.equal((readback.operation as ParticipantControlOperationRecord).state, 'completed')
  await server.close()
})

test('an oversized Linux socket pathname is rejected before owner state or filesystem effects', { skip: process.platform !== 'linux' }, async t => {
  const context = await fixture(t)
  const socketPath = path.join(context.options.directory, `${'x'.repeat(108)}.sock`)
  const server = new ParticipantControlServer({ socketPath, exclusiveRuntimeLockHeld: true, control: context.control })
  await assert.rejects(server.start(), /participant_control_socket_path_too_long/)
  await assert.rejects(fs.promises.lstat(context.options.directory), { code: 'ENOENT' })
  assert.deepEqual(context.events, [])
  await server.close()
})
