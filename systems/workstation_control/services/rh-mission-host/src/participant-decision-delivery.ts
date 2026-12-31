import { join } from 'node:path'
import { participantDigest, ParticipantRecordDirectory, type ParticipantCommunications } from './participant-communications.js'
import type { JsonObject, OrganizationReadRequest } from './mission-bridge.js'

type Cursor = readonly [string, string]
interface Position {
  mission_id: string
  since: number
  through: number
  cut: number
  after: Cursor | null
}

interface Dependencies {
  mission: string
  runtime: string
  workspace: string
  enabled(): boolean
  read(request: OrganizationReadRequest, signal: AbortSignal): Promise<JsonObject>
  opening(executionId: string, participantId: string, thread: string): 'inherited' | 'formulate_first' | 'unknown' | null
  /** Effective office from current in-memory organization only. */
  office?(participantId: string): string | null
  report: ParticipantCommunications['reportOwnerEvent']
}

type Work = {
  kind: 'assignment' | 'responsibility'
  id: string
  responsibility: string
  participant: string
  executive: string
}

type Notice = {
  work: Work
  recipient: string
  executive: boolean
  contributors: string[]
  message: Parameters<Dependencies['report']>[0]
}

// Preview size only. All changes, including repeated revisions by one
// contributor, stay available from Core's full changes reader.
const RECENT_KEYS = 8
// One journal window in Core's changes reader. This is an optional starting
// point for an explicit read. It never advances delivery or a reader's cut.
const RECENT_COMMITS = 64
function changesSince(since: number) {
  return { tool: 'rh_mission_organization', operation: 'list',
    input: { kind: 'research_decisions', focus: { view: 'changes', since } } }
}

type SourceKey = {
  id: string
  contributor: string | null
  origin_project_commit: number
  change_project_commit: number
}

// This limit is for the in-memory attribution sample, never worker activity.
// Keep one pointer per submitter, then collapse the oldest into a visible
// remainder. No retained pages, roster traversal or extra journal reads.
const MAX_SUBMITTERS = 512
type Bucket = { sources: number; newest: SourceKey | null }
type Submission = { office: string | null; sources: number; newest: SourceKey }
function empty(): Bucket { return { sources: 0, newest: null } }

function combine(bucket: Bucket, row: SourceKey, sources = 1) {
  bucket.sources += sources
  // Position within a single commit carries no chronological meaning.
  const old = bucket.newest
  if (!old || row.change_project_commit > old.change_project_commit ||
      (row.change_project_commit === old.change_project_commit && row.id > old.id)) bucket.newest = row
}
function copy(bucket: Bucket) {
  return { sources: bucket.sources, newest: bucket.newest && { ...bucket.newest } }
}

class OfficePreview {
  private since: number | null = null
  private total = 0
  private readonly submitters = new Map<string, Submission>()
  private changed = empty()
  private missing = empty()
  private unattributed = empty()
  private evicted = empty()

  constructor(private readonly resolve: (participant: string) => string | null) {}

  private office(participant: string): string | null {
    try {
      const result = this.resolve(participant)
      return typeof result === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,191}$/.test(result) ? result : null
    } catch { return null }
  }

  reset() {
    this.since = null
    this.total = 0
    this.submitters.clear()
    this.changed = empty()
    this.missing = empty()
    this.unattributed = empty()
    this.evicted = empty()
  }

  observe(since: number, rows: readonly { row: SourceKey }[]) {
    this.since ??= since
    this.total += rows.length
    for (const { row } of rows) {
      const who = row.contributor
      if (who === null) {
        combine(this.unattributed, row)
        continue
      }
      const office = this.office(who)
      const prior = this.submitters.get(who)
      if (prior) this.submitters.delete(who)
      if (prior && prior.office === office) {
        combine(prior, row)
        this.submitters.set(who, prior)
        continue
      }
      if (prior) combine(office && prior.office ? this.changed : this.missing, prior.newest, prior.sources)
      this.submitters.set(who, { office, sources: 1, newest: row })
      if (this.submitters.size > MAX_SUBMITTERS) {
        const [id, removed] = this.submitters.entries().next().value!
        this.submitters.delete(id)
        combine(this.evicted, removed.newest, removed.sources)
      }
    }
  }

  overview() {
    const changed = { ...this.changed }
    const missing = { ...this.missing }
    const offices = new Map<string, Bucket & { submitters: number }>()
    for (const [who, group] of this.submitters) {
      const office = group.office && this.office(who)
      if (!office || office !== group.office) {
        combine(office ? changed : missing, group.newest, group.sources)
        continue
      }
      let row = offices.get(office)
      if (!row) {
        row = { ...empty(), submitters: 0 }
        offices.set(office, row)
      }
      row.submitters++
      combine(row, group.newest, group.sources)
    }
    return {
      since: this.since, observed_sources: this.total,
      offices: Array.from(offices, ([responsibility_id, row]) => ({
        responsibility_id, submitters: row.submitters, ...copy(row),
      })),
      changed: copy(changed), missing: copy(missing), unattributed: copy(this.unattributed), evicted: copy(this.evicted),
      meaning: 'Sources since preview reset. Offices match at observation and display. Supervision at submission can differ. ' +
        'Changed or missing office, unknown submitter and evictions are separate. Counts can include a partial commit. ' +
        'Check omissions, gaps and lag. Activity can be missing. No reading is implied.',
    }
  }
}

