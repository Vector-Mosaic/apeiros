import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { NATIVE_NUL_STARTUP_REFUSAL_PRODUCERS } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject } from './mission-bridge.js'
import { ParticipantControl, readStoppedParticipantControl } from './participant-control.js'
import { repeatedHeldPause } from './participant-stopped-recovery.js'
import { participantRequestBindingMetadata, type ParticipantExecutionRecord } from './participant-state.js'
import { containedHelperCommandFamily, failedCommandFamily, heldMemberClosure, inspectMaintenanceFamily, maintenanceRefusalOriginals, readContainedHelperCommandOriginal, readFailedCommandOriginal, stoppedOutputFamily, stoppedPendingOutputFamily, stoppedStartupFamily, unstartedPeerFamily, verifyPeerNativeFiles } from './participant-stopped-family.js'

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

test('an original held assignment with no submitted turn preserves its exact initial input through physical closure',async t=>{
  const f=await fixture(t,true), input={deliveryId:'initial-execution',text:'Exact initial scientific assignment'}
  const digest=createHash('sha256').update(JSON.stringify([input.deliveryId,input.text])).digest('hex')
  Object.assign(f.execution,{role:'helper',assignmentId:'assignment',failure:null,nativeHelpers:{}})
  Object.assign(f.execution.request,{mode:'turn',initialInput:input})
  Object.assign(f.row,{role:'helper',assignmentId:'assignment',native_helpers:[],requestBindingMetadata:participantRequestBindingMetadata(f.execution.request)})
  Object.assign(f.native,{mode:'turn',goalStatus:null,activeTurnId:null,latestTurn:null,threadStatus:{type:'idle'},
    commands:[],internalHelpers:[],commandCoverage:'connection_lifetime'})
  Object.assign(f.native.control,{helperMembers:[],helperGeneration:1,familyWaitingInference:0,waitingInference:0,blockedTools:0,commandSequence:0})
  f.files.pop()
  const last=f.execution.lastNativeState!
  Object.assign(last.calculations as JsonObject,{command_coverage:'connection_lifetime'})
  Object.assign(last.nativeOutputs as JsonObject,{receipts:[]})
  const before=(original?:string)=>inspectMaintenanceFamily(f.execution,f.row,f.before,'pause','pause',[],[],undefined,undefined,original)
  const physical={basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'e'.repeat(64)}
  const after=()=>stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',physical,'pause',[],[],undefined,[],digest)
  assert.throws(()=>before(),/original_pause_incomplete/)
  assert.throws(()=>before('0'.repeat(64)),/unsubmitted_turn_binding_changed/)
  assert.equal(before(digest).root.unsubmittedInitialTurnSha256,digest)
  assert.equal('closedAt' in before(digest).root,false)
  assert.equal(after().closed.unsubmittedInitialTurnSha256,digest)
  assert.equal(after().closed.closedAt,stoppedAt)
  assert.equal(after().proof.basis,'parked_before_original_turn_submission')
  assert.equal(f.execution.disposition,'continue')
  assert.deepEqual(f.execution.request.initialInput,input)
  Object.assign(f.native,{activeTurnId:'uncertain-turn'})
  assert.throws(after,/unsubmitted_turn_binding_changed/)
  Object.assign(f.native,{activeTurnId:null,latestTurn:{id:'first',status:'interrupted'}})
  assert.throws(after,/unsubmitted_turn_binding_changed/)
  Object.assign(f.native,{latestTurn:null,unsubmittedInitialTurnSha256:'b'.repeat(64)})
  assert.throws(after,/unsubmitted_turn_binding_changed/)
  Object.assign(f.native,{unsubmittedInitialTurnSha256:digest})
  assert.equal(before().root.unsubmittedInitialTurnSha256,digest)
  const direct=()=>stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',physical,'pause',[])
  assert.equal(direct().closed.unsubmittedInitialTurnSha256,digest)
  const reported=structuredClone(f.row.lastNativeState) as JsonObject
  f.row.lastNativeState=reported
  delete (reported.participant as JsonObject).unsubmittedInitialTurnSha256
  assert.throws(direct,/original_binding_changed/)
  Object.assign(reported.participant as JsonObject,{unsubmittedInitialTurnSha256:digest})
  Object.assign(f.execution.request,{initialInput:{...input,text:'Changed assignment'}})
  f.row.requestBindingMetadata=participantRequestBindingMetadata(f.execution.request)
  assert.throws(direct,/unsubmitted_turn_binding_changed/)
})

test('a fresh census of a parked family retains its suspended helper waiting on native admission', async t => {
  const f = await fixture(t,true), helper = f.native.internalHelpers[0]!
  f.row.native_helpers = [{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:[]}]
  Object.assign((f.execution.lastNativeState as JsonObject).calculations as JsonObject,{command_coverage:f.native.commandCoverage})
  Object.assign(helper,{lifecycle:'suspended',activeTurnId:'original-turn',threadStatus:{type:'active'},latestTurn:{id:'original-turn',status:'inProgress'}})
  Object.assign(helper.control,{waitingInference:1,blockedTools:1,helperRetirementEligible:false})
  helper.control.familyWaitingInference = f.native.control.familyWaitingInference = 2
  const physical = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'a'.repeat(64)}
  const recover = () => stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',physical,'pause',[])
  assert.deepEqual(recover().helpers[0]?.commands,[command])
  assert.equal(helper.activeTurnId,'original-turn')
  helper.control.activeInference = 1
  assert.throws(recover,/member_work_unresolved/)
  helper.control.activeInference = 0
  helper.control.helperGeneration = 4
  assert.throws(recover,/open_helper_not_held/)
  helper.control.helperGeneration = 3
  helper.lifecycle = 'active'
  assert.throws(recover,/open_helper_not_held/)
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

test('verified service closure preserves a completed Goal and its finished, still-open helper Session', async t => {
  const f = await fixture(t,true)
  const child = f.native.internalHelpers[0]!
  f.row.phase = f.execution.phase = 'completed'
  f.row.role = f.execution.role = 'researcher'
  f.row.assignmentId = f.execution.assignmentId = 'research-assignment'
  Object.assign(f.native,{goalStatus:'complete',activeTurnId:null,threadStatus:{type:'idle'},latestTurn:{id:'turn',status:'completed'}})
  f.native.control.waitingInference = 0
  f.native.control.familyWaitingInference = child.control.familyWaitingInference = 0
  Object.assign(child.control,{helperRetirementEligible:true})
  const failedCommand = {...command,status:'failed',exitCode:17}
  child.commands = [failedCommand]
  f.row.lastNativeState = f.execution.lastNativeState = f.native
  f.row.native_helpers = [{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:[]}]
  const receipt = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'1'.repeat(64)}
  const recover = () => stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',receipt,'shutdown',[])
  assert.equal(recover().proof.basis,'completed_original_goal')
  // parkExecution changes phase before it can update lastNativeState.
  f.execution.phase = 'suspending'
  f.execution.lastNativeState = structuredClone(f.native)
  const result = recover()
  assert.equal(result.proof.basis,'completed_original_goal')
  assert.deepEqual(result.proof.open_native_threads,['helper','root'])
  assert.deepEqual(result.helpers,[{executionId:'execution',nativeThreadId:'helper',custodyId:'helper-session',
    commands:[failedCommand],finalCommandSequence:1,closedAt:stoppedAt}])
  await verifyPeerNativeFiles(result.proof)
  assert.throws(()=>unstartedPeerFamily(f.execution,f.row,f.before,f.after,'pause',true),/completed_assignment_unestablished/)
  f.execution.lastNativeState.observedAt = '2026-11-23T20:30:01.000Z'
  assert.throws(recover,/open_helper_not_held/)
  f.execution.lastNativeState = f.native
  child.latestTurn.status = 'inProgress'
  assert.throws(recover,/open_helper_not_held/)
  child.latestTurn.status = 'completed'
  Object.assign(child.control,{helperRetirementEligible:false})
  assert.throws(recover,/open_helper_not_held/)
  Object.assign(child.control,{helperRetirementEligible:true})
  child.control.activeOwnerOperations = 1
  assert.throws(recover,/member_work_unresolved/)
  child.control.activeOwnerOperations = 0
  failedCommand.descendantStatus = 'unestablished'
  assert.throws(recover,/command_unsettled/)
  failedCommand.descendantStatus = 'settled'
  f.row.phase = 'suspending'
  assert.throws(recover,/open_helper_not_held/)
  f.row.phase = 'completed'
  receipt.basis = 'unverified'
  assert.throws(recover,/physical_scope_missing/)
})

