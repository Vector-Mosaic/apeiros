import assert from 'node:assert/strict'
import test from 'node:test'
import { projectVisibleParticipantItem } from './visible-participant-item.js'

test('retains displayed summaries and agent speech with their native identities and order', () => {
  const reasoning = { type: 'reasoning', id: 'r', summary: ['First paragraph.', 'Second paragraph.'],
    get content(): never { throw new Error('private field accessed') },
    get encryptedContent(): never { throw new Error('private field accessed') } }
  assert.deepEqual(projectVisibleParticipantItem('turn-1', reasoning), {
    turnId: 'turn-1', itemId: 'r', kind: 'reasoning_summary', phase: null,
    parts: reasoning.summary, redactions: [],
  })
  for (const phase of ['commentary', 'partial_answer', 'final_answer', null, undefined] as const) {
    assert.deepEqual(projectVisibleParticipantItem('turn-2', { type: 'agentMessage', id: 'a', phase, text: '  QED.\n' }), {
      turnId: 'turn-2', itemId: 'a', kind: 'agent_message', phase: phase ?? null, parts: ['  QED.\n'], redactions: [],
    })
  }
})

test('excludes private fields, empty summaries, tools and messages from other participants', () => {
  for (const item of [
    { type: 'reasoning', id: 'r', content: ['undisplayed'], summary: [] },
    { type: 'reasoning', id: 'r', summary: [{ text: 'unknown format' }, ' '] },
    { type: 'agentMessage', id: 'a', phase: 'analysis', text: 'unrecognized phase' },
    { type: 'agentMessage', text: 'missing identity' }, { type: 'agentMessage', id: 'a', text: ' ' },
    { type: 'userMessage', id: 'u', content: [{ text: 'user text' }] },
    { type: 'developerMessage', id: 'd', text: 'instruction' },
    { type: 'functionCallOutput', id: 'tool', output: 'tool output' }, null,
  ]) assert.equal(projectVisibleParticipantItem('turn', item), null)
  assert.equal(projectVisibleParticipantItem('', { type: 'agentMessage', id: 'a', text: 'missing turn' }), null)
})

test('honors native history moderation and display restrictions before touching the source text', () => {
  for (const moderation of [{ moderated: true, display: null },
    { moderated: false, display: { action: 'client_policy' } }, {}]) {
    assert.equal(projectVisibleParticipantItem('turn', { type: 'agentMessage', id: 'm', moderation,
      get text(): never { throw new Error('withheld body accessed') } }), null)
  }
  assert.deepEqual(projectVisibleParticipantItem('turn', { type: 'agentMessage', id: 'm', text: 'Public.',
    moderation: { moderated: false, display: null } })?.parts, ['Public.'])
})

test('scrubs credentials, including spans crossing displayed summary paragraphs', () => {
  const result = projectVisibleParticipantItem('turn', { type: 'reasoning', id: 'r', summary: [
    'Before. -----BEGIN PRIVATE KEY-----', 'synthetic private value', '-----END PRIVATE KEY----- After.',
  ] })
  assert.deepEqual(result?.parts, ['Before. [REDACTED:private_key] After.'])
  assert.deepEqual(result?.redactions, ['private_key'])
  const message = projectVisibleParticipantItem('turn', { type: 'agentMessage', id: 'a', text: 'password=fixture-value' })
  assert.deepEqual(message?.parts, ['password=[REDACTED:credential_assignment]'])
})
