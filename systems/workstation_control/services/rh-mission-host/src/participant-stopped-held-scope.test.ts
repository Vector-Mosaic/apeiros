import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import test from 'node:test'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { verifyHeldBeforeScope, verifyHeldRestartScope } from './participant-stopped-held-scope.js'
import { previouslyClosed } from './participant-stopped-recovery.js'

function fixture() {
  const release = 'b'.repeat(40), directory = '/opt/fixture/releases/' + release, boot = 'feedface-d552-a188-174f-a4717b310084'
  const binding = {mission_id:'mission.fixture',release_sha:release,workspace_root:'/fixture/project',runtime_dir:'/fixture/runtime'}
  const unitId = 'vector-mosaic-rh-mission.service', group = '/system.slice/' + unitId, machine = 'a'.repeat(32), invocation = 'd'.repeat(32)
  const unit = {Id:unitId,InvocationID:invocation,ActiveState:'deactivating',MainPID:'101',ExecMainPID:'101',ControlGroup:group,Delegate:'no',User:'fixture'}
  const stoppedUnit = {...unit,MainPID:'0',ActiveState:'inactive',ControlGroup:'',InvocationID:''}
  const paths = (list: string[]) => list.map(name => ({path:name, directory:{uid:0,mode:0o755}, procs:{uid:0,mode:0o644}, threads:{uid:0,mode:0o644}}))
  const file = {fd:8,path:'/private/sessions/rollout-day-thread-104.jsonl',device:45,inode:55,bytes:200}
  const native = directory + '/' + RELEASE_CODEX_CLI_RELATIVE_PATH
  const profile = missionPermissionProfileId(binding.mission_id,release)
  const base = {uid:999,start_ticks:2000,ppid:101,canonical_fds:[] as JsonObject[]}
  const bridge = {script:directory+'/scripts/tools/rh_mission.py',operation:'host-bridge-worker',parent_pid:101,
    mission_id:binding.mission_id,workspace_root:binding.workspace_root,runtime_dir:binding.runtime_dir,project_id:'project.example'}
  const reader = {...base,pid:103,exe:native,cwd:binding.runtime_dir,capacity_reader_workspace_root:binding.workspace_root,permission_profile_id:profile,
    native_control_stdio:[0,1,2].map(fd => ({fd,inode:300+fd,host_fd:12+fd,host_inode:400+fd,host_pid:101}))}
  const participant = {...base,pid:104,exe:native,cwd:binding.runtime_dir,workspace_root:'/fixture/work/one',permission_profile_id:profile,canonical_fds:[file]}
  const processes = [
    {...base,pid:101,ppid:1,exe:'/tools/node',cwd:directory},
    {...base,pid:102,exe:'/usr/bin/python3.12',cwd:directory,bridge_binding:bridge}, reader, participant,
  ]
  const original = '2026-11-26T00:00:00Z', closed = '2026-11-26T00:01:00Z'
  const physical = {machine_id_sha256:createHash('sha256').update(machine).digest('hex'),nodename:'fixture',boot_id:boot}
  const before = {unit,observed_at:original,processes,physical_host:physical}
  const after = {unit:stoppedUnit,observed_at:closed,processes:[],physical_host:{...physical},
    original_invocation_id:invocation,original_control_group:group,original_identities_checked:4}
  const zero = '0'.repeat(16)
  const members = processes.map(proc => ({pid:proc.pid,start_ticks:proc.start_ticks,cgroup:group,uid:[999,999,999,999],
    effective_caps:zero,permitted_caps:zero,ambient_caps:zero}))
  const kernel = {machine_id:machine,boot_id:boot,cgroup_path:group,principal_uid:999}
  const scope = {schema:'workstation_control.command_scope_closure.v1',
    before:{...kernel,phase:'before',unit,monotonic_usec:1000,observed_at:original,migration_permissions:paths(['/','/system.slice',group]),
      hierarchy:{device:4,inode:8,populated:1,nodes:[{path:group,pids:members.map(m=>m.pid),members}]}},
    after:{...kernel,phase:'after',unit:stoppedUnit,monotonic_usec:2000,observed_at:closed,migration_permissions:paths(['/','/system.slice']),hierarchy:null}}
  const host = {retained_readers:[{owner:'capacity',failure:null}]}
  const execution = {executionId:'one',nativeThreadId:'thread-104',workspaceRoot:'/fixture/work/one'} as ParticipantExecutionRecord
  const families = new Map([['one',['thread-104']]])
  return {before,after,scope,bridge,file,reader,participant,execution,host,families,binding,run:(withCodeMode = false)=>verifyHeldRestartScope(before,after,scope,host,[execution],families,binding,withCodeMode)}
}

