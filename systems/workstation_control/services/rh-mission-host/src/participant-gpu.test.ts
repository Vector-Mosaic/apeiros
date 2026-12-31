import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { promises as io } from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { test, type TestContext } from 'node:test'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import { CalculationDeployment } from './participant-calculation-deployment.js'
import { ParticipantGpu } from './participant-gpu.js'
import { exchangeTile, gpuDigest, recurrenceOutputSize } from './participant-gpu-wire.js'

const host = 'a'.repeat(40), release = 'b'.repeat(64)
const mission = 'mission.collatz.autonomous.1'
const binding = { participantId: 'researcher', executionId: 'original', nativeThreadId: 'thread' }
const allow = async () => undefined, open = () => true
const installed = { state: 'installed' as const, calculationPackage: { packageId: 'test', identity: 'sha256:' + 'f'.repeat(64) }, operations: [] }
const deployment = { tools: async () => installed }
const words = (...values: number[]) => {
  const result = Buffer.alloc(4 * values.length)
  values.forEach((value, i) => result.writeUInt32LE(value, 4 * i))
  return result
}
// x starts at 4. Add lane number 3 times modulo 97.
const request = Buffer.concat([Buffer.from('RHMATH02'), words(6, 4, 1, 0, 1, 1, 1, 1,
  97, 3, 8, 3, 1, 2, 0, 0, 4, 0, 0, 0)])
const result = words(4, 7, 10, 13)
const input_sha256 = gpuDigest(request)
const plan = { release, input_sha256, input: 'gpu-' + input_sha256 + '.in', output: 'gpu-' + input_sha256 + '.out' }
const run = { action: 'launch', plan: { recurrence32: plan } }
const legacy = { action: 'register', plan: { launch: true, recurrence32: plan } }
const job = (frame: Buffer) => frame.toString('hex', 48, 80)
const kind = (frame: Buffer) => frame.readUInt32LE(8)

function reply(frame: Buffer, status = kind(frame), data = result) {
  const header = Buffer.from(frame.subarray(0, 144))
  header.write('RHGPUA01')
  header.writeUInt32LE(status, 8)
  header.writeUInt32LE(status === 1 ? data.length : 0, 12)
  if (status === 1 || status === 3) header.write(gpuDigest(data), 112, 32, 'hex')
  else header.fill(0, 112)
  return status === 1 ? Buffer.concat([header, data]) : header
}
async function directories(t: TestContext, caller: ParticipantBinding) {
  const base = await io.mkdtemp('/tmp/rhtile-')
  t.after(() => io.rm(base, { recursive: true, force: true }))
  const runtimeDir = path.join(base, 'runtime')
  const goalsRoot = path.join(base, 'goals')
  const workspace = path.join(goalsRoot, 'participant-' + caller.executionId)
  await io.mkdir(runtimeDir, { mode: 0o700 })
  await io.mkdir(workspace, { recursive: true, mode: 0o700 })
  return { base, runtimeDir, goalsRoot, workspace }
}

