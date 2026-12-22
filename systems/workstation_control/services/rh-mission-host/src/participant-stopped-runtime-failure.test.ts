import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { gunzipSync, gzipSync } from 'node:zlib'

import type { ParticipantExecutionRecord } from './participant-state.js'
import {
  EXEC_FAILURE_RUNTIME_SHA256, EXEC_START_REJECTED, EXEC_STREAM_CLOSED,
  parsePendingOutputCells, readPendingOutputTail, verifyPendingOutputTail, type PendingOutputCell,
} from './participant-stopped-pending-output.js'

const sha = (text: string) => createHash('sha256').update(text).digest('hex')
const item = (call: string, type: string, payload: object) => JSON.stringify({type:'response_item',
  payload:{type,call_id:call,internal_chat_message_metadata_passthrough:{turn_id:'turn-'+call},...payload}})+'\n'
const output = (call: string, text: string, extra: object = {}) =>
  item(call,'custom_tool_call_output',{id:'result-'+call,output:text,...extra})

function fixture(options: {dir?:string; origin?:object; stream?:object; start?:object; extra?:string} = {}) {
  const dir = options.dir ?? '/private/workspace', file = path.join(dir,'rollout-2026-helper.jsonl')
  const prefix = '{}\n'
  const first = item('a','custom_tool_call',{name:'exec',input:'await operation()',...options.origin})
  const notice = output('a',EXEC_STREAM_CLOSED,{name:'exec',id:'notification'})
  const lower = JSON.stringify({type:'event_msg',payload:{type:'item_completed',
    item:{type:'DynamicToolCall',success:true,content_items:[{type:'inputText',text:'ℤ'}]}}})+'\n'
  const failure = output('a',EXEC_STREAM_CLOSED,options.stream)
  const later = item('b','custom_tool_call',{name:'exec',input:'await anotherOperation()'})
  const rejected = output('b',EXEC_START_REJECTED,options.start)
  const extra = options.extra ?? ''
  const tail = first+notice+lower+failure+later+rejected+extra
  const range = (text: string, preceding: string) => ({
    path:file,start_byte:Buffer.byteLength(prefix+preceding),end_byte:Buffer.byteLength(prefix+preceding+text),sha256:sha(text),
  })
  const member = {execution_id:'worker',native_thread_id:'helper',custody_id:'helper-session',canonical_yield:null}
  const stream = {...member,turn_id:'turn-a',call_id:'a',cell_id:'g2:17',runtime_failure:'stream_closed',
    canonical_call:range(first,''),canonical_failure:range(failure,first+notice+lower),canonical_tail:range(tail,'')
  } satisfies PendingOutputCell
  const earlier = first+notice+lower+failure
  const start = {...member,turn_id:'turn-b',call_id:'b',cell_id:null,runtime_failure:'start_rejected',
    canonical_call:range(later,earlier),canonical_failure:range(rejected,earlier+later),
    canonical_tail:range(later+rejected+extra,earlier)
  } satisfies PendingOutputCell
  const fd = {path:file,device:1,inode:2,bytes:start.canonical_failure.end_byte}
  const runtime = {version:'0.177.4',sha256:EXEC_FAILURE_RUNTIME_SHA256,approval_policy:'never',environment:'local'}
  const holder = {workspace_root:dir,canonical_fds:[fd],native_runtime:runtime}
  const before = {processes:[holder]}
  const execution = {executionId:'worker',nativeThreadId:'root',nativeCustodyId:'root-session',workspaceRoot:dir,
    nativeHelpers:{helper:{nativeThreadId:'helper',nativeCustodyId:'helper-session'}}} as unknown as ParticipantExecutionRecord
  const selected = [start,stream]
  const bytes = gzipSync(tail).toString('base64')
  const verify = (cells: readonly PendingOutputCell[] = selected) => verifyPendingOutputTail(stream,execution,before,bytes,cells)
  return {file,prefix,tail,fd,holder,execution,before,stream,start,selected,bytes,verify}
}

