import { join } from 'node:path'
import { participantDigest, ParticipantRecordDirectory } from './participant-communications.js'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

type Root = Readonly<ParticipantExecutionRecord>
type Cursor = [string, string]
type Reader = { depth: 0 } | { depth: 1; thread: string } | { depth: 2; thread: string; parent: string }
type Page = {
  reader: Reader
  since: number
  cut: number
  after: Cursor | null
  next: Cursor | null
  rows: number
  omissions: number
}
type Interval = Omit<Page, 'after'> & { pages: number }
type Summary = {
  first: number | null
  rootFloor: number | null
  rootLatest: number | null
  intervals: Interval[]
  omissions: number
  unjoined: number
  evicted: number
  gap: number | null
}
type Saved = { version: 1; key: string; summary: Summary; digest: string }
type Family = {
  key: string
  summary: Summary
  state: 'loading' | 'ready' | 'unavailable'
  buffered: Page[]
  writing?: Promise<void>
  dirty: boolean
  saveFailed: boolean
}

// Bounds on a private navigation aid only. No query is refused or deferred.
// Retain separate space for Role1 and its helpers, preserving the oldest
// unfinished interval in each. Lost hints leave a conservative restart point.
const MAX_PER_GROUP = 12
const MAX_BUFFER = 64

function object(v: unknown): v is JsonObject { return !!v && typeof v === 'object' && !Array.isArray(v) }
function number(v: unknown): v is number { return typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 }
function id(v: unknown): v is string { return typeof v === 'string' && /^[a-zA-Z0-9._:-]{1,192}$/.test(v) }
function check(ok: unknown): asserts ok { if (!ok) throw new Error('invalid_scientific_query_position') }
function earliest(a: number | null, b: number): number { return a === null ? b : Math.min(a, b) }
function initial(): Summary {
  return { first: null, rootFloor: null, rootLatest: null, intervals: [], omissions: 0, unjoined: 0, evicted: 0, gap: null }
}
function reader(e: Root, thread: string): Reader | undefined {
  if (!id(thread) || !e.nativeCustodyId || !e.closedNativeCustodies || e.closedNativeCustodies[e.nativeCustodyId]) return
  if (thread === e.nativeThreadId) return { depth: 0 }
  const child = e.nativeHelpers?.[thread]
  if (!child || child.nativeThreadId !== thread || !child.nativeCustodyId || !child.closedNativeCustodies
      || child.closedNativeCustodies[child.nativeCustodyId] || child.parentThreadId === thread) return
  if (child.parentThreadId === e.nativeThreadId) return { depth: 1, thread }
  if (!id(child.parentThreadId)) return
  const parent = e.nativeHelpers?.[child.parentThreadId]
  if (parent && parent.nativeThreadId === child.parentThreadId && parent.parentThreadId === e.nativeThreadId
      && parent.nativeCustodyId && parent.closedNativeCustodies && !parent.closedNativeCustodies[parent.nativeCustodyId]) {
    return { depth: 2, thread, parent: child.parentThreadId }
  }
}

function focus(since: number) { return { view: 'changes', since } }
function request(since: number, after: Cursor | null = null) {
  return { tool: 'rh_mission_organization', operation: 'list', input: {
    kind: 'research_decisions', focus: focus(since), ...(after && { after: [...after] }) } }
}

// The changes reader binds its keyset to the original upper cut. A lower
// commit is older. Within a commit it advances by increasing exact handles.
// Preserve the exact wire pair; never manufacture or normalize a cursor.
function cursor(value: unknown, mission: string, since: number, cut: number) {
  if (value === null) return null
  check(Array.isArray(value) && value.length === 2 && value[0] === participantDigest([mission, focus(since), cut])
    && typeof value[1] === 'string' && value[1].length <= 512)
  const path: unknown = JSON.parse(value[1])
  check(Array.isArray(path) && path.length === 3 && path[0] === cut && number(path[1])
    && since < path[1] && path[1] <= cut && typeof path[2] === 'string'
    && (path[2] === '' || /^(branch|candidate|context|evidence|strategy):[a-zA-Z0-9][a-zA-Z0-9._:-]{0,191}@[1-9][0-9]*$/.test(path[2])))
  return { pair: [value[0], value[1]] as Cursor, end: path[1], last: path[2] as string }
}