async function maintenanceRefusalFixture(t: test.TestContext, mode: 'goal' | 'turn' = 'goal') {
  const f = await fixture(t,true)
  f.execution.role = 'researcher'; f.row.role = f.execution.role
  f.execution.assignmentId = 'investigation'; f.row.assignmentId = f.execution.assignmentId
  f.execution.phase = 'suspending'; f.row.phase = f.execution.phase
  Object.assign(f.execution.request,{mode})
  f.row.requestBindingMetadata = participantRequestBindingMetadata(f.execution.request)
  Object.assign(f.native,{mode,lifecycle:'parking',goalStatus:mode === 'goal' ? 'paused' : null})
  f.row.native_helpers = [{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:[]}]
  const helper = f.native.internalHelpers[0]!
  const refusal = {itemId:'no-start',turnId:'helper-turn',processId:null,status:'failed',exitCode:-1,descendantStatus:'unestablished'}
  const prior = {itemId:'earlier-command',turnId:'prior-turn',processId:'81',status:'completed',exitCode:0,descendantStatus:'settled'} as const
  const previous = {executionId:'execution',nativeThreadId:'helper',custodyId:'prior-session',
    closedAt:new Date(Date.parse(observedAt)-60000).toISOString(),finalCommandSequence:1,commands:[prior]}
  f.execution.nativeHelpers!.helper!.closedNativeCustodies[previous.custodyId] = previous
  Object.assign(helper,{commands:[prior,command,refusal]})
  const last = f.execution.lastNativeState as JsonObject
  last.state = 'retained_execution'
  Object.assign(last.calculations as JsonObject,{status:'pending',command_coverage:f.native.commandCoverage,
    unregistered_pending_commands:[{nativeThreadId:'helper',...refusal}]})

  const runtime = {version:'0.169.0',sha256:'8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b',approval_policy:'never',environment:'local'}
  const completedMs = Date.parse(observedAt) - 1000
  const owner = Object.assign(f.before.processes[0]!,{native_runtime:runtime,start_unix_ms:completedMs-1000})
  const item = {type:'CommandExecution',id:refusal.itemId,cwd:f.execution.workspaceRoot,command:['/bin/sh','-c','true'],
    source:'unified_exec_startup',status:'failed',exit_code:-1,duration:{secs:0,nanos:0},
    aggregated_output:'Failed to create unified exec process: Argument list too long (os error 7)'}
  const event = {type:'event_msg',timestamp:new Date(completedMs).toISOString(),payload:{type:'item_completed',
    thread_id:'helper',turn_id:refusal.turnId,started_at_ms:completedMs,completed_at_ms:completedMs,item}}
  const fd = f.files[1]!, prefix = '{"type":"session_meta"}\n'
  async function writeRecord(record: JsonObject) {
    const line = JSON.stringify(record)+'\n'
    await fs.writeFile(fd.path,prefix+line)
    fd.bytes = Buffer.byteLength(prefix+line)
    return {execution_id:'execution',native_thread_id:'helper',custody_id:'helper-session',turn_id:refusal.turnId,item_id:refusal.itemId,
      canonical_item:{path:fd.path,start_byte:Buffer.byteLength(prefix),end_byte:fd.bytes,sha256:createHash('sha256').update(line).digest('hex')}}
  }
  const target = await writeRecord(event)
  return {f,refusal,prior,previous,helper,owner,fd,event,writeRecord,target}
}

test('maintenance inspection preserves a helper startup refusal in its original family until physical closure', async t => {
  for (const mode of ['goal','turn'] as const) {
    const {f,refusal,previous,target} = await maintenanceRefusalFixture(t,mode)
    const originals = await maintenanceRefusalOriginals([target],f.execution,f.before)
    assert.deepEqual(await maintenanceRefusalOriginals([target],f.execution,f.before,originals),originals)
    const held = inspectMaintenanceFamily(f.execution,f.row,f.before,'pause','pause',[],[target])
    assert.equal(held.proof.basis,'held_native_startup_refusals')
    assert.deepEqual(held.root.commands,[command])
    const expectedHelper = {executionId:'execution',nativeThreadId:'helper',custodyId:'helper-session',
      commands:[command,{...refusal,descendantStatus:'settled'}],finalCommandSequence:1}
    assert.deepEqual(held.helpers,[expectedHelper])
    assert.equal(Object.hasOwn(held.root,'closedAt'),false)
    const physical = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'b'.repeat(64)}
    const close = () => stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',physical,'pause',[],[],undefined,[target])
    const result = close()
    assert.deepEqual(result.closed,{...held.root,closedAt:stoppedAt})
    assert.deepEqual(result.helpers,[{...expectedHelper,closedAt:stoppedAt}])
    assert.equal(refusal.descendantStatus,'unestablished')
    assert.deepEqual(f.execution.nativeHelpers!.helper!.closedNativeCustodies,{'prior-session':previous})
    physical.basis = 'operator_heartbeat'
    assert.throws(close,/physical_scope_missing/)
  }
})

test('an identical later held observation needs its genuine live read bound and cannot create physical closure', async t => {
  const {f,target} = await maintenanceRefusalFixture(t)
  const persisted=structuredClone(f.execution.lastNativeState as JsonObject)
  const later=new Date(Date.parse(f.before.observed_at)+1500).toISOString()
  const participant=persisted.participant as JsonObject
  participant.observedAt=later
  f.execution.lastNativeState=persisted
  const inspect=(observed?:string)=>inspectMaintenanceFamily(f.execution,f.row,f.before,'pause','pause',[],[target],undefined,observed)
  assert.throws(()=>inspect(),/observation_time_invalid/)
  assert.throws(()=>inspect(f.before.observed_at),/observation_time_invalid/)
  assert.equal(Object.hasOwn(inspect(later).root,'closedAt'),false)
  participant.pendingOwnerOperations=1
  assert.throws(()=>inspect(later),/original_binding_changed/)
})

test('maintenance startup refusal needs the native completion on the original inode, producer, helper and custody', async t => {
  const {f,owner,fd,event,writeRecord,target} = await maintenanceRefusalFixture(t)
  const read = (selector = target) => maintenanceRefusalOriginals([selector],f.execution,f.before)
  const originals = await read()
  await assert.rejects(read({...target,custody_id:'foreign-session'}),/binding_changed/)
  await assert.rejects(read({...target,native_thread_id:'other-helper'}),/binding_changed/)
  await assert.rejects(maintenanceRefusalOriginals([target],f.execution,f.before,[{canonical_line:'{}\n'}]),/digest_changed/)
  owner.native_runtime.sha256 = 'a'.repeat(64)
  await assert.rejects(read(),/not_original_startup_refusal/)
  owner.native_runtime.sha256 = '8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b'
  owner.start_unix_ms = event.payload.completed_at_ms+1
  await assert.rejects(read(),/not_original_startup_refusal/)
  owner.start_unix_ms = event.payload.completed_at_ms-1
  for (const payload of [{...event.payload,type:'heartbeat'}, {...event.payload,thread_id:'root'},
    {...event.payload,started_at_ms:event.payload.completed_at_ms-1}, {...event.payload,item:{...event.payload.item,process_id:'197'}}]) {
    await assert.rejects(read(await writeRecord({...event,payload})),/not_original_startup_refusal/)
  }
  await writeRecord(event)
  await fs.rename(fd.path,fd.path+'.original')
  await fs.copyFile(fd.path+'.original',fd.path)
  await assert.rejects(read(),/original_changed/)
  assert.deepEqual(await maintenanceRefusalOriginals([target],f.execution,f.before,originals),originals)
  const held = inspectMaintenanceFamily(f.execution,f.row,f.before,'pause','pause',[],[target])
  await assert.rejects(verifyPeerNativeFiles(held.proof),/canonical_original_changed/)
})

test('maintenance startup refusal binds a NUL in the original helper argv to its exact producer and closed family', async t => {
  const {f,owner,refusal,helper,event,writeRecord} = await maintenanceRefusalFixture(t)
  const runtime = owner.native_runtime
  const legacy = {...runtime}
  const producer = {version:'0.177.2',sha256:'4e02bcce34b6f6bd421fcbc1cda5e25b94a2fbfbfc9187a94f70999c8bf2c847'}
  Object.assign(runtime,producer)
  const item = {...event.payload.item,command:['/bin/sh','-c','echo before\0after'],
    aggregated_output:'Failed to create unified exec process: nul byte found in provided data'}
  const payload = {...event.payload,item}
  const record = {...event,payload}
  const target = await writeRecord(record)
  const read = (selector = target) => maintenanceRefusalOriginals([selector],f.execution,f.before)
  const originals = await read()
  assert.deepEqual(originals,[{canonical_line:JSON.stringify(record)+'\n'}])
  const held = inspectMaintenanceFamily(f.execution,f.row,f.before,'pause','pause',[],[target])
  assert.equal(held.proof.basis,'held_native_startup_refusals')
  const physical = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'b'.repeat(64)}
  const close = () => stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',physical,'pause',[],[],undefined,[target])
  const result = close()
  assert.deepEqual(result.helpers[0]?.commands,[command,{...refusal,descendantStatus:'settled'}])
  assert.equal(result.helpers[0]?.finalCommandSequence,1)
  assert.equal(refusal.descendantStatus,'unestablished')
  helper.control.commandSequence++
  assert.throws(close,/command_coverage_incomplete/)
  helper.control.commandSequence--
  Object.assign(refusal,{processId:'197'})
  assert.throws(close,/startup_refusal_member_changed/)
  Object.assign(refusal,{processId:null})
  for (const qualified of NATIVE_NUL_STARTUP_REFUSAL_PRODUCERS) {
    Object.assign(runtime,qualified)
    assert.deepEqual(await read(),originals)
  }
  Object.assign(runtime,producer)
  for (const change of [{version:'0.177.4'},{version:legacy.version},{sha256:legacy.sha256},{sha256:'a'.repeat(64)},
    {approval_policy:'on-request'},{environment:'remote'},legacy]) {
    Object.assign(runtime,change)
    await assert.rejects(read(),/native_runtime_changed|not_original_startup_refusal/)
    Object.assign(runtime,legacy,producer)
  }
  for (const change of [
    {command:['/bin/sh','-c','echo before\\0after']},{command:['/bin/sh','-c','echo before\\u0000after']},
    {command:['/bin/sh','-c','echo beforeafter']},{command:['/bin/sh',null,'echo before\0after']},
    {process_id:'197'},{process_id:null},{processId:'197'},{exit_code:0},{status:'completed'},
    {source:'unified_exec_interaction'},{duration:{secs:0,nanos:1}},{cwd:f.execution.workspaceRoot+'/other'},
    {aggregated_output:item.aggregated_output+'\n'},{aggregated_output:event.payload.item.aggregated_output},
  ]) {
    await assert.rejects(read(await writeRecord({...record,payload:{...payload,item:{...item,...change}}})),/not_original_startup_refusal/)
  }
  await assert.rejects(read(await writeRecord({...record,payload:{...payload,started_at_ms:payload.started_at_ms-1}})),/not_original_startup_refusal/)
  await assert.rejects(read(await writeRecord({...record,timestamp:observedAt})),/not_original_startup_refusal/)
  // Restart replays the retained original, still bound to the original byte range and digest.
  await writeRecord(record)
  assert.deepEqual(await maintenanceRefusalOriginals([target],f.execution,f.before,originals),originals)
  await assert.rejects(maintenanceRefusalOriginals([target],f.execution,f.before,[{canonical_line:JSON.stringify(event)+'\n'}]),/digest_changed/)
})

