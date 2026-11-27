import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'
import { calculationPlanDigest, type CalculationPlan, type CalculationRecord, type CalculationDisposition } from './participant-calculations.js'
import { verifyPriorRetiredCalculation } from './participant-calculation-retirement.js'
import type { ParticipantClosedNativeCustody } from './participant-state.js'

const workspace='/math/work', owner={executionId:'run',nativeThreadId:'thread',participantId:'researcher'}
const identity=(s: string)=>'sha256:'+createHash('sha256').update(s).digest('hex')
function blob(path: string, value: unknown) {
  const content=JSON.stringify(value)+'\n'
  return {path,content,identity:identity(content),size:Buffer.byteLength(content)}
}
function pin<T extends {path:string;size:number;identity:string}>(p:T) {return {path:p.path,identity:p.identity,size:p.size}}
function setup() {
  const removed={path:workspace+'/scratch',size:4,identity:identity('math')}
  const ledger=blob(workspace+'/inventory',{produced:{entry:removed}})
  const consume=blob(workspace+'/inputs',{consumes:{entry:removed},source:{ledger:ledger.identity}})
  function native(n:number, argv:string[]) {
    const item={type:'CommandExecution',id:'cmd'+n,process_id:String(n),command:argv,cwd:pathToFileURL(workspace).href,
      status:'completed',exit_code:0,aggregated_output:n===3?'retired\n':''}
    const e={type:'item_completed',thread_id:'thread',turn_id:'turn',started_at_ms:n*100,completed_at_ms:n*100+1,item}
    const canonical=blob('/sessions/rollout-test-thread.jsonl',{type:'event_msg',payload:e,timestamp:new Date(n*100+3).toISOString()})
    return {...canonical,start_byte:n*1000,end_byte:n*1000+canonical.size,thread_id:'thread',turn_id:'turn',item_id:item.id,process_id:item.process_id,
      exit_code:0,cwd:workspace,command:argv,status:'completed',completed_at:new Date(e.completed_at_ms).toISOString()}
  }
  function work(n: number, source: typeof ledger, files: Array<typeof removed>) {
    const plan={calculationId:'calc'+n,runToken:'token'+n,command:'run '+n,cwd:workspace,source:{reference:'source',identity:identity('program')},
      stateReceiptPath:workspace+'/receipt'+n,inputs:[],parameters:{}} as unknown as CalculationPlan
    const reg={schemaVersion:'workstation_control.rh_calculation_custody.v1',missionId:'mission',registeredBy:owner,workspaceRoot:workspace,
      plan,createdAt:new Date(10).toISOString(),registrationOperationId:'reg'+n,launchScope:{afterCommandSequence:n,custodyId:'custody'},
      scopeTransitions:[],target:null,admission:{state:'supported',planDigest:calculationPlanDigest(plan),evidence:{}},stop:null,observation:null,retainedTerminal:null} as CalculationRecord
    const terminal=native(n,['shell',plan.command])
    const target={execution_id:'run',native_thread_id:'thread',turn_id:'turn',item_id:terminal.item_id,process_id:String(n),custody_id:'custody'}
    const poll={state:'completed',executionId:'run',native_thread_id:'thread',custodyId:'custody',result:{turnId:'turn',itemId:terminal.item_id,
      processId:String(n),exitCode:0,exited:true,descendantStatus:'settled',sourceCommandMatches:true,snapshotMode:'current',error:null,controlApplied:false}}
    const receipt={schemaVersion:'workstation_control.rh_calculation_state.v1',calculationId:plan.calculationId,runToken:plan.runToken,
      sourceIdentity:plan.source.identity,inputs:[],parameters:{},resumedFrom:null,resumedMaterials:null,disposition:'completed',exitCode:0,revision:1,files:[pin(source),...files]}
    return {reg,poll,terminal,bundle:{calculation_id:plan.calculationId,run_token:plan.runToken,source_identity:plan.source.identity,
      registration:blob(workspace+'/reg'+n,reg),calculation_receipt:blob(plan.stateReceiptPath,receipt),
      target:blob(workspace+'/target'+n,target),poll:blob(workspace+'/poll'+n,poll),ledger:source,preflight:source}}
  }
  const producer=work(1,ledger,[removed]), next=work(2,consume,[]), retired=native(3,['native-retire','intermediate'])
  const siblings={entry:{identity:removed.identity,size:removed.size}}
  const material={schema:'workstation_control.rh_calculation_retirement_evidence.v1',mission_id:'mission',execution_id:'run',native_thread_id:'thread',
    ...producer.bundle,producer_ledger:ledger,producer_target:producer.bundle.target,producer_poll:producer.bundle.poll,producer_terminal:producer.terminal,
    successor:next.bundle,successor_terminal:next.terminal,retirement_terminal:retired,retirement_intent:blob(workspace+'/intent',{retire:siblings}),
    retirement_receipt:blob(workspace+'/retired',{past:siblings}),retired_files:[{key:'entry',...removed}],missing_receipt_files:[removed],
    selectors:{producer_ledger_outputs:['produced'],successor_input_files:['consumes'],successor_prior_ledger:['source','ledger'],
      retirement_intent_files:['retire'],retirement_receipt_files:['past'],retirement_argv:retired.command,retirement_stdout:'retired\n',
      retirement_cwd:workspace,retirement_item_id:retired.item_id}}
  const target={...owner,turnId:'turn',itemId:'cmd1',processId:'1'}
  const record={...producer.reg,target}
  const outcome={state:'pending',disposition:'unresolved',reason:"ENOENT: no such file or directory, realpath '"+removed.path+"'",receipt:null,files:[],
    target,nativeOutcome:producer.poll,settlement:{source:'original_native_command_owner',descendantStatus:'settled'}} as unknown as CalculationDisposition
  const closure: ParticipantClosedNativeCustody={executionId:'run',nativeThreadId:'thread',custodyId:'custody',closedAt:new Date(1000).toISOString(),
    finalCommandSequence:3,commands:[producer.terminal,next.terminal,retired].map(e=>({turnId:e.turn_id,itemId:e.item_id,processId:e.process_id,
      status:'completed',exitCode:0,descendantStatus:'settled'}))}
  return {record,outcome,material,closure}
}
test('a consumed historical intermediate can be retired without certifying current files',()=>{
  const {record,outcome,material,closure}=setup(), before=structuredClone(outcome)
  verifyPriorRetiredCalculation(record,outcome,'new-pause',material,[closure])
  assert.deepEqual(outcome,before)
  outcome.reason='calculation_workload_receipt_or_material_missing'
  verifyPriorRetiredCalculation(record,outcome,'new-pause',material,[closure])
})
const failures: Array<[string,(f: ReturnType<typeof setup>)=>void]>=[
  ['pause requested this checkpoint',f=>{f.record.stop={pauseOperationIds:['new-pause']} as NonNullable<CalculationRecord['stop']>}],
  ['current failure on another missing file',f=>{f.outcome.reason="ENOENT: no such file or directory, realpath '/math/work/other'"}],
  ['source read after a body change',f=>{f.material.producer_ledger.content+=' '}],
  ['incomplete original native command ancestry',f=>{f.closure.commands.pop()}],
  ['wrong retirement command',f=>{f.material.selectors.retirement_argv=['unrelated command']}],
  ['unknown exit code',f=>{f.closure.commands[0]={...f.closure.commands[0]!,exitCode:null}}],
  ['unaccounted missing output',f=>{f.material.missing_receipt_files.push({...f.material.missing_receipt_files[0]!,path:workspace+'/other'})}],
  ['successor does not consume this inventory',f=>{f.material.selectors.successor_prior_ledger=['absent']}],
  ['retirement declared for substituted material',f=>{f.material.retired_files[0]!.identity=identity('wrong')}],
]
for (const [name,modify] of failures) test(name,()=>{
  const fixture=setup(); modify(fixture)
  assert.throws(()=>verifyPriorRetiredCalculation(fixture.record,fixture.outcome,'new-pause',fixture.material,[fixture.closure]),/calculation_retirement_/)
})
