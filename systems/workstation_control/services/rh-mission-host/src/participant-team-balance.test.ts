import assert from 'node:assert/strict'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord, ParticipantRole } from './participant-state.js'
import { observeTeamBalance, planTeamBalance, teamSizing, type TeamBalanceRequest } from './participant-team-balance.js'

const top = 'mission.role1'
type Head = NonNullable<ReturnType<Parameters<typeof planTeamBalance>[1]['get']>>

function recovering(e: ParticipantExecutionRecord) {
  e.turnProgress = { state: 'starting' }
  Object.assign(e.lastNativeState!, { activeTurnId: null, latestTurn: { id: 'prior', status: 'completed' } })
}
function resume(e: ParticipantExecutionRecord) {
  e.turnProgress = { state: 'active' }
  Object.assign(e.lastNativeState!, { activeTurnId: 'next', latestTurn: { id: 'next', status: 'inProgress' } })
}

function fixture(sizes: number[], direct = 0) {
  const org = new Map<string, Head>(), live = new Map<string, ParticipantExecutionRecord>()
  const held = new Set<string>()
  const lookup = (id: string) => live.get(id) ?? null
  const next = () => planTeamBalance('mission', org, lookup, e => held.has(e.executionId))
  const read = () => observeTeamBalance('mission', org, lookup, e => held.has(e.executionId))
  const row = (kind: string, id: string) => org.get(kind + ':' + id)!
  function put(kind: string, id: string, doc: JsonObject) {
    const before = row(kind, id)
    const revision = (before?.revision ?? 0) + 1
    org.set(kind + ':' + id, { record_kind: kind, record_id: id, revision,
      payload_digest: (org.size + revision).toString(16).padStart(64, '0'),
      document: { record_id: id, record_kind: kind, mission_id: 'mission', ...before?.document, ...doc } })
  }
  function member(owner: string, assignment: string | null, role: ParticipantRole,
      person = 'p.' + (assignment ?? owner), launch = 'l.' + person) {
    const id = 'e.' + person
    const e: Partial<ParticipantExecutionRecord> = { executionId: id, participantId: person, assignmentId: assignment, responsibilityId: owner, role,
      dispatchId: 'd.' + person, nativeThreadId: 'n.' + person, nativeCustodyId: 'c.' + person, launchId: launch,
      phase: 'running', disposition: 'continue', formalGrant: null, failure: null,
      turnProgress: role === 'helper' || role === 'advisory' ? undefined : { state: 'active' },
      lastNativeState: { executionId: id, threadId: 'n.' + person, freshness: 'fresh', lifecycle: 'active', mode: 'turn',
        control: { executionId: id, custodyId: 'c.' + person, held: false, managedContinuation: 'compare_and_start_v1' } },
    }
    const holder = e as ParticipantExecutionRecord
    live.set(id, holder)
    put('participant', person, { role, status: 'active', responsibility_id: owner, assignment_id: assignment,
      execution_state: 'running', execution_id: id, native_thread_id: e.nativeThreadId, launch_id: launch })
    put('launch', launch, { state: 'materialized', target_kind: assignment ? 'assignment' : 'responsibility',
      target_id: assignment ?? owner, participant_id: person, execution_id: id, native_thread_id: e.nativeThreadId,
      dispatch_id: e.dispatchId })
    return holder
  }
  function office(owner: string, person?: string, launch?: string) {
    const e = member(owner, null, owner === top ? 'role1' : 'executive', person, launch)
    resume(e)
    put('responsibility', owner, { role: owner === top ? 'role1' : 'investigation', lifecycle: 'active',
      current_holder_participant_id: e.participantId, parent_responsibility_id: owner === top ? null : top })
    return e
  }
  function work(owner: string, id: string, parent: string | null = null, role: ParticipantRole = 'researcher') {
    const e = member(owner, id, role)
    put('assignment', id, { responsibility_id: owner, parent_assignment_id: parent, role, lifecycle: 'active',
      formal_scope: null, instructions: 'Current scope of ' + id, current_holder_participant_id: e.participantId })
    return e
  }
  office(top)
  for (let i = 0; i < direct; i++) work(top, 'root.' + i)
  sizes.forEach((size, i) => {
    const owner = 'inv.' + i
    office(owner)
    for (let j = 0; j < size; j++) work(owner, 'work.' + i + '.' + j)
  })

  // Model only Core's accepted supervision changes on ordinary singletons.
  // Native dispatch, execution, holder and turn remain exactly as they were.
  function converge() {
    const requests: TeamBalanceRequest[] = []
    const moved = new Set<string>()
    for (let proposal = next(); proposal; proposal = next()) {
      assert.ok(requests.length < 100, 'planner must converge')
      requests.push(proposal)
      const input = proposal.input
      if (proposal.operation === 'provision_supervisor') {
        office(String(input.responsibility_id), String(input.participant_id), String(input.launch_id))
        continue
      }
      const source = String(input.source_responsibility_id), destination = String(input.destination_responsibility_id)
      assert.notEqual(destination, top)
      assert.notEqual(source, destination)
      const from = row('responsibility', source), to = row('responsibility', destination)
      assert.equal(input.expected_source_revision, from.revision)
      assert.equal(input.expected_source_payload_digest, from.payload_digest)
      assert.equal(input.expected_destination_revision, to.revision)
      assert.equal(input.expected_destination_payload_digest, to.payload_digest)
      for (const item of [input, ...((input.additional_assignments ?? []) as JsonObject[])]) {
        const id = String(item.assignment_id), job = row('assignment', id)
        assert.ok(!moved.has(id), 'no second move for ' + id)
        moved.add(id)
        assert.equal(job.document.responsibility_id, source)
        assert.equal(item.expected_revision, job.revision)
        assert.equal(item.expected_payload_digest, job.payload_digest)
        assert.ok(String(item.obligations).includes(id))
        assert.ok(String(item.shared_work).includes(id))
        put('assignment', id, { responsibility_id: destination,
          supervision: { operation_id: 'placement.' + requests.length } })
        put('participant', String(job.document.current_holder_participant_id), { responsibility_id: destination })
      }
    }
    const counts = new Map<string, number>()
    for (const h of org.values()) if (h.record_kind === 'responsibility') counts.set(h.record_id, 0)
    for (const h of org.values()) if (h.record_kind === 'assignment' && h.document.lifecycle === 'active'
        && h.document.role === 'researcher' && h.document.parent_assignment_id === null && h.document.formal_scope === null) {
      const owner = String(h.document.responsibility_id)
      counts.set(owner, counts.get(owner)! + 1)
    }
    return { counts, requests, moved }
  }
  return { org, live, held, row, put, member, work, next, lookup, converge, read }
}

