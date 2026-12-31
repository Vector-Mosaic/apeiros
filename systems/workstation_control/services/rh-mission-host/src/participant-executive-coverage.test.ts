import assert from 'node:assert/strict'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { ExecutiveCoverage } from './participant-executive-coverage.js'
import type { HandbackSummary } from './participant-communications.js'

function example() {
  type Head = Parameters<ExecutiveCoverage['changed']>[0]
  const org = new Map<string, Head>()
  const live = new Map<string, ParticipantExecutionRecord>()
  const view = new ExecutiveCoverage(org, id => live.get(id) ?? null)
  const put = (kind: string, id: string, document: JsonObject) => {
    const key = kind + ':' + id
    const prev = org.get(key)
    const next = { payload_digest: 'c'.repeat(64), record_kind: kind, record_id: id, revision: (prev?.revision ?? 0) + 1,
      document: { mission_id: 'mission-id', ...prev?.document, ...document } }
    org.set(key, next)
    view.changed(next, prev)
  }
  function add(role: string, participant: string, owner: string, assignment: string | null) {
    const id = 'e.' + participant
    const e = { participantId: participant, role, responsibilityId: owner, assignmentId: assignment, disposition: 'continue',
      phase: 'running', nativeThreadId: 'n.' + id, launchId: 'l.' + id, executionId: id, updatedAt: 'now',
      turnProgress: { state: 'active' } } as ParticipantExecutionRecord
    live.set(id, e)
    put('participant', participant, { status: 'active', execution_state: 'running', assignment_id: assignment, responsibility_id: owner,
      execution_id: id, role, native_thread_id: e.nativeThreadId, launch_id: e.launchId })
    put(assignment ? 'assignment' : 'responsibility', assignment ?? owner,
      { role: role === 'executive' ? 'investigation' : role, lifecycle: 'active', current_holder_participant_id: participant, responsibility_id: owner,
        ...(assignment ? { formal_scope: null, parent_assignment_id: null } : { parent_responsibility_id: role === 'executive' ? 'mission' : null }) })
    return e
  }
  const root = add('role1', 'top', 'mission', null)
  const office = add('executive', 'investigator', 'local', null)
  const a = add('researcher', 'one', 'mission', 'a')
  const b = add('researcher', 'two', 'local', 'b')
  const row = (id: string, owner: string, holder: string): JsonObject => ({
    kind: 'assignment', role: 'researcher', id, assignment_id: id, responsibility_id: owner,
    revision: org.get('assignment:' + id)?.revision, payload_digest: org.get('assignment:' + id)?.payload_digest,
    holder_participant_id: holder, holder_execution_state: 'running', lifecycle: 'active', blocked_by: null,
    work_disposition: 'continue' })
  const officeRow = (id: string, holder: string, stopped = 0): JsonObject => ({
    responsibility_id: id, holder_participant_id: holder, lifecycle: 'active', holder_execution_state: 'running',
    governed_researchers: { active_by_holder_state: { stopped } } })
  const orient = (actor: ParticipantExecutionRecord, responsibilities: JsonObject[], assignments: JsonObject[]) => {
    const summary = { research_coverage: {} as JsonObject, responsibilities, active_non_stopped_assignments: assignments }
    view.orient({ result: { orientation: { organization_summary: summary } } }, actor)
    return summary.research_coverage.host_continuation as JsonObject
  }
  const move = (id: string, holder: string, source: string, destination: string, operation: string) => {
    put('assignment', id, { responsibility_id: destination, supervision: { operation_id: operation,
      source_responsibility_id: source, destination_responsibility_id: destination, obligations: 'PRIVATE', reason: 'PRIVATE' } })
    put('participant', holder, { responsibility_id: destination })
  }
  const cold = (read?: ConstructorParameters<typeof ExecutiveCoverage>[2]) => {
    const restarted = new ExecutiveCoverage(org, id => live.get(id) ?? null, read)
    for (const head of org.values()) restarted.changed(head)
    return restarted
  }
  return { view, put, root, office, a, b, row, officeRow, orient, add, move, cold }
}

