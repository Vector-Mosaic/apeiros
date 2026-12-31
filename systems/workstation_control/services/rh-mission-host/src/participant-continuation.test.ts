import assert from 'node:assert/strict'
import test from 'node:test'
import type { ManagedParticipantRequest, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { continuationRequest, continuesResearch, continuedTurnTerminal, controlAction, matchesRecordedChoice, researchControlGuide, samplingDelay,
  turnScope, turnSubmission, validateContinuation, type TurnDecision, type TurnProgress } from './participant-continuation.js'

function bound() {
  const old: ManagedParticipantRequest = { mode: 'goal', executionId: 'researcher', objective: 'A single problem',
    developerInstructions: 'A precise and current mandate.', dynamicTools: [] }
  const request = continuationRequest({ ...old, mode: 'turn' }, 'researcher')
  const e = { role: 'researcher', executionId: old.executionId, request, continuation: request.continuation,
    nativeThreadId: 'native', nativeCustodyId: 'original', turnProgress: { state: 'active' }, closedNativeCustodies: {} } as unknown as ParticipantExecutionRecord
  const actual = { executionId: e.executionId, mode: 'turn', freshness: 'fresh', threadId: 'native', activeTurnId: null,
    latestTurn: { id: 'prior', status: 'failed' }, control: { custodyId: 'original', executionId: e.executionId,
      samplingFailure: { turnId: 'prior', kind: 'rateLimited', httpStatus: 429, retryAfterMs: 95_000 } } } as unknown as ManagedParticipantState
  return { old, e, actual }
}

test('Apeiros continuation is bound to the research root, original thread and exact predecessor', () => {
  const { e, old } = bound()
  assert.throws(() => continuationRequest(old, 'researcher'), /Invalid input/)
  assert.throws(() => continuationRequest(e.request, 'researcher', true), /Invalid input/)
  assert.deepEqual(continuationRequest(old, 'researcher', true).continuation, { owner: 'apeiros', retainedGoal: true })
  assert.equal(continuesResearch(e), true)
  assert.equal(continuesResearch({ ...e, role: 'helper' }), false)
  assert.equal(continuesResearch({ ...e, request: old }), false)
  assert.equal(continuesResearch({ ...e, request: old, continuation: { owner: 'apeiros', retainedGoal: true } }), true)
  for (const role of ['helper', 'advisory', 'admission_reviewer', 'candidate_a1_reviewer', 'admitter', 'closeout'] as const) {
    assert.equal(continuationRequest(old, role), old)
  }
  const pending = turnSubmission(e, 'prior', 'next', turnScope('original'))
  assert.equal(turnSubmission({ ...e, nativeCustodyId: 'next' }, 'prior', 'revision', turnScope('revised')).deliveryId, pending.deliveryId)
  assert.notEqual(turnSubmission({ ...e, nativeThreadId: 'other' }, 'prior', 'next', pending.scope).deliveryId, pending.deliveryId)
  assert.notEqual(turnSubmission(e, 'other', 'next', pending.scope).deliveryId, pending.deliveryId)
  const check = (progress: TurnProgress) => validateContinuation({ ...e, turnProgress: progress }, e)
  check({ state: 'starting', pending })
  for (const change of [{ deliveryId: 'another' }, { custodyId: 'other' }, { scope: 'short' }, { text: '' }]) {
    assert.throws(() => check({ state: 'starting', pending: { ...pending, ...change } }))
  }
  assert.throws(() => check({ state: 'waiting' }))
  assert.throws(() => check({ state: 'completed' }))
  assert.throws(() => check({ state: 'cooldown' }))
  assert.throws(() => validateContinuation({ ...e, request: old, continuation: undefined, turnProgress: undefined }, e))
})

test('all continuing roles stay active and cannot end or suspend their own appointment', () => {
  for (const role of ['role1', 'executive', 'researcher'] as const) {
    const guide = researchControlGuide(role)
    assert.deepEqual(guide.input, { action: ['status', 'continue'] })
    assert.doesNotMatch(guide.effect, /\bwait\b|\bfinish\b/i)
    for (const action of ['status', 'continue']) {
      assert.equal(controlAction(role, { action }), action)
      assert.equal(controlAction(role, { action, reason: 'waiting for evidence' }), null)
    }
    assert.equal(controlAction(role, { action: 'finish', reason: 'done' }), null)
    for (const reason of ['waiting for evidence', 'x'.repeat(2000), ' ', 'x'.repeat(2001), null, 3, undefined]) {
      assert.equal(controlAction(role, { action: 'wait', reason }), null)
    }
    assert.equal(controlAction(role, { action: 'wait', reason: 'evidence', target: 'other' }), null)
    const old = { action: 'wait', reason: 'evidence\0request' }
    assert.equal(controlAction(role, old), null)
    assert.equal(matchesRecordedChoice(role, old, 'wait'), true)
    assert.equal(controlAction(role, { action: 'continue', target: 'other' }), null)
  }
})

test('historical waits remain readable through recovery but cannot be created, settled or restored by new writes', () => {
  const { e } = bound()
  const recorded = { action: 'wait' as const, reason: 'Awaiting an earlier estimate.' }
  const decision = { action: recorded.action, scope: turnScope('original'), turnId: 'prior',
    operationId: 'old-wait', authoredReason: recorded.reason }
  for (const role of ['role1', 'executive', 'researcher'] as const) {
    const active = { ...e, role }
    const parked = { ...active, turnProgress: { state: 'waiting' as const, decision } }
    const draining = { ...active, turnProgress: { state: 'draining' as const, decision } }
    assert.ok(matchesRecordedChoice(role, recorded, 'wait'))
    assert.ok(!matchesRecordedChoice(role, { ...recorded, target: 'other' }, 'wait'))
    assert.ok(!matchesRecordedChoice(role, { ...recorded, reason: '' }, 'wait'))
    assert.equal(controlAction(role, recorded), null)
    validateContinuation(parked)
    validateContinuation(draining)
    validateContinuation(parked, parked)
    validateContinuation(active, parked)
    validateContinuation(active, draining)
    assert.throws(() => validateContinuation(parked, active), /voluntary turn decision/)
    assert.throws(() => validateContinuation(draining, active), /voluntary turn decision/)
    assert.throws(() => validateContinuation(parked, draining), /voluntary turn decision/)
    for (const changed of [{ operationId: 'new' }, { scope: turnScope('other') }, { turnId: 'new' }, { authoredReason: 'new' }]) {
      assert.throws(() => validateContinuation({ ...parked, turnProgress: {
        ...parked.turnProgress, decision: { ...decision, ...changed } } }, parked), /voluntary turn decision/)
    }
  }
  const blocked = { ...e, turnProgress: { state: 'draining' as const, decision: { ...decision, action: 'finish' as const } } }
  const finished = { ...e, turnProgress: { ...blocked.turnProgress, state: 'completed' as const } }
  validateContinuation(finished)
  validateContinuation(finished, finished)
  assert.throws(() => validateContinuation(blocked, e), /voluntary turn decision/)
  assert.throws(() => validateContinuation(finished, blocked), /voluntary turn decision/)
  assert.throws(() => validateContinuation(finished, e), /voluntary turn decision/)
})

test('only an already closed original research turn is a historical finish', () => {
  const { e } = bound()
  const settled = { action: 'finish', reason: 'Limits conveyed.' }
  assert.ok(matchesRecordedChoice('researcher', settled, 'finish'))
  assert.ok(!matchesRecordedChoice('researcher', { ...settled, target: 'other' }, 'finish'))
  assert.ok(!matchesRecordedChoice('executive', settled, 'finish'))
  assert.ok(!matchesRecordedChoice('researcher', { ...settled, reason: ' ' }, 'finish'))
  const proof = { mode: 'turn', latestTurn: { id: 'earlier', status: 'completed' } }
  e.turnProgress = { state: 'draining', decision: { action: 'finish', scope: turnScope('work'),
    turnId: 'earlier', operationId: 'retained' } }
  e.phase = 'suspended'
  assert.equal(continuedTurnTerminal(e, proof), false)
  e.phase = 'completed'
  assert.equal(continuedTurnTerminal(e, proof), false)
  e.turnProgress.state = 'completed'
  assert.equal(continuedTurnTerminal(e, proof), true)
  e.phase = 'suspending'
  assert.equal(continuedTurnTerminal(e, proof), false)
  e.phase = 'completed'
  assert.equal(continuedTurnTerminal(e, { ...proof, latestTurn: { id: 'other', status: 'completed' } }), false)
})

test('Apeiros honors advisory time without drifting and requires matching proof across closure', () => {
  const { e, actual } = bound()
  const delay = samplingDelay(e, actual, 1000)
  assert.ok(delay)
  assert.equal(delay.retryAt, 96_000)
  e.turnProgress = { state: 'cooldown', delay }
  assert.deepEqual(samplingDelay(e, actual, 81_000), delay)
  assert.equal(samplingDelay(e, { ...actual, control: { ...actual.control!, samplingFailure: undefined } }, 81_000), undefined)
  assert.throws(() => validateContinuation({ ...e, turnProgress: { state: 'cooldown', delay: { ...delay, retryAt: 61_000 } } }, e))
  const again = { ...actual, control: { ...actual.control!, custodyId: 'reopened', samplingFailure: undefined } }
  e.nativeCustodyId = 'reopened'
  assert.equal(samplingDelay(e, again, 100_000), undefined)
  const closed = { executionId: e.executionId, nativeThreadId: 'native', custodyId: 'original',
    commands: [], closedAt: new Date(81_000).toISOString(), finalCommandSequence: 0 }
  e.closedNativeCustodies.original = { ...closed, finalCommandSequence: null }
  assert.equal(samplingDelay(e, again, 100_000), undefined)
  e.closedNativeCustodies.original = { ...closed, nativeThreadId: 'stranger' }
  assert.equal(samplingDelay(e, again, 100_000), undefined)
  e.closedNativeCustodies.original = closed
  assert.deepEqual(samplingDelay(e, again, 100_000), delay)
})

test('Apeiros retries only an identified terminal sampling refusal with valid advice', () => {
  const { actual, e } = bound()
  const turn = actual.latestTurn!
  const control = actual.control!
  const proof = control.samplingFailure!
  for (const change of [{ activeTurnId: 'new' }, { threadId: 'other' }, { freshness: 'stale' },
    { latestTurn: { ...turn, quotaFailure: true } }, { latestTurn: { ...turn, incompleteOutputFailure: true } },
    { latestTurn: { ...turn, status: 'interrupted' } }, { control: { ...control, custodyId: 'other' } },
    ...[{ turnId: 'other' }, { retryAfterMs: -1 }, { retryAfterMs: Number.MAX_SAFE_INTEGER }, { retryAfterMs: null },
      { httpStatus: 503 }].map(details => ({ control: { ...control, samplingFailure: { ...proof, ...details } } }))]) {
    assert.equal(samplingDelay(e, { ...actual, ...change } as ManagedParticipantState, 1000), undefined)
  }
  let predecessor = 'prior'
  for (const [index, expected] of [60, 120, 240, 480, 900, 900].entries()) {
    const id = String(index)
    const { text: _, ...edge } = turnSubmission(e, predecessor, 'retry', turnScope('assignment'))
    e.turnProgress!.last = { ...edge, turnId: id }
    const delay = samplingDelay(e, { ...actual, latestTurn: { ...turn, id }, control: { ...control,
      samplingFailure: { turnId: id, kind: 'gateway', httpStatus: 502, retryAfterMs: null } } }, 2000)
    assert.ok(delay)
    assert.equal(delay.delayMs, expected * 1000)
    e.turnProgress!.delay = delay
    predecessor = id
  }
  assert.equal(samplingDelay(e, actual, 5000)?.delayMs, 60_000)
})

test('retained researcher settlement receipts require exact evidence and valid timestamps', () => {
  const { e } = bound()
  const choice: TurnDecision = { action: 'wait', scope: turnScope('current'), turnId: 't', operationId: 'original',
    authoredReason: 'Need an estimate.', requestedAt: '2026-12-30T22:04:00.131Z' }
  e.turnProgress = { state: 'waiting', decision: choice }
  validateContinuation(e)
  validateContinuation({ ...e, phase: 'suspended' }, e)
  validateContinuation({ ...e, pendingHandbacks: [choice] })
  validateContinuation({ ...e, reportedHandback: choice.operationId })
  for (const role of ['role1', 'executive', 'helper', 'advisory'] as const) {
    assert.throws(() => validateContinuation({ ...e, role, pendingHandbacks: [choice] }))
  }
  for (const requestedAt of ['2026-02-30T00:00:00.000Z', 'not a date', '2026-12-30', '2026-12-30T05:00:00', '2026-12-30T05:00:00Z', null, 23]) {
    const decision = { ...choice, requestedAt: requestedAt as string }
    assert.throws(() => validateContinuation({ ...e, turnProgress: { state: 'waiting', decision } }), /decision/)
    assert.throws(() => validateContinuation({ ...e, turnProgress: { state: 'active' }, pendingHandbacks: [decision] }), /handback/)
  }
  for (const pendingHandbacks of [[], [choice, choice], [{ ...choice, action: 'finish' }], [{ ...choice, turnId: '' }],
    [{ ...choice, authoredReason: 'changed' }], [{ ...choice, source: 'other' }], [null]] as TurnDecision[][]) {
    assert.throws(() => validateContinuation({ ...e, pendingHandbacks }), /handback/)
  }
  assert.throws(() => validateContinuation({ ...e, reportedHandback: 'other' }), /handback/)
  assert.throws(() => validateContinuation({ ...e, reportedHandback: 'original', pendingHandbacks: [choice] }), /handback/)
})

test('settled turn choices retain old decisions and omit reason and timing from operational readback', async () => {
  const { e } = bound()
  const { operationalProgress } = await import('./participant-continuation.js')
  const { sameContinuation } = await import('./participant-stopped-mode.js')
  const choice = { action: 'wait' as const, scope: turnScope('current'), turnId: 't', operationId: 'original' }
  e.turnProgress = { state: 'waiting', decision: choice }
  validateContinuation(e)
  const original = { continuation: e.continuation, turnProgress: structuredClone(e.turnProgress) }
  e.turnProgress.decision = { ...choice, authoredReason: 'Awaiting a reply.', requestedAt: '2026-12-30T22:04:00.125Z' }
  validateContinuation(e)
  assert.deepEqual(operationalProgress(e.turnProgress), original.turnProgress)
  assert.equal(sameContinuation(e, original), true)
  assert.equal(sameContinuation(e, { ...original, turnProgress: e.turnProgress }), false)
  original.turnProgress.decision!.operationId = 'different'
  assert.equal(sameContinuation(e, original), false)
  for (const value of [' ', 'a'.repeat(2001), null, 3]) {
    e.turnProgress.decision = { ...choice, authoredReason: value as string }
    assert.throws(() => validateContinuation(e), /decision/)
  }
})
