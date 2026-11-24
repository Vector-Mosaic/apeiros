import assert from 'node:assert/strict'
import { promises as fs } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import { participantRequestBindingMetadata, type ParticipantExecutionRecord } from './participant-state.js'
import { unstartedPeerFamily, verifyPeerNativeFiles } from './participant-stopped-family.js'

const observedAt = '2026-11-23T20:30:00.000Z', stoppedAt = '2026-11-23T20:31:00.000Z'
const command = { itemId: 'command', turnId: 'turn', processId: '197', status: 'completed', exitCode: 0, descendantStatus: 'settled' }
async function fixture(t: test.TestContext, role1: boolean) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'bsd-stopped-peer-'))
  t.after(() => fs.rm(dir,{recursive:true,force:true}))
  const membership = {threadId:'helper',parentThreadId:'root',custodyId:'helper-session',closed:!role1,
    ...(!role1 ? {retirementOperationId:'original-retire',finalCommandSequence:1} : {})}
  const group = {helperGeneration:3,helperMembers:[membership],helpersCoverage:'current_family_incarnation',
    familyAdmittedTools:0,familyActiveInference:0,familyWaitingInference:role1 ? 1 : 0,familyActiveOwnerOperations:0}
  const member = (root: boolean) => ({executionId:'execution',threadId:root ? 'root' : 'helper',mode:root && role1 ? 'goal' : 'turn',
    freshness:'fresh',readErrors:[],observedAt,lifecycle:root ? 'suspended' : role1 ? 'parking' : 'retired',
    goalStatus:root && role1 ? 'paused' : null,activeTurnId:root && role1 ? 'turn' : null,
    threadStatus:{type:root && role1 ? 'active' : 'idle'},latestTurn:{id:'turn',status:root && role1 ? 'inProgress' : 'completed'},
    pendingOwnerOperations:0,uncertainInputs:[],commandCoverage:'closed_custody',commands:[command],
    ...(!root ? {internalHelperParentThreadId:'root'} : {}),control:{executionId:'execution',custodyId:root ? 'root-session' : 'helper-session',held:true,
      ...(root || role1 ? group : {}),admittedTools:0,blockedTools:0,waitingInference:root && role1 ? 1 : 0,activeInference:0,activeOwnerOperations:0,
      admittedToolCalls:[],unresolvedCodeModeExecutions:[],commandSequence:1}})
  const native = {...member(true),internalHelpers:[member(false)]}
  const last = role1 ? {pause_operation_id:'pause',state:'parked',participant:native,
    calculations:{status:'ready',calculations:[],unregistered_pending_commands:[],unresolved_native_helpers:[]},nativeOutputs:{status:'ready',execution_id:'execution',pending:[]}} : native
  const request = {mode:role1 ? 'goal' : 'turn', developerInstructions:'Scientific instructions'}
  const prior = {custodyId:'helper-session',executionId:'execution',nativeThreadId:'helper',closedAt:observedAt,finalCommandSequence:1,commands:[command]}
  const execution = {executionId:'execution',participantId:'participant',nativeThreadId:'root',nativeCustodyId:'root-session',workspaceRoot:dir,
    role:role1 ? 'role1' : 'researcher',phase:role1 ? 'suspended' : 'completed',disposition:'continue',assignmentId:role1 ? null : 'assignment',
    lastNativeState:last,request,nativeCodeModeCollections:{},closedNativeCustodies:{},nativeHelpers:{helper:{nativeThreadId:'helper',parentThreadId:'root',
      nativeCustodyId:'helper-session',nativeCodeModeCollections:{},closedNativeCustodies:role1 ? {} : {'helper-session':prior}}}} as unknown as ParticipantExecutionRecord
  const row = {...execution,requestBindingMetadata:participantRequestBindingMetadata(execution.request),pending_native_output_collections:[]} as unknown as JsonObject
  const files = await Promise.all((role1 ? ['root','helper'] : ['root']).map(async (id, fd) => {
    const name=path.join(dir,'rollout-original-'+id+'.jsonl');await fs.writeFile(name,'retained original');const stat=await fs.stat(name)
    return {path:name,fd,device:stat.dev,inode:stat.ino,bytes:stat.size}
  }))
  const before = {observed_at:observedAt,unit:{MainPID:'17'},processes:[{pid:19,ppid:17,start_ticks:190,workspace_root:dir,canonical_fds:files}]}
  const after = {observed_at:stoppedAt,processes:[]}
  return {execution,row,native,files,before,after,run:() => unstartedPeerFamily(execution,row,before,after,'pause')}
}

