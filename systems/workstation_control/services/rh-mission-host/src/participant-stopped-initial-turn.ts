import { createHash } from 'node:crypto'
import { constants, promises as fs } from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual as same } from 'node:util'
import { managedInitialTurnDigest } from '../../../packages/codex-thread-core/dist/index.js'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import { participantDigest } from './participant-communications.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

type Binding = {mission_id:string; release_sha:string}
type Reader = (ref:unknown)=>Promise<Buffer>
const hash = (v:string|Buffer) => createHash('sha256').update(v).digest('hex')
function need(value:unknown, reason:string):asserts value { if (!value) throw new Error('stopped_recovery_initial_turn_'+reason) }
function obj(v:unknown):JsonObject { need(v && typeof v==='object' && !Array.isArray(v),'object'); return v as JsonObject }
function rows(v:unknown):JsonObject[] { need(Array.isArray(v),'array'); return v.map(obj) }
function str(v:unknown):string { need(typeof v==='string' && v.length && !v.includes('\0'),'text'); return v }
function num(v:unknown):number { need(typeof v==='number' && Number.isSafeInteger(v) && v>=0,'integer'); return v }
function date(v:unknown):number { const n=Date.parse(str(v)); need(Number.isFinite(n),'timestamp'); return n }
function digest(v:unknown):string { need(/^[a-f0-9]{64}$/.test(str(v)),'digest'); return v as string }
const decode = (bytes:Buffer) => new TextDecoder('utf-8',{fatal:true}).decode(bytes)
function lineObjects(bytes:Buffer):string[] {
  const contents=decode(bytes)
  need(contents.endsWith('\n'),'partial_record')
  return contents.slice(0,-1).split('\n')
}

export type InitialTurnCut = {row:JsonObject; pauseId:string; operatorStopId:string; alternatePauseId?:string; readThrough:string}

/** Retain the native receipt named by the frozen Host status. Re-reading a held
 * worker may update both observation clocks while the same admission hold remains. */
export function checkInitialTurnCut(e:ParticipantExecutionRecord,before:JsonObject,cut?:InitialTurnCut):JsonObject {
  const current=obj(e.lastNativeState), captured=cut?obj(cut.row.lastNativeState):current
  const native=obj(captured.participant ?? captured), control=obj(native.control)
  const originally=date(native.observedAt), kernel=date(before.observed_at)
  need(native.executionId===e.executionId && native.threadId===e.nativeThreadId && control.executionId===e.executionId
    && control.custodyId===e.nativeCustodyId && control.held===true && native.activeTurnId===null && native.latestTurn===null
    && originally<=kernel,'held_native')
  if (!cut) return native
  const readThrough=date(cut.readThrough), currentNative=obj(current.participant)
  const latest=date(currentNative.observedAt), acceptedPause=captured.pause_operation_id
  need(cut.row.executionId===e.executionId && cut.row.nativeThreadId===e.nativeThreadId && cut.row.nativeCustodyId===e.nativeCustodyId
    && captured.state==='parked' && captured.participant===native && acceptedPause===str(cut.pauseId)
    && str(cut.operatorStopId) && (current.pause_operation_id===acceptedPause || current.pause_operation_id===cut.operatorStopId ||
      (cut.operatorStopId===acceptedPause && cut.alternatePauseId!==undefined && current.pause_operation_id===cut.alternatePauseId))
    && originally<=latest && kernel<=readThrough && latest<=readThrough,'held_cut')
  const snapshot=(record:JsonObject)=>{
    const copy=structuredClone(record)
    delete obj(copy.participant).observedAt
    delete obj(copy.calculations).observed_at
    delete copy.pause_operation_id
    return copy
  }
  const oldPoll=obj(captured.calculations).observed_at, newPoll=obj(current.calculations).observed_at
  if (oldPoll!==undefined || newPoll!==undefined) {
    need(date(oldPoll)<=kernel && date(newPoll)<=readThrough && date(oldPoll)<=date(newPoll),'calculation_time')
  }
  need(same(snapshot(captured),snapshot(current)),'held_state_changed')
  return native
}

