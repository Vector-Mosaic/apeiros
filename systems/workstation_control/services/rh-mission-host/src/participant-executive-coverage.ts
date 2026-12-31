import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { teamSizing } from './participant-team-balance.js'
import type { HandbackSummary, ParticipantCommunications } from './participant-communications.js'

function before(a: HandbackSummary, b: HandbackSummary): boolean {
  return (a.requested_at ?? a.recorded_at) < (b.requested_at ?? b.recorded_at)
}

type RecordHead = { record_kind: string; record_id: string; revision: number; payload_digest?: string; document: JsonObject }
type Live = Readonly<ParticipantExecutionRecord>
type Presentation = { serial: number; facts?: Set<string> }
function obj(v: unknown): v is JsonObject { return !!v && typeof v === 'object' && !Array.isArray(v) }

function supervision(owner: string) {
  return { operation: 'list', input: { kind: 'research_coverage', focus: { view: 'supervision', responsibility_id: owner } } }
}

function inspect(kind: 'responsibility' | 'assignment', id: string) {
  return { operation: 'organization', target: { kind, id } }
}

// Only a current observation contributes to executive coverage. Retained
// dispositions from earlier releases cannot become live work or an alert.
function continuation(member: Live | undefined) {
  if (!member || member.disposition !== 'continue' || member.pendingStoppedRecovery
      || (member.phase !== 'running' && member.phase !== 'materialized')) return
  const p = member.turnProgress
  if (!p || p.revisionPending) return
  if (p.state === 'blocked' || p.state === 'uncertain') return p
  if (p.pending) return
  if (p.state === 'active') return member.phase === 'running' ? p : undefined
  if (p.state === 'starting' || p.state === 'cooldown' || p.state === 'draining') return p
}

function counts() {
  return { held_assignments: 0, suspended_assignments: 0, not_running: 0, running: 0, active: 0, draining: 0,
    other: 0, unknown: 0, blocked_or_uncertain: 0, stopped: 0, failed: 0, transferred: 0 }
}
type Counts = ReturnType<typeof counts>
function running(c: Counts, p: ReturnType<typeof continuation>) {
  const state = p?.state
  c.running++
  if (!state) c.unknown++
  else if (state === 'draining' || state === 'active') c[state]++
  else c.other++
  if (state === 'blocked' || state === 'uncertain') c.blocked_or_uncertain++
}
function inactive(c: Counts, state: unknown) {
  c.not_running++
  if (state === 'failed' || state === 'stopped') c[state]++
}

function transfer(assignment: JsonObject, owner: string): string | undefined {
  const route = assignment.supervision
  if (obj(route) && route.destination_responsibility_id === owner && route.source_responsibility_id !== owner
      && typeof route.operation_id === 'string') return route.operation_id
}

const sizingMeaning = 'Apeiros balances active ordinary assignments across one team per ten people rounded up. During placement, unavailable leaders retain their share of existing assignments until they can take part. Scientific offices can remain active without routine reports. Check placement exceptions and unresolved decisions.'

const localDirection = 'Redirect local work with revise_assignment and check the result. Use set_work_state only for genuine temporary suspension with a reason and reopening condition, then resume with active. To propose ending work or replacing a researcher, send Role1 the exact assignment, holder, grounds and obligations via rh_mission_message. Keep useful work moving while Role1 decides.'
const missionDirection = 'Direct strategy and resources across teams. Leave ordinary direction to each executive. Only you decide whether to end or replace a researcher anywhere in the Mission. Examine the evidence yourself, on your initiative or on a recommendation. A stopped holder alone settles nothing.'

function count(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : undefined
}

/** Live execution state is separate from Core's authorized snapshot of work.
 * A transfer can occur between reads. A mismatch is unknown, never a reason
 * to inspect another holder or disclose stale information. */
export class ExecutiveCoverage {
  constructor(private readonly organization: ReadonlyMap<string, RecordHead>,
    private readonly execution: (id: string) => Live | null,
    private readonly handbacks?: ParticipantCommunications['handbacks']) {}

  // Historical correspondence is inspectable on the assignment. It is never
  // a live obligation, trigger or conclusion about the holder's current work.
  private readonly holders = new Map<string, Set<string>>()