async function fixture(t: TestContext) {
  const { base, workspace, goalsRoot, runtimeDir } = await directories(t, binding)
  const config = { missionId: mission, releaseSha: host, repoRoot: path.join(base, host), goalsRoot, runtimeDir }
  const socket = path.join(base, 'worker.sock')
  const selection = path.join(base, 'selection.json')
  const paths = { socket, selection, owner: process.geteuid!() }
  const input = path.join(workspace, plan.input), output = path.join(workspace, plan.output)
  await io.writeFile(input, request, { mode: 0o600 })
  await io.writeFile(selection, JSON.stringify({ host, mission, release }), { mode: 0o600 })
  const requests: Buffer[] = []
  const peers = new Set<net.Socket>()
  const peer = { respond: (frame: Buffer): Buffer | null | undefined => reply(frame) }
  const server = net.createServer({ allowHalfOpen: true }, client => {
    peers.add(client)
    client.once('close', () => peers.delete(client))
    client.on('error', () => client.destroy())
    const chunks: Buffer[] = []
    client.on('data', (chunk: Buffer) => chunks.push(chunk))
    client.once('end', () => {
      if (!chunks.length) return client.destroy()
      const frame = Buffer.concat(chunks)
      requests.push(frame)
      const response = peer.respond(frame)
      if (response === undefined) return
      if (response === null) return client.destroy()
      client.write(response.subarray(0, 27))
      client.end(response.subarray(27))
    })
  })
  server.listen(socket)
  await once(server, 'listening')
  t.after(async () => {
    for (const client of peers) client.destroy()
    server.close()
    await once(server, 'close')
  })
  await io.chmod(socket, 0o660)
  const fresh = () => new ParticipantGpu(config, deployment, paths)
  const gpu = fresh()
  const submit = (message: JsonObject = run, operation: string = randomUUID(), instance = gpu,
    authorized: () => Promise<void> = allow, active = open) =>
    instance.submit(message, binding, operation, workspace, authorized, active)
  return { base, config, paths, peer, requests, fresh, gpu, submit, workspace, input, output,
    journal: path.join(runtimeDir, 'participant-gpu') }
}

test('recurrence32 accepts only exact resident operation 6 dimensions, references, word domain and bounded tiles', () => {
  assert.equal(recurrenceOutputSize(request), result.length)
  const change = (word: number, value: number) => { const data = Buffer.from(request); data.writeUInt32LE(value, 4 * word); return data }
  for (const [word, value] of [[0, 0], [2, 5], [3, 0], [3, 4194305], [4, 0], [4, 256], [5, 1], [6, 0], [6, 4097],
    [7, 0], [8, 0], [9, 0], [10, 1], [10, 0x80000000], [11, 0], [11, 65536], [12, 9], [13, 9],
    [14, 7], [14, 14], [15, 8], [16, 8], [17, 1]]) assert.throws(() => recurrenceOutputSize(change(word, value)))
  assert.throws(() => recurrenceOutputSize(request.subarray(0, request.length - 1)))
  assert.throws(() => recurrenceOutputSize(Buffer.concat([request, Buffer.of(0)])))
  const large = change(3, 4194304)
  large.writeUInt32LE(32768, 44)
  assert.equal(recurrenceOutputSize(large), 16777216)
  large.writeUInt32LE(32769, 44)
  assert.throws(() => recurrenceOutputSize(large))
  const unary = change(10, 0)
  unary.writeUInt32LE(12, 56)
  assert.equal(recurrenceOutputSize(unary), result.length)
  unary.writeUInt32LE(1, 64)
  assert.throws(() => recurrenceOutputSize(unary))
})

test('installed selection binds host, mission, sealed package and privileged socket before exposing the tile operation', async t => {
  const f = await fixture(t)
  assert.deepEqual(await f.gpu.usage({ state: 'invalid' }), {})
  const usage = await f.gpu.usage(installed)
  assert.equal((usage.recurrence32 as JsonObject).release, release)
  const uninstalled = new ParticipantGpu(f.config, { tools: async () => ({ state: 'invalid' }) }, f.paths)
  assert.equal((await f.submit(run, 'bad', uninstalled)).status, 'unavailable')
  await io.chmod(f.paths.socket, 0o666)
  assert.deepEqual(await f.gpu.usage(installed), {})
  await io.chmod(f.paths.socket, 0o660)
  await io.chmod(f.base, 0o777)
  assert.deepEqual(await f.gpu.usage(installed), {})
  await io.chmod(f.base, 0o700)
  for (const row of [{ host: 'c'.repeat(40), mission, release }, { host, mission: 'other', release },
    { host, mission, release, socket: f.paths.socket }, { host, mission, release: 0 }]) {
    await io.writeFile(f.paths.selection, JSON.stringify(row))
    assert.deepEqual(await f.gpu.usage(installed), {})
    assert.equal((await f.submit()).status, 'unavailable')
  }
  await io.writeFile(f.paths.selection, JSON.stringify({ host, mission, release: 'f'.repeat(64) }))
  assert.equal((await f.submit()).status, 'unavailable')
  await io.rename(f.paths.selection, f.paths.selection + '.other')
  await io.symlink(f.paths.selection + '.other', f.paths.selection)
  assert.deepEqual(await f.gpu.usage(installed), {})
  assert.equal(f.requests.length, 0)
})

