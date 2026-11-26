import assert from 'node:assert/strict'
import test from 'node:test'
import { heldFamilyAtReboot, verifyRebootWitness } from './participant-stopped-reboot.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

const source={mission_id:'mission.test',release_sha:'a'.repeat(40),workspace_root:'/data/project'}
const shutdown={mission:source.mission_id,workspace:source.workspace_root,release:source.release_sha,original_stop:'stop',ordinary_participant_stop:'pending',recovery_sources:'ready',
  host_main_pid:5490,invocation:'a'.repeat(32),time_utc:'2026-11-26T12:15:30Z'}
const boot={schema:'workstation_control.rh_stopped_guest_reboot.v1',machine_id:'f'.repeat(32),old_boot_id:'b'.repeat(32),new_boot_id:'c'.repeat(32),hostname:'guest',
  unit:'vector-mosaic-rh-mission.service',service_active:'inactive',main_pid:0,cgroup_empty:true,later_unit_invocations:0,new_boot_started_at:'2026-11-26T12:25:01Z',
  observed_at:'2026-11-26T12:26:03Z',native_sources:[{execution_id:'e',thread_id:'t',cwd:'/goal/e'}],journal_main_exit:{_BOOT_ID:'b'.repeat(32),_MACHINE_ID:'f'.repeat(32),_PID:'1',UNIT:'vector-mosaic-rh-mission.service',
  INVOCATION_ID:'a'.repeat(32),MESSAGE_ID:'98e322203f7a4ed290d09fe03c09fe15',EXIT_CODE:'killed',EXIT_STATUS:'9',__REALTIME_TIMESTAMP:String(Date.parse('2026-11-26T12:15:50Z')*1000)}}
const observed='2026-11-26T12:10:01Z'
function fixture() {
  const cmd={itemId:'command',processId:'66',turnId:'turn',status:'completed',descendantStatus:'settled',exitCode:0}
  const native={threadId:'t',mode:'goal',goalStatus:'usageLimited',lifecycle:'suspended',executionId:'e',freshness:'fresh',observedAt:observed,pendingOwnerOperations:0,
    readErrors:[],uncertainInputs:[],commandCoverage:'connection_lifetime',commands:[cmd],internalHelpers:[],control:{executionId:'e',custodyId:'c',held:true,
    helperGeneration:0,helperMembers:[],helpersCoverage:'current_family_incarnation',admittedToolCalls:[],unresolvedCodeModeExecutions:[],
    activeInference:0,admittedTools:0,activeOwnerOperations:0,blockedTools:0,waitingInference:0,familyAdmittedTools:0,familyActiveInference:0,
    familyActiveOwnerOperations:0,familyWaitingInference:0,commandSequence:1}}
  const parked={execution_id:'e',state:'parked',pause_operation_id:'stop',participant:native,calculations:{status:'ready',calculations:[],unresolved_native_helpers:[],unregistered_pending_commands:[]},
    nativeOutputs:{status:'ready',execution_id:'e',pending:[]}}
  const execution={executionId:'e',workspaceRoot:'/goal/e',phase:'suspending',request:{mode:'goal'},nativeThreadId:'t',nativeCustodyId:'c',
    closedNativeCustodies:{},nativeHelpers:{},nativeCodeModeCollections:{},lastNativeState:structuredClone(native)} as unknown as ParticipantExecutionRecord
  return {parked,execution}
}
test('another kernel boot plus an original held command cut establishes a closed Session without claiming a successful stop',()=>{
  verifyRebootWitness(boot,shutdown,source,'stop',observed)
  const {parked,execution}=fixture()
  const result=heldFamilyAtReboot(execution,parked,'stop',shutdown,boot)
  assert.equal(result.closed.finalCommandSequence,1)
  assert.equal(result.closed.commands[0]?.itemId,'command')
  assert.equal(result.closed.closedAt,boot.new_boot_started_at)
  assert.throws(()=>verifyRebootWitness({...boot,new_boot_id:boot.old_boot_id},shutdown,source,'stop',observed))
  assert.throws(()=>verifyRebootWitness({...boot,later_unit_invocations:1},shutdown,source,'stop',observed))
  assert.throws(()=>verifyRebootWitness(boot,{...shutdown,invocation:'9'.repeat(32)},source,'stop',observed))
  assert.throws(()=>verifyRebootWitness(boot,shutdown,{...source,mission_id:'another'},'stop',observed))
})
test('recorded custody rejects missing final commands, unsettled work, changed parent custody and conflicting later native readback',()=>{
  for (const invalidate of [
    (f:ReturnType<typeof fixture>)=>{f.parked.participant.control.commandSequence++},
    (f:ReturnType<typeof fixture>)=>{f.parked.participant.commands[0]!.descendantStatus='unknown'},
    (f:ReturnType<typeof fixture>)=>{f.parked.participant.control.custodyId='wrong'},
    (f:ReturnType<typeof fixture>)=>{f.parked.nativeOutputs.status='pending'},
    (f:ReturnType<typeof fixture>)=>{f.parked.participant.control.activeInference=1},
    (f:ReturnType<typeof fixture>)=>{f.parked.participant.control.held=false},
  ]) {
    const f=fixture(); invalidate(f); assert.throws(()=>heldFamilyAtReboot(f.execution,f.parked,'stop',shutdown,boot))
  }
})