function requireShape(condition: unknown): asserts condition {
  if (!condition) throw new Error('invalid_decision_delivery_read')
}

function object(value: unknown): JsonObject {
  requireShape(value && typeof value === 'object' && !Array.isArray(value))
  return value as JsonObject
}

function name(value: unknown): string {
  requireShape(typeof value === 'string' && value.length > 0 && !value.includes('\0'))
  return value
}

function count(value: unknown): number {
  requireShape(typeof value === 'number' && Number.isSafeInteger(value) && value >= 0)
  return value
}

function cursor(value: unknown): Cursor | null {
  if (value === null) return null
  requireShape(Array.isArray(value) && value.length === 2)
  return [name(value[0]), name(value[1])]
}

function reference(value: unknown, handle: unknown): JsonObject {
  const ref = object(value)
  requireShape(name(handle) === name(ref.kind) + ':' + name(ref.identity) + '@' + count(ref.revision) &&
    /^[a-f0-9]{64}$/.test(name(ref.payload_sha256)))
  return { kind: ref.kind, identity: ref.identity, revision: ref.revision, payload_sha256: ref.payload_sha256 }
}

function work(value: unknown): Work | null {
  if (value === null || value === undefined) return null
  const row = object(value)
  if (row.work_disposition !== 'continue' || row.lifecycle !== 'active') return null
  requireShape(row.kind === 'responsibility' || row.kind === 'assignment')
  return { kind: row.kind, id: name(row.id), responsibility: name(row.responsibility_id),
    participant: name(row.holder_participant_id), executive: name(row.executive_participant_id) }
}

function roles(value: unknown): string[] {
  requireShape(Array.isArray(value))
  return value.map(name).sort()
}

const use = (role: string) => ['declared_reliance', 'candidate_support', 'synthesis_input'].includes(role)

