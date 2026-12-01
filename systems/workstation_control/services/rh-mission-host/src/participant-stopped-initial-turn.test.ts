import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { promises as fs } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { managedInitialTurnDigest } from '../../../packages/codex-thread-core/dist/index.js'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import type { JsonObject } from './mission-bridge.js'
import { participantCanonical } from './participant-communications.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { makeInitialTurnFixture } from './participant-stopped-initial-turn.fixture.js'
import { checkInitialTurnCut, verifyInitialTurnWitness, replayInitialTurnWitness, type InitialTurnCut } from './participant-stopped-initial-turn.js'

const hash=(b:Buffer|string)=>createHash('sha256').update(b).digest('hex')
const encode=(r:JsonObject[])=>Buffer.from(r.map(x=>JSON.stringify(x)+'\n').join(''))
async function fixture(t:test.TestContext) {
  const dir=await fs.mkdtemp(path.join(os.tmpdir(),'held-bootstrap-'))
  t.after(()=>fs.rm(dir,{force:true,recursive:true}))
  const release='a'.repeat(40), binding={mission_id:'mission.example.bsd.fixture1',release_sha:release}
  const thread='native-thread', workspaceRoot=path.join(dir,'workspace'), proofDir=path.join(dir,'proof')
  await fs.mkdir(workspaceRoot)
  const observedAt=new Date(100000).toISOString()
  const execution={executionId:'execution',nativeThreadId:thread,nativeCustodyId:'custody',workspaceRoot,
    request:{mode:'turn',executionId:'execution',initialInput:{deliveryId:'assignment',text:'Investigate the assigned question.'},
      initialContextText:'Exact acknowledged opening'},
    lastNativeState:{participant:{executionId:'execution',threadId:thread,activeTurnId:null,latestTurn:null,observedAt,
      control:{custodyId:'custody',executionId:'execution',held:true}}}} as unknown as ParticipantExecutionRecord
  const proc={workspace_root:workspaceRoot,pid:78,ppid:21,start_ticks:36,start_unix_ms:95000,
    exe:path.join(dir,'releases',release,RELEASE_CODEX_CLI_RELATIVE_PATH),permission_profile_id:missionPermissionProfileId(binding.mission_id,release),
    canonical_fds:[{fd:9,path:path.join(workspaceRoot,'rollout-smoke-'+thread+'.jsonl')}]}
  const before={observed_at:observedAt,physical_host:{nodename:'host',boot_id:'boot'},unit:{MainPID:'21',InvocationID:'1'.repeat(32)},processes:[proc]}
  const f=await makeInitialTurnFixture({execution,before,proofDir})
  const read=(ref:unknown)=>fs.readFile(String((ref as JsonObject).path))
  const verify=(w=f.witness,reader=read)=>verifyInitialTurnWitness(execution,before,binding,w,reader)
  async function alteredMetadata(change:(events:JsonObject[],manifest:JsonObject)=>void) {
    const events=structuredClone(f.events),w=structuredClone(f.witness), ref=w.manifest as JsonObject
    const m=JSON.parse((await read(ref)).toString('utf8')) as JsonObject
    change(events,m)
    const bytes=encode(events), segment=(m.segments as JsonObject[])[0]!
    segment.bytes=bytes.length;segment.sha256=hash(bytes)
    const manifest=Buffer.from(JSON.stringify(m));ref.sha256=hash(manifest)
    return verify(w,async r=>(r as JsonObject).path===ref.path ? manifest : bytes)
  }
  return {...f,execution,before,binding,verify,alteredMetadata,dir}
}

test('a committed bootstrap injection and a complete no-turn epoch preserve the original assignment after its files retire', async t=>{
  const f=await fixture(t)
  const actual=await f.verify()
  assert.equal(actual.unsubmittedInitialTurnSha256,managedInitialTurnDigest(f.execution.request.initialInput!))
  assert.equal(actual.proof.cursor_count,f.events.length)
  assert.equal(actual.proof.epoch_count,f.events.length-2)
  assert.ok(!JSON.stringify(actual.proof).includes(f.execution.request.initialContextText!))
  await fs.rm(f.dir,{recursive:true})
  const replay=()=>replayInitialTurnWitness(f.execution,f.before,f.binding,f.witness,actual.proof)
  assert.deepEqual(replay(),actual)
  Object.assign(f.execution.request.initialInput!,{text:'A changed assignment'})
  assert.throws(replay,/replay_binding/)
})

test('receipt replay preserves the witness after sorted-key JSON persistence', async t=>{
  const f=await fixture(t), actual=await f.verify()
  const serialized=participantCanonical({witness:f.witness,proof:actual.proof})
  assert.notEqual(serialized,JSON.stringify({witness:f.witness,proof:actual.proof}))
  const persisted=JSON.parse(serialized) as {witness:JsonObject;proof:JsonObject}
  await fs.rm(f.dir,{recursive:true})
  assert.deepEqual(replayInitialTurnWitness(f.execution,f.before,f.binding,persisted.witness,persisted.proof),actual)
  const observations=persisted.proof.events as JsonObject[]
  observations[0]!.received_at=new Date(0).toISOString()
  assert.throws(()=>replayInitialTurnWitness(f.execution,f.before,f.binding,persisted.witness,persisted.proof),/replay_binding/)
})