function source(e:ParticipantExecutionRecord, before:JsonObject, b:Binding, w:JsonObject,cut?:InitialTurnCut) {
  const thread=str(e.nativeThreadId), original=obj(w.rollout), physical=obj(before.physical_host), unit=obj(before.unit)
  need(w.schema==='rh_unsubmitted_initial_turn_witness.v1' && e.executionId===w.execution_id && thread===w.native_thread_id
    && e.nativeCustodyId===w.custody_id && str(e.nativeCustodyId) && e.request.executionId===e.executionId && e.request.mode==='turn'
    && e.request.initialInput && str(e.request.initialInput.deliveryId) && str(e.request.initialInput.text)
    && str(e.request.initialContextText) && original.path===original.original_path
    && path.isAbsolute(str(original.path)) && path.basename(str(original.path)).startsWith('rollout-')
    && str(original.path).endsWith('-'+thread+'.jsonl') && digest(original.sha256),'binding')
  const owners=rows(before.processes).flatMap(proc=>rows(proc.canonical_fds).filter(fd=>fd.path===original.path).map(fd=>({proc,fd})))
  need(owners.length===1,'rollout_owner')
  const {proc,fd}=owners[0]!, app=str(proc.exe), suffix=path.join('releases',b.release_sha,RELEASE_CODEX_CLI_RELATIVE_PATH)
  need(app.endsWith('/'+suffix) && proc.workspace_root===e.workspaceRoot && proc.ppid===Number(unit.MainPID)
    && proc.permission_profile_id===missionPermissionProfileId(b.mission_id,b.release_sha) && num(proc.start_ticks)>0 && num(proc.pid)>1
    && num(proc.start_unix_ms)>0 && num(fd.device)===original.device && num(fd.inode)>0 && fd.inode===original.inode
    && num(fd.bytes)>0 && fd.bytes===original.bytes && num(fd.fd)>=0,'native_owner')
  const native=checkInitialTurnCut(e,before,cut)
  return {execution:e.executionId,thread,custody:e.nativeCustodyId,workspace:e.workspaceRoot,mode:e.request.mode,
    profile:str(proc.permission_profile_id),pid:num(proc.pid),start_ticks:num(proc.start_ticks),start_ms:num(proc.start_unix_ms),
    fd:num(fd.fd),rollout:original,host:str(physical.nodename),boot:str(physical.boot_id),invocation:str(unit.InvocationID),
    held_at:str(native.observedAt),release:b.release_sha,mission:b.mission_id,
    initial:managedInitialTurnDigest(e.request.initialInput),opening:hash(str(e.request.initialContextText))}
}
type Source = ReturnType<typeof source>

async function readBootstrap(s:Source) {
  const file=str(s.rollout.path), size=num(s.rollout.bytes)
  need(size<=32*1024*1024 && await fs.realpath(file)===file,'rollout_path')
  const handle=await fs.open(file,constants.O_RDONLY|constants.O_NOFOLLOW)
  try {
    const st=await handle.stat()
    need(st.isFile() && st.nlink===1 && st.dev===s.rollout.device && st.ino===s.rollout.inode && st.size>=size,'rollout_file')
    const raw=Buffer.alloc(size)
    for (let pos=0;pos<size;) {
      const n=await handle.read(raw,pos,size-pos,pos)
      need(n.bytesRead>0,'rollout_truncated'); pos+=n.bytesRead
    }
    need(hash(raw)===s.rollout.sha256,'rollout_changed')
    return lineObjects(raw).map(line=>{
      const row=obj(JSON.parse(line)), p=obj(row.payload), kind=str(row.type)
      const base={kind,at:str(row.timestamp),sha256:hash(line+'\n')}
      if (kind==='session_meta') {
        need(p.id===s.thread && p.session_id===s.thread && p.cwd===s.workspace,'session')
        return {...base,thread:p.id,cwd:p.cwd,cli_version:str(p.cli_version)}
      }
      if (kind==='world_state') { need(p.full===true && obj(p.state),'world_state'); return base }
      if (kind==='turn_context') {
        need(p.turn_id==='auto-compact-0' && p.cwd===s.workspace && p.approval_policy==='never'
          && obj(p.active_permission_profile).id===s.profile,'turn_context')
        return {...base,turn:p.turn_id,cwd:p.cwd,profile:s.profile}
      }
      need(kind==='response_item','scientific_record')
      const role=str(p.role), id=str(p.id)
      if (p.type==='additional_tools') { need(role==='developer' && Array.isArray(p.tools),'developer_tools'); return {...base,role,id} }
      need(p.type==='message','scientific_item')
      const parts=rows(p.content)
      if (role==='assistant') {
        need(parts.length===1 && parts[0]!.type==='output_text' && hash(str(parts[0]!.text))===s.opening,'opening')
        return {...base,role,id,opening:s.opening}
      }
      need(parts.length>0 && parts.every(part=>part.type==='input_text' && str(part.text)),'prefix')
      if (role==='user') {
        const text=str(parts[0]!.text)
        need(parts.length===1 && text.startsWith('<environment_context>') && text.endsWith('</environment_context>')
          && text.indexOf('</environment_context>')===text.length-'</environment_context>'.length,'scientific_input')
      } else need(role==='developer','prefix_role')
      return {...base,role,id}
    })
  } finally { await handle.close() }
}