test('another unaccounted command or duplicate selector prevents maintenance family closure', async t => {
  const {f,refusal,helper,prior,target} = await maintenanceRefusalFixture(t)
  const inspect = (targets = [target]) => inspectMaintenanceFamily(f.execution,f.row,f.before,'pause','pause',[],targets)
  assert.throws(() => inspect([target,target]),/original_pause_incomplete|inventory_changed|duplicate/)
  assert.throws(() => inspect([{...target,custody_id:'other-session'}]),/startup_refusal_member_changed/)
  helper.control.commandSequence = 2
  assert.throws(() => inspect(),/command_coverage_incomplete/)
  helper.control.commandSequence = 1
  Object.assign(helper,{commands:[prior,command,refusal,{...refusal,itemId:'unknown'}]})
  assert.throws(() => inspect(),/command_unsettled/)
})

test('held failed command closes only its proven native startup refusal and preserves the evidence on reread', async t => {
  const f = await fixture(t,false)
  const runtime = {version:'0.169.0',sha256:'fab71a378a60a57859b1e5dc64381735e14e4a9e54564d257db20e50263cfb80',approval_policy:'never',environment:'local'}
  Object.assign(f.before.processes[0]!, {native_runtime:runtime})
  const failed = {itemId:'no-start',turnId:'turn',status:'failed',exitCode:-1,processId:null,descendantStatus:'unestablished'}
  const originalItem = {type:'CommandExecution',id:failed.itemId,source:'unified_exec_startup',status:'failed',exit_code:-1,
    duration:{secs:0,nanos:0},cwd:f.execution.workspaceRoot,command:['/bin/sh','-c','true'],
    aggregated_output:'Failed to create unified exec process: Argument list too long (os error 7)'}
  const event = {type:'event_msg',payload:{type:'item_completed',thread_id:'root',turn_id:'turn',item:originalItem}}
  const prefix = '{"type":"session_meta"}\n', line = JSON.stringify(event)+'\n', name = f.files[0]!.path
  await fs.writeFile(name,prefix+line)
  f.files[0]!.bytes = Buffer.byteLength(prefix+line)
  const target = {execution_id:'execution',native_thread_id:'root',custody_id:'root-session',turn_id:'turn',item_id:'no-start',
    canonical_item:{path:name,start_byte:Buffer.byteLength(prefix),end_byte:f.files[0]!.bytes,sha256:createHash('sha256').update(line).digest('hex')}}
  f.execution.phase='suspending';f.row.phase='suspending';f.native.lifecycle='parking'
  const pending = {nativeThreadId:'root',...failed}
  const last = {state:'retained_execution',pause_operation_id:'pause',participant:f.native,
    calculations:{status:'pending',calculations:[] as Array<{state:string}>,command_coverage:f.native.commandCoverage,
      unregistered_pending_commands:[pending],unresolved_native_helpers:[]},
    nativeOutputs:{status:'ready',execution_id:'execution',pending:[]}}
  f.execution.lastNativeState=last;f.row.lastNativeState=last
  Object.assign(f.native,{commands:[command,failed]})
  const original = await readFailedCommandOriginal(target,f.execution,f.before)
  const run = (archived:JsonObject) => failedCommandFamily(f.execution,f.row,f.before,f.after,'pause',target,archived)
  const proof = run(original)
  assert.deepEqual(proof.closed.commands,[command,{...failed,descendantStatus:'settled'}])
  assert.equal(proof.closed.finalCommandSequence,1)
  assert.equal(failed.descendantStatus,'unestablished')
  assert.deepEqual(proof.helpers,[])
  assert.deepEqual(run(JSON.parse(JSON.stringify(original))),proof)
  assert.throws(()=>run({canonical_line:String(original.canonical_line)+' '}),/digest_changed/)
  f.native.control.commandSequence=2;assert.throws(()=>run(original),/registered_coverage/);f.native.control.commandSequence=1
  Object.assign(failed,{processId:'177'});assert.throws(()=>run(original),/status_changed/);Object.assign(failed,{processId:null})
  last.calculations.unregistered_pending_commands.push({...pending,itemId:'different'})
  assert.throws(()=>run(original),/pending_set_changed/)
  last.calculations.unregistered_pending_commands.pop()
  last.calculations.calculations.push({state:'pending'})
  assert.throws(()=>run(original),/pending_set_changed/)
  last.calculations.calculations.pop()
  runtime.approval_policy='on-request';assert.throws(()=>run(original),/native_runtime_changed/);runtime.approval_policy='never'
  for (const changed of [{source:'agent'}, {process_id:'177'}, {exit_code:1}, {duration:{secs:0,nanos:1}}, {id:'wrong'}]) {
    const changedLine = JSON.stringify({...event,payload:{...event.payload,item:{...originalItem,...changed}}})+'\n'
    const changedTarget = {...target,canonical_item:{...target.canonical_item,end_byte:target.canonical_item.start_byte+Buffer.byteLength(changedLine),
      sha256:createHash('sha256').update(changedLine).digest('hex')}}
    f.files[0]!.bytes=changedTarget.canonical_item.end_byte
    assert.throws(()=>failedCommandFamily(f.execution,f.row,f.before,f.after,'pause',changedTarget,{canonical_line:changedLine}),/not_original_startup_refusal/)
  }
  f.files[0]!.bytes=target.canonical_item.end_byte
  await fs.rename(name,name+'.previous');await fs.writeFile(name,prefix+line)
  await assert.rejects(()=>readFailedCommandOriginal(target,f.execution,f.before),/original_changed/)
})

test('ordinary stopped family counts native registrations separately from already settled processless attempts', async t => {
  const f=await fixture(t,false)
  const refusal={...command,itemId:'no-process',processId:null,status:'failed',exitCode:-1,descendantStatus:'settled'}
  const decline={...refusal,itemId:'declined',status:'declined',exitCode:null,descendantStatus:'unestablished'}
  const reused={...command,itemId:'different-native-item'}
  Object.assign(f.native,{commands:[command,reused,refusal,decline]})
  f.native.control.commandSequence=2
  assert.deepEqual(f.run().closed.commands,[command,reused,refusal,decline])
  f.native.control.commandSequence=3
  assert.throws(f.run,/command_coverage_incomplete/)
  f.native.control.commandSequence=2
  Object.assign(f.native,{commands:[command,{...command,turnId:'another-turn'},refusal,decline]})
  assert.throws(f.run,/command_coverage_incomplete/)
  Object.assign(f.native,{commands:[command,reused,{...refusal,descendantStatus:'unestablished'}]})
  assert.throws(f.run,/command_unsettled/)
  Object.assign(f.native,{commands:[command,reused,{...refusal,exitCode:2}]})
  assert.throws(f.run,/command_unsettled/)
})


