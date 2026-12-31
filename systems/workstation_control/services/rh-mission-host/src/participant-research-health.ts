import fs from 'node:fs/promises'
import { availableParallelism } from 'node:os'
import { setImmediate as defer, setTimeout as delay } from 'node:timers/promises'
import type { ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject } from './mission-bridge.js'
import { sharedMemory } from './participant-calculation-deployment.js'
import type { CalculationTarget, ParticipantCalculations } from './participant-calculations.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

/** Private Host inputs. The caller authenticates the effective Role1 root before
 * requesting a view and again before returning it. No native control or shell. */
export interface ResearchHealthOwners {
  execution(id: string): Readonly<ParticipantExecutionRecord> | null
  familyPid(id: string): number | null
  memberCommands: ParticipantCalculations['memberCommands']
}

type Sources = {
  now(): number
  pressure(): Promise<JsonObject>
  read(path: string): Promise<string>
}
const system: Sources = {
  now: () => performance.now(), pressure: sharedMemory, read: path => fs.readFile(path, 'utf8'),
}
const refreshMs = 10_000 // Match the shared guest pressure averaging interval.
const familyMaxAgeMs = 90_000 // The Host rechecks quiet continuing roots every minute.

interface Task { parent: number; start: number; ticks: number; rss: number }
interface Frame { time: number; ticks: number; cores: number; tasks: Map<number, Task>; missing: number; owners: Map<number, string> }

// Linux x86-64 /proc/<pid>/stat. Skip the entire parenthesized task name
// including spaces, newlines or closing parentheses. Read no argv or env.
function taskStat(pid: number, stat: string): Task | null {
  const end = stat.lastIndexOf(') ')
  if (end < 0 || !stat.startsWith(pid + ' (')) return null
  const fields = stat.slice(end + 2).trim().split(/\s+/)
  if (fields.length < 22 || ['Z', 'X'].includes(fields[0]!)) return null
  const [parent, user, kernel, start, pages] = [1, 11, 12, 19, 21].map(index => Number(fields[index]))
  const ticks = user + kernel, rss = pages * 4096
  if (!start || ![parent, user, kernel, start, ticks, rss].every(x => Number.isSafeInteger(x) && x >= 0)) return null
  return { parent, start, ticks, rss }
}

async function serviceFrame(source: Sources): Promise<Frame | null> {
  if (process.platform !== 'linux' || process.arch !== 'x64') return null
  // No machine-wide PID walk or cross-unit fallback. Only the Host unit's
  // process leaders are eligible. A missing process is a sample gap.
  const group = /^0::(\/system\.slice\/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.service)$/m.exec(await source.read('/proc/self/cgroup'))
  if (!group) return null
  const [members, totals] = await Promise.all([
    source.read('/sys/fs/cgroup' + group[1] + '/cgroup.procs'), source.read('/proc/stat'),
  ])
  const ids = [...new Set(members.trim().split(/\s+/).map(Number))]
  if (!ids.includes(process.pid) || ids.some(id => !Number.isSafeInteger(id) || id <= 1)) return null
  const counters = /^cpu\s+([^\n]+)/.exec(totals)?.[1]?.trim().split(/\s+/).slice(0, 8).map(Number)
  const cores = totals.match(/^cpu[0-9]+\s/gm)?.length
  if (!cores || counters?.length !== 8 || !counters.every(x => Number.isSafeInteger(x) && x >= 0)) return null
  const tasks = new Map<number, Task>()
  let cursor = 0
  // Avoid opening the whole cgroup at once in a large multiprocessing run.
  await Promise.all(Array.from({ length: Math.min(availableParallelism(), ids.length) }, async () => {
    while (cursor < ids.length) {
      const pid = ids[cursor++]!
      const stat = await source.read('/proc/' + pid + '/stat').catch(() => '')
      const task = taskStat(pid, stat)
      if (task) tasks.set(pid, task)
    }
  }))
  return { time: source.now(), ticks: counters.reduce((a, b) => a + b, 0), cores, tasks, missing: ids.length - tasks.size, owners: new Map() }
}

interface Usage {
  processes: number
  largest_process_rss_bytes: number
  summed_rss_bytes: number
  observed_vcpus: number | null
}