function bootstrap(rows:JsonObject[],s:Source) {
  const world=rows.findIndex(r=>r.kind==='world_state')
  need(world>=3 && rows[0]?.kind==='session_meta' && rows[0].thread===s.thread && rows[0].cwd===s.workspace
    && rows.slice(1,world-1).every(r=>r.kind==='response_item' && r.role==='developer')
    && rows[world-1]?.kind==='response_item' && rows[world-1]!.role==='user'
    && rows[world+1]?.kind==='turn_context' && rows[world+1]!.turn==='auto-compact-0'
    && rows[world+1]!.cwd===s.workspace && rows[world+1]!.profile===s.profile
    && rows[world+2]?.kind==='response_item' && rows[world+2]!.role==='assistant' && rows[world+2]!.opening===s.opening
    && rows.length===world+3 && rows.every(r=>digest(r.sha256) && date(r.at)>=s.start_ms && date(r.at)<=date(s.held_at)),'bootstrap_shape')
  const ids=rows.filter(r=>r.kind==='response_item').map(r=>str(r.id))
  need(new Set(ids).size===ids.length,'bootstrap_item_ids')
  return ids
}

const passiveRpcs=new Set(['initialize','config/read','thread/managed/control','thread/managed/commands','thread/read','thread/goal/get','thread/turns/list'])
function epoch(events:JsonObject[], s:Source, ids:string[], incarnation:string, records:JsonObject[]) {
  const requests=new Map<string,JsonObject>(), marks=new Map<string,JsonObject>(), notices=new Map<number,JsonObject>()
  const rawItems=new Set<string>(), processed=new Set<number>(), projected=new Set<number>()
  const mark=(name:string,row:JsonObject)=>{need(!marks.has(name),'duplicate_exchange');marks.set(name,row)}
  let seq=0
  for (const row of events) {
    const id=obj(row.identity), d=obj(row.details), method=str(row.source_method), stage=d.stage, n=num(row.sequence)
    need(n>seq && row.incarnation===incarnation && id.mission_id===s.mission && id.epoch_id===s.execution
      && id.parent_thread_id===null && [id.root_thread_id,id.thread_id].every(v=>v===null || v===s.thread)
      && digest(row.sha256) && date(row.received_at)>=s.start_ms,'epoch_binding'); seq=n
    const cause=row.caused_by===null?null:obj(row.caused_by)
    if (cause) need(cause.incarnation===incarnation && num(cause.sequence)<n,'causality')
    if (method==='rawResponseItem/completed' || method==='thread/started') {
      need(id.root_thread_id===s.thread && id.thread_id===s.thread,'notification_owner')
      if (method==='rawResponseItem/completed') need(id.turn_id==='auto-compact-0' && ids.includes(str(id.item_id)),'raw_science')
      else need(id.turn_id===null && id.item_id===null,'thread_started')
      if (stage==='native_receipt') {
        need(row.kind==='lifecycle' && row.phase==='received' && !cause,'native_receipt')
        notices.set(n,row)
        if (method==='rawResponseItem/completed') { const item=str(id.item_id);need(!rawItems.has(item),'duplicate_item');rawItems.add(item) }
        else mark('thread_started',row)
      } else {
        const parent=cause && notices.get(num(cause.sequence))
        need(parent && parent.source_method===method && obj(parent.identity).item_id===id.item_id,'notification_cause')
        const where=num(cause.sequence)
        if (stage==='native_processing') {
          need(row.kind==='lifecycle' && row.phase==='processed' && !processed.has(where),'native_processing'); processed.add(where)
        } else {
          need(row.phase==='received' && !projected.has(where) && (method==='thread/started'
            ? row.kind==='work' && d.action==='thread_started' && d.status==='idle'
            : row.kind==='coverage' && d.reason==='unsupported_native_raw_item' && d.count===1),'notification_projection')
          projected.add(where)
        }
      }
      continue
    }
    need(id.turn_id===null && id.item_id===null,'actual_turn')
    if (method==='core/boundary/lifecycle') {
      need(stage==='native_startup' && row.kind==='lifecycle' && row.phase==='processed' && !cause
        && (d.state==='starting' || d.state==='ready'),'startup');mark(str(d.state),row);continue
    }
    if (method==='core/worker/ownership') {
      need(row.phase==='processed' && row.kind==='work' && !cause && id.root_thread_id===s.thread && id.thread_id===s.thread
        && d.action==='registered' && d.child_thread_id===s.thread && d.sender_thread_id===null && d.depth===0 && d.status==='pending','ownership')
      mark('owner',row);continue
    }
    const creates=method==='thread/start' || method==='thread/inject_items'
    need(creates || passiveRpcs.has(method),'nonbootstrap_rpc')
    if (method==='initialize' && stage==='native_handshake') { need(row.phase==='processed' && row.kind==='lifecycle','handshake');continue }
    if (method==='thread/start') need(id.thread_id===null && id.root_thread_id===null,'start_has_owner')
    if (method.startsWith('thread/') && method!=='thread/start') need(id.thread_id===s.thread && id.root_thread_id===s.thread,'rpc_owner')
    const op=str(id.operation_id)
    if (stage==='request_dispatch') {
      need(/^req-[1-9]\d*$/.test(op) && row.kind==='lifecycle' && row.phase==='received' && !cause && !requests.has(op),'request')
      requests.set(op,row); if(creates)mark(method+'_request',row)
    } else {
      const req=requests.get(op)
      need(req && cause?.sequence===req.sequence && req.source_method===method && (row.phase==='processed' && row.kind==='lifecycle'
        && stage==='request_response' || row.phase==='rejected' && row.kind==='error' && method==='thread/turns/list' && d.code==='native_request_failed'),'response')
      requests.delete(op); if(creates)mark(method+'_response',row)
    }
  }
  const order=['starting','ready','thread/start_request','thread/start_response','owner','thread/inject_items_request','thread/inject_items_response']
    .map(k=>{const r=marks.get(k);need(r,'missing_'+k);return r})
  need(order[0]===events[0] && order.every((r,i)=>i===0 || num(order[i-1]!.sequence)<num(r.sequence))
    && marks.has('thread_started') && !requests.size && processed.size===notices.size && projected.size===notices.size
    && rawItems.size===ids.length && records.every(r=>date(r.at)>=date(order[5]!.received_at) && date(r.at)<=date(order[6]!.received_at))
    && events.some(r=>r.source_method==='thread/managed/control' && r.phase==='processed' && r.received_at===s.held_at),'epoch_incomplete')
}

