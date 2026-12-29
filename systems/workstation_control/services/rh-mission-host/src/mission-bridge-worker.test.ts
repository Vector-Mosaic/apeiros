import assert from 'node:assert/strict'
import type { ChildProcessWithoutNullStreams } from 'node:child_process'
import { EventEmitter } from 'node:events'
import os from 'node:os'
import path from 'node:path'
import { PassThrough, Writable } from 'node:stream'
import test from 'node:test'

import {
  ForkedMissionBridgeWorker,
  MissionWalLifetime,
  type BridgeCommandOptions,
  type BridgeCommandResult,
  type MissionBridgeConfig,
} from './mission-bridge.js'

const A = '11111111-1111-4111-8111-111111111111'
const B = '22222222-2222-4222-8222-222222222222'
const C = '33333333-3333-4333-8333-333333333333'
const ordinalFor = (id: string) => {
  const ordinal = [A, B, C].indexOf(id) + 1
  assert.ok(ordinal > 0, 'unknown fixture invocation identity')
  return ordinal
}
const tick = () => new Promise<void>((resolve) => setImmediate(resolve))
type Frame = Record<string, unknown>
type WorkerSpawn = NonNullable<ConstructorParameters<typeof ForkedMissionBridgeWorker>[1]>

// No file or subprocess is created. The fake owns both pipe directions and
// makes transport completion distinct from the parent process closing.
class FakeWorkerChild extends EventEmitter {
  readonly stdout = new PassThrough()
  readonly stderr = new PassThrough()
  readonly frames: Frame[] = []
  readonly killSignals: Array<NodeJS.Signals | number | undefined> = []
  killed = false
  readonly pid = 123456
  exitCode: number | null = null
  signalCode: NodeJS.Signals | null = null
  failWrites = false
  autoReapOnInputClose = true
  private input = ''
  private ended = false
  private exited = false
  readonly stdin = new Writable({
    write: (chunk, _encoding, callback) => {
      if (this.failWrites) {
        callback(new Error('fixture worker stdin failed'))
        return
      }
      this.input += Buffer.isBuffer(chunk) ? chunk.toString('utf8') : String(chunk)
      for (;;) {
        const newline = this.input.indexOf('\n')
        if (newline < 0) break
        this.frames.push(JSON.parse(this.input.slice(0, newline)) as Frame)
        this.input = this.input.slice(newline + 1)
      }
      callback()
    },
  })
  constructor() {
    super()
    const reapAfterInputClose = () => {
      // A protocol/pipe failure closes the supervisor's input; the real
      // supervisor terminates and reaps its children before closing itself.
      // Normal close remains under test control so exit and close stay distinct.
      if (this.autoReapOnInputClose && this.frames.at(-1)?.type !== 'close') {
        queueMicrotask(() => this.finish(1))
      }
    }
    this.stdin.on('finish', reapAfterInputClose)
    this.stdin.on('close', reapAfterInputClose)
  }
  kill(signal?: NodeJS.Signals | number): boolean {
    this.killed = true
    this.killSignals.push(signal)
    // The supervisor must own child reaping; tests check that no transport
    // cancellation or protocol failure reaches this direct-kill fallback.
    queueMicrotask(() => this.finish(null, typeof signal === 'string' ? signal : 'SIGTERM'))
    return true
  }
  send(frame: Frame): void {
    this.stdout.write(Buffer.from(`${JSON.stringify(frame)}\n`, 'utf8'))
  }
  exitOnly(code: number | null = 0, signal: NodeJS.Signals | null = null): void {
    if (this.exited) return
    this.exited = true
    this.exitCode = code
    this.signalCode = signal
    this.emit('exit', code, signal)
  }
  finish(code: number | null = 0, signal: NodeJS.Signals | null = null): void {
    if (this.ended) return
    this.ended = true
    this.stdout.end()
    this.stderr.end()
    this.exitOnly(code, signal)
    this.emit('close', code, signal)
  }
}

