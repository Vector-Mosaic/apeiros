import { randomUUID } from 'node:crypto'
import fs, { constants as C, promises as io } from 'node:fs'
import path from 'node:path'
import type { MissionHostConfig } from './config.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { CalculationDeployment } from './participant-calculation-deployment.js'
import { GPU_TILE_BATCHES, GPU_TILE_BYTES, GPU_TILE_COST, exchangeTile, gpuDigest,
  gpuHex, recurrenceOutputSize, type TilePin } from './participant-gpu-wire.js'

type Config = Pick<MissionHostConfig, 'missionId' | 'releaseSha' | 'repoRoot' | 'goalsRoot' | 'runtimeDir'>
type Selection = { host: string; mission: string; release: string }
type Boundaries = { socket: string; selection: string; owner: number }
type Plan = { input: string; input_sha256: string; output: string; release: string }
type Attempt = TilePin & {
  schema: 1; key: string; execution: string; participant: string; thread: string; operation: string
  workspace: string; host: string; ordinal: number
  state: 'intent' | 'deferred' | 'failed' | 'rejected' | 'publishing' | 'delivered' | 'acknowledged'
  result_sha256?: string; inode?: string
}
const privateFlags = C.O_RDONLY | C.O_NOFOLLOW | C.O_NONBLOCK
const pathOf = (dir: io.FileHandle, leaf = '') => path.join('/proc/self/fd', String(dir.fd), leaf)
const absent = (error: unknown): boolean => (error as NodeJS.ErrnoException)?.code === 'ENOENT'
const inode = (st: fs.BigIntStats): string => String(st.dev) + '/' + String(st.ino)
function check(condition: unknown): asserts condition {
  if (!condition) throw new Error('calculation_gpu_binding_invalid')
}
function exact(value: unknown, names: string[]): value is JsonObject {
  return !!value && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name))
}
function planOf(request: JsonObject): Plan {
  check(exact(request, ['action', 'plan']))
  const p = request.plan
  check((request.action === 'launch' && exact(p, ['recurrence32']))
    || (request.action === 'register' && exact(p, ['recurrence32', 'launch']) && p.launch === true))
  const row = p.recurrence32
  check(exact(row, ['input', 'input_sha256', 'output', 'release']))
  const { input, input_sha256, output, release } = row
  check(typeof input === 'string' && typeof output === 'string'
    && gpuHex(input_sha256) && gpuHex(release) && input === 'gpu-' + input_sha256 + '.in'
    && output === 'gpu-' + input_sha256 + '.out')
  return { input, input_sha256, output, release }
}

async function stat(file: string): Promise<fs.BigIntStats | null> {
  try { return await io.lstat(file, { bigint: true }) }
  catch (error) { if (absent(error)) return null; throw error }
}

/** Use the actual descriptor, bound the read even on concurrent extension,
 * and reject links, devices and replacements at both ends of the read. */
async function read(file: string, canonical: string, owner: number, limit: number) {
  const handle = await io.open(file, privateFlags)
  try {
    const before = await handle.stat({ bigint: true })
    check(before.isFile() && before.nlink === 1n && Number(before.uid) === owner
      && !(before.mode & 0o022n) && before.size > 0n && before.size <= limit
      && await io.realpath(pathOf(handle)) === canonical)
    const bytes = Buffer.allocUnsafe(Number(before.size))
    let done = 0
    while (done < bytes.length) {
      const { bytesRead } = await handle.read(bytes, done, bytes.length - done, done)
      check(bytesRead > 0)
      done += bytesRead
    }
    const after = await io.lstat(file, { bigint: true })
    check(after.isFile() && after.nlink === 1n && inode(after) === inode(before)
      && after.ctimeNs === before.ctimeNs && after.size === before.size && await io.realpath(pathOf(handle)) === canonical)
    return { bytes, stat: after }
  } finally { await handle.close() }
}
async function protectedParent(file: string, owner: number, fixture: boolean) {
  for (let current = path.dirname(file); current !== '/'; current = path.dirname(current)) {
    const st = await io.lstat(current)
    const stickyFixture = fixture && st.uid === 0 && (st.mode & 0o1000) !== 0
    check(st.isDirectory() && (st.uid === owner || st.uid === 0) && (!(st.mode & 0o022) || stickyFixture))
  }
}
async function syncDir(dir: string) {
  const file = await io.open(dir, C.O_RDONLY | C.O_DIRECTORY | C.O_NOFOLLOW)
  try { await file.sync() } finally { await file.close() }
}
async function replace(file: string, bytes: Buffer | string) {
  const temp = file + '.' + randomUUID() + '.tmp'
  const handle = await io.open(temp, 'wx', 0o600)
  try {
    try { await handle.writeFile(bytes); await handle.sync() } finally { await handle.close() }
    await io.rename(temp, file)
    await syncDir(path.dirname(file))
  } catch (error) {
    await io.unlink(temp).catch(() => undefined)
    throw error
  }
}