  private history(id: string, holder: string, owner: string) {
    if (!this.handbacks) return
    let total = 0, partial = false
    let first: HandbackSummary | undefined, recent: HandbackSummary | undefined
    const ids = new Set(this.holders.get(id))
    ids.add(holder)
    const pages: JsonObject[] = []
    for (const target of ids) {
      const person = this.organization.get('participant:' + target)?.document
      if (person?.assignment_id !== id || person.role !== 'researcher' || person.responsibility_id !== owner
          || (target !== holder && person.status !== 'retired')) continue
      const rows = this.handbacks(target, id)
      if (!rows) { partial = true; continue }
      if (rows.length === 0) continue
      total += rows.length
      for (const row of rows) {
        if (!first || before(row, first)) first = row
        if (!recent || recent.recorded_at < row.recorded_at) recent = row
      }
      pages.push({ operation: 'list', view: 'reports', target: { kind: 'participant', id: target },
        reference: { kind: 'research_handback', assignment_id: id } })
    }
    if (!total && !partial) return
    const link = (item: HandbackSummary) => ({
      requested_at: item.requested_at, time_basis: item.time_basis, recorded_at: item.recorded_at,
      read: { operation: 'read', message_id: item.message_id },
      ...(item.handling ? { noted_by: item.handling.participant_id, noted_at: item.handling.recorded_at } : {}),
    })
    return {
      historical: true, status: partial ? 'incomplete' : 'indexed', observed_at: new Date().toISOString(),
      retained: total, tool: 'rh_mission_message', reports: pages,
      ...(first && { earliest_filing: link(first) }),
      ...(recent && { latest_filing: link(recent) }),
      meaning: 'Earlier correspondence only. Check current work separately. A request_mtime estimates the original filing time.',
    }
  }

  private executive(owner: string, holder: unknown): Live | undefined {
    if (typeof holder !== 'string') return
    const office = this.organization.get('responsibility:' + owner)?.document
    const person = this.organization.get('participant:' + holder)?.document
    if (office?.lifecycle !== 'active' || office.current_holder_participant_id !== holder
        || person?.status !== 'active' || person.assignment_id !== null || person.responsibility_id !== owner
        || typeof person.execution_id !== 'string') return
    const e = this.execution(person.execution_id)
    if (e && e.nativeThreadId && e.assignmentId === null && e.responsibilityId === owner
        && ((e.role === 'role1' && office.role === 'role1') || (e.role === 'executive' && office.role === 'investigation'))
        && e.role === person.role && e.participantId === holder
        && e.executionId === person.execution_id && e.nativeThreadId === person.native_thread_id
        && e.launchId === person.launch_id && e.phase !== 'retired') return e
  }

  private currentExecutive(actor: Live): boolean {
    if ((actor.role !== 'role1' && actor.role !== 'executive') || actor.assignmentId !== null) return false
    const current = this.executive(actor.responsibilityId, actor.participantId)
    return !!current && current.executionId === actor.executionId && current.role === actor.role
      && this.organization.get('participant:' + actor.participantId)?.document.execution_state === 'running'
      && current.disposition === 'continue' && !current.pendingStoppedRecovery
      && (current.phase === 'running' || current.phase === 'materialized')
      && current.nativeThreadId === actor.nativeThreadId && current.launchId === actor.launchId
  }

  observesMission(actor: Live): boolean {
    return actor.role === 'role1' && this.currentExecutive(actor)
  }

  /** Identify the submitter's office in this organization snapshot. A
   * recovered launch can still name an earlier supervisor. A missing
   * binding leaves the change visible without assigning it to a team. */
  scientificOffice(participantId: string): string | null {
    const row = this.organization.get('participant:' + participantId)?.document
    const owner = row?.responsibility_id
    if (!row || typeof owner !== 'string') return null
    if (row.assignment_id === null) return this.executive(owner, participantId) ? owner : null
    if (typeof row.assignment_id !== 'string' || typeof row.execution_state !== 'string') return null
    return this.member(participantId, owner, row.assignment_id, row.execution_state) ? owner : null
  }