function parse(mission: string, who: Reader, input: JsonObject, output: unknown): Page {
  check(object(input.focus) && number(input.focus.since))
  const since = input.focus.since
  check(object(output) && !output.error && output.mission_id === mission && number(output.project_commit_cut)
    && output.project_commit_cut >= since && object(output.focus)
    && participantDigest(output.focus) === participantDigest(focus(since))
    && participantDigest(input.focus) === participantDigest(focus(since))
    && Array.isArray(output.records) && output.records.length <= 100
    && output.state === (output.records.length ? 'present' : 'none')
    && Array.isArray(output.omissions) && output.omissions.every(x => typeof x === 'string'))
  const cut = output.project_commit_cut
  const prior = cursor(input.after ?? null, mission, since, cut)
  const next = cursor(output.next_after, mission, since, cut)
  if (next) {
    check(!prior || next.end < prior.end || (next.end === prior.end && next.last > prior.last))
    check(output.updates_after_examination === undefined)
  } else {
    const update = output.updates_after_examination
    check(object(update) && update.operation === 'list' && object(update.input)
      && update.input.kind === 'research_decisions' && object(update.input.focus)
      && participantDigest(update.input.focus) === participantDigest(focus(cut)))
  }
  return { reader: who, since, cut, after: prior?.pair ?? null, next: next?.pair ?? null,
    rows: output.records.length, omissions: output.omissions.length }
}

function validated(record: Saved, key: string, mission: string): Summary {
  check(record.version === 1 && record.key === key && record.digest === participantDigest([key, record.summary]))
  const s = record.summary
  check((s.rootLatest === null || number(s.rootLatest))
    && (s.gap === null || number(s.gap)) && number(s.omissions) && number(s.unjoined) && number(s.evicted)
    && Array.isArray(s.intervals) && s.intervals.length <= MAX_PER_GROUP * 2)
  check(s.first === null
    ? s.rootFloor === null && s.rootLatest === null && !s.intervals.length
    : number(s.first) && number(s.rootFloor) && s.rootFloor >= s.first && s.rootFloor <= Math.max(s.first, s.rootLatest ?? 0))
  const keys = new Set<string>()
  let roots = 0
  let retainedOmissions = 0
  const intervals = s.intervals.map(row => {
    const { since, cut, reader: actor, rows, omissions, pages } = row
    check(number(since) && number(cut) && since <= cut && number(rows) && number(omissions) && number(pages) && pages > 0)
    check((actor.depth === 0 && Object.keys(actor).length === 1)
      || (actor.depth === 1 && id(actor.thread) && Object.keys(actor).length === 2)
      || (actor.depth === 2 && id(actor.thread) && id(actor.parent) && actor.parent !== actor.thread && Object.keys(actor).length === 3))
    if (!actor.depth) {
      check(s.rootLatest !== null && s.rootLatest >= cut)
      roots++
    }
    retainedOmissions += omissions
    const identity = participantDigest([actor, since, cut])
    check(!keys.has(identity))
    keys.add(identity)
    const next = cursor(row.next, mission, since, cut)?.pair ?? null
    return { reader: actor, since, cut, rows, omissions, pages, next }
  })
  check(roots <= MAX_PER_GROUP && intervals.length - roots <= MAX_PER_GROUP
    && (roots === 0) === (s.rootLatest === null) && retainedOmissions <= s.omissions)
  // Whitelist the projection, including on malformed or outdated storage.
  return { first: s.first, rootFloor: s.rootFloor, rootLatest: s.rootLatest,
    intervals, omissions: s.omissions, unjoined: s.unjoined, evicted: s.evicted, gap: s.gap }
}

function anchor(s: Summary, value: unknown): boolean {
  if (s.first !== null || !number(value)) return false
  s.first = s.rootFloor = value
  return true
}

function lose(s: Summary, since: number, omissions: number) {
  s.gap = earliest(s.gap, since)
  s.unjoined++
  s.omissions += omissions
}

