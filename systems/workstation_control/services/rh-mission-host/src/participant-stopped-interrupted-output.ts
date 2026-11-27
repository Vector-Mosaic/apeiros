import { createHash } from 'node:crypto'
import path from 'node:path'
import { isDeepStrictEqual as same, TextDecoder } from 'node:util'
import { pathToFileURL } from 'node:url'
import type { JsonObject } from './mission-bridge.js'

const sha = (data: string | Buffer) => createHash('sha256').update(data).digest('hex')
function check(test: unknown, site: string): asserts test {
  if (!test) throw new Error('interrupted_output_' + site)
}
function object(value: unknown): JsonObject {
  check(value && typeof value === 'object' && !Array.isArray(value), 'object_invalid')
  return value as JsonObject
}
function text(value: unknown): string {
  check(typeof value === 'string' && value.length > 0, 'text_invalid')
  return value
}
function rows(value: unknown): JsonObject[] {
  check(Array.isArray(value), 'list_invalid')
  return value.map(object)
}
function bytes(pin: JsonObject, data: Buffer) {
  check(pin.bytes === data.length && pin.sha256 === sha(data), 'original_digest_changed')
  return new TextDecoder('utf-8',{fatal:true}).decode(data)
}
const positive = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value > 0
const digest = (value: unknown): boolean => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
const meta = (v: JsonObject) => object(v.internal_chat_message_metadata_passthrough)
const yielded = (value: unknown) => typeof value === 'string' && /^Script running with cell ID (\S+)\nWall time \d+(?:\.\d+)? seconds\nOutput:\n$/.exec(value)?.[1]

/** Both reviewed programs first read one draft and poll selected Evidence. Their
 * only possible write is record_candidate with that very draft when both reads
 * succeed. Normalizing the two quoted data operands keeps this recognition
 * independent of the research subject; every byte of executable syntax remains
 * pinned. A new or unrecognized program requires its own derivation. */
function selectedReferences(program: string, relative: string, purpose: string, draft: JsonObject): string[] {
  check(/^[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)*\/[A-Za-z0-9_.-]+\.json$/.test(relative), 'draft_path_invalid')
  const normalized = program.replace(JSON.stringify(purpose), '<purpose>')
  const split = normalized.replace(JSON.stringify(path.posix.dirname(relative) + '/'), '<directory>')
    .replace(JSON.stringify(path.posix.basename(relative)), '<filename>')
  const direct = normalized.replace(JSON.stringify('cat ' + relative), '<read_command>')
  const references = rows(draft.supporting_refs)
  let selected: JsonObject[]
  // Slice [1,3); a pair without not_found must contain an actual record field.
  if (sha(split) === '77230f67d39240e3ed82ef4c51b1f489ba9aa8652429f9356c8095557c120767') selected = references.slice(1,3)
  // Slice [1,end); every response must have status readable.
  else {
    check(sha(direct) === '8409b2d50130d5430a6ec8e8a4e9757e998b3e39fed60e601f0af91e28174213', 'program_unrecognized')
    selected = references.slice(1)
  }
  check(selected.length === 2 && selected.every(v=>typeof v.id==='string' && /^evidence:[^\s@]+$/.test(v.id) && v.revision===1)
    && selected[0]!.id !== selected[1]!.id, 'draft_references_changed')
  return selected.map(v=>String(v.id)+'@'+v.revision)
}