const jobId = (key: string, ordinal: number) => gpuDigest(JSON.stringify(['rh-recurrence32-01', key, ordinal]))
const guidance = {
  unavailable: 'Check current calculation usage. Keep the original input and any receipts. A CPU trial can proceed independently.',
  invalid: 'Check the release, exact tile and private filenames. Use the installed accelerator guide. Never overwrite earlier output.',
  failed: 'Keep the attempted input, job and receipt. Investigate this failure or use another checked method.',
  unconfirmed: 'Preserve the original files. Repeat this exact request to reconcile the same job. An interruption is not a failed calculation.',
  deferred: 'Capacity declined this attempt before execution. A later explicit identical request can try again. Do not busy-poll.',
}
const problem = (status: keyof typeof guidance, reason: string, pin?: TilePin): JsonObject => ({
  status, reason, guidance: guidance[status], ...(pin ? { job: pin.job, input_sha256: pin.input_sha256, release: pin.release } : {}),
})

/** A single finite numerical tile is an admitted tool call, never a native
 * shell launch. The ordinary Host runtime lock owns the journal. Requests in
 * the same workspace for the same tile share one attempt across helpers and
 * restarts. No wait or hold is added to other work. */
export class ParticipantGpu {
  private readonly active = new Set<string>()
  // Only isolated tests provide socket and selection paths.
  constructor(private readonly config: Config, private readonly deployment: Pick<CalculationDeployment, 'tools'>,
    private readonly paths?: Boundaries) {}

  private async selected(): Promise<Selection | null> {
    try {
      if (process.platform !== 'linux' || !this.paths) return null
      const { selection, socket, owner } = this.paths
      const { releaseSha, missionId, repoRoot } = this.config
      check(/^[0-9a-f]{40}$/.test(releaseSha) && path.basename(repoRoot) === releaseSha)
      await Promise.all([selection, socket].map(file => protectedParent(file, owner, true)))
      const { bytes } = await read(selection, selection, owner, 4096)
      const row: unknown = JSON.parse(bytes.toString('utf8'))
      check(exact(row, ['host', 'mission', 'release']) && row.host === releaseSha && row.mission === missionId && gpuHex(row.release))
      const peer = await io.lstat(socket)
      check(peer.isSocket() && peer.nlink === 1 && peer.uid === owner && (peer.mode & 0o7777) === 0o660)
      await io.access(socket, C.W_OK)
      return { host: releaseSha, mission: missionId, release: row.release }
    } catch { return null }
  }

  async usage(tools: unknown): Promise<JsonObject> {
    if (!tools || typeof tools !== 'object' || (tools as JsonObject).state !== 'installed') return {}
    const route = await this.selected()
    if (!route) return {}
    return { recurrence32: { operation: 'recurrence32', release: route.release,
      input_bytes_max: GPU_TILE_BYTES, output_bytes_max: GPU_TILE_BYTES, batches_max: GPU_TILE_BATCHES,
      cost_max: GPU_TILE_COST, mode: 1, invariant: 1,
      guidance: 'Use engineering/accelerator.md in your selected calculation package. Submit one prepared resident recurrence tile via launch (or register with launch:true). Keep original files and request for recovery. A delivered tile alone establishes no mathematical conclusion.' } }
  }

