import { createHash } from 'node:crypto'
import { constants, promises as fs } from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { isCollectionSettled, participantRequestBindingMetadata, type ParticipantClosedNativeCustody,
  type ParticipantExecutionRecord } from './participant-state.js'
import { verifyUnloadedNativeProcess } from './participant-stopped-held-scope.js'

export type UnloadedFamilySelector = {execution_id:string; native_thread_id:string; custody_id:string; native_pid:number;
  start_ticks:number; native_evidence:{path:string;sha256:string};
  failed_scheduler?:{origin:{path:string;sha256:string}; process_exit:{path:string;sha256:string}; directions_before:{path:string;sha256:string};
    directions_after:{path:string;sha256:string}}}
type Binding = {mission_id:string; release_sha:string; workspace_root:string; runtime_dir:string; original_pause:{operation_id:string};
  contained_pending_outputs?:{status:{sha256:string}}}
const digest = (raw: Buffer|string) => createHash('sha256').update(raw).digest('hex')
function check(ok: unknown, reason: string): asserts ok { if (!ok) throw new Error('stopped_recovery_unloaded_'+reason) }
function obj(v:unknown): JsonObject {check(v && typeof v === 'object' && !Array.isArray(v),'object_invalid');return v as JsonObject}
function rows(v:unknown):JsonObject[] {check(Array.isArray(v),'census_invalid');return v.map(obj)}
function text(v:unknown):string {check(typeof v === 'string' && v.length > 0 && !v.includes('\0'),'text_invalid');return v}
function integer(v:unknown):number {check(typeof v === 'number' && Number.isSafeInteger(v) && v>=0,'integer_invalid');return v}
function utc(v:unknown):number {const n=Date.parse(text(v));check(Number.isFinite(n),'timestamp_invalid');return n}
function hash(v:unknown):string {const s=text(v);check(/^[0-9a-f]{64}$/.test(s),'digest_invalid');return s}

export function verifyUnloadedRefusal(facts:JsonObject,binding:Binding,unloaded:UnloadedFamilySelector,cut:unknown) {
  const witness=obj(facts.hold_failure), incarnation=text(witness.incarnation), id=text(witness.operation_id)
  const folder=path.join(binding.runtime_dir,'observations',incarnation)
  check(/^[0-9a-f-]{36}$/.test(incarnation) && /^req-\d+$/.test(id),'refusal_owner')
  const decode=(value:unknown)=>{
    const item=obj(value), ref=obj(item.ref), range=obj(item.range), raw=Buffer.from(text(item.row),'base64')
    const file=text(ref.path)
    check(path.dirname(file)===folder && /^segment\.\d+\.\d+\.jsonl$/.test(path.basename(file)) && hash(ref.sha256)
      && digest(raw)===hash(range.sha256) && integer(range.end_byte)-integer(range.start_byte)===raw.length,'refusal_source')
    const row=obj(JSON.parse(raw.toString('utf8'))), identity=obj(row.identity)
    check(identity.thread_id===unloaded.native_thread_id && identity.epoch_id===unloaded.execution_id && identity.mission_id===binding.mission_id
      && identity.operation_id===id && row.source_method==='thread/managed/control' && row.incarnation===incarnation,'refusal_target')
    return row
  }
  const sent=decode(witness.request), rejected=decode(witness.rejection), cause=obj(rejected.caused_by)
  check(sent.phase==='received' && obj(sent.details).stage==='request_dispatch' && rejected.phase==='rejected'
    && obj(rejected.details).code==='native_request_failed' && obj(rejected.details).actual===-32600
    && cause.sequence===sent.sequence && cause.incarnation===incarnation && integer(sent.sequence)<integer(rejected.sequence)
    && utc(sent.received_at)<=utc(rejected.received_at) && utc(rejected.received_at)<=utc(cut),'refusal_cause')
  const content=rows(rejected.content), original=obj(witness.error), err=Buffer.from(text(original.bytes_hex),'hex'), ref=obj(original.ref)
  check(content.length===1 && content[0]!.field==='error' && content[0]!.complete===true && content[0]!.incarnation===incarnation
    && content[0]!.revision===rejected.sequence && content[0]!.start_byte===0 && content[0]!.end_byte===err.length
    && content[0]!.total_bytes===err.length && err.toString('hex')===original.bytes_hex && digest(err)===hash(content[0]!.sha256)
    && ref.sha256===content[0]!.sha256 && ref.path===path.join(folder,'content.'+hash(content[0]!.content_id)+'.'+rejected.sequence+'.0-'+err.length+'.txt')
    && err.equals(Buffer.from('thread not found: '+unloaded.native_thread_id)),'refusal_text')
  return utc(sent.received_at)
}

