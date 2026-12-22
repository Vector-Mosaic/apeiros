import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { verifyOriginalCommandScope } from './participant-stopped-physical-closure.js'
import { isStoppedAuxiliaryReaderRow } from './participant-stopped-readers.js'
import { finishedResearchTurn, hasContinuation, stoppedModeMatches } from './participant-stopped-mode.js'

type Ref = {path:string;sha256:string}
type Binding = {mission_id:string;release_sha:string;workspace_root:string;runtime_dir:string;original_pause:{operation_id:string}}
function need(v:unknown, why:string):asserts v { if (!v) throw new Error('stopped_recovery_prior_completed_'+why) }
function object(v:unknown):JsonObject { need(v && typeof v==='object' && !Array.isArray(v),'object_invalid');return v as JsonObject }
function rows(v:unknown):JsonObject[] { need(Array.isArray(v),'rows_invalid');return v.map(object) }
function at(v:unknown) { const t=typeof v==='string' ? Date.parse(v) : NaN;need(Number.isFinite(t),'time_invalid');return t }
function workerIds(capture:JsonObject) { return rows(object(capture.cohort).workers).map(w=>object(w.identity).executionId) }
function continuing(row:JsonObject) {
  return row.disposition==='continue' && !!row.nativeThreadId && !['retiring','execution_custody','retired','completed','failed'].includes(String(row.phase))
}
function familyProcess(before:JsonObject,workspace:unknown) {
  const matches=rows(before.processes).filter(p=>p.workspace_root===workspace && !isStoppedAuxiliaryReaderRow(p))
  need(matches.length===1,'native_owner_changed')
  const p=matches[0]!
  return {pid:p.pid,start_ticks:p.start_ticks,ppid:p.ppid,exe:p.exe,workspace_root:p.workspace_root,
    permission_profile_id:p.permission_profile_id,canonical_fds:rows(p.canonical_fds)}
}
function sameProcess(old:JsonObject,current:JsonObject) {
  const {canonical_fds:oldFds,...left}=old, {canonical_fds:newFds,...right}=current
  need(same(left,right),'native_owner_changed')
  const first=rows(oldFds),last=rows(newFds)
  need(first.length>0 && first.length===last.length && first.every(fd=>last.filter(f=>f.path===fd.path && f.device===fd.device
    && f.inode===fd.inode && f.fd===fd.fd && Number(f.bytes)>=Number(fd.bytes)).length===1),'native_files_changed')
}
function withoutReadTimes(row:JsonObject) {
  const copy=structuredClone(row), state=object(copy.lastNativeState)
  delete copy.phase; delete copy.updatedAt;delete state.observedAt
  for(const helper of rows(state.internalHelpers)) delete helper.observedAt
  return copy
}
function nativeReadOrder(first:JsonObject,last:JsonObject,limit:unknown) {
  const before=object(first.lastNativeState), after=object(last.lastNativeState)
  const tm=at(limit), check=(a:JsonObject,b:JsonObject)=>a.threadId===b.threadId && at(a.observedAt)<=at(b.observedAt) && at(b.observedAt)<=tm
  const helpers=rows(after.internalHelpers)
  return check(before,after) && rows(before.internalHelpers).every(h=>helpers.filter(a=>a.threadId===h.threadId && check(h,a)).length===1)
}
export async function readPriorCompletedCut(ref:Ref|undefined, binding:Binding, observed:JsonObject, before:JsonObject,
  read:(v:unknown)=>Promise<JsonObject>, currentCapture?:JsonObject) {
  if (!ref) return undefined
  const cap=await read(ref), input=object(cap.binding), refs=object(cap.evidence)
  const [reply,oldProcesses,scope]=await Promise.all([refs.status,refs.processes_before,refs.scope_before].map(read))
  const old=object(reply.result), participants=object(object(old.host).participants), originals=rows(participants.executions)
  const unit=object(oldProcesses.unit), now=object(before.unit)
  verifyOriginalCommandScope(oldProcesses,scope)
  const expected={mission_id:binding.mission_id,release_sha:binding.release_sha,workspace_root:binding.workspace_root}
  const earlier=rows(object(old.state).pauses).filter(p=>p.operation_id===binding.original_pause.operation_id)
  const all=rows(object(observed.state).pauses)
  need(cap.schema==='rh.maintenance_held_before_cut.v1' && cap.original_pause===binding.original_pause.operation_id
    && Object.entries({...expected,runtime_dir:binding.runtime_dir}).every(([key,val])=>input[key]===val)
    && same(old.binding,expected) && same(observed.binding,expected) && participants.restriction_active===true
    && earlier.length===1 && ['operator','maintenance'].includes(String(earlier[0]!.reason)) && all.some(p=>same(p,earlier[0]))
    && unit.ActiveState==='active' && now.ActiveState==='deactivating' && cap.invocation===unit.InvocationID && unit.InvocationID===now.InvocationID
    && unit.MainPID===now.MainPID && unit.Id===now.Id && unit.ControlGroup===now.ControlGroup
    && same(oldProcesses.physical_host,before.physical_host) && at(oldProcesses.observed_at)<=at(before.observed_at),'cut_binding_changed')
  const main=(cut:JsonObject)=>rows(cut.processes).filter(p=>p.pid===Number(unit.MainPID))
  const a=main(oldProcesses),b=main(before)
  need(a.length===1 && b.length===1 && a[0]!.start_ticks===b[0]!.start_ticks && a[0]!.exe===b[0]!.exe,'host_changed')
  const priorWorkers=workerIds(cap)
  need(priorWorkers.length>0 && new Set(priorWorkers).size===priorWorkers.length
    && same([...priorWorkers].sort(),originals.filter(continuing).map(r=>r.executionId).sort()),'cohort_changed')
  if (currentCapture) need(same(cap.binding,currentCapture.binding) && same(cap.source_selection,currentCapture.source_selection)
    && cap.role1_goal===currentCapture.role1_goal && same(priorWorkers.slice().sort(),workerIds(currentCapture).sort()),'cohort_changed')
  const prior=new Map(originals.map(r=>[r.executionId,r]))
  const currentIds=rows(object(object(observed.host).participants).executions).map(r=>r.executionId)
  need(prior.size===originals.length && same([...prior.keys()].sort(),currentIds.sort()),'roster_changed')
  return {ref,prior,oldProcesses}
}
export type PriorCompletedCut=Awaited<ReturnType<typeof readPriorCompletedCut>>
export function priorCompletedEvidence(cut:PriorCompletedCut,e:ParticipantExecutionRecord,row:JsonObject,before:JsonObject) {
  const original=cut?.prior.get(e.executionId)
  if (!cut || !original || original.phase!=='completed' || !['completed','suspending'].includes(e.phase)) return undefined
  const evidence={capture:cut.ref,invocation:object(cut.oldProcesses.unit).InvocationID,observed_at:cut.oldProcesses.observed_at,
    prior_row:original,native_process:familyProcess(cut.oldProcesses,e.workspaceRoot)}
  checkedPriorCompletedRow(cut.ref,e,row,before,evidence)
  return evidence
}
/** Recheck the exact positive terminal row and physical owner retained in the original verified plan. */
export function checkedPriorCompletedRow(ref:Ref|undefined,e:ParticipantExecutionRecord,row:JsonObject,before:JsonObject,proof:JsonObject) {
  const original=object(proof.prior_row), held=object(original.lastNativeState), control=object(held.control)
  const turn=object(held.latestTurn), tm=before.observed_at
  need(ref && same(ref,proof.capture) && proof.invocation===object(before.unit).InvocationID
    && object(before.unit).ActiveState==='deactivating' && at(proof.observed_at)<=at(tm)
    && original.phase==='completed' && ['suspending','completed'].includes(String(row.phase)) && ['suspending','completed'].includes(e.phase)
    && original.executionId===e.executionId && original.nativeThreadId===e.nativeThreadId && original.nativeCustodyId===e.nativeCustodyId
    && original.participantId===e.participantId && original.workspaceRoot===e.workspaceRoot
    && original.assignmentId===e.assignmentId && original.disposition===e.disposition && !original.failure && !e.failure
    && same(withoutReadTimes(original),withoutReadTimes(row)) && at(original.updatedAt)<=at(row.updatedAt)
    && at(held.observedAt)<=at(proof.observed_at) && nativeReadOrder(original,row,tm)
    && !held.participant && !held.calculations && held.executionId===e.executionId && held.threadId===e.nativeThreadId
    && stoppedModeMatches(e,held,['complete']) && held.freshness==='fresh' && held.lifecycle==='suspended'
    && held.activeTurnId===null && object(held.threadStatus).type==='idle' && turn.status==='completed' && typeof turn.id==='string' && turn.id.length>0
    && (hasContinuation(e) ? finishedResearchTurn(e,held,original) : held.mode==='goal' || !!e.assignmentId)
    && control.executionId===e.executionId && control.custodyId===e.nativeCustodyId && control.held===true
    && [control.familyActiveInference,control.familyWaitingInference,control.familyActiveOwnerOperations,control.familyAdmittedTools,
      control.activeInference,control.waitingInference,control.activeOwnerOperations,control.admittedTools,held.pendingOwnerOperations].every(v=>v===0),
  'terminal_binding_changed')
  sameProcess(object(proof.native_process),familyProcess(before,e.workspaceRoot))
  return original
}