  private visible(actor: Live, owner: string) {
    if (owner === actor.responsibilityId) return true
    if (actor.role !== 'role1') return false
    const office = this.organization.get('responsibility:' + owner)?.document
    return office?.role === 'investigation' && office.lifecycle === 'active'
      && office.parent_responsibility_id === actor.responsibilityId
      && office.mission_id === this.organization.get('responsibility:' + actor.responsibilityId)?.document.mission_id
  }

  private member(holder: string, responsibility: string, assignment: string,
    state: unknown = 'running', suspended = false): Live | undefined {
    const h = this.organization.get('participant:' + holder)?.document
    const a = this.organization.get('assignment:' + assignment)?.document
    const office = this.organization.get('responsibility:' + responsibility)?.document
    if (!a || a.lifecycle !== (suspended ? 'suspended' : 'active') || a.current_holder_participant_id !== holder || a.responsibility_id !== responsibility
        || a.role !== 'researcher' || a.formal_scope != null || this.held(responsibility, a)
        || office?.lifecycle !== 'active' || office.mission_id !== a.mission_id
        || !h || h.mission_id !== a.mission_id || h.status !== 'active' || h.execution_state !== state || h.role !== 'researcher'
        || h.assignment_id !== assignment || h.responsibility_id !== responsibility || typeof h.execution_id !== 'string') return
    const e = this.execution(h.execution_id)
    if (e && e.nativeThreadId && e.formalGrant == null && e.participantId === holder && e.role === 'researcher' && e.assignmentId === assignment
        && e.executionId === h.execution_id && e.nativeThreadId === h.native_thread_id
        && e.launchId === h.launch_id && e.phase !== 'retired') return e
  }

  private recommendation(owner: string, id: string, holder: string, head: RecordHead) {
    const office = this.organization.get('responsibility:' + owner)?.document
    const parent = office?.parent_responsibility_id
    if (office?.role !== 'investigation' || typeof parent !== 'string') return
    const top = this.organization.get('responsibility:' + parent)?.document
    if (top?.role !== 'role1' || top.lifecycle !== 'active' || top.mission_id !== office.mission_id) return
    return {
      tool: 'rh_mission_message', operation: 'send', target: { kind: 'responsibility', id: parent },
      references: [{ kind: 'assignment', id, revision: head.revision, payload_digest: head.payload_digest, holder_participant_id: holder }],
      supply: ['operation_id', 'body'],
      body_guidance: 'Proposed end or replacement, reasons and work to preserve. A message changes no appointment.',
    }
  }

  async details(rows: unknown[], actor: Live): Promise<void> {
    this.describe(rows, actor, false)
  }

  helperDetails(rows: unknown[], actor: Live): void {
    this.describe(rows, actor, true)
  }