function familyUsage(anchors: Map<number, string>, frame: Frame, previous?: Frame) {
  const { tasks, cores, time, ticks, owners } = frame
  const elapsed = previous ? time - previous.time : 0
  const delta = previous && previous.cores === cores && elapsed >= 1000 && elapsed <= familyMaxAgeMs
    && ticks > previous.ticks ? ticks - previous.ticks : null
  const usage = new Map<string, Usage>()
  for (const [pid, id] of anchors) {
    const task = tasks.get(pid)
    if (task?.parent !== process.pid) continue
    owners.set(pid, id)
    const sameRoot = previous?.tasks.get(pid)?.start === task.start && previous.owners.get(pid) === id
    usage.set(id, { processes: 0, largest_process_rss_bytes: 0, summed_rss_bytes: 0,
      observed_vcpus: sameRoot && delta !== null ? 0 : null })
  }
  for (const [pid, task] of tasks) {
    let parent = pid
    const lineage: number[] = []
    while (!owners.has(parent)) {
      const node = tasks.get(parent)
      const ancestor = node && tasks.get(node.parent)
      if (!node || !ancestor || ancestor.start > node.start || lineage.includes(parent)) break
      lineage.push(parent)
      parent = node.parent
    }
    const root = owners.get(parent)
    if (!root) continue
    for (const member of lineage) owners.set(member, root)
    const row = usage.get(root)!
    row.processes++
    row.largest_process_rss_bytes = Math.max(row.largest_process_rss_bytes, task.rss)
    row.summed_rss_bytes += task.rss
    const prior = previous?.tasks.get(pid)
    if (row.observed_vcpus !== null && delta && prior && previous?.owners.get(pid) === root &&
        prior.start === task.start && prior.parent === task.parent && task.ticks >= prior.ticks) {
      row.observed_vcpus += (task.ticks - prior.ticks) * cores / delta
    }
  }
  for (const row of usage.values()) if (row.observed_vcpus !== null) row.observed_vcpus = Number(row.observed_vcpus.toFixed(2))
  return { usage, cpu_window_ms: delta ? Math.round(elapsed) : null }
}

type Command = {
  thread: string; custody: string; item: string; turn: string; process: string; first: number
  via?: { thread: string; custody: string }
  kind: 'ordinary' | 'managed' | 'unclassified'
  calculationId?: string
  checking?: boolean
}
type Family = {
  thread: string; custody: string; time: number; observedAt: string
  complete: boolean; commands: Map<string, Command>
}

function binding(id: string, e: Readonly<ParticipantExecutionRecord> | null, family: Family) {
  if (!e || e.executionId !== id || !['role1', 'executive', 'researcher'].includes(e.role)
      || e.nativeThreadId !== family.thread || e.nativeCustodyId !== family.custody || e.closedNativeCustodies[family.custody]
      || e.phase === 'completed' || e.phase === 'retired') return null
  return e
}

/** The native census is flat, including Role1's second helper generation.
 * Check each retained edge again before registration and after asynchronous
 * sampling. A missing binding cannot support a live inspection selector. */
function boundCommand(e: Readonly<ParticipantExecutionRecord>, family: Family, c: Command): boolean {
  if (c.thread === family.thread) return c.custody === family.custody
  const current = (thread: string, custody: string, parent: string) => {
    const member = e.nativeHelpers?.[thread]
    return member?.nativeThreadId === thread && member.nativeCustodyId === custody
      && !member.closedNativeCustodies[custody] && member.parentThreadId === parent
  }
  if (c.via && (e.role !== 'role1' || !current(c.via.thread, c.via.custody, family.thread))) return false
  return current(c.thread, c.custody, c.via?.thread ?? family.thread)
}

/** Classify each new original once, including currently unbound registered
 * launches. Resolving an uncertain original may need native history, so this
 * runs independently of both the turn and the resource sampler. */
