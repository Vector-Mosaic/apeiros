import { strict as assert } from 'node:assert'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import type { ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import { HelperHandoffActivity, helperRecoveryText, helperRecoveryTexts, interruptedFamilyHelpers, parkedFamilyHelpers } from './participant-helper-recovery.js'
import type { ParticipantExecutionRecord, ParticipantNativeHelperCustody } from './participant-state.js'

function census(held = false, calls: unknown = {}, custody = 'current') {
  const ids = ['pending', 'resumed', 'returned', 'closed', 'unknown']
  const common = { executionId: 'worker', freshness: 'fresh', activeTurnId: null }
  return { ...common, threadId: 'parent', latestTurn: { id: held ? 'before' : 'after' },
    control: { executionId: 'worker', custodyId: custody, held, helpersCoverage: 'current_family_incarnation',
      familyHelperCalls: calls, helperMembers: ids.map(threadId => ({ threadId, parentThreadId: 'parent', custodyId: threadId })) },
    internalHelpers: ids.map(threadId => ({
      ...common, threadId, internalHelperParentThreadId: 'parent', internalHelperClosed: threadId === 'closed',
      control: { executionId: 'worker', custodyId: threadId === 'unknown' ? 'mismatch' : threadId },
      activeTurnId: threadId === 'resumed' ? 'new' : null,
      latestTurn: threadId === 'returned' ? { id: 'later', status: 'completed' } : { id: 'prior', status: 'interrupted' },
    })) } as unknown as ManagedParticipantState
}

test('recovery distinguishes a later native turn from queued mail, a closed child and uncertain custody', () => {
  const activity = new HelperHandoffActivity('current')
  const listed = ['pending', 'resumed', 'returned', 'closed', 'unknown'].map(thread_id => ({ thread_id, turn_id: 'prior' }))
  activity.presentedAtHold(census(true), 'scope', listed)
  const calls = { queue_attempted: 1, queue_accepted: 1, queue_accepted_idle: 1 }
  const state = census(false, calls)
  const sample = activity.observe(state)!
  assert.deepEqual(sample, { changed: true, pending: ['pending'], report:
    { helper_calls: calls, presented: 5, still_interrupted: 1, later_turn: 2, closed_without_observed_turn: 1, unconfirmed: 1 } })
  assert.equal(activity.observe(state)?.changed, false)
  assert.equal(activity.observe(census(false, { ...calls, followup_attempted: 1 }))?.changed, true)
  assert.equal(activity.observe(census(true)), undefined)
  assert.equal(activity.observe(census(false, {}, 'other')), undefined)
  assert.equal(activity.observe({ ...state, freshness: 'partial' }), undefined)
  assert.equal(activity.reminder('new-assignment', 'after', sample.pending), undefined)
  assert.equal(activity.reminder('scope', 'before', sample.pending), undefined)
  assert.equal(activity.reminder('scope', 'after', []), undefined)
  const text = activity.reminder('scope', 'after', [...sample.pending, 'unpresented'])!
  assert.match(text, /pending.*followup_task/)
  assert.doesNotMatch(text, /resumed|returned|unknown|unpresented/)
  activity.reminderAdmitted()
  assert.equal(activity.reminder('scope', 'next', sample.pending), undefined)
})

test('operator telemetry does not infer missing observations, include free text or generate reminders for normal completions', () => {
  const activity = new HelperHandoffActivity('current')
  assert.equal(activity.observe(census(false, null)), undefined)
  assert.equal(activity.observe(census(false, { spawn_accepted: -1 })), undefined)
  assert.equal(activity.observe(census(false, { arbitrary_key: 1 })), undefined)
  const sample = activity.observe(census(false, { spawn_attempted: 1, spawn_duplicate_path: 1 }))!
  assert.equal(sample.report.helper_calls?.spawn_duplicate_path, 1)
  assert.equal(sample.report.presented, 0)
  assert.equal(activity.reminder('scope', 'after', ['pending']), undefined)
})

test('held cleanup can unload a presented interrupted helper before the parent has a chance to act', () => {
  const retained: ParticipantNativeHelperCustody = {
    nativeThreadId: 'closed', parentThreadId: 'parent', nativeCustodyId: 'closed', nativeCodeModeCollections: {},
    closedNativeCustodies: { closed: { executionId: 'worker', nativeThreadId: 'closed', custodyId: 'closed',
      closedAt: '2026-12-28T18:19:03Z', finalCommandSequence: 5, commands: [] } },
  }
  const listed = [{ thread_id: 'closed', turn_id: 'prior' }]
  function unloaded(held: boolean, operation = 'automatic', sequence = 5) {
    const p = census(held)
    const member = p.control!.helperMembers!.find(m => m.threadId === 'closed')!
    Object.assign(member, { closed: true, retirementOperationId: operation, finalCommandSequence: sequence })
    Object.assign(p.internalHelpers!.find(c => c.threadId === 'closed')!.control!, { commandSequence: sequence })
    return p
  }
  const a = new HelperHandoffActivity('current')
  a.presentedAtHold(unloaded(true), 'scope', listed, { closed: retained })
  const sample = a.observe(unloaded(false))!
  assert.deepEqual(sample.pending, ['closed'])
  assert.equal(sample.report.still_interrupted, 1)
  assert.equal(sample.report.closed_without_observed_turn, 0)
  assert.equal(a.reminder('scope', 'before', sample.pending), undefined)
  assert.equal(a.reminder('other', 'after', sample.pending), undefined)
  assert.match(a.reminder('scope', 'after', sample.pending)!, /closed.*followup_task.*idle session/)
  a.reminderAdmitted()
  assert.equal(a.reminder('scope', 'later', sample.pending), undefined)
  for (const changed of [unloaded(false, 'different'), unloaded(false, 'automatic', 6), census(false)]) {
    assert.deepEqual(a.observe(changed)!.pending, [])
  }
  for (const change of [
    { latestTurn: null }, { latestTurn: { id: 'prior', status: 'completed' } },
    { latestTurn: { id: 'new', status: 'interrupted' } }, { activeTurnId: 'new' },
    { freshness: 'partial' }, { internalHelperParentThreadId: 'other' },
  ]) {
    const state = unloaded(false)
    Object.assign(state.internalHelpers!.find(c => c.threadId === 'closed')!, change)
    assert.deepEqual(a.observe(state)!.pending, [])
  }
  for (const proof of [undefined, { ...retained, closedNativeCustodies: {} },
      { ...retained, nativeCustodyId: 'different' }, { ...retained, parentThreadId: 'other' }]) {
    const x = new HelperHandoffActivity('current')
    x.presentedAtHold(unloaded(true), 'scope', listed, proof && { closed: proof })
    assert.deepEqual(x.observe(unloaded(false))!.pending, [])
  }
})

function strategicFamily() {
  const edges = [['a', 'parent'], ['b', 'a'], ['c', 'b']] as const
  function censusFor(fresh: boolean) {
    const custody = (id: string) => (fresh ? 'new-' : 'old-') + id
    const common = { executionId: 'worker', freshness: 'fresh', lifecycle: 'suspended', activeTurnId: null }
    const control = (id: string) => ({ executionId: 'worker', custodyId: custody(id), held: true })
    return { ...common, threadId: 'parent', latestTurn: { id: 'before' },
      control: { ...control('parent'), helpersCoverage: 'current_family_incarnation',
        helperMembers: edges.map(([threadId, parentThreadId]) => ({ threadId, parentThreadId, custodyId: custody(threadId) })) },
      internalHelpers: edges.map(([threadId, internalHelperParentThreadId]) => ({
        ...common, threadId, internalHelperParentThreadId, control: control(threadId),
        activeTurnId: fresh || threadId === 'a' ? null : 'turn-' + threadId,
        latestTurn: { id: 'turn-' + threadId, status: threadId === 'a' ? 'completed' : fresh ? 'interrupted' : 'inProgress' },
      })) } as unknown as ManagedParticipantState
  }
  const retained = (id: string) => ({
    nativeThreadId: id, nativeCustodyId: 'old-' + id, closedNativeCustodies: {
      ['old-' + id]: { executionId: 'worker', nativeThreadId: id, custodyId: 'old-' + id, commands: [],
        closedAt: '2026-12-28T18:19:03Z', finalCommandSequence: 0 },
    },
  })
  const old = { ...retained('parent'), executionId: 'worker', role: 'role1',
    lastNativeState: { state: 'parked', participant: censusFor(false) },
    nativeHelpers: Object.fromEntries(edges.map(([id, parentThreadId]) => [id, { ...retained(id), parentThreadId }])) } as unknown as ParticipantExecutionRecord
  const now = structuredClone(old)
  now.nativeCustodyId = 'new-parent'
  for (const [id] of edges) now.nativeHelpers![id]!.nativeCustodyId = 'new-' + id
  return { old, now, current: censusFor(true) }
}

test('only Role1 recovers an interrupted private grandchild through its original idle parent and never a third level', () => {
  const { old, now, current } = strategicFamily()
  const parked = parkedFamilyHelpers(old, 'new-parent')!
  assert.deepEqual(parked, { rootCustodyId: 'old-parent', turns: [
    { threadId: 'b', turnId: 'turn-b', custodyId: 'old-b', via: { threadId: 'a', custodyId: 'old-a' } },
  ] })
  for (const role of ['executive', 'researcher', 'helper', 'advisory', 'admitter', 'closeout', 'candidate_a1_reviewer', 'admission_reviewer'] as const) {
    assert.equal(parkedFamilyHelpers({ ...old, role }, 'new-parent'), null)
    assert.deepEqual(interruptedFamilyHelpers({ ...now, role }, current, parked), [])
  }
  const listed = interruptedFamilyHelpers(now, current, parked)
  assert.deepEqual(listed, [{ thread_id: 'b', turn_id: 'turn-b', parent_thread_id: 'a' }])
  assert.throws(() => helperRecoveryText('parent', listed), /Only Role1/)
  const text = helperRecoveryText('parent', listed, 'role1')
  assert.match(text, /depth 1 parent check the original child/)
  assert.doesNotMatch(text, /depth-1 limit/)
  const activity = new HelperHandoffActivity('new-parent')
  activity.presentedAtHold(current, 'scope', listed, now.nativeHelpers)
  Object.assign(current.control!, { held: false })
  const sample = activity.observe(current)!
  assert.deepEqual(sample.pending, ['b'])
  assert.match(activity.reminder('scope', 'after', sample.pending)!, /b via a.*original direct parent/)
  Object.assign(current.internalHelpers![0]!, { lifecycle: 'retired', internalHelperClosed: true })
  assert.deepEqual(activity.observe(current)!.pending, [])
})

test('Role1 recovery keeps leadership on duty and reproduces only the matching historical family notices', () => {
  const parent = 'native-root'
  const direct = { thread_id: 'a', turn_id: 'turn-a', agent_path: '/root/a' }
  const nested = { thread_id: 'b', turn_id: 'turn-b', parent_thread_id: 'a', agent_path: '/root/a/b' }
  const digest = (text: string) => createHash('sha256').update(text).digest('hex')
  // Exact notice bytes from 434f2720b. The same ordinary direct text also
  // describes Role1 preparations predating the second helper generation.
  const ordinary = '8e64238a850cdc694a5592360977f9c59be2b1cec694350e49e6c926a063f21b'
  for (const role of ['executive', 'researcher'] as const) {
    assert.deepEqual(helperRecoveryTexts(parent, [direct], role).map(digest), [ordinary])
    assert.throws(() => helperRecoveryTexts(parent, [direct, nested], role), /Only Role1/)
  }
  for (const [turns, prior] of [
    [[direct], ['7c34d6a0f5f0d208e33479688bb9206e7d4ad256bf142b1b7684ded27001174b', ordinary]],
    [[nested], ['363f54238acc92973c22a72dd5f95f95e64ff7b5a9b18e9a1e0e4f9b1065e8dd']],
    [[direct, nested], ['a8ceed6d9acd0ba9d4d25c08a861066704cbb5ed2bb7f2edfcaf670d05730605']],
  ] as const) {
    const [current, ...prepared] = helperRecoveryTexts(parent, [...turns], 'role1')
    assert.equal(helperRecoveryText(parent, [...turns], 'role1'), current)
    const previous = prepared.pop()
    assert.match(current, /mandatory holds.*All continuing participants stay on active duty.*independent work/)
    assert.doesNotMatch(current, /waits|wait decisions/)
    assert.equal(previous, current.replace(
      'attribution and mandatory holds. All continuing participants stay on active duty. Advance independent work when a particular step is blocked.',
      'attribution, mandatory holds and justified researcher waits. Role1 and investigation executives stay on active duty. When one question is blocked, advance other work.'))
    assert.deepEqual(prepared.map(digest), prior)
  }
})

test('uncertain ancestry, a settled or superseded turn and a retired helper never create a nested recovery prompt', () => {
  const fixture = strategicFamily()
  const parked = parkedFamilyHelpers(fixture.old, 'new-parent')!
  for (const change of [
    { internalHelperClosed: true }, { lifecycle: 'retired' }, { freshness: 'partial' },
    { internalHelperParentThreadId: 'different' }, { control: null }, { executionId: 'other' },
  ]) {
    for (const i of [0, 1]) {
      const { current } = strategicFamily()
      Object.assign(current.internalHelpers![i]!, change)
      assert.deepEqual(interruptedFamilyHelpers(fixture.now, current, parked), [])
    }
  }
  for (const latestTurn of [{ id: 'turn-b', status: 'completed' }, { id: 'turn-b', status: 'failed' },
    { id: 'followup', status: 'interrupted' }]) {
    const { current } = strategicFamily()
    Object.assign(current.internalHelpers![1]!, { latestTurn })
    assert.deepEqual(interruptedFamilyHelpers(fixture.now, current, parked), [])
  }
  for (const id of ['a', 'b']) {
    const { old, now, current } = strategicFamily()
    delete old.nativeHelpers![id]!.closedNativeCustodies['old-' + id]
    delete now.nativeHelpers![id]!.closedNativeCustodies['old-' + id]
    assert.equal(parkedFamilyHelpers(old, 'new-parent'), null)
    assert.deepEqual(interruptedFamilyHelpers(now, current, parked), [])
  }
})