async function verifyRefusalOriginals(facts:JsonObject) {
  const witness=obj(facts.hold_failure)
  for(const [key,value] of Object.entries({request:witness.request,rejection:witness.rejection,error:witness.error})){
    const item=obj(value),ref=obj(item.ref),filename=text(ref.path)
    check(await fs.realpath(filename)===filename,'refusal_source_path')
    const handle=await fs.open(filename,constants.O_RDONLY|constants.O_NOFOLLOW)
    try{
      const stat=await handle.stat()
      check(stat.isFile() && stat.nlink===1 && stat.size<=32*1024*1024,'refusal_source_file')
      const bytes=await handle.readFile()
      check(digest(bytes)===ref.sha256,'refusal_source_digest')
      if(key==='error')check(bytes.toString('hex')===item.bytes_hex,'refusal_source_content')
      else {
        const range=obj(item.range)
        check(bytes.subarray(integer(range.start_byte),integer(range.end_byte)).toString('base64')===item.row,'refusal_source_row')
      }
    } finally {await handle.close()}
  }
}

export function verifyUnloadedLifecycle(member:JsonObject, objective:string, first:number, denied:number) {
  const records=rows(member.records), source=obj(member.rollout), root=member.parent_thread_id===null
  const turns=new Map<string,boolean>(), calls=new Map<string,{turn:string;kind:string;done:boolean}>()
  const commands:JsonObject[]=[], spawned=new Set<string>(), goals:string[]=[]
  const firstRecord=records[0]
  check(firstRecord?.type==='session_meta' && firstRecord.start_byte===0 && firstRecord.thread_id===member.thread_id
    && firstRecord.parent_thread_id===member.parent_thread_id,'session_origin')
  let end=0
  for(const [i,r] of records.entries()){
    const start=integer(r.start_byte), stop=integer(r.end_byte)
    check(start>=end && stop>start && stop<=integer(source.bytes) && hash(r.sha256),'original_range')
    end=stop
    if(i===0) continue
    check(utc(r.at)>=first && utc(r.at)<=denied,'event_outside_incarnation')
    const kind=text(r.type)
    if(kind==='thread_goal_updated'){
      check(root && r.thread_id===member.thread_id && r.objective_sha256===digest(objective),'goal_changed')
      goals.push(text(r.goal_status));continue
    }
    const turn=text(r.turn_id)
    if(kind==='task_started'){check(!turns.has(turn),'duplicate_turn');turns.set(turn,false);continue}
    check(turns.get(turn)===false,'turn_unknown_or_closed')
    if(kind==='turn_aborted'||kind==='task_complete'){
      check(kind!=='turn_aborted'||r.reason==='interrupted','unexpected_turn_disposition')
      turns.set(turn,true);continue
    }
    if(kind==='CommandExecution'){
      check((r.status==='completed'||r.status==='failed') && typeof r.exit_code==='number' && Number.isSafeInteger(r.exit_code)
        && text(r.item_id) && (r.process_id===null || typeof r.process_id==='string'),'nonterminal_command')
      commands.push(r);continue
    }
    if(kind==='DynamicToolCall'){
      check((r.status==='completed' && r.success===true)||(r.status==='failed' && r.success===false),'uncertain_tool_effect')
      text(r.tool);text(r.item_id);continue
    }
    if(kind==='SubAgentActivity'){
      check(r.kind==='started' && !spawned.has(text(r.child_thread_id)),'unsettled_helper_activity')
      spawned.add(text(r.child_thread_id));continue
    }
    const id=text(r.call_id)
    if(kind==='function_call'||kind==='custom_tool_call'){
      check(!calls.has(id) && text(r.name),'duplicate_tool_call')
      calls.set(id,{turn,kind,done:false});continue
    }
    const call=calls.get(id)
    check(call && !call.done && call.turn===turn && kind===call.kind+'_output' && r.terminal===true,'incomplete_tool_output')
    call.done=true
  }
  check(same(member.current_turns,[...turns.keys()].sort()) && [...turns.values()].every(done=>done)
    && [...calls.values()].every(call=>call.done) && new Set(commands.map(c=>c.item_id)).size===commands.length,'unfinished_work')
  if(root) check(turns.size>0 && goals.length>=2 && goals[0]==='active' && goals.at(-1)==='paused','final_goal_missing')
  else check(goals.length===0,'unexpected_helper_goal')
  return {spawned,commands}
}