async function classify(e: Readonly<ParticipantExecutionRecord>, commands: Command[], owners: ResearchHealthOwners) {
  const { participantId, executionId } = e
  const { thread: nativeThreadId, custody } = commands[0]!
  const member = { participantId, executionId, nativeThreadId }
  const targets: CalculationTarget[] = commands.map(c => ({ ...member, itemId: c.item, processId: c.process, turnId: c.turn }))
  for (const c of commands) c.checking = true
  try {
    const rows = await owners.memberCommands(member, custody, targets)
    for (const c of commands) {
      const row = rows.get(c.item)
      if (!row || row.issue === 'calculation_registration_scope_uncertain') continue
      if (row.record) {
        c.kind = 'managed'
        const id = row.record.plan.calculationId
        if (/^[a-zA-Z0-9._:-]{1,192}$/.test(id)) c.calculationId = id
      } else if (row.issue === null) c.kind = 'ordinary'
    }
  } catch { /* Explicitly unclassified until a later demand can establish it. */ }
  finally { for (const c of commands) c.checking = false }
}

function inspection(e: Readonly<ParticipantExecutionRecord>, family: Family, c: Command) {
  const execution_id = e.executionId
  return {
    participant_id: e.participantId, assignment_id: e.assignmentId, execution_id,
    member: c.thread === family.thread ? 'root' : 'helper', kind: c.kind,
    observed_at: family.observedAt, observed_span_ms: Math.floor(family.time - c.first),
    native_thread_id: c.thread, turn_id: c.turn, item_id: c.item,
    ...(e.role === 'researcher' && e.assignmentId ? { inspect_assignment: { tool: 'rh_mission_inspect',
      arguments: { operation: 'organization', target: { kind: 'assignment', id: e.assignmentId } } } } : {}),
    inspect: { tool: 'rh_mission_calculation', arguments: c.calculationId
      ? { action: 'read', execution_id, calculation_id: c.calculationId }
      : { action: 'list', execution_id, native_thread_id: c.thread, custody_id: c.custody } },
  }
}

/** Observe with the Host's existing read. No worker polling, registration
 * lookups, writer traffic or process sampling on that path. The only retained
 * native facts are bindings, timestamps and positively observed commands. */
export class ParticipantResearchHealth {
  private readonly families = new Map<string, Family>()
  private frame?: Frame
  private sample?: { time: number; summary: JsonObject; detail: JsonObject }
  private collecting?: Promise<void>
  constructor(private readonly source: Sources = system) {}

  forget(id: string): void {
    if (this.families.delete(id)) this.sample = undefined
  }

  observe(state: ManagedParticipantState): void {
    const id = state.executionId
    try {
      const root = state.control
      if (!root?.custodyId || state.internalHelperParentThreadId || state.lifecycle === 'retired' || root.executionId !== id) {
        this.forget(id)
        return
      }
      const previous = this.families.get(id)
      if (previous && (previous.thread !== state.threadId || previous.custody !== root.custodyId)) this.forget(id)
      const time = this.source.now()
      const commands = new Map<string, Command>()
      const family = { thread: state.threadId, custody: root.custodyId, time, observedAt: state.observedAt,
        complete: root.helpersCoverage === 'current_family_incarnation' && !!state.internalHelpers
          && root.helperMembers?.length === state.internalHelpers.length, commands }
      this.families.set(id, family)
      if (state.freshness !== 'fresh' || root.unsupportedReason) { family.complete = false; return }
      const helpers = new Map(root.helperMembers?.map(h => [h.threadId, h]))
      const collect = (member: ManagedParticipantState) => {
        if (member.internalHelperClosed) return
        const custody = member.control?.custodyId
        if (!custody || member.control?.executionId !== id || member.executionId !== id || member.freshness !== 'fresh'
            || member.commandCoverage === 'recovered_partial' || member.control.unsupportedReason || member.lifecycle !== 'active') {
          family.complete = false
          return
        }
        const thread = member.threadId
        let via: Command['via']
        if (member !== state) {
          const h = helpers.get(thread)
          if (!h || h.closed || thread === state.threadId || h.parentThreadId !== member.internalHelperParentThreadId
              || root.helpersCoverage !== 'current_family_incarnation' || h.custodyId !== custody) {
            family.complete = false
            return
          }
          if (h.parentThreadId !== state.threadId) {
            const parent = helpers.get(h.parentThreadId)
            if (!parent || parent.closed || parent.threadId === thread || parent.parentThreadId !== state.threadId) {
              family.complete = false
              return
            }
            via = { thread: parent.threadId, custody: parent.custodyId }
          }
        }
        for (const row of member.observedRunningCommands ?? []) {
          const { itemId: item, turnId: turn, processId: process } = row
          if (!item || !turn || !process || row.status !== 'inProgress' || row.exitCode !== null
              || row.descendantStatus !== 'unestablished') { family.complete = false; continue }
          const key = JSON.stringify([state.threadId, root.custodyId, via, thread, custody, item, turn, process])
          commands.set(key, previous?.commands.get(key) ?? { thread, custody, via, item, turn, process, first: time, kind: 'unclassified' })
        }
      }
      collect(state)
      state.internalHelpers?.forEach(collect)
    } catch { this.forget(id) }
  }