function advance(s: Summary, page: Page): boolean {
  const { since, cut, reader: actor, next, after } = page
  anchor(s, cut)
  const root = actor.depth === 0
  const key = participantDigest(actor)
  const index = s.intervals.findIndex(item => item.since === since && item.cut === cut && participantDigest(item.reader) === key)
  const old = s.intervals[index]
  // Overlapping first pages, repeat finals and late copies cannot rewind a
  // position or count twice. A foreign or discontinuous tail cannot close it.
  if (old && (!after || !old.next || (next && old.next[0] === next[0] && old.next[1] === next[1]))) return false
  if (after && (!old?.next || after[0] !== old.next[0] || after[1] !== old.next[1])) {
    lose(s, since, page.omissions)
    return true
  }
  if (old) s.intervals.splice(index, 1)
  const entry = { since, cut, reader: actor, pages: (old?.pages ?? 0) + 1, rows: (old?.rows ?? 0) + page.rows,
    omissions: (old?.omissions ?? 0) + page.omissions, next }
  s.intervals.unshift(entry)
  s.omissions += page.omissions
  if (page.omissions) s.gap = earliest(s.gap, since)
  if (root) {
    s.rootLatest = Math.max(s.rootLatest ?? 0, cut)
    // Only completed, omission-free root query chains can join this interval.
    // A helper's evidence or the machine delivery checkpoint never fills it.
    const complete = s.intervals.filter(row => !row.reader.depth && !row.next && !row.omissions)
      .sort((a, b) => a.since - b.since)
    let floor = s.rootFloor!
    for (const row of complete) if (row.since <= floor) floor = Math.max(floor, row.cut)
    s.rootFloor = floor
  }
  const group = s.intervals.filter(row => (row.reader.depth === 0) === root)
  if (group.length > MAX_PER_GROUP) {
    const earliestOpen = group.filter(row => row.next).sort((a, b) => a.since - b.since || a.cut - b.cut)[0]
    const dropped = group.reverse().find(row => row !== earliestOpen && row !== entry)!
    s.intervals.splice(s.intervals.indexOf(dropped), 1)
    if (dropped.next) s.gap = earliest(s.gap, dropped.since)
    s.evicted++
  }
  return true
}

function describe(row: Interval) {
  return { reader: { ...row.reader }, since: row.since, project_commit_cut: row.cut, pages: row.pages, rows: row.rows,
    omissions: row.omissions, ...(row.next ? { request: request(row.since, row.next) } : { terminal_page: true }) }
}

/** Navigation for the effective Role1 root. The caller checks the current
 * office and the native caller. No Core writes, new read, polling or wake.
 * The saved scope follows an execution through a change of native Session,
 * never through succession. A missing observation can require a reread. */
export class ParticipantScientificReading {
  private readonly directory: ParticipantRecordDirectory<Saved>
  private active?: Family
  private readonly pending = new Set<Promise<void>>()

  constructor(private readonly config: { runtime: string; mission: string; workspace: string }) {
    this.directory = new ParticipantRecordDirectory(join(config.runtime, 'participant-scientific-reading'), 'position')
  }

  private family(e: Root): Family | undefined {
    if (e.role !== 'role1' || e.assignmentId !== null || !e.nativeThreadId || e.disposition !== 'continue'
        || (e.phase !== 'running' && e.phase !== 'materialized') || e.pendingStoppedRecovery) return
    const key = participantDigest([this.config.mission, this.config.workspace, e.responsibilityId,
      e.participantId, e.executionId, e.nativeThreadId])
    if (this.active?.key === key) return this.active
    const f: Family = { key, state: 'loading', summary: initial(), buffered: [], dirty: false, saveFailed: false }
    this.active = f
    this.persist(f)
    return f
  }

