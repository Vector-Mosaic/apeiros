import type { JsonObject } from './mission-bridge.js'
import { role1ResponsibilityId, type ParticipantExecutionRecord } from './participant-state.js'

type Head = { record_kind: string; record_id: string; revision: number; payload_digest: string; document: JsonObject }
type Live = Readonly<ParticipantExecutionRecord>
type Office = { head: Head; size: number; unavailable?: string; movable: Head[]; target: number }
export type TeamBalanceRequest = { operation: 'provision_supervisor' | 'balance_supervision'; input: JsonObject }

/** The rule sets the number of teams supervising ordinary research. Scientific
 * offices can outlive that duty. No research or office is ended by placement. */
export function teamSizing(researchers: number, offices: number) {
  const target = Math.ceil(researchers / 10)
  return { researchers, active_investigations: offices, target_investigations: target,
    additional_investigations: Math.max(0, target - offices),
    lower: target ? Math.floor(researchers / target) : 0, upper: target ? Math.ceil(researchers / target) : 0 }
}

function text(value: unknown): value is string { return typeof value === 'string' && value.length > 0 }
function obj(value: unknown): value is JsonObject { return !!value && typeof value === 'object' && !Array.isArray(value) }
function compare(a: string, b: string) { return a < b ? -1 : a > b ? 1 : 0 }
function byId(a: Office, b: Office) { return compare(a.head.record_id, b.head.record_id) }

function provision(heads: ReadonlyMap<string, Head>): TeamBalanceRequest {
  for (let n = 1; ; n++) {
    const responsibility_id = 'inv.apeiros.team.' + n
    const participant_id = 'p.apeiros.team.' + n
    const launch_id = 'launch.apeiros.team.' + n
    if (!heads.has('responsibility:' + responsibility_id) && !heads.has('participant:' + participant_id)
        && !heads.has('launch:' + launch_id)) {
      return { operation: 'provision_supervisor', input: { responsibility_id, participant_id, launch_id } }
    }
  }
}

// During normal operation Host holds the binding and Core holds organizational
// authority. Supervision moves the latter, never the physical dispatch identity.
function executionIssue(e: Live, person: JsonObject, launch: JsonObject): string | undefined {
  if (e.participantId !== person.record_id || e.executionId !== person.execution_id || e.role !== person.role
      || e.assignmentId !== person.assignment_id || (e.assignmentId === null && e.responsibilityId !== person.responsibility_id)
      || e.launchId !== person.launch_id || e.dispatchId !== launch.dispatch_id || e.nativeThreadId !== person.native_thread_id
      || e.formalGrant !== null || !text(e.nativeCustodyId)) return 'execution_binding'
  if (e.pendingStoppedRecovery || e.unstartedTurnFailure || e.failure) return 'execution_recovery'
  if (e.phase !== 'running' || e.disposition !== 'continue') return 'execution_not_running'
  const p = e.turnProgress
  const leader = e.role === 'executive' || e.role === 'role1'
  // A historical receipt cannot authorize or prevent a transfer. Use current
  // execution readiness for every continuing role. Independent families can
  // move while the continuation owner recovers a previous idle turn.
  if (p && (p.state !== 'active' || p.pending || p.revisionPending || p.delay
      || p.authorizedResume)) return 'turn_unsettled'
  const native = e.lastNativeState
  if (!native || native.freshness !== 'fresh' || native.threadId !== e.nativeThreadId || native.executionId !== e.executionId
      || native.lifecycle !== 'active' || native.internalHelperParentThreadId || !obj(native.control)
      || (Array.isArray(native.uncertainInputs) && native.uncertainInputs.length)
      || native.control.custodyId !== e.nativeCustodyId || native.control.executionId !== e.executionId
      || native.control.held !== false || native.control.unsupportedReason) return 'native_unsettled'
  if (e.role !== 'helper' && e.role !== 'advisory' && (!p || native.mode !== 'turn'
      || native.control.managedContinuation !== 'compare_and_start_v1')) return 'continuation_unavailable'
  if (leader && (!text(native.activeTurnId) || !obj(native.latestTurn) || native.latestTurn.id !== native.activeTurnId
      || native.latestTurn.status !== 'inProgress')) return 'leader_turn_unconfirmed'
}