test('a subsequent held read preserves the bound original observation and its acknowledged bootstrap', async t=>{
  const f=await fixture(t), original=structuredClone(f.execution.lastNativeState!)
  const observedAt=String((original.participant as JsonObject).observedAt), originalMs=Date.parse(observedAt)
  Object.assign(original,{state:'parked',pause_operation_id:'maintenance',
    calculations:{status:'ready',observed_at:observedAt,calculations:[]}})
  const row={executionId:f.execution.executionId,nativeThreadId:f.execution.nativeThreadId,nativeCustodyId:f.execution.nativeCustodyId,
    lastNativeState:original}
  const current=structuredClone(original), native=current.participant as JsonObject, control=native.control as JsonObject
  const later=new Date(originalMs+4000).toISOString()
  current.pause_operation_id='shutdown'
  native.observedAt=later
  ;(current.calculations as JsonObject).observed_at=later
  f.execution.lastNativeState=current
  f.before.observed_at=new Date(originalMs+1000).toISOString()
  const cut:InitialTurnCut={row,pauseId:'maintenance',operatorStopId:'maintenance',alternatePauseId:'shutdown',readThrough:later}
  const verify=(c=cut)=>verifyInitialTurnWitness(f.execution,f.before,f.binding,f.witness,
    ref=>fs.readFile(String((ref as JsonObject).path)),c)
  const result=await verify()
  assert.equal((result.proof.source as JsonObject).held_at,observedAt)
  assert.deepEqual(replayInitialTurnWitness(f.execution,f.before,f.binding,f.witness,result.proof,cut),result)
  await assert.rejects(verify({...cut,readThrough:f.before.observed_at}),/held_cut/)
  await assert.rejects(verify({...cut,alternatePauseId:'unrelated'}),/held_cut/)
  control.activeInference=1
  await assert.rejects(verify(),/held_state_changed/)
  delete control.activeInference
  const unmatched=structuredClone(cut)
  const unmatchedSnapshot=(unmatched.row.lastNativeState as JsonObject).participant as JsonObject
  unmatchedSnapshot.observedAt=new Date(originalMs-1).toISOString()
  await assert.rejects(verify(unmatched),/epoch_incomplete/)

  const digest=managedInitialTurnDigest(f.execution.request.initialInput!)
  ;(original.participant as JsonObject).unsubmittedInitialTurnSha256=digest
  native.unsubmittedInitialTurnSha256=digest
  assert.equal(checkInitialTurnCut(f.execution,f.before,cut).unsubmittedInitialTurnSha256,digest)
  delete native.unsubmittedInitialTurnSha256
  assert.throws(()=>checkInitialTurnCut(f.execution,f.before,cut),/held_state_changed/)
})

test('gaps, attempted first turns, missing injection and a different thread prevent bootstrap recovery', async t=>{
  const f=await fixture(t)
  await assert.rejects(f.alteredMetadata((_rows,m)=>{m.coverage=[{kind:'known_loss',reason:'write_failed',from_sequence:13,to_sequence:14}]}),/range_gap/)
  await assert.rejects(f.alteredMetadata(rows=>{rows[6]!.sequence=17}),/sequence_gap/)
  await assert.rejects(f.alteredMetadata(rows=>{rows.find(r=>r.source_method==='thread/inject_items')!.source_method='turn/start'}),/nonbootstrap_rpc/)
  await assert.rejects(f.alteredMetadata(rows=>{rows.find(r=>r.source_method==='thread/inject_items' && r.phase==='processed')!.phase='rejected'}),/response/)
  await assert.rejects(f.alteredMetadata(rows=>{const owner=rows.find(r=>r.source_method==='core/worker/ownership')!; (owner.identity as JsonObject).thread_id='foreign'}),/epoch_binding/)
  await assert.rejects(f.alteredMetadata(rows=>{const raw=rows.find(r=>r.source_method==='rawResponseItem/completed')!; (raw.identity as JsonObject).item_id='another-item'}),/raw_science/)
  const prior=(f.before.processes[0]!.canonical_fds[0]! as JsonObject)
  prior.inode=Number(prior.inode)+1
  await assert.rejects(f.verify(),/native_owner/)
})

test('an intact observation interval cannot establish an opening that differs from the original scientific or native records', async t=>{
  const f=await fixture(t), path=(f.witness.rollout as JsonObject).path as string
  for(const type of ['user-message','assistant-output','turn-start']) {
    const records=structuredClone(f.rollout)
    const last=records.at(-1)!, p=last.payload as JsonObject
    if(type==='user-message') {
      const user=records.find(r=>(r.payload as JsonObject).role==='user')!
      ;(user.payload as JsonObject).content=[{type:'input_text',text:f.execution.request.initialInput!.text}]
    } else if(type==='assistant-output') p.content=[{type:'output_text',text:'Other output'}]
    else records.push({...last,type:'event_msg',payload:{type:'task_started'}})
    const bytes=encode(records);await fs.writeFile(path,bytes)
    const w=structuredClone(f.witness);Object.assign(w.rollout as JsonObject,{bytes:bytes.length,sha256:hash(bytes)})
    Object.assign(f.before.processes[0]!.canonical_fds[0]!,{bytes:bytes.length})
    await assert.rejects(f.verify(w),/scientific_input|opening|scientific_record/)
  }
})
