import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantOperationCustody } from './participant-results.js'
import { isCollectionSettled, participantRequestBindingMetadata, type ParticipantClosedNativeCustody, type ParticipantExecutionRecord } from './participant-state.js'
import { verifyUnloadedNativeProcess } from './participant-stopped-held-scope.js'
import { verifyUnloadedLifecycle, verifyUnloadedRollout, type UnloadedFamilySelector } from './participant-stopped-unloaded.js'

type Binding = {mission_id:string; release_sha:string; workspace_root:string; runtime_dir:string; original_pause:{operation_id:string}}
const sha = (input:Buffer|string) => createHash('sha256').update(input).digest('hex')
function check(value:unknown, reason:string): asserts value { if (!value) throw new Error('stopped_recovery_failed_helper_'+reason) }
function object(value:unknown):JsonObject {check(value && typeof value==='object' && !Array.isArray(value),'invalid_record');return value as JsonObject}
function rows(value:unknown):JsonObject[] {check(Array.isArray(value),'invalid_inventory');return value.map(object)}
function text(value:unknown):string {check(typeof value==='string' && value.length>0 && !value.includes('\0'),'invalid_text');return value}
function time(value:unknown):number {const t=Date.parse(text(value));check(Number.isFinite(t),'invalid_time');return t}
function sealedJSON(encoded:unknown, digest:unknown):unknown {
  const exact=text(encoded), bytes=Buffer.from(exact,'base64')
  check(bytes.toString('base64')===exact && sha(bytes)===digest,'sealed_source_changed')
  return JSON.parse(bytes.toString('utf8'))
}

type Witness = {row:JsonObject; ref:JsonObject; range:JsonObject; raw:Buffer}
function decodeWitness(value:JsonObject, folder:string, incarnation:string):Witness {
  const ref=object(value.ref), range=object(value.range), raw=Buffer.from(text(value.row),'base64'), row=object(JSON.parse(raw.toString('utf8')))
  const filename=text(ref.path), start=range.start_byte, end=range.end_byte
  check(path.dirname(filename)===folder && /^segment\.\d+\.\d+\.jsonl$/.test(path.basename(filename)) && /^[0-9a-f]{64}$/.test(text(ref.sha256))
    && typeof start==='number' && Number.isSafeInteger(start) && start>=0 && typeof end==='number' && Number.isSafeInteger(end)
    && end-start===raw.length && sha(raw)===range.sha256 && raw.toString('base64')===value.row && row.sequence===value.sequence
    && Number.isSafeInteger(row.sequence) && row.incarnation===incarnation,'observation_source_changed')
  return {row,ref,range,raw}
}

async function verifySegments(witnesses:Witness[]) {
  const groups = new Map<string,Witness[]>()
  for (const w of witnesses) {const f=text(w.ref.path);const group=groups.get(f)??[];group.push(w);groups.set(f,group)}
  for (const [file,group] of groups) {
    check(await fs.realpath(file)===file,'segment_path_changed')
    const handle=await fs.open(file, 'r')
    try {
      const st=await handle.stat()
      check(st.isFile() && st.nlink===1 && st.size>0 && st.size<=32*1024*1024,'segment_identity_changed')
      const raw=await handle.readFile(), digest=sha(raw)
      check(raw.length===st.size && group.every(w=>w.ref.sha256===digest
        && raw.subarray(Number(w.range.start_byte),Number(w.range.end_byte)).equals(w.raw)),'segment_content_changed')
    } finally {await handle.close()}
  }
}

