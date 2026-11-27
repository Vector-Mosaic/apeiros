import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import test from 'node:test'
import type {JsonObject} from './mission-bridge.js'
import {verifyUnloadedLifecycle} from './participant-stopped-unloaded.js'

test('an interrupted archived Goal retains its completed command and accounts for every initiated tool and helper',()=>{
  const goal='Decide the outstanding comparison.', hash=createHash('sha256').update(goal).digest('hex'), t='2026-11-27T17:32:45.010Z'
  const records:JsonObject[]=[
    {type:'session_meta',thread_id:'root',parent_thread_id:null},
    {type:'thread_goal_updated',thread_id:'root',goal_status:'active',objective_sha256:hash},
    {type:'task_started',turn_id:'turn'},
    {type:'custom_tool_call',turn_id:'turn',call_id:'call',name:'exec'},
    {type:'CommandExecution',turn_id:'turn',item_id:'command',status:'completed',process_id:'p',exit_code:0},
    {type:'SubAgentActivity',turn_id:'turn',item_id:'spawn',kind:'started',child_thread_id:'native-child'},
    {type:'custom_tool_call_output',turn_id:'turn',call_id:'call',terminal:true},
    {type:'turn_aborted',turn_id:'turn',reason:'interrupted'},
    {type:'thread_goal_updated',thread_id:'root',goal_status:'paused',objective_sha256:hash},
  ].map((r,index)=>({...r,start_byte:index,end_byte:index+1,sha256:'1'.repeat(64),at:t}))
  const family={thread_id:'root',parent_thread_id:null,rollout:{bytes:records.length},current_turns:['turn'],records}
  const run=(rs:JsonObject[])=>verifyUnloadedLifecycle({...family,records:rs},goal,Date.parse(t)-1000,Date.parse(t)+1000)
  const complete=run(records)
  assert.deepEqual(complete.commands,[records[4]]);assert.deepEqual([...complete.spawned],['native-child'])
  assert.throws(()=>run(records.filter((_,i)=>i!==6)),/unfinished_work/)
  assert.throws(()=>run(records.map((r,i)=>i===6?{...r,terminal:false}:r)),/incomplete_tool_output/)
  assert.throws(()=>run(records.map((r,i)=>i===4?{...r,status:'inProgress'}:r)),/nonterminal_command/)
  assert.throws(()=>run(records.filter((_,i)=>i!==7)),/unfinished_work/)
  assert.throws(()=>run(records.map((r,i)=>i===8?{...r,goal_status:'active'}:r)),/final_goal_missing/)
  assert.throws(()=>run(records.map((r,i)=>i===8?{...r,objective_sha256:'a'.repeat(64)}:r)),/goal_changed/)
})