function workerConfig(): MissionBridgeConfig {
  const root = path.resolve(os.tmpdir(), `rh-fork-worker-fixture-${process.pid}`)
  return {
    repoRoot: path.join(root, 'release'), releaseSha: 'a'.repeat(40),
    missionWorkspaceRoot: path.join(root, 'workspace'), runtimeDir: path.join(root, 'runtime'),
    codexHome: path.join(root, 'codex-home'), pythonPath: path.join(root, 'python'),
    codexCliPath: path.join(root, 'codex'),
    missionScriptPath: path.join(root, 'release', 'scripts', 'tools', 'rh_mission.py'),
    projectId: 'project.rh', missionId: 'mission.rh', pollIntervalMs: 2000,
    permissionProfileId: 'rh-host-boundary.1', trustedMcpServerIds: [], trustedAppIds: [],
  }
}

test('WAL attachment uses a private process, no requests and collected EOF retirement before replacement', async () => {
  const config = workerConfig()
  const children: FakeWorkerChild[] = []
  const spawns: Array<Parameters<WorkerSpawn>> = []
  const wal = new MissionWalLifetime(config, (...args) => {
    spawns.push(args)
    const child = new FakeWorkerChild()
    child.autoReapOnInputClose = false
    children.push(child)
    return child as unknown as ChildProcessWithoutNullStreams
  })
  await wal.setActive(false)
  assert.equal(wal.status().state, 'off')
  await wal.setActive(true)
  await wal.setActive(true)
  assert.equal(spawns.length, 1)
  const [python, args, options] = spawns[0]!
  assert.equal(python, config.pythonPath)
  assert.deepEqual(args, [config.missionScriptPath, 'host-wal-lifetime',
    '--workspace-root', config.missionWorkspaceRoot, '--project-id', config.projectId,
    '--mission-id', config.missionId, '--parent-pid', String(process.pid), '--format', 'json'])
  assert.equal(options.shell, false)
  assert.deepEqual(options.stdio, ['pipe', 'pipe', 'pipe'])
  assert.ok(Object.keys(options.env).every(key =>
    ['PATH', 'PYTHONUTF8', 'PYTHONDONTWRITEBYTECODE', 'VECTOR_MOSAIC_GUEST_LAUNCH_CONTEXT', 'INVOCATION_ID'].includes(key)))
  const first = children[0]!
  assert.equal(wal.status().state, 'opening')
  first.stdout.write('R')
  assert.equal(wal.status().state, 'idle')
  assert.equal(typeof wal.status().last_open_ms, 'number')
  let retired = false
  const retirement = wal.setActive(false).then(() => { retired = true })
  assert.equal(first.stdin.writableEnded, true)
  assert.equal(wal.status().state, 'retiring')
  first.exitOnly()
  await wal.setActive(true)
  await tick()
  assert.equal(retired, false)
  assert.equal(children.length, 1)
  first.finish()
  await retirement
  assert.deepEqual(first.frames, [])
  assert.deepEqual(first.killSignals, [])
  assert.equal(typeof wal.status().last_retire_ms, 'number')
  assert.equal(children.length, 2)
  // A pause during startup doesn't need a readiness message.
  const stopping = wal.setActive(false)
  children[1]!.finish()
  await stopping
  assert.equal(wal.status().state, 'off')
  assert.equal(wal.status().failures, 0)
})