test('later physical closure preserves the distinct terminal readings and original helper under a held Goal', async t => {
  const f = await fixture(t, true)
  Object.assign(f.execution, {role:'researcher', phase:'suspending'})
  Object.assign(f.row, {role:'researcher', phase:'suspending'})
  Object.assign(f.native, {lifecycle:'parking', goalStatus:'usageLimited', activeTurnId:null,
    threadStatus:{type:'systemError'}, latestTurn:{id:'later-root-turn',status:'failed'}})
  const child = f.native.internalHelpers[0]!
  Object.assign(child, {activeTurnId:null, threadStatus:{type:'systemError'}, latestTurn:{id:'later-helper-turn',status:'failed'}})
  const opaque = {itemId:'terminal-item', turnId:'original-turn', processId:'opaque-41', status:'failed', exitCode:137,
    descendantStatus:'unestablished'}
  Object.assign(child, {commands:[command,opaque]})
  child.control.commandSequence = 2
  const terminal = {type:'CommandExecution', id:opaque.itemId, source:'unified_exec_startup', process_id:opaque.processId,
    status:'failed', exit_code:-1, cwd:f.execution.workspaceRoot, duration:{secs:1,nanos:374}, command:['program','arg'],
    aggregated_output:'Original record retained in full.'}
  const event = {type:'event_msg', payload:{type:'item_completed', thread_id:'helper', turn_id:opaque.turnId,
    started_at_ms:Date.parse(observedAt)-2000,completed_at_ms:Date.parse(observedAt)-1000,item:terminal}}
  const file = f.files[1]!, line = JSON.stringify(event)+'\n'
  await fs.writeFile(file.path,line)
  file.bytes = Buffer.byteLength(line)
  Object.assign(f.before.processes[0]!, {native_runtime:{version:'0.169.0',
    sha256:'fab71a378a60a57859b1e5dc64381735e14e4a9e54564d257db20e50263cfb80',approval_policy:'never',environment:'local'}})
  const target = {execution_id:'execution',native_thread_id:'helper',custody_id:'helper-session',
    turn_id:opaque.turnId,item_id:opaque.itemId,process_id:opaque.processId,
    canonical_item:{path:file.path,start_byte:0,end_byte:file.bytes,sha256:createHash('sha256').update(line).digest('hex')}}
  const pending = {nativeThreadId:'helper',...opaque}
  const last = {state:'retained_execution',pause_operation_id:'pause',participant:f.native,
    calculations:{status:'pending',command_coverage:f.native.commandCoverage,calculations:[],
      unregistered_pending_commands:[pending],unresolved_native_helpers:[]},
    nativeOutputs:{status:'ready',execution_id:'execution',pending:[]}}
  f.execution.lastNativeState=last; f.row.lastNativeState=last
  const physicalClosure = {basis:'verified_service_cgroup_closure',observed_at:'2026-11-23T20:31:10.000Z',evidence_sha256:'b'.repeat(64)}
  const original = await readContainedHelperCommandOriginal(target, f.execution, f.before)
  const recover = (closure:JsonObject = physicalClosure, selected=target, originalBytes=original) =>
    containedHelperCommandFamily(f.execution,f.row,f.before,f.after,'pause',selected,originalBytes,closure)
  const result = recover()
  assert.deepEqual(result.helpers[0]!.commands,[command,{...opaque,descendantStatus:'settled',
    canonicalStartupFailureSha256:target.canonical_item.sha256}])
  assert.equal(result.helpers[0]!.finalCommandSequence,2)
  const closed = result.helpers[0]!
  const reread = {...child, commands:structuredClone(closed.commands)}
  const previous = {[closed.custodyId]:closed}
  assert.deepEqual(heldMemberClosure(f.execution,reread,closed.custodyId,previous,closed.closedAt),closed)
  assert.throws(()=>heldMemberClosure(f.execution,reread,closed.custodyId,{},closed.closedAt),/unsubstantiated_startup_failure_reference/)
  const tampered = {...reread,commands:[command,{...closed.commands[1],canonicalStartupFailureSha256:'f'.repeat(64)}]}
  assert.throws(()=>heldMemberClosure(f.execution,tampered,closed.custodyId,previous,closed.closedAt),/unsubstantiated_startup_failure_reference/)
  assert.equal(closed.closedAt,physicalClosure.observed_at)
  assert.equal(result.closed.closedAt,physicalClosure.observed_at)
  assert.deepEqual(result.proof.original_command,opaque)
  assert.deepEqual(result.proof.physical_closure,physicalClosure)
  assert.equal(opaque.descendantStatus,'unestablished')
  assert.equal(JSON.parse(String(original.canonical_line)).payload.item.exit_code,-1)
  assert.deepEqual(recover(physicalClosure,target,JSON.parse(JSON.stringify(original))),result)
  assert.throws(()=>recover({...physicalClosure,observed_at:observedAt}), /physical_closure_missing/)
  assert.throws(()=>recover(physicalClosure,{...target,process_id:'opaque-42'}), /canonical_terminal_changed/)
  await assert.rejects(()=>readContainedHelperCommandOriginal({...target,native_thread_id:'root'}, f.execution, f.before), /binding_changed/)
  assert.throws(()=>recover(physicalClosure,target,{canonical_line:String(original.canonical_line)+' '}), /digest_changed/)
  Object.assign(opaque,{canonicalStartupFailureSha256:target.canonical_item.sha256})
  assert.throws(()=>recover(),/unsubstantiated_startup_failure_reference/)
  Reflect.deleteProperty(opaque,'canonicalStartupFailureSha256')
  child.control.activeOwnerOperations=1
  assert.throws(()=>recover(),/work_unresolved/); child.control.activeOwnerOperations=0
  child.control.commandSequence=3
  assert.throws(()=>recover(),/registered_coverage/); child.control.commandSequence=2
  last.calculations.unregistered_pending_commands.push({...pending,itemId:'another'})
  assert.throws(()=>recover(),/pending_set_changed/); last.calculations.unregistered_pending_commands.pop()
  Object.assign(opaque,{exitCode:0})
  assert.throws(()=>recover(),/status_changed/)
})


test('a parked usage-limited peer requires its independently verified original quota hold', async t => {
  const f = await fixture(t, true)
  f.native.goalStatus = 'usageLimited'
  assert.throws(() => unstartedPeerFamily(f.execution,f.row,f.before,f.after,'pause',true), /original_pause_incomplete/)
  assert.throws(() => unstartedPeerFamily(f.execution,f.row,f.before,f.after,'other-pause',true,false,true), /original_pause_incomplete/)
  const receipt = unstartedPeerFamily(f.execution,f.row,f.before,f.after,'pause',true,false,true)
  assert.equal(receipt.proof.basis,'parked_original_goal')
})

test('the held output family keeps nonzero command frontiers and binds exactly the helper cells still requiring their output owner', async t => {
  const f = await fixture(t,true), cell = (id:string) => ({turnId:'turn',callId:'call-'+id,cellId:'cell-'+id})
  const target = {nativeThreadId:'helper',custodyId:'helper-session',cells:[cell('a'),cell('b')]}
  const child = f.native.internalHelpers[0]!, last = f.execution.lastNativeState as JsonObject
  const head = (id:string) => ({custodyId:'helper-session',...cell(id),ordinal:3,collected:false,lastRetainedOperationId:'poll-'+id,pendingOperationId:null})
  const helper = f.execution.nativeHelpers!.helper!
  helper.nativeCodeModeCollections={a:head('a'),b:head('b')}
  Object.assign(child,{threadStatus:{type:'systemError'},latestTurn:{id:'turn',status:'failed'}})
  Object.assign(child.control,{unresolvedCodeModeExecutions:target.cells})
  Object.assign(f.native,{lifecycle:'parking'})
  const pending = ['a','b'].map(id=>({collection_key:id,operation_id:'poll-'+id,native_thread_id:'helper',reason:'native_cell_continues_after_retained_output'}))
  Object.assign(last,{state:'retained_execution',nativeOutputs:{status:'pending',execution_id:'execution',pending,receipts:[]}})
  f.execution.phase='suspending';f.row.phase='suspending'
  f.row.native_helpers=[{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:['a','b']}]
  const receipt = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'1'.repeat(64)}
  const run = () => stoppedOutputFamily(f.execution,f.row,f.before,f.after,'pause',receipt,target)
  assert.deepEqual(run().proof.open_native_threads,['helper','root'])
  assert.equal(run().closed.finalCommandSequence,1)
  assert.deepEqual(run().helpers[0]!.commands,[command])
  assert.deepEqual(child.control.unresolvedCodeModeExecutions,target.cells)
  child.control.commandSequence=0; assert.throws(run,/command_coverage_incomplete/); child.control.commandSequence=1
  child.control.activeInference=1;assert.throws(run,/member_work_unresolved/);child.control.activeInference=0
  Object.assign(child.control,{unresolvedCodeModeExecutions:[cell('a'),cell('other')]});assert.throws(run,/member_work_unresolved/)
})

test('a repeated operator stop preserves the previous parked cut and rejects any other unbound repetition', async t => {
  const f = await fixture(t,true)
  const prior = structuredClone(f.execution.lastNativeState!)
  f.row.lastNativeState=prior
  f.execution.lastNativeState!.pause_operation_id='operator'
  const receipt = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'1'.repeat(64)}
  const run=(operator:string)=>stoppedOutputFamily(f.execution,f.row,f.before,f.after,'pause',receipt,undefined,operator)
  const original=run('operator').proof
  assert.equal(original.original_family_pause,'pause');assert.equal(original.repeated_operator_stop,'operator')
  assert.throws(()=>run('different-original'),/original_binding_changed/)
  f.native.control.activeInference=1
  assert.throws(()=>run('operator'),/original_binding_changed/)
})