test('76 researchers including 71 recovering turns and an executive return to eight even teams on their own threads', () => {
  const f = fixture([30, 17, 14, 6, 5, 4])
  const starts: ParticipantExecutionRecord[] = []
  for (const [team, n] of [29, 17, 11, 6, 4, 4].entries()) {
    for (let i = 0; i < n; i++) {
      const e = f.live.get('e.p.work.' + team + '.' + i)!
      recovering(e)
      starts.push(e)
    }
  }
  const lead = f.live.get('e.p.inv.1')!
  recovering(lead)
  const read = f.read()
  assert.deepEqual(read.request, f.next())
  assert.equal(read.observation.staffed_teams, 6)
  assert.equal(read.observation.distribution, 'adjusting')
  assert.deepEqual(read.observation.unready_offices, [{ responsibility_id: 'inv.1', researchers: 17, reason: 'turn_unsettled' }])
  assert.deepEqual(read.observation.ineligible_families, { turn_unsettled: 71 })
  resume(lead)
  assert.deepEqual(f.read().observation.unready_offices, [])
  assert.deepEqual(f.read().observation.ineligible_families, { turn_unsettled: 71 })
  starts.forEach(resume)
  assert.deepEqual(f.read().observation.ineligible_families, {})
  const before = structuredClone(f.live)
  const { counts, moved } = f.converge()
  assert.equal(moved.size, 31)
  assert.deepEqual([...counts.values()].sort((a, b) => a - b), [0, 9, 9, 9, 9, 10, 10, 10, 10])
  assert.equal(f.read().observation.distribution, 'balanced')
  for (const [id, saved] of before) assert.deepEqual(f.live.get(id), saved)
})