test('optional WAL failures are supervised separately and never poison a serving worker', async () => {
  const { ready, close, child, run } = fixture()
  await ready()
  const walChild = new FakeWorkerChild()
  let attempts = 0
  const wal = new MissionWalLifetime(workerConfig(), () => {
    if (++attempts === 1) throw new Error('optional spawn refused')
    return walChild as unknown as ChildProcessWithoutNullStreams
  })
  await wal.setActive(true)
  assert.equal(wal.status().state, 'unavailable')
  assert.equal(wal.status().last_failure, 'launch')
  await wal.setActive(true)
  assert.equal(attempts, 1)
  await wal.setActive(false)
  await wal.setActive(true)
  walChild.stdout.write('R')
  const running = run(A)
  await tick()
  walChild.finish(null, 'SIGKILL')
  assert.equal(wal.status().failures, 2)
  assert.equal(wal.status().last_failure, 'lost')
  assert.equal(wal.status().state, 'unavailable')
  await wal.setActive(false)
  assert.equal(wal.status().state, 'off')
  assert.deepEqual(child.killSignals, [])
  child.send(complete(A))
  assert.equal((await running).exitCode, 0)
  await close()
})

function fixture() {
  const config = workerConfig()
  const child = new FakeWorkerChild()
  const spawns: Array<{ executable: string; args: readonly string[]; options: unknown }> = []
  const spawnWorker: WorkerSpawn = (executable, args, options) => {
    spawns.push({ executable, args: [...args], options })
    return child as unknown as ChildProcessWithoutNullStreams
  }
  const worker = new ForkedMissionBridgeWorker(config, spawnWorker)
  const paths = (id: string) => ({
    requestPath: path.join(config.runtimeDir, `mission-bridge-request.${process.pid}.${id}.json`),
    responsePath: path.join(config.runtimeDir, `mission-bridge-response.${process.pid}.${id}.json`),
  })
  const options = (ordinary = new AbortController(), force = new AbortController()): BridgeCommandOptions => ({
      cwd: config.repoRoot, encoding: 'utf8', env: { PATH: '/usr/bin:/bin', PYTHONUTF8: '1' },
      shell: false, windowsHide: true, signal: ordinary.signal, forceSignal: force.signal,
  })
  const run = (id: string, ordinary = new AbortController(), force = new AbortController()) => {
    const selected = paths(id)
    return worker.run(selected.requestPath, selected.responsePath, options(ordinary, force))
  }
  const preparePack = (id: string, ordinary = new AbortController()) => {
    const selected = paths(id)
    return worker.start(selected.requestPath, selected.responsePath, options(ordinary),
      false, undefined, undefined, undefined, true)
  }
  const ready = async () => {
    await tick()
    assert.equal(spawns.length, 1)
    child.send({ type: 'ready' })
    await tick()
  }
  const close = async () => {
    const closing = worker.close()
    await tick()
    child.finish()
    await closing
  }
  return { config, child, worker, spawns, paths, options, run, preparePack, ready, close }
}

function complete(id: string, overrides: Frame = {}): Frame {
  return { type: 'complete', id, ordinal: ordinalFor(id), code: 0, signal: null, stdout: '', stderr: '', stderrTruncated: false, ...overrides }
}

test('Forked bridge forwards only a distinct archive explicitly enrolled for this project', async t => {
  const keys = ['RH_RESEARCH_DISCOVERY_SOCKET', 'RESEARCH_SHARED_LIBRARY_SOCKET',
    'RESEARCH_ARCHIVE_SOCKET', 'RESEARCH_ARCHIVE_TARGET_PROJECT_ID']
  for (const key of keys) {
    const previous = process.env[key]
    t.after(() => {
      if (previous === undefined) delete process.env[key]
      else process.env[key] = previous
    })
  }
  process.env.RH_RESEARCH_DISCOVERY_SOCKET = '/run/project.sock'
  process.env.RESEARCH_SHARED_LIBRARY_SOCKET = '/run/library.sock'
  const archive = '/run/mission-archive.sock'
  for (const [socket, target, enabled] of [
    [archive, 'project.rh', true], [undefined, 'project.rh', false],
    [archive, 'project.other', false], [archive, undefined, false],
    ['relative.sock', 'project.rh', false], ['/run/../other.sock', 'project.rh', false],
    ['/run/project.sock', 'project.rh', false], ['/run/library.sock', 'project.rh', false],
    ['/' + 'x'.repeat(107), 'project.rh', false],
  ] as const) {
    if (socket === undefined) delete process.env.RESEARCH_ARCHIVE_SOCKET
    else process.env.RESEARCH_ARCHIVE_SOCKET = socket
    if (target === undefined) delete process.env.RESEARCH_ARCHIVE_TARGET_PROJECT_ID
    else process.env.RESEARCH_ARCHIVE_TARGET_PROJECT_ID = target
    const f = fixture()
    await f.ready()
    try {
      const { env } = f.spawns[0]!.options as Parameters<WorkerSpawn>[2]
      assert.equal(env.RH_RESEARCH_DISCOVERY_SOCKET, '/run/project.sock')
      assert.equal(env.RESEARCH_SHARED_LIBRARY_SOCKET, '/run/library.sock')
      assert.equal(env.RESEARCH_ARCHIVE_SOCKET, enabled ? archive : undefined)
      assert.equal('RESEARCH_ARCHIVE_TARGET_PROJECT_ID' in env, false)
    } finally {
      await f.close()
    }
  }
})

