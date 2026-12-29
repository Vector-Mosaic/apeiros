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

  constructor(private readonly deps: Dependencies) {
    this.key = participantDigest({ mission: deps.mission, workspace: deps.workspace })
    this.directory = new ParticipantRecordDirectory(join(deps.runtime, 'participant-decisions'), 'position')
  }

  status() {
    return { through: this.current?.through ?? null, cut: this.current?.cut ?? null, observed: this.observed,
      last_success: this.lastSuccess, failure: this.failure, consecutive_failures: this.failures,
      recorded_attempts: this.attempts, ineligible: this.skips, omissions: this.omissions, reading: !!this.abort }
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