test('launch, registered legacy and helper requests recover the same durable single-link output without relaunching', async t => {
  const f = await fixture(t)
  const got = await f.submit()
  const expected = { status: 'completed', job: got.job, release, input_sha256, output: plan.output,
    output_bytes: result.length, result_sha256: gpuDigest(result), acknowledged: true }
  assert.deepEqual(got, expected)
  assert.match(String(got.job), /^[0-9a-f]{64}$/)
  assert.deepEqual(f.requests.map(kind), [1, 3])
  const [sent, ack] = f.requests
  assert.equal(sent.toString('ascii', 0, 8), 'RHGPUT01')
  assert.equal(sent.readUInt32LE(12), request.length)
  assert.equal(sent.toString('hex', 16, 48), release)
  assert.equal(job(sent), got.job)
  assert.equal(sent.toString('hex', 80, 112), input_sha256)
  assert.deepEqual(sent.subarray(112, 144), Buffer.alloc(32))
  assert.deepEqual(sent.subarray(144), request)
  assert.equal(ack.length, 144)
  assert.equal(job(ack), got.job)
  assert.equal(ack.toString('hex', 112, 144), gpuDigest(result))
  assert.deepEqual(await io.readFile(f.output), result)
  for (const file of [f.input, f.output]) {
    const st = await io.lstat(file)
    assert.ok(st.isFile() && st.nlink === 1 && (st.mode & 0o777) === 0o600)
  }
  assert.deepEqual(await f.fresh().submit(legacy, { ...binding, nativeThreadId: 'helper' }, 'next', f.workspace, allow, open), got)
  const other = { ...binding, participantId: 'different' }
  assert.equal((await f.gpu.submit(run, other, 'x', f.workspace, allow, open)).status, 'invalid')
  assert.equal(f.requests.length, 2)
  await io.writeFile(f.output, Buffer.alloc(result.length))
  assert.equal((await f.submit()).status, 'unconfirmed')
  assert.equal(f.requests.length, 2)
})

test('a plan cannot substitute arbitrary paths, extra commands, another workspace or untrusted input', async t => {
  const f = await fixture(t)
  for (const row of [{ ...run, command: 'ignored' }, { ...legacy, plan: { ...legacy.plan, launch: false } },
    { ...run, action: 'register' }, { ...run, plan: { ...run.plan, argv: [] } },
    ...[{ input: '../' + plan.input }, { output: '/tmp/file' }, { release: '1' }, { input_sha256: 1 },
      { command: 'ignored' }].map(part => ({ action: 'launch', plan: { recurrence32: { ...plan, ...part } } }))]) {
    assert.equal((await f.submit(row)).status, 'invalid')
  }
  assert.equal((await f.gpu.submit(run, { ...binding, executionId: 'other' }, 'r', f.workspace, allow, open)).status, 'invalid')
  await io.chmod(f.workspace, 0o755)
  assert.equal((await f.submit()).status, 'invalid')
  await io.chmod(f.workspace, 0o700)
  const alias = path.join(f.base, 'alias')
  await io.link(f.input, alias)
  assert.equal((await f.submit()).status, 'invalid')
  await io.unlink(f.input)
  await io.symlink(alias, f.input)
  assert.equal((await f.submit()).status, 'invalid')
  await io.unlink(f.input)
  await io.writeFile(f.input, Buffer.alloc(request.length))
  assert.equal((await f.submit()).status, 'invalid')
  await io.truncate(f.input, 16777217)
  assert.equal((await f.submit()).status, 'invalid')
  await io.writeFile(f.input, request)
  await io.chmod(f.input, 0o600)
  await io.symlink(alias, f.output)
  assert.equal((await f.submit()).status, 'invalid')
  assert.deepEqual(await io.readFile(alias), request)
  await io.unlink(f.output)
  await io.writeFile(f.output, result)
  assert.equal((await f.submit()).status, 'invalid')
  await io.unlink(f.output)
  // A conflicting output is discovered after the journal directory is
  // opened. It must not leave a dispatch record or a pending result.
  assert.deepEqual(await io.readdir(f.journal), [])
  await io.rmdir(f.journal)
  await io.symlink(f.workspace, f.journal)
  assert.equal((await f.submit()).status, 'unavailable')
  assert.equal(f.requests.length, 0)
})