test('historical reports follow an assignment without affecting current coverage or triggering alerts', async () => {
  const { cold, row, move, office, root, put } = example()
  const original: HandbackSummary = { message_id: 'a'.repeat(64), requested_at: '2026-12-30T17:00:00.000Z',
    time_basis: 'request_mtime', recorded_at: '2026-12-30T19:00:00.000Z' }
  let filings: HandbackSummary[] | undefined
  let reads = 0
  const read = (participant: string, assignment: string) => {
    reads++
    return participant === 'one' && assignment === 'a' ? filings : []
  }
  const first = cold(read)
  const prior = row('a', 'mission', 'one')
  await first.details([prior], root)
  assert.equal((prior.host_handbacks as JsonObject).status, 'incomplete')
  filings = [original]
  move('a', 'one', 'mission', 'local', 'first-move')
  const next = cold(read)
  const notice = next.attention(office, 'during')!
  assert.match(notice.text, /"assignment":"a","transferred":true/)
  assert.doesNotMatch(notice.text, /handback|without_current_note|filing|PRIVATE/)
  notice.presented()
  next.attention(root)!.presented()
  const summary = { research_coverage: {} as JsonObject, active_non_stopped_assignments: [row('a', 'local', 'one')] }
  next.orient({ result: { orientation: { organization_summary: summary } } }, office)
  assert.doesNotMatch(JSON.stringify(summary), /handback|without_current_note|pending_wait|waiting|PRIVATE/)
  assert.equal(reads, 1, 'attention and orientation never enumerate history')
  const detail = async () => {
    const response = row('a', 'local', 'one')
    await next.details([response], office)
    return response
  }
  const response = await detail()
  const history = response.host_handbacks as JsonObject
  assert.equal(history.historical, true)
  assert.equal(history.status, 'indexed')
  assert.deepEqual((history.earliest_filing as JsonObject).read, { operation: 'read', message_id: original.message_id })
  assert.equal((history.latest_filing as JsonObject).time_basis, 'request_mtime')
  assert.equal((history.latest_filing as JsonObject).requested_at, original.requested_at)
  assert.deepEqual(history.reports, [{ operation: 'list', view: 'reports', target: { kind: 'participant', id: 'one' },
    reference: { kind: 'research_handback', assignment_id: 'a' } }])
  assert.equal((response.host_continuation as JsonObject).state, 'active')
  filings = [{ ...original, handling: { participant_id: 'top', text: 'PRIVATE', recorded_at: original.recorded_at, carry_forward: true } },
    { ...original, message_id: 'b'.repeat(64), recorded_at: '2026-12-30T18:00:00.000Z', requested_at: null, time_basis: 'unknown' }]
  const changed = (await detail()).host_handbacks as JsonObject
  assert.equal(changed.retained, 2)
  assert.equal((changed.latest_filing as JsonObject).noted_by, 'top')
  assert.doesNotMatch(JSON.stringify(changed), /PRIVATE|without_current_note|current_wait|carry_forward/)
  assert.equal(next.attention(office, 'during'), undefined)
  assert.equal(next.attention(root), undefined)
  put('participant', office.participantId, { status: 'retired' })
  assert.equal((await detail()).host_handbacks, undefined)
  await next.details([response], office)
  assert.equal(response.host_handbacks, undefined)
  assert.equal(response.assignment_actions, undefined)
})

test('only the same assignment’s retired holders in the current office can add correspondence', async () => {
  const { cold, row, office, put } = example()
  for (const [id, responsibility_id, status] of [['prior', 'local', 'retired'], ['other', 'mission', 'retired'], ['pending', 'local', 'pending']] as const) {
    put('participant', id, { status, role: 'researcher', assignment_id: 'b', responsibility_id })
  }
  const scanned: string[] = []
  const view = cold((person, id) => {
    assert.equal(id, 'b')
    scanned.push(person)
    return []
  })
  await view.details([row('b', 'local', 'two'), row('a', 'mission', 'one')], office)
  assert.deepEqual(scanned.sort(), ['prior', 'two'])
})

test('orientation counts only visible running assignments and keeps the Core lifecycle and each owner separate', () => {
  const { view, put, root, office, row } = example()
  const first = row('a', 'mission', 'one')
  const second = row('b', 'local', 'two')
  const summary = { research_coverage: { scope: 'mission' } as JsonObject,
    active_non_stopped_assignments: [first, second, { ...first, holder_execution_state: 'suspended' }] }
  const output = { result: { orientation: { organization_summary: summary } } }
  view.orient(output, root)
  const totals = () => summary.research_coverage.host_continuation as JsonObject
  assert.equal(summary.research_coverage.scope, 'mission')
  assert.equal(totals().running, 2)
  assert.equal(totals().active, 2)
  assert.deepEqual(totals().direct_blocked_assignments, [])
  assert.equal(second.continuation_state, 'active')
  assert.equal(second.holder_execution_state, 'running')
  put('participant', 'two', { execution_id: 'moved' })
  delete summary.research_coverage.host_continuation
  view.orient(output, office)
  assert.equal(totals().unknown, 1)
  assert.equal(totals().running, 1)
  assert.deepEqual(totals().direct_blocked_assignments, [])
})