test('the before-only read verifies the original held processes without a later closure observation', () => {
  const f = fixture()
  const read = () => verifyHeldBeforeScope(f.before,f.scope.before,f.host,[f.execution],f.families,f.binding)
  assert.equal(read().invocation_id, f.before.unit.InvocationID)
  assert.equal(Object.hasOwn(read(),'basis'),false)
  f.scope.before.hierarchy.nodes[0]!.members[0]!.start_ticks++
  assert.throws(read,/command_service_scope_unestablished/)
})

test('the held restart joins every actual service member, reader and open native history to its original family', () => {
  const f = fixture(), proof = f.run()
  assert.equal(proof.basis,'verified_service_cgroup_closure')
  assert.deepEqual(proof.participant_files,[{execution_id:'one',pid:104,start_ticks:2000,files:[f.file]}])
})

test('a protected snapshot of the wrong service, bridge, file, reader or family cannot establish this held restart', () => {
  const changes: ((f:ReturnType<typeof fixture>)=>void)[] = [
    f => { f.scope.before.hierarchy.nodes[0]!.pids.push(900)
      f.scope.before.hierarchy.nodes[0]!.members.push({...f.scope.before.hierarchy.nodes[0]!.members[0]!,pid:900}) },
    f => { f.bridge.parent_pid++ }, f => { f.bridge.operation='other' }, f => { f.bridge.workspace_root='/alternate' },
    f => { f.after.physical_host.boot_id='feedface-e736-a94e-adc5-509e0da36366' }, f => { f.after.original_invocation_id='e'.repeat(32) },
    f => { f.file.path='/wrong/rollout-day-other.jsonl' }, f => { f.families.get('one')!.push('missing-helper') },
    f => { f.participant.workspace_root='/unknown' }, f => { f.participant.ppid=102 },
    f => { f.reader.native_control_stdio[0]!.host_pid=102 }, f => { f.after.original_identities_checked-- },
  ]
  for (const change of changes) {
    const f = fixture(); change(f)
    assert.throws(f.run,/stopped_recovery_/)
  }
})

test('an original Code Mode companion is bound to the inventoried native family and all three parent pipes', () => {
  const f = fixture(), node = f.scope.before.hierarchy.nodes[0]!
  const links = [0,1,2].map(fd=>({fd,inode:900+fd,parent_fd:50+fd}))
  const companion = {pid:111,ppid:104,start_ticks:2010,uid:999,exe:f.participant.exe.replace(/codex$/, 'codex-code-mode-host'),
    cwd:f.participant.cwd,canonical_fds:[],code_mode_parent:{pid:104,start_ticks:2000,workspace_root:f.participant.workspace_root,stdio:links}}
  f.before.processes.push(companion)
  node.pids.push(111);node.members.push({...node.members[0]!,pid:111,start_ticks:2010});f.after.original_identities_checked++
  assert.deepEqual(f.run(true).code_mode_children,[{pid:111,start_ticks:2010,native_pid:104,native_start_ticks:2000,workspace_root:'/fixture/work/one'}])
  assert.throws(()=>f.run(),/unbound_process/)
  companion.code_mode_parent.start_ticks--;assert.throws(()=>f.run(true),/code_mode_parent_changed/);companion.code_mode_parent.start_ticks++
  links[1]!.inode=links[0]!.inode;assert.throws(()=>f.run(true),/code_mode_pipes_changed/)
})