test('a held caller loses permission before dispatch or while waiting, and unrelated families remain free', async t => {
  const f = await fixture(t)
  assert.equal((await f.submit(run, 'held', f.gpu, allow, () => false)).status, 'unavailable')
  let grants = 0
  assert.equal((await f.submit(run, 'retired', f.gpu, async () => {
    if (++grants > 1) throw new Error('retired')
  })).status, 'unconfirmed')
  assert.equal(grants, 2)
  assert.equal(f.requests.length, 0)
  let started!: () => void
  const observed = new Promise<void>(resolve => { started = resolve })
  f.peer.respond = () => { started(); return undefined }
  let active = true
  const inFlight = f.submit(run, 'original', f.gpu, allow, () => active)
  await observed
  assert.equal((await f.submit()).reason, 'same_tile_in_progress')
  const caller = { ...binding, executionId: 'second', participantId: 'other' }
  const workspace = path.join(f.config.goalsRoot, 'participant-second')
  await io.mkdir(workspace, { mode: 0o700 })
  await io.writeFile(path.join(workspace, plan.input), request, { mode: 0o600 })
  f.peer.respond = reply
  const other = await f.gpu.submit(run, caller, 'other', workspace, allow, open)
  assert.equal(other.status, 'completed')
  active = false
  const lost = await inFlight
  assert.equal(lost.status, 'unconfirmed')
  assert.notEqual(lost.job, other.job)
  const resumed = await f.submit(legacy, 'new-turn', f.fresh())
  assert.equal(resumed.status, 'completed')
  assert.equal(lost.job, resumed.job)
  assert.deepEqual(f.requests.map(kind), [1, 1, 3, 1, 3])
})

test('a disconnect, malformed frame or unsettled physical original always preserves the exact attempt', async t => {
  const f = await fixture(t)
  const bad = (offset: number) => (frame: Buffer) => {
    const data = reply(frame)
    data[offset] ^= 1
    return data
  }
  const cases: typeof f.peer.respond[] = [() => null, frame => reply(frame, 4), frame => reply(frame, 3),
    bad(0), bad(8), bad(12), bad(16), bad(48), bad(80), bad(112), bad(144),
    frame => reply(frame, 1, words(4, 7, 10, 97)),
    frame => reply(frame).subarray(0, 130), frame => Buffer.concat([reply(frame), Buffer.of(1)])]
  for (const response of cases) {
    f.peer.respond = response
    const outcome = await f.submit(run, randomUUID(), f.fresh())
    assert.equal(outcome.status, 'unconfirmed')
    assert.equal(outcome.job, job(f.requests[0]))
    await assert.rejects(io.stat(f.output), { code: 'ENOENT' })
  }
  f.peer.respond = frame => kind(frame) === 3 ? null : reply(frame)
  const receipt = await f.submit()
  assert.equal(receipt.status, 'completed')
  assert.equal(receipt.acknowledged, false)
  f.peer.respond = reply
  const recovered = await f.submit(run, 'retry-ack', f.fresh())
  assert.deepEqual(recovered, { ...receipt, acknowledged: true })
  assert.deepEqual(f.requests.map(kind), [...Array(cases.length + 1).fill(1), 3, 3])
  assert.equal(new Set(f.requests.map(job)).size, 1)
})