test('an operator pause followed by Host shutdown preserves both original holds and the same parked family', async t => {
  const f = await fixture(t,true)
  const directory = path.join(f.execution.workspaceRoot,'participant-control')
  const binding = {mission_id:'mission',release_sha:'a'.repeat(40),workspace_root:f.execution.workspaceRoot}
  const forbidden = async (): Promise<never> => { throw new Error('unexpected live operation') }
  let now = '2026-11-23T20:28:00.000Z'
  const control = new ParticipantControl({directory,binding,accountBinding:'fixture',owners:{
    now:()=>new Date(now),stop:async()=>({state:'pending',result:{status:'stop_requested'}}),prepareResume:forbidden,
    prepareRecoverySource:forbidden,reconcileOperation:forbidden,readCapacity:forbidden,readAllowance:forbidden}})
  t.after(()=>control.close())
  const pause = (id:string,detail:string) => control.execute({operation:'pause',operation_id:id,binding,input:{reason:'operator',detail}})
  await pause('pause','Keep the mission parked.')
  now = '2026-11-23T20:29:00.000Z'
  await pause('shutdown','Native operator requested this Host to stop.')
  const first = await readStoppedParticipantControl(directory,binding,'pause')
  const second = await readStoppedParticipantControl(directory,binding,'shutdown')
  assert.equal(first.stateSha256,second.stateSha256)
  const request: Parameters<typeof repeatedHeldPause>[0] = {...binding,original_pause:{operation_id:'pause'},contained_pending_outputs:{}}
  const before = {...f.before,unit:{...f.before.unit,ActiveState:'deactivating'}}
  const receipt = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'1'.repeat(64)}
  const active = second.state.pauses, held = structuredClone(first.state.pauses)
  const identify = (current:unknown[]=active,snapshot:unknown[]=held) => repeatedHeldPause(request,f.row,f.execution,current,snapshot,before)
  assert.equal(identify(),undefined)
  f.row.native_helpers = [{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:[]}]
  Object.assign(f.execution.lastNativeState!.calculations as JsonObject,{command_coverage:f.native.commandCoverage})
  f.row.lastNativeState = structuredClone(f.execution.lastNativeState)
  f.execution.lastNativeState!.pause_operation_id = 'shutdown'
  const accepted = identify()!
  assert.equal(accepted.shutdownId,'shutdown')
  assert.deepEqual(accepted.originals.map(p=>p.original_request),[first.operation.request,second.operation.request])
  assert.deepEqual(identify(accepted.originals,accepted.originals),accepted)
  const recover = (id:string) => stoppedPendingOutputFamily(f.execution,f.row,before,f.after,'pause',receipt,id,[])
  const family = recover(accepted.shutdownId!)
  assert.equal(family.proof.original_family_pause,'pause')
  assert.equal(family.proof.repeated_operator_stop,'shutdown')
  assert.deepEqual(family.closed.commands,[command])
  assert.throws(()=>recover('pause'),/original_binding_changed/)
  f.native.control.activeInference = 1
  assert.throws(()=>recover('shutdown'),/original_binding_changed/)
  f.native.control.activeInference = 0
  assert.throws(()=>identify(active.slice(0,1)),/not_held/)
  assert.throws(()=>identify(active,held.slice(0,1)),/reason_changed/)
  assert.throws(()=>identify([...active,active[1]!]),/not_held/)
  const changed = structuredClone(active)
  changed[1]!.original_request!.binding.release_sha = 'b'.repeat(40)
  assert.throws(()=>identify(changed,changed),/original_changed/)
  const unrelated = structuredClone(active)
  unrelated[1]!.detail = 'Another operator pause.'
  unrelated[1]!.original_request!.input.detail = unrelated[1]!.detail
  assert.throws(()=>identify(unrelated,unrelated),/reason_changed/)
  const reversed = structuredClone(active)
  reversed[1]!.requested_at = '2026-11-23T20:27:00.000Z'
  assert.throws(()=>identify(reversed,reversed),/order_changed/)
  const another = structuredClone(active[1]!)
  another.operation_id = 'another-stop'
  another.original_request!.operation_id = another.operation_id
  assert.throws(()=>identify([...active,another],[...held,another]),/order_changed/)
  before.unit.ActiveState = 'active'
  assert.throws(()=>identify(),/reason_changed/)
  const maintenance = structuredClone(active)
  maintenance[0]!.reason = 'maintenance'
  maintenance[0]!.original_request!.input.reason = 'maintenance'
  assert.throws(()=>identify(maintenance,maintenance),/reason_changed/)
  request.contained_pending_outputs!.unavailable_calculations = [{execution_id:'execution',calculation_id:'previous'}]
  assert.equal(identify(maintenance,maintenance)?.alternatePauseId,'shutdown')
})

test('a failed Goal startup has its own original terminal and later cgroup closure while blocked tools stay unadmitted', async t => {
  const f=await fixture(t,true), last=f.execution.lastNativeState as JsonObject, calculations=last.calculations as JsonObject
  const failed={itemId:'startup',turnId:'quota-turn',processId:null,status:'failed',exitCode:-1,descendantStatus:'unestablished'}
  const target={execution_id:'execution',native_thread_id:'root',custody_id:'root-session',turn_id:failed.turnId,item_id:failed.itemId,
    canonical_item:{path:f.files[0]!.path,start_byte:0,end_byte:20,sha256:'c'.repeat(64)}}
  const receipt={basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'2'.repeat(64)}
  f.execution.phase='suspending'; f.row.phase='suspending'
  Object.assign(last,{state:'retained_execution'})
  Object.assign(f.native,{lifecycle:'parking',goalStatus:'usageLimited',threadStatus:{type:'systemError'},activeTurnId:null,
    latestTurn:{status:'failed',id:failed.turnId,quotaFailure:true},commands:[command,failed]})
  for(const member of [f.native,...f.native.internalHelpers]) Object.assign(member.control,{familyWaitingInference:0,waitingInference:0})
  f.native.control.blockedTools=3
  Object.assign(calculations,{status:'pending',command_coverage:f.native.commandCoverage,
    calculations:[{calculation_id:'saved',state:'stopped',disposition:'saved',settlement:{descendantStatus:'settled'},
      target:{executionId:'execution'},receipt:{disposition:'saved'}},{calculation_id:'unlaunched',state:'not_launched',disposition:'unresolved',
      reason:'complete_held_interval_without_launch',target:null,nativeOutcome:null,receipt:null,settlement:null}],
    unregistered_pending_commands:[{nativeThreadId:'root',...failed}]})
  const run=()=>stoppedStartupFamily(f.execution,f.row,f.before,f.after,'pause',receipt,'operator',target)
  const result=run()
  assert.equal(result.closed.finalCommandSequence,1)
  assert.deepEqual(result.closed.commands,[command,{...failed,descendantStatus:'settled'}])
  assert.deepEqual(result.proof.original_command,failed)
  assert.equal(result.proof.held_blocked_tool_count,3)
  assert.equal(result.proof.basis,'failed_startup_with_later_service_closure')
  assert.deepEqual(result.proof.open_native_threads,['helper','root'])
  assert.equal(failed.descendantStatus,'unestablished')
  f.native.control.admittedTools=1;assert.throws(run,/member_work_unresolved/);f.native.control.admittedTools=0
  f.native.control.commandSequence=2;assert.throws(run,/registered_coverage/);f.native.control.commandSequence=1
  const reports=calculations.calculations as JsonObject[]
  reports[1]!.target={};assert.throws(run,/pending_set_changed/);reports[1]!.target=null
  assert.throws(()=>stoppedStartupFamily(f.execution,f.row,f.before,f.after,'pause',{...receipt,basis:'exit'},'operator',target),/physical_scope_missing/)
})

test('an already completed Goal can retain a blocked attempt while its current executable work is drained', async t => {
  const f=await fixture(t,false)
  Object.assign(f.native,{mode:'goal',goalStatus:'complete'}); f.native.control.blockedTools=1
  Object.assign(f.execution.request,{mode:'goal'}); f.row.requestBindingMetadata=participantRequestBindingMetadata(f.execution.request)
  const closure={basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'2'.repeat(64)}
  const run=()=>stoppedStartupFamily(f.execution,f.row,f.before,f.after,'pause',closure,'operator')
  assert.equal(run().proof.held_blocked_tool_count,1)
  f.native.control.waitingInference=1;assert.throws(run,/family_work_unresolved/)
})


