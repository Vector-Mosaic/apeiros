import assert from 'node:assert/strict'
import test from 'node:test'
import { projectNativeObservation, type CodexExecutionObservation as Observation } from '../../../packages/codex-thread-core/dist/index.js'
import { RepeatedReply, repeatedReplyHint } from './repeated-reply.js'

test('repeated replies direct active participants toward substantive alternatives without yielding the role', () => {
  for (const role of ['researcher', 'executive', 'role1'] as const) {
    const hint = repeatedReplyHint(role)
    assert.match(hint, /final reply here sends no message/)
    assert.doesNotMatch(hint, /\b(?:wait|waiting|finish|park)\b|rh_mission_organization/i)
  }
  assert.match(repeatedReplyHint('researcher'), /responsible executive once.*independent.*alternative.*repeating/)
  assert.match(repeatedReplyHint('executive'), /pending decision.*act on an opportunity.*directly/)
  assert.match(repeatedReplyHint('role1'), /across investigations.*act on what matters/)
})

test('identical complete replies on separate consecutive turns are hints only at that exact edge', () => {
  const r = new RepeatedReply()
  const send = (turn: string, kind: string, source_method: string, overrides: object = {}) =>
    r.observe({ identity: { root_thread_id: 'r', thread_id: 'r', turn_id: turn }, phase: 'received',
      source_method, summary: 'Turn lifecycle', kind, contents: [], details: {}, ...overrides } as unknown as Observation)
  const reply = (id: string, message: string, inject?: () => void, delivered = 'ordinary') => {
    send(id, 'lifecycle', 'turn/started', { summary: 'Native activity received', details: { stage: 'native_receipt' } })
    send(id, 'lifecycle', 'turn/started')
    send(id, 'lifecycle', 'turn/started', { phase: 'processed' })
    send(id, 'message', 'item/completed', { details: { role: 'user' },
      contents: [{ complete: true, update_mode: 'snapshot', field: 'message', text: delivered }] })
    send(id, 'coverage', 'thread/tokenUsage/updated', { details: { reason: 'unsupported_native_notification' } })
    send(id, 'coverage', 'item/completed', { details: { reason: 'native_reasoning_content_not_projected' } })
    inject?.()
    send(id, 'message', 'item/completed', { details: { role: 'assistant' },
      contents: [{ primary_assistant_text: true, complete: true, update_mode: 'snapshot', field: 'message', text: message }] })
    send(id, 'lifecycle', 'turn/completed', { details: { state: 'completed' } })
    send(id, 'lifecycle', 'turn/completed', { phase: 'processed' })
  }
  for (const id of ['a', 'b', 'c']) {
    const exact = 'ordinary. Observed at ' + id + ' with team sizes ' + id
    r.admittedObservation(exact, 'ordinary', 'duty')
    reply(id, 'final ' + id, undefined, exact)
  }
  assert.equal(r.repliesOnly('c', 'ordinary'), true)
  r.admittedObservation('ordinary. Observed at d', 'ordinary', 'duty')
  reply('d', 'final c', undefined, 'ordinary. Observed at d. Actual additional direction')
  assert.equal(r.repliesOnly('d', 'ordinary'), false)
  for (const id of ['e', 'f', 'g']) {
    r.admittedObservation('ordinary ' + id, 'ordinary', id === 'g' ? 'new mandate' : 'duty')
    reply(id, 'final', undefined, 'ordinary ' + id)
  }
  assert.equal(r.repliesOnly('g', 'ordinary'), false)
  r.clear()
  reply('1', 'still here')
  assert.equal(r.matches('1'), false)
  reply('2', 'still here')
  assert.equal(r.matches('2'), true)
  assert.equal(r.matches('2', 'ordinary'), true)
  assert.equal(r.matches('2', 'changed'), false)
  assert.equal(r.repliesOnly('2', 'ordinary'), true)
  assert.equal(r.repliesOnly('2', 'different'), false)
  assert.equal(r.matches('1'), false)
  assert.equal(r.matches(null), false)
  assert.equal(JSON.stringify(r).includes('still here'), false)
  reply('3', 'still here!')
  assert.equal(r.matches('3'), false)
  for (const kind of ['coverage', 'error', 'tool', 'command', 'artifact', 'file', 'work', 'message']) {
    reply('with-' + kind, 'still here!', () => send('with-' + kind, kind, 'item/completed'))
    assert.equal(r.matches('with-' + kind), false)
    reply('after-' + kind, 'still here!')
    assert.equal(r.matches('after-' + kind), false)
  }
  reply('different-role', 'still here!', () => send('different-role', 'tool', 'item/completed',
    { identity: { root_thread_id: 'r', thread_id: 'worker', turn_id: 'helper' } }))
  assert.equal(r.matches('different-role'), true)
  r.clear()
  assert.equal(r.matches('different-role'), false)
})

