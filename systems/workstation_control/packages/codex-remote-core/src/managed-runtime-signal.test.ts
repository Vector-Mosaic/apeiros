import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { requestManagedRuntimeSignal } from './managed-runtime-signal.js'

const id = 'owned.ui'
const invocation = '1234567890abcdef1234567890abcdef'
const running = { runtime_id: id, installed: true, running: true, ready: true,
  ownershipUnverifiable: false, invocation_id: invocation, child: { identity_verified: true },
  signals: { gate: 'SIGUSR2', notify: 'SIGWINCH' }, control: { desired: 'running', revision: 7, holds: {} } }

async function fixture(state: unknown, rejectSignal: boolean, run: (executable: string, root: string, calls: string) => Promise<void>): Promise<void> {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'managed-signal-'))
  const executable = path.join(root, 'runtime')
  const calls = path.join(root, 'calls.jsonl')
  await fs.writeFile(executable, `#!${process.execPath}
const fs=require('node:fs');const args=process.argv.slice(2);
fs.appendFileSync(${JSON.stringify(calls)},JSON.stringify(args)+'\\n');
if(args[0]==='status')process.stdout.write(${JSON.stringify(JSON.stringify(state))});
else { process.stdout.write(JSON.stringify({signal_accepted:true,application_effect_observed:false,started:false}));process.exitCode=${rejectSignal ? 1 : 0}; }
`, { mode: 0o700 })
  try { await run(executable, root, calls) }
  finally { await fs.rm(root, { recursive: true, force: true }) }
}

test('managed attention forwards observed revision and invocation for conditional native admission', async () => {
  await fixture(running, false, async (executablePath, root, calls) => {
    assert.equal(await requestManagedRuntimeSignal({ executablePath, root, runtimeId: id }, 'gate'), true)
    const observed = (await fs.readFile(calls, 'utf8')).trim().split('\n').map(line => JSON.parse(line))
    assert.deepEqual(observed, [
      ['status', '--root', root, '--runtime-id', id, '--format', 'json', '--health'],
      ['signal', '--root', root, '--runtime-id', id, '--format', 'json', '--signal-id', 'gate',
        '--revision', '7', '--invocation-id', invocation],
    ])
  })
})

test('stopped, held and unverified UI never receives an attention action', async () => {
  for (const state of [
    { ...running, control: { ...running.control, desired: 'stopped' } },
    { ...running, control: { ...running.control, holds: { independent: 'retained' } } },
    { ...running, ownershipUnverifiable: true }, { ...running, installed: false },
    { ...running, invocation_id: null }, { ...running, ready: false },
  ]) await fixture(state, false, async (executablePath, root, calls) => {
    assert.equal(await requestManagedRuntimeSignal({ executablePath, root, runtimeId: id }, 'notify'), false)
    assert.equal((await fs.readFile(calls, 'utf8')).trim().split('\n').length, 1)
  })
})

test('native refusal after observation is not retried or replaced with a launch', async () => {
  await fixture(running, true, async (executablePath, root, calls) => {
    assert.equal(await requestManagedRuntimeSignal({ executablePath, root, runtimeId: id }, 'gate'), false)
    assert.equal((await fs.readFile(calls, 'utf8')).trim().split('\n').length, 2)
  })
})