test('placement requires the original leader on each endpoint, even when Core reports running', () => {
  for (const endpoint of ['inv.0', 'inv.1']) {
    const f = fixture([11, 0])
    const e = f.live.get('e.p.' + endpoint)!
    recovering(e)
    assert.equal(f.next(), undefined)
    assert.equal(f.read().observation.distribution, 'constrained')
    e.turnProgress = { state: 'active' }
    assert.equal(f.next(), undefined, 'an idle completed predecessor is not the new turn')
    e.lastNativeState!.activeTurnId = 'next'
    assert.equal(f.next(), undefined, 'the acknowledged turn and native read disagree')
    resume(e)
    Object.assign(e.lastNativeState!.control as JsonObject, { activeInference: 1, familyAdmittedTools: 3 })
    assert.deepEqual([...f.converge().counts.values()], [0, 6, 5])
  }
})

test('a historical receipt neither proves a turn has resumed nor prevents supervision after recovery', () => {
  const f = fixture([0], 2)
  const original = f.live.get('e.p.root.0')!
  recovering(original)
  original.retainedWait = { state: 'waiting',
    decision: { action: 'wait', operationId: 'prior-operation', scope: 'scope', turnId: 'prior' } }
  const archived = structuredClone(original)
  assert.deepEqual([...f.converge().moved], ['root.1'])
  assert.deepEqual(original, archived)
  assert.deepEqual(f.read().observation.placement_exceptions,
    [{ responsibility_id: top, reason: 'turn_unsettled', assignment_ids: ['root.0'] }])
  resume(original)
  assert.deepEqual([...f.converge().moved], ['root.0'])
  assert.deepEqual(original.retainedWait, archived.retainedWait)
  assert.equal(f.read().observation.distribution, 'balanced')
})

test('recovering Role1 cannot found an office or donate its team, but cannot prevent another team transfer', () => {
  const f = fixture([], 1)
  const leader = f.live.get('e.p.' + top)!
  recovering(leader)
  assert.equal(f.next(), undefined)
  resume(leader)
  assert.equal(f.next()?.operation, 'provision_supervisor')
  const others = fixture([12, 0], 1)
  const root = others.live.get('e.p.' + top)!
  recovering(root)
  const available = others.converge()
  assert.equal(available.counts.get(top), 1)
  assert.equal(available.moved.size, 5)
  assert.ok(available.requests.every(r => r.input.source_responsibility_id === 'inv.0'))
  resume(root)
  assert.equal(others.next()?.input.source_responsibility_id, top)
  assert.deepEqual([...others.converge().counts.values()].sort((a, b) => a - b), [0, 6, 7])
})

test('77 researchers in six unequal teams reach eight teams with 31 moves and no further churn', () => {
  const f = fixture([30, 17, 14, 7, 5, 4])
  const before = structuredClone(f.live)
  assert.deepEqual(teamSizing(77, 6), { researchers: 77, active_investigations: 6, target_investigations: 8,
    additional_investigations: 2, lower: 9, upper: 10 })
  const { requests, counts, moved } = f.converge()
  assert.deepEqual(requests.filter(r => r.operation === 'provision_supervisor').map(r => r.input.responsibility_id),
    ['inv.apeiros.team.1', 'inv.apeiros.team.2'])
  assert.equal(moved.size, 31)
  assert.deepEqual([...counts.values()].sort((a, b) => a - b), [0, 9, 9, 9, 10, 10, 10, 10, 10])
  assert.ok(requests.some(request => Array.isArray(request.input.additional_assignments)))
  for (const [id, saved] of before) assert.deepEqual(f.live.get(id), saved)
  assert.equal(f.next(), undefined)
})