test('File pack readiness transfers a single admission decision while the worker retains the child', async () => {
  const f = fixture()
  await f.ready()
  const first = await f.preparePack(A)
  const second = await f.preparePack(B)
  assert.deepEqual(f.child.frames, [
    { type: 'invoke', id: A, ordinal: 1, ...f.paths(A), deferPack: true },
    { type: 'invoke', id: B, ordinal: 2, ...f.paths(B), deferPack: true },
  ])
  f.child.send({ type: 'pack_ready', id: B, ordinal: 2 })
  f.child.send({ type: 'pack_ready', id: A, ordinal: 1 })
  const a = await first.response
  const b = await second.response
  if (a.kind !== 'pack_ready' || b.kind !== 'pack_ready') assert.fail('Missing private admission')
  let reaped = false
  const terminal = second.terminal.then(result => { reaped = true; return result })
  b.release(true)
  a.release(false)
  assert.throws(() => a.release(true), /already decided/)
  await tick()
  assert.deepEqual(f.child.frames.slice(2), [
    { type: 'pack_decision', id: B, ordinal: 2, allowed: true },
    { type: 'pack_decision', id: A, ordinal: 1, allowed: false },
  ])
  assert.equal(reaped, false)
  f.child.send(complete(B))
  f.child.send(complete(A))
  assert.equal((await terminal).exitCode, 0)
  await first.terminal
  const early = await f.preparePack(C)
  f.child.send(complete(C, { code: 1 }))
  assert.deepEqual(await early.response, { kind: 'terminal', result: await early.terminal })
  await f.close()
})

test('A queued pack decision cannot admit a cancelled child or transfer to a new ordinal', async () => {
  const f = fixture()
  await f.ready()
  const ordinary = new AbortController()
  const first = await f.preparePack(A, ordinary)
  f.child.send({ type: 'pack_ready', id: A, ordinal: 1 })
  const a = await first.response
  if (a.kind !== 'pack_ready') assert.fail('Missing admission before cancellation')
  ordinary.abort()
  a.release(true)
  assert.deepEqual(f.child.frames.at(-1), { type: 'signal', id: A, ordinal: 1, signal: 'SIGTERM' })
  f.child.send(complete(A, { code: null, signal: 'SIGTERM' }))
  assert.equal((await first.terminal).terminationSignal, 'SIGTERM')
  const second = await f.preparePack(B)
  f.child.send({ type: 'pack_ready', id: B, ordinal: 2 })
  const stale = await second.response
  if (stale.kind !== 'pack_ready') assert.fail('Missing admission before exit')
  f.child.send(complete(B, { code: 1 }))
  await second.terminal
  const reused = await f.preparePack(B)
  stale.release(true)
  assert.equal(f.child.frames.filter(frame => frame.type === 'pack_decision').length, 0)
  f.child.send(complete(B, { ordinal: 3 }))
  await reused.terminal
  await f.close()
})