export function verifyFailedHelperCall(observations:JsonObject[],origin:JsonObject,binding:Binding,selector:UnloadedFamilySelector) {
  const incarnation=text(origin.incarnation), thread=text(origin.affected_helper), call=text(origin.failed_call)
  check(/^[a-f\d-]{36}$/.test(incarnation) && thread!==selector.native_thread_id && new Set(observations.map(v=>v.sequence)).size===observations.length,
    'observation_inventory_changed')
  for (const row of observations) {
    const id=object(row.identity)
    check(row.incarnation===incarnation && id.epoch_id===selector.execution_id && id.mission_id===binding.mission_id
      && id.root_thread_id===selector.native_thread_id,'wrong_original_execution')
  }
  const selected=observations.filter(r=>object(r.identity).thread_id===thread && object(r.identity).operation_id===call)
  const one=(items:JsonObject[])=>{check(items.length===1,'call_evidence_ambiguous');return items[0]!}
  const sent=one(selected.filter(r=>r.source_method==='item/tool/call' && r.phase==='received' && object(r.details).stage==='native_receipt'))
  const bySent=(r:JsonObject)=>r.caused_by!==null && same(r.caused_by,{incarnation,sequence:sent.sequence})
  const requested=one(selected.filter(r=>bySent(r) && r.source_method==='item/tool/call' && object(r.details).status==='requested'))
  const rejected=one(selected.filter(r=>bySent(r) && r.source_method==='item/tool/call' && r.phase==='rejected'))
  const reply=one(selected.filter(r=>bySent(r) && r.source_method==='core/dynamic_tool/response' && r.phase==='processed'))
  const terminal=one(selected.filter(r=>r.source_method==='item/completed' && object(r.identity).item_id===call))
  const fence=one(observations.filter(r=>bySent(r) && r.source_method==='core/boundary/lifecycle' && r.phase==='processed'
    && object(r.details).stage==='containment' && object(r.details).state==='started'))
  const identity=object(sent.identity),tool=text(object(requested.details).tool_name)
  check(identity.parent_thread_id===selector.native_thread_id && typeof identity.turn_id==='string'
    && [requested,rejected,reply,terminal].every(r=>object(r.identity).turn_id===identity.turn_id)
    && tool==='rh_mission_message' && object(rejected.details).code==='dynamic_tool_handler_failed' && object(rejected.details).containment===true
    && object(reply.details).tool_name===tool && object(reply.details).success===false && object(terminal.details).tool_name===tool
    && object(terminal.details).status==='failed' && object(terminal.details).success===false && object(fence.identity).thread_id===selector.native_thread_id
    && Number(sent.sequence)<Number(rejected.sequence) && Number(rejected.sequence)<Number(fence.sequence)
    && Number(fence.sequence)<Number(terminal.sequence),'call_causality_changed')
  return {caller:thread,call,turn:text(identity.turn_id),tool,received_sequence:sent.sequence,rejected_sequence:rejected.sequence}
}

const originalStack = [
  ['participant-host', "throw new Error('Native helper family has no current exact member census');"],
  ['participant-host', 'await this.reconcileHelperCustody(executionId);'],
  ['codex-thread-core/boundary', 'return coerceDynamicToolResult(await dynamicToolHandler(call, context));'],
] as const
async function beforeDispatchStack(failure:JsonObject, release:string, readFiles:boolean) {
  const locations=rows(failure.source_locations)
  check(failure.error_class==='Error' && failure.outcome==='unresolved' && locations.length===originalStack.length,'scheduler_cause_changed')
  for (const [i,[module,expected]] of originalStack.entries()) {
    const frame=locations[i]!
    check(frame.module===module && Number.isSafeInteger(frame.line) && Number(frame.line)>0,'source_frame_changed')
    if (readFiles) {
      const file=path.join(release,module==='participant-host'?'systems/workstation_control/services/rh-mission-host/dist/participant-host.js'
        :'systems/workstation_control/packages/codex-thread-core/dist/boundary.js')
      check(await fs.realpath(file)===file,'source_frame_changed')
      const stat=await fs.stat(file)
      check(stat.isFile() && stat.uid===0 && !(stat.mode&0o022) && stat.size<32*1024*1024
        && (await fs.readFile(file,'utf8')).split('\n')[Number(frame.line)-1]?.trim()===expected,'source_frame_changed')
    }
  }
}

/** The exit occurred before the later idle app server was observed. Read the
 * actual committed exit record while available and keep it in the child receipt. */