  /** Join the authorized page synchronously. Reuse only action guards that
   * Core actually returned and that still match the current assignment.
   * A helper gets the observation only, never the parent's action hints. */
  private describe(rows: unknown[], actor: Live, helper: boolean): void {
    const authorized = this.currentExecutive(actor)
    for (const row of rows) {
      if (!obj(row) || row.role !== 'researcher' || row.kind !== 'assignment') continue
      delete row.host_continuation
      delete row.host_handbacks
      delete row.inspect_holder
      delete row.assignment_actions
      if (!authorized) continue
      const { id, holder_participant_id: holder, responsibility_id: owner } = row
      const suspended = row.lifecycle === 'suspended' && row.work_disposition === 'suspend'
      if (typeof id !== 'string' || typeof holder !== 'string' || typeof owner !== 'string'
          || row.blocked_by != null || !this.visible(actor, owner)
          || (!suspended && (row.work_disposition !== 'continue' || (row.lifecycle !== undefined && row.lifecycle !== 'active')))) continue
      const head = this.organization.get('assignment:' + id)
      if (!head || (row.revision !== undefined && row.revision !== head.revision)
          || (row.payload_digest !== undefined && row.payload_digest !== head.payload_digest)) continue
      const guarded = row.revision === head.revision && !!head.payload_digest && row.payload_digest === head.payload_digest
      const state = row.holder_execution_state
      if (helper && (!guarded || state !== 'running' || suspended)) continue
      const member = this.member(holder, owner, id, state, suspended)
      if (!member || member.pendingStoppedRecovery) continue
      if (state === 'running' && !suspended) {
        if (member.disposition !== 'continue' || (member.phase !== 'running' && member.phase !== 'materialized')) continue
        const p = continuation(member)
        if (p) row.host_continuation = { state: p.state, phase: member.phase, updated_at: member.updatedAt,
          ...((p.state === 'blocked' || (!helper && p.state === 'uncertain')) && p.reason ? { reason: p.reason } : {}) }
        if (helper) continue
        const history = this.history(id, holder, owner)
        if (history) row.host_handbacks = history
      } else {
        // Guarded organizational decisions still matter after the holder
        // stops. Never pass an old turn off as a current observation.
        if (!guarded || !((suspended && state === 'suspended' && member.phase === 'suspended' && member.disposition === 'suspend')
            || (state === 'stopped' && member.phase === 'completed')
            || (state === 'failed' && member.phase === 'failed'))) continue
      }
      row.inspect_holder = { tool: 'rh_mission_inspect', ...inspect('assignment', id) }
      if (!guarded) continue
      const mission = actor.role === 'role1'
      const target = { target_kind: 'assignment', target_id: id }
      const recommend = mission ? undefined : this.recommendation(owner, id, holder, head)
      row.assignment_actions = {
        tool: 'rh_mission_organization',
        guard: { expected_revision: row.revision, expected_payload_digest: row.payload_digest },
        ...(!suspended && { revise_assignment: { assignment_id: id, supply: ['instructions', 'reason'] } }),
        set_work_state: { ...target, supply: ['state', 'reason'], temporary_states: [suspended ? 'active' : 'suspended'],
          ...(mission && { terminal_states: ['completed', 'withdrawn'] }) },
        ...(recommend && { recommend_to_role1: recommend }),
        ...(mission && {
          prepare_successor: { ...target, supply: ['participant_id', 'launch_id'] },
          transfer_responsibility: { ...target, expected_holder_participant_id: holder, supply: ['successor_participant_id'] },
          judgment: 'Consider redirection first. Give grounds for ending work. For replacement, check existing preparations, verify the bound successor and current holder before transfer, then confirm actual recovery.',
        }),
      }
    }
  }

