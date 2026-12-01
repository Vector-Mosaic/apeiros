import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import path from 'node:path'
import { RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

const digest=(b:string)=>createHash('sha256').update(b).digest('hex')
const jsonl=(r:JsonObject[])=>r.map(v=>JSON.stringify(v)+'\n').join('')
const incarnation='feedface-b0ec-4a0f-910b-0e9c1323fc03'

/** A private bootstrap-only launch with the same native record and observation producers as a managed turn. */
export async function makeInitialTurnFixture({execution:e,before,proofDir}:{execution:ParticipantExecutionRecord;before:JsonObject;proofDir:string}) {
  const unit=before.unit as JsonObject, host=before.physical_host as JsonObject
  const thread=e.nativeThreadId!, proc=(before.processes as JsonObject[]).find(p=>p.workspace_root===e.workspaceRoot)!
  const fd=(proc.canonical_fds as JsonObject[]).find(f=>String(f.path).endsWith('-'+thread+'.jsonl'))!
  const start=Number(proc.start_unix_ms), at=(delta:number)=>new Date(start+delta).toISOString()
  const last=e.lastNativeState!, native=(last.participant ?? last) as JsonObject
  const release=path.basename(String(proc.exe).slice(0,-('/'+RELEASE_CODEX_CLI_RELATIVE_PATH).length))
  const mission=String((before as {mission_id?:string}).mission_id ?? 'mission.example.bsd.fixture1')
  const responses=[
    {type:'additional_tools',role:'developer',id:'tools',tools:[]},
    ...Array.from({length:4},(_,i)=>({type:'message',role:'developer',id:'dev-'+i,content:[{type:'input_text',text:'developer fixture'}]})),
    {type:'message',role:'user',id:'environment',content:[{type:'input_text',text:'<environment_context>local</environment_context>'}]},
    {type:'message',role:'assistant',id:'opening',content:[{type:'output_text',text:e.request.initialContextText}]},
  ]
  const item=(type:string,payload:JsonObject)=>({type,payload,timestamp:at(8)})
  const rollout:JsonObject[]=[item('session_meta',{id:thread,session_id:thread,cwd:e.workspaceRoot,cli_version:'0.169.0'}),
    ...responses.slice(0,-1).map(p=>item('response_item',p)),item('world_state',{full:true,state:{}}),
    item('turn_context',{turn_id:'auto-compact-0',cwd:e.workspaceRoot,approval_policy:'never',active_permission_profile:{id:proc.permission_profile_id}}),
    item('response_item',responses.at(-1)!)]
  const body=jsonl(rollout), originalPath=String(fd.path)
  await fs.writeFile(originalPath,body)
  const stat=await fs.stat(originalPath)
  Object.assign(fd,{bytes:stat.size,device:stat.dev,inode:stat.ino})

  const events:JsonObject[]=[]
  const emit=(method:string,phase:string,kind:string,detail:JsonObject,time:string,threadId:string|null,
    op:string|null=null,cause:number|null=null,rawId:string|null=null,target=true) => {
    const sequence=10+events.length
    events.push({incarnation,sequence,received_at:time,source_time:null,kind,phase,source_method:method,content:[],
      identity:{mission_id:mission,epoch_id:target?e.executionId:'other-epoch',root_thread_id:threadId,thread_id:threadId,
        parent_thread_id:null,turn_id:rawId?'auto-compact-0':null,item_id:rawId,operation_id:op},
      caused_by:cause===null?null:{incarnation,sequence:cause},details:detail})
    return sequence
  }
  emit('initialize','received','lifecycle',{stage:'request_dispatch'},at(-5),null,'req-1',null,null,false)
  emit('core/boundary/lifecycle','processed','lifecycle',{stage:'native_startup',state:'starting'},at(0),null)
  emit('core/boundary/lifecycle','processed','lifecycle',{stage:'native_startup',state:'ready'},at(1),null)
  const startReq=emit('thread/start','received','lifecycle',{stage:'request_dispatch'},at(2),null,'req-3')
  emit('thread/start','processed','lifecycle',{stage:'request_response'},at(3),null,'req-3',startReq)
  emit('core/worker/ownership','processed','work',{action:'registered',child_thread_id:thread,sender_thread_id:null,depth:0,status:'pending'},at(4),thread)
  const notice=emit('thread/started','received','lifecycle',{stage:'native_receipt'},at(5),thread)
  emit('thread/started','received','work',{action:'thread_started',status:'idle'},at(5),thread,null,notice)
  emit('thread/started','processed','lifecycle',{stage:'native_processing'},at(5),thread,null,notice)
  const inject=emit('thread/inject_items','received','lifecycle',{stage:'request_dispatch'},at(7),thread,'req-30')
  emit('thread/inject_items','processed','lifecycle',{stage:'request_response'},at(9),thread,'req-30',inject)
  for(const p of responses) {
    const n=emit('rawResponseItem/completed','received','lifecycle',{stage:'native_receipt'},at(9),thread,null,null,p.id)
    emit('rawResponseItem/completed','received','coverage',{reason:'unsupported_native_raw_item',count:1},at(9),thread,p.id,n,p.id)
    emit('rawResponseItem/completed','processed','lifecycle',{stage:'native_processing'},at(9),thread,null,n,p.id)
  }
  const control=emit('thread/managed/control','received','lifecycle',{stage:'request_dispatch'},String(native.observedAt),thread,'req-189')
  emit('thread/managed/control','processed','lifecycle',{stage:'request_response'},String(native.observedAt),thread,'req-189',control)
  emit('initialize','received','lifecycle',{stage:'request_dispatch'},String(native.observedAt),null,'req-1',null,null,false)
  const end=Number(events.at(-1)!.sequence), data=jsonl(events), segment={file:'segment.10.'+end+'.jsonl',
    first_sequence:10,last_sequence:end,bytes:Buffer.byteLength(data),sha256:digest(data)}
  const metadata=path.join(proofDir,'metadata')
  await fs.mkdir(metadata,{recursive:true})
  const file=(name:string,value:string)=>fs.writeFile(name,value,{mode:0o440})
  await file(path.join(metadata,segment.file),data)
  const manifest={schema_version:'rh_observation.v1',selection:{incarnation,mission_id:mission,epoch_id:null,root_thread_id:null},
    source:{origin:'live',host_id:host.nodename,release_sha:release,boot_id:host.boot_id,invocation_id:unit.InvocationID,codex_version:'0.169.0'},
    watermark:{incarnation,sequence:end},first_available_sequence:10,coverage:[{kind:'cursor_expired',reason:'diagnostic_retention',from_sequence:1,to_sequence:9}],
    segments:[segment],updated_at:native.observedAt,clean_shutdown:false}
  const manifestRaw=JSON.stringify(manifest), manifestPath=path.join(proofDir,'manifest.json')
  await file(manifestPath,manifestRaw)
  const witness:JsonObject={schema:'rh_unsubmitted_initial_turn_witness.v1',execution_id:e.executionId,native_thread_id:thread,custody_id:e.nativeCustodyId,
    manifest:{path:manifestPath,sha256:digest(manifestRaw)},segments_dir:metadata,first_segment_sequence:10,
    rollout:{path:originalPath,original_path:originalPath,sha256:digest(body),device:fd.device,inode:fd.inode,bytes:fd.bytes}}
  const witnessRaw=JSON.stringify(witness), witnessPath=path.join(proofDir,'initial-witness.json')
  await file(witnessPath,witnessRaw)
  return {witness,ref:{path:witnessPath,sha256:digest(witnessRaw)},segment,events,rollout}
}
