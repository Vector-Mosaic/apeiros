import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { CodexAppServerBoundary } from './boundary.js'

test('ordinary app-server cwd is independent of thread workspace and metadata reads request no turns', async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'native-process-workspace-'))
  const serviceCwd = path.join(root, 'service')
  const workspace = path.join(root, 'worktree')
  await fs.mkdir(serviceCwd); await fs.mkdir(workspace)
  const script = path.join(root, 'native.cjs')
  await fs.writeFile(script, `const fs=require('node:fs');require('node:readline').createInterface({input:process.stdin}).on('line', line=>{
    const q=JSON.parse(line); if(q.id===undefined)return;
    fs.appendFileSync(${JSON.stringify(path.join(root, 'calls.jsonl'))},JSON.stringify({cwd:process.cwd(),method:q.method,params:q.params})+'\\n');
    const result=q.method==='initialize'?{userAgent:'fixture/1.0.0'}:q.method==='thread/read'?{thread:{id:q.params.threadId,cwd:${JSON.stringify(workspace)},turns:[]}}:{config:{}};
    process.stdout.write(JSON.stringify({id:q.id,result})+'\\n');
  });`)
  const cli = path.join(root, process.platform === 'win32' ? 'codex.cmd' : 'codex')
  const quote = (text: string) => `'${text.replaceAll("'", "'\\''")}'`
  await fs.writeFile(cli, process.platform === 'win32'
    ? `@echo off\r\n"${process.execPath}" "${script}" %*\r\n`
    : `#!/bin/sh\nexec ${quote(process.execPath)} ${quote(script)} "$@"\n`, { mode: 0o700 })
  const boundary = new CodexAppServerBoundary(cli, workspace, { appServerCwd: serviceCwd, restartOnUnexpectedExit: false })
  try {
    await boundary.start()
    const observed = await boundary.readThread('exact-native-id', false)
    assert.equal(observed.thread.cwd, workspace)
    const calls = (await fs.readFile(path.join(root, 'calls.jsonl'), 'utf8')).trim().split('\n').map(line => JSON.parse(line))
    assert.equal(calls.every(call => call.cwd === serviceCwd), true)
    assert.deepEqual(calls.find(call => call.method === 'thread/read').params, { threadId: 'exact-native-id', includeTurns: false })
    assert.equal(calls.some(call => call.method === 'thread/resume'), false)
  } finally { await boundary.stop(); await fs.rm(root, { recursive: true, force: true }) }
})