  /** One linear join, restricted to the assignments in the caller's Core
   * response. Never relabel a lifecycle, start a turn or scan histories. */
  orient(output: JsonObject, actor: Live): void {
    if (!this.currentExecutive(actor)) return
    const view = obj(output.result) && output.result.orientation
    const summary = obj(view) && view.organization_summary
    if (!obj(summary) || !obj(summary.research_coverage) || !Array.isArray(summary.active_non_stopped_assignments)) return
    const visible = (id: unknown): id is string => typeof id === 'string' && this.visible(actor, id)
    const groupFor = (id: string, total?: number) => ({ responsibility_id: id, direct: id === actor.responsibilityId,
      active_assignments: total,
      ...counts(), holder_execution_state: 'unknown', holder_continuation: 'unknown',
      inspect: { tool: 'rh_mission_inspect', ...inspect('responsibility', id) },
      details: { tool: 'rh_mission_organization', ...supervision(id) } })
    const groups = new Map<string, ReturnType<typeof groupFor>>()
    const directBlocked: string[] = []
    // Core omits stopped holders from active_non_stopped_assignments. Count
    // them once from this same snapshot, including zero-size investigations.
    // Never infer membership from the Host's wider organization cache.
    if (Array.isArray(summary.responsibilities)) for (const office of summary.responsibilities) {
      if (!obj(office) || office.lifecycle !== 'active' || !visible(office.responsibility_id)) continue
      const owner = office.responsibility_id
      const group = groupFor(owner, count(office.supervision_researchers))
      groups.set(owner, group)
      if (typeof office.holder_execution_state === 'string') group.holder_execution_state = office.holder_execution_state
      if (office.holder_execution_state === 'running') {
        group.holder_continuation = continuation(this.executive(owner, office.holder_participant_id))?.state ?? 'unknown'
      }
      const researchers = obj(office.governed_researchers) ? office.governed_researchers : undefined
      const states = researchers?.active_by_holder_state
      const stopped = obj(states) ? count(states.stopped) : undefined
      group.stopped = group.not_running = count(office.supervision_stopped) ?? stopped ?? 0
      group.held_assignments = stopped === undefined ? 0 : Math.max(0, stopped - group.not_running)
      group.suspended_assignments = count(researchers?.suspended) ?? 0
    }
    for (const row of summary.active_non_stopped_assignments) {
      if (!obj(row) || row.role !== 'researcher') continue
      delete row.continuation_state
      delete row.host_handbacks
      delete row.supervision_transfer
      const { assignment_id: id, responsibility_id: owner, holder_participant_id: holder } = row
      if (!visible(owner)) continue
      let group = groups.get(owner)
      if (!group) {
        if (Array.isArray(summary.responsibilities)) continue
        group = groupFor(owner)
        groups.set(owner, group)
      }
      if (row.work_disposition !== undefined && row.work_disposition !== 'continue') {
        group.held_assignments++
        continue
      }
      if (row.holder_execution_state !== 'running') {
        inactive(group, row.holder_execution_state)
        continue
      }
      const member = typeof id === 'string' && typeof holder === 'string' ? this.member(holder, owner, id) : undefined
      const progress = continuation(member)
      const state = progress?.state
      running(group, progress)
      if (member && typeof id === 'string' && transfer(this.organization.get('assignment:' + id)!.document, owner)) {
        group.transferred++
        row.supervision_transfer = 'recorded'
      }
      if (state) row.continuation_state = state
      if ((state === 'blocked' || state === 'uncertain') && owner === actor.responsibilityId
          && typeof id === 'string') directBlocked.push(id)
    }
    const all = counts()
    const keys = Object.keys(all) as (keyof typeof all)[]
    let active = 0
    for (const group of groups.values()) {
      // Older orientation records only included lifecycle counts.
      group.active_assignments ??= group.running + group.not_running
      active += group.active_assignments
      for (const key of keys) all[key] += group[key]
    }
    const direct = groups.get(actor.responsibilityId)
    // Core counts governed assignments including child work. Automatic sizing
    // uses current top-level assignments even when a holder has stopped. Keep
    // the cuts separate and never add a team outside the authorized response.
    let sizing
    if (actor.role === 'role1' && Array.isArray(summary.responsibilities) && direct) {
      let ordinary = 0
      for (const owner of groups.keys()) ordinary += this.roots.get(owner)?.size ?? 0
      sizing = teamSizing(ordinary, groups.size - 1)
    }
    summary.research_coverage = { ...summary.research_coverage, host_continuation: {
      ...all, active_assignments: active, direct_blocked_assignments: directBlocked,
      direct_active_assignments: direct?.active_assignments ?? 0,
      ...(sizing ? { current_host_team_sizing: sizing } : {}),
      by_responsibility: Array.from(groups.values()),
      meaning: 'Active assignments include non-running holders. A parent hold and an assignment suspension are counted separately. Among running holders, blocked_or_uncertain is part of other and unknown means no reliable current observation. direct_blocked_assignments lists your local assignments with blocked or uncertain holders. Transferred counts matched running assignments with a recorded supervision change. Check the original work and actual communication. Neither activity nor transfer proves progress or delivery.' +
        (actor.role === 'role1'
          ? ' Current Host sizing separately counts active top-level ordinary assignments across these teams, including inactive holders. ' + sizingMeaning + ' Inspect any team directly. ' + missionDirection
          : ' A blocked method leaves the question open. Pursue fresh approaches. ' + localDirection)
          + ' Use research_coverage without focus for suspended assignments.',
      details: { tool: 'rh_mission_organization', operation: 'list', input: { kind: 'research_coverage' } },
    } }
  }

  // Maintain active membership from the same ordered publications as the
  // authority map. Never scan retired executions or scientific history.
  private readonly offices = new Set<string>()
  private readonly supervised = new Map<string, Set<string>>()
  private readonly roots = new Map<string, Set<string>>()
  private readonly offered = new Map<string, Presentation>()
  private serial = 0

