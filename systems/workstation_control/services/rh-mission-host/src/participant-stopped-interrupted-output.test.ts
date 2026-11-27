import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import { verifyInterruptedOutputOriginal } from './participant-stopped-interrupted-output.js'

const hash = (v:string|Buffer) => createHash('sha256').update(v).digest('hex')
const programs = [
  `// @exec: {"yield_time_ms": 1000}
const dir="fixtures/";
const p=JSON.parse((await tools.exec_command({cmd:"cat "+dir+"candidate.json",max_output_tokens:6500})).output);
const ids=p.supporting_refs.map(x=>x.id+"@"+x.revision);
for(;;){const raw=await tools.rh_mission_research_read({mode:"retrieve",selection:{mode:"read",ids:ids.slice(1,3),purpose:"Read two records"}});const d=typeof raw==="string"?JSON.parse(raw):raw;const a=d.result?.items;if(!a)throw Error("missing read response");if(a.length===2&&a.every(x=>x.status!=="not_found"&&(x.readable_content||x.handle||x.id||x.record_id))){text(await tools.rh_mission({operation:"record_candidate",input:p}));break} if(a.some(x=>x.status!=="not_found" &&!(x.readable_content||x.handle||x.id||x.record_id)))throw Error(JSON.stringify(a.map(x=>({keys:Object.keys(x),status:x.status}))));await new Promise(r=>setTimeout(r,55000))}
`,
  `// @exec: {"yield_time_ms": 1000}
const q=JSON.parse((await tools.exec_command({cmd:"cat fixtures/candidate.json",max_output_tokens:5000})).output);const ids=q.supporting_refs.slice(1).map(r=>r.id+"@"+r.revision);
for(;;){const raw=await tools.rh_mission_research_read({mode:"retrieve",selection:{mode:"read",ids,purpose:"Read two records"}});const a=(typeof raw==="string"?JSON.parse(raw):raw).result?.items||[];if(a.length!==ids.length||a.some(x=>!["not_found","readable"].includes(x.status)))throw Error(JSON.stringify(a.map(x=>({keys:Object.keys(x),status:x.status}))));if(a.every(x=>x.status==="readable")){text(await tools.rh_mission({operation:"record_candidate",input:q}));break}await new Promise(r=>setTimeout(r,55000))}
`,
]
function fixture(index=0, change?:(events:Array<{type:string; payload:JsonObject}>)=>void) {
  const candidate='candidate:example', ids=['evidence:first@1','evidence:second@1']
  const draft=Buffer.from(JSON.stringify({candidate_id:candidate,supporting_refs:['candidate:original','evidence:first','evidence:second']
    .map(id=>({id,revision:1}))})+'\n')
  const meta={turn_id:'turn'}, selection={mode:'read',ids,purpose:'Read two records'}
  const packet={execution_id:'execution',participant_id:'participant',mission_id:'mission',native_thread_id:'root',
    schema_version:'mathematical_research.participant_research_read_result.v1',mode:'retrieve',project_commit_cut:34,
    result:{mode:'read',state:'present',completeness:'exhausted',next_cursor:null,purpose:selection.purpose,
      scope:{basis:'exact_selection',selection,checkpoint_id:null},items:ids.map(requested_id=>({requested_id,status:'not_found',reason:'not_found_in_mission'}))}}
  const read={type:'DynamicToolCall',tool:'rh_mission_research_read',arguments:{mode:'retrieve',selection},status:'completed',success:true,
    content_items:[{type:'inputText',text:JSON.stringify(packet)}]}
  const command='cat fixtures/candidate.json', shell={type:'CommandExecution',command:['/usr/bin/bash','-lc',command],cwd:'file:///workspace',
    exit_code:0,process_id:'42',status:'completed',source:'unified_exec_startup',aggregated_output:draft.toString(),
    parsed_cmd:[{type:'read',cmd:command,path:'fixtures/candidate.json',name:'candidate.json'}]}
  const yielded='Script running with cell ID g5:1\nWall time 1.0 seconds\nOutput:\n'
  const result=(payload:JsonObject)=>({type:'response_item',payload:{...payload,internal_chat_message_metadata_passthrough:meta}})
  const event=(item:JsonObject)=>({type:'event_msg',payload:{type:'item_completed',thread_id:'helper',turn_id:'turn',item}})
  const events:Array<{type:string;payload:JsonObject}>=[{type:'session_meta',payload:{id:'helper'}},
    result({type:'custom_tool_call',name:'exec',call_id:'call',input:programs[index]}),event(shell),event(read),
    result({type:'custom_tool_call_output',call_id:'call',output:yielded}),
    result({type:'function_call',call_id:'wait-id',name:'wait',arguments:'{"cell_id":"g5:1"}'}),
    result({type:'function_call_output',call_id:'wait-id',output:yielded})]
  change?.(events)
  events[0]!.payload={id:'helper',parent_thread_id:'root',forked_from_id:'root',cwd:'/workspace',timestamp:'2026-11-26T00:00:00Z'}
  events.splice(1,0,{type:'session_meta',payload:{id:'root',cwd:'/workspace',timestamp:'2026-11-25T00:00:00Z'}})
  const lines=events.map(e=>JSON.stringify(e)+'\n'), rollout=Buffer.from(lines.join(''))
  const pin=(path:string,v:Buffer)=>({path,sha256:hash(v),bytes:v.length})
  const input:JsonObject={execution_id:'execution',participant_id:'participant',mission_id:'mission',parent_native_thread_id:'root',
    native_thread_id:'helper',turn_id:'turn',call_id:'call',cell_id:'g5:1',workspace_root:'/workspace',
    source:pin('/native/rollout-1-helper.jsonl',rollout),draft:pin('/workspace/fixtures/candidate.json',draft),
    originals:{call_sha256:hash(lines[2]!),draft_read_sha256:hash(lines[3]!),guarded_read_sha256:hash(lines[4]!),
      yield_sha256:hash(lines[5]!),initial_read_response_sha256:hash(read.content_items[0]!.text)}}
  const handles=[...ids,candidate,'evidence:other-first@1','evidence:other-second@1','candidate:other']
  const rows=handles.map(handle=>{const [kind,id]=handle.split(':');const bare=id!.split('@')[0]!
    return {handle,identities:[bare,kind+':'+bare],revisions:[],heads:[],...(kind==='evidence'?{tombstones:[]}:{})}})
  const core:JsonObject={project_id:'project',project_commit:42,mission_id:'mission',root_identity:hash('identity'),root_digest:hash('root'),
    canonical_authority_digest:hash('authority'),mission_revision:3,mission_project_commit:4,mission_payload_digest:hash('mission'),schema_version:13,
    root_digest_version:6,store_path:'/store/workspace.sqlite3',device:1,inode:2,rows}
  const guard={schema_version:'workstation_control.rh_interrupted_output_guard.v1',release_sha:'f'.repeat(40),workspace_root:'/store',
    observed_at:'2026-11-27T00:00:00Z',core,calls:[input,{...input,call_id:'other-call',cell_id:'g5:2'}]}
  return {input,guard,draft,rollout,run:()=>verifyInterruptedOutputOriginal(input,{rollout,draft},guard)}
}

