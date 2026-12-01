import test from 'node:test'
import assert from 'node:assert/strict'
import { maintenanceWorkerDifference } from './participant-maintenance-preflight.js'
import { checkedPriorCompletedRow,priorCompletedEvidence } from './participant-stopped-prior-completion.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

const originalTime='2026-11-30T20:00:00.000Z', finalTime='2026-11-30T20:01:00.000Z'
function completed(index:number) {
  const id='terminal-'+index, thread='thread-'+index, custody='custody-'+index, mode=index<3?'goal':'turn'
  const ref={path:'/custody/prior.json',sha256:'1'.repeat(64)}
  const original={phase:'completed',updatedAt:originalTime,executionId:id,workspaceRoot:'/work/'+id,participantId:'participant-'+index,
    assignmentId:'assigned-'+index,disposition:'continue',failure:null,role:index<3?'researcher':'helper',
    nativeThreadId:thread,nativeCustodyId:custody,lastNativeState:{executionId:id,threadId:thread,mode,goalStatus:mode==='goal'?'complete':null,
      latestTurn:{id:'actual-turn-'+index,status:'completed'},activeTurnId:null,lifecycle:'suspended',freshness:'fresh',threadStatus:{type:'idle'},
      observedAt:originalTime,pendingOwnerOperations:0,internalHelpers:[{threadId:'helper-'+index,observedAt:originalTime}],
      control:{executionId:id,custodyId:custody,held:true,activeInference:0,admittedTools:0,activeOwnerOperations:0,waitingInference:0,
        familyActiveInference:0,familyWaitingInference:0,familyActiveOwnerOperations:0,familyAdmittedTools:0}}}
  const final=structuredClone(original);final.phase='suspending'
  final.updatedAt=final.lastNativeState.observedAt=final.lastNativeState.internalHelpers[0]!.observedAt=finalTime
  const execution={...final,request:{mode}} as unknown as ParticipantExecutionRecord
  const process={pid:200+index,ppid:20,start_ticks:22+index,exe:'/release/codex',permission_profile_id:'profile',workspace_root:original.workspaceRoot,
    canonical_fds:[{path:'/native/rollout-'+thread+'.jsonl',fd:9,device:13,inode:400+index,bytes:22}]}
  const prior={observed_at:originalTime,unit:{InvocationID:'one',ActiveState:'active'},processes:[process]}
  const before={observed_at:finalTime,unit:{InvocationID:'one',ActiveState:'deactivating'},processes:[structuredClone(process)]}
  const cut={ref,oldProcesses:prior,prior:new Map<unknown,typeof original>([[id,original]])}
  return {original,execution,final,prior,cut,before,id}
}

test('34 intended workers remain the recovery cohort when 19 original terminal owners are relabelled',()=>{
  const intended=new Set(Array.from({length:34},(_,i)=>'continue-'+i))
  const peers=Array.from({length:19},(_,i)=>completed(i)), restored=new Set<string>()
  for (const peer of peers) {
    const receipt=priorCompletedEvidence(peer.cut,peer.execution,peer.final,peer.before)
    assert.ok(receipt)
    const original=checkedPriorCompletedRow(peer.cut.ref,peer.execution,peer.final,peer.before,structuredClone(receipt))
    assert.equal(original.phase,'completed')
    restored.add(peer.id)
  }
  const apparent=[...intended,...peers.map(p=>p.id)]
  assert.deepEqual(maintenanceWorkerDifference(intended,apparent,restored),{missing_execution_ids:[],extra_execution_ids:[]})
  assert.deepEqual(maintenanceWorkerDifference(intended,apparent,new Set()).extra_execution_ids,[...restored].sort())
  assert.deepEqual(maintenanceWorkerDifference(intended,apparent.slice(1).concat('new-research'),restored),
    {missing_execution_ids:['continue-0'],extra_execution_ids:['new-research']})
})

test('positive terminal attribution requires the same actual prior dispatch, terminal family and physical owner',()=>{
  const x=completed(7)
  const checked=()=>priorCompletedEvidence(x.cut,x.execution,x.final,x.before)
  assert.ok(checked())
  assert.equal(priorCompletedEvidence(undefined,x.execution,x.final,x.before),undefined)
  // The live writer may restore completion before the final physical close. Its
  // closing status still comes from the protected suspended census.
  x.execution.phase='completed'
  assert.equal(checked()?.prior_row.phase,'completed')
  x.final.phase='completed'
  assert.equal(checked()?.prior_row.phase,'completed')
  x.execution.phase='suspending'
  assert.equal(checked()?.prior_row.phase,'completed')
  x.final.phase='suspending'
  x.original.phase='running'
  assert.equal(checked(),undefined);x.original.phase='completed'
  x.final.nativeCustodyId='other'
  assert.throws(checked,/terminal_binding_changed/);x.final.nativeCustodyId=x.original.nativeCustodyId
  x.final.assignmentId='replacement'
  assert.throws(checked,/terminal_binding_changed/);x.final.assignmentId=x.original.assignmentId
  x.final.lastNativeState.control.familyActiveInference=1
  assert.throws(checked,/terminal_binding_changed/);x.final.lastNativeState.control.familyActiveInference=0
  x.original.lastNativeState.latestTurn.status=x.final.lastNativeState.latestTurn.status='inProgress'
  assert.throws(checked,/terminal_binding_changed/)
  x.original.lastNativeState.latestTurn.status=x.final.lastNativeState.latestTurn.status='completed'
  x.final.lastNativeState.internalHelpers[0]!.observedAt='2026-11-29T20:00:00.000Z'
  assert.throws(checked,/terminal_binding_changed/)
  x.final.lastNativeState.internalHelpers[0]!.observedAt=finalTime
  x.before.processes[0]!.canonical_fds[0]!.inode++
  assert.throws(checked,/native_files_changed/)
})