function add(index: Map<string, Head[]>, id: string, head: Head) {
  const rows = index.get(id)
  if (rows) rows.push(head)
  else index.set(id, [head])
}

/** One proposal against the current heads. Never write a placement plan for
 * later application. Recompute after each commit, succession or hold change. */
export function planTeamBalance(missionId: string, organization: ReadonlyMap<string, Head>,
    execution: (id: string) => Live | null, held: (e: Live) => boolean = () => false): TeamBalanceRequest | undefined {
  return assess(missionId, organization, execution, held)
}

/** Include a compact readback from the very same cut as the proposed action.
 * An empty request can reflect a hold, a missing leader or a settled roster. */
export function observeTeamBalance(missionId: string, organization: ReadonlyMap<string, Head>,
    execution: (id: string) => Live | null, held: (e: Live) => boolean = () => false) {
  const observation: JsonObject = {}
  const request = assess(missionId, organization, execution, held, observation)
  return { request, observation }
}

function assess(missionId: string, organization: ReadonlyMap<string, Head>, execution: (id: string) => Live | null,
    held: (e: Live) => boolean, observation?: JsonObject): TeamBalanceRequest | undefined {
  const top = role1ResponsibilityId(missionId)
  const offices = new Map<string, Office>()
  const assignments: Head[] = []
  const children = new Map<string, Head[]>(), people = new Map<string, Head[]>()
  const pending = new Set<string>()
  function valid(head: Head) {
    return head.document.mission_id === missionId && head.record_id === head.document.record_id
      && head.record_kind === head.document.record_kind && text(head.record_id)
      && Number.isSafeInteger(head.revision) && head.revision > 0 && /^[a-f0-9]{64}$/.test(head.payload_digest)
      && organization.get(head.record_kind + ':' + head.record_id) === head
  }

  for (const head of organization.values()) {
    const d = head.document
    if (d.mission_id !== missionId) continue
    switch (head.record_kind) {
      case 'responsibility':
        if (d.lifecycle === 'active' && (head.record_id === top ? d.role === 'role1' && d.parent_responsibility_id === null
            : d.role === 'investigation' && d.parent_responsibility_id === top)) {
          offices.set(head.record_id, { head, size: 0, movable: [], target: 0 })
        }
        break
      case 'assignment':
        if (text(d.parent_assignment_id)) add(children, d.parent_assignment_id, head)
        else if (d.parent_assignment_id === null && d.formal_scope === null && d.role === 'researcher'
            && d.lifecycle === 'active') assignments.push(head)
        break
      case 'participant':
        if (text(d.assignment_id)) add(people, 'assignment:' + d.assignment_id, head)
        else if (d.assignment_id === null && text(d.responsibility_id)) add(people, 'responsibility:' + d.responsibility_id, head)
        break
      case 'launch':
        if (d.state === 'authorized' || d.state === 'dispatched') pending.add(d.target_kind + ':' + d.target_id)
        break
    }
  }

  function unavailable(head: Head, owner: string, role: unknown): string | undefined {
    const target = head.record_kind + ':' + head.record_id
    if (!valid(head)) return 'invalid_head'
    if (pending.has(target)) return 'pending_launch'
    let found = false
    for (const member of people.get(target) ?? []) {
      const person = member.document
      if (person.status === 'retired' && head.record_kind === 'responsibility') continue
      if (person.status === 'preparing' || person.status === 'pending') return 'pending_appointment'
      if (!valid(member) || person.role !== role || person.responsibility_id !== owner
          || !text(person.launch_id) || !text(person.execution_id) || !text(person.native_thread_id)) return 'participant_binding'
      const original = organization.get('launch:' + person.launch_id)
      if (!original || !valid(original)) return 'launch_binding'
      const launch = original.document
      if (launch.state !== 'materialized' || launch.target_kind !== head.record_kind || launch.target_id !== head.record_id
          || launch.participant_id !== member.record_id || launch.execution_id !== person.execution_id
          || launch.native_thread_id !== person.native_thread_id || !text(launch.dispatch_id)) return 'launch_binding'
      // The original binding follows a retired predecessor's assignment in
      // Core. Its process has no reason to be running or even in live custody.
      if (member.record_id === head.document.current_holder_participant_id) {
        if (found || person.status !== 'active' || person.execution_state !== 'running') return 'holder_not_running'
        const e = execution(person.execution_id)
        if (!e) return 'missing_execution'
        const issue = executionIssue(e, person, launch)
        if (issue) return issue
        if (held(e)) return 'host_hold'
        found = true
      } else if (person.status !== 'retired') return 'pending_appointment'
    }
    if (!found) return 'missing_holder'
  }

  function familyIssue(root: Head, owner: string): string | undefined {
    const family = [root]
    const seen = new Set<string>()
    for (const job of family) {
      const d = job.document
      if (seen.has(job.record_id) || d.responsibility_id !== owner || d.formal_scope !== null || d.lifecycle !== 'active'
          || (d.role !== 'researcher' && d.role !== 'helper' && d.role !== 'advisory')
          || !text(d.instructions)) return 'family_scope'
      const issue = unavailable(job, owner, d.role)
      if (issue) return issue
      seen.add(job.record_id)
      for (const child of children.get(job.record_id) ?? []) family.push(child)
    }
  }

  const role1 = offices.get(top)
  const teams = [...offices.values()].filter(office => office !== role1)
  const exceptions = new Map<string, { responsibility_id: string | null; reason: string; assignment_ids: string[] }>()
  function exception(owner: unknown, reason: string, id: string) {
    if (!observation) return
    const responsibility_id = text(owner) ? owner : null
    const key = JSON.stringify([responsibility_id, reason])
    const previous = exceptions.get(key)
    if (previous) previous.assignment_ids.push(id)
    else exceptions.set(key, { responsibility_id, reason, assignment_ids: [id] })
  }
  let researchers = 0
  for (const root of assignments) {
    const owner = root.document.responsibility_id
    const source = text(owner) && offices.get(owner)
    if (!source || !valid(root)) {
      exception(owner, !source ? 'no_active_office' : 'invalid_head', root.record_id)
      continue
    }
    source.size++
    researchers++
  }
  const sizing = teamSizing(researchers, teams.length)
  const staffed = teams.filter(team => team.size > 0)
  const balanced = role1 && !role1.size && staffed.length === sizing.target_investigations
    && staffed.every(team => team.size >= sizing.lower && team.size <= sizing.upper)
  if (!observation && balanced) return

  for (const office of offices.values()) {
    office.unavailable = unavailable(office.head, office.head.record_id, office === role1 ? 'role1' : 'executive')
  }
  const issues: Record<string, number> = {}
  const report = (request?: TeamBalanceRequest) => {
    if (observation) {
      const unavailableOffices = [...offices.values()].filter(team => team.unavailable).sort(byId)
      const uncertain = !role1 || !valid(role1.head) || researchers !== assignments.length
      Object.assign(observation, {
        ...sizing, staffed_teams: staffed.length, direct_role1: role1?.size ?? null,
        distribution: uncertain ? 'incomplete' : balanced ? 'balanced' : request ? 'adjusting' : 'constrained',
        excluded_active_roots: assignments.length - researchers,
        unready_offices: unavailableOffices.map(team => ({
          responsibility_id: team.head.record_id, researchers: team.size, reason: team.unavailable,
        })),
        ineligible_families: issues, placement_exceptions: [...exceptions.values()],
      })
    }
    return request
  }
  if (!role1 || !valid(role1.head) || !researchers) return report()
  // Count the office as soon as it exists. Its ongoing appointment can
  // neither receive researchers nor trigger creation of a duplicate office.
  if (!observation && sizing.additional_investigations && !role1.unavailable) return provision(organization)

  // Any office could donate when the number of required teams falls, even
  // one with a single researcher. A held family stays with its current owner.
  for (const root of assignments) {
    const owner = root.document.responsibility_id
    if (!text(owner)) continue
    const source = offices.get(owner)
    if (!source || !valid(root)) continue
    const issue = source.unavailable ?? familyIssue(root, owner)
    if (issue) {
      issues[issue] = (issues[issue] ?? 0) + 1
      exception(owner, issue, root.record_id)
    } else source.movable.push(root)
  }
  if (balanced) return report()
  if (sizing.additional_investigations && !role1.unavailable) return report(provision(organization))

  // A team with an immovable family retains a slot where feasible. Apart
  // from such constraints, retaining the largest current teams minimizes
  // changes of supervisor. An empty, ready office beats an empty pending one.
  const fixed = (team: Office) => team.size - team.movable.length
  function retain(a: Office, b: Office) {
    return Number(fixed(b) > 0) - Number(fixed(a) > 0) || b.size - a.size
      || Number(!!a.unavailable) - Number(!!b.unavailable) || byId(a, b)
  }
  const selected = teams.sort(retain).slice(0, sizing.target_investigations)
  // Give the extra places first to teams already constrained above the
  // smaller size, then to those already carrying the most assignments.
  selected.sort((a, b) => Number(fixed(b) > sizing.lower) - Number(fixed(a) > sizing.lower)
    || b.size - a.size || Number(!!a.unavailable) - Number(!!b.unavailable) || byId(a, b))
  const extra = researchers % sizing.target_investigations
  selected.forEach((team, i) => { team.target = sizing.lower + Number(i < extra) })
  const deficit = (office: Office) => office.target - office.size
  const capacity = (office: Office) => Math.min(office.movable.length, -deficit(office))
  const source = role1.movable.length ? role1 : teams.filter(team => capacity(team) > 0)
    .sort((a, b) => capacity(b) - capacity(a) || byId(a, b))[0]
  const dest = selected.filter(team => !team.unavailable && deficit(team) > 0)
    .sort((a, b) => deficit(b) - deficit(a) || byId(a, b))[0]
  if (!source || !dest) return report()
  return report(transfer(source.head, dest.head, source.movable, Math.min(capacity(source), deficit(dest))))
}

