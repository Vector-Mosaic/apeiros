import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import { ParticipantCommunications, type HandbackSummary } from './participant-communications.js'
import { ParticipantDecisionDelivery } from './participant-decision-delivery.js'
import { continuationRequest, controlAction, continuingRole, matchesRecordedChoice,
  turnScope, turnSubmission, validateContinuation } from './participant-continuation.js'
import { ExecutiveCoverage } from './participant-executive-coverage.js'
import { retireHistoricalWait, role1ResponsibilityId, type ParticipantExecutionRecord, type ParticipantRole } from './participant-state.js'
import { committedSupervisionGroup } from './participant-supervision.js'
import { planTeamBalance, type TeamBalanceRequest } from './participant-team-balance.js'

// The production distribution and backlog sizes, with synthetic names, work,
// decisions and timing. Core supplies the heads, supervision receipts and
// authorized pages in production. This exercises the Host consumers together.
// Native delivery and activation run in the installed participant rehearsal.
const mission = 'mission.collatz.rehearsal'
const top = role1ResponsibilityId(mission)
type Head = NonNullable<ReturnType<Parameters<typeof planTeamBalance>[1]['get']>>
type Member = ParticipantExecutionRecord

function historicalWait(e: Member, old = false) {
  const operationId = turnScope(e.executionId)
  const requestedAt = old ? '2026-12-30T19:45:00.000Z' : '2026-12-30T22:04:00.000Z'
  e.turnProgress = { state: 'waiting', decision: { action: 'wait', operationId,
    turnId: 'turn.' + operationId, scope: turnScope(String(e.assignmentId ?? e.responsibilityId)),
    requestedAt, authoredReason: 'Need the next bound for ' + (e.assignmentId ?? e.responsibilityId) } }
  Object.assign(e.lastNativeState!, { activeTurnId: null, latestTurn: { id: 'turn.' + operationId, status: 'completed' } })
}

// The native observation is scripted here. Use the production predecessor,
// delivery identity, migration and recording rules at the Host boundary.
function activeTurn(e: Member, id = 'ordinary.' + e.executionId) {
  Object.assign(e.lastNativeState!, { activeTurnId: id, latestTurn: { id, status: 'inProgress' } })
}

function resume(e: Member) {
  validateContinuation(e)
  const previous = structuredClone(e)
  const decision = previous.turnProgress!.decision!
  assert.ok(continuingRole(e.role))
  assert.ok(matchesRecordedChoice(e.role, { action: 'wait', reason: decision.authoredReason }, 'wait'))
  assert.equal(retireHistoricalWait(e), true)
  assert.equal(retireHistoricalWait(e), false)
  assert.equal(e.turnProgress!.state, 'starting')
  assert.deepEqual(e.retainedWait?.decision, decision)
  validateContinuation(e, previous)
  const delivery = nextTurn(e, decision.turnId, decision.scope)
  assert.throws(() => validateContinuation(previous, e), /voluntary/)
  return delivery
}

function nextTurn(e: Member, predecessor: string, scope: string) {
  const pending = turnSubmission(e, predecessor, 'next', scope)
  e.turnProgress = { ...e.turnProgress, state: 'starting', pending }
  validateContinuation(e)
  const { text, ...receipt } = pending
  assert.ok(text.length > 0)
  const turnId = 'next.' + receipt.deliveryId
  e.turnProgress = { state: 'active', last: { ...receipt, turnId } }
  activeTurn(e, turnId)
  validateContinuation(e)
  return receipt.deliveryId
}