test('Pack milestones require the correct invocation and cannot be repeated or combined with checkpoints', async () => {
  const f = fixture()
  const selected = f.paths(A)
  await f.ready()
  await assert.rejects(f.worker.start(selected.requestPath, selected.responsePath, f.options(),
    true, undefined, undefined, undefined, true), /early response/)
  assert.equal(f.child.frames.length, 0)
  const pending = await f.preparePack(A)
  f.child.send({ type: 'pack_ready', id: A, ordinal: 1 })
  const decision = await pending.response
  if (decision.kind !== 'pack_ready') assert.fail('Missing requested milestone')
  f.child.send({ type: 'pack_ready', id: A, ordinal: 1 })
  await assert.rejects(pending.terminal)
  decision.release(true)
  assert.equal(f.child.frames.filter(frame => frame.type === 'pack_decision').length, 0)
  await assert.rejects(f.worker.close())
})

test('Forked Mission bridge worker reuses one ready parent and dispatches concurrent IDs without a completion queue', async () => {
  const f = fixture()
  const first = f.run(A)
  const second = f.run(B)
  await tick()
  assert.deepEqual(f.child.frames, [])
  await f.ready()
  assert.deepEqual(f.child.frames, [
    { type: 'invoke', id: A, ordinal: 1, ...f.paths(A) },
    { type: 'invoke', id: B, ordinal: 2, ...f.paths(B) },
  ])
  const spawnOptions = f.spawns[0]!.options as Record<string, unknown>
  assert.equal(f.spawns[0]!.executable, f.config.pythonPath)
  assert.equal(spawnOptions.shell, false)
  assert.equal(spawnOptions.windowsHide, true)
  assert.deepEqual(spawnOptions.stdio, ['pipe', 'pipe', 'pipe'])
  f.child.send(complete(B, { code: 23, stderr: 'owner rejected', stderrTruncated: true }))
  assert.deepEqual(await second, { exitCode: 23, terminationSignal: null, stdout: '', stderr: 'owner rejected', stderrTruncated: true })
  f.child.send(complete(A))
  assert.deepEqual(await first, { exitCode: 0, terminationSignal: null, stdout: '', stderr: '', stderrTruncated: false })
  const third = f.run(C)
  await tick()
  assert.equal(f.spawns.length, 1)
  assert.deepEqual(f.child.frames.at(-1), { type: 'invoke', id: C, ordinal: 3, ...f.paths(C) })
  f.child.send(complete(C))
  await third
  await f.close()
})

test('Forked Mission bridge worker rechecks admission after ready without allocating or dispatching a rejected call', async () => {
  const f = fixture()
  const ordinary = new AbortController()
  const force = new AbortController()
  const selected = f.paths(A)
  const fatal = new Error('fixture finalizer failed before worker ready')
  let failure: Error | null = null
  let admissions = 0
  const access = f.worker as unknown as { pending: Map<string, unknown>; lastOrdinal: number }
  const rejected = assert.rejects(f.worker.start(selected.requestPath, selected.responsePath,
    f.options(ordinary, force), false, undefined, () => {
      admissions += 1
      if (failure !== null) throw failure
    }), (error: unknown) => error === fatal)
  await tick()
  assert.equal(admissions, 0)
  assert.equal(access.pending.size, 0)
  assert.equal(access.lastOrdinal, 0)
  assert.deepEqual(f.child.frames, [])
  failure = fatal
  await f.ready()
  await rejected
  assert.equal(admissions, 1)
  assert.equal(access.pending.size, 0)
  assert.equal(access.lastOrdinal, 0)
  ordinary.abort('operator_stop')
  force.abort('explicit_force_stop')
  await tick()
  assert.deepEqual(f.child.frames, [], 'rejected admission must install no signal route or invoke frame')
  const closing = f.worker.close()
  await tick()
  assert.deepEqual(f.child.frames, [{ type: 'close' }])
  assert.equal(f.child.stdin.writableEnded, true)
  f.child.finish()
  await closing
  assert.deepEqual(f.child.killSignals, [])
  assert.equal(f.spawns.length, 1)
})