function cutRefs(w:JsonObject):JsonObject[] {
  const cuts=[w,...(w.extensions===undefined?[]:rows(w.extensions))]
  return cuts.map(c=>({manifest:obj(c.manifest),segments_dir:str(c.segments_dir),first_segment_sequence:num(c.first_segment_sequence)}))
}

export async function verifyInitialTurnWitness(e:ParticipantExecutionRecord,before:JsonObject,b:Binding,w:JsonObject,readEvidence:Reader,cut?:InitialTurnCut) {
  const s=source(e,before,b,w,cut), records=await readBootstrap(s), cuts:JsonObject[]=[], events:JsonObject[]=[]
  let last=0, lastHash='', incarnation=''
  for (const c of cutRefs(w)) {
    const ref=obj(c.manifest), bytes=await readEvidence(ref)
    need(hash(bytes)===digest(ref.sha256),'manifest_digest')
    const m=obj(JSON.parse(decode(bytes))), selection=obj(m.selection), watermark=obj(m.watermark), inc=str(selection.incarnation)
    need(m.schema_version==='rh_observation.v1','manifest_schema')
    const first=num(c.first_segment_sequence), segments=rows(m.segments).filter(z=>num(z.first_sequence)>=first)
    need(!incarnation || incarnation===inc,'incarnation');incarnation=inc
    const from=last?last+1:first, previous=last
    need(segments.length && segments[0]!.first_sequence===first && (!last || first<=last) && num(m.first_available_sequence)<=first
      && rows(m.coverage).every(g=>g.kind==='cursor_expired' && g.reason==='diagnostic_retention' && num(g.to_sequence)<first),'range_gap')
    let next=first, bytesRead=0, firstAt='', firstHash='', lastAt='', overlap=!previous
    for (const z of segments) {
      const a=num(z.first_sequence), stop=num(z.last_sequence), file=str(z.file)
      need(a===next && stop>=a && file==='segment.'+a+'.'+stop+'.jsonl','segment_order');next=stop+1
      if (stop<previous) continue
      const raw=await readEvidence({path:path.join(str(c.segments_dir),file),sha256:digest(z.sha256)})
      need(raw.length===z.bytes && hash(raw)===z.sha256,'segment_digest');bytesRead+=raw.length
      let cursor=a
      for (const line of lineObjects(raw)) {
        const r=obj(JSON.parse(line)), n=cursor++
        need(r.sequence===n && r.incarnation===inc && n<=stop,'sequence_gap')
        if (n===previous) { need(lastHash===hash(line+'\n'),'overlap_changed'); overlap=true }
        if (n<from) continue
        need(n===last+1 || (!last && n===first),'row_gap')
        const id=obj(r.identity)
        if ([id.root_thread_id,id.thread_id,id.parent_thread_id].includes(s.thread)) need(id.epoch_id===s.execution,'foreign_epoch')
        if (id.epoch_id===s.execution) {
          const {sequence,received_at,kind,phase,source_method,identity,details,caused_by}=r
          events.push({incarnation:inc,sequence,received_at,kind,phase,source_method,identity,details,caused_by,sha256:hash(line+'\n')})
        }
        if (!firstAt) { firstAt=str(r.received_at); firstHash=hash(line+'\n') }
        last=n; lastAt=str(r.received_at)
        if (n===watermark.sequence)lastHash=hash(line+'\n')
      }
      need(cursor===stop+1,'partial_segment')
    }
    need(overlap && firstAt && last===watermark.sequence && next===last+1,'cut_incomplete')
    cuts.push({...c,selection,source:m.source,watermark,from,first_at:firstAt,last_at:lastAt,segments:segments.length,bytes:bytesRead,
      first_available:m.first_available_sequence,first_sha256:firstHash,terminal_sha256:lastHash})
  }
  return replayInitialTurnWitness(e,before,b,w,{schema:'rh_verified_initial_turn.v1',source:s,cuts,records,events,
    witness_sha256:participantDigest(w),epoch_count:events.length,epoch_sha256:participantDigest(events),
    native_projection_sha256:participantDigest(records),cursor_count:last-num(cuts[0]!.from)+1},cut)
}

