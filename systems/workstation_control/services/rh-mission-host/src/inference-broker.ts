import fs from 'node:fs'
import net from 'node:net'
import path from 'node:path'
import { randomBytes } from 'node:crypto'
import { ResearchActivity, ActivityTrend, compareActivity } from './research-activity.js'
import { InferenceSchedule, type ScheduleMode } from './inference-schedule.js'

type Scope = { mission: string; release: string; invocation: string; selection: number; deployment: string }
type Log = (event: string, data: Record<string, unknown>) => void
type End = 'ok' | 'error' | 'overload' | 'cancel'
const observe = { kind: 'observe' } as const
const natural = (x: unknown): x is number => Number.isSafeInteger(x) && Number(x) >= 0
const positive = (x: unknown): x is number => natural(x) && x > 0
const id = (x: unknown): x is string => typeof x === 'string' && /^[a-zA-Z0-9_.:-]{1,160}$/.test(x)
const exact = (x: object, keys: string[]) => Object.keys(x).sort().join(',') === keys.sort().join(',')

/** Missing, expired, invalid or foreign operator input leaves work unrestricted. */
export function readInferenceLease(raw: string, scope: Scope, now: number): ScheduleMode {
  const p = JSON.parse(raw)
  if (!p || !exact(p, ['mission','release','invocation','selection','deployment','from','until','mode'])
      || !/^[0-9a-f]{32}$/.test(scope.invocation) || !positive(scope.selection)
      || p.mission !== scope.mission || p.release !== scope.release || p.invocation !== scope.invocation
      || p.selection !== scope.selection || p.deployment !== scope.deployment
      || !positive(p.from) || !positive(p.until) || p.until <= p.from || !p.mode) throw new Error('invalid lease')
  const m = p.mode
  if (m.kind === 'fixed' && exact(m, ['kind','limit']) && positive(m.limit)
      || m.kind === 'adaptive' && exact(m, ['kind','initial','min','max']) && positive(m.min)
      && positive(m.initial) && positive(m.max) && m.min <= m.initial && m.initial <= m.max) {
    return p.from <= now && now < p.until ? m : observe
  }
  throw new Error('invalid mode')
}

/** Nested in the Host runtime lock. One selection owns all native roots and
 * helpers. No credentials, prompts or model outputs travel on this socket. */
export class InferenceBroker {
  private readonly server = net.createServer(socket => this.accept(socket))
  private readonly sockets = new Set<net.Socket>()
  private readonly families = new Map<string, { execution: string; role: string }>()
  private readonly schedule = new InferenceSchedule(observe, () => performance.now())
  private timer?: NodeJS.Timeout
  private active = 0
  private serial = 0
  private readonly trend = new ActivityTrend()
  private readonly activity = new ResearchActivity(performance.now())
  private lastStatus = ''
  private lastAt = -Infinity
  readonly address: string

  constructor(directory: string, private readonly log: Log, private readonly select: () => ScheduleMode, private readonly mission?: string) {
    this.address = path.join(directory, '.i' + randomBytes(7).toString('hex'))
  }

  static async open(directory: string, log: Log, mission?: string) {
    const owner = new InferenceBroker(directory, log, () => observe, mission)
    await owner.start()
    return owner
  }

  register(root: string, execution: string, role: string): void {
    this.families.set(root, { execution, role })
  }

  async start(): Promise<void> {
    const dir = fs.lstatSync(path.dirname(this.address))
    if (!path.isAbsolute(this.address) || Buffer.byteLength(this.address) >= 108 || !dir.isDirectory()
        || dir.uid !== process.geteuid?.() || (dir.mode & 0o077)) throw new Error('private inference directory required')
    await new Promise<void>((resolve, reject) => {
      this.server.once('error', reject)
      this.server.listen(this.address, () => { this.server.off('error', reject); resolve() })
    })
    try {
      fs.chmodSync(this.address, 0o600)
      this.refresh()
      this.timer = setInterval(() => this.refresh(), 1000)
      this.timer.unref()
    } catch (e) { await this.close(); throw e }
  }

  async close(): Promise<void> {
    clearInterval(this.timer)
    for (const socket of this.sockets) socket.destroy()
    await new Promise<void>(resolve => this.server.close(() => resolve()))
  }

  readActivity() { return this.activityAt(performance.now(), false) }

  private activityAt(now: number, sample: boolean) {
    const s = this.activity.read(now)
    const reference = compareActivity(s, this.mission)
    const aggregate = 'aggregate_decline' in reference && reference.aggregate_decline === true
    if (sample) this.trend.observe(now, reference.comparison, aggregate)
    return { ...s, reference, trend: this.trend.read(now, reference.comparison, aggregate) }
  }