  /** Invalidate presentation only. A late callback from an old opportunity
   * must not suppress the first view after compaction or a Session change. */
  invalidate(executionId?: string): void {
    if (executionId === undefined) this.offered.clear()
    else this.offered.delete(executionId)
  }

  changed(row: RecordHead, previous?: RecordHead): void {
    if (row.record_kind === 'participant') {
      const work = row.document.assignment_id, before = previous?.document.assignment_id
      if (typeof before === 'string' && before !== work) this.holders.get(before)?.delete(row.record_id)
      if (typeof work === 'string' && row.document.role === 'researcher') {
        if (!this.holders.has(work)) this.holders.set(work, new Set())
        this.holders.get(work)!.add(row.record_id)
      }
      const id = previous?.document.execution_id
      if (typeof id === 'string' && (row.document.status !== 'active' || id !== row.document.execution_id)) this.invalidate(id)
      return
    }
    if (row.record_kind === 'responsibility') {
      if (row.document.role === 'investigation' && row.document.lifecycle === 'active') this.offices.add(row.record_id)
      else this.offices.delete(row.record_id)
      return
    }
    if (row.record_kind !== 'assignment') return
    const oldOwner = previous?.document.responsibility_id
    const { role, lifecycle, responsibility_id: owner, parent_assignment_id, formal_scope } = row.document
    const index = (map: Map<string, Set<string>>, include: boolean) => {
      if (typeof oldOwner === 'string' && (!include || oldOwner !== owner)) {
        const former = map.get(oldOwner)
        former?.delete(row.record_id)
        if (!former?.size) map.delete(oldOwner)
      }
      if (include && typeof owner === 'string') {
        let group = map.get(owner)
        if (!group) map.set(owner, group = new Set())
        group.add(row.record_id)
      }
    }
    const ordinary = role === 'researcher' && formal_scope == null
    index(this.supervised, ordinary && (lifecycle === 'active' || lifecycle === 'suspended'))
    index(this.roots, ordinary && lifecycle === 'active' && parent_assignment_id === null && formal_scope === null)
  }

  private held(owner: string, assignment: JsonObject): boolean {
    let parent = assignment.parent_assignment_id
    if (parent == null) return false
    const seen = new Set<string>()
    while (parent != null) {
      if (typeof parent !== 'string' || seen.has(parent)) return true
      seen.add(parent)
      const head = this.organization.get('assignment:' + parent)?.document
      if (!head || head.lifecycle !== 'active' || head.responsibility_id !== owner) return true
      parent = head.parent_assignment_id
    }
    return false
  }