test('Forked Mission bridge worker targets ordinary and force cancellation to the exact active ID', async () => {
  const f = fixture()
  const ordinary = new AbortController()
  const force = new AbortController()
  const otherOrdinary = new AbortController()
  const first = f.run(A, ordinary, force)
  const second = f.run(B, otherOrdinary)
  await f.ready()
  ordinary.abort('operator_stop')
  force.abort('explicit_force_stop')
  await tick()
  assert.deepEqual(f.child.frames.filter((frame) => frame.type === 'signal'), [
    { type: 'signal', id: A, ordinal: 1, signal: 'SIGTERM' },
    { type: 'signal', id: A, ordinal: 1, signal: 'SIGUSR2' },
  ])
  assert.deepEqual(f.child.killSignals, [])
  f.child.send(complete(A, { code: null, signal: 'SIGUSR2' }))
  assert.equal((await first).terminationSignal, 'SIGUSR2')
  f.child.send(complete(B))
  await second
  const before = f.child.frames.length
  otherOrdinary.abort('already completed')
  await tick()
  assert.equal(f.child.frames.length, before, 'settled call must detach its abort listener')
  await f.close()
})

test('Forked Mission bridge worker close stops admission, requests graceful child drain and waits for actual parent close', async () => {
  const f = fixture()
  const pending = f.run(A)
  await f.ready()
  let settled = false
  const closing = f.worker.close().then(() => { settled = true })
  await assert.rejects(f.run(B))
  await tick()
  assert.equal(settled, false)
  assert.deepEqual(f.child.frames.at(-1), { type: 'close' })
  assert.equal(f.child.stdin.writableEnded, true)
  assert.deepEqual(f.child.killSignals, [])
  f.child.send(complete(A, { code: null, signal: 'SIGTERM' }))
  assert.equal((await pending).terminationSignal, 'SIGTERM')
  await tick()
  assert.deepEqual(f.child.frames.at(-1), { type: 'close' })
  assert.equal(settled, false, 'a sent close request is not a collected process exit')
  const closingAgain = f.worker.close()
  f.child.exitOnly()
  await tick()
  assert.equal(settled, false, 'exit alone does not prove stdio and process close have drained')
  f.child.finish()
  await Promise.all([closing, closingAgain])
  assert.equal(f.child.frames.filter((frame) => frame.type === 'close').length, 1)
  await assert.rejects(f.run(C))
  assert.equal(f.spawns.length, 1)
})

test('Forked Mission bridge worker protocol failure waits for supervisor reaping before rejecting active calls', async () => {
  const f = fixture()
  f.child.autoReapOnInputClose = false
  let rejected = false
  const outcome = assert.rejects(f.run(A)).then(() => { rejected = true })
  await f.ready()
  f.child.send({ type: 'unexpected' })
  await tick()
  assert.equal(f.child.stdin.writableEnded, true)
  assert.equal(rejected, false, 'a protocol failure cannot release the owner before child reaping')
  assert.deepEqual(f.child.killSignals, [])
  f.child.exitOnly(1)
  await tick()
  assert.equal(rejected, false, 'process exit is not drained stdio close')
  f.child.finish(1)
  await outcome
  await assert.rejects(f.worker.close())
  await assert.rejects(f.run(B))
  assert.equal(f.spawns.length, 1)
})