  private async collect(owners: ResearchHealthOwners): Promise<void> {
    // A single family can have several shell jobs. Only its native root
    // establishes an OS ancestry anchor. Session handles are never OS PIDs.
    const anchors = new Map<number, string>()
    const pending = new Map<string, { pid: number; thread: string; custody: string }>()
    const duplicates = new Set<number>()
    const time = this.source.now()
    for (const [id, family] of this.families) {
      const e = binding(id, owners.execution(id), family)
      if (!e) continue
      const pid = owners.familyPid(id)
      if (pid && Number.isSafeInteger(pid) && pid > 1 && pid !== process.pid) {
        if (anchors.has(pid)) duplicates.add(pid)
        anchors.set(pid, id)
        pending.set(id, { pid, thread: family.thread, custody: family.custody })
      }
      if (time - family.time > familyMaxAgeMs || !family.commands.size) continue
      const members = new Map<string, Command[]>()
      for (const c of family.commands.values()) {
        if (c.kind !== 'unclassified' || c.checking || !boundCommand(e, family, c)) continue
        const rows = members.get(c.thread) ?? []
        rows.push(c)
        members.set(c.thread, rows)
      }
      for (const group of members.values()) void classify(e, group, owners)
    }
    for (const pid of duplicates) anchors.delete(pid)
    const [pressure, frame] = await Promise.all([
      this.source.pressure().catch((): JsonObject => ({ state: 'unavailable' })),
      anchors.size ? serviceFrame(this.source).catch(() => null) : null,
    ])
    const from = this.source.now()
    const sampled = frame ? familyUsage(anchors, frame, this.frame) : null
    this.frame = frame ?? undefined
    const commands: ReturnType<typeof inspection>[] = []
    const families: Array<Usage & { participant_id: string; execution_id: string; assignment_id: string | null; commands: number | null }> = []
    let current = 0, complete = 0, expired = 0
    for (const [id, family] of this.families) {
      const e = binding(id, owners.execution(id), family)
      if (!e) continue
      current++
      const anchor = pending.get(id)
      const observed = anchor && anchor.thread === family.thread && anchor.custody === family.custody
        && owners.familyPid(id) === anchor.pid ? sampled?.usage.get(id) : undefined
      const recent = from - family.time <= familyMaxAgeMs
      let covered = family.complete && recent
      const before = commands.length
      if (!recent) expired++
      else for (const c of family.commands.values()) {
        if (!boundCommand(e, family, c)) {
          covered = false
          continue
        }
        commands.push(inspection(e, family, c))
      }
      if (covered) complete++
      if (observed) families.push({ participant_id: e.participantId, execution_id: id, assignment_id: e.assignmentId,
        commands: covered ? commands.length - before : null, ...observed })
    }

    commands.sort((a, b) => b.observed_span_ms - a.observed_span_ms)
    const memory = [...families].sort((a, b) => b.largest_process_rss_bytes - a.largest_process_rss_bytes)
    const cpu = families.filter(f => f.observed_vcpus !== null).sort((a, b) => b.observed_vcpus! - a.observed_vcpus!)
    const aggregate = [...families].sort((a, b) => b.summed_rss_bytes - a.summed_rss_bytes)
    const major = [...new Set([...memory.slice(0, 3), ...cpu.slice(0, 3), ...aggregate.slice(0, 3)])]
    const count = (kind: Command['kind']) => commands.filter(c => c.kind === kind).length
    const unclassified = count('unclassified')
    const recent = pressure.state === 'observed' && !!frame && !frame.missing &&
      families.length === current && complete === current && !unclassified
    const basics = {
      state: recent ? 'observed' : 'partial', observed_at: new Date().toISOString(),
      sampled_families: current, command_censuses_complete: complete, expired_censuses: expired,
      process_families: families.length, cpu_window_ms: sampled?.cpu_window_ms ?? null,
      commands: { positively_observed: commands.length, ordinary: count('ordinary'), managed: count('managed'), unclassified,
        observed_over_10m: commands.filter(c => c.observed_span_ms >= 600_000).length },
    }
    const summary = { ...basics,
      guest_available_bytes: pressure.availableBytes ?? null, guest_contention: pressure.contention ?? null,
      guest_full_stall_percent_10s: pressure.fullStallPercent10s ?? null,
      largest_process_by_family: memory[0] ? { participant_id: memory[0].participant_id, rss_bytes: memory[0].largest_process_rss_bytes } : null,
      highest_observed_family_cpu: cpu[0] ? { participant_id: cpu[0].participant_id, vcpus: cpu[0].observed_vcpus } : null,
      scope: 'Guest pressure and research family samples. Family use includes the App Server. It cannot be assigned to one command.' }
    const selected = [...new Set([...commands.slice(0, 6),
      ...major.map(f => commands.find(c => c.execution_id === f.execution_id)).filter(c => !!c)])]
    const detail = { ...basics, guest: pressure,
      guest_vcpus: frame?.cores ?? null, missed_service_processes: frame?.missing ?? null,
      family_totals: {
        processes: families.length ? families.reduce((n, f) => n + f.processes, 0) : null,
        summed_rss_bytes: families.length ? families.reduce((n, f) => n + f.summed_rss_bytes, 0) : null,
        cpu_families: cpu.length, observed_vcpus: cpu.length ? Number(cpu.reduce((n, f) => n + f.observed_vcpus!, 0).toFixed(2)) : null,
      },
      major_families: major,
      selected_commands: selected, commands_omitted: commands.length - selected.length,
      meaning: [
        'Latest continuing research family samples only. Excludes separate review roles. Gaps and older samples can hide activity. Recheck with the indicated read before acting.',
        'Guest PSI some measures time when at least one task stalls for the named resource. Full memory stalls affect all active tasks. Neither identifies the cause.',
        'Family use includes the App Server and observed descendants. Summed RSS counts shared pages repeatedly. Never subtract it from guest memory. CPU covers only surviving processes in consecutive samples.',
        'First three families by largest process RSS, CPU or summed RSS. Commands include the six longest observed and one for each major family where available. Resource use cannot be assigned to a specific command.',
        'Check current assignments and holder state in research_coverage. Resource use alone cannot establish progress or a blocked assignment.',
        'Command span is a lower bound between sightings. Ordinary means unregistered shell work. Registration alone proves neither a checkpoint nor progress.',
      ] }
    this.sample = { time: from, summary, detail }
  }