export async function readOriginalExitRow(exit:JsonObject, folder:string) {
  const e=object(exit.native_process_close),ref=object(e.ref),range=object(e.range),file=text(ref.path)
  check(path.dirname(file)===folder && /^segment\.\d+\.\d+\.jsonl$/.test(path.basename(file))
    && await fs.realpath(file)===file,'exit_segment_changed')
  const stat=await fs.stat(file)
  check(stat.isFile() && stat.nlink===1 && stat.size<=32*1024*1024,'exit_segment_changed')
  const bytes=await fs.readFile(file)
  check(sha(bytes)===ref.sha256,'exit_segment_changed')
  return bytes.subarray(Number(range.start_byte),Number(range.end_byte)).toString('base64')
}

export async function failedHelperFamily(execution:ParticipantExecutionRecord,row:JsonObject,binding:Binding,selector:UnloadedFamilySelector,
  before:JsonObject,physical:JsonObject,membersBytes:Buffer,failure:JsonObject,sources:JsonObject,operations:ParticipantOperationCustody,readOriginals:boolean) {
  const selected=selector.failed_scheduler
  check(selected && sha(membersBytes)===selector.native_evidence.sha256,'selector_changed')
  const origin=object(sealedJSON(sources.origin,selected.origin.sha256)),exit=object(sealedJSON(sources.exit,selected.process_exit.sha256))
  const membersDoc=object(JSON.parse(membersBytes.toString('utf8'))),members=rows(membersDoc.members)
  const root=selector.native_thread_id,id=selector.execution_id,incarnation=text(origin.incarnation)
  check(origin.mission_id===binding.mission_id && origin.original_pause===binding.original_pause.operation_id && origin.root_execution===id
    && origin.root_thread===root && membersDoc.original_pause===origin.original_pause && membersDoc.source_release===binding.release_sha
    && membersDoc.incarnation===incarnation && same(membersDoc.unavailable,{}) && exit.root_execution_id===id && exit.root_thread===root
    && origin.invocation===object(before.unit).InvocationID && exit.original_invocation===origin.invocation,'source_binding_changed')
  check(execution.executionId===id && execution.nativeThreadId===root && execution.nativeCustodyId===selector.custody_id
    && execution.phase==='suspending' && row.phase===execution.phase && execution.nativeHelpers && execution.request.mode==='goal'
    && execution.continuation===undefined && row.continuation===undefined
    && !execution.closedNativeCustodies[selector.custody_id] && failure.execution_id===id && failure.site==='hold_native'
    && failure.phase==='suspending' && failure.outcome==='unresolved' && failure.error_class==='Error'
    && same(row.requestBindingMetadata,participantRequestBindingMetadata(execution.request)) && same(row.lastNativeState,execution.lastNativeState)
    && same(row.failure,execution.failure) && same(row.pending_native_output_collections,[]) && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled),
    'retained_owner_changed')
  for (const k of ['executionId','participantId','nativeThreadId','nativeCustodyId','workspaceRoot','role','assignmentId','responsibilityId','dispatchId',
    'launchId','dispatchRequest','formalGrant','originalOperationId','disposition'] as const) check(same(row[k],execution[k]),'dispatch_binding_changed')
  const native=object(execution.lastNativeState), control=object(native.control)
  check(native.threadId===root && native.executionId===id && native.mode==='goal' && native.lifecycle==='active' && native.freshness==='fresh'
    && native.commandCoverage==='connection_lifetime' && native.activeTurnId===null && native.pendingOwnerOperations===0
    && same(native.readErrors,[]) && same(native.uncertainInputs,[]) && same(native.internalHelpers,[])
    && control.custodyId===selector.custody_id && control.executionId===id && control.held===false && control.commandSequence===0
    && control.helpersCoverage==='current_family_incarnation' && same(control.helperMembers,[]) && same(control.admittedToolCalls,[])
    && same(control.unresolvedCodeModeExecutions,[]) && ['admittedTools','activeOwnerOperations','activeInference','familyAdmittedTools',
      'familyActiveOwnerOperations','familyActiveInference'].every(k=>control[k]===0),'initial_native_observation_changed')
  const procs=rows(before.processes),host=procs.find(proc=>proc.pid===Number(object(before.unit).MainPID))
  check(host && object(membersDoc.epoch_source).pid===host.pid && object(membersDoc.epoch_source).start_ticks===host.start_ticks
    && time(membersDoc.service_epoch_start)===host.start_unix_ms && origin.invocation===object(before.unit).InvocationID
    && physical.basis==='verified_service_cgroup_closure' && /^[a-f0-9]{64}$/.test(text(physical.evidence_sha256))
    && time(physical.observed_at)>=time(before.observed_at),'host_epoch_changed')
  const currentProcess=verifyUnloadedNativeProcess(before,execution,binding,selector,'absent')
  const latest=object(exit.replacement_process),later=procs.find(v=>v.pid===selector.native_pid)
  check(later && latest.pid===selector.native_pid && latest.start_ticks===selector.start_ticks && latest.start_unix_ms===later.start_unix_ms
    && latest.workspace_root===execution.workspaceRoot,'replacement_process_changed')

  const folder=path.join(binding.runtime_dir,'observations',incarnation)
  const originalRows=rows(sealedJSON(sources.events,object(origin.event_row_witness).sha256)).map(w=>decodeWitness(w,folder,incarnation))
  const exitCut=object(exit.native_process_close),exitWitness=decodeWitness({...exitCut,row:sources.exit_row},folder,incarnation),exited=exitWitness.row
  const retained=object(origin.observation_manifest), manifest=object(sealedJSON(sources.manifest,retained.sha256))
  const selection=object(manifest.selection), source=object(manifest.source), segments=rows(manifest.segments)
  check(same(object(exit.observation_manifest),{path:retained.retained,sha256:retained.sha256})
    && selection.incarnation===incarnation && selection.mission_id===binding.mission_id && source.origin==='live'
    && source.invocation_id===origin.invocation && source.release_sha===binding.release_sha
    && source.boot_id===object(before.physical_host).boot_id && same(manifest.watermark,retained.watermark)
    && [...originalRows,exitWitness].every(w=>segments.some(s=>s.file===path.basename(text(w.ref.path)) && s.sha256===w.ref.sha256
      && Number(s.first_sequence)<=Number(w.row.sequence) && Number(w.row.sequence)<=Number(s.last_sequence)
      && Number(w.range.end_byte)<=Number(s.bytes))), 'observation_manifest_changed')
  const idAtExit=object(exited.identity),detail=object(exited.details)
  check(idAtExit.epoch_id===id && idAtExit.mission_id===binding.mission_id && exited.source_method==='core/native_process/close' && exited.phase==='received'
    && detail.stage==='native_process_exit' && detail.state==='exited' && same(JSON.parse(text(detail.reason)),{exit_code:0,signal:null,intentional:false})
    && time(exited.received_at)<=time(before.observed_at) && exit.original_pid_currently_absent===true,'original_process_exit_changed')
  if (readOriginals) await verifySegments([...originalRows,exitWitness])
  const events=originalRows.map(w=>w.row), call=verifyFailedHelperCall(events,origin,binding,selector)
  const journal=rows(origin.journal),sched=journal.filter(j=>object(j.message).subsystem==='participant_run'
    && object(j.message).operation_id===binding.original_pause.operation_id && j.invocation===origin.invocation && object(j.message).status==='error')
  check(sched.length===1 && path.basename(text(host.cwd))===binding.release_sha,'scheduler_original_missing')
  await beforeDispatchStack(object(object(sched[0]!.message).failure),text(host.cwd),readOriginals)
  const originalCallId=sha(id+'\0'+call.caller+'\0'+call.call)
  const admission=await operations.readIfAdmitted(originalCallId,{participantId:execution.participantId,executionId:id,nativeThreadId:call.caller})
  check(admission===null,'failed_call_has_owner_admission')

  const byThread=new Map(members.map(m=>[text(m.thread_id),m])), spawns=new Map<string,string>()
  const registered=events.filter(r=>r.source_method==='core/worker/ownership' && r.phase==='processed' && object(r.details).action==='registered')
  const logs=rows(object(exit.original_native_log_owner).rows), owners=new Set(logs.map(l=>text(l.process_uuid)))
  const origPid=/^pid:([1-9]\d*):[0-9a-f-]{36}$/.exec(text(logs[0]?.process_uuid))
  check(owners.size===1 && origPid && Number(origPid[1])!==selector.native_pid
    && same(logs.map(l=>l.thread_id).sort(),[...byThread.keys()].sort()) && byThread.size===members.length
    && byThread.get(root)?.parent_thread_id===null && byThread.get(root)?.custody_id===selector.custody_id
    && registered.length===members.length-1 && new Set(registered.map(r=>object(r.identity).thread_id)).size===registered.length,'archived_members_changed')
  const archived=events.filter(r=>r.source_method==='thread/archived' && r.phase==='received')
  check(same(archived.map(r=>object(r.identity).thread_id).sort(),[...byThread.keys()].sort())
    && archived.every(r=>Number(r.sequence)<Number(exited.sequence)) && time(native.observedAt)<time(archived[0]!.received_at),'original_archive_changed')
  const capturedCommands:JsonObject[]=[], unbound:string[]=[],helpers:ParticipantClosedNativeCustody[]=[]
  const closure=(thread:string,custodyId:string):ParticipantClosedNativeCustody=>({executionId:id,nativeThreadId:thread,custodyId,
    closedAt:text(physical.observed_at),finalCommandSequence:null,commands:[],lostSession:{basis:'physical_process_exit',evidenceSha256:text(physical.evidence_sha256)}})
  for (const [thread,member] of byThread) {
    const {spawned,commands}=verifyUnloadedLifecycle(member,execution.request.objective,Number(host.start_unix_ms),time(exited.received_at))
    for (const child of spawned) {check(!spawns.has(child),'ambiguous_spawn');spawns.set(child,thread)}
    capturedCommands.push(...commands.map(c=>({thread_id:thread,...c})))
    if (!readOriginals) continue
    await verifyUnloadedRollout(member,binding,Number(host.start_unix_ms))
  }
  check(spawns.size===members.length-1 && [...spawns].every(([child,parent])=>byThread.get(child)?.parent_thread_id===parent)
    && registered.every(r=>spawns.get(text(object(r.identity).thread_id))===object(r.identity).parent_thread_id)
    && byThread.has(call.caller) && rows(byThread.get(call.caller)!.records).some(r=>r.type==='DynamicToolCall' && r.tool===call.tool
      && r.item_id===call.call && r.turn_id===call.turn && r.status==='failed' && r.success===false),'native_caller_changed')
  for (const [thread,m] of Object.entries(execution.nativeHelpers)) {
    check(m.nativeThreadId===thread && Object.values(m.nativeCodeModeCollections).every(isCollectionSettled),'helper_output_unsettled')
    const previous=m.closedNativeCustodies[m.nativeCustodyId],member=byThread.get(thread)
    if (previous) {
      check(!member && previous.nativeThreadId===thread && previous.executionId===id && previous.custodyId===m.nativeCustodyId,'history_changed')
    } else {
      check(member && m.parentThreadId===member.parent_thread_id && m.nativeCustodyId===member.custody_id,'registered_helper_missing')
      helpers.push(closure(thread,m.nativeCustodyId))
    }
  }
  for (const [thread,m] of byThread) if (thread!==root && !execution.nativeHelpers[thread]) {
    check(m.custody_id===null && Array.isArray(m.current_turns) && m.current_turns.length>0,'unbound_helper_custody_changed')
    unbound.push(thread)
  }
  check(helpers.some(h=>h.nativeThreadId===call.caller),'caller_registration_missing')
  return {closed:closure(root,selector.custody_id),helpers:helpers.sort((a,b)=>a.nativeThreadId.localeCompare(b.nativeThreadId)),
    proof:{basis:'original_process_exited_after_failed_helper_dispatch',failed_call:call,original_operation_id:originalCallId,
      original_process:logs[0]!.process_uuid,original_exit_sequence:exited.sequence,original_exit_time:exited.received_at,
      original_commands:capturedCommands,native_only_threads:unbound.sort(),later_process:currentProcess,physical_closure:physical}}
}