test('Forked Mission bridge worker retains an early-response child until its exact terminal and close', async () => {
  const f = fixture()
  const force = new AbortController()
  const selected = f.paths(A)
  const starting = f.worker.start(selected.requestPath, selected.responsePath, f.options(new AbortController(), force), true)
  await f.ready()
  const invocation = await starting
  let terminalSettled = false
  const terminal = invocation.terminal.then((result) => { terminalSettled = true; return result })
  f.child.send({ type: 'response', id: A, ordinal: 1 })
  assert.deepEqual(await invocation.response, { kind: 'response' })
  await tick()
  assert.equal(terminalSettled, false, 'response publication does not reap the acquired checkpoint child')
  force.abort('explicit_force_stop')
  await tick()
  assert.deepEqual(f.child.frames.at(-1), { type: 'signal', id: A, ordinal: 1, signal: 'SIGUSR2' })
  let closed = false
  const closing = f.worker.close().then(() => { closed = true })
  await tick()
  assert.deepEqual(f.child.frames.at(-1), { type: 'close' })
  assert.equal(closed, false)
  assert.equal(terminalSettled, false)
  f.child.send(complete(A, { code: null, signal: 'SIGUSR2' }))
  assert.equal((await terminal).terminationSignal, 'SIGUSR2')
  assert.equal(closed, false)
  assert.deepEqual(f.child.killSignals, [])
  f.child.finish()
  await closing
  assert.equal(f.spawns.length, 1)
})

test('Forked Mission bridge worker accepts fragmented UTF8 and multiple complete frames in one chunk', async () => {
  const f = fixture()
  const first = f.run(A)
  const second = f.run(B)
  await f.ready()
  const encoded = Buffer.from(`${JSON.stringify(complete(A, { stderr: 'caf\u00e9 \u03bb' }))}\n${JSON.stringify(complete(B))}\n`)
  const split = encoded.indexOf(Buffer.from('\u00e9')) + 1
  f.child.stdout.write(encoded.subarray(0, split))
  f.child.stdout.write(encoded.subarray(split))
  assert.equal((await first).stderr, 'caf\u00e9 \u03bb')
  assert.equal((await second).exitCode, 0)
  await f.close()
})

test('Forked Mission bridge worker rejects malformed completion frames, poisons the parent and never replays', async (t) => {
  const invalid: Array<[string, (id: string) => unknown]> = [
    ['unknown ID', () => complete(C)],
    ['active ID with another invocation ordinal', (id) => complete(id, { ordinal: 2 })],
    ['extra field', (id) => complete(id, { extra: true })],
    ['nonempty stdout', (id) => complete(id, { stdout: 'scientific bytes are file-only' })],
    ['noninteger code', (id) => complete(id, { code: 0.5 })],
    ['negative code', (id) => complete(id, { code: -1 })],
    ['oversized code', (id) => complete(id, { code: 256 })],
    ['string code', (id) => complete(id, { code: '0' })],
    ['unknown signal', (id) => complete(id, { code: null, signal: 'SIG_NOT_REAL' })],
    ['both terminal causes', (id) => complete(id, { signal: 'SIGTERM' })],
    ['neither terminal cause', (id) => complete(id, { code: null })],
    ['nonstring stderr', (id) => complete(id, { stderr: null })],
    ['nonboolean truncation', (id) => complete(id, { stderrTruncated: 0 })],
    ['missing field', (id) => { const value = complete(id); delete value.stderr; return value }],
    ['duplicate ready', () => ({ type: 'ready' })],
    ['unknown frame type', () => ({ type: 'unrecognized' })],
    ['early response without explicit admission', (id) => ({ type: 'response', id, ordinal: ordinalFor(id) })],
    ['unrequested file pack admission', (id) => ({ type: 'pack_ready', id, ordinal: ordinalFor(id) })],
    ['not an object', () => []],
  ]
  for (const [name, value] of invalid) await t.test(name, async () => {
    const f = fixture()
    const rejected = Promise.all([assert.rejects(f.run(A)), assert.rejects(f.run(B))])
    await f.ready()
    f.child.stdout.write(`${JSON.stringify(value(A))}\n`)
    await rejected
    await assert.rejects(f.run(C))
    await assert.rejects(f.worker.close())
    assert.equal(f.spawns.length, 1)
    assert.equal(f.child.frames.filter((frame) => frame.type === 'invoke').length, 2)
  })
})