test('a lost native thread retains its exclusive original process and transport alongside unrelated open families', () => {
  const f = fixture(), kernel = f.scope.before.hierarchy.nodes[0]!
  const lost = {...f.execution,executionId:'lost',nativeThreadId:'thread-lost',nativeCustodyId:'lost-custody',
    workspaceRoot:'/fixture/work/lost',nativeHelpers:{'thread-helper':{}}} as unknown as ParticipantExecutionRecord
  const socket = [0,1,2].map(fd=>({fd,inode:500+fd,host_pid:101,host_fd:50+fd,host_inode:600+fd}))
  const owner = {...f.participant,pid:105,start_ticks:2100,canonical_fds:[],workspace_root:lost.workspaceRoot,native_control_stdio:socket}
  const pipe = [0,1,2].map(fd=>({fd,inode:700+fd,parent_fd:60+fd}))
  const child = {pid:106,start_ticks:2200,ppid:105,uid:owner.uid,cwd:owner.cwd,exe:owner.exe.replace(/codex$/,'codex-code-mode-host'),
    canonical_fds:[],code_mode_parent:{pid:105,start_ticks:2100,workspace_root:owner.workspace_root,stdio:pipe}}
  f.before.processes.push(owner,child)
  for (const p of [owner,child]) {
    kernel.pids.push(p.pid); kernel.members.push({...kernel.members[0]!,pid:p.pid,start_ticks:p.start_ticks}); f.after.original_identities_checked++
  }
  const target = {execution_id:'lost',native_pid:105,start_ticks:2100}
  const run = () => verifyHeldRestartScope(f.before,f.after,f.scope,f.host,[f.execution,lost],f.families,f.binding,true,target)
  const proof = run()
  assert.equal((proof.unloaded_process as JsonObject).native_thread_id,'thread-lost')
  const idle = () => verifyHeldRestartScope(f.before,f.after,f.scope,f.host,[f.execution,lost],f.families,f.binding,true,target,'absent')
  assert.throws(idle,/unloaded_native_descendants_changed/)
  assert.deepEqual((proof.unloaded_process as JsonObject).transport,socket)
  assert.deepEqual(proof.participant_files,[{execution_id:'one',pid:104,start_ticks:2000,files:[f.file]}])
  assert.throws(()=>f.run(true),/unbound_native_process/)
  target.start_ticks++; assert.throws(run,/unloaded_native_owner/); target.start_ticks--
  socket[1]!.host_fd=f.reader.native_control_stdio[0]!.host_fd; assert.throws(run,/stdio_binding/); socket[1]!.host_fd=51
  pipe[1]!.parent_fd=pipe[0]!.parent_fd; assert.throws(run,/pipes_changed/); pipe[1]!.parent_fd=61
  f.file.path='/private/rollout-day-thread-helper.jsonl'; assert.throws(run,/unloaded_family_file_open/); f.file.path='/private/sessions/rollout-day-thread-104.jsonl'
  child.ppid=104; assert.throws(run,/unloaded_native_descendants_changed/); child.ppid=105
  f.before.processes.push({...child,pid:107,ppid:106,start_ticks:2300})
  kernel.pids.push(107); kernel.members.push({...kernel.members[0]!,pid:107,start_ticks:2300}); f.after.original_identities_checked++
  assert.throws(run,/unloaded_native_descendants_changed/)
  // Removing the two genuine child entries models a different, childless
  // replacement process. Its own three Host endpoints must still be unique.
  f.before.processes.splice(-2); kernel.pids.splice(-2); kernel.members.splice(-2); f.after.original_identities_checked-=2
  assert.equal((idle().unloaded_process as JsonObject).companion,null)
  assert.throws(run,/unloaded_native_descendants_changed/)
  socket[0]!.host_fd=f.reader.native_control_stdio[0]!.host_fd
  assert.throws(idle,/stdio_binding/)
})