function portfolio() {
  const heads = new Map<string, Head>(), executions = new Map<string, Member>()
  const lookup = (id: string) => executions.get(id) ?? null
  const history = new Map<string, HandbackSummary[]>()
  const read = (participant: string, id: string) => history.get(participant + ':' + id) ?? []
  let view = new ExecutiveCoverage(heads, lookup, read)
  function cold() {
    view = new ExecutiveCoverage(heads, lookup, read)
    for (const h of heads.values()) view.changed(h)
  }
  const office = (id: string) => heads.get('responsibility:' + id)!.document
  const person = (id: string) => executions.get(String(heads.get('participant:' + id)!.document.execution_id))!
  const lead = (id: string) => person(String(office(id).current_holder_participant_id))
  const offices = () => [...heads.values()].filter(h => h.record_kind === 'responsibility' && h.record_id !== top)
  const roots = () => [...heads.values()].filter(h => h.record_kind === 'assignment' && h.document.role === 'researcher')
  function put(kind: string, id: string, fields: JsonObject) {
    const key = kind + ':' + id, before = heads.get(key)
    const document = { record_kind: kind, record_id: id, mission_id: mission, ...before?.document, ...fields }
    const head = { record_kind: kind, record_id: id, revision: (before?.revision ?? 0) + 1,
      payload_digest: turnScope(JSON.stringify(document)), document }
    heads.set(key, head)
    view.changed(head, before)
    return head
  }

  function add(owner: string, job: string | null, role: ParticipantRole,
      participant = 'p.' + (job ?? owner), launch = 'launch.' + participant, suspended = false) {
    const executionId = 'e.' + participant, custodyId = 'custody.' + participant, threadId = 'thread.' + participant
    const request = continuationRequest({ executionId, mode: 'turn', objective: 'Investigate current work',
      developerInstructions: 'Apply the current assignment.', dynamicTools: [] }, role)
    const partial: Partial<Member> = { request, continuation: request.continuation, closedNativeCustodies: {},
      participantId: participant, launchId: launch, dispatchId: 'd.' + participant,
      nativeThreadId: threadId, nativeCustodyId: custodyId, executionId, role, assignmentId: job, responsibilityId: owner,
      formalGrant: null, failure: null, disposition: suspended ? 'suspend' : 'continue',
      phase: suspended ? 'suspended' : 'running', turnProgress: { state: 'active' }, updatedAt: '2026-12-30T22:04:00Z',
      lastNativeState: { executionId, threadId, mode: 'turn', freshness: 'fresh', lifecycle: 'active',
        control: { executionId, custodyId, held: suspended, managedContinuation: 'compare_and_start_v1' } } }
    const holder = partial as Member
    if (!continuingRole(role)) delete holder.turnProgress
    else if (suspended) holder.turnProgress = { state: 'starting' }
    else activeTurn(holder)
    executions.set(executionId, holder)
    const target = job ? 'assignment' : 'responsibility'
    put('launch', launch, { state: 'materialized', target_kind: target, target_id: job ?? owner,
      participant_id: participant, execution_id: executionId, native_thread_id: threadId, dispatch_id: holder.dispatchId })
    put('participant', participant, { assignment_id: job, responsibility_id: owner, status: 'active',
      role, execution_state: holder.phase, execution_id: executionId, native_thread_id: threadId, launch_id: launch })
    put(target, job ?? owner, { lifecycle: suspended ? 'suspended' : 'active', current_holder_participant_id: participant,
      ...(job ? { role, instructions: 'Examine the scope of ' + job, parent_assignment_id: null, responsibility_id: owner,
        formal_scope: role === 'researcher' ? null : { case: 'independent' } }
        : { role: owner === top ? 'role1' : 'investigation', parent_responsibility_id: owner === top ? null : top }) })
    return holder
  }
  const root = add(top, null, 'role1')
  const old = new Map<string, string>()
  // Team size, settled waits and waits open longer than two hours.
  for (const [n, [size, waiting, long]] of [[30, 29, 23], [17, 17, 0], [14, 11, 11],
      [6, 6, 0], [5, 4, 0], [4, 4, 0]].entries()) {
    const owner = 'inv.' + n
    add(owner, null, 'executive')
    for (let k = 0; k < size; k++) {
      const id = 'job.' + n + '.' + k
      const e = add(owner, id, 'researcher')
      if (k < waiting) historicalWait(e, k < long)
      if (k < long) {
        const decision = e.turnProgress!.decision!
        old.set(id, decision.operationId)
        const entry = { message_id: turnScope(decision.operationId), requested_at: decision.requestedAt!,
          time_basis: 'host_decision', recorded_at: decision.requestedAt! }
        history.set(e.participantId + ':' + id, [entry])
      }
    }
  }
  add('inv.0', 'suspended.0', 'researcher', undefined, undefined, true)
  add('inv.3', 'suspended.1', 'researcher', undefined, undefined, true)
  add(top, 'independent', 'admission_reviewer')

  function rows(owner?: string): JsonObject[] {
    return roots().filter(h => h.document.lifecycle === 'active' && (!owner || h.document.responsibility_id === owner))
      .map(h => ({ kind: 'assignment', role: 'researcher', id: h.record_id, assignment_id: h.record_id, revision: h.revision,
        payload_digest: h.payload_digest, responsibility_id: h.document.responsibility_id,
        holder_participant_id: h.document.current_holder_participant_id,
        holder_execution_state: 'running', work_disposition: 'continue' }))
  }

  function orient(actor: Member) {
    const scope = actor === root ? [top, ...offices().map(h => h.record_id)] : [actor.responsibilityId]
    const responsibilities = scope.map(id => ({
      responsibility_id: id, lifecycle: 'active', holder_participant_id: lead(id).participantId,
      holder_execution_state: 'running', supervision_researchers: rows(id).length,
      governed_researchers: { suspended: roots().filter(h =>
        h.document.responsibility_id === id && h.document.lifecycle === 'suspended').length } }))
    const summary = { responsibilities, research_coverage: {} as JsonObject,
      active_non_stopped_assignments: scope.flatMap(id => rows(id)) }
    view.orient({ result: { orientation: { organization_summary: summary } } }, actor)
    return summary.research_coverage.host_continuation as JsonObject
  }

  const researchers = () => rows().map(row => person(String(row.holder_participant_id)))
  const locked = new Set<string>(), moved = new Map<string, string>()
  const plan = () => planTeamBalance(mission, heads, lookup, e => locked.has(e.executionId))
  let operation = 0
  function apply(next: TeamBalanceRequest) {
    const input = next.input
    if (next.operation === 'provision_supervisor') {
      add(String(input.responsibility_id), null, 'executive', String(input.participant_id), String(input.launch_id))
      return
    }
    const operationId = turnScope('placement.' + ++operation)
    const source = String(input.source_responsibility_id), destination = String(input.destination_responsibility_id)
    const from = lead(source).participantId, to = lead(destination).participantId
    const changes: Head[] = []
    const [first, ...others] = [input, ...((input.additional_assignments ?? []) as JsonObject[])].map(item => {
      const id = String(item.assignment_id), original = heads.get('assignment:' + id)!
      assert.equal(original.document.responsibility_id, source)
      assert.equal(item.expected_payload_digest, original.payload_digest)
      const holder = String(original.document.current_holder_participant_id)
      const supervision = { operation_id: operationId, source_responsibility_id: source,
        destination_responsibility_id: destination, source_participant_id: from, destination_participant_id: to,
        assignment_revision: original.revision, assignment_payload_digest: original.payload_digest,
        obligations: item.obligations, shared_work: item.shared_work, reason: item.reason }
      changes.push(put('assignment', id, { responsibility_id: destination, supervision,
        last_direction_by: 'host', reason: item.reason }), put('participant', holder, { responsibility_id: destination }))
      return { assignment_id: id, assignment_ids: [id], participant_ids: [holder],
        previous_responsibility_id: source, responsibility_id: destination, previous_executive_participant_id: from,
        executive_participant_id: to, holder_changed: false, delivery: 'not_established', supervision }
    })
    const result = others.length ? { ...first, additional_transfers: others } : first
    const committed = committedSupervisionGroup(operationId, changes, { binding: null,
      request: { ...next, operation_id: operationId }, result }, mission)
    for (const f of committed.families) {
      assert.ok(!moved.has(f.id), 'no repeat placement of ' + f.id)
      moved.set(f.id, committed.destination.id)
    }
  }
  function settle() {
    for (let i = 0; i <= 76 + 2; i++) {
      const p = plan()
      if (!p) return
      apply(p)
    }
    assert.fail('staffing could not converge even with a separate operation per researcher')
  }
  return { get view() { return view }, root, rows, offices, person, lead, old, orient, plan, settle, cold, moved, locked,
    researchers, heads }
}