  // Serialize only the private hint file. Coalesce arrivals during every
  // save, publish a complete snapshot, and leave any prior file intact on a
  // failed read. Neither the tool response nor another worker awaits I/O.
  private persist(f: Family) {
    if (f.writing || f.state === 'unavailable') return
    const task: Promise<void> = Promise.resolve().then(async () => {
      if (f.state === 'loading') {
        const record = await this.directory.load(f.key)
        const restored = record === null ? initial() : validated(record, f.key, this.config.mission)
        f.dirty = anchor(restored, f.summary.first)
        if (f.summary.gap !== null) {
          restored.gap = earliest(restored.gap, f.summary.gap)
          restored.unjoined += f.summary.unjoined
          restored.omissions += f.summary.omissions
          f.dirty = true
        }
        for (const page of f.buffered) if (advance(restored, page)) f.dirty = true
        f.buffered.length = 0
        f.summary = restored
        f.state = 'ready'
      }
      while (f.dirty) {
        const summary = structuredClone(f.summary)
        f.dirty = false
        await this.directory.save(f.key, { version: 1, key: f.key, summary,
          digest: participantDigest([f.key, summary]) })
        f.saveFailed = false
      }
    }).catch(() => {
      if (f.state === 'loading') {
        f.buffered.length = 0
        f.state = 'unavailable'
      } else {
        f.saveFailed = f.dirty = true
      }
    }).finally(() => {
      this.pending.delete(task)
      delete f.writing
      if (f.dirty && !f.saveFailed) this.persist(f)
    })
    f.writing = task
    this.pending.add(task)
  }

  observe(e: Root, threadId: string, input: unknown, output: unknown): void {
    if (!object(input) || input.kind !== 'research_decisions' || !object(input.focus) || input.focus.view !== 'changes') return
    const actor = reader(e, threadId)
    if (!actor) return
    const f = this.family(e)
    if (!f || f.state === 'unavailable') return
    let page: Page
    try { page = parse(this.config.mission, actor, input, output) }
    catch {
      // No raw response, malformed cursor or error text is retained.
      if (!number(input.focus.since)) return
      lose(f.summary, input.focus.since, 0)
      f.dirty = true
      this.persist(f)
      return
    }
    if (f.state === 'loading') {
      anchor(f.summary, page.cut)
      if (f.buffered.length < MAX_BUFFER) f.buffered.push(page)
      else lose(f.summary, page.since, page.omissions)
      return
    }
    if (advance(f.summary, page)) f.dirty = true
    if (f.dirty) this.persist(f)
  }

  overview(e: Root, detailed = false, observed?: unknown): JsonObject | undefined {
    const f = this.family(e)
    if (!f) return
    const s = f.summary
    if (f.state !== 'unavailable' && anchor(s, observed)) f.dirty = true
    if (f.dirty) this.persist(f)
    const history = request(0)
    if (f.state !== 'ready') return { state: f.state, history,
      meaning: 'No current Role1 query position confirmed. Use the last personally examined cut if known.' }
    const open = s.intervals.filter(row => row.next).sort((a, b) => a.since - b.since || a.cut - b.cut)
    const latest = s.intervals[0]
    const newer = s.rootLatest ?? s.first ?? 0
    const revisit = Math.min(s.rootFloor ?? 0, s.gap ?? newer)
    return {
      state: 'ready', persistence: f.saveFailed ? 'failed' : f.writing || f.dirty ? 'pending' : 'saved',
      first_observed_cut: s.first, history, newer: request(newer),
      resume: open.length ? describe(open[0]!) : null, pending_intervals: open.length,
      latest: latest ? { reader: { ...latest.reader }, since: latest.since, project_commit_cut: latest.cut,
        terminal_page: !latest.next, omissions: latest.omissions } : null,
      ...(s.gap !== null || revisit < newer ? { revisit: request(revisit) } : {}),
      omissions: s.omissions, unjoined_pages: s.unjoined, evicted_intervals: s.evicted,
      ...(detailed && { intervals: s.intervals.map(describe) }),
      meaning: 'Changes query returns for this Role1 execution only. No proof of delivery, reading, understanding, acceptance or action. ' +
        'Resume with the same reader and request even after empty pages. Newer starts after the latest root query cut or first observation. ' +
        'If the reader changed, restart from its since. Revisit gaps separately. History starts at zero. Earlier activity is unknown. A successor starts fresh.',
    }
  }

  /** Optional orderly close only. Interrupting this aid cannot invalidate work. */
  async flush(): Promise<void> {
    while (this.pending.size) await Promise.all(this.pending)
  }
}
