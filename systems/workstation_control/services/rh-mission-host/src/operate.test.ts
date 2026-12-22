import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

import { parseOperatorCommand, summarizeControl } from './operate.js'

test('only explicit activation with the cost acknowledgement can start a Host', () => {
  assert.equal(parseOperatorCommand([]), 'help')
  assert.equal(parseOperatorCommand(['--dry-run']), 'check')
  assert.equal(parseOperatorCommand(['start', '--allow-provider-requests']), 'start')
  for (const args of [['start'], ['start', '--allow-provider-requests', '--dry-run'], ['resume'], ['resume', 'all'],
    ['resume', randomUUID(), randomUUID()], ['--allow-provider-requests'], ['status', '--start']]) {
    assert.throws(() => parseOperatorCommand(args), /Usage|operate\.js/)
  }
  for (const [file, args] of [['main.js', []], ['operate.js', ['start']], ['operate.js', ['--dry-run']]] as const) {
    const result = spawnSync(process.execPath, [fileURLToPath(new URL(file, import.meta.url)), ...args],
      { env: {}, encoding: 'utf8' })
    assert.ok(result.status !== 0 && result.status !== null)
    assert.equal(result.stdout, '')
    assert.match(result.stderr, /operate\.js|Configure the installed BSD or Collatz Mission/)
  }
})

test('status reveals phase counts and the exact hold but omits private request text and identities', () => {
  const command = parseOperatorCommand(['status'])
  assert.ok(typeof command === 'object')
  const id = randomUUID()
  const summary = summarizeControl(command, {
    state: { pauses: [{ operation_id: id, reason: 'operator', detail: 'operator text' }] },
    host: { initialized: true, closing: false, close_failure: null, participants: {
      executions: [{ phase: 'running', account_id: 'private' }, { phase: 'running', message: 'private' }],
    } },
  }, randomUUID())
  assert.deepEqual(JSON.parse(JSON.stringify(summary)), {
    initialized: true, closing: false, close_failure: null, phases: { running: 2 },
    pauses: [{ operation_id: id, reason: 'operator' }],
  })
})