test('only a verified pre-execution deferral and another explicit call permit a new attempt', async t => {
  const f = await fixture(t)
  f.peer.respond = frame => reply(frame, 2)
  const first = await f.submit(run, 'first')
  assert.equal(first.status, 'deferred')
  assert.deepEqual(await f.submit(run, 'first', f.fresh()), first)
  assert.equal(f.requests.length, 1)
  f.peer.respond = frame => reply(frame, 5)
  const failed = await f.submit(legacy, 'second', f.fresh())
  assert.equal(failed.status, 'failed')
  assert.notEqual(failed.job, first.job)
  assert.deepEqual(await f.submit(run, 'third', f.fresh()), failed)
  assert.equal(f.requests.length, 2)
  const archived = JSON.parse(await io.readFile(path.join(f.journal, first.job + '.deferred'), 'utf8'))
  assert.equal(archived.job, first.job)
  assert.equal(archived.state, 'deferred')
})

test('a cancelled publication retains the verified staged bytes and recovers both sides of the no-clobber link', async t => {
  const f = await fixture(t)
  let grants = 0
  const held = await f.submit(run, 'start', f.gpu, async () => {
    if (++grants === 3) throw new Error('maintenance')
  })
  assert.equal(held.status, 'unconfirmed')
  assert.deepEqual(f.requests.map(kind), [1])
  const staged = (await io.readdir(f.journal)).find(name => name.endsWith('.result'))!
  const source = path.join(f.journal, staged)
  assert.deepEqual(await io.readFile(source), result)
  await io.writeFile(f.output, result)
  assert.equal((await f.submit(run, 'conflict', f.fresh())).status, 'unconfirmed')
  await io.unlink(f.output)
  await io.link(source, f.output)
  assert.equal((await io.lstat(source)).nlink, 2)
  const resumed = await f.submit(run, 'rerun', f.fresh())
  assert.equal(resumed.job, held.job)
  assert.equal(resumed.acknowledged, true)
  assert.equal((await io.lstat(f.output)).nlink, 1)
  assert.deepEqual(f.requests.map(kind), [1, 3])
})

test('timeouts remain uncertain and a malformed or wrong result ack is not confirmation', async t => {
  const f = await fixture(t)
  const pin = { release, job: 'c'.repeat(64), input_sha256, output_bytes: result.length }
  f.peer.respond = () => undefined
  await assert.rejects(exchangeTile(f.paths.socket, pin, { kind: 2 }, allow, 100), /deadline/)
  f.peer.respond = frame => reply(frame, 3, words(17))
  await assert.rejects(exchangeTile(f.paths.socket, pin, { kind: 3, result_sha256: gpuDigest(result) }, allow), /frame/)
  f.peer.respond = frame => reply(frame, 6)
  assert.equal((await f.submit()).status, 'invalid')
  assert.equal((await f.submit()).status, 'invalid')
  assert.equal(f.requests.filter(frame => kind(frame) === 1).length, 1)
})

test('a workspace moved under the caller cannot publish into a replacement or send an ack', async t => {
  const f = await fixture(t)
  const old = f.workspace + '.old'
  let grants = 0
  const lost = await f.submit(run, 'original', f.gpu, async () => {
    if (++grants === 2) {
      await io.rename(f.workspace, old)
      await io.mkdir(f.workspace, { mode: 0o700 })
      await io.writeFile(f.input, request, { mode: 0o600 })
    }
  })
  assert.equal(lost.status, 'unconfirmed')
  assert.ok(f.requests.every(frame => kind(frame) === 1))
  assert.equal((await f.submit(run, 'replacement', f.fresh())).status, 'unavailable')
  for (const root of [f.workspace, old]) await assert.rejects(io.lstat(path.join(root, plan.output)), { code: 'ENOENT' })
  await io.rename(f.workspace, old + '.replacement')
  await io.rename(old, f.workspace)
  const restored = await f.submit(legacy, 'restored', f.fresh())
  assert.equal(restored.status, 'completed')
  assert.equal(restored.job, lost.job)
})

test('standalone Host never selects a physical accelerator', async t => {
  const f = await fixture(t)
  const local = new ParticipantGpu(f.config, new CalculationDeployment())
  assert.deepEqual(await local.usage(installed), {})
  assert.equal((await f.submit(run, 'portable', local)).status, 'unavailable')
  assert.equal(f.requests.length, 0)
})