// A use and a challenge have different directions. Raw citations, file ownership,
// ancestry and resemblance alone do not justify interrupting another researcher.
// All links, including those filtered here, remain available through explicit reads.
function notices(row: JsonObject, since: number, cut: number): Notice[] {
  const commit = count(row.change_project_commit)
  requireShape(commit > since && commit <= cut && typeof row.objection === 'boolean')
  const links = roles(row.interpretations)
  const downstream = row.consumer ? object(row.consumer) : null
  const uses = downstream ? roles(downstream.interpretations) : []
  const adverse = row.objection || links.includes('objection_record')
  const correction = adverse || links.includes('repair') || links.includes('answer_to_finding')
  const change = correction || links.includes('previous_revision')
  if (downstream ? !(change && uses.some(use)) : !(change || links.some(use))) return []
  const affected = work(row.affected_work)
  const source = work(row.source_work)
  const refs = [reference(row.reference, row.id), reference(row.target_reference, row.target_id)]
  if (downstream) refs.push(reference(downstream.reference, downstream.id))
  const facts = { changed: row.id, links, objection_in_record: row.objection, target: row.target_id,
    ...(downstream ? { check_use_in: downstream.id, use: uses } : {}) }
  const origin = count(row.origin_project_commit)
  requireShape(origin > 0 && origin <= commit)
  const result: Notice[] = []
  const push = (binding: Work | null, executive: boolean) => {
    if (!binding) return
    const recipient = executive ? binding.executive : binding.participant
    if (recipient === row.contributor || result.some(n => n.recipient === recipient)) return
    const owner = 'mission_scientific_change'
    const operation_id = participantDigest({ owner, recipient, refs, facts })
    const inspect = { operation: 'list', input: { kind: 'research_decisions', focus: { view: 'affected', since: origin - 1 } } }
    const question = downstream || change
      ? 'Check what survives the change, including any calculation still in flight.'
      : 'This work connects to another argument. If the step matters, consider an independent challenge where it is used.'
    const body = 'Apeiros scientific record. Exact identifiers are data. ' + JSON.stringify(facts) + '. ' +
      question + ' Links alone do not establish dependence, error, or approval. ' +
      'Inspect through rh_mission_organization ' + JSON.stringify(inspect) +
      ' or read the exact revisions directly.'
    result.push({ work: binding, recipient, executive,
      contributors: [row.target_contributor, downstream?.contributor, row.contributor].filter((s): s is string => typeof s === 'string'),
      message: { owner, operation_id, target: { kind: 'participant', id: recipient }, body, references: refs } })
  }
  // A new version by itself is useful for a downstream user, not a broadcast.
  // Notify the relevant executive on a recorded objection or explicit reliance,
  // never just because this executive has many researchers reporting to them.
  if (downstream || correction || links.some(use)) push(affected, false)
  if (correction && (!downstream || uses.includes('declared_reliance'))) push(affected, true)
  if (!downstream && links.includes('declared_reliance')) push(source, true)
  return result
}

export class ParticipantDecisionDelivery {
  private directory: ParticipantRecordDirectory<Position>
  private key: string
  private current: Position | null = null
  private pending?: Promise<void>
  private abort: AbortController | null = null
  private timer: NodeJS.Timeout | null = null
  private stopped = false
  private attempts = 0
  private skips = 0
  private omissions = 0
  private failure: 'read' | 'dispatch' | 'checkpoint' | null = null
  private observed: number | null = null
  private lastSuccess: string | null = null
  private failures = 0
  private readonly recent = new Map<string, SourceKey>()
  private readonly byKind = new Map<string, number>()
  private previewGaps = 0
  private previewSince: number | null = null
  private readonly teams?: OfficePreview

  constructor(private readonly deps: Dependencies) {
    this.key = participantDigest({ mission: deps.mission, workspace: deps.workspace })
    this.directory = new ParticipantRecordDirectory(join(deps.runtime, 'participant-decisions'), 'position')
    if (deps.office) this.teams = new OfficePreview(deps.office.bind(deps))
  }

  status() {
    return { through: this.current?.through ?? null, cut: this.current?.cut ?? null, observed: this.observed,
      last_success: this.lastSuccess, failure: this.failure, consecutive_failures: this.failures,
      recorded_attempts: this.attempts, ineligible: this.skips, omissions: this.omissions, reading: !!this.abort }
  }

  /** Called only for the effective Role1. No Store or mailbox access here.
   * Delivery's durable checkpoint is never an executive's reading position. */
  overview(): JsonObject {
    const { through, cut, observed, last_success, failure, omissions } = this.status()
    const recent = Array.from(this.recent.values(), row => ({ ...row })).reverse()
    const previewed = Array.from(this.byKind.values()).reduce((total, count) => total + count, 0)
    return {
      through, cut, observed, last_success, failure, omissions,
      lag: observed !== null && through !== null && observed >= through ? observed - through : null,
      preview_since: this.previewSince, preview_gaps: this.previewGaps,
      ...(this.teams && { teams: this.teams.overview() }),
      sources_by_kind: Object.fromEntries(this.byKind), recent, outside_sample: previewed - recent.length,
      read_recent: recent.length ? { tool: 'rh_mission_research_read', mode: 'retrieve',
        selection: { mode: 'read', ids: recent.map(row => row.id), purpose: 'Inspect exact revisions and qualifications.' } } : null,
      recent_changes: observed === null ? null : changesSince(Math.max(0, observed - RECENT_COMMITS)),
      catch_up: changesSince(0),
      meaning: 'Host scan across all teams. Lag counts project commits through the latest observation. ' +
        'Recent is a sample by submitter since this Host started. Counts can include a partial commit. ' +
        'Outside_sample counts observed revisions absent from the sample. Omissions and preview gaps are separate. ' +
        'Recent_changes starts up to 64 commits before the latest observation. Catch_up starts at zero. ' +
        'For updates set since to your last examined cut. Keep focus unchanged and pass next_after as after through empty pages. ' +
        'After examining all pages and checking omissions, reuse updates_after_examination. No reading or acceptance implied.',
    }
  }