test('zero, single, exact and partial teams never retire an office or oscillate', () => {
  assert.equal(fixture([]).next(), undefined)
  assert.equal(fixture([0, 0]).next(), undefined)
  for (const [sizes, direct] of [
    [[], 1], [[], 10], [[], 11], [[0, 0, 0, 0], 2], [[1, 0, 0], 0], [[11, 0, 0], 3],
    [[3, 3, 3, 3, 3], 5], [[21, 8, 1], 0], [[2, 0, 1, 4, 2], 1], [[6, 5, 5], 0],
  ] as [number[], number][]) {
    const f = fixture(sizes, direct)
    assert.deepEqual(planTeamBalance('mission', new Map([...f.org].reverse()), f.lookup), f.next())
    const { counts, moved } = f.converge()
    assert.equal(counts.get(top), 0)
    counts.delete(top)
    const n = sizes.reduce((sum, size) => sum + size, direct)
    const k = Math.ceil(n / 10)
    assert.equal(counts.size, Math.max(k, sizes.length))
    assert.equal([...counts.values()].filter(n => n > 0).length, k)
    const floor = Math.floor(n / k), extras = n % k
    for (const size of counts.values()) assert.ok(size === 0 || size === floor || size === Math.ceil(n / k))
    const keep = sizes.slice().sort((a, b) => b - a).slice(0, k)
      .reduce((sum, size, i) => sum + Math.min(size, floor + Number(i < extras)), 0)
    assert.equal(moved.size, n - keep)
    assert.equal(f.next(), undefined)
  }
})

test('crossing 21 to 20 consolidates supervision while retaining offices, then reuses the same spare executive', () => {
  const f = fixture([7, 7, 7])
  assert.equal(f.next(), undefined)
  const retained = structuredClone(f.row('responsibility', 'inv.2'))
  f.put('assignment', 'work.2.6', { lifecycle: 'suspended' })
  assert.deepEqual(teamSizing(20, 3), { researchers: 20, active_investigations: 3, target_investigations: 2,
    additional_investigations: 0, lower: 10, upper: 10 })
  const shrink = f.converge()
  assert.equal(shrink.moved.size, 6)
  assert.deepEqual([...shrink.counts.values()], [0, 10, 10, 0])
  assert.equal(f.read().observation.staffed_teams, 2)
  assert.equal(f.row('assignment', 'work.2.6').document.responsibility_id, 'inv.2')
  assert.deepEqual(f.row('responsibility', 'inv.2'), retained)
  f.put('assignment', 'work.2.6', { lifecycle: 'active' })
  const grow = f.converge()
  assert.ok(grow.requests.every(r => r.operation === 'balance_supervision'))
  assert.equal(grow.moved.size, 6)
  assert.deepEqual([...grow.counts.values()], [0, 7, 7, 7])
  assert.deepEqual(f.row('responsibility', 'inv.2'), retained)
  assert.equal(f.next(), undefined)
})

test('the one surviving team can retain its immovable member without moving or releasing held work', () => {
  const f = fixture([4, 3, 3])
  f.held.add('e.p.work.1.0')
  assert.deepEqual(f.read().observation.ineligible_families, { host_hold: 1 })
  const { counts, moved } = f.converge()
  assert.equal(moved.has('work.1.0'), false)
  assert.deepEqual([...counts.values()], [0, 0, 10, 0])
  f.held.clear()
  assert.equal(f.next(), undefined)
})

test('pinned families across too many teams cause a visible gap, never repeated movement', () => {
  const f = fixture([6, 4])
  f.held.add('e.p.work.0.1')
  f.held.add('e.p.work.1.0')
  const { moved } = f.converge()
  assert.equal(moved.has('work.1.0'), false)
  assert.equal(moved.has('work.0.1'), false)
  const gap = f.read()
  assert.equal(gap.request, undefined)
  assert.equal(gap.observation.distribution, 'constrained')
  assert.equal(gap.observation.staffed_teams, 2)
  assert.equal(gap.observation.target_investigations, 1)
  assert.deepEqual(gap.observation.ineligible_families, { host_hold: 2 })
  assert.deepEqual(gap.observation.placement_exceptions, [
    { responsibility_id: 'inv.0', reason: 'host_hold', assignment_ids: ['work.0.1'] },
    { responsibility_id: 'inv.1', reason: 'host_hold', assignment_ids: ['work.1.0'] },
  ])
  f.held.clear()
  assert.deepEqual([...f.converge().counts.values()], [0, 10, 0])
  assert.equal(f.read().observation.distribution, 'balanced')
})

