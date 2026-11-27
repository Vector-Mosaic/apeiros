import assert from 'node:assert/strict'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { heldRestartFamily } from './participant-stopped-held.js'

const readAt = '2026-11-27T00:32:00Z', stoppedAt = '2026-11-27T00:35:00Z'
const command = { itemId:'prior-item', turnId:'prior-turn', processId:'123', status:'completed', exitCode:0, descendantStatus:'settled' }
function fixture() {
  const member = {threadId:'helper',parentThreadId:'root',custodyId:'retired',closed:true,retirementOperationId:'retirement',finalCommandSequence:0}
  const state = (root: boolean) => ({
    threadId:root ? 'root' : 'helper', executionId:'execution', mode:root ? 'goal' : 'turn', activeTurnId:null,
    observedAt:readAt,freshness:'fresh',lifecycle:root ? 'suspended' : 'retired',threadStatus:root ? {type:'idle'} : 'idle',
    goalStatus:root ? 'usageLimited' : null, latestTurn:{id:'original-turn',status:root ? 'failed' : 'completed'},
    commandCoverage:root ? 'connection_lifetime' : 'closed_custody', readErrors:[],uncertainInputs:[],pendingOwnerOperations:0,
    commands:[structuredClone(command)], ...(root ? {} : {internalHelperParentThreadId:'root'}),
    control:{executionId:'execution',custodyId:root ? 'live' : 'retired',held:true,commandSequence:0,admittedTools:0,admittedToolCalls:[],
      unresolvedCodeModeExecutions:[],blockedTools:0,waitingInference:0,activeOwnerOperations:0,activeInference:0,
      ...(root ? {helpersCoverage:'current_family_incarnation',helperGeneration:2,helperMembers:[member],
        familyAdmittedTools:0,familyActiveInference:0,familyWaitingInference:0,familyActiveOwnerOperations:0} : {})} })
  const helper=state(false), native={...state(true),internalHelpers:[helper]}
  const closed=(thread:string,id:string) => ({nativeThreadId:thread,custodyId:id,executionId:'execution',
    closedAt:'2026-11-25T11:00:00Z',finalCommandSequence:1,commands:[structuredClone(command)]})
  const retired={...closed('helper','retired'),finalCommandSequence:0,commands:[]}
  const lost={...closed('root','lost'),finalCommandSequence:null,commands:[],lostSession:{basis:'physical_process_exit',evidenceSha256:'a'.repeat(64)}}
  const execution={executionId:'execution',nativeThreadId:'root',nativeCustodyId:'live',workspaceRoot:'/workspace',request:{mode:'goal'},
    phase:'suspending',nativeCodeModeCollections:{},closedNativeCustodies:{old:closed('root','old'),lost},
    nativeHelpers:{helper:{nativeThreadId:'helper',parentThreadId:'root',nativeCustodyId:'retired',nativeCodeModeCollections:{},
      closedNativeCustodies:{'older-helper':closed('helper','older-helper'),retired}}},
    lastNativeState:{participant:native,state:'parked'}} as unknown as ParticipantExecutionRecord
  const proc={workspace_root:'/workspace',start_unix_ms:Date.parse('2026-11-27T00:25:00Z'),
    canonical_fds:[{path:'/history/rollout-older-root.jsonl',device:3,inode:55,bytes:25,fd:3}]}
  const before={observed_at:'2026-11-27T00:34:00Z',processes:[proc]}
  const after: JsonObject={observed_at:stoppedAt,processes:[]}
  const physical={basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'b'.repeat(64)}
  return {execution,native,helper,member,proc,after,run:()=>heldRestartFamily(execution,before,after,physical)}
}

test('a held restart closes only the current zero-command root and preserves old lost and retired Sessions',()=>{
  const f=fixture(), old=structuredClone(f.execution.closedNativeCustodies)
  const result=f.run()
  assert.deepEqual(result.closed,{executionId:'execution',custodyId:'live',nativeThreadId:'root',finalCommandSequence:0,closedAt:stoppedAt,commands:[]})
  assert.deepEqual(result.helpers,[])
  assert.deepEqual(result.proof.open_native_threads,['root'])
  assert.deepEqual(f.execution.closedNativeCustodies,old)
  delete f.execution.nativeHelpers!.helper!.closedNativeCustodies.retired
  assert.equal(f.run().helpers[0]?.custodyId,'retired')
})

test('held-restart closure refuses stale, foreign, active, partial and unaccounted native families',()=>{
  for(const [edit,reason] of [
    [(f)=>{f.proc.start_unix_ms=Date.parse(readAt)+1},/root_binding/],
    [(f)=>{f.native.control.custodyId='previous'},/member_work/],
    [(f)=>{f.native.commandCoverage='recovered_partial'},/current_family_work/],
    [(f)=>{f.native.control.held=false},/member_work/],
    [(f)=>{f.native.control.commandSequence=1},/current_family_work/],
    [(f)=>{f.native.commands[0]!.exitCode=1},/original_command_changed/],
    [(f)=>{f.native.commands.push({...command,itemId:'new',processId:null,status:'declined'} as unknown as typeof command)},/unattributed_current/],
    [(f)=>{f.helper.control.activeInference=1},/member_work/],
    [(f)=>{f.native.internalHelpers.length=0},/helper_inventory/],
    [(f)=>{f.member.closed=false},/helper_not_retired/],
    [(f)=>{f.member.finalCommandSequence=1},/retired_helper_cut/],
    [(f)=>{f.proc.canonical_fds.length=0},/native_process_unbound/],
    [(f)=>{f.after.processes=[{pid:192}]},/physical_closure/],
  ] as Array<[(f:ReturnType<typeof fixture>)=>void,RegExp]>) {
    const f=fixture();edit(f);assert.throws(f.run,reason)
  }
})