test('both original guard programs retain an exact draft and a yielded call without a terminal scientific submission',()=>{
  for(const index of [0,1]) {
    const f=fixture(index), result=f.run()
    assert.deepEqual(result.selected_evidence_refs,['evidence:first@1','evidence:second@1'])
    assert.deepEqual(result.wait_calls,['wait-id'])
    assert.equal(result.draft_sha256,hash(f.draft))
    assert.equal(result.last_observed_native_result,'yielded')
    assert.equal(result.core_guard_commit,42)
  }
})

test('a modified program, terminal wait, unanswered wait, Candidate call or changed material cannot close as interrupted',()=>{
  for(const [edit,reason] of [
    [(events)=>{events[1]!.payload.input+='await tools.rh_mission({})'},/program_unrecognized/],
    [(events)=>{events[6]!.payload.output='Script completed'},/wait_no_longer_yielded/],
    [(events)=>{events.pop()},/wait_response_missing/],
    [(events)=>{events.push({type:'event_msg',payload:{type:'item_completed',thread_id:'helper',turn_id:'turn',
      item:{type:'DynamicToolCall',tool:'rh_mission',arguments:{operation:'record_candidate',input:{candidate_id:'candidate:example'}}}}})},/candidate_submission_observed/],
  ] as Array<[(events:Array<{type:string;payload:JsonObject}>)=>void,RegExp]>) {
    assert.throws(fixture(0,edit).run,reason)
  }
  const f=fixture()
  assert.throws(()=>verifyInterruptedOutputOriginal(f.input,{rollout:f.rollout,draft:Buffer.from('{}')},f.guard),/original_digest_changed/)
  f.guard.core.project_commit=33; assert.throws(f.run,/core_cut_invalid/)
  f.guard.core.project_commit=42; (f.guard.core.rows as JsonObject[])[0]!.revisions=[['first',1]]; assert.throws(f.run,/guard_owner_missing_or_committed/)
})