test('stopped completed peer preserves prior helper retirement and its original command, without a helper FD', async t => {
  const f = await fixture(t,false), result = f.run()
  assert.deepEqual(result.closed.commands,[command]);assert.deepEqual(result.helpers,[])
  await verifyPeerNativeFiles(result.proof)
  f.native.control.commandSequence = 2
  assert.throws(f.run,/command_coverage/)
})

test('parked goal preserves a waiting turn and all open helper originals; unresolved, foreign and replaced custody fail', async t => {
  const f=await fixture(t,true), result=f.run()
  assert.equal(result.helpers[0]?.nativeThreadId,'helper'); assert.equal(f.native.latestTurn.status,'inProgress')
  const proc=f.before.processes[0]!, helperFd=proc.canonical_fds.pop()!
  assert.throws(f.run,/process_binding|canonical_fd/);proc.canonical_fds.push(helperFd)
  const child=f.native.internalHelpers[0]!; child.control.activeInference=1
  assert.throws(f.run,/work_unresolved/);child.control.activeInference=0
  await fs.rename(helperFd.path,helperFd.path+'.previous');await fs.writeFile(helperFd.path,'retained original')
  await assert.rejects(verifyPeerNativeFiles(result.proof),/canonical_original_changed/)
})

test('parked current investigation and bounded review maintain the original held family during retired preflight recovery', async t => {
  const f = await fixture(t,true)
  f.execution.role='executive'; f.row.role='executive'
  const recover = () => unstartedPeerFamily(f.execution,f.row,f.before,f.after,'pause',true)
  assert.equal(recover().helpers.length,1)
  assert.throws(f.run,/completed_assignment_unestablished/)
  f.execution.role='candidate_a1_reviewer'; f.row.role=f.execution.role
  f.execution.assignmentId='independent-review'; f.row.assignmentId=f.execution.assignmentId
  Object.assign(f.execution.request,{mode:'turn'})
  Object.assign(f.native,{mode:'turn',goalStatus:null})
  f.row.requestBindingMetadata=participantRequestBindingMetadata(f.execution.request)
  assert.equal(recover().proof.basis,'parked_original_turn')
  f.native.control.activeOwnerOperations=1
  assert.throws(recover,/member_work_unresolved/)
})


test('failed-scheduler stop preserves genuinely completed Goals during parking and exact finished flat turns', async t => {
  const goal = await fixture(t,true)
  goal.execution.phase='suspending'; goal.row.phase='suspending'
  Object.assign(goal.native,{goalStatus:'complete',activeTurnId:null,threadStatus:{type:'idle'},latestTurn:{id:'turn',status:'completed'}})
  goal.native.control.waitingInference=0; goal.native.control.familyWaitingInference=0
  goal.native.internalHelpers[0]!.control.familyWaitingInference=0
  const recover = () => unstartedPeerFamily(goal.execution,goal.row,goal.before,goal.after,'pause',true,true)
  assert.equal(recover().helpers[0]?.nativeThreadId,'helper')
  assert.throws(goal.run,/original_pause_incomplete/)
  goal.native.latestTurn.status='inProgress'
  assert.throws(recover,/original_pause_incomplete/)
  const turn=await fixture(t,false)
  turn.execution.phase='suspending'; turn.row.phase='suspending'
  const recoverTurn = () => unstartedPeerFamily(turn.execution,turn.row,turn.before,turn.after,'pause',true,true)
  assert.equal(recoverTurn().proof.basis,'completed_scientific_turn')
  assert.throws(turn.run,/completed_assignment/)
  turn.native.control.held=false
  assert.throws(recoverTurn,/work_unresolved/)
})


test('terminal original review may retain held completed helpers before their open Sessions close', async t => {
  const f=await fixture(t,true)
  f.execution.phase='suspending'; f.row.phase='completed'; f.execution.role='admission_reviewer'; f.row.role=f.execution.role
  f.execution.assignmentId='review'; f.row.assignmentId=f.execution.assignmentId
  Object.assign(f.execution.request,{mode:'turn'}); f.row.requestBindingMetadata=participantRequestBindingMetadata(f.execution.request)
  Object.assign(f.native,{mode:'turn',goalStatus:null,activeTurnId:null,threadStatus:{type:'idle'},latestTurn:{id:'turn',status:'completed'}})
  f.native.control.waitingInference=0; f.native.control.familyWaitingInference=0
  const helper=f.native.internalHelpers[0]!; helper.control.familyWaitingInference=0
  f.execution.lastNativeState=f.native; f.row.lastNativeState=f.native
  const recover=()=>unstartedPeerFamily(f.execution,f.row,f.before,f.after,'pause',true,true)
  assert.equal(recover().helpers[0]?.nativeThreadId,'helper')
  helper.latestTurn.status='inProgress'; assert.throws(recover,/open_helper_not_held/)
})
