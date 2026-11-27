import assert from 'node:assert/strict'
import test from 'node:test'
import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { pathToFileURL } from 'node:url'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { readStoppedStartupOriginal, verifyStoppedStartupOriginal } from './participant-stopped-startup.js'

const sha = (v:string) => createHash('sha256').update(v).digest('hex')
const executable = 'fab71a378a60a57859b1e5dc64381735e14e4a9e54564d257db20e50263cfb80'
async function fixture(t: test.TestContext) {
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'missing-native-cwd-'))
  t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const release='a'.repeat(40), root=path.join(dir,'releases',release), workspace=path.join(dir,'workspace')
  const cli=path.join(root,RELEASE_CODEX_CLI_RELATIVE_PATH), receiptPath=path.join(path.dirname(cli),'runtime-identity.json')
  const native={schema:'rh-native-codex-build.v1',status:'passed',build_passed:true,upstream_version:'0.169.0',version_output:'codex-cli 0.169.0',
    target:'x86_64-unknown-linux-gnu',managed_patch_id:'rh-managed-participant-control-v1',managed_regression:{name:'managed_participant_control_and_custody'},
    binaries:{codex:{size_bytes:300000,origin:'patched-source-build',sha256:executable}}}
  const runtimeReceipt=JSON.stringify(native)+'\n'
  await fs.mkdir(path.dirname(cli),{recursive:true});await fs.writeFile(receiptPath,runtimeReceipt,{mode:0o444})
  const profile=missionPermissionProfileId('mission',release), start='2026-11-26T00:00:00Z', finish='2026-11-26T00:01:00Z'
  const context={type:'turn_context',timestamp:start,payload:{turn_id:'turn',cwd:workspace,approval_policy:'never',active_permission_profile:{id:profile}}}
  const firstMissing=path.join(root,'absent'), cwd=path.join(firstMissing,'subdir')
  const item={type:'CommandExecution',id:'item',source:'unified_exec_startup',exit_code:-1,duration:{secs:0,nanos:0},
    cwd:pathToFileURL(cwd).href,command:['/usr/bin/bash','-lc','true'],status:'failed',
    aggregated_output:'Failed to create unified exec process: No such file or directory (os error 2)'}
  const event={type:'event_msg',timestamp:finish,payload:{type:'item_completed',thread_id:'thread',turn_id:'turn',
    started_at_ms:Date.parse(finish),completed_at_ms:Date.parse(finish),item}}
  const turnLine=JSON.stringify(context)+'\n', line=JSON.stringify(event)+'\n'
  const filename=path.join(dir,'rollout-bound-thread.jsonl')
  await fs.writeFile(filename,turnLine+line)
  const stat=await fs.stat(filename), range={path:filename,start_byte:Buffer.byteLength(turnLine),end_byte:stat.size,sha256:sha(line)}
  const tc={start_byte:0,end_byte:range.start_byte,sha256:sha(turnLine)}
  const proc={pid:30,ppid:20,start_ticks:1000,start_unix_ms:Date.parse(start)-100,uid:400,workspace_root:workspace,
    permission_profile_id:profile,exe:cli,canonical_fds:[{fd:7,path:filename,device:stat.dev,inode:stat.ino,bytes:stat.size}],
    native_runtime:{receipt_sha256:sha(runtimeReceipt),sha256:executable,version:'0.169.0',approval_policy:'never',environment:'local',turn_context:tc}}
  const before={observed_at:'2026-11-26T00:02:00Z',unit:{MainPID:'20'},processes:[
    {pid:20,uid:400,cwd:root,canonical_fds:[]},{pid:24,ppid:20,uid:400,canonical_fds:[],bridge_binding:{mission_id:'mission'}},proc]}
  const execution={executionId:'execution',nativeThreadId:'thread',nativeCustodyId:'custody',workspaceRoot:workspace,
    request:{environments:[{environmentId:'local',cwd:workspace}]}} as unknown as ParticipantExecutionRecord
  const target={execution_id:'execution',native_thread_id:'thread',custody_id:'custody',turn_id:'turn',item_id:'item',canonical_item:range}
  const original={canonical_line:line,turn_context_line:turnLine,release_root:root,release_sha:release,command_cwd:cwd,
    first_missing_path:firstMissing,runtime_receipt_json:runtimeReceipt}
  return {root,filename,before,execution,target,original,event,context,proc,tc,range,firstMissing,receiptPath}
}

test('held ENOENT retains the original refusal, dynamically scoped turn and release-owned missing cwd for offline replay',
  {skip:process.getuid?.()!==0},async t=>{
    const f=await fixture(t)
    const original=await readStoppedStartupOriginal(f.target,f.execution,f.before)
    assert.deepEqual(original,f.original)
    await fs.mkdir(f.firstMissing)
    await fs.rename(f.filename,f.filename+'.archived')
    await fs.unlink(f.receiptPath)
    verifyStoppedStartupOriginal(f.target,f.execution,f.before,original)
    await assert.rejects(readStoppedStartupOriginal(f.target,f.execution,f.before),/ENOENT/)
  })

test('pre-create proof rejects a different producer, process, native extent, timing, source, live process ID or old turn',async t=>{
  const f=await fixture(t)
  const run=()=>verifyStoppedStartupOriginal(f.target,f.execution,f.before,f.original)
  run()
  f.proc.native_runtime.sha256='a'.repeat(64);assert.throws(run,/producer_unbound/);f.proc.native_runtime.sha256=executable
  f.proc.ppid=789;assert.throws(run,/producer_unbound/);f.proc.ppid=20
  f.proc.start_unix_ms=Date.parse(f.event.timestamp)+1;assert.throws(run,/turn_changed/);f.proc.start_unix_ms=1
  f.original.runtime_receipt_json+=' ';assert.throws(run,/runtime_receipt_changed/);f.original.runtime_receipt_json=f.original.runtime_receipt_json.slice(0,-1)
  f.original.first_missing_path='/unrelated';assert.throws(run,/directory_witness/);f.original.first_missing_path=f.firstMissing
  f.tc.sha256='c'.repeat(64);assert.throws(run,/record_changed/);f.tc.sha256=sha(f.original.turn_context_line)
  const baseline=structuredClone(f.event.payload.item)
  for (const patch of [{source:'unified_exec_interaction'}, {process_id:'123'}, {duration:{secs:1,nanos:0}},
    {aggregated_output:'No such file or directory'}, {cwd:pathToFileURL('/another-release/missing').href}]) {
    f.event.payload.item={...baseline,...patch}
    f.original.canonical_line=JSON.stringify(f.event)+'\n'
    f.range.end_byte=f.range.start_byte+Buffer.byteLength(f.original.canonical_line);f.proc.canonical_fds[0]!.bytes=f.range.end_byte
    f.range.sha256=sha(f.original.canonical_line)
    assert.throws(run,/original_not_missing|directory_outside/)
  }
})