test('ordinary requests with different replies survive unread markers and require uninterrupted input', () => {
  const r = new RepeatedReply()
  const attempt = (id: string, prompt = 'ordinary', obstacle?: string) => {
    const observe = (kind: string, source_method: string, details = {}, contents: object[] = [], turn: string | null = id) =>
      r.observe({ identity: { root_thread_id: 'r', thread_id: 'r', turn_id: turn }, phase: 'received',
        summary: 'Turn lifecycle', source_method, kind, contents, details } as unknown as Observation)
    const part = (text: string) => ({ field: 'message', text, complete: true, update_mode: 'snapshot' })
    observe('lifecycle', 'turn/started')
    observe('message', 'item/completed', { role: 'user' }, [part(prompt)])
    if (obstacle === 'mail') observe('message', 'item/completed', { role: 'user' }, [part('another direction')])
    else if (obstacle === 'unread') observe('coverage', 'thread/readState/changed', { reason: 'unsupported_native_notification' })
    else if (obstacle) observe(obstacle, 'item/completed')
    observe('message', 'item/completed', { role: 'assistant', phase: 'final' },
      [{ ...part('another final on ' + id), primary_assistant_text: true }])
    observe('coverage', 'thread/readState/changed', { reason: 'unsupported_native_notification' }, [], null)
    observe('lifecycle', 'turn/completed', { state: 'completed' })
    return r.repliesOnly(id, 'ordinary')
  }
  assert.equal(attempt('a'), false)
  assert.equal(attempt('b'), false)
  assert.equal(attempt('c'), true)
  assert.equal(r.matches('c'), false)
  assert.equal(r.repliesOnly('a', 'ordinary'), false)
  assert.equal(r.repliesOnly('c', 'changed'), false)
  assert.equal(attempt('d', 'ordinary with hint'), false)
  for (const reason of ['mail', 'unread', 'command', 'tool', 'error', 'coverage', 'work', 'artifact']) {
    assert.equal(attempt('first-' + reason), false)
    assert.equal(attempt('second-' + reason), false)
    assert.equal(attempt('break-' + reason, 'ordinary', reason), false)
    assert.equal(attempt('following-' + reason), false)
    r.clear()
  }
  assert.equal(JSON.stringify(r).includes('ordinary'), false)
})