test('Collatz scale returns 71 inherited waits to active research under eight executives and Role1', async () => {
  const f = portfolio()
  const leader = f.lead('inv.1')
  historicalWait(leader)
  const inherited = f.researchers().filter(e => e.turnProgress?.state === 'waiting')
  assert.equal(inherited.length, 71)
  assert.equal(inherited.filter(e => e.responsibilityId === leader.responsibilityId).length, 17)
  const unaffected = [f.person('p.suspended.0'), f.person('p.suspended.1'), f.person('p.independent')]
  const snapshots = structuredClone(unaffected)
  const pending = new Set(inherited.map(resume))
  assert.equal(pending.size, 71)
  const original = structuredClone(f.researchers())
  const stale = f.rows('inv.0')
  f.settle()
  // Even after all 17 have a next edge, a still-unavailable leader
  // cannot decide their staffing. Unrelated offices can make progress.
  assert.equal(f.orient(leader).active, 17)
  assert.ok(f.moved.size > 0)
  assert.ok(![...f.moved.keys()].some(id => id.startsWith('job.1.')))
  assert.ok(!pending.has(resume(leader)))
  f.settle()
  assert.equal(f.moved.size, 31)
  assert.deepEqual(f.researchers(), original, 'placement preserves native custody and next-turn receipts')
  assert.deepEqual(unaffected, snapshots, 'suspensions and independent review are outside the transition')
  await f.view.details(stale, f.lead('inv.0'))
  for (const row of stale) {
    if (f.moved.has(String(row.id))) {
      assert.equal(row.host_continuation, undefined, 'previous supervisor cannot read the transferred case')
      assert.equal(row.host_handbacks, undefined)
      assert.equal(row.assignment_actions, undefined)
    }
  }

  const after = f.orient(f.root)
  assert.equal(after.direct_active_assignments, 0)
  assert.equal(after.transferred, 31)
  assert.equal(after.suspended_assignments, 2)
  assert.equal(after.active_assignments, 76)
  assert.equal(after.active, 76)
  assert.equal(after.unknown, 0)
  assert.equal((after.current_host_team_sizing as JsonObject).researchers, 76)
  const groups = after.by_responsibility as JsonObject[]
  assert.deepEqual(groups.map(t => Number(t.active_assignments)).sort((a, b) => a - b), [0, 9, 9, 9, 9, 10, 10, 10, 10])
  assert.ok(groups.every(g => g.holder_continuation === 'active'))

  const seen = new Set<string>(), preserved = new Set<string>()
  for (const { record_id: id } of f.offices()) {
    const chief = f.lead(id)
    const team = f.orient(chief)
    assert.equal((team.by_responsibility as JsonObject[]).length, 1)
    assert.equal(team.active, groups.find(g => g.responsibility_id === id)!.active)
    const local = f.rows(id), strategic = f.rows(id)
    await f.view.details(local, chief)
    await f.view.details(strategic, f.root)
    // A private strategic helper can inspect progress. Its parent’s
    // selectors and historical reports stay with the actual holder.
    const delegated = structuredClone(strategic)
    f.view.helperDetails(delegated, f.root)
    for (const [index, row] of local.entries()) {
      const wide = strategic[index]!
      const observedByHelper = delegated[index]!
      const job = String(row.id)
      assert.ok(!seen.has(job))
      seen.add(job)
      const observed = row.host_continuation as JsonObject
      assert.equal(observed.state, 'active')
      assert.equal(observed.author_reason, undefined)
      assert.deepEqual(wide.host_continuation, observed)
      assert.deepEqual(wide.inspect_holder, row.inspect_holder)
      assert.deepEqual(observedByHelper.host_continuation, observed)
      assert.equal(observedByHelper.assignment_actions, undefined)
      assert.equal(observedByHelper.inspect_holder, undefined)
      assert.equal(observedByHelper.host_handbacks, undefined)
      const actions = row.assignment_actions as JsonObject
      assert.deepEqual(actions.guard, { expected_revision: row.revision, expected_payload_digest: row.payload_digest })
      assert.equal((actions.revise_assignment as JsonObject).assignment_id, job)
      const localState = actions.set_work_state as JsonObject
      assert.equal(localState.target_id, job)
      assert.deepEqual(localState.temporary_states, ['suspended'])
      assert.equal(localState.terminal_states, undefined)
      assert.equal(actions.prepare_successor, undefined)
      assert.equal(actions.transfer_responsibility, undefined)
      const proposal = actions.recommend_to_role1 as JsonObject
      assert.equal(proposal.tool, 'rh_mission_message')
      assert.equal(proposal.operation, 'send')
      assert.deepEqual(proposal.target, { kind: 'responsibility', id: f.root.responsibilityId })
      assert.deepEqual(proposal.references, [{ kind: 'assignment', id: job, revision: row.revision,
        payload_digest: row.payload_digest, holder_participant_id: row.holder_participant_id }])
      const strategicActions = wide.assignment_actions as JsonObject
      assert.deepEqual(strategicActions.guard, actions.guard)
      const strategicState = strategicActions.set_work_state as JsonObject
      assert.equal(strategicState.target_id, job)
      assert.deepEqual(strategicState.terminal_states, ['completed', 'withdrawn'])
      assert.equal((strategicActions.prepare_successor as JsonObject).target_id, job)
      assert.equal((strategicActions.transfer_responsibility as JsonObject).expected_holder_participant_id,
        row.holder_participant_id)
      if (f.old.has(job)) {
        preserved.add(job)
        const history = row.host_handbacks as JsonObject
        assert.equal(history.historical, true)
        assert.deepEqual((wide.host_handbacks as JsonObject).earliest_filing, history.earliest_filing)
        assert.equal(f.person(String(row.holder_participant_id)).retainedWait?.decision.operationId, f.old.get(job))
      }
    }
  }
  assert.equal(preserved.size, 34)
  assert.equal(seen.size, 76)
  assert.ok([...preserved].some(job => f.moved.has(job)), 'an old case reached a new supervisor')
  for (const e of [f.root, ...f.offices().map(h => f.lead(h.record_id)), ...f.researchers()]) {
    assert.ok(continuingRole(e.role))
    for (const action of ['wait', 'finish']) {
      assert.equal(controlAction(e.role, { action, reason: 'The current branch needs an external result.' }), null)
    }
  }
})