test('read-only peer ACP process tree (agy root, worker, and mcp-stdio-relay) is verified under held Code Mode scope', () => {
  const f = fixture(), node = f.scope.before.hierarchy.nodes[0]!
  const releaseDir = f.before.processes[0]!.cwd
  const agyExe = releaseDir + '/systems/workstation_control/services/rh-mission-host/runtime/agy'
  const relayScript = releaseDir + '/systems/workstation_control/packages/antigravity-acp-core/dist/mcp-stdio-relay.js'
  const peerCwd = f.binding.runtime_dir + '/role1-peer/a8e6f1e3d6ba655e'
  const acpRoot = {
    pid: 120, ppid: 101, start_ticks: 2050, uid: 999, exe: agyExe, cwd: peerCwd, canonical_fds: [] as JsonObject[],
    peer_acp_owner: { role: 'acp_root', agent: 'rh_peer_readonly', root_pid: 120, root_start_ticks: 2050, parent_pid: 101, parent_start_ticks: 2000 },
  }
  const acpWorker = {
    pid: 121, ppid: 120, start_ticks: 2060, uid: 999, exe: agyExe, cwd: peerCwd, canonical_fds: [] as JsonObject[],
    peer_acp_owner: { role: 'acp_worker', agent: 'rh_peer_readonly', root_pid: 120, root_start_ticks: 2050, parent_pid: 120, parent_start_ticks: 2050 },
  }
  const acpRelay = {
    pid: 122, ppid: 121, start_ticks: 2070, uid: 999, exe: '/tools/node', cwd: peerCwd, canonical_fds: [] as JsonObject[],
    peer_acp_owner: { role: 'mcp_stdio_relay', root_pid: 120, root_start_ticks: 2050, parent_pid: 121, parent_start_ticks: 2060, script: relayScript },
  }
  f.before.processes.push(acpRoot, acpWorker, acpRelay)
  for (const p of [acpRoot, acpWorker, acpRelay]) {
    node.pids.push(p.pid)
    node.members.push({ ...node.members[0]!, pid: p.pid, start_ticks: p.start_ticks })
    f.after.original_identities_checked++
  }
  const proof = f.run(true)
  assert.deepEqual(proof.peer_acp_children, [
    { pid: 120, start_ticks: 2050, role: 'acp_root', root_pid: 120, root_start_ticks: 2050, cwd: peerCwd },
    { pid: 121, start_ticks: 2060, role: 'acp_worker', root_pid: 120, root_start_ticks: 2050, cwd: peerCwd },
    { pid: 122, start_ticks: 2070, role: 'mcp_stdio_relay', root_pid: 120, root_start_ticks: 2050, cwd: peerCwd },
  ])
  assert.throws(() => f.run(false), /stopped_recovery_held_scope_record_invalid/)
  acpRoot.peer_acp_owner.agent = 'other'; assert.throws(() => f.run(true), /peer_acp_root_changed/); acpRoot.peer_acp_owner.agent = 'rh_peer_readonly'
  acpRoot.cwd = f.binding.runtime_dir + '/other/a8e6f1e3d6ba655e'; assert.throws(() => f.run(true), /peer_acp_owner_changed/); acpRoot.cwd = peerCwd
  acpRelay.peer_acp_owner.script = '/tmp/evil.js'; assert.throws(() => f.run(true), /peer_acp_relay_changed/); acpRelay.peer_acp_owner.script = relayScript
  acpWorker.canonical_fds.push(f.file); assert.throws(() => f.run(true), /peer_acp_owner_changed/); acpWorker.canonical_fds.pop()
})