export function replayInitialTurnWitness(e:ParticipantExecutionRecord,before:JsonObject,b:Binding,w:JsonObject,proof:JsonObject,cut?:InitialTurnCut) {
  const s=source(e,before,b,w,cut), refs=cutRefs(w), cuts=rows(proof.cuts), records=rows(proof.records), events=rows(proof.events)
  need(proof.schema==='rh_verified_initial_turn.v1' && proof.witness_sha256===participantDigest(w)
    && same(proof.source,s) && cuts.length===refs.length && cuts.length>0 && events.length>0
    && proof.epoch_count===events.length && proof.epoch_sha256===participantDigest(events)
    && proof.native_projection_sha256===participantDigest(records),'replay_binding')
  let end=0, inc=''
  for(const [i,c] of cuts.entries()) {
    const select=obj(c.selection), src=obj(c.source), wm=obj(c.watermark), ref=refs[i]!
    need(same(c.manifest,ref.manifest) && c.segments_dir===ref.segments_dir && c.first_segment_sequence===ref.first_segment_sequence
      && select.mission_id===s.mission && select.epoch_id===null && select.root_thread_id===null
      && src.release_sha===s.release && src.origin==='live' && src.host_id===s.host && src.boot_id===s.boot && src.invocation_id===s.invocation
      && src.codex_version===records[0]?.cli_version && select.incarnation===wm.incarnation && (!inc||inc===select.incarnation)
      && num(c.from)===(i?end+1:num(ref.first_segment_sequence)) && num(c.first_available)<=num(c.from)
      && num(wm.sequence)>=num(c.from) && num(c.segments)>0 && num(c.bytes)>0 && digest(c.first_sha256) && digest(c.terminal_sha256),'manifest_binding')
    inc=str(select.incarnation);end=num(wm.sequence)
  }
  need(date(cuts[0]!.first_at)<=s.start_ms && date(cuts.at(-1)!.last_at)>=date(s.held_at)
    && num(events[0]!.sequence)>=num(cuts[0]!.from) && num(events.at(-1)!.sequence)<=end
    && proof.cursor_count===end-num(cuts[0]!.from)+1,'coverage')
  epoch(events,s,bootstrap(records,s),inc,records)
  return {unsubmittedInitialTurnSha256:s.initial,proof}
}
