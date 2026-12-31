import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import type { ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import { CommandFeedback } from './participant-command-feedback.js'
import { ParticipantCommunications, type ParticipantCommunicationOwners } from './participant-communications.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

const due = 600_000
const participant = { participantId: 'researcher', executionId: 'execution', nativeThreadId: 'root' }
const helper = { threadId: 'helper', parentThreadId: 'root', custodyId: 'helper-session' }
const execution = { ...participant, role: 'researcher', nativeCustodyId: 'root-session', assignmentId: 'assignment',
  closedNativeCustodies: {}, nativeHelpers: { helper: { nativeThreadId: 'helper', parentThreadId: 'root',
    nativeCustodyId: 'helper-session', closedNativeCustodies: {} } } } as unknown as ParticipantExecutionRecord

function family(child = false, processId = '72'): ManagedParticipantState {
  const running = [{ itemId: 'shell', processId, turnId: 'launch', status: 'inProgress', exitCode: null, descendantStatus: 'unestablished' }]
  const common = { executionId: participant.executionId, freshness: 'fresh', lifecycle: 'active', mode: 'turn',
    uncertainInputs: [], readErrors: [], commandCoverage: 'connection_lifetime' }
  const control = { executionId: participant.executionId, held: false }
  const command = { commands: running, observedRunningCommands: running }
  return { ...common, threadId: 'root', activeTurnId: 'current', latestTurn: { id: 'current', status: 'inProgress' },
    control: { ...control, custodyId: 'root-session', helpersCoverage: 'current_family_incarnation', helperMembers: child ? [helper] : [] },
    ...(child ? { commands: [], internalHelpers: [{ ...common, ...command, threadId: 'helper', internalHelperParentThreadId: 'root',
      control: { ...control, custodyId: helper.custodyId } }] } : command) } as unknown as ManagedParticipantState
}

function overdue(child = false) {
  const observer = new CommandFeedback()
  const state = family(child)
  assert.deepEqual(observer.observe(execution, state, 0), [])
  assert.deepEqual(observer.observe(execution, state, due - 1), [])
  const [watch] = observer.observe(execution, state, due)
  assert.ok(watch)
  return { observer, state, watch }
}

test('only sustained, positively observed running commands become due and each exact command is handled once', async () => {
  for (const child of [true, false]) {
    const { observer, state, watch } = overdue(child)
    assert.deepEqual(watch.observation.command, { ...participant, nativeThreadId: child ? 'helper' : 'root',
      turnId: 'launch', itemId: 'shell', processId: '72' })
    assert.equal(watch.observation.custodyId, child ? 'helper-session' : 'root-session')
    let checks = 0, notices = 0
    const check = () => observer.check(watch, () => true, async () => { checks++; return true },
      async () => ({ state, execution }), async (id, current, observedMs) => {
        assert.equal(id, 'current')
        assert.equal(current(), true)
        assert.equal(observedMs, due)
        notices++
        return true
      }, due)
    await Promise.all([check(), check()])
    assert.equal(checks, 1)
    assert.equal(notices, 1)
    assert.deepEqual(observer.observe(execution, state, due * 8), [])
    assert.deepEqual(observer.observe(execution, family(child, '73'), due * 8), [])
    assert.equal(observer.current(watch), false)
    assert.equal(observer.observe(execution, family(child, '73'), due * 9)[0]?.observation.command.processId, '73')
    observer.forget(execution.executionId)
    assert.deepEqual(observer.observe(execution, state, due * 10), [])
  }
})

test('a partial or missing read invalidates the opportunity but preserves original process timing', async () => {
  for (const child of [true, false]) {
    const live = family(child)
    const member = child ? live.internalHelpers![0]! : live
    const missing = { ...member, observedRunningCommands: undefined }
    const stale = { ...missing, freshness: 'partial' as const, control: null, commands: [] }
    const gaps: ManagedParticipantState[] = [child ? { ...live, internalHelpers: [missing] } : missing,
      child ? { ...live, internalHelpers: [stale] } : stale,
      { ...live, freshness: 'cached', internalHelpers: undefined, control: null, commands: [] }]
    const observer = new CommandFeedback()
    observer.observe(execution, live, 0)
    for (const gap of gaps) assert.deepEqual(observer.observe(execution, gap, due), [])
    const [watch] = observer.observe(execution, live, due + 1)
    assert.ok(watch)
    let sent = 0
    await observer.check(watch, () => true, async () => true, async () => ({ execution, state: live }),
      async (_turn, current, observedMs) => {
        assert.equal(observedMs, due + 1)
        // A new check cannot rescue a stale in-flight dispatch.
        observer.observe(execution, gaps[0]!, due + 2)
        assert.equal(current(), false)
        observer.observe(execution, live, due + 3)
        assert.equal(current(), false)
        return false
      }, due + 1)
    const [retry] = observer.observe(execution, live, due + 60_001)
    assert.ok(retry)
    await observer.check(retry, () => true, async () => true, async () => ({ execution, state: live }),
      async (_turn, current, elapsed) => {
        assert.equal(elapsed, due + 60_001)
        assert.equal(current(), true)
        sent++
        return true
      }, due + 60_001)
    assert.equal(sent, 1)
    observer.observe(execution, gaps[0]!, 2 * due)
    assert.deepEqual(observer.observe(execution, live, 3 * due), [])
  }
})

test('retirement, positive exit or changed Session drops a clock even when the same handle number reappears', () => {
  const live = family(true)
  const child = live.internalHelpers![0]!
  const exited = { ...child.commands[0]!, status: 'completed', exitCode: 0, descendantStatus: 'settled' as const }
  for (const other of [
    { ...child, observedRunningCommands: undefined, commands: [exited] },
    { ...child, internalHelperClosed: true },
    { ...child, control: { ...child.control!, custodyId: 'new-session' } },
  ]) {
    const { observer, watch } = overdue(true)
    assert.deepEqual(observer.observe(execution, { ...live, internalHelpers: [other] }, due), [])
    assert.equal(observer.current(watch), false)
    assert.deepEqual(observer.observe(execution, live, due + 1), [])
  }
})

test('root turn races suppress stale notices without moving command ownership to a new turn', async () => {
  const { observer, state, watch } = overdue(true)
  const next = { ...state, activeTurnId: 'next', latestTurn: { id: 'next', status: 'inProgress' } }
  await observer.check(watch, () => true, async () => true, async () => ({ execution, state: next }),
    async () => assert.fail('retargeted in-flight notice'), due)
  const [newWatch] = observer.observe(execution, next, due + 60_000)
  assert.equal(observer.current(watch), false)
  assert.ok(newWatch)
  assert.equal(newWatch.observation.command.turnId, 'launch')
  let target
  await observer.check(newWatch, () => true, async () => true, async () => ({ execution, state: next }),
    async turn => { target = turn; return true }, due + 60_000)
  assert.equal(target, 'next')
})

test('managed or unclassified work, retired or idle roots and stale process observations cannot request input', async () => {
  const noSend = async (): Promise<never> => assert.fail('unexpected command notice')
  for (const match of [false, null]) {
    const { observer, watch } = overdue()
    await observer.check(watch, () => true, async () => match, noSend, noSend, due)
  }
  const root = family()
  for (const next of [
    { ...root, observedRunningCommands: undefined }, { ...root, activeTurnId: null },
    { ...root, commandCoverage: 'recovered_partial' as const }, { ...root, lifecycle: 'retired' as const },
    { ...root, control: { ...root.control!, held: true } }, { ...root, freshness: 'partial' as const },
    { ...root, control: { ...root.control!, custodyId: 'rebound' } }, { ...root, uncertainInputs: ['other'] }, family(false, '73'),
  ]) {
    const { observer, watch } = overdue()
    await observer.check(watch, () => true, async () => true, async () => ({ state: next, execution }), noSend, due)
  }
  const { observer, state, watch } = overdue(true)
  assert.deepEqual(observer.observe(execution, { ...state, control: { ...state.control!, helperMembers: [] } }, due), [])
  assert.equal(observer.current(watch), false)
  const reviewer = { ...execution, role: 'admission_reviewer' as const }
  observer.observe(reviewer, state, 0)
  assert.deepEqual(observer.observe(reviewer, state, due), [])
  const racing = overdue()
  await racing.observer.check(racing.watch, () => true, async () => {
    racing.observer.observe(execution, { ...root, observedRunningCommands: undefined }, due + 1)
    return true
  }, noSend, noSend, due)
})

test('command feedback can reach only the original active researcher and stays inert across restart', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-command-feedback-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  const { observation } = overdue(true).watch
  const original = { ...participant, acceptsInput: true }
  let target = original
  let paused = false, current = true
  let afterResolve = () => {}
  const calls: Parameters<ParticipantCommunicationOwners['present']>[1][] = []
  const owners: ParticipantCommunicationOwners = {
    authorize: async () => assert.fail('unsolicited participant request'),
    ordinaryInputPaused: () => paused,
    resolve: async address => {
      assert.deepEqual(address, { kind: 'participant', id: 'researcher' })
      afterResolve()
      return target
    },
    present: async (recipient, input) => {
      assert.deepEqual(recipient, original)
      calls.push(input)
      return { state: 'accepted', nativeTurnId: 'current' }
    },
    reconcile: async () => assert.fail('unexpected reconciliation'),
  }
  let messages = new ParticipantCommunications(directory, owners)
  let elapsed = due
  const send = () => messages.reportCommandFeedback(observation, 'current', () => current, elapsed, {
    sampledAt: '2026-12-30T13:00:00.000Z',
    memory: { state: 'observed', availableBytes: 12 * 2 ** 30, fullStallPercent10s: 8.5, unrelated: 'PRIVATE' },
    writer: { waiting: 2, oldest_ms: 3210 },
  })
  paused = true
  assert.equal(await send(), false)
  paused = false
  target = { ...original, executionId: 'successor' }
  assert.equal(await send(), false)
  target = original
  afterResolve = () => { current = false }
  assert.equal(await send(), false)
  elapsed *= 2
  current = true
  afterResolve = () => {}
  messages = new ParticipantCommunications(directory, owners)
  const opportunity = { ...participant, responsibilityId: null }
  await messages.onParticipantInputOpportunity(opportunity)
  assert.equal(calls.length, 0)
  await Promise.all([send(), send()])
  messages = new ParticipantCommunications(directory, owners)
  assert.equal(await send(), true)
  await messages.onParticipantInputOpportunity(opportunity)
  assert.equal(calls.length, 1)
  assert.equal(calls[0]!.requireActiveTurn?.turnId, 'current')
  assert.equal(calls[0]!.requireActiveTurn?.custodyId, 'root-session')
  assert.equal(calls[0]!.requireHeld, undefined)
  const notice = JSON.parse(calls[0]!.text)
  assert.equal(notice.references[0].native_thread_id, 'helper')
  assert.equal(notice.references[0].turn_id, 'launch')
  assert.equal(notice.references[0].process_id, '72')
  assert.match(notice.body, /10 minutes/)
  assert.match(notice.body, /checkpoint/)
  assert.match(notice.body, /cheapest case/)
  assert.match(notice.body, /12.0 GiB available including reclaimable pages/)
  assert.match(notice.body, /full memory stalls 8.5% over 10s/)
  assert.match(notice.body, /writes waiting 2 \(oldest 3210 ms\)/)
  assert.match(notice.body, /cost, progress and time left are unknown/)
  assert.doesNotMatch(notice.body, /PRIVATE/)
})

test('lost command notice receipt reconciles only the original steer and never schedules a fresh presentation', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-lost-command-feedback-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  const { observation } = overdue().watch
  let attempts = 0, receipts = 0
  const owners: ParticipantCommunicationOwners = {
    authorize: async () => undefined,
    resolve: async () => ({ ...participant, acceptsInput: true }),
    present: async () => { attempts++; throw new Error('lost reply') },
    reconcile: async (_target, _id, _prepared, _helper, advisory) => {
      assert.equal(advisory, true)
      receipts++
      return { state: 'accepted', nativeTurnId: 'current' }
    },
  }
  const messages = new ParticipantCommunications(directory, owners)
  await messages.reportCommandFeedback(observation, 'current', () => true, due)
  const cold = new ParticipantCommunications(directory, owners)
  await cold.reportCommandFeedback(observation, 'later', () => true, 2 * due)
  await cold.onParticipantInputOpportunity({ ...participant, responsibilityId: null })
  assert.equal(attempts, 1)
  assert.equal(receipts, 1)
})
