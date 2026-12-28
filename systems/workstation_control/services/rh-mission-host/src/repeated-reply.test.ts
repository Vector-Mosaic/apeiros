import assert from 'node:assert/strict'
import test from 'node:test'
import type { CodexExecutionObservation as Observation } from '../../../packages/codex-thread-core/dist/index.js'
import { RepeatedReply } from './repeated-reply.js'

test('identical complete replies on separate consecutive turns are hints only at that exact edge', () => {
  const r = new RepeatedReply()
  const send = (turn: string, kind: string, source_method: string, overrides: object = {}) =>
    r.observe({ identity: { root_thread_id: 'r', thread_id: 'r', turn_id: turn }, phase: 'received',
      source_method, summary: 'Turn lifecycle', kind, contents: [], details: {}, ...overrides } as unknown as Observation)
  const reply = (id: string, message: string, inject?: () => void) => {
    send(id, 'lifecycle', 'turn/started', { summary: 'Native activity received' })
    send(id, 'lifecycle', 'turn/started')
    send(id, 'lifecycle', 'turn/started', { phase: 'processed' })
    send(id, 'message', 'item/completed', { details: { role: 'user' },
      contents: [{ complete: true, update_mode: 'snapshot', field: 'message', text: 'ordinary' }] })
    send(id, 'coverage', 'thread/tokenUsage/updated', { details: { reason: 'unsupported_native_notification' } })
    send(id, 'coverage', 'item/completed', { details: { reason: 'native_reasoning_content_not_projected' } })
    inject?.()
    send(id, 'message', 'item/completed', { details: { role: 'assistant' },
      contents: [{ primary_assistant_text: true, complete: true, update_mode: 'snapshot', field: 'message', text: message }] })
    send(id, 'lifecycle', 'turn/completed', { details: { state: 'completed' } })
    send(id, 'lifecycle', 'turn/completed', { phase: 'processed' })
  }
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