test('each held root or helper output binds its own failed quota turn, custody, reports and complete command frontier', async t => {
  const f = await fixture(t,true), child=f.native.internalHelpers[0]!, last=f.execution.lastNativeState as JsonObject
  const cells = (thread:string, ids:string[]) => ids.map(id=>({turnId:thread+'-turn',callId:thread+'-call-'+id,cellId:id}))
  const root = {nativeThreadId:'root',custodyId:'root-session',cells:cells('root',['1'])}
  const helper = {nativeThreadId:'helper',custodyId:'helper-session',cells:cells('helper',['1','2','3'])}
  const pending:JsonObject[] = []
  for (const [target,native,stored] of [[root,f.native,f.execution],[helper,child,f.execution.nativeHelpers!.helper!]] as const) {
    Object.assign(native,{lifecycle:'parking',threadStatus:{type:'systemError'},activeTurnId:null,
      latestTurn:{id:target.cells[0]!.turnId,status:'failed',quotaFailure:true}})
    Object.assign(native.control,{unresolvedCodeModeExecutions:target.cells,familyWaitingInference:0,waitingInference:0,blockedTools:2})
    for (const cell of target.cells) {
      const key = cell.callId
      stored.nativeCodeModeCollections[key]={...cell,custodyId:target.custodyId,ordinal:4,pendingOperationId:null,
        lastRetainedOperationId:'poll-'+key,collected:false}
      pending.push({collection_key:key,operation_id:'poll-'+key,reason:'native_cell_continues_after_retained_output',
        ...(target===root ? {} : {native_thread_id:'helper'})})
    }
  }
  f.native.goalStatus='usageLimited'
  f.row.pending_native_output_collections=root.cells.map(c=>c.callId)
  f.row.native_helpers=[{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:helper.cells.map(c=>c.callId)}]
  f.execution.phase='suspending';f.row.phase='suspending'
  Object.assign(last,{state:'retained_execution',nativeOutputs:{status:'pending',execution_id:'execution',pending}})
  Object.assign(last.calculations as JsonObject,{command_coverage:f.native.commandCoverage})
  const receipt = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'3'.repeat(64)}
  const targets = [root,helper]
  const run = (outputs=targets) => stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',receipt,'operator',outputs)
  const result=run()
  assert.deepEqual(result.proof.pending_output_members,targets)
  assert.deepEqual(result.proof.open_native_threads,['helper','root'])
  assert.equal(result.proof.basis,'held_member_outputs_at_service_closure')
  assert.deepEqual(result.closed.commands,[command]); assert.deepEqual(result.helpers[0]!.commands,[command])
  assert.throws(()=>run([root]),/output_park_obligation_changed/)
  assert.throws(()=>run([root,helper,root]),/output_target_invalid/)
  assert.throws(()=>run([root,{...helper,cells:helper.cells.slice(0,1)}]),/output_head_binding_changed/)
  Object.assign(child.latestTurn,{quotaFailure:false});assert.throws(()=>run(),/output_helper_not_held/);Object.assign(child.latestTurn,{quotaFailure:true})
  f.native.latestTurn.id='other';assert.throws(()=>run(),/output_root_not_held/);f.native.latestTurn.id=root.cells[0]!.turnId
  f.native.control.admittedTools=1;assert.throws(()=>run(),/member_work_unresolved/);f.native.control.admittedTools=0
  const calculations = last.calculations as JsonObject
  calculations.calculations=[{calculation_id:'pending',state:'pending'}];assert.throws(()=>run(),/calculation_obligation/);calculations.calculations=[]
  f.execution.nativeHelpers!.helper!.nativeCodeModeCollections={}
  Object.assign(child.control,{unresolvedCodeModeExecutions:[]});pending.splice(1)
  f.row.native_helpers=[{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:[]}]
  const earlier=structuredClone(last)
  f.row.lastNativeState=earlier; last.pause_operation_id='operator'
  const solo=run([root]);assert.deepEqual(solo.proof.pending_output_members,[root])
  const helperReadback=(f.row.native_helpers as JsonObject[])[0]!
  helperReadback.pending_native_output_collections=['unselected']
  assert.throws(()=>run([root]),/output_helper_inventory_changed/); helperReadback.pending_native_output_collections=[]
  assert.equal(solo.proof.original_family_pause,'pause');assert.equal(solo.proof.repeated_operator_stop,'operator')
  assert.throws(()=>run([]),/binding_changed|completed_assignment/)
})

test('a parked researcher keeps its waiting turn and original commands across a stopped historical calculation', async t => {
  const f = await fixture(t, true)
  f.execution.phase = 'suspending'
  f.execution.role = 'researcher'
  f.row.phase = f.execution.phase
  f.row.role = f.execution.role
  f.row.native_helpers = [{nativeThreadId:'helper',nativeCustodyId:'helper-session',pending_native_output_collections:[]}]
  const previous = f.execution.lastNativeState as JsonObject
  const calculationStatus = previous.calculations as JsonObject
  const observed = {operationId:'feedface-6c06-47ce-8362-e4aa43c5bea4',state:'completed',result:{
    snapshotMode:'current',controlApplied:false,error:null,sourceCommandMatches:true,exited:true,descendantStatus:'settled',exitCode:0}}
  const reports = [{calculation_id:'first',state:'pending',nativeOutcome:observed}, {calculation_id:'second',state:'pending'},
    {calculation_id:'done',state:'stopped'}]
  Object.assign(calculationStatus, {status:'pending',command_coverage:f.native.commandCoverage,calculations:reports})
  f.native.control.blockedTools = 1
  const receipt = {basis:'verified_service_cgroup_closure',observed_at:stoppedAt,evidence_sha256:'5'.repeat(64)}
  const run = (ids:string[]) => stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,'pause',receipt,'pause',[],ids)
  const original = structuredClone(f.execution.lastNativeState)
  const result = run(['second','first'])
  assert.deepEqual(result.closed.commands,[command])
  assert.deepEqual(result.helpers[0]?.commands,[command])
  assert.deepEqual(f.execution.lastNativeState,original)
  const repolled = structuredClone(previous)
  const latest = ((repolled.calculations as JsonObject).calculations as JsonObject[])[0]!.nativeOutcome as typeof observed
  latest.operationId = 'feedface-9a30-47a6-b0a4-735f7b424b6b'
  f.row.lastNativeState = repolled
  assert.deepEqual(run(['first','second']).closed, result.closed)
  latest.result.exitCode = 75
  assert.throws(()=>run(['first','second']),/original_binding_changed/)
  latest.result.exitCode = 0
  latest.result.controlApplied = true
  assert.throws(()=>run(['first','second']),/original_binding_changed/)
  const operatorReadback = structuredClone(previous)
  operatorReadback.pause_operation_id = 'operator-stop'
  f.row.lastNativeState = operatorReadback
  const repeated = (other?:string) => stoppedPendingOutputFamily(f.execution,f.row,f.before,f.after,
    'operator-stop',receipt,'operator-stop',[],['first','second'],other)
  assert.throws(()=>repeated(),/original_binding_changed/)
  assert.throws(()=>repeated('foreign-pause'),/original_binding_changed/)
  assert.deepEqual(repeated('pause').closed,result.closed)
  f.row.lastNativeState = previous
  for (const mismatch of [[],['first'],['first','first'],['first','second','other']]) {
    assert.throws(()=>run(mismatch),/calculation_obligation|original_pause_incomplete/)
  }
  calculationStatus.unregistered_pending_commands = [{itemId:'another-command'}]
  assert.throws(()=>run(['first','second']),/original_pause_incomplete/)
  calculationStatus.unregistered_pending_commands = []
  f.native.control.familyActiveOwnerOperations = 1
  assert.throws(()=>run(['first','second']),/family_work_unresolved/)
})