function checkCore(guard: JsonObject, input: JsonObject, candidate: string, ids: string[], at: unknown) {
  const core=object(guard.core), cut=core.project_commit
  check(guard.schema_version==='workstation_control.rh_interrupted_output_guard.v1' && /^[a-f0-9]{40}$/.test(text(guard.release_sha))
    && Number.isFinite(Date.parse(text(guard.observed_at))) && core.mission_id===input.mission_id
    && path.isAbsolute(text(guard.workspace_root)) && path.join(text(guard.workspace_root),'workspace.sqlite3')===core.store_path
    && positive(core.device) && positive(core.inode) && positive(core.schema_version) && positive(core.root_digest_version)
    && text(core.project_id) && positive(core.mission_revision) && positive(core.mission_project_commit) && digest(core.mission_payload_digest)
    && digest(core.root_identity) && digest(core.root_digest) && digest(core.canonical_authority_digest)
    && positive(cut) && positive(at) && cut>=at && core.mission_project_commit<=cut, 'core_cut_invalid')
  const all=rows(core.rows), calls=rows(guard.calls)
  check(calls.length===2 && calls.filter(call=>same(call,input)).length===1 && calls.every(call=>call.mission_id===input.mission_id
    && call.native_thread_id===input.native_thread_id && call.parent_native_thread_id===input.parent_native_thread_id
    && call.execution_id===input.execution_id && call.participant_id===input.participant_id && call.turn_id===input.turn_id)
    && new Set(calls.map(c=>c.call_id)).size===2 && new Set(calls.map(c=>c.cell_id)).size===2
    && all.length===6 && new Set(all.map(r=>r.handle)).size===6, 'guard_inventory_changed')
  for (const handle of [...ids,candidate]) {
    const evidence=handle.startsWith('evidence:'), typed=evidence ? handle.slice(0,-2) : handle
    const identity=typed.substring(typed.indexOf(':')+1), row=all.find(r=>r.handle===handle)
    check(row && same(row.identities,[identity,typed]) && same(row.revisions,[]) && same(row.heads,[])
      && (!evidence || same(row.tombstones,[])), 'guard_owner_missing_or_committed')
  }
}

