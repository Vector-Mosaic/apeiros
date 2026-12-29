import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import type { ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import { HelperHandoffActivity } from './participant-helper-recovery.js'
import type { ParticipantNativeHelperCustody } from './participant-state.js'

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