test('stoppedPendingOutputFamily and inspectMaintenanceFamily compose a root pending cell with a contained helper command on a cleanly completed helper', async t => {
  const f = await fixture(t, true)
  const child = f.native.internalHelpers[0]!
  const rootCell = { turnId: 'root-quota-turn', callId: 'call-86', cellId: '86' }
  const rootOutput = { nativeThreadId: 'root', custodyId: 'root-session', cells: [rootCell] }
  f.execution.role = f.row.role = 'researcher'
  f.execution.phase = f.row.phase = 'suspending'
  f.execution.nativeCodeModeCollections['col-86'] = {
    ...rootCell, custodyId: 'root-session', ordinal: 4, pendingOperationId: null,
    lastRetainedOperationId: 'poll-86', collected: false,
  }
  Object.assign(f.native, {
    lifecycle: 'parking', goalStatus: 'usageLimited', activeTurnId: null,
    threadStatus: { type: 'systemError' }, latestTurn: { id: 'root-quota-turn', status: 'failed', quotaFailure: true },
  })
  Object.assign(f.native.control, {
    unresolvedCodeModeExecutions: [rootCell], familyWaitingInference: 0, waitingInference: 0, blockedTools: 1,
  })
  const opaque = { itemId: 'exec-2efef24a', turnId: 'helper-done-turn', processId: '62613', status: 'failed', exitCode: 137, descendantStatus: 'unestablished' }
  Object.assign(child, {
    lifecycle: 'parking', activeTurnId: null,
    threadStatus: { type: 'idle' }, latestTurn: { id: 'helper-done-turn', status: 'completed' },
    commands: [command, opaque],
  })
  Object.assign(child.control, {
    commandSequence: 2, familyWaitingInference: 0, waitingInference: 0, blockedTools: 0,
  })
  const terminal = {
    type: 'CommandExecution', id: opaque.itemId, source: 'unified_exec_startup', process_id: opaque.processId,
    status: 'failed', exit_code: -1, cwd: f.execution.workspaceRoot, duration: { secs: 1, nanos: 250 },
    command: ['/bin/sh', '-c', 'curl blocked'], aggregated_output: 'network denied',
  }
  const event = {
    type: 'event_msg', payload: {
      type: 'item_completed', thread_id: 'helper', turn_id: opaque.turnId,
      started_at_ms: Date.parse(observedAt) - 2000, completed_at_ms: Date.parse(observedAt) - 1000, item: terminal,
    },
  }
  const helperFile = f.files[1]!, line = JSON.stringify(event) + '\n'
  await fs.writeFile(helperFile.path, line)
  helperFile.bytes = Buffer.byteLength(line)
  Object.assign(f.before.processes[0]!, {
    native_runtime: {
      version: '0.169.0',
      sha256: '8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b',
      approval_policy: 'never',
      environment: 'local',
    },
  })
  const target = {
    execution_id: 'execution', native_thread_id: 'helper', custody_id: 'helper-session',
    turn_id: opaque.turnId, item_id: opaque.itemId, process_id: opaque.processId,
    canonical_item: { path: helperFile.path, start_byte: 0, end_byte: helperFile.bytes, sha256: createHash('sha256').update(line).digest('hex') },
  }
  const last = {
    state: 'retained_execution', pause_operation_id: 'quota-pause', participant: f.native,
    calculations: {
      status: 'pending', command_coverage: f.native.commandCoverage,
      calculations: [{ calculation_id: 'settled-calc', state: 'stopped' }],
      unregistered_pending_commands: [{ nativeThreadId: 'helper', ...opaque }],
      unresolved_native_helpers: [],
    },
    nativeOutputs: {
      status: 'pending', execution_id: 'execution',
      pending: [{ collection_key: 'col-86', operation_id: 'poll-86', reason: 'native_cell_continues_after_retained_output' }],
    },
  }
  f.execution.lastNativeState = last
  f.row.lastNativeState = last
  f.row.pending_native_output_collections = ['col-86']
  f.row.native_helpers = [{ nativeThreadId: 'helper', nativeCustodyId: 'helper-session', pending_native_output_collections: [] }]

  const original = await readContainedHelperCommandOriginal(target, f.execution, f.before)
  const preflight = inspectMaintenanceFamily(f.execution, f.row, f.before, 'quota-pause', 'operator-stop', [], [], undefined, observedAt, undefined, false, [rootOutput], { target, original })
  assert.equal(Object.hasOwn(preflight.root, 'closedAt'), false)
  assert.deepEqual(preflight.helpers[0]!.commands, [command, { ...opaque, descendantStatus: 'settled', canonicalStartupFailureSha256: target.canonical_item.sha256 }])
  assert.deepEqual(preflight.proof.pending_output_members, [rootOutput])

  const physical = { basis: 'verified_service_cgroup_closure', observed_at: stoppedAt, evidence_sha256: '4'.repeat(64) }
  const close = (withContained: { target: typeof target; original: JsonObject } | null = { target, original }) =>
    stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'quota-pause', physical, 'operator-stop', [rootOutput], [], undefined, [], undefined, false, withContained ?? undefined)
  const closed = close()
  assert.equal(closed.closed.closedAt, stoppedAt)
  assert.deepEqual(closed.helpers[0]!.commands, [command, { ...opaque, descendantStatus: 'settled', canonicalStartupFailureSha256: target.canonical_item.sha256 }])
  assert.deepEqual(closed.proof.pending_output_members, [rootOutput])
  assert.deepEqual(closed.proof.original_command, opaque)

  // Repeated stop: persisted state updated pause_operation_id to operator-stop while status row kept quota-pause.
  f.row.lastNativeState = structuredClone(last)
  last.pause_operation_id = 'operator-stop'
  const repeated = close()
  assert.equal(repeated.proof.original_family_pause, 'quota-pause')
  assert.equal(repeated.proof.repeated_operator_stop, 'operator-stop')
  last.pause_operation_id = 'quota-pause'
  f.row.lastNativeState = last

  // Negative cases fail closed.
  assert.throws(() => close(null), /original_pause_incomplete/)
  assert.throws(() => close({ target: { ...target, process_id: '99999' }, original }), /canonical_terminal_changed/)
  child.threadStatus = { type: 'active' }
  child.latestTurn = { id: 'helper-done-turn', status: 'inProgress' }
  assert.throws(() => close(), /helper_command_owner_state_changed/)
  child.threadStatus = { type: 'idle' }
  child.latestTurn = { id: 'helper-done-turn', status: 'completed' }
  child.control.blockedTools = 1
  assert.throws(() => close(), /helper_command_owner_state_changed/)
  child.control.blockedTools = 0
  opaque.exitCode = 0
  assert.throws(() => close(), /failed_command_status_changed/)
})

test('inspectMaintenanceFamily and stoppedPendingOutputFamily accept parked failed_without_receipt reports without pending selectors', async t => {
  const f = await fixture(t, true)
  f.row.native_helpers = [{ nativeThreadId: 'helper', nativeCustodyId: 'helper-session', pending_native_output_collections: [] }]
  const last = f.execution.lastNativeState as JsonObject
  const observed = {
    operationId: 'feedface-6c06-47ce-8362-e4aa43c5bea4', state: 'completed',
    result: {
      snapshotMode: 'current', controlApplied: false, error: null,
      sourceCommandMatches: true, exited: true, descendantStatus: 'settled', exitCode: 1,
    },
  }
  const report = {
    calculation_id: 'failed-one', state: 'failed_without_receipt', disposition: 'unresolved',
    reason: 'calculation_workload_receipt_or_material_missing', nativeOutcome: observed, receipt: null, files: [],
  }
  Object.assign(last.calculations as JsonObject, {
    status: 'ready', command_coverage: f.native.commandCoverage,
    calculations: [report], unregistered_pending_commands: [], unresolved_native_helpers: [],
  })
  const receipt = { basis: 'verified_service_cgroup_closure', observed_at: stoppedAt, evidence_sha256: '6'.repeat(64) }

  const preflight = inspectMaintenanceFamily(f.execution, f.row, f.before, 'pause', 'pause', [], [], undefined, observedAt)
  assert.equal(Object.hasOwn(preflight.root, 'closedAt'), false)
  assert.equal(preflight.proof.basis, 'parked_original_goal')

  const closed = stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [], [])
  assert.equal(closed.closed.closedAt, stoppedAt)
  assert.equal(closed.proof.basis, 'parked_original_goal')

  // Repeated operator shutdown repolls the settled failed calculation with a fresh UUID.
  const earlier = structuredClone(last)
  f.row.lastNativeState = earlier
  last.pause_operation_id = 'operator-stop'
  const persistedReport = ((last.calculations as JsonObject).calculations as JsonObject[])[0]!
  const persistedOutcome = persistedReport.nativeOutcome as typeof observed
  persistedOutcome.operationId = 'feedface-9a30-47a6-b0a4-735f7b424b6b'
  const repeated = stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'operator-stop', [], [])
  assert.equal(repeated.proof.original_family_pause, 'pause')
  assert.equal(repeated.proof.repeated_operator_stop, 'operator-stop')

  persistedOutcome.result.exitCode = 2
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'operator-stop', [], []), /original_binding_changed/)
  persistedOutcome.result.exitCode = 1
  persistedOutcome.result.controlApplied = true
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'operator-stop', [], []), /original_binding_changed/)
  persistedOutcome.result.controlApplied = false
  persistedReport.state = 'pending'
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'operator-stop', [], []), /original_binding_changed/)
  persistedReport.state = 'failed_without_receipt'
  last.pause_operation_id = 'pause'
  persistedOutcome.operationId = observed.operationId
  f.row.lastNativeState = last

  // An already-parked failed_without_receipt calculation cannot be selected in pending selectors, and unknown states still reject.
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [], ['failed-one']), /original_calculation_obligation_changed/)
  persistedReport.state = 'continuing'
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [], []), /original_calculation_obligation_changed/)
})

