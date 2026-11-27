import assert from 'node:assert/strict'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { lostSessionFamily } from './participant-stopped-lost-session.js'

function fixture() {
  const when = '2026-11-26T23:56:00.000Z', closedAt = '2026-11-26T23:58:00.000Z'
  const physical = {basis:'original_service_crash_and_maintenance_scope_closed',
    evidence_sha256:'a'.repeat(64), original_invocation:'original', maintenance_invocation:'maintenance', observed_at:closedAt}
  const members = ['open','closed','rediscovered'].map(threadId=>({threadId,parentThreadId:'root',custodyId:'maintenance-'+threadId,closed:false}))
  const state = (threadId:string) => {
    const root = threadId==='root'
    return {threadId,executionId:'e',mode:root?'goal':'turn',freshness:'fresh',lifecycle:'parking',observedAt:when,
      threadStatus:{type:'idle'},latestTurn:{id:'turn',status:'interrupted'},activeTurnId:null,pendingOwnerOperations:0,
      uncertainInputs:[],readErrors:[],commands:[],commandCoverage:root?'recovered_partial':'connection_lifetime',
      goalStatus:root?'usageLimited':null,...(!root?{internalHelperParentThreadId:'root'}:{}),control:{
        executionId:'e',custodyId:'maintenance-'+threadId,helpersCoverage:'current_family_incarnation',
        helperMembers:members,helperGeneration:3,held:true,admittedToolCalls:[],unresolvedCodeModeExecutions:[],
        admittedTools:0,activeInference:0,activeOwnerOperations:0,waitingInference:0,blockedTools:0,familyAdmittedTools:0,
        familyActiveInference:0,familyActiveOwnerOperations:0,familyWaitingInference:0,commandSequence:0}}
  }
  const helpers = members.map(m=>state(m.threadId)), native = {...state('root'),internalHelpers:helpers}
  const calculations = {status:'pending',command_coverage:'recovered_partial',observed_at:when,
    unregistered_pending_commands:[] as JsonObject[],unresolved_native_helpers:['open'],calculations:[] as JsonObject[]}
  const nativeOutputs = {status:'pending',execution_id:'e',receipts:[],pending:[{reason:'native_execution_read_not_current'},
    {reason:'native_execution_read_not_current',native_thread_id:'open'}]}
  const prior = {custodyId:'old-closed',executionId:'e',nativeThreadId:'closed',commands:[],closedAt:when,finalCommandSequence:0}
  const execution = {executionId:'e',participantId:'pi',workspaceRoot:'/w',nativeThreadId:'root',nativeCustodyId:'old-root',closedNativeCustodies:{},phase:'suspending',
    nativeCodeModeCollections:{},request:{mode:'goal'},lastNativeState:{state:'retained_execution',
      pause_operation_id:'quota',participant:native,calculations,nativeOutputs},
    nativeHelpers:Object.fromEntries(['open','closed'].map(id=>[id,{nativeThreadId:id,nativeCustodyId:'old-'+id,parentThreadId:'root',
      closedNativeCustodies:id==='closed'?{'old-closed':prior}:{},nativeCodeModeCollections:{}}])),
    failure:{execution_id:'e',site:'recover_native_participant',outcome:'unresolved',error_class:'Error',phase:'suspending',
      source_locations:['codex-thread-core/boundary','participant-host','participant-host'].map((module,i)=>({module,line:i+1,column:1}))}
  } as unknown as ParticipantExecutionRecord
  const checks:JsonObject[] = []
  const run=()=>lostSessionFamily(execution,physical,['quota'],checks)
  return {execution,physical,native,helpers,calculations,nativeOutputs,prior,run,checks}
}