test('the whole active portfolio and each executive’s own team include empty programs and focused reads at Mission scale', () => {
  const { root, office, add, officeRow, row, orient } = example()
  const teams = [3, 23, 31, 19, 20, 0, 0]
  const offices = [officeRow('mission', 'top'), officeRow('local', 'investigator')]
  const rows = [row('a', 'mission', 'one'), row('b', 'local', 'two')]
  for (const [index, size] of teams.entries()) {
    if (index >= 2) {
      const executive = add('executive', 'lead.' + index, 'office.' + index, null)
      offices.push(officeRow(executive.responsibilityId, executive.participantId))
    }
    const owner = offices[index]!.responsibility_id as string
    for (let n = index < 2 ? 1 : 0; n < size; n++) {
      const id = 'task.' + index + '.' + n
      const researcher = add('researcher', 'researcher.' + id, owner, id)
      rows.push(row(id, owner, researcher.participantId))
    }
  }
  // The Host knows about another active office that this read does not include.
  add('executive', 'unlisted', 'private', null)
  offices.push({ ...officeRow('held', 'paused'), lifecycle: 'suspended' },
    { ...officeRow('retired', 'closed'), lifecycle: 'closed' })
  const result = orient(root, offices, rows)
  const groups = result.by_responsibility as JsonObject[]
  assert.deepEqual(groups.map(group => group.active_assignments), teams)
  assert.equal(result.active, 96)
  assert.equal(result.direct_active_assignments, 3)
  assert.deepEqual(result.direct_blocked_assignments, [])
  assert.deepEqual(result.current_host_team_sizing, { researchers: 96, active_investigations: 6,
    target_investigations: 10, additional_investigations: 4, lower: 9, upper: 10 })
  assert.deepEqual(groups.filter(group => group.direct).map(group => group.responsibility_id), ['mission'])
  for (const group of groups) {
    assert.equal(group.holder_continuation, 'active')
    assert.deepEqual(group.details, { tool: 'rh_mission_organization', operation: 'list',
      input: { kind: 'research_coverage', focus: { view: 'supervision', responsibility_id: group.responsibility_id } } })
  }
  const local = orient(office, offices, rows)
  assert.deepEqual(local.by_responsibility, [{ ...groups[1], direct: true }])
  assert.equal(local.direct_active_assignments, 23)
  assert.equal(local.running, 23)
  assert.equal(local.current_host_team_sizing, undefined)
  assert.doesNotMatch(JSON.stringify(local), /mission"|office\.|task\.0\.|private|unlisted/)
})

test('active assignments distinguish non-running holders, operational issues and unverifiable progress', () => {
  const { root, add, a, b, put, officeRow, row, orient, view } = example()
  const offices = [officeRow('mission', 'top', 2), officeRow('local', 'investigator', 1)]
  // Stopped holders appear only in Core's office counts. Other inactive holders
  // still have rows. No helper or formal assignment is a researcher.
  const rows = [row('a', 'mission', 'one'), row('b', 'local', 'two'),
    ...['suspended', 'failed', 'not_started'].map(state => ({ ...row(state, 'local', state), holder_execution_state: state })),
    ...['helper', 'admission_reviewer'].map(role => ({ ...row(role, 'local', role), role }))]
  a.phase = 'materialized'
  a.turnProgress!.state = 'draining'
  b.turnProgress!.revisionPending = true
  for (const state of ['active', 'blocked', 'uncertain'] as const) {
    const holder = add('researcher', 'p.' + state, 'local', state)
    holder.turnProgress = { state }
    if (state !== 'active') holder.phase = 'materialized'
    rows.push(row(state, 'local', holder.participantId))
  }
  put('participant', 'investigator', { native_thread_id: 'replaced' })
  const result = orient(root, offices, rows)
  const [direct, delegated] = result.by_responsibility as JsonObject[]
  assert.equal(result.active_assignments, 11)
  assert.equal(result.running, 5)
  assert.equal(result.not_running, 6)
  assert.equal(result.active, 1)
  assert.deepEqual(result.direct_blocked_assignments, [])
  assert.equal(direct!.draining, 1)
  assert.equal(direct!.not_running, 2)
  assert.equal(delegated!.not_running, 4)
  assert.equal(delegated!.blocked_or_uncertain, 2)
  assert.equal(delegated!.unknown, 1)
  assert.equal(delegated!.holder_continuation, 'unknown')
  const first = view.attention(root)!
  assert.doesNotMatch(first.text, /"waiting":/)
  first.presented()
  assert.equal(view.attention(root), undefined)
  a.phase = 'running'
  a.turnProgress!.state = 'blocked'
  const blocked = orient(root, offices, rows)
  assert.equal(blocked.blocked_or_uncertain, 3)
  assert.deepEqual(blocked.direct_blocked_assignments, ['a'])
  assert.match(view.attention(root)!.text, /"view":"supervision","responsibility_id":"mission"/)
})

test('the Host adds no supervisory view for a stale or ineligible caller', () => {
  const { root, office, a, put, row, officeRow, orient, view } = example()
  const offices = [officeRow('mission', 'top'), officeRow('local', 'investigator')]
  const rows = [row('a', 'mission', 'one'), row('b', 'local', 'two')]
  assert.equal(orient(a, offices, rows), undefined)
  assert.equal(orient({ ...office, role: 'role1' }, offices, rows), undefined)
  put('responsibility', 'mission', { current_holder_participant_id: 'successor' })
  assert.equal(orient(root, offices, rows), undefined)
  assert.equal(view.attention(root), undefined)
  put('participant', 'investigator', { launch_id: 'replaced' })
  assert.equal(orient(office, offices, rows), undefined)
  assert.equal(view.attention(office), undefined)
})

test('supervision counts follow the selected disposition, separate from inherited holds and suspended assignments', () => {
  const { root, office, officeRow, row, orient } = example()
  const offices = [officeRow('mission', 'top'), {
    ...officeRow('local', 'investigator'), supervision_researchers: 2, supervision_stopped: 1,
    governed_researchers: { active_by_holder_state: { running: 2, stopped: 3 }, suspended: 4 },
  }]
  const held = { ...row('blocked', 'local', 'on-hold'), work_disposition: 'suspend' }
  const rows = [row('a', 'mission', 'one'), row('b', 'local', 'two'), held]
  const portfolio = orient(root, offices, rows)
  assert.equal(portfolio.active_assignments, 3)
  assert.equal(portfolio.held_assignments, 3)
  assert.equal(portfolio.suspended_assignments, 4)
  assert.equal(portfolio.running, 2)
  assert.equal(portfolio.unknown, 0)
  const local = orient(office, offices, rows)
  assert.equal(local.direct_active_assignments, 2)
  assert.equal(local.not_running, 1)
  assert.deepEqual(local.direct_blocked_assignments, [])
  assert.equal('continuation_state' in held, false)
})

test('only Role1 gets reasoned permanent decisions and guarded succession on every team', async () => {
  const { view, row, root, b, office } = example()
  b.turnProgress = { state: 'blocked', reason: 'provider_request_unclassified' }
  const a = row('a', 'mission', 'one')
  const local = row('b', 'local', 'two')
  await view.details([a, local], root)
  assert.deepEqual(local.host_continuation, { state: 'blocked', phase: 'running', reason: 'provider_request_unclassified', updated_at: 'now' })
  assert.deepEqual(a.inspect_holder, { tool: 'rh_mission_inspect', operation: 'organization', target: { kind: 'assignment', id: 'a' } })
  for (const item of [a, local]) {
    const actions = item.assignment_actions as JsonObject
    assert.deepEqual(actions.guard, { expected_revision: item.revision, expected_payload_digest: item.payload_digest })
    const target = { target_kind: 'assignment', target_id: item.id }
    assert.deepEqual(actions.set_work_state, { ...target, supply: ['state', 'reason'], temporary_states: ['suspended'],
      terminal_states: ['completed', 'withdrawn'] })
    assert.deepEqual(actions.prepare_successor, { ...target, supply: ['participant_id', 'launch_id'] })
    assert.deepEqual(actions.transfer_responsibility, { ...target, expected_holder_participant_id: item.holder_participant_id,
      supply: ['successor_participant_id'] })
    assert.match(String(actions.judgment), /grounds.*bound successor.*current holder.*confirm actual recovery/)
    assert.equal(actions.recommend_to_role1, undefined)
  }
  await view.details([a, local], office)
  assert.equal(a.host_continuation, undefined)
  assert.equal(a.assignment_actions, undefined)
  const { recommend_to_role1: proposal, ...actions } = local.assignment_actions as JsonObject
  assert.deepEqual(actions, {
    tool: 'rh_mission_organization', guard: { expected_revision: local.revision, expected_payload_digest: local.payload_digest },
    revise_assignment: { assignment_id: 'b', supply: ['instructions', 'reason'] },
    set_work_state: { target_kind: 'assignment', target_id: 'b', supply: ['state', 'reason'], temporary_states: ['suspended'] },
  })
  const { body_guidance, ...send } = proposal as JsonObject
  assert.deepEqual(send, { tool: 'rh_mission_message', operation: 'send', target: { kind: 'responsibility', id: 'mission' },
    supply: ['operation_id', 'body'], references: [{ kind: 'assignment', id: 'b', revision: local.revision,
      payload_digest: local.payload_digest, holder_participant_id: 'two' }] })
  assert.match(String(body_guidance), /reasons.*preserve.*changes no appointment/)
  b.turnProgress = { state: 'uncertain', reason: 'unresolved_owner_input' }
  const unguarded = row('b', 'local', 'two')
  delete unguarded.payload_digest
  await view.details([unguarded], office)
  assert.equal(unguarded.assignment_actions, undefined)
  assert.equal((unguarded.host_continuation as JsonObject).reason, 'unresolved_owner_input')
})

test('only actual assignment suspensions offer reopening, without reviving parent holds or old turns', async () => {
  const { view, row, root, b, office, put, officeRow, orient } = example()
  put('assignment', 'b', { lifecycle: 'suspended' })
  put('participant', 'two', { execution_state: 'suspended' })
  b.phase = 'suspended'
  b.disposition = 'suspend'
  const current = (): JsonObject => ({ ...row('b', 'local', 'two'), lifecycle: 'suspended', work_disposition: 'suspend',
    holder_execution_state: 'suspended' })
  const direct = current()
  await view.details([direct], office)
  assert.equal(direct.host_continuation, undefined)
  const actions = direct.assignment_actions as JsonObject
  assert.deepEqual(actions.set_work_state, { target_kind: 'assignment', target_id: 'b', supply: ['state', 'reason'],
    temporary_states: ['active'] })
  assert.equal(actions.revise_assignment, undefined)
  assert.ok(actions.recommend_to_role1)
  const message = orient(office, [officeRow('local', 'investigator')], []).meaning
  assert.match(String(message), /reason and reopening condition.*resume with active.*research_coverage without focus/)
  await view.details([direct], root)
  const wide = direct.assignment_actions as JsonObject
  assert.deepEqual((wide.set_work_state as JsonObject).terminal_states, ['completed', 'withdrawn'])
  const inherited = { ...current(), blocked_by: { id: 'parent' } } as JsonObject
  await view.details([inherited], root)
  assert.equal(inherited.assignment_actions, undefined)
  put('assignment', 'parent', { responsibility_id: 'local', lifecycle: 'suspended' })
  put('assignment', 'b', { parent_assignment_id: 'parent' })
  // Core may name the child suspension first. The parent still binds.
  for (const caller of [office, root]) {
    const child = current()
    await view.details([child], caller)
    assert.equal(child.assignment_actions, undefined)
  }
  put('assignment', 'b', { lifecycle: 'withdrawn', parent_assignment_id: null })
  const ended = current()
  await view.details([ended], root)
  assert.equal(ended.assignment_actions, undefined)
})

test('stopped or failed holders retain their appointment for judgment but no active turn', async () => {
  for (const state of ['stopped', 'failed'] as const) {
    const { view, row, root, b, office, put } = example()
    put('participant', 'two', { execution_state: state })
    const stale: JsonObject = { ...row('b', 'local', 'two'), holder_execution_state: state }
    await view.details([stale], root)
    assert.equal(stale.assignment_actions, undefined, 'inconsistent phase')
    b.phase = state === 'stopped' ? 'completed' : 'failed'
    const item: JsonObject = { ...row('b', 'local', 'two'), holder_execution_state: state }
    await view.details([item], office)
    assert.equal(item.host_continuation, undefined)
    const local = item.assignment_actions as JsonObject
    assert.ok(local.recommend_to_role1)
    assert.equal(local.prepare_successor, undefined)
    assert.equal(local.transfer_responsibility, undefined)
    assert.equal((local.set_work_state as JsonObject).terminal_states, undefined)
    await view.details([item], root)
    assert.equal(item.host_continuation, undefined)
    assert.ok((item.assignment_actions as JsonObject).prepare_successor)
    assert.match(view.attention(root)!.text, /Only you decide.*stopped holder alone settles nothing/)
    put('participant', 'two', { status: 'retired' })
    await view.details([item], root)
    assert.equal(item.assignment_actions, undefined)
  }
})

test('helper coverage is a current scoped observation with no action, inspection or history hints', () => {
  const { cold, row, root, office, b, move, put } = example()
  const item = row('b', 'local', 'two')
  b.turnProgress = { state: 'uncertain', reason: 'PRIVATE' }
  const view = cold(() => assert.fail('no helper correspondence read'))
  Object.assign(item, { assignment_actions: {}, inspect_holder: {}, host_handbacks: {} })
  view.helperDetails([item], root)
  assert.deepEqual(item.host_continuation, { state: 'uncertain', phase: 'running', updated_at: 'now' })
  assert.equal(item.assignment_actions, undefined)
  assert.equal(item.inspect_holder, undefined)
  assert.equal(item.host_handbacks, undefined)
  assert.doesNotMatch(JSON.stringify(item), /PRIVATE/)
  b.turnProgress = { state: 'active' }
  view.helperDetails([item], office)
  assert.equal((item.host_continuation as JsonObject).state, 'active')
  for (const bad of [{ revision: 0 }, { payload_digest: 'stale' }, { payload_digest: undefined }, { holder_participant_id: 'one' }]) {
    const stale: JsonObject = { ...item, ...bad }
    view.helperDetails([stale], root)
    assert.equal(stale.host_continuation, undefined)
  }
  move('b', 'two', 'local', 'mission', 'change')
  view.helperDetails([item], office)
  assert.equal(item.host_continuation, undefined)
  const updated = row('b', 'mission', 'two')
  view.helperDetails([updated], office)
  assert.equal(updated.host_continuation, undefined)
  const current = row('b', 'mission', 'two')
  view.helperDetails([current], root)
  assert.equal((current.host_continuation as JsonObject).state, 'active')
  put('participant', 'top', { execution_state: 'stopped' })
  view.helperDetails([current], root)
  assert.equal(current.host_continuation, undefined)
})

test('retained dispositions cannot advertise active work, raise an alert or disclose a former turn’s reason', async () => {
  const { view, row, root, b, office, orient, officeRow } = example()
  b.turnProgress = { state: 'waiting', decision: { action: 'wait', operationId: 'old', authoredReason: 'PRIVATE' } } as unknown as ParticipantExecutionRecord['turnProgress']
  const local = row('b', 'local', 'two')
  await view.details([local], office)
  assert.equal(local.host_continuation, undefined)
  const summary = orient(root, [officeRow('local', 'investigator')], [local])
  assert.equal(summary.unknown, 1)
  assert.equal(summary.active, 0)
  assert.doesNotMatch(JSON.stringify([summary, local, view.attention(root)]), /PRIVATE|waiting|pending_wait|without_current_note/)
  assert.equal(view.attention(office), undefined)
})

test('current supervisors see genuine blocks following a transfer, without relaying private details', () => {
  const { view, put, root, office, a, move, b } = example()
  assert.equal(view.attention(a), undefined)
  assert.doesNotMatch(view.attention(root)!.text, /transfer_supervision|balance_supervision|provision_supervisor|PRIVATE/)
  view.attention(root)!.presented()
  assert.equal(view.attention(root), undefined)
  assert.equal(view.attention(office), undefined)
  move('a', 'one', 'mission', 'local', 'handoff')
  const portfolio = view.attention(root)!
  assert.match(portfolio.text, /"transferred":1/)
  assert.match(portfolio.text, /"active":2/)
  portfolio.presented()
  assert.equal(view.attention(root), undefined)
  const handoff = view.attention(office)!
  assert.match(handoff.text, /"assignment":"a","transferred":true/)
  assert.match(handoff.text, /revise_assignment.*set_work_state.*send Role1.*grounds.*rh_mission_message/)
  assert.doesNotMatch(handoff.text, /completed or withdrawn|prepare_successor|transfer_supervision|"assignment":"b"|PRIVATE/)
  handoff.presented()
  put('assignment', 'a', { lifecycle: 'suspended' })
  assert.equal(view.attention(office), undefined)
  b.turnProgress = { state: 'uncertain', revisionPending: true }
  assert.equal(view.attention(office), undefined)
  delete b.turnProgress.revisionPending
  assert.match(view.attention(office)!.text, /"assignment":"b","state":"uncertain"/)
  put('responsibility', 'local', { current_holder_participant_id: 'other' })
  assert.equal(view.attention(office), undefined)
})

test('Role1 with no direct holders sees every active team from the first opportunity and on strategy, restart and compaction', () => {
  const { root, office, a, b, add, move, put, view, cold, officeRow, row, orient } = example()
  move('a', 'one', 'mission', 'local', 'routed')
  a.turnProgress!.reason = 'PRIVATE'
  b.turnProgress = { state: 'active' }
  add('executive', 'new-lead', 'empty', null)
  put('participant', 'new-lead', { status: 'pending', execution_state: 'not_started' })
  for (const lifecycle of ['closed', 'suspended']) {
    add('executive', 'lead.' + lifecycle, 'other.' + lifecycle, null)
    put('responsibility', 'other.' + lifecycle, { lifecycle })
  }
  add('executive', 'unrelated', 'other.mission', null)
  put('responsibility', 'other.mission', { mission_id: 'foreign' })
  add('candidate_a1_reviewer', 'formal', 'local', 'formal-assignment')
  add('helper', 'internal', 'local', 'helper-assignment')
  const visible = [row('a', 'local', 'one'), row('b', 'local', 'two')]
  const offices = [officeRow('mission', 'top'), officeRow('local', 'investigator'),
    { ...officeRow('empty', 'new-lead'), holder_execution_state: 'not_started' }]
  const snapshot = orient(root, offices, visible)
  assert.equal(snapshot.direct_active_assignments, 0)
  assert.equal(snapshot.active, 2)
  assert.equal(snapshot.transferred, 1)
  assert.equal(visible[0]!.supervision_transfer, 'recorded')
  assert.equal((snapshot.current_host_team_sizing as JsonObject).active_investigations, 2)
  const proposal = view.attention(root)!
  assert.match(proposal.text, /"office":"mission","lead":"active","top_level":0/)
  assert.match(proposal.text, /"office":"empty","lead":"not_started","top_level":0/)
  assert.match(proposal.text, /"office":"local","lead":"active","top_level":2/)
  assert.match(proposal.text, /"active":2/)
  assert.match(proposal.text, /"researchers":2,"active_investigations":2/)
  assert.match(proposal.text, /unavailable leaders retain their share/)
  assert.match(proposal.text, /"view":"supervision","responsibility_id":"local"/)
  assert.match(proposal.text, /rh_mission_inspect .*"kind":"assignment","id":"a"/)
  assert.doesNotMatch(proposal.text, /other\.|PRIVATE|helper|formal|provision_supervisor|balance_supervision|transfer_supervision/)
  assert.equal(view.attention(root)!.text, proposal.text, 'reading a proposed notice is not delivery')
  proposal.presented()
  assert.equal(view.attention(root), undefined)
  assert.equal(view.attention(root, 'strategy')!.text, proposal.text)
  assert.equal(cold().attention(root)!.text, proposal.text)
  const local = view.attention(office)!
  local.presented()
  const delayed = view.attention(root, 'strategy')!
  view.invalidate(root.executionId)
  delayed.presented()
  assert.equal(view.attention(root)!.text, proposal.text)
  assert.equal(view.attention(office), undefined)
  view.invalidate()
  assert.equal(view.attention(office)!.text, local.text)
})

test('stable team work produces no repeated notice, while replacement, block and failure remain visible', () => {
  const { root, office, b, put, view } = example()
  b.turnProgress = { state: 'active' }
  view.attention(root)!.presented()
  assert.equal(view.attention(office), undefined)
  for (const state of ['draining', 'active', 'starting', 'active'] as const) {
    b.turnProgress = { state }
    assert.equal(view.attention(root), undefined)
    assert.equal(view.attention(office), undefined)
  }
  b.phase = 'materialized'
  b.turnProgress = { state: 'blocked', reason: 'PRIVATE' }
  const delayed = view.attention(root)!
  assert.match(delayed.text, /"blocked_or_uncertain":1/)
  assert.doesNotMatch(delayed.text, /PRIVATE/)
  const blocked = view.attention(office)!
  assert.match(blocked.text, /"assignment":"b","state":"blocked"/)
  blocked.presented()
  assert.equal(view.attention(office), undefined)
  put('participant', 'two', { execution_state: 'failed' })
  const failed = view.attention(root)!
  assert.match(failed.text, /"failed":1/)
  failed.presented()
  delayed.presented()
  assert.equal(view.attention(root), undefined, 'an older presentation must not overwrite a newer one')
  assert.match(view.attention(office)!.text, /"assignment":"b","state":"failed"/)
  put('participant', 'two', { execution_state: 'stopped' })
  const stopped = view.attention(root)!
  assert.match(stopped.text, /"not_running":1,"stopped":1/)
  stopped.presented()
  put('responsibility', 'local', { current_holder_participant_id: 'successor' })
  assert.equal(view.attention(office), undefined)
  assert.match(view.attention(root)!.text, /"office":"local","lead":"unknown"/)
})

test('transfer and subsequent operational blocks are distinct and a genuine recurrence can surface', () => {
  const { a, b, office, root, move, view } = example()
  a.turnProgress = b.turnProgress = { state: 'active' }
  move('a', 'one', 'mission', 'local', 'first')
  const moved = view.attention(office)!
  assert.match(moved.text, /"assignment":"a","transferred":true/)
  assert.doesNotMatch(moved.text, /"state":"waiting"|PRIVATE/)
  moved.presented()
  assert.equal(view.attention(office), undefined)
  a.turnProgress = { state: 'blocked' }
  const blocked = view.attention(office)!
  assert.match(blocked.text, /"assignment":"a","state":"blocked"/)
  assert.doesNotMatch(blocked.text, /"transferred":true/)
  blocked.presented()
  assert.equal(view.attention(office), undefined)
  a.turnProgress = { state: 'active' }
  assert.equal(view.attention(office), undefined)
  a.turnProgress = { state: 'blocked' }
  assert.match(view.attention(office)!.text, /"assignment":"a","state":"blocked"/)
  a.turnProgress = { state: 'active' }
  move('a', 'one', 'local', 'mission', 'second')
  assert.equal(view.attention(office), undefined)
  assert.match(view.attention(root)!.text, /"transferred":1/)
  move('a', 'one', 'mission', 'local', 'third')
  assert.match(view.attention(office)!.text, /"assignment":"a","transferred":true/)
})

test('parent holds, suspended members and formal work cannot trigger ordinary local decisions', () => {
  const { root, office, b, put, view, add } = example()
  put('assignment', 'a', { lifecycle: 'suspended' })
  b.disposition = 'suspend'
  b.turnProgress = { state: 'blocked' }
  add('researcher', 'nested', 'local', 'nested-work')
  put('assignment', 'nested-work', { parent_assignment_id: 'suspended-parent' })
  put('assignment', 'suspended-parent', { lifecycle: 'suspended', responsibility_id: 'local', role: 'advisory' })
  add('admitter', 'formal-holder', 'local', 'admission')
  assert.equal(view.attention(office), undefined)
  const first = view.attention(root)!
  assert.match(first.text, /"researchers":1/)
  assert.match(first.text, /"held_assignments":2/)
  assert.match(first.text, /"suspended_assignments":1/)
  assert.doesNotMatch(first.text, /blocked_or_uncertain|admission|nested-work/)
  b.disposition = 'continue'
  assert.match(view.attention(office)!.text, /"assignment":"b","state":"blocked"/)
  office.disposition = 'suspend'
  assert.equal(view.attention(office), undefined)
})

test('stale details revalidate the caller, holder, assignment revision and digest before any historical read', async () => {
  for (const change of ['caller', 'assignment', 'digest', 'holder', 'responsibility', 'held', 'foreign', 'wrong launch', 'researcher']) {
    const { cold, put, row, b, office } = example()
    const original = row('b', 'local', 'two')
    if (change === 'caller') put('participant', 'investigator', { status: 'retired' })
    if (change === 'assignment') put('assignment', 'b', { instructions: 'different work' })
    if (change === 'digest') original.payload_digest = 'a'.repeat(64)
    if (change === 'holder') put('participant', 'two', { execution_state: 'stopped' })
    if (change === 'responsibility') put('responsibility', 'local', { lifecycle: 'suspended' })
    if (change === 'held') original.work_disposition = 'suspend'
    if (change === 'foreign') original.responsibility_id = 'mission'
    if (change === 'wrong launch') put('participant', 'two', { launch_id: 'replaced' })
    const view = cold(() => assert.fail('stale read on ' + change))
    await view.details([original], change === 'researcher' ? b : office)
    assert.equal(original.host_continuation, undefined, change)
    assert.equal(original.inspect_holder, undefined, change)
    assert.equal(original.assignment_actions, undefined, change)
  }
})
