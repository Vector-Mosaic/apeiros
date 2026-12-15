import assert from 'node:assert/strict'
import { once } from 'node:events'
import fs from 'node:fs'
import net from 'node:net'
import test from 'node:test'
import { setTimeout as sleep } from 'node:timers/promises'
import { InferenceBroker, readInferenceLease } from './inference-broker.js'
import type { ScheduleMode } from './inference-schedule.js'

test('operator selection is bounded to its deployment, account revision, release, mission, process and interval', () => {
  const scope = { mission: 'mission.one', release: 'a'.repeat(40), deployment: 'd', selection: 3, invocation: 'b'.repeat(32) }
  const mode = { kind: 'fixed', limit: 2 }
  const read = (edits = {}, now = 10) => readInferenceLease(JSON.stringify({ ...scope, mode, from: 10, until: 20, ...edits }), scope, now)
  assert.deepEqual(read(), mode)
  assert.deepEqual(read({}, 9), { kind: 'observe' })
  assert.deepEqual(read({}, 20), { kind: 'observe' })
  for (const key of Object.keys(scope)) assert.throws(() => read({ [key]: 'changed' }))
  for (const extra of [{ other: true }, { mode: { ...mode, limit: -1 } }, { mode: { kind: 'adaptive', min: 2, max: 3, initial: 1 } }]) {
    assert.throws(() => read(extra))
  }
  const adaptive = { kind: 'adaptive', min: 2, max: 4, initial: 3 }
  assert.deepEqual(read({ mode: adaptive }), adaptive)
  const cohort = { kind: 'cohort', limit: 25, sliceMs: 300_000 }
  assert.deepEqual(read({ mode: cohort }), cohort)
  assert.deepEqual(read({ mode: cohort }, 20), { kind: 'observe' })
  for (const invalid of [{ limit: 1 }, { sliceMs: -1 }, { sliceMs: 0.5 }, { sliceMs: undefined }, { more: true }]) {
    assert.throws(() => read({ mode: { ...cohort, ...invalid } }))
  }
})

test('shared admission accounts for helpers, queued holds, preemption, dropped grants and operator release', {timeout: 7000}, async t => {
  const dir = fs.mkdtempSync('/tmp/rh-broker-')
  const logs: Array<Record<string, unknown>> = []
  let mode: ScheduleMode | null = { kind: 'fixed', limit: 1 }
  const broker = new InferenceBroker(dir, (event, data) => logs.push({ event, ...data }), () => {
    if (!mode) throw new Error()
    return mode
  })
  await broker.start()
  const clients: net.Socket[] = []
  t.after(async () => {
    for (const client of clients) client.destroy()
    await broker.close()
    assert.deepEqual(fs.readdirSync(dir), [])
    fs.rmdirSync(dir)
  })
  assert.equal(fs.statSync(broker.address).mode & 0o777, 0o600)
  broker.register('R', 'x', 'role1')
  const grants: string[] = []
  async function request(thread: string, root = thread) {
    const s = net.createConnection(broker.address)
    clients.push(s)
    s.on('data', data => { assert.equal(data.toString(), '+'); grants.push(thread) })
    await once(s, 'connect')
    s.write('{"op":"req')
    s.write('uest","attempt":1,"turn":"t","model":"m","thread":"' + thread + '","root":"' + root + '"}\n')
    return s
  }
  async function wait(check: () => boolean) {
    for (let i = 0; i < 500 && !check(); i++) await sleep(2)
    assert.ok(check())
  }
  const first = await request('A')
  await wait(() => grants.includes('A'))
  first.write('{"op":"start","effort":"persistent"}\n{"op":"created"}\n')
  const stale = await request('B')
  const ordinary = await request('C')
  const helper = await request('H','R')
  const role = await request('R')
  stale.destroy()
  await wait(() => logs.some(r => r.thread === 'B' && r.granted === false))
  assert.deepEqual(grants, ['A'])
  first.end('{"op":"end","outcome":"overload","retryMs":310000}\n')
  await wait(() => grants.includes('R'))
  assert.deepEqual(grants, ['A','R'])
  assert.ok(logs.some(r => r.thread === 'A' && r.retry_ms === 310000 && r.in_flight === 0))
  role.end('{"op":"start","effort":"persistent"}\n{"op":"usage","input":20,"cached":5,"output":7,"reasoning":4}\n{"op":"end","outcome":"ok","retryMs":null}\n')
  await wait(() => grants.includes('C'))
  assert.ok(logs.some(r => r.thread === 'R' && r.lead && r.cached === 5 && r.output === 7))
  ordinary.destroy()
  await wait(() => grants.includes('H'))
  helper.write('{"op":"start","effort":"max"}\n')
  const last = await request('Z')
  mode = null
  broker.refresh()
  await wait(() => grants.includes('Z'))
  assert.ok(logs.some(r => r.invalid_lease && r.limit === null))
  last.write('{"op":"start","extra":"private payload"}\n')
  await wait(() => logs.some(r => r.thread === 'Z' && r.in_flight === 2))
  helper.destroy()
  last.destroy()
  await wait(() => logs.filter(r => r.event === 'rh_mission.inference_end').length === 6)
  assert.ok(logs.some(r => r.helper && r.lead === false && r.thread === 'H'))
  assert.ok(!JSON.stringify(logs).includes('private payload'))
  const malformed = await request('M')
  await wait(() => grants.includes('M'))
  malformed.write('x'.repeat(2049))
  await wait(() => logs.some(r => r.event === 'rh_mission.inference_invalid_frame'))
  assert.ok(logs.some(r => r.thread === 'M' && r.outcome === 'error'))
})