test('stoppedPendingOutputFamily and inspectMaintenanceFamily accept interruptedMissingCell on an idle interrupted helper and reject mismatched states', async t => {
  const f = await fixture(t, true)
  const child = f.native.internalHelpers[0]!
  const cell = { turnId: 'helper-int-turn', callId: 'call-g2-10', cellId: 'g2:10', interruptedMissingCell: true as const }
  const helperOutput = { nativeThreadId: 'helper', custodyId: 'helper-session', cells: [cell] }
  f.execution.phase = f.row.phase = 'suspending'
  f.execution.nativeHelpers!.helper!.nativeCodeModeCollections['col-missing'] = {
    custodyId: 'helper-session', turnId: cell.turnId, callId: cell.callId, cellId: cell.cellId,
    ordinal: 0, pendingOperationId: 'poll-missing-0', lastRetainedOperationId: null, collected: false,
  }
  Object.assign(f.native, { lifecycle: 'parking', goalStatus: 'paused' })
  Object.assign(child, {
    lifecycle: 'parking', activeTurnId: null,
    threadStatus: { type: 'idle' }, latestTurn: { id: cell.turnId, status: 'interrupted' },
  })
  Object.assign(child.control, {
    unresolvedCodeModeExecutions: [{ turnId: cell.turnId, callId: cell.callId, cellId: cell.cellId }],
    waitingInference: 0, blockedTools: 0,
  })
  const pending = [{ collection_key: 'col-missing', operation_id: 'poll-missing-0', native_thread_id: 'helper', reason: 'native_collection_not_resolved' }]
  const last = f.execution.lastNativeState as JsonObject
  Object.assign(last, {
    state: 'retained_execution',
    nativeOutputs: { execution_id: 'execution', status: 'pending', receipts: [], pending },
  })
  Object.assign(last.calculations as JsonObject, { command_coverage: f.native.commandCoverage })
  f.row.native_helpers = [{ nativeThreadId: 'helper', nativeCustodyId: 'helper-session', pending_native_output_collections: ['col-missing'] }]
  const receipt = { basis: 'verified_service_cgroup_closure', observed_at: stoppedAt, evidence_sha256: '7'.repeat(64) }

  const preflight = inspectMaintenanceFamily(f.execution, f.row, f.before, 'pause', 'pause', [], [], undefined, observedAt, undefined, false, [helperOutput])
  assert.deepEqual(preflight.proof.pending_output_members, [helperOutput])
  const closed = stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [helperOutput])
  assert.equal(closed.proof.basis, 'held_member_outputs_at_service_closure')
  assert.deepEqual(closed.proof.pending_output_members, [helperOutput])

  // Non-zero blockedTools is allowed under quotaOutput (natural(control.blockedTools)).
  child.control.blockedTools = 2
  assert.equal(stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [helperOutput]).proof.basis,
    'held_member_outputs_at_service_closure')
  child.control.blockedTools = 0

  // Negative: wrong pending reason fails closed.
  pending[0]!.reason = 'native_cell_continues_after_retained_output'
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [helperOutput]), /output_park_obligation_changed/)
  pending[0]!.reason = 'native_collection_not_resolved'

  // Negative: normal cell (without interruptedMissingCell) rejects native_collection_not_resolved.
  const normalCell = { turnId: cell.turnId, callId: cell.callId, cellId: cell.cellId }
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause',
    [{ ...helperOutput, cells: [normalCell] }]), /output_park_obligation_changed/)

  // Negative: wrong helper turn status or threadStatus fails closed.
  child.latestTurn = { id: cell.turnId, status: 'failed' }
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [helperOutput]), /output_helper_not_held/)
  child.latestTurn = { id: cell.turnId, status: 'interrupted' }
  child.threadStatus = { type: 'systemError' }
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [helperOutput]), /output_helper_not_held/)
  child.threadStatus = { type: 'idle' }
  child.latestTurn = { id: 'other-turn', status: 'interrupted' }
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [helperOutput]), /output_helper_not_held/)
  child.latestTurn = { id: cell.turnId, status: 'interrupted' }

  // Negative: interruptedMissingCell: false fails closed.
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause',
    [{ ...helperOutput, cells: [{ ...normalCell, interruptedMissingCell: false as unknown as true }] }]), /output_target_invalid/)

  // Negative: interruptedMissingCell is NOT allowed on the legacy stoppedOutputFamily path.
  const secondCell = { turnId: cell.turnId, callId: 'call-g2-11', cellId: 'g2:11', interruptedMissingCell: true as const }
  f.execution.nativeHelpers!.helper!.nativeCodeModeCollections['col-missing-2'] = {
    custodyId: 'helper-session', turnId: secondCell.turnId, callId: secondCell.callId, cellId: secondCell.cellId,
    ordinal: 0, pendingOperationId: 'poll-missing-1', lastRetainedOperationId: null, collected: false,
  }
  Object.assign(child.control, {
    unresolvedCodeModeExecutions: [
      { turnId: cell.turnId, callId: cell.callId, cellId: cell.cellId },
      { turnId: secondCell.turnId, callId: secondCell.callId, cellId: secondCell.cellId },
    ],
  })
  pending.push({ collection_key: 'col-missing-2', operation_id: 'poll-missing-1', native_thread_id: 'helper', reason: 'native_collection_not_resolved' })
  f.row.native_helpers = [{ nativeThreadId: 'helper', nativeCustodyId: 'helper-session', pending_native_output_collections: ['col-missing', 'col-missing-2'] }]
  assert.throws(() => stoppedOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt,
    { nativeThreadId: 'helper', custodyId: 'helper-session', cells: [cell, secondCell] }), /output_helper_not_held/)

  // Negative: mixed missing + normal cells on the same helper fail closed even on systemError/failed.
  pending[1]!.reason = 'native_cell_continues_after_retained_output'
  child.threadStatus = { type: 'systemError' }
  Object.assign(child.latestTurn, { id: cell.turnId, status: 'failed', quotaFailure: true })
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause',
    [{ nativeThreadId: 'helper', custodyId: 'helper-session', cells: [cell, { turnId: secondCell.turnId, callId: secondCell.callId, cellId: secondCell.cellId }] }]), /output_helper_not_held/)

  // Negative: interruptedMissingCell on root fails closed even if root has systemError/failed/quotaFailure.
  const rf = await fixture(t, true)
  const rootCell = { turnId: 'root-turn', callId: 'call-root', cellId: 'g2:1', interruptedMissingCell: true as const }
  rf.execution.phase = rf.row.phase = 'suspending'
  rf.execution.nativeCodeModeCollections['col-root'] = {
    custodyId: 'root-session', turnId: rootCell.turnId, callId: rootCell.callId, cellId: rootCell.cellId,
    ordinal: 0, pendingOperationId: 'poll-root-0', lastRetainedOperationId: null, collected: false,
  }
  Object.assign(rf.native, {
    lifecycle: 'parking', goalStatus: 'usageLimited', activeTurnId: null,
    threadStatus: { type: 'systemError' }, latestTurn: { id: rootCell.turnId, status: 'failed', quotaFailure: true },
  })
  Object.assign(rf.native.control, {
    unresolvedCodeModeExecutions: [{ turnId: rootCell.turnId, callId: rootCell.callId, cellId: rootCell.cellId }],
    waitingInference: 0, blockedTools: 0,
  })
  const rLast = rf.execution.lastNativeState as JsonObject
  Object.assign(rLast, {
    state: 'retained_execution',
    nativeOutputs: {
      execution_id: 'execution', status: 'pending', receipts: [],
      pending: [{ collection_key: 'col-root', operation_id: 'poll-root-0', reason: 'native_collection_not_resolved' }],
    },
  })
  Object.assign(rLast.calculations as JsonObject, { command_coverage: rf.native.commandCoverage })
  rf.row.pending_native_output_collections = ['col-root']
  rf.row.native_helpers = [{ nativeThreadId: 'helper', nativeCustodyId: 'helper-session', pending_native_output_collections: [] }]
  assert.throws(() => stoppedPendingOutputFamily(rf.execution, rf.row, rf.before, rf.after, 'pause', receipt, 'pause',
    [{ nativeThreadId: 'root', custodyId: 'root-session', cells: [rootCell] }]), /output_root_not_held/)
})

test('inspectMaintenanceFamily and stoppedPendingOutputFamily skip co-located auxiliary readers while rejecting duplicate scientific processes', async t => {
  const f = await fixture(t, true)
  f.row.native_helpers = [{ nativeThreadId: 'helper', nativeCustodyId: 'helper-session', pending_native_output_collections: [] }]
  Object.assign(f.execution.lastNativeState!.calculations as JsonObject, { command_coverage: f.native.commandCoverage })
  const readerRow: JsonObject = {
    pid: 299, ppid: 17, start_ticks: 9999, workspace_root: f.execution.workspaceRoot,
    canonical_fds: [] as JsonObject[],
    native_control_stdio: [0, 1, 2].map(fd => ({ fd, inode: 800 + fd, host_fd: 30 + fd, host_inode: 900 + fd, host_pid: 17 })),
  }
  const procs = f.before.processes as JsonObject[]
  procs.push(readerRow)
  const receipt = { basis: 'verified_service_cgroup_closure', observed_at: stoppedAt, evidence_sha256: '8'.repeat(64) }

  const preflight = inspectMaintenanceFamily(f.execution, f.row, f.before, 'pause', 'pause', [], [], undefined, observedAt)
  assert.deepEqual(preflight.proof.open_native_threads, ['helper', 'root'])
  const closed = stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', [])
  assert.equal(closed.proof.process_id, 19)

  // Negative: an auxiliary reader carrying an open rollout FD is NOT excluded and fails closed.
  readerRow.canonical_fds = [f.files[0]!]
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', []), /process_owner_ambiguous/)
  readerRow.canonical_fds = []

  // Negative: two scientific processes in the same workspace (without native_control_stdio) still fail closed.
  procs.pop()
  procs.push({ pid: 300, ppid: 17, start_ticks: 10000, workspace_root: f.execution.workspaceRoot, canonical_fds: [] })
  assert.throws(() => stoppedPendingOutputFamily(f.execution, f.row, f.before, f.after, 'pause', receipt, 'pause', []), /process_owner_ambiguous/)
})