test('closed and historical identities reserve every component and a pending new office counts only once', () => {
  const f = fixture([], 1)
  f.put('responsibility', 'inv.apeiros.team.1', { lifecycle: 'closed' })
  f.put('participant', 'p.apeiros.team.2', { status: 'retired', responsibility_id: 'old', assignment_id: null })
  f.put('launch', 'launch.apeiros.team.3', { state: 'failed' })
  assert.deepEqual(f.next(), { operation: 'provision_supervisor', input: {
    responsibility_id: 'inv.apeiros.team.4', participant_id: 'p.apeiros.team.4', launch_id: 'launch.apeiros.team.4' } })
  f.put('responsibility', 'inv.apeiros.team.4', { role: 'investigation', parent_responsibility_id: top,
    lifecycle: 'active', current_holder_participant_id: 'p.apeiros.team.4' })
  f.put('launch', 'launch.apeiros.team.4', { state: 'authorized', target_kind: 'responsibility', target_id: 'inv.apeiros.team.4' })
  assert.equal(f.next(), undefined)
  const { observation } = f.read()
  assert.equal(observation.distribution, 'constrained')
  assert.equal(observation.direct_role1, 1)
  assert.deepEqual(observation.unready_offices, [{ responsibility_id: 'inv.apeiros.team.4', researchers: 0, reason: 'pending_launch' }])
})

test('formal, dependent, completed, foreign and inactive work cannot independently generate offices or transfers', () => {
  const f = fixture([10])
  f.work(top, 'review', null, 'admission_reviewer')
  f.put('assignment', 'review', { formal_scope: { role: 'admission_reviewer' } })
  f.work(top, 'child', 'review')
  f.work(top, 'advice', null, 'advisory')
  f.work(top, 'helper', null, 'helper')
  f.work(top, 'completed')
  f.put('assignment', 'completed', { lifecycle: 'completed' })
  f.work(top, 'other')
  f.put('assignment', 'other', { mission_id: 'other' })
  f.work('retired', 'no.office')
  f.put('responsibility', 'retired', { role: 'investigation', lifecycle: 'suspended', parent_responsibility_id: top })
  assert.equal(f.next(), undefined)
})

test('a continuing researcher, retained predecessor and helper family move as a single unchanged root', () => {
  const f = fixture([1], 1)
  const e = f.live.get('e.p.root.0')!
  recovering(e)
  assert.equal(f.next(), undefined)
  resume(e)
  Object.assign(e.lastNativeState!.control as JsonObject, { activeInference: 1, familyAdmittedTools: 2 })
  const before = structuredClone(e)
  f.member(top, 'root.0', 'researcher', 'retained')
  f.put('participant', 'retained', { status: 'retired', execution_state: 'stopped' })
  f.live.delete('e.retained')
  f.work(top, 'helper', 'root.0', 'helper')
  f.work(top, 'advisory', 'helper', 'advisory')
  const a = f.next()
  assert.equal(a?.operation, 'balance_supervision')
  assert.equal(a?.input.assignment_id, 'root.0')
  assert.equal(a?.input.additional_assignments, undefined)
  assert.match(String(a?.input.obligations), /current instructions/)
  assert.match(String(a?.input.obligations), /calculations, independent openings and holds/)
  assert.doesNotMatch(String(a?.input.obligations), /wait|park|suspend/i)
  assert.deepEqual(e, before)
  f.held.add('e.p.advisory')
  assert.equal(f.next(), undefined)
  f.held.clear()
  f.put('participant', 'retained', { status: 'preparing' })
  assert.equal(f.next(), undefined)
  f.put('participant', 'retained', { status: 'retired' })
  f.put('assignment', 'advisory', { formal_scope: { role: 'admitter' } })
  assert.equal(f.next(), undefined)
})