  /** Read only the current ordinary assignments. No historical or scientific
   * reader, receipt write, wake or extra turn. Short-lived active/draining
   * changes are visible in a snapshot but do not themselves prompt another. */
  attention(actor: Live, occasion: 'next' | 'strategy' | 'during' = 'next'): { text: string; presented: () => void } | undefined {
    if (!this.currentExecutive(actor)) return
    const mission = actor.role === 'role1'
    const owners = [actor.responsibilityId]
    if (mission) for (const owner of this.offices) if (this.visible(actor, owner)) owners.push(owner)
    const prior: Presentation = this.offered.get(actor.executionId) ?? { serial: 0 }
    const facts = new Set<string>()
    const teams: JsonObject[] = []
    const local: JsonObject[] = []
    let ordinary = 0
    let example: { owner: string; assignment: string; priority: number } | undefined
    for (const owner of owners) {
      const office = this.organization.get('responsibility:' + owner)!.document
      const supervisor = office.current_holder_participant_id
      const status = typeof supervisor === 'string' && this.organization.get('participant:' + supervisor)?.document.execution_state
      const lead = status === 'running' ? continuation(this.executive(owner, supervisor)) : undefined
      const c = counts()
      const top = this.roots.get(owner)?.size ?? 0
      ordinary += top
      for (const id of this.supervised.get(owner) ?? []) {
        const a = this.organization.get('assignment:' + id)?.document
        if (!a || a.responsibility_id !== owner) continue
        if (a.lifecycle === 'suspended') { c.suspended_assignments++; continue }
        if (this.held(owner, a)) { c.held_assignments++; continue }
        const holder = a.current_holder_participant_id
        if (typeof holder !== 'string') { c.not_running++; continue }
        const person = this.organization.get('participant:' + holder)?.document
        const reported = person?.assignment_id === id && person.responsibility_id === owner && person.role === 'researcher'
          && (person.status === 'active' || (person.status === 'pending' && person.execution_state === 'not_started'))
          ? person.execution_state : undefined
        const member = reported === 'running' ? this.member(holder, owner, id) : undefined
        if (member && (member.disposition !== 'continue' || member.phase === 'suspending' || member.phase === 'suspended')) {
          c.held_assignments++
          continue
        }
        const p = continuation(member)
        if (reported === 'running') running(c, p)
        else inactive(c, reported)
        const moved = transfer(a, owner)
        if (moved) c.transferred++
        const issue = reported === 'stopped' || reported === 'failed' ? reported
          : p?.state === 'blocked' || p?.state === 'uncertain' ? p.state : undefined
        if (!moved && !issue) continue
        const movement = moved && JSON.stringify([owner, id, moved])
        const decision = issue && JSON.stringify([owner, id, holder, moved, issue, member?.executionId, p?.last?.turnId])
        if (movement) facts.add(movement)
        if (decision) facts.add(decision)
        const newMove = !!movement && !prior.facts?.has(movement)
        const fresh = newMove || (!!decision && !prior.facts?.has(decision))
        if (!mission && fresh) local.push({ assignment: id, ...(newMove ? { transferred: true } : {}), ...(issue ? { state: issue } : {}) })
        const priority = (fresh ? 3 : 0) + (issue ? 2 : 0)
        if (!example || priority > example.priority) example = { owner, assignment: id, priority }
      }
      if (!mission) continue
      facts.add(JSON.stringify([owner, supervisor, status,
        lead?.state === 'blocked' || lead?.state === 'uncertain' ? lead.state : null,
        top, c.running, c.not_running, c.held_assignments, c.suspended_assignments]))
      const team: JsonObject = { office: owner, lead: status === 'running' ? lead?.state ?? 'unknown' : status || 'unknown', top_level: top }
      for (const [name, value] of Object.entries(c)) if (value) team[name] = value
      teams.push(team)
    }
    if (mission) {
      if (occasion !== 'strategy' && prior.facts?.size === facts.size && [...facts].every(f => prior.facts!.has(f))) return
    } else if (!local.length) {
      // Forget cleared incidents without prompting. A later recurrence on the
      // same turn must be visible, even if a previous presentation settles late.
      if (prior.facts && prior.facts.size !== facts.size) {
        prior.serial = ++this.serial
        prior.facts = facts
      }
      return
    }
    const focus = example?.owner ?? owners[1] ?? actor.responsibilityId
    const selected = example ? inspect('assignment', example.assignment) : inspect('responsibility', focus)
    const serial = ++this.serial
    this.offered.set(actor.executionId, prior)
    const overview = mission
      ? ' Mission coverage. ' + sizingMeaning + ' Active top-level research ' + JSON.stringify(teamSizing(ordinary, owners.length - 1)) +
        '. Current teams including your office ' + JSON.stringify(teams) + '. Counts omit zeros. Inspect any team directly. ' + missionDirection
      : ' Check these local assignments ' + JSON.stringify(local) +
        '. Inspect operational blocks and verify any recovery. Revising instructions alone cannot restart a stopped holder. Keep pursuing the objective beyond a blocked method. ' + localDirection
    return {
      text: overview + ' These are Host observations. A supervision change does not confirm message delivery. Check actual reasons and returns through rh_mission_organization ' +
        JSON.stringify(supervision(focus)) + ' or original work through rh_mission_inspect ' + JSON.stringify(selected) + '.',
      presented: () => {
        if (this.offered.get(actor.executionId) !== prior || prior.serial >= serial || !this.currentExecutive(actor)) return
        prior.serial = serial
        prior.facts = facts
      },
    }
  }
}