// Preserve existing placement groups where possible. A previous batch has
// an explicit shared operation. Do not infer mathematical fit from names,
// model prose or a fixed vocabulary. Leave intact groups in place before
// splitting one, and prefer existing groups over another move.
function select(movable: Head[], count: number): Head[] {
  const groups = new Map<string, Head[]>()
  const selected: Head[] = []
  movable.sort((a, b) => compare(a.record_id, b.record_id))
  for (const root of movable) {
    const handoff = root.document.supervision
    if (obj(handoff) && text(handoff.operation_id)) add(groups, handoff.operation_id, root)
    else if (selected.length < count) selected.push(root)
  }
  const ordered = [...groups.values()].sort((a, b) => b.length - a.length || compare(a[0].record_id, b[0].record_id))
  let split: Head[] | undefined
  for (const group of ordered) {
    if (selected.length === count) break
    if (group.length <= count - selected.length) selected.push(...group)
    else split = group
  }
  if (selected.length < count && split) selected.push(...split.slice(0, count - selected.length))
  return selected
}

function transfer(source: Head, dest: Head, movable: Head[], count: number): TeamBalanceRequest {
  const [first, ...additional] = select(movable, count).map(root => ({
    assignment_id: root.record_id, expected_revision: root.revision, expected_payload_digest: root.payload_digest,
    obligations: 'Continue ' + root.record_id + ' from revision ' + root.revision
      + ' under current instructions. Preserve dependencies, calculations, independent openings and holds.'
      + ' When an approach ends, direct further productive work or make an explicit assignment decision.',
    shared_work: 'Inspect the continuing family of ' + root.record_id
      + ' and its existing decisions and communications for shared work. Keep cross-investigation coordination open.',
    reason: 'Distribute routine supervision among investigation executives. The assignment and its holder continue unchanged.',
  }))
  return { operation: 'balance_supervision', input: {
    source_responsibility_id: source.record_id, expected_source_revision: source.revision,
    expected_source_payload_digest: source.payload_digest, destination_responsibility_id: dest.record_id,
    expected_destination_revision: dest.revision, expected_destination_payload_digest: dest.payload_digest,
    ...first, ...(additional.length ? { additional_assignments: additional } : {}),
  } }
}
