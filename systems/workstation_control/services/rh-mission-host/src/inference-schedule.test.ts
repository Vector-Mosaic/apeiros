import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate } from 'node:timers/promises'
import { InferenceSchedule, type ScheduleMode } from './inference-schedule.js'

function fixture(mode: ScheduleMode) {
  let now = 0
  const schedule = new InferenceSchedule(mode, () => now)
  const grants: string[] = []
  function enqueue(id: string, family = id, lead = false, extra: { compaction?: boolean } = {}) {
    return schedule.enqueue({ family, lead, ...extra }, () => { grants.push(id) })
  }
  function advance(ms: number) { now += ms; schedule.tick() }
  return { schedule, grants, enqueue, advance }
}

test('cancellation before grant and simultaneous end/close return exactly one slot', async () => {
  const { schedule, enqueue, grants, advance } = fixture({ kind: 'fixed', limit: 1 })
  const stale = enqueue('stale')
  stale('cancel')
  const active = enqueue('active')
  const removed = enqueue('removed', 'team')
  const live = enqueue('live', 'team')
  assert.equal(grants.length, 0)
  await setImmediate()
  advance(800)
  assert.equal(schedule.snapshot().oldestWaitMs, 800)
  removed('cancel')
  stale('ok')
  assert.equal(schedule.snapshot().queued, 1)
  active('cancel')
  active('ok')
  assert.equal(schedule.snapshot().active, 0)
  await setImmediate()
  assert.deepEqual(grants, ['active', 'live'])
  live('ok')
  live('cancel')
  assert.equal(schedule.snapshot().active, 0)
  assert.equal(schedule.snapshot().ok, 1)
  assert.equal(schedule.snapshot().oldestWaitMs, 0)
})

test('Role1 gets the next opening, then rotates with ordinary families including helpers', async () => {
  const { enqueue, grants } = fixture({ kind: 'fixed', limit: 1 })
  const first = enqueue('A1', 'A')
  const a2 = enqueue('A2', 'A')
  const a3 = enqueue('A3', 'A')
  await setImmediate()
  const b = enqueue('B')
  const lead = enqueue('lead', 'R', true)
  const lead2 = enqueue('lead2', 'R', true)
  const helper = enqueue('helper', 'R')
  for (const finish of [first, lead, b, lead2, a2, helper, a3]) {
    finish('ok')
    await setImmediate()
  }
  assert.deepEqual(grants, ['A1', 'lead', 'B', 'lead2', 'A2', 'helper', 'A3'])
})

test('lower limits drain without cancellation, observe releases all work, no slot reserved', async () => {
  const { schedule, grants, enqueue } = fixture({ kind: 'fixed', limit: 2 })
  const first = enqueue('1')
  const second = enqueue('2')
  enqueue('3')
  enqueue('4')
  await setImmediate()
  assert.deepEqual(grants, ['1', '2'])
  schedule.configure({ kind: 'fixed', limit: 1 })
  assert.equal(schedule.snapshot().active, 2)
  first('ok')
  await setImmediate()
  assert.equal(schedule.snapshot().queued, 2)
  second('overload')
  await setImmediate()
  assert.equal(schedule.snapshot().active, 1)
  assert.equal(schedule.snapshot().overload, 0)
  schedule.configure({ kind: 'observe' })
  await setImmediate()
  assert.equal(schedule.snapshot().limit, null)
  assert.deepEqual(grants, ['1', '2', '3', '4'])
  assert.equal(schedule.snapshot().active, 2)
})

test('bad configuration is atomic, failed delivery cannot strand other requests', async () => {
  const { schedule, grants, enqueue } = fixture({ kind: 'fixed', limit: 1 })
  assert.throws(() => schedule.configure({ kind: 'fixed', limit: NaN }), RangeError)
  assert.throws(() => schedule.configure({ kind: 'fixed', limit: 1.5 }), RangeError)
  assert.throws(() => schedule.configure({ kind: 'adaptive', min: 1, initial: 4, max: 3 }), RangeError)
  assert.equal(schedule.snapshot().limit, 1)
  schedule.enqueue({ family: 'lost', lead: false }, () => { throw new Error('disconnected') })
  enqueue('ok')
  await setImmediate()
  assert.deepEqual(grants, ['ok'])
  assert.equal(schedule.snapshot().deliveryErrors, 1)
})