/** Project protocol lifecycle from its producer lines. Other conversation items are never interpreted or retained. */
function projectLine(line:Buffer,start:number,member:JsonObject,epoch:number,meta:number,turns:Set<string>):JsonObject|undefined {
  let kind='session_meta'
  if(start){
    const header=line.subarray(0,320).toString('utf8'), top=/^\{"timestamp":"([^"]+)",(?:"ordinal":\d+,)?"type":"([^"]+)"/.exec(header)
    if(!top || !['event_msg','response_item'].includes(top[2]!) || utc(top[1])<Math.max(epoch,meta))return undefined
    kind=/"payload":\{"type":"([^"]+)"/.exec(header)?.[1] ?? ''
    if(!['thread_goal_updated','task_started','task_complete','turn_aborted','item_completed','custom_tool_call','custom_tool_call_output','function_call','function_call_output'].includes(kind))return undefined
    if(kind==='item_completed' && !/"item":\{"type":"(CommandExecution|DynamicToolCall|SubAgentActivity)"/.test(line.subarray(0,800).toString('utf8')))return undefined
  }
  const original=obj(JSON.parse(line.toString('utf8'))), p=obj(original.payload)
  const r:JsonObject={start_byte:start,end_byte:start+line.length,sha256:digest(line),type:kind,at:original.timestamp}
  if(!start){
    check(original.type==='session_meta','session_meta_missing')
    return {...r,thread_id:p.id,parent_thread_id:p.parent_thread_id ?? null}
  }
  if(kind==='thread_goal_updated'){
    const goal=obj(p.goal)
    if(p.threadId!==member.thread_id || goal.threadId!==member.thread_id)return undefined
    return {...r,thread_id:p.threadId,goal_status:goal.status,objective_sha256:digest(text(goal.objective))}
  }
  if(kind==='task_started'){turns.add(text(p.turn_id));return {...r,turn_id:p.turn_id}}
  if(kind==='task_complete'||kind==='turn_aborted'){
    if(!turns.has(text(p.turn_id)))return undefined
    return {...r,turn_id:p.turn_id,...(kind==='turn_aborted'?{reason:p.reason ?? null}:{})}
  }
  if(kind==='item_completed'){
    if(p.thread_id!==member.thread_id || !turns.has(text(p.turn_id)))return undefined
    const item=obj(p.item), event={...r,type:item.type,turn_id:p.turn_id,item_id:item.id}
    if(item.type==='CommandExecution')return {...event,process_id:item.process_id ?? null,status:item.status,exit_code:item.exit_code ?? null}
    if(item.type==='DynamicToolCall')return {...event,tool:item.tool,status:item.status,success:item.success}
    if(item.type==='SubAgentActivity')return {...event,kind:item.kind,child_thread_id:item.agent_thread_id}
    return undefined
  }
  const turn=p.internal_chat_message_metadata_passthrough && obj(p.internal_chat_message_metadata_passthrough).turn_id
  if(typeof turn!=='string' || !turns.has(turn) || !p.call_id)return undefined
  const call={...r,turn_id:turn,call_id:p.call_id}
  if(!kind.endsWith('_output'))return {...call,name:p.name}
  const first=Array.isArray(p.output)?p.output[0]:undefined
  const head=typeof p.output==='string'?p.output:typeof first?.text==='string'?first.text:''
  return {...call,terminal:kind==='function_call_output'||head.startsWith('Script completed')||head.startsWith('Script failed')}
}

/** Re-read the frozen original prefix. The native unarchive owner may move this same inode back to sessions. */
export async function verifyUnloadedRollout(member:JsonObject, binding:Binding, epoch:number) {
  const original=obj(member.rollout), name=path.basename(text(original.path)), id=text(member.thread_id)
  const date=/^rollout-(\d{4})-(\d\d)-(\d\d)T/.exec(name)
  check(date && name.endsWith('-'+id+'.jsonl'),'rollout_name')
  const home=path.join(path.dirname(path.dirname(binding.runtime_dir)),'codex-home')
  const locations=[path.join(home,'archived_sessions',name),path.join(home,'sessions',date[1]!,date[2]!,date[3]!,name)]
  check(locations.includes(text(original.path)),'rollout_owner')
  const paths=await Promise.all(locations.map(async p=>{
    try {return (await fs.realpath(p))===p ? p : null}
    catch(error){if((error as NodeJS.ErrnoException).code==='ENOENT')return null;throw error}
  }))
  const existing=paths.filter((s):s is string=>s!==null)
  check(existing.length===1,'rollout_ambiguous')
  const handle=await fs.open(existing[0]!,constants.O_RDONLY|constants.O_NOFOLLOW)
  try{
    const stat=await handle.stat(), bytes=integer(original.bytes)
    check(stat.isFile() && stat.nlink===1 && stat.dev===original.device && stat.ino===original.inode
      && bytes>0 && stat.size>=bytes,'rollout_changed')
    const full=createHash('sha256'), records=rows(member.records), turns=new Set<string>()
    let position=0, idx=0, rest:Buffer=Buffer.alloc(0)
    const meta=member.parent_thread_id===null ? 0 : utc(records[0]!.at)
    for await(const raw of handle.createReadStream({start:0,end:bytes-1,autoClose:false})){
      const chunk=Buffer.from(raw)
      full.update(chunk)
      const current=rest.length?Buffer.concat([rest,chunk]):chunk
      let off=0, end:number
      while((end=current.indexOf(10,off))!==-1){
        const line=current.subarray(off,end+1), projected=projectLine(line,position,member,epoch,meta,turns)
        if(projected){check(same(projected,records[idx]),'rollout_semantics');idx++}
        position+=line.length;off=end+1
      }
      rest=current.subarray(off)
    }
    check(!rest.length && position===bytes && full.digest('hex')===hash(original.sha256) && idx===records.length,'rollout_source_digest')
  } finally {await handle.close()}
}

export async function unloadedNativeFamily(execution:ParticipantExecutionRecord,row:JsonObject,binding:Binding,selector:UnloadedFamilySelector,
  before:JsonObject,physical:JsonObject,raw:Buffer,failure:JsonObject,readOriginals:boolean){
  const facts=obj(JSON.parse(raw.toString('utf8'))), expected={mission_id:binding.mission_id,release_sha:binding.release_sha,workspace_root:binding.workspace_root}
  check(digest(raw)===selector.native_evidence.sha256 && facts.schema_version==='workstation_control.unloaded_native_family.v1'
    && same(facts.binding,expected) && facts.status_sha256===binding.contained_pending_outputs?.status.sha256
    && facts.original_pause_id===binding.original_pause.operation_id && facts.execution_id===selector.execution_id
    && facts.native_thread_id===selector.native_thread_id && facts.custody_id===selector.custody_id
    && facts.native_pid===selector.native_pid && facts.start_ticks===selector.start_ticks,'evidence_binding')
  check(execution.executionId===selector.execution_id && execution.nativeThreadId===selector.native_thread_id && execution.nativeCustodyId===selector.custody_id
    && failure.execution_id===execution.executionId && failure.site==='hold_native' && failure.phase==='suspending'
    && failure.outcome==='unresolved' && failure.error_class==='JsonRpcResponseError' && execution.phase==='suspending'
    && execution.request.mode==='goal' && execution.continuation===undefined && row.continuation===undefined
    && row.phase===execution.phase && execution.nativeHelpers && !execution.closedNativeCustodies[selector.custody_id]
    && same(row.failure,execution.failure) && same(row.lastNativeState,execution.lastNativeState)
    && same(row.requestBindingMetadata,participantRequestBindingMetadata(execution.request)), 'participant_changed')
  for(const k of ['executionId','participantId','nativeThreadId','nativeCustodyId','workspaceRoot','assignmentId','responsibilityId','launchId','dispatchId','role'] as const) {
    check(row[k]===execution[k],'dispatch_changed')
  }
  const last=obj(execution.lastNativeState), control=obj(last.control)
  check(last.threadId===selector.native_thread_id && control.executionId===execution.executionId && control.custodyId===selector.custody_id
    && last.mode==='goal' && last.lifecycle==='active' && last.commandCoverage==='connection_lifetime' && last.pendingOwnerOperations===0
    && same(last.uncertainInputs,[]) && same(last.readErrors,[]) && control.helpersCoverage==='current_family_incarnation'
    && ['admittedTools','activeInference','activeOwnerOperations','familyAdmittedTools','familyActiveInference','familyActiveOwnerOperations'].every(k=>control[k]===0)
    && same(row.pending_native_output_collections,[]) && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled),'original_state')
  const process=verifyUnloadedNativeProcess(before,execution,binding,selector)
  const holder=rows(before.processes).find(p=>p.pid===selector.native_pid)!, start=integer(holder.start_unix_ms)
  const denied=verifyUnloadedRefusal(facts,binding,selector,before.observed_at), members=rows(facts.members), byId=new Map(members.map(m=>[text(m.thread_id),m]))
  check(members.length===byId.size && physical.basis==='verified_service_cgroup_closure' && hash(physical.evidence_sha256)
    && utc(physical.observed_at)>=utc(before.observed_at) && utc(last.observedAt)>=start && utc(last.observedAt)<denied,'physical_cut')
  const roots=members.filter(m=>m.parent_thread_id===null)
  check(roots.length===1 && roots[0]!.thread_id===execution.nativeThreadId && roots[0]!.custody_id===execution.nativeCustodyId,'root_mismatch')
  const spawned=new Map<string,string>(), learned:JsonObject[]=[]
  for(const member of members){
    const data=verifyUnloadedLifecycle(member,execution.request.objective,start,denied)
    for(const child of data.spawned){check(!spawned.has(child),'ambiguous_parent');spawned.set(child,text(member.thread_id))}
    learned.push(...data.commands.map(c=>({thread_id:member.thread_id,...c})))
  }
  const helpers:ParticipantClosedNativeCustody[]=[]
  const closure=(thread:string,custody:string):ParticipantClosedNativeCustody=>({executionId:execution.executionId,nativeThreadId:thread,custodyId:custody,
    closedAt:text(physical.observed_at),finalCommandSequence:null,commands:[],lostSession:{basis:'physical_process_exit',evidenceSha256:hash(physical.evidence_sha256)}})
  for(const [id,h] of Object.entries(execution.nativeHelpers)){
    const m=byId.get(id)
    check(m && m.custody_id===h.nativeCustodyId && m.parent_thread_id===h.parentThreadId && h.nativeThreadId===id
      && Object.values(h.nativeCodeModeCollections).every(isCollectionSettled),'helper_custody')
    if(!h.closedNativeCustodies[h.nativeCustodyId])helpers.push(closure(id,h.nativeCustodyId))
  }
  for(const [id,member] of byId) if(id!==selector.native_thread_id){
    check(byId.has(text(member.parent_thread_id)) && (execution.nativeHelpers[id] || (member.custody_id===null && spawned.get(id)===member.parent_thread_id
      && Array.isArray(member.current_turns) && member.current_turns.length>0)),'unreported_helper')
  }
  for(const [id,parent] of spawned)check(byId.get(id)?.parent_thread_id===parent,'spawned_helper_missing')
  if(readOriginals)await Promise.all([verifyRefusalOriginals(facts),...members.map(m=>verifyUnloadedRollout(m,binding,start))])
  return {closed:closure(selector.native_thread_id,selector.custody_id),helpers:helpers.sort((a,b)=>a.nativeThreadId.localeCompare(b.nativeThreadId)),
    proof:{basis:'native_family_unloaded_before_verified_service_exit',process,physical_closure:physical,evidence_sha256:selector.native_evidence.sha256,
      original_commands:learned,unacknowledged_terminal_helpers:members.filter(m=>m.custody_id===null).map(m=>m.thread_id).sort()}}
}