test('Collatz scale revisits changed work across compaction, stale reads and a cold handoff', async t => {
  const f = portfolio()
  for (const e of f.researchers()) if (e.turnProgress?.state === 'waiting') resume(e)
  const blocked = f.lead('inv.1')
  f.locked.add(blocked.executionId)
  const staleMember = f.person('p.job.0.0')
  staleMember.lastNativeState!.freshness = 'stale'
  f.settle()
  assert.equal(f.orient(blocked).active, 17)
  assert.ok(!f.moved.has('job.0.0'))
  assert.ok(f.moved.size > 0, 'a locked office cannot block other eligible teams')
  f.locked.clear()
  staleMember.lastNativeState!.freshness = 'fresh'
  f.cold()
  f.settle()
  assert.equal(f.moved.size, 31)
  const assignment = [...f.old.keys()].find(id => f.moved.has(id))!
  const current = f.lead(f.moved.get(assignment)!)
  const holder = f.person('p.' + assignment)
  const original = f.lead(holder.responsibilityId)
  assert.notEqual(current.participantId, original.participantId)
  const first = f.view.attention(current)!
  assert.ok(first.text.includes(JSON.stringify(assignment)))
  f.view.invalidate(current.executionId)
  first.presented()
  assert.ok(f.view.attention(current)!.text.includes(JSON.stringify(assignment)))
  f.view.attention(current)!.presented()

  // A different team's correction concerns an input used by a transferred
  // researcher. The targets must follow current supervision. Role1 observes
  // the work independently of the mailbox. No native model is used.
  const runtime = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-scale-'))
  t.after(() => fs.rm(runtime, { recursive: true, force: true }))
  const messages: string[] = []
  const mailbox = new ParticipantCommunications(path.join(runtime, 'mail'), {
    authorize: async () => { throw Error('no participant action') },
    resolve: async target => {
      const e = f.person(target.id)
      return { participantId: e.participantId, executionId: e.executionId, nativeThreadId: e.nativeThreadId!,
        acceptsInput: e.phase === 'running' && e.disposition === 'continue' }
    },
    present: async target => {
      messages.push(target.participantId)
      return { state: 'accepted', nativeTurnId: String(f.person(target.participantId).lastNativeState!.activeTurnId) }
    },
    reconcile: async () => { throw Error('unexpected repeated delivery') },
  })
  const work = (supervisor: Member) => ({ kind: 'assignment', id: assignment, lifecycle: 'active',
    holder_participant_id: holder.participantId, responsibility_id: supervisor.responsibilityId,
    executive_participant_id: supervisor.participantId, work_disposition: 'continue' })
  const prior = { kind: 'candidate', identity: 'prior', revision: 1, payload_sha256: turnScope('prior') }
  let page: JsonObject = { mission_id: mission, project_commit_cut: 100 }
  const build = () => new ParticipantDecisionDelivery({
    runtime, mission, workspace: 'science', enabled: () => true, opening: () => 'inherited',
    report: input => mailbox.reportOwnerEvent(input),
    read: async req => {
      if (req.mode === 'decision_delivery') return page
      if (req.mode !== 'read') throw Error('unexpected read')
      return { records: [f.heads.get(req.kind + ':' + req.id)!] }
    },
  })
  let scanner = build()
  await scanner.advance()
  assert.equal(scanner.overview().through, 100)
  const edges = new Set<string>()
  for (let round = 1; round <= 3; round++) {
    if (round === 3) {
      f.cold()
      scanner = build()
      assert.ok(f.view.attention(current)!.text.includes(JSON.stringify(assignment)))
    }
    const cut = 100 + round
    const source = { id: 'candidate:correction@' + round,
      reference: { kind: 'candidate', identity: 'correction', revision: round, payload_sha256: turnScope(String(round)) },
      origin_project_commit: cut, change_project_commit: cut, contributor: 'p.job.3.0' }
    const link = { ...source, interpretations: ['repair'], objection: false, target_id: 'candidate:prior@1',
      target_reference: prior, target_contributor: holder.participantId, affected_work: work(current) }
    page = { mission_id: mission, project_commit_cut: cut, complete_through: cut, organization_commit_cut: cut,
      next_after: null, omissions: [], source_activity: { security_refresh: false, sources: [source] }, records: [link] }
    if (round === 1) {
      const stale = { ...link, affected_work: work(original) }
      page.records = [stale]
      await scanner.advance()
      assert.equal(scanner.overview().failure, 'dispatch')
      assert.equal(scanner.overview().through, cut - 1)
      assert.equal(messages.length, 0, 'a stale placement cannot redirect a correction to the former office')
      page.records = [link]
    }
    await scanner.advance()
    assert.equal(scanner.overview().failure, null)
    assert.equal(scanner.overview().through, cut)
    assert.equal((scanner.overview().recent as JsonObject[])[0]!.id, source.id)
    assert.deepEqual(messages.splice(0).sort(), [holder.participantId, current.participantId].sort())
    const detail = () => f.rows(current.responsibilityId).filter(r => r.id === assignment)
    const former = detail()
    await f.view.details(former, original)
    assert.equal(former[0]!.host_continuation, undefined)
    for (const actor of [f.root, current]) {
      const live = detail()
      await f.view.details(live, actor)
      assert.equal((live[0]!.host_continuation as JsonObject).state, 'active')
      assert.equal((live[0]!.host_handbacks as JsonObject).historical, true)
    }
    for (const e of [holder, current, f.root]) {
      const id = e.lastNativeState!.activeTurnId
      assert.equal(typeof id, 'string')
      Object.assign(e.lastNativeState!, { activeTurnId: null, latestTurn: { id, status: 'completed' } })
      const delivery = nextTurn(e, String(id), turnScope(String(e.assignmentId ?? e.responsibilityId)))
      assert.ok(!edges.has(delivery))
      edges.add(delivery)
      assert.equal(e.turnProgress!.last!.predecessor, id)
      assert.equal(e.turnProgress!.decision, undefined)
    }
    assert.equal(f.orient(f.root).active, 76)
    assert.equal(f.plan(), undefined)
  }
})
