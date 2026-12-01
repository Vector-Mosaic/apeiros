import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import test from 'node:test'
import type {JsonObject} from './mission-bridge.js'
import type {ParticipantExecutionRecord} from './participant-state.js'
import type {ParticipantOperationCustody} from './participant-results.js'
import {failedHelperFamily, verifyFailedHelperCall} from './participant-stopped-helper-failure.js'

const binding={mission_id:'mission.fixture',release_sha:'b'.repeat(40),workspace_root:'/mission',runtime_dir:'/runtime',
  original_pause:{operation_id:'pause'}}
const selector={execution_id:'execution',native_thread_id:'parent',custody_id:'session',native_pid:34,start_ticks:783,
  native_evidence:{path:'/evidence',sha256:'a'.repeat(64)}}
const incarnation='feedface-6d2e-c12c-da96-b31cf8dbd219'
const original={incarnation,affected_helper:'child',failed_call:'original-call'}
test('the archive collector binds a complete per-thread availability map and rejects missing or malformed members',async () => {
  const bytes=(value:unknown)=>Buffer.from(JSON.stringify(value))
  const ref=(data:Buffer)=>({path:'/original',sha256:createHash('sha256').update(data).digest('hex')})
  const origin=bytes({incarnation,mission_id:binding.mission_id,original_pause:'pause',root_execution:'execution',root_thread:'parent',invocation:'host'})
  const exit=bytes({root_execution_id:'execution',root_thread:'parent',original_invocation:'host'})
  const before={unit:{InvocationID:'host'}}
  const verify=(unavailable:unknown)=>{
    const members=bytes({incarnation,original_pause:'pause',source_release:binding.release_sha,members:[],unavailable})
    const selected={...selector,native_evidence:ref(members),failed_scheduler:{origin:ref(origin),process_exit:ref(exit),
      directions_before:ref(origin),directions_after:ref(exit)}}
    return failedHelperFamily({executionId:'foreign'} as ParticipantExecutionRecord,{},binding,selected,before,{},members,{},
      {origin:origin.toString('base64'),exit:exit.toString('base64')},{} as ParticipantOperationCustody,false)
  }
  // This unrelated execution must reach, and fail, the independent custody check.
  await assert.rejects(verify({}),/retained_owner_changed/)
  for (const unavailable of [{child:'original rollout unavailable'},[],null,undefined])
    await assert.rejects(verify(unavailable),/source_binding_changed/)
})
function event(sequence:number, source_method:string, phase:string, details:JsonObject, options:{parent?:boolean;caused?:boolean}={}):JsonObject {
  const identity={mission_id:binding.mission_id,epoch_id:selector.execution_id,root_thread_id:selector.native_thread_id,
    thread_id:options.parent?'parent':'child',parent_thread_id:options.parent?null:'parent',turn_id:options.parent?null:'turn',
    operation_id:options.parent?null:'original-call',item_id:source_method==='item/completed'?'original-call':null}
  return {incarnation,sequence,source_method,phase,identity,details,caused_by:options.caused?{incarnation,sequence:4}:null}
}
function events(){
  return [
    event(4,'item/tool/call','received',{stage:'native_receipt'}),
    event(5,'item/tool/call','received',{status:'requested',tool_name:'rh_mission_message'},{caused:true}),
    event(8,'item/tool/call','rejected',{code:'dynamic_tool_handler_failed',containment:true},{caused:true}),
    event(9,'core/boundary/lifecycle','processed',{stage:'containment',state:'started'},{caused:true,parent:true}),
    event(10,'core/dynamic_tool/response','processed',{status:'returned',success:false,tool_name:'rh_mission_message'},{caused:true}),
    event(11,'item/completed','received',{status:'failed',success:false,tool_name:'rh_mission_message'}),
  ]
}

test('archived helper failure joins the negative response and root fence to the same original request',()=>{
  const input=events()
  assert.deepEqual(verifyFailedHelperCall(input,original,binding,selector),{
    caller:'child',call:'original-call',turn:'turn',tool:'rh_mission_message',received_sequence:4,rejected_sequence:8})
  for (const changed of [
    input.slice(0,-1),
    input.map((row,i)=>i===2?{...row,caused_by:{incarnation,sequence:3}}:row),
    input.map((row,i)=>i===4?{...row,details:{...(row.details as JsonObject),success:true}}:row),
    input.map((row,i)=>i===5?{...row,identity:{...(row.identity as JsonObject),turn_id:'another-turn'}}:row),
    input.map((row,i)=>i===0?{...row,identity:{...(row.identity as JsonObject),root_thread_id:'another-root'}}:row),
    [...input,{...input[2]!,sequence:13}],
  ]) assert.throws(()=>verifyFailedHelperCall(changed,original,binding,selector),/stopped_recovery_failed_helper_/)
})