test('stopped runtime receipts preserve lower effects as unknown and replay the exact original member suffix',async t=>{
  assert.equal(sha(EXEC_START_REJECTED),'c3302abc76048460efe1a0cd859df4b1fbda93cb409cf2719063230458e629d6')
  assert.equal(sha(EXEC_STREAM_CLOSED),'255b4b0c8e81b204004c853ca8c447fcd7b43b5302f5c483b3f34f1497678a27')
  const dir = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(),'rh-runtime-failure-')))
  t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const f = fixture({dir,extra:item('other','function_call',{name:'wait',arguments:'{"cell_id":"g2:21"}'})})
  await fs.writeFile(f.file,f.prefix+f.tail)
  const stat = await fs.stat(f.file)
  Object.assign(f.fd,{device:stat.dev,inode:stat.ino})
  const selected = parsePendingOutputCells(f.selected,'worker')
  const originals = await Promise.all(selected.map(c=>readPendingOutputTail(c,f.execution,f.before)))
  assert.equal(gunzipSync(Buffer.from(originals[1]!,'base64')).toString(),f.tail)
  const verify = () => selected.map((c,i)=>verifyPendingOutputTail(c,f.execution,f.before,originals[i]!,selected))
  const results = verify()
  for (const [i,proof] of results.entries()) {
    assert.equal(proof.runtime_failure,selected[i]!.runtime_failure)
    assert.equal(proof.original_failure_sha256,selected[i]!.canonical_failure!.sha256)
    assert.equal(proof.original_yield_sha256,null)
    assert.equal(proof.native_terminal_result,null)
    assert.equal(proof.execution_outcome,'unknown_after_runtime_failure')
    assert.equal(proof.lower_operation_outcomes,'retained_under_original_owners')
    assert.deepEqual(proof.waits,[])
  }
  assert.equal(results[0]!.cell_id,null)
  assert.equal(results[1]!.replacement_call_id,f.start.call_id)
  assert.equal(results[1]!.replacement_turn_id,f.start.turn_id)
  assert.equal(results[1]!.replacement_failure_sha256,f.start.canonical_failure.sha256)
  await fs.appendFile(f.file,'{}\n')
  await assert.rejects(readPendingOutputTail(f.stream,f.execution,f.before),/inode_or_eof_changed/)
  assert.deepEqual(verify(),results)
})

test('runtime selectors require exact mutually exclusive shapes and an explicitly selected later replacement',()=>{
  const f = fixture()
  const parse = (...values: unknown[]) => parsePendingOutputCells(values,'worker')
  assert.throws(()=>parse(f.stream),/replacement_missing/)
  assert.throws(()=>f.verify([]),/replacement_missing/)
  assert.throws(()=>parse(f.start,f.start),/inventory_invalid/)
  assert.throws(()=>parse(f.start,f.stream,{...f.stream,call_id:'other'}),/inventory_invalid/)
  for (const change of [{cell_id:'7'},{canonical_yield:f.start.canonical_failure},{runtime_failure:'other'},
    {interrupted_missing_cell:true},{canonical_failure:null},{extra:true},
    {canonical_failure:{...f.start.canonical_failure,start_byte:f.start.canonical_call.start_byte}}]) {
    assert.throws(()=>parse({...f.start,...change}),/pending_output_/)
  }
  for (const cell_id of [null,'fake','g2:-7']) {
    assert.throws(()=>parse({...f.stream,cell_id},f.start),/cell_invalid/)
  }
  for (const change of [{execution_id:'other'},{custody_id:'other'},
    {canonical_tail:{...f.start.canonical_tail,end_byte:f.start.canonical_tail.end_byte+1}}]) {
    assert.throws(()=>parse(f.stream,{...f.start,...change}),/replacement_missing/)
  }
  assert.throws(()=>f.verify([{...f.start,canonical_tail:{...f.start.canonical_tail,sha256:'0'.repeat(64)}}]),/replacement_changed/)
  assert.throws(()=>f.verify([{...f.start,canonical_failure:{...f.start.canonical_failure,sha256:'0'.repeat(64)}}]),/original_changed/)
})

test('primary failure is bound to the exec call, turn and exact unframed text, independently of named notifications',()=>{
  const wrongTurn = {internal_chat_message_metadata_passthrough:{turn_id:'other'}}
  for (const change of [{name:'wait'},{input:''},wrongTurn]) {
    assert.throws(()=>fixture({origin:change}).verify(),/pending_output_/)
  }
  for (const field of ['stream','start'] as const) {
    const expected = field === 'stream' ? EXEC_STREAM_CLOSED : EXEC_START_REJECTED
    for (const change of [{name:'exec'},wrongTurn,{output:expected+'\n'},
      {output:'Script completed\nWall time 0.1 seconds\nOutput:\n'+expected},
      {output:[{type:'input_text',text:expected}]},{output:'aborted by user after 1.5s'},
      {id:'notification'},{type:'function_call_output'}]) {
      assert.throws(()=>fixture({[field]:change}).verify(),/pending_output_/)
    }
  }
  const yielded = 'Script running with cell ID g2:17\nWall time 0.1 seconds\nOutput:\n'
  for (const extra of [output('a',EXEC_STREAM_CLOSED),output('b',EXEC_START_REJECTED),
    item('other','function_call',{name:'wait',arguments:'{"cell_id":"g2:17"}'}),
    output('other',yielded),item('other','function_call_output',{output:yielded})]) {
    assert.throws(()=>fixture({extra}).verify(),/pending_output_/)
  }
})

test('runtime failure must come from the qualified native producer and the original member FD',()=>{
  for (const change of [{version:'0.177.5'},{sha256:'f'.repeat(64)},{environment:'other'},{approval_policy:'other'}]) {
    const f = fixture()
    Object.assign(f.holder.native_runtime,change)
    assert.throws(()=>f.verify(),/runtime_unqualified/)
  }
  const f = fixture()
  f.fd.bytes--
  assert.throws(()=>f.verify(),/fd_changed/)
  f.fd.bytes++
  f.before.processes.push(f.holder)
  assert.throws(()=>f.verify(),/owner_changed/)
})