  private observeSources(page: JsonObject, prior: Position, cut: number) {
    // Only after the existing page checkpoint succeeds. Failure, interruption
    // and replay before then cannot double count a revision or trigger a note.
    this.previewSince ??= prior.through
    try {
      const activity = object(page.source_activity)
      requireShape(typeof activity.security_refresh === 'boolean' && Array.isArray(activity.sources))
      const sources = activity.sources.map(value => {
        const row = object(value)
        const id = name(row.id)
        const ref = reference(row.reference, id)
        const kind = name(ref.kind)
        const change = count(row.change_project_commit)
        const origin = count(row.origin_project_commit)
        const contributor = row.contributor === null ? null : name(row.contributor)
        requireShape(['branch', 'candidate', 'context', 'evidence', 'strategy'].includes(kind) &&
          /^[A-Za-z0-9][A-Za-z0-9._:-]{0,191}$/.test(name(ref.identity)) && count(ref.revision) > 0 &&
          origin > 0 && origin <= change && change > prior.through && change <= cut &&
          (contributor === null || contributor.length <= 192))
        return { kind, row: { id, contributor, origin_project_commit: origin, change_project_commit: change } }
      })
      if (activity.security_refresh) {
        this.recent.clear()
        this.teams?.reset()
      }
      this.teams?.observe(prior.through, sources)
      for (const { kind, row } of sources) {
        this.byKind.set(kind, (this.byKind.get(kind) ?? 0) + 1)
        const key = row.contributor === null ? 'source:' + row.id : 'participant:' + row.contributor
        this.recent.delete(key)
        this.recent.set(key, row)
        if (this.recent.size > RECENT_KEYS) this.recent.delete(this.recent.keys().next().value!)
      }
    } catch {
      // A preview problem never blocks the original affected-work path.
      this.recent.clear()
      this.teams?.reset()
      this.previewGaps++
    }
  }

  update(): void {
    if (!this.active()) {
      if (this.timer) clearTimeout(this.timer)
      this.timer = null
      this.abort?.abort()
      return
    }
    if (!this.pending && !this.timer) this.schedule(0)
  }

  private active() { return !this.stopped && this.deps.enabled() }

  private schedule(delay: number) {
    this.timer = setTimeout(() => {
      this.timer = null
      if (!this.active()) return
      this.pending = this.advance().finally(() => {
        delete this.pending
        if (!this.active()) return
        const behind = this.current && (this.current.after || this.current.through < (this.observed ?? 0))
        this.schedule(this.failure ? Math.min(60_000, 1000 * 2 ** Math.min(6, this.failures)) : behind ? 50 : 8_000)
      })
    }, delay)
    this.timer.unref()
  }

  async close() {
    this.stopped = true
    this.update()
    await this.pending
  }