  refresh(): void {
    let invalid = false
    try { this.schedule.configure(this.select()) }
    catch { invalid = true; this.schedule.configure(observe) }
    this.schedule.tick()
    const s = this.schedule.snapshot()
    const status = JSON.stringify([s.mode, s.limit, s.decision, invalid])
    if (status !== this.lastStatus || performance.now() - this.lastAt >= 30_000) {
      this.lastAt = performance.now()
      this.lastStatus = status
      this.log('rh_mission.inference_schedule', { ...s, in_flight: this.active, invalid_lease: invalid })
      this.log('rh_mission.research_activity', this.activityAt(this.lastAt, true))
    }
  }

  private accept(socket: net.Socket): void {
    this.sockets.add(socket)
    let buffer = ''
    let done = false
    let release: ((outcome: End) => void) | undefined
    let queued = 0
    let grant: number | undefined
    let start: number | undefined
    let created: number | undefined
    let label: Record<string, unknown> = {}
    let effort: string | undefined
    const usage = { input: 0, cached: 0, output: 0, reasoning: 0, reported: 0 }
    const finish = (outcome: End, retryMs: number | null = null) => {
      if (done) return
      done = true
      if (!release) return
      const now = performance.now()
      release(outcome)
      if (start !== undefined) this.active--
      // Called only for a validated request that reached enqueue.
      this.activity.record(now, { model: label.model as string, ...(effort ? { effort } : {}), root: label.root as string, thread: label.thread as string, turn: label.turn as string,
        ...(typeof label.role === 'string' ? { role: label.role } : {}), attempt: label.attempt as number,
        compaction: label.compaction === true, outcome, output: usage.output, reasoning: usage.reasoning,
        reported: usage.reported, queuedMs: Math.round((grant ?? now) - queued) })
      this.log('rh_mission.inference_end', { ...label, outcome, retry_ms: retryMs,
        queue_ms: Math.round((grant ?? now) - queued), granted: grant !== undefined,
        created_ms: start !== undefined && created !== undefined ? Math.round(created - start) : null,
        service_ms: start === undefined ? null : Math.round(now - start), in_flight: this.active, ...usage })
    }
    const record = (r: Record<string, unknown>) => {
      if (done) throw new Error()
      if (!release) {
        if (r.op !== 'request' || !id(r.thread) || !id(r.root) || !id(r.turn) || !id(r.model) || !positive(r.attempt)) throw new Error()
        if (r.compaction !== undefined && typeof r.compaction !== 'boolean') throw new Error()
        const family = this.families.get(r.root)
        const lead = family?.role === 'role1' && r.root === r.thread
        const compaction = r.compaction === true
        label = { sample: ++this.serial, thread: r.thread, root: r.root, turn: r.turn, model: r.model,
          attempt: r.attempt, execution: family?.execution, role: family?.role, lead, helper: r.root !== r.thread, compaction }
        queued = performance.now()
        release = this.schedule.enqueue({ family: r.root, lead, compaction }, () => {
          if (socket.destroyed || socket.readableEnded) { finish('cancel'); return }
          grant = performance.now()
          const s = this.schedule.snapshot()
          label = { ...label, mode: s.mode.kind, limit: s.limit, active_families: s.activeFamilies,
            waiting_families: s.waitingFamilies }
          socket.write('+')
        })
        return
      }
      if (grant === undefined) throw new Error()
      if (r.op === 'start' && start === undefined) {
        effort = id(r.effort) ? r.effort : undefined
        start = performance.now()
        this.active++
        this.log('rh_mission.inference_start', { ...label, in_flight: this.active, queue_ms: Math.round(grant - queued),
          prep_ms: Math.round(start - grant), effort: id(r.effort) ? r.effort : null })
      } else if (r.op === 'created' && start !== undefined) {
        created ??= performance.now()
      } else if (r.op === 'usage' && start !== undefined) {
        for (const key of ['input','cached','output','reasoning'] as const) {
          const count = r[key]
          if (!natural(count)) throw new Error()
          usage[key] += count
        }
        usage.reported++
      } else if (r.op === 'end' && (r.outcome === 'ok' || r.outcome === 'cancel' || r.outcome === 'overload' || r.outcome === 'error')
          && (r.retryMs === null || natural(r.retryMs)) && (r.outcome !== 'ok' || start !== undefined)) {
        finish(r.outcome, r.retryMs)
        socket.end()
      } else throw new Error()
    }
    socket.setEncoding('utf8')
    socket.on('data', chunk => {
      buffer += chunk
      try {
        let newline: number
        while ((newline = buffer.indexOf('\n')) >= 0) {
          if (newline > 2048) throw new Error()
          record(JSON.parse(buffer.slice(0, newline)))
          buffer = buffer.slice(newline + 1)
        }
        if (buffer.length > 2048) throw new Error()
      } catch {
        this.log('rh_mission.inference_invalid_frame', { sample: label.sample })
        finish('error')
        socket.destroy()
      }
    })
    socket.on('error', () => socket.destroy())
    socket.on('end', () => finish('cancel'))
    socket.on('close', () => { this.sockets.delete(socket); finish('cancel') })
  }
}