  async submit(request: JsonObject, caller: ParticipantBinding, operationId: string, root: string,
    authorize: () => Promise<void>, active: () => boolean): Promise<JsonObject> {
    let plan: Plan
    try { plan = planOf(request) }
    catch { return problem('invalid', 'recurrence32_plan') }
    const { runtimeDir, missionId, goalsRoot } = this.config
    const { executionId, participantId, nativeThreadId } = caller
    const key = gpuDigest(JSON.stringify([missionId, participantId, executionId, plan.release, plan.input_sha256]))
    if (this.active.has(key)) return problem('unconfirmed', 'same_tile_in_progress')
    this.active.add(key)
    let directory: io.FileHandle | undefined, attempt: Attempt | undefined
    let issue = 'recurrence32_authority'
    try {
      await authorize()
      const checkCurrent = () => check(active())
      checkCurrent()
      const route = await this.selected()
      if (!route || !this.paths || route.release !== plan.release || (await this.deployment.tools()).state !== 'installed') {
        return problem('unavailable', 'recurrence32_route_unavailable_or_changed')
      }

      issue = 'recurrence32_input_or_workspace'
      check(root === path.join(goalsRoot, 'participant-' + executionId) && path.dirname(root) === goalsRoot)
      directory = await io.open(root, C.O_RDONLY | C.O_DIRECTORY | C.O_NOFOLLOW)
      const dir = directory
      const uid = process.geteuid!()
      const original = await dir.stat({ bigint: true })
      const workspace = inode(original)
      const checkWorkspace = async () => {
        check(await io.realpath(pathOf(dir)) === root)
        const live = await io.lstat(root, { bigint: true })
        check(live.isDirectory() && inode(live) === workspace && Number(live.uid) === uid && !(live.mode & 0o077n))
      }
      await checkWorkspace()
      const inputPath = pathOf(dir, plan.input)
      const { bytes, stat: originalInput } = await read(inputPath, path.join(root, plan.input), uid, GPU_TILE_BYTES)
      const checkInput = async () => {
        await checkWorkspace()
        const current = await io.lstat(inputPath, { bigint: true })
        check(inode(current) === inode(originalInput) && current.ctimeNs === originalInput.ctimeNs
          && current.isFile() && current.nlink === 1n && current.size === originalInput.size)
      }
      check(gpuDigest(bytes) === plan.input_sha256)
      const outputBytes = recurrenceOutputSize(bytes)
      const target = pathOf(dir, plan.output)
      const privateDir = path.join(runtimeDir, 'participant-gpu')
      issue = 'recurrence32_journal'
      check(await io.realpath(runtimeDir) === runtimeDir && !runtimeDir.startsWith(root + '/') && runtimeDir !== root)
      try { await io.mkdir(privateDir, { mode: 0o700 }); await syncDir(runtimeDir) }
      catch (error) { if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error }
      const info = await io.lstat(privateDir, { bigint: true })
      check(info.isDirectory() && Number(info.uid) === uid && !(info.mode & 0o077n) && info.dev === original.dev)
      const record = path.join(privateDir, key + '.json')
      const partial = path.join(privateDir, key + '.result')
      const save = (entry: Attempt) => replace(record, JSON.stringify(entry) + '\n')

      if (await stat(record)) {
        const stored: Attempt = JSON.parse((await read(record, record, uid, 16_384)).bytes.toString('utf8'))
        check(stored.schema === 1 && stored.key === key && stored.execution === executionId
          && stored.participant === participantId && stored.workspace === workspace
          && stored.release === plan.release && stored.input_sha256 === plan.input_sha256
          && stored.output_bytes === outputBytes && Number.isSafeInteger(stored.ordinal) && stored.ordinal >= 0
          && stored.job === jobId(key, stored.ordinal) && typeof stored.operation === 'string'
          && typeof stored.thread === 'string' && /^[0-9a-f]{40}$/.test(stored.host)
          && ['intent', 'deferred', 'failed', 'rejected', 'publishing', 'delivered', 'acknowledged'].includes(stored.state))
        attempt = stored
      }
      // The only new attempt is an explicit request after a positive
      // before-dispatch deferral. Unknown outcomes stay at the original job.
      const priorIntent = attempt?.state === 'intent'
      if (!attempt || attempt.state === 'deferred') {
        if (attempt?.operation === operationId) return problem('deferred', 'capacity_deferred', attempt)
        if (await stat(target)) return problem('invalid', 'recurrence32_output_occupied')
        checkCurrent()
        const ordinal = attempt ? attempt.ordinal + 1 : 0
        check(Number.isSafeInteger(ordinal))
        if (attempt) await replace(path.join(privateDir, attempt.job + '.deferred'), JSON.stringify(attempt) + '\n')
        attempt = { schema: 1, key, execution: executionId, participant: participantId, thread: nativeThreadId,
          operation: operationId, workspace, host: route.host, ordinal, job: jobId(key, ordinal), state: 'intent',
          release: plan.release, input_sha256: plan.input_sha256, output_bytes: outputBytes }
        await save(attempt)
      }
      const a = attempt
      if (a.state === 'failed') return problem('failed', 'recurrence32_physical_failure', a)
      if (a.state === 'rejected') return problem('invalid', 'recurrence32_declined', a)

      const beforeSend = async () => {
        checkCurrent()
        await authorize()
        check((await this.selected())?.release === a.release)
        await checkInput()
        checkCurrent()
      }
      if (a.state === 'intent') {
        issue = 'recurrence32_outcome_unknown'
        check(!(await stat(target)))
        const result = await exchangeTile(this.paths.socket, a, { kind: 1, request: bytes }, beforeSend, undefined, active)
        // A refusal of this exchange cannot settle an earlier dispatch.
        if (result.code === 4 || result.code === 3 || (result.code === 6 && priorIntent)) {
          return problem('unconfirmed', issue, a)
        }
        if (result.code !== 1) {
          a.state = result.code === 2 ? 'deferred' : result.code === 5 ? 'failed' : 'rejected'
          await save(a)
          if (a.state === 'deferred') return problem('deferred', 'capacity_deferred', a)
          if (a.state === 'failed') return problem('failed', 'recurrence32_physical_failure', a)
          return problem('invalid', 'recurrence32_declined', a)
        }
        const modulus = bytes.readUInt32LE(40)
        if (modulus) {
          for (let i = 0; i < outputBytes; i += 4) check(result.result.readUInt32LE(i) < modulus)
        }
        issue = 'recurrence32_publish_pending'
        await replace(partial, result.result)
        const pin = await io.lstat(partial, { bigint: true })
        check(pin.isFile() && pin.nlink === 1n && pin.size === BigInt(outputBytes))
        a.result_sha256 = result.result_sha256
        a.inode = inode(pin)
        a.state = 'publishing'
        await save(a)
      }
      issue = 'recurrence32_output_conflict'
      check(gpuHex(a.result_sha256) && typeof a.inode === 'string')
      const verify = async (file: string, canonical: string) => {
        const out = await read(file, canonical, uid, outputBytes)
        check(inode(out.stat) === a.inode && out.bytes.length === outputBytes && gpuDigest(out.bytes) === a.result_sha256)
      }
      const verifyOutput = async () => {
        await checkInput()
        await verify(target, path.join(root, plan.output))
      }
      if (a.state === 'publishing') {
        // Create without clobber. Only this journal's private staged inode
        // may be the second name after a crash between link and unlink.
        const [source, destination] = await Promise.all([stat(partial), stat(target)])
        if (source) {
          check(inode(source) === a.inode && source.isFile())
          if (!destination) {
            await verify(partial, partial)
            await beforeSend()
            await io.link(partial, target)
          }
          const linked = await io.lstat(target, { bigint: true })
          check(linked.isFile() && inode(linked) === a.inode && linked.nlink === 2n)
          await dir.sync()
          await io.unlink(partial)
          await syncDir(privateDir)
        }
        await verifyOutput()
        a.state = 'delivered'
        await save(a)
      } else {
        await verifyOutput()
      }
      if (a.state === 'delivered') {
        // A missing ack never makes a valid local tile disappear. An exact
        // repeat rechecks that file and retries only the same ack.
        try {
          const ack = await exchangeTile(this.paths.socket, a, { kind: 3, result_sha256: a.result_sha256 },
            async () => { await verifyOutput(); await beforeSend() }, undefined, active)
          if (ack.code === 3) {
            const confirmed = { ...a, state: 'acknowledged' as const }
            await save(confirmed)
            a.state = 'acknowledged'
          }
        } catch { /* Keep delivered and the physical original pending. */ }
        await verifyOutput()
      }
      return { status: 'completed', job: a.job, release: a.release, input_sha256: a.input_sha256,
        output: plan.output, output_bytes: outputBytes, result_sha256: a.result_sha256,
        acknowledged: a.state === 'acknowledged' }
    } catch {
      return problem(attempt ? 'unconfirmed' : issue === 'recurrence32_input_or_workspace' ? 'invalid' : 'unavailable', issue, attempt)
    } finally {
      this.active.delete(key)
      await directory?.close()
    }
  }
}