  private refresh(owners: ResearchHealthOwners): void {
    if (this.collecting || (this.sample && this.source.now() - this.sample.time < refreshMs)) return
    // Start after this turn. Only a Role1 request initiates work, with no
    // resident sampling timer and at most one process snapshot in flight.
    this.collecting = defer().then(() => this.collect(owners)).catch(() => {
      this.sample = undefined
    }).finally(() => { this.collecting = undefined })
  }

  private view(key: 'detail' | 'summary'): JsonObject {
    if (!this.sample) return { state: this.collecting ? 'collecting' : 'unavailable', stale: true }
    const age_ms = Math.max(0, Math.round(this.source.now() - this.sample.time))
    return { ...this.sample[key], age_ms, stale: age_ms >= 3 * refreshMs, refreshing: !!this.collecting }
  }

  summary(owners: ResearchHealthOwners): JsonObject {
    try {
      this.refresh(owners)
      return this.view('summary')
    } catch { return { state: 'unavailable', stale: true } }
  }

  async read(owners: ResearchHealthOwners): Promise<JsonObject> {
    try {
      this.refresh(owners)
      // Never let a slow kernel or registration check hold up orientation.
      if (this.collecting) await Promise.race([this.collecting, delay(150, undefined, { ref: false })])
      return this.view('detail')
    } catch { return { state: 'unavailable', stale: true } }
  }
}