test('only scoped raw response bookkeeping survives, never agent mail, interventions or ambiguous boundaries', () => {
  const r = new RepeatedReply()
  let sequence = 0
  const root = 'research'
  const project = (id: string, method: string, p: object = {}, nativeAgentMessage?: Parameters<typeof projectNativeObservation>[1]['nativeAgentMessage']) =>
    projectNativeObservation({ method, params: { threadId: root, turnId: id, ...p } }, {
      rootThreadId: root, parentThreadId: null, depth: 0, nativeAgentMessage,
      receiptId: String(++sequence), receivedAt: new Date().toISOString(),
    }).map((row): Observation => ({ ...row, phase: 'received', caused_by: null }))
  const dispatch = (source_method: string): Observation => ({
    identity: { root_thread_id: root, thread_id: root, parent_thread_id: null, turn_id: null, item_id: null, operation_id: String(++sequence) },
    phase: 'received', source_method, kind: 'lifecycle', summary: 'Native request sent', details: { stage: 'request_dispatch' },
    contents: [], source_time: null, received_at: new Date().toISOString(), caused_by: null,
  })
  const run = (id: string, intervention: Observation[] = [], status = 'completed') => {
    const events = [
      dispatch('turn/start'),
      ...project(id, 'turn/started', { turn: { id, status: 'inProgress' } }),
      ...project(id, 'item/completed', { item: { id: 'input', type: 'userMessage', content: [{ type: 'text', text: 'ordinary' }] } }),
      ...project(id, 'rawResponseItem/completed', { item: { id: 'opaque', type: 'reasoning',
        get content() { return assert.fail('private content read') } } }),
      ...intervention,
      ...project(id, 'item/completed', { item: { id: 'answer', type: 'agentMessage', text: 'different reply ' + id, phase: 'final_answer' } }),
      ...project(id, 'rawResponse/completed'),
      ...project(id, 'turn/completed', { turn: { id, status } }),
      dispatch('thread/managed/control'),
    ]
    for (const event of events) r.observe(event)
    return r.repliesOnly(id, 'ordinary')
  }
  const agent = { item: { id: 'mail', type: 'agent_message' } }
  const raw = project('three', 'rawResponseItem/completed', { item: { id: 'raw', type: 'message' } })[0]!
  const response = project('three', 'rawResponse/completed')[0]!
  assert.ok(raw.kind === 'coverage' && response.kind === 'coverage')
  const blockers: Record<string, Observation[]> = {
    unknown: project('three', 'unsupported/completed'),
    unresolved: project('three', 'rawResponseItem/completed', agent),
    resolved: project('three', 'rawResponseItem/completed', agent, { senderThreadId: 'helper', receiverThreadId: root,
      message: { kind: 'MESSAGE', author: '/root/helper', recipient: '/root', content: 'a new finding' } }),
    wrongReason: [{ ...raw, details: response.details }],
    wrongTurn: project('other', 'rawResponseItem/completed'),
    withoutTurn: project('three', 'rawResponse/completed', { turnId: null }),
    count: [{ ...raw, details: { ...raw.details, count: 2 } }],
    visibleContent: [{ ...response, contents: [{ field: 'message', text: 'more', content_key: '1', complete: true, update_mode: 'snapshot' }] }],
    rejected: [{ ...dispatch('thread/read'), phase: 'rejected' }],
    retry: project('three', 'error', { error: { message: 'retry' }, willRetry: true }),
    steer: [dispatch('turn/steer')],
    interrupt: [dispatch('turn/interrupt')],
    input: [dispatch('thread/managed/input')],
    otherDispatch: [dispatch('thread/mutation')],
    issue: project('three', 'thread/status/changed', { status: { type: 'active', activeFlags: ['waitingOnUserInput'] } }),
    command: project('three', 'item/started', { item: { id: 'calc', type: 'commandExecution', command: 'run' } }),
    plan: project('three', 'turn/plan/updated', { plan: [] }),
    sleep: project('three', 'item/started', { item: { id: 'sleep', type: 'sleep' } }),
    compact: project('three', 'item/completed', { item: { id: 'compact', type: 'contextCompaction' } }),
    threadCompaction: project('three', 'thread/compacted'),
    mismatchedEnd: project('other', 'turn/completed', { turn: { id: 'other', status: 'completed' } }),
  }
  assert.equal(run('one'), false)
  assert.equal(run('two'), false)
  assert.equal(run('three'), true)
  assert.doesNotMatch(JSON.stringify(r), /ordinary|different reply/)
  for (const [why, events] of Object.entries(blockers)) {
    r.clear()
    run('one')
    run('two')
    assert.equal(run('three', events), false, why)
    assert.equal(run('next'), false, why)
  }
  for (const status of ['failed', 'interrupted']) {
    r.clear()
    run('one')
    run('two')
    assert.equal(run('three', [], status), false)
    assert.equal(run('next'), false)
  }
})