test('ineligible work and unsettled descendants cannot block distinct eligible families', () => {
  const f = fixture([0], 9)
  f.held.add('e.p.root.0')
  f.live.get('e.p.root.1')!.turnProgress = { state: 'blocked' }
  f.live.get('e.p.root.2')!.turnProgress = { state: 'uncertain' }
  f.live.get('e.p.root.3')!.phase = 'materialized'
  f.put('participant', 'p.root.4', { execution_state: 'stopped' })
  f.put('launch', 'l.p.root.5', { state: 'dispatched' })
  f.work(top, 'child', 'root.6', 'helper').disposition = 'suspend'
  f.put('participant', 'incoming', { responsibility_id: top, assignment_id: 'root.7', status: 'pending' })
  const plan = f.next()
  assert.equal(plan?.input.assignment_id, 'root.8')
  assert.equal(plan?.input.additional_assignments, undefined)
})

test('skip stale receiving bindings, incomplete launches, pending succession and out-of-date work', () => {
  const f = fixture([0, 0, 0, 0, 0, 0, 0], 1)
  f.put('launch', 'l.p.inv.0', { native_thread_id: 'stale' })
  f.put('launch', 'other', { target_id: 'inv.1', target_kind: 'responsibility', state: 'authorized' })
  f.member('inv.2', null, 'executive', 'successor')
  f.put('participant', 'successor', { status: 'preparing' })
  f.live.get('e.p.inv.3')!.lastNativeState!.freshness = 'stale'
  f.live.get('e.p.inv.4')!.lastNativeState!.control = { held: true }
  f.live.get('e.p.inv.5')!.dispatchId = 'unrelated'
  assert.equal(f.next()?.input.destination_responsibility_id, 'inv.6')
  f.held.add('e.p.inv.6')
  assert.equal(f.next(), undefined)
  f.held.clear()
  f.row('assignment', 'root.0').payload_digest = ''
  assert.equal(f.next(), undefined)
  assert.equal(f.read().observation.distribution, 'incomplete')
  assert.deepEqual(f.read().observation.placement_exceptions,
    [{ responsibility_id: top, reason: 'invalid_head', assignment_ids: ['root.0'] }])
})

test('a previous transfer retains dispatch identity and prior batches stay together when feasible', () => {
  const f = fixture([12, 0])
  for (let i = 0; i < 12; i++) {
    const id = 'work.0.' + i
    f.live.get('e.p.' + id)!.responsibilityId = 'old'
    f.put('assignment', id, { supervision: { operation_id: i % 2 ? 'odd' : 'even' } })
  }
  const plan = f.next()!
  const selected = [plan.input, ...(plan.input.additional_assignments as JsonObject[])]
  assert.deepEqual(selected.map(item => item.assignment_id), ['work.0.0', 'work.0.10', 'work.0.2', 'work.0.4', 'work.0.6', 'work.0.8'])
  assert.equal(f.converge().moved.size, 6)
})

test('unavailable offices hold their share without churn and stable teams need no execution reads', () => {
  const f = fixture([0, 0], 14)
  f.live.get('e.p.inv.0')!.turnProgress = { state: 'blocked' }
  const first = f.converge()
  assert.equal(first.moved.size, 7)
  assert.equal(first.counts.get(top), 7)
  assert.equal(first.counts.get('inv.1'), 7)
  f.live.get('e.p.inv.0')!.turnProgress = { state: 'active' }
  const last = f.converge()
  assert.equal(last.moved.size, 7)
  assert.equal(last.counts.get(top), 0)
  assert.equal(last.counts.get('inv.0'), 7)
  assert.equal(planTeamBalance('mission', f.org, () => assert.fail('balanced teams need no polling')), undefined)
})
