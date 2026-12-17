import assert from 'node:assert/strict'
import test from 'node:test'
import { RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { identifyStoppedAuxiliaryReaders } from './participant-stopped-readers.js'

function fixture() {
  const sha = 'a'.repeat(40)
  const binding = {workspace_root:'/mission',release_sha:sha,native_executable:'/releases/'+sha+'/'+RELEASE_CODEX_CLI_RELATIVE_PATH,
    permission_profile_id:'rh-mission-linux-'+sha+'-0123456789abcdef',service_uid:999}
  const executions = ['one','two'].map(id => {
    const custodyId = 'custody-'+id, thread = 'thread-'+id
    return {executionId:id, workspaceRoot:'/workers/'+id, nativeThreadId:thread, nativeCustodyId:custodyId, phase:'completed',
      closedNativeCustodies:{[custodyId]:{custodyId,executionId:id,nativeThreadId:thread}},
      nativeHelpers:{},nativeCodeModeCollections:{}} as unknown as ParticipantExecutionRecord
  })
  const process = (pid:number, workspace:string, capacity=false) => ({
    pid,ppid:17,start_ticks:pid*100,exe:binding.native_executable,uid:999,permission_profile_id:binding.permission_profile_id,
    ...(capacity ? {capacity_reader_workspace_root:workspace} : {workspace_root:workspace}),canonical_fds:[] as JsonObject[],
    native_control_stdio:[0,1,2].map(fd=>({fd,inode:pid*100+fd*2,host_inode:pid*100+fd*2+1,host_pid:17,host_fd:pid*3+fd}))})
  const processes:JsonObject[] = [{pid:17,canonical_fds:[]},
    process(21,'/workers/one'),process(22,'/workers/one'),process(23,'/workers/two'),process(24,'/mission',true),
    {pid:25,ppid:17,workspace_root:'/workers/other',canonical_fds:[{path:'/rollout-scientific.jsonl'}]}]
  const before = {unit:{MainPID:'17'},processes}
  const host = {retained_readers:['history:one','history:one:thread-one','history:two','capacity'].map(owner=>({owner,failure:null as string|null}))}
  return {processes,before,host,binding,executions,run:()=>identifyStoppedAuxiliaryReaders(before,host,executions,binding)}
}

test('reconciles original closed source reader pairs, independent capacity, and scientific processes without ordering reader keys',()=>{
  const f = fixture()
  f.host.retained_readers.reverse(); f.processes.reverse()
  assert.deepEqual([...f.run()].sort(),[21,22,23,24])
  f.processes[0]!.workspace_root = '/workers/one'
  assert.deepEqual([...f.run()].sort(),[21,22,23,24])
})

test('requires exact closed custody, retained logical keys, and physical reader counts by workspace',()=>{
  const denied = (change:(f:ReturnType<typeof fixture>)=>void, error: RegExp) => {
    const f = fixture(); change(f); assert.throws(f.run,error)
  }
  denied(f=>{ f.host.retained_readers[1]!.failure='failed' },/logical_owner_invalid/)
  denied(f=>{ f.host.retained_readers[1]!.owner='history:one' },/logical_owner_invalid/)
  denied(f=>{ f.host.retained_readers[1]!.owner='history:one:thread-two' },/history_custody_unestablished/)
  denied(f=>{ f.executions[0]!.closedNativeCustodies={} },/history_custody_unestablished/)
  denied(f=>{ f.executions[0]!.phase='running' },/history_owner_unestablished/)
  denied(f=>{ f.processes.splice(2,1) },/inventory_mismatch/)
  denied(f=>{ f.processes[4]!.capacity_reader_workspace_root = '/other-mission' },/unbound_native_process/)
  denied(f=>{ f.host.retained_readers.pop() },/unbound_native_process/)
})

test('requires original executable, profile, direct Host ownership, idle process, and all unique original socketpairs',()=>{
  const denied = (change:(p:JsonObject, f:ReturnType<typeof fixture>)=>void, error: RegExp) => {
    const f=fixture(); change(f.processes[1]!,f); assert.throws(f.run,error)
  }
  denied(p=>{p.uid=1001},/unbound_native_process/)
  denied(p=>{p.exe='/another/codex'},/unbound_native_process/)
  denied(p=>{p.permission_profile_id='other-profile'},/unbound_native_process/)
  denied(p=>{p.ppid=99},/unbound_native_process/)
  denied(p=>{p.canonical_fds=[{path:'rollout-science.jsonl'}]},/unbound_native_process/)
  denied((p,f)=>{f.processes.push({pid:71,ppid:p.pid,canonical_fds:[]})},/unbound_native_process/)
  denied(p=>{delete p.native_control_stdio},/unbound_native_process/)
  denied(p=>{const links=p.native_control_stdio as JsonObject[];links.pop()},/stdio_binding_changed/)
  denied(p=>{const links=p.native_control_stdio as JsonObject[];links[0]!.host_pid=99},/stdio_binding_changed/)
  denied(p=>{const links=p.native_control_stdio as JsonObject[];links[0]!.inode=links[2]!.host_inode},/stdio_binding_changed/)
  denied((p,f)=>{(f.processes[2]!.native_control_stdio as JsonObject[])[0]!.host_fd=(p.native_control_stdio as JsonObject[])[1]!.host_fd},/stdio_binding_changed/)
})

test('authenticates a1-history readers co-located with active, suspended, or completed scientific processes and rejects drift', () => {
  const sha = 'a'.repeat(40)
  const binding = {
    workspace_root: '/mission', release_sha: sha,
    native_executable: '/releases/' + sha + '/' + RELEASE_CODEX_CLI_RELATIVE_PATH,
    permission_profile_id: 'rh-mission-linux-' + sha + '-0123456789abcdef', service_uid: 999,
  }
  const makeReader = (pid: number, workspace: string) => ({
    pid, ppid: 17, start_ticks: pid * 100, exe: binding.native_executable, uid: 999,
    permission_profile_id: binding.permission_profile_id, workspace_root: workspace,
    canonical_fds: [] as JsonObject[],
    native_control_stdio: [0, 1, 2].map(fd => ({ fd, inode: pid * 100 + fd * 2, host_inode: pid * 100 + fd * 2 + 1, host_pid: 17, host_fd: pid * 3 + fd })),
  })
  const makeScenario = (phase: ParticipantExecutionRecord['phase'] = 'suspended') => {
    const executions = [{
      executionId: 'actor-1', workspaceRoot: '/workers/actor-1',
      nativeThreadId: 'thread-root', nativeCustodyId: 'custody-root', phase,
      closedNativeCustodies: {}, nativeCodeModeCollections: {},
      nativeHelpers: {
        'thread-helper': {
          nativeThreadId: 'thread-helper', parentThreadId: 'thread-root',
          nativeCustodyId: 'custody-helper', closedNativeCustodies: {}, nativeCodeModeCollections: {},
        },
      },
    }] as unknown as ParticipantExecutionRecord[]
    const scientific = {
      pid: 30, ppid: 17, start_ticks: 3000, exe: binding.native_executable, uid: 999,
      permission_profile_id: binding.permission_profile_id, workspace_root: '/workers/actor-1',
      canonical_fds: [{ path: '/sessions/rollout-2026-12-17-thread-root.jsonl' }],
    }
    const codeModeChild = {
      pid: 31, ppid: 30, start_ticks: 3100, exe: '/releases/' + sha + '/codex-code-mode-host',
      uid: 999, canonical_fds: [] as JsonObject[],
    }
    const rootReader = makeReader(40, '/workers/actor-1')
    const helperReader = makeReader(41, '/workers/actor-1')
    const processes: JsonObject[] = [{ pid: 17, canonical_fds: [] }, scientific, codeModeChild, rootReader, helperReader]
    const before = { unit: { MainPID: '17' }, processes }
    const host = {
      retained_readers: [
        { owner: 'a1-history:actor-1:thread-root', failure: null as string | null },
        { owner: 'a1-history:actor-1:thread-helper', failure: null as string | null },
      ],
    }
    return {
      executions, scientific, codeModeChild, rootReader, helperReader, processes, before, host,
      run: () => identifyStoppedAuxiliaryReaders(before, host, executions, binding),
    }
  }

  // Accepted across running, suspending, suspended, and completed phases alongside scientific process + code-mode child.
  for (const phase of ['running', 'suspending', 'suspended', 'completed', 'retired'] as const) {
    const s = makeScenario(phase)
    assert.deepEqual([...s.run()].sort(), [40, 41], `phase=${phase}`)
  }

  // Negative cases fail closed.
  const denied = (change: (s: ReturnType<typeof makeScenario>) => void, error: RegExp, label: string) => {
    const s = makeScenario()
    change(s)
    assert.throws(s.run, error, label)
  }
  denied(s => { s.host.retained_readers[0]!.owner = 'a1-history:actor-1' }, /history_owner_unestablished/, 'missing sourceThread')
  denied(s => { s.host.retained_readers[0]!.owner = 'a1-history:actor-1:' }, /history_owner_unestablished/, 'empty sourceThread')
  denied(s => { s.host.retained_readers[0]!.owner = 'a1-history:actor-1:thread-root:extra' }, /history_owner_unestablished/, 'extra colon segment')
  denied(s => { s.host.retained_readers[0]!.owner = 'a1-history:unknown:thread-root' }, /history_owner_unestablished/, 'unknown execution')
  denied(s => { s.executions[0]!.pendingStoppedRecovery = { operationId: 'op', requestDigest: 'a'.repeat(64), evidence: { handle: 'h', operationId: 'op:e', payloadSha256: 'b'.repeat(64), totalBytes: 1 } } }, /history_owner_unestablished/, 'pendingStoppedRecovery')
  denied(s => { s.host.retained_readers[0]!.owner = 'a1-history:actor-1:thread-unknown' }, /history_custody_unestablished/, 'unknown sourceThread')
  denied(s => { s.host.retained_readers[1]!.owner = 'a1-history:actor-1:thread-root' }, /logical_owner_invalid/, 'duplicate key')
  denied(s => { s.rootReader.canonical_fds = [{ path: '/sessions/rollout-2026-12-17-thread-root.jsonl' }] }, /unbound_native_process/, 'open rollout FD on reader')
  denied(s => { s.processes.push({ pid: 99, ppid: 40, canonical_fds: [] }) }, /unbound_native_process/, 'child process on reader')
  denied(s => { s.host.retained_readers.pop() }, /inventory_mismatch/, 'missing retained_readers entry')
  denied(s => { s.host.retained_readers = [] }, /unbound_native_process/, 'no retained_readers declared')
  denied(s => { s.host.retained_readers[0]!.owner = 'history:actor-1:thread-root' }, /history_owner_unestablished/, 'history prefix still rejects suspended execution')
})