test('previouslyClosed accepts dormant suspended workers with disposition=suspend only when all custody is closed and settled', () => {
  const closedRecord = {
    executionId: 'dormant-1',
    phase: 'suspended',
    disposition: 'suspend',
    nativeThreadId: 'thread-dormant',
    nativeCustodyId: 'custody-dormant',
    closedNativeCustodies: {
      'custody-dormant': { custodyId: 'custody-dormant', executionId: 'dormant-1', nativeThreadId: 'thread-dormant' },
    },
    nativeCodeModeCollections: {},
    nativeHelpers: {
      'helper-1': {
        nativeThreadId: 'helper-1',
        nativeCustodyId: 'custody-helper-1',
        closedNativeCustodies: {
          'custody-helper-1': { custodyId: 'custody-helper-1', executionId: 'dormant-1', nativeThreadId: 'helper-1' },
        },
        nativeCodeModeCollections: {},
      },
    },
  } as unknown as ParticipantExecutionRecord
  assert.equal(previouslyClosed(closedRecord, true), true)
  assert.equal(previouslyClosed(closedRecord, false), false)
  assert.equal(previouslyClosed({ ...closedRecord, disposition: 'continue' } as unknown as ParticipantExecutionRecord, true), false)
  assert.throws(
    () => previouslyClosed({ ...closedRecord, closedNativeCustodies: {} } as unknown as ParticipantExecutionRecord, true),
    /stopped_recovery_terminal_original_not_closed/,
  )
})

test('verifyHeldBeforeScope and verifyHeldRestartScope accept a co-located a1-history reader alongside the live scientific process and fail closed on drift', () => {
  const f = fixture()
  const a1Reader = {
    uid: 999, start_ticks: 2100, ppid: 101, pid: 105,
    exe: f.participant.exe, cwd: f.binding.runtime_dir,
    workspace_root: f.execution.workspaceRoot,
    permission_profile_id: f.participant.permission_profile_id,
    canonical_fds: [] as JsonObject[],
    native_control_stdio: [0, 1, 2].map(fd => ({ fd, inode: 500 + fd, host_fd: 22 + fd, host_inode: 600 + fd, host_pid: 101 })),
  }
  ;(f.before.processes as JsonObject[]).push(a1Reader)
  f.after.original_identities_checked = f.before.processes.length
  const node = f.scope.before.hierarchy.nodes[0]!
  node.pids.push(a1Reader.pid)
  node.members.push({
    pid: a1Reader.pid, start_ticks: a1Reader.start_ticks, cgroup: f.before.unit.ControlGroup,
    uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16),
  })
  f.host.retained_readers.push({ owner: 'a1-history:one:thread-104', failure: null })

  const beforeProof = verifyHeldBeforeScope(f.before, f.scope.before, f.host, [f.execution], f.families, f.binding)
  assert.deepEqual(beforeProof.participant_files, [{ execution_id: 'one', pid: 104, start_ticks: 2000, files: [f.file] }])
  const restartProof = f.run(true)
  assert.equal(restartProof.basis, 'verified_service_cgroup_closure')
  assert.deepEqual(restartProof.participant_files, [{ execution_id: 'one', pid: 104, start_ticks: 2000, files: [f.file] }])

  // Negative: removing the retained_readers entry fails closed.
  f.host.retained_readers.pop()
  assert.throws(() => verifyHeldBeforeScope(f.before, f.scope.before, f.host, [f.execution], f.families, f.binding), /unbound_native_process/)
  assert.throws(() => f.run(true), /unbound_native_process/)
  f.host.retained_readers.push({ owner: 'a1-history:one:thread-104', failure: null })

  // Negative: open rollout FD on the a1-history reader fails closed.
  a1Reader.canonical_fds = [f.file]
  assert.throws(() => verifyHeldBeforeScope(f.before, f.scope.before, f.host, [f.execution], f.families, f.binding), /unbound_native_process/)
  assert.throws(() => f.run(true), /unbound_native_process/)
})
