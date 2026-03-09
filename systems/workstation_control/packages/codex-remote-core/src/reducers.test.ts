import test from 'node:test'
import assert from 'node:assert/strict'

import { matchesWorkspaceRoot, reducePublicThreadStatus, toThreadDetail, toThreadSummary } from './index.js'

test('matches workspace roots across normalized Windows path variants', () => {
  assert.equal(matchesWorkspaceRoot('\\\\?\\C:\\dev\\Automated_Trading_Software', 'C:/dev/Automated_Trading_Software'), true)
})

test('reduces completed turns into done', () => {
  const summary = toThreadSummary({
    id: 'thread-1',
    preview: 'Prompt preview',
    cwd: '\\\\?\\C:\\dev\\Automated_Trading_Software',
    turns: [{ id: 'turn-1', status: 'completed', items: [] }],
  })

  assert.equal(summary.status, 'done')
})

test('reduces active turns into thinking', () => {
  assert.equal(
    reducePublicThreadStatus({
      id: 'thread-2',
      turns: [{ id: 'turn-2', status: 'in_progress', items: [] }],
    }),
    'thinking',
  )
})

test('reduces approval states into waiting_on_approval', () => {
  assert.equal(
    reducePublicThreadStatus({
      id: 'thread-3',
      status: { type: 'waitingForApproval' },
    }),
    'waiting_on_approval',
  )
})

test('maps thread reads into transcript items', () => {
  const detail = toThreadDetail({
    thread: {
      id: 'thread-4',
      preview: 'Preview',
      turns: [
        {
          id: 'turn-4',
          status: 'completed',
          items: [
            {
              type: 'userMessage',
              id: 'item-1',
              content: [{ type: 'text', text: 'hello world' }],
            },
            {
              type: 'agentMessage',
              id: 'item-2',
              text: 'WC_G1_OK',
            },
          ],
        },
      ],
    },
  })

  assert.deepEqual(
    detail.items.map((item) => ({ id: item.id, role: item.role, text: item.text })),
    [
      { id: 'item-1', role: 'user', text: 'hello world' },
      { id: 'item-2', role: 'assistant', text: 'WC_G1_OK' },
    ],
  )
})