  // All reads run outside participant tools, writer admission and account
  // handoff. Stop at the last durable page on a hold or uncertain receipt.
  // Replaying a page submits the same immutable owner operations.
  async advance(): Promise<void> {
    if (!this.active() || this.abort) return
    const controller = this.abort = new AbortController()
    const signal = controller.signal
    const check = () => {
      signal.throwIfAborted()
      if (!this.active()) throw new Error('participant_decision_delivery_held')
    }
    let phase: NonNullable<ParticipantDecisionDelivery['failure']> = 'read'
    try {
      this.current ??= await this.directory.load(this.key)
      const pos = this.current
      if (pos) {
        requireShape(pos.mission_id === this.deps.mission && count(pos.since) <= count(pos.through) &&
          pos.through <= count(pos.cut) && (cursor(pos.after) ? pos.through < pos.cut : pos.since === pos.cut))
      }
      check()
      const page = await this.deps.read({ mode: 'decision_delivery',
        ...(pos ? { since: pos.since, ...(pos.after ? { after: pos.after } : {}) } : {}) }, signal)
      check()
      requireShape(page.mission_id === this.deps.mission)
      const cut = count(page.project_commit_cut)
      let through = cut
      let after: Cursor | null = null
      let omitted = 0
      if (pos) {
        this.observed = count(page.organization_commit_cut)
        through = count(page.complete_through)
        after = cursor(page.next_after)
        requireShape(this.observed >= cut && through >= pos.through && through <= cut && (after ? through < cut : through === cut)
          && (pos.after ? cut === pos.cut && participantDigest(after) !== participantDigest(pos.after) : cut >= pos.since)
          && Array.isArray(page.records) && Array.isArray(page.omissions))
        omitted = page.omissions.length
        const batch = new Map<string, Notice>()
        for (const value of page.records) {
          for (const n of notices(object(value), pos.since, cut)) batch.set(n.message.operation_id, n)
        }
        phase = 'dispatch'
        const documents = new Map<string, JsonObject>()
        const record = async (kind: string, id: string) => {
          const key = kind + ':' + id
          const cached = documents.get(key)
          if (cached) return cached
          check()
          const result = await this.deps.read({ mode: 'read', kind, id }, signal)
          requireShape(Array.isArray(result.records) && result.records.length === 1)
          const stored = object(result.records[0])
          requireShape(stored.record_id === id)
          const doc = object(stored.document)
          documents.set(key, doc)
          return doc
        }
        for (const n of batch.values()) {
          check()
          const binding = n.work
          const owner = await record('responsibility', binding.responsibility)
          const assignment = binding.kind === 'assignment' ? await record('assignment', binding.id) : null
          // If supervision or custody moved after this read, reconstruct the
          // affected party from Core before saving ANY receipt for that party.
          requireShape(owner.current_holder_participant_id === binding.executive &&
            (!assignment || (assignment.responsibility_id === binding.responsibility &&
              assignment.current_holder_participant_id === binding.participant)))
          const person = await record('participant', n.recipient)
          const role = n.executive || !assignment ? ['executive', 'role1'] : ['researcher']
          const ordinary = role.includes(String(person.role)) && person.status === 'active' &&
            owner.lifecycle === 'active' && (!assignment || assignment.lifecycle === 'active') &&
            (n.executive || !assignment ? person.responsibility_id === binding.responsibility : person.assignment_id === binding.id)
          const initial = ordinary && person.execution_id && person.native_thread_id ?
            this.deps.opening(name(person.execution_id), n.recipient, name(person.native_thread_id)) : null
          // Never put inherited suggestions in an independent opening. An
          // exact submission of their own is evidence they are already working.
          if (!initial || (initial !== 'inherited' && !n.contributors.includes(n.recipient))) {
            this.skips++
            continue
          }
          check()
          // Give the addressed person usable, read-only selectors. Do not
          // scan all of their past calculations or imply a command depends
          // on the changed result. The live owner resolves its present state.
          const registered = { action: 'list', execution_id: person.execution_id }
          const commands = { ...registered, native_thread_id: person.native_thread_id }
          await this.deps.report({ ...n.message,
            operation_id: participantDigest([n.message.operation_id, commands]),
            body: n.message.body + ' Your calculations via rh_mission_calculation ' +
              JSON.stringify(registered) + ' for registrations or ' + JSON.stringify(commands) +
              ' for root commands. Check other users and saved work before changing a run.' })
          this.attempts++
        }
      } else {
        // An installation begins at the current cut. Historical and unlinked
        // work stays explicitly discoverable without replaying the archive.
        this.observed = cut
      }
      check()
      phase = 'checkpoint'
      if (!pos || pos.after || pos.through !== through || after) {
        const next = { mission_id: this.deps.mission, since: pos && after ? pos.since : cut, through, cut, after }
        await this.directory.save(this.key, next)
        this.current = next
        if (pos) this.observeSources(page, pos, cut)
      }
      this.omissions += omitted
      this.lastSuccess = new Date().toISOString()
      this.failure = null
      this.failures = 0
    } catch {
      // This is an independent research aid. Report the stalled position to
      // the operator, never publish raw errors to workers or fail their work.
      if (!signal.aborted && this.active()) {
        this.failure = phase
        this.failures++
      }
    } finally {
      this.abort = null
    }
  }
}