test('Forked Mission bridge worker rejects a duplicate terminal ID without changing its first delivered result', async () => {
  const f = fixture()
  const first = f.run(A)
  const secondRejected = assert.rejects(f.run(B))
  await f.ready()
  f.child.send(complete(A))
  const earned: BridgeCommandResult = await first
  f.child.send(complete(A, { code: 17 }))
  await secondRejected
  assert.equal(earned.exitCode, 0)
  await assert.rejects(f.run(C))
  await assert.rejects(f.worker.close())
  assert.equal(f.spawns.length, 1)
})

test('Forked Mission bridge worker rejects malformed UTF8, byte-oversized frames and partial EOF', async (t) => {
  const cases: Array<[string, (child: FakeWorkerChild) => void]> = [
    ['invalid JSON', (child) => { child.stdout.write('{broken}\n') }],
    ['invalid UTF8 inside otherwise valid JSON', (child) => {
      const frame = Buffer.from(`${JSON.stringify(complete(A, { stderr: 'x' }))}\n`)
      const byte = frame.indexOf(Buffer.from('"stderr":"x"')) + Buffer.byteLength('"stderr":"')
      frame[byte] = 0xff
      child.stdout.write(frame)
    }],
    ['oversized complete frame in bytes', (child) => {
      child.send(complete(A, { stderr: '\u00e9'.repeat(128 * 1024) }))
    }],
    ['oversized unterminated frame', (child) => { child.stdout.write(Buffer.alloc(256 * 1024 + 1, 0x78)) }],
    ['partial EOF', (child) => { child.stdout.end('{"type":"complete"'); child.finish() }],
    ['stdout EOF while the parent is still live', (child) => { child.stdout.end() }],
    ['EOF without completion', (child) => { child.finish() }],
  ]
  for (const [name, fail] of cases) await t.test(name, async () => {
    const f = fixture()
    const rejected = assert.rejects(f.run(A))
    await f.ready()
    fail(f.child)
    await rejected
    await assert.rejects(f.run(B))
    await assert.rejects(f.worker.close())
    assert.equal(f.spawns.length, 1)
  })
})

test('Forked Mission bridge worker rejects frames before ready and preserves startup failures without replay', async (t) => {
  for (const kind of ['complete before ready', 'invalid ready', 'spawn error'] as const) await t.test(kind, async () => {
    const f = fixture()
    const rejected = assert.rejects(f.run(A))
    await tick()
    if (kind === 'complete before ready') f.child.send(complete(A))
    else if (kind === 'invalid ready') f.child.send({ type: 'ready', extra: true })
    else f.child.emit('error', new Error('fixture worker spawn failed'))
    await rejected
    await assert.rejects(f.run(B))
    await assert.rejects(f.worker.close())
    assert.equal(f.spawns.length, 1)
    assert.deepEqual(f.child.frames.filter((frame) => frame.type === 'invoke'), [])
  })
})

test('Forked Mission bridge worker propagates pipe failure and nonzero close even when idle', async (t) => {
  await t.test('stdin write error', async () => {
    const f = fixture()
    const rejected = assert.rejects(f.run(A))
    f.child.failWrites = true
    await f.ready()
    await rejected
    await assert.rejects(f.worker.close())
    await assert.rejects(f.run(B))
    assert.equal(f.spawns.length, 1)
  })
  await t.test('nonzero shutdown after a successful call', async () => {
    const f = fixture()
    const pending = f.run(A)
    await f.ready()
    f.child.send(complete(A))
    assert.equal((await pending).exitCode, 0)
    const rejected = assert.rejects(f.worker.close())
    await tick()
    assert.deepEqual(f.child.frames.at(-1), { type: 'close' })
    f.child.finish(19)
    await rejected
    await assert.rejects(f.run(B))
    assert.equal(f.spawns.length, 1)
  })
})
