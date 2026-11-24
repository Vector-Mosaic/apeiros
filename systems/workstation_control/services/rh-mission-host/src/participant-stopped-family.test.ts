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