export function verifyInterruptedOutputOriginal(input: JsonObject, sources: {rollout: Buffer; draft: Buffer}, guard: JsonObject): JsonObject {
  const source=object(input.source), material=object(input.draft), thread=text(input.native_thread_id), root=text(input.parent_native_thread_id)
  const turn=text(input.turn_id), call=text(input.call_id), cell=text(input.cell_id), workspace=text(input.workspace_root)
  check(thread!==root && path.isAbsolute(workspace) && path.normalize(workspace)===workspace && path.isAbsolute(text(source.path))
    && path.basename(text(source.path)).endsWith('-'+thread+'.jsonl'), 'native_binding_changed')
  const raw=bytes(source,sources.rollout), draftText=bytes(material,sources.draft), draft=object(JSON.parse(draftText))
  check(raw.endsWith('\n') && /^candidate:[^\s@]+$/.test(text(draft.candidate_id)), 'original_incomplete')
  const candidate=text(draft.candidate_id), events=raw.slice(0,-1).split('\n').map((line,index)=>{
    const envelope=object(JSON.parse(line))
    return {index, line, type:envelope.type, payload:object(envelope.payload)}
  })
  const first=events[0]?.payload, parent=events[1]?.payload
  check(events[0]?.type==='session_meta' && first?.id===thread && first.parent_thread_id===root && first.forked_from_id===root
    && first.cwd===workspace && events[1]?.type==='session_meta' && parent?.id===root && parent.cwd===workspace
    && Date.parse(text(parent.timestamp))<Date.parse(text(first.timestamp)) && events.slice(2).every(e=>e.type!=='session_meta'),
    'helper_rollout_changed')
  const original=events.filter(e=>e.type==='response_item' && e.payload.type==='custom_tool_call' && e.payload.call_id===call)
  const responses=events.filter(e=>e.type==='response_item' && e.payload.type==='custom_tool_call_output' && e.payload.call_id===call)
  check(original.length===1 && responses.length===1,'call_ambiguous')
  const open=original[0]!, response=responses[0]!
  check(open.payload.name==='exec' && meta(open.payload).turn_id===turn && meta(response.payload).turn_id===turn
    && (meta(response.payload).cell_id===undefined || meta(response.payload).cell_id===call)
    && open.index<response.index && yielded(response.payload.output)===cell,'original_yield_changed')
  // A different originating native call cannot also own this yielded cell.
  check(events.filter(e=>e.type==='response_item' && e.payload.type==='custom_tool_call_output' && yielded(e.payload.output)===cell).length===1,
    'yielded_cell_ambiguous')
  const steps=events.slice(open.index+1,response.index).filter(e=>e.type==='event_msg' && e.payload.type==='item_completed')
  check(steps.length===2 && steps.every(e=>e.payload.thread_id===thread && e.payload.turn_id===turn)
    && object(steps[0]!.payload.item).type==='CommandExecution' && object(steps[1]!.payload.item).type==='DynamicToolCall','original_steps_changed')
  const shell=object(steps[0]!.payload.item), query=object(steps[1]!.payload.item), parsed=rows(shell.parsed_cmd)
  const relative=path.relative(workspace,text(material.path)), command='cat '+relative
  check(path.resolve(workspace,relative)===material.path && parsed.length===1 && parsed[0]!.type==='read'
    && parsed[0]!.path===relative && parsed[0]!.cmd===command && parsed[0]!.name===path.basename(relative)
    && same(shell.command,['/usr/bin/bash','-lc',command]) && shell.cwd===pathToFileURL(workspace).href
    && shell.status==='completed' && shell.exit_code===0 && shell.source==='unified_exec_startup'
    && shell.aggregated_output===draftText && text(shell.process_id),'draft_origin_changed')
  const args=object(query.arguments), selection=object(args.selection), purpose=text(selection.purpose)
  const ids=selectedReferences(text(open.payload.input),relative,purpose,draft)
  check(args.mode==='retrieve' && same(selection,{mode:'read',ids,purpose}) && query.tool==='rh_mission_research_read'
    && query.status==='completed' && query.success===true,'initial_read_changed')
  const content=rows(query.content_items)
  check(content.length===1 && content[0]!.type==='inputText','initial_response_unavailable')
  const readRaw=text(content[0]!.text), read=object(JSON.parse(readRaw)), result=object(read.result)
  check(read.schema_version==='mathematical_research.participant_research_read_result.v1'
    && read.execution_id===input.execution_id && read.participant_id===input.participant_id && read.mission_id===input.mission_id
    && read.native_thread_id===root && read.mode==='retrieve' && result.mode==='read' && result.state==='present'
    && result.completeness==='exhausted' && result.next_cursor===null && result.purpose===purpose
    && same(result.scope,{basis:'exact_selection',checkpoint_id:null,selection}),'read_owner_changed')
  const items=rows(result.items)
  check(items.length===2 && items.every((e,i)=>e.requested_id===ids[i] && e.status==='not_found' && e.reason==='not_found_in_mission'),
    'initial_prerequisite_present')
  const waits=new Map<string,string>(), waitResponses: string[]=[]
  for (const e of events.slice(response.index+1)) {
    const v=e.payload
    if (e.type==='response_item' && v.type==='function_call' && v.name==='wait') {
      const a=object(JSON.parse(text(v.arguments)))
      if (a.cell_id===cell) {
        const id=text(v.call_id)
        check(!a.terminate && meta(v).turn_id===turn && !waits.has(id), 'wait_binding_changed')
        waits.set(id,sha(e.line+'\n'))
      }
    }
    if (e.type==='response_item' && v.type==='function_call_output' && waits.has(String(v.call_id))) {
      const id=text(v.call_id)
      check(!waitResponses.includes(id) && meta(v).turn_id===turn && yielded(v.output)===cell, 'wait_no_longer_yielded')
      waitResponses.push(id)
    }
    if (e.type==='event_msg' && v.type==='item_completed' && v.thread_id===thread && object(v.item).type==='DynamicToolCall') {
      const tool=object(v.item)
      if (tool.tool==='rh_mission') {
        const a=object(tool.arguments)
        if (a.operation==='record_candidate') check(text(object(a.input).candidate_id)!==candidate,'candidate_submission_observed')
      }
    }
  }
  check(waits.size===waitResponses.length,'wait_response_missing')
  check(same(input.originals,{call_sha256:sha(open.line+'\n'),draft_read_sha256:sha(steps[0]!.line+'\n'),
    guarded_read_sha256:sha(steps[1]!.line+'\n'),yield_sha256:sha(response.line+'\n'),initial_read_response_sha256:sha(readRaw)}),
    'original_witness_changed')
  checkCore(guard,input,candidate,ids,read.project_commit_cut)
  return {basis:'physically_interrupted_guarded_candidate_loop',candidate_id:candidate,draft_sha256:material.sha256,
    selected_evidence_refs:ids,initial_read_project_commit:read.project_commit_cut,initial_read_response_sha256:sha(readRaw),
    original_call_sha256:sha(open.line+'\n'),draft_read_event_sha256:sha(steps[0]!.line+'\n'),
    guarded_read_event_sha256:sha(steps[1]!.line+'\n'),yielded_event_sha256:sha(response.line+'\n'),source_sha256:source.sha256,
    wait_calls:[...waits.keys()],last_observed_native_result:'yielded',core_guard_commit:object(guard.core).project_commit,
    scientific_submission:'not_observed_and_prerequisites_absent_at_cut'}
}