test('source custody dies with unknown sequence; fresh maintenance zeros never become historic evidence',()=>{
  const f=fixture(), original=structuredClone(f.execution), recovered=f.run()
  assert.equal(recovered.closed.finalCommandSequence,null)
  assert.deepEqual(recovered.closed.lostSession,{basis:'physical_process_exit',evidenceSha256:f.physical.evidence_sha256})
  assert.deepEqual(recovered.helpers.map(h=>[h.nativeThreadId,h.custodyId,h.finalCommandSequence]),[['open','old-open',null]])
  assert.deepEqual(recovered.proof.maintenance_only_threads,['rediscovered'])
  assert.deepEqual(recovered.proof.previously_closed_helpers,['closed'])
  assert.deepEqual(f.execution,original)
  assert.deepEqual(f.run(),recovered)
})

test('refuses false parent/closure and any unresolved input, illegitimate process or new scientific action',()=>{
  const deny=(change:(f:ReturnType<typeof fixture>)=>void,pattern:RegExp)=>{
    const f=fixture();change(f);assert.throws(f.run,pattern)
  }
  deny(f=>{f.physical.maintenance_invocation=f.physical.original_invocation},/physical_scope/)
  deny(f=>{f.native.control.custodyId='old-root'},/maintenance_session/)
  deny(f=>{f.native.control.custodyId='old-closed'},/maintenance_session/)
  deny(f=>{f.native.control.commandSequence=1},/maintenance_session/)
  deny(f=>{f.native.control.familyActiveInference=1},/maintenance_session/)
  deny(f=>{f.helpers[2]!.internalHelperParentThreadId='someone-else'},/maintenance_helper/)
  deny(f=>{f.helpers[0]!.control.custodyId=f.native.control.custodyId},/maintenance_session/)
  deny(f=>{f.helpers.shift()},/family_membership/)
  deny(f=>{f.nativeOutputs.pending.pop()},/output_census/)
  deny(f=>{f.calculations.unresolved_native_helpers=[]},/old_calculation_census/)
  deny(f=>{f.calculations.unregistered_pending_commands.push({itemId:'old-work'})},/old_calculation_census/)
  deny(f=>{f.execution.failure!.site='unexpected'},/original_binding/)
  deny(f=>{f.execution.nativeCodeModeCollections={x:{collected:false} as never}},/original_binding/)
  const f=fixture()
  assert.throws(()=>lostSessionFamily(f.execution,f.physical,['other'],[]),/original_binding/)
})

test('preserves an unbound calculation as originally pending while documenting either independent result or interrupted material',()=>{
  const f=fixture()
  const report={calculation_id:'f4',state:'pending',disposition:'unresolved',reason:'original_command_coverage_incomplete',
    nativeOutcome:null,target:null,settlement:null,receipt:null,files:[]}
  f.calculations.calculations.push(report)
  assert.throws(f.run,/calculation_unaccounted/)
  const check:JsonObject={execution_id:'e',participant_id:'pi',workspace_root:'/w',native_thread_id:'root',
    launch_scope:{custodyId:'old-root',afterCommandSequence:4},registration:{sha256:'1'.repeat(64)},
    original_native_target:null,original_native_observation:null,original_managed_terminal:null,progress:{sha256:'2'.repeat(64)},calculation_id:'f4',outcome:'interrupted_with_partial_files',
    registration_sha256:'1'.repeat(64),progress_sha256:'2'.repeat(64),completed_units:14981,total_units:64214,
    files:[{sha256:'3'.repeat(64),bytes:1000}]}
  f.checks.push(check)
  assert.deepEqual(f.run().proof.calculation_checks,[check])
  assert.equal(report.state,'pending')
  check.receipt_sha256='4'.repeat(64)
  assert.throws(f.run,/partial_evidence/)
  check.outcome='completed_by_receipt';check.receipt={sha256:'4'.repeat(64)};check.receipt_exit_code=0;check.completed_units=64214
  assert.deepEqual(f.run().proof.calculation_checks,[check])
  f.checks.push({...check,calculation_id:'other'})
  assert.throws(f.run,/extra_calculation_check/)
})