test('observation grants every ready root, helper and compaction without a timer or completion', async () => {
  const { schedule, grants, enqueue } = fixture({ kind: 'observe' })
  const roots = Array.from({ length: 64 }, (_, i) => enqueue(String(i)))
  const lead = enqueue('lead', 'L', true)
  const helper = enqueue('helper', 'L')
  const compact = enqueue('compact', '2', false, { compaction: true })
  assert.equal(schedule.snapshot().waitingFamilies, 65)
  await setImmediate()
  assert.equal(new Set(grants).size, 67)
  assert.equal(schedule.snapshot().activeFamilies, 65)
  assert.equal(schedule.snapshot().active, 67)
  assert.equal(schedule.snapshot().activeCompactions, 1)
  assert.equal(schedule.snapshot().limit, null)
  assert.equal(schedule.snapshot().queued, 0)
  for (const finish of [...roots, lead, helper]) finish('overload')
  compact('ok')
  assert.equal(schedule.snapshot().active, 0)
  assert.equal(schedule.snapshot().overload, 66)
  assert.equal(schedule.snapshot().ok, 0)
  enqueue('next')
  await setImmediate()
  assert.equal(grants.at(-1), 'next')
})

test('foreground compaction passes a full sampling queue and never changes its accounting', async () => {
  const { schedule, grants, enqueue } = fixture({ kind: 'fixed', limit: 1 })
  const a = enqueue('A')
  await setImmediate()
  const b = enqueue('B')
  const compact = enqueue('compact', 'A', false, { compaction: true })
  const withdrawn = enqueue('withdrawn', 'B', false, { compaction: true })
  assert.equal(schedule.snapshot().queuedCompactions, 2)
  withdrawn('cancel')
  await setImmediate()
  assert.deepEqual(grants, ['A', 'compact'])
  assert.equal(schedule.snapshot().activeCompactions, 1)
  assert.equal(schedule.snapshot().queuedCompactions, 0)
  compact('overload')
  await setImmediate()
  assert.equal(schedule.snapshot().queued, 1)
  assert.equal(schedule.snapshot().overload, 0)
  a('overload')
  await setImmediate()
  assert.deepEqual(grants, ['A', 'compact', 'B'])
  b('ok')
  assert.equal(schedule.snapshot().overload, 1)
  assert.equal(schedule.snapshot().ok, 1)
  assert.equal(schedule.snapshot().active, 0)
})

const adaptive = { kind: 'adaptive', min: 3, initial: 4, max: 5 } as const

function loaded() {
  const f = fixture(adaptive)
  const pending = Array.from({ length: 160 }, (_, i) => f.enqueue(String(i)))
  return {
    ...f,
    async complete(ok: number, overload = 0) {
      await setImmediate()
      for (let i = 0; i < ok + overload; i++) {
        pending.shift()!(i < ok ? 'ok' : 'overload')
        await setImmediate()
      }
    },
  }
}

test('adaptive cannot learn from idle time or insufficient demand', async () => {
  const { schedule, advance, enqueue } = fixture(adaptive)
  for (let i = 0; i < 20; i++) {
    const release = enqueue(String(i))
    await setImmediate()
    release('ok')
  }
  advance(120_000)
  assert.equal(schedule.snapshot().limit, 4)
  assert.equal(schedule.snapshot().decision, 'hold')
  advance(360_000)
  assert.equal(schedule.snapshot().limit, 4)
})

test('adaptive probes more headroom, retains a throughput improvement and obeys the ceiling', async () => {
  const { schedule, complete, advance } = loaded()
  await complete(12)
  advance(120_000)
  assert.equal(schedule.snapshot().limit, 5)
  assert.equal(schedule.snapshot().decision, 'probe')
  schedule.configure({ ...adaptive })
  // Four older grants finish after the change. Their results belong to neither trial.
  await complete(0, 4)
  assert.equal(schedule.snapshot().overload, 0)
  await complete(18)
  advance(120_000)
  assert.equal(schedule.snapshot().decision, 'accept')
  assert.equal(schedule.snapshot().limit, 5)
  await complete(18)
  advance(120_000)
  assert.equal(schedule.snapshot().limit, 5)
  assert.equal(schedule.snapshot().decision, 'hold')
})

test('adaptive discounts overloads and rolls back an unproductive or inconclusive trial', async () => {
  for (const uncertain of [false, true]) {
    const { schedule, complete, advance } = loaded()
    await complete(16)
    advance(120_000)
    await complete(4)
    if (!uncertain) await complete(18, 9)
    advance(uncertain ? 360_000 : 120_000)
    assert.equal(schedule.snapshot().decision, 'rollback')
    assert.equal(schedule.snapshot().limit, 4)
  }
})

test('adaptive probes lower under pressure, cannot go below min, rejects lost throughput', async () => {
  for (const faster of [false, true]) {
    const { schedule, complete, advance } = loaded()
    await complete(15, 15)
    advance(120_000)
    assert.equal(schedule.snapshot().limit, 3)
    await complete(4)
    await complete(faster ? 20 : 12)
    advance(120_000)
    assert.equal(schedule.snapshot().limit, faster ? 3 : 4)
    assert.equal(schedule.snapshot().decision, faster ? 'accept' : 'rollback')
    if (faster) {
      await complete(10, 10)
      advance(120_000)
      assert.equal(schedule.snapshot().limit, 3)
      assert.equal(schedule.snapshot().decision, 'hold')
    }
  }
})
