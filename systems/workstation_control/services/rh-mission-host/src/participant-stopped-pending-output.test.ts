import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { gunzipSync } from 'node:zlib'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { parsePendingOutputCells, readPendingOutputTail, verifyPendingOutputTail, type PendingOutputCell } from './participant-stopped-pending-output.js'

const digest = (data: string) => createHash('sha256').update(data).digest('hex')
const turn = 'turn', call = 'call', thread = 'thread', executionId = 'exec', custody = 'custody'
const response = (type: string, call_id: string, rest: object = {}) => JSON.stringify({type:'response_item',
  payload:{type,call_id,internal_chat_message_metadata_passthrough:{turn_id:turn},...rest}})+'\n'
const running = 'Script running with cell ID 5\nWall time 0.1 seconds\nOutput:\n'
async function fixture(dir: string, {terminal = false, beforeYield = '', afterYield = '', primary}: {
  terminal?: boolean; beforeYield?: string; afterYield?: string; primary?: string
} = {}) {
  const file = path.join(dir,'rollout-x-thread.jsonl'), prefix = '{}\n'
  const origin = response('custom_tool_call',call,{name:'exec',input:'await originalOperation()'})
  const lower = JSON.stringify({type:'event_msg',payload:{type:'item_completed',thread_id:thread,turn_id:turn,
    item:{type:'DynamicToolCall',status:'completed',success:false,content_items:[{type:'inputText',text:'original failure'}]}}})+'\n'
  const yielded = primary ?? response('custom_tool_call_output',call,{id:'initial',output:running})
  const wait = (id: string) => response('function_call',id,{name:'wait',arguments:'{"cell_id":"5"}'})
  const tail = origin+lower+beforeYield+yielded+afterYield+wait('wait1')+response('function_call_output','wait1',{
    output:[{type:'input_text',text:terminal ? 'Script completed\nOutput:\n' : running}]})+wait('wait2')
  await fs.writeFile(file,prefix+tail)
  const stat = await fs.stat(file), offset = Buffer.byteLength(prefix)
  const range = (text: string, start: number) => ({path:file,start_byte:start,end_byte:start+Buffer.byteLength(text),sha256:digest(text)})
  const cell: PendingOutputCell = {execution_id:executionId,native_thread_id:thread,custody_id:custody,turn_id:turn,call_id:call,cell_id:'5',
    canonical_call:range(origin,offset),canonical_yield:range(yielded,offset+Buffer.byteLength(origin+lower+beforeYield)),canonical_tail:range(tail,offset)}
  const execution = {executionId,nativeThreadId:thread,nativeCustodyId:custody,workspaceRoot:dir} as ParticipantExecutionRecord
  const before = {processes:[{workspace_root:dir,canonical_fds:[{path:file,bytes:cell.canonical_yield.end_byte,device:stat.dev,inode:stat.ino}]}]}
  return {cell,execution,before,tail,file}
}

test('preserves exact lower-layer failure, original yield and outstanding wait under their own identities',async t=>{
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-')); t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const {cell,execution,before,tail,file}=await fixture(dir)
  assert.deepEqual(parsePendingOutputCells([cell],executionId),[cell])
  const bytes=await readPendingOutputTail(cell,execution,before)
  assert.equal(gunzipSync(Buffer.from(bytes,'base64')).toString(),tail)
  const proof=verifyPendingOutputTail(cell,execution,before,bytes)
  assert.equal(proof.native_terminal_result,null)
  assert.equal(proof.execution_outcome,'unknown_after_last_yield')
  assert.deepEqual((proof.waits as Array<{response_sha256:string|null}>).map(w=>Boolean(w.response_sha256)),[true,false])
  await fs.appendFile(file,'{}\n')
  await assert.rejects(readPendingOutputTail(cell,execution,before),/inode_or_eof_changed/)
  assert.deepEqual(verifyPendingOutputTail(cell,execution,before,bytes),proof)
})

test('rejects a native terminal, incomplete original, conflicting reader or unowned file',async t=>{
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-')); t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const {cell,execution,before}=await fixture(dir,{terminal:true}), bytes=await readPendingOutputTail(cell,execution,before)
  assert.throws(()=>verifyPendingOutputTail(cell,execution,before,bytes),/wait_not_yielded/)
  assert.throws(()=>verifyPendingOutputTail({...cell,turn_id:'wrong'},execution,before,bytes),/original_changed/)
  assert.throws(()=>parsePendingOutputCells([cell,cell],executionId),/inventory_invalid/)
  assert.throws(()=>parsePendingOutputCells([{...cell,canonical_tail:{...cell.canonical_tail,start_byte:0}}],executionId),/range_order_invalid/)
  await assert.rejects(readPendingOutputTail({...cell,custody_id:'wrong'},execution,before),/owner_changed/)
  await assert.rejects(readPendingOutputTail({...cell,canonical_tail:{...cell.canonical_tail,sha256:'0'.repeat(64)}},execution,before),/tail_digest_changed/)
})

const notification = (id: string, output: unknown, more: object = {}) =>
  response('custom_tool_call_output',call,{id,name:'exec',output,...more})

test('retains native exec notifications as text while the original reader is still yielding',async t=>{
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-'))
  t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const {cell,execution,before,tail} = await fixture(dir,{
    beforeYield:notification('notice1','  194/872  '),
    afterYield:notification('notice2','1 active')+notification('notice3','Script completed\nOutput:\n')
  })
  const bytes = await readPendingOutputTail(cell,execution,before)
  assert.equal(gunzipSync(Buffer.from(bytes,'base64')).toString(),tail)
  const proof = verifyPendingOutputTail(cell,execution,before,bytes)
  assert.equal(proof.execution_outcome,'unknown_after_last_yield')
  assert.equal(proof.native_terminal_result,null)
})

test('rejects misbound or malformed progress and still requires the exact original native yield',async t=>{
  const dir = await fs.mkdtemp(path.join(os.tmpdir(),'rh-pending-output-'))
  t.after(()=>fs.rm(dir,{recursive:true,force:true}))
  const note = notification('notice','1 active')
  const cases: [Parameters<typeof fixture>[1], RegExp][] = [
    [{afterYield:notification('notice','1 active',{internal_chat_message_metadata_passthrough:{turn_id:'other'}})}, /notification_invalid/],
    [{afterYield:notification('','1 active')}, /notification_invalid/],
    [{afterYield:notification('notice','  ')}, /notification_invalid/],
    [{afterYield:notification('notice',[{type:'input_text',text:running}])}, /notification_invalid/],
    [{afterYield:note+note}, /notification_invalid/],
    [{afterYield:notification('initial','1 active')}, /notification_invalid/],
    [{beforeYield:notification('initial','1 active')}, /yield_changed/],
    [{primary:notification('notice',running)}, /wait_changed/],
    [{primary:response('custom_tool_call_output',call,{name:'other',output:running})}, /yield_changed/],
    [{afterYield:response('custom_tool_call_output',call,{output:'Script completed\nOutput:\n'})}, /original_changed/],
    [{afterYield:note,terminal:true}, /wait_not_yielded/]
  ]
  for (const [options,error] of cases) {
    const {cell,execution,before} = await fixture(dir,options)
    const bytes = await readPendingOutputTail(cell,execution,before)
    assert.throws(()=>verifyPendingOutputTail(cell,execution,before,bytes),error)
  }
})
