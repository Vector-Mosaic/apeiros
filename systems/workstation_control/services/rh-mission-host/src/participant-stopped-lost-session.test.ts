import assert from 'node:assert/strict'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { lostSessionFamily } from './participant-stopped-lost-session.js'

function fixture() {
  const when = '2026-11-26T23:56:00.000Z', closedAt = '2026-11-26T23:58:00.000Z'
  const physical = {basis:'original_service_crash_and_maintenance_scope_closed',
    evidence_sha256:'a'.repeat(64), original_invocation:'original', maintenance_invocation:'maintenance', observed_at:closedAt}
  const members = ['open','closed','rediscovered'].map(threadId=>({threadId,parentThreadId:'root',custodyId:'maintenance-'+threadId,closed:false}))
  const state = (threadId:string) => {
    const root = threadId==='root'
    return {threadId,executionId:'e',mode:root?'goal':'turn',freshness:'fresh',lifecycle:'parking',observedAt:when,
      threadStatus:{type:'idle'},latestTurn:{id:'turn',status:'interrupted'},activeTurnId:null,pendingOwnerOperations:0,
      uncertainInputs:[],readErrors:[],commands:[],commandCoverage:root?'recovered_partial':'connection_lifetime',
      goalStatus:root?'usageLimited':null,...(!root?{internalHelperParentThreadId:'root'}:{}),control:{
        executionId:'e',custodyId:'maintenance-'+threadId,helpersCoverage:'current_family_incarnation',
        helperMembers:members,helperGeneration:3,held:true,admittedToolCalls:[],unresolvedCodeModeExecutions:[],
        admittedTools:0,activeInference:0,activeOwnerOperations:0,waitingInference:0,blockedTools:0,familyAdmittedTools:0,
        familyActiveInference:0,familyActiveOwnerOperations:0,familyWaitingInference:0,commandSequence:0}}
  }
  const helpers = members.map(m=>state(m.threadId)), native = {...state('root'),internalHelpers:helpers}
  const calculations = {status:'pending',command_coverage:'recovered_partial',observed_at:when,
    unregistered_pending_commands:[] as JsonObject[],unresolved_native_helpers:['open'],calculations:[] as JsonObject[]}
  const nativeOutputs = {status:'pending',execution_id:'e',receipts:[],pending:[{reason:'native_execution_read_not_current'},
    {reason:'native_execution_read_not_current',native_thread_id:'open'}]}
  const prior = {custodyId:'old-closed',executionId:'e',nativeThreadId:'closed',commands:[],closedAt:when,finalCommandSequence:0}
  const execution = {executionId:'e',participantId:'pi',workspaceRoot:'/w',nativeThreadId:'root',nativeCustodyId:'old-root',closedNativeCustodies:{},phase:'suspending',
    nativeCodeModeCollections:{},request:{mode:'goal'},lastNativeState:{state:'retained_execution',
      pause_operation_id:'quota',participant:native,calculations,nativeOutputs},
    nativeHelpers:Object.fromEntries(['open','closed'].map(id=>[id,{nativeThreadId:id,nativeCustodyId:'old-'+id,parentThreadId:'root',
      closedNativeCustodies:id==='closed'?{'old-closed':prior}:{},nativeCodeModeCollections:{}}])),
    failure:{execution_id:'e',site:'recover_native_participant',outcome:'unresolved',error_class:'Error',phase:'suspending',
      source_locations:['codex-thread-core/boundary','participant-host','participant-host'].map((module,i)=>({module,line:i+1,column:1}))}
  } as unknown as ParticipantExecutionRecord
  const checks:JsonObject[] = []
  const run=()=>lostSessionFamily(execution,physical,['quota'],checks)
  return {execution,physical,native,helpers,calculations,nativeOutputs,prior,run,checks}
}

test('source custody dies with unknown sequence; fresh maintenance zeros never become historic evidence',()=>{
  const f=fixture(), original=structuredClone(f.execution), recovered=f.run()
  assert.equal(recovered.closed.finalCommandSequence,null)
  assert.deepEqual(recovered.closed.lostSession,{basis:'physical_process_exit',evidenceSha256:f.physical.evidence_sha256})
  assert.deepEqual(recovered.helpers.map(h=>[h.nativeThreadId,h.custodyId,h.finalCommandSequence]),[['open','old-open',null]])
  assert.deepEqual(recovered.proof.maintenance_only_threads,['rediscovered'])
  assert.deepEqual(recovered.proof.previously_closed_helpers,['closed'])
  assert.deepEqual(f.execution,original)
  assert.deepEqual(f.run(),recovered)
})

test('refuses false parent/closure and any unresolved input, illegitimate process or new scientific action',()=>{
  const deny=(change:(f:ReturnType<typeof fixture>)=>void,pattern:RegExp)=>{
    const f=fixture();change(f);assert.throws(f.run,pattern)
  }
  deny(f=>{f.physical.maintenance_invocation=f.physical.original_invocation},/physical_scope/)
  deny(f=>{f.native.control.custodyId='old-root'},/maintenance_session/)
  deny(f=>{f.native.control.custodyId='old-closed'},/maintenance_session/)
  deny(f=>{f.native.control.commandSequence=1},/maintenance_session/)
  deny(f=>{f.native.control.familyActiveInference=1},/maintenance_session/)
  deny(f=>{f.helpers[2]!.internalHelperParentThreadId='someone-else'},/maintenance_helper/)
  deny(f=>{f.helpers[0]!.control.custodyId=f.native.control.custodyId},/maintenance_session/)
  deny(f=>{f.helpers.shift()},/family_membership/)
  deny(f=>{f.nativeOutputs.pending.pop()},/output_census/)
  deny(f=>{f.calculations.unresolved_native_helpers=[]},/old_calculation_census/)
  deny(f=>{f.calculations.unregistered_pending_commands.push({itemId:'old-work'})},/old_calculation_census/)
  deny(f=>{f.execution.failure!.site='unexpected'},/original_binding/)
  deny(f=>{f.execution.nativeCodeModeCollections={x:{collected:false} as never}},/original_binding/)
  const f=fixture()
  assert.throws(()=>lostSessionFamily(f.execution,f.physical,['other'],[]),/original_binding/)
})

test('preserves an unbound calculation as originally pending while documenting either independent result or interrupted material',()=>{
  const f=fixture()
  const report={calculation_id:'f4',state:'pending',disposition:'unresolved',reason:'original_command_coverage_incomplete',
    nativeOutcome:null,target:null,settlement:null,receipt:null,files:[]}
  f.calculations.calculations.push(report)
  assert.throws(f.run,/calculation_unaccounted/)
  const check:JsonObject={execution_id:'e',participant_id:'pi',workspace_root:'/w',native_thread_id:'root',
    launch_scope:{custodyId:'old-root',afterCommandSequence:4},registration:{sha256:'1'.repeat(64)},
    original_native_target:null,original_native_observation:null,original_managed_terminal:null,progress:{sha256:'2'.repeat(64)},calculation_id:'f4',outcome:'interrupted_with_partial_files',
    registration_sha256:'1'.repeat(64),progress_sha256:'2'.repeat(64),completed_units:14981,total_units:64214,
    files:[{sha256:'3'.repeat(64),bytes:1000}]}
  f.checks.push(check)
  assert.deepEqual(f.run().proof.calculation_checks,[check])
  assert.equal(report.state,'pending')
  check.receipt_sha256='4'.repeat(64)
  assert.throws(f.run,/partial_evidence/)
  check.outcome='completed_by_receipt';check.receipt={sha256:'4'.repeat(64)};check.receipt_exit_code=0;check.completed_units=64214
  assert.deepEqual(f.run().proof.calculation_checks,[check])
  f.checks.push({...check,calculation_id:'other'})
  assert.throws(f.run,/extra_calculation_check/)
})

test('power-loss recovery accepts running/completed/suspended failure phases, complete goals, already-settled reports, and pre-crash failed/unlaunched checks',()=>{
  for (const phase of ['running', 'completed', 'suspending', 'suspended']) {
    const f = fixture()
    f.execution.failure!.phase = phase as never
    f.native.goalStatus = phase === 'completed' ? 'complete' : 'paused'
    assert.equal(f.run().closed.finalCommandSequence, null)
  }
  const badPhase = fixture(); badPhase.execution.failure!.phase = 'failed' as never
  assert.throws(badPhase.run, /original_binding/)
  const badGoal = fixture(); badGoal.native.goalStatus = 'active'
  assert.throws(badGoal.run, /original_binding/)

  // Already-settled terminal report states require no ownerCheck and reject tampering.
  const target = { executionId: 'e', participantId: 'pi', nativeThreadId: 'root', turnId: 't1', itemId: 'i1', processId: 'p1' }
  const settled = fixture()
  settled.calculations.calculations.push(
    { calculation_id: 'hist', state: 'historical_terminal', reason: 'historical_terminal_material_unavailable',
      disposition: 'unresolved', target, settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
      nativeOutcome: { state: 'completed', custodyId: 'old-root', result: { exited: true, exitCode: 0 } }, receipt: null, files: [] },
    { calculation_id: 'phys', state: 'physically_closed', reason: 'original_process_scope_closed_after_host_crash',
      disposition: 'completed', target: null, settlement: { source: 'authenticated_stopped_service_recovery' },
      nativeOutcome: null, receipt: null, files: [] },
    { calculation_id: 'fail', state: 'failed_without_receipt', reason: 'calculation_workload_receipt_or_material_missing',
      disposition: 'unresolved', target, settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
      nativeOutcome: { state: 'completed', custodyId: 'old-root', result: { exited: true, exitCode: 2 } }, receipt: null, files: [] },
  )
  assert.deepEqual(settled.run().proof.calculation_checks, [])
  // Providing an ownerCheck for an already-settled report must fail closed.
  settled.checks.push({ calculation_id: 'hist', execution_id: 'e' })
  assert.throws(settled.run, /historical_terminal_changed/)
  settled.checks.pop()
  // Tampering exitCode=0 on failed_without_receipt fails closed.
  ;(((settled.calculations.calculations[2]!.nativeOutcome as JsonObject).result as JsonObject).exitCode) = 0
  assert.throws(settled.run, /failed_without_receipt_changed/)

  // New pending outcomes: failed_without_receipt_before_crash & not_launched_before_crash.
  const f = fixture()
  const failedObs: JsonObject = {
    state: 'pending', reason: 'calculation_workload_receipt_or_material_missing', disposition: 'unresolved',
    target, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      state: 'completed', executionId: 'e', custodyId: 'old-root', operationId: 'op-1', reason: null,
      result: { exited: true, exitCode: 1, sourceCommandMatches: true, controlApplied: false,
        itemId: target.itemId, turnId: target.turnId, processId: target.processId, descendantStatus: 'settled' },
    },
  }
  const notLaunchedObs: JsonObject = {
    state: 'not_launched', reason: 'complete_held_interval_without_launch', disposition: 'unresolved',
    target: null, receipt: null, files: [], settlement: null, nativeOutcome: null,
  }
  f.calculations.calculations.push(
    { calculation_id: 'failed-pre', state: 'pending', disposition: 'unresolved', reason: 'original_command_coverage_incomplete',
      target, settlement: null, nativeOutcome: null, receipt: null, files: [] },
    { calculation_id: 'unlaunched-pre', state: 'pending', disposition: 'unresolved', reason: 'original_command_coverage_incomplete',
      target: null, settlement: null, nativeOutcome: null, receipt: null, files: [] },
  )
  const failedCheck: JsonObject = {
    calculation_id: 'failed-pre', execution_id: 'e', participant_id: 'pi', workspace_root: '/w', native_thread_id: 'root',
    launch_scope: { custodyId: 'old-root', afterCommandSequence: 2 }, registration: { sha256: '1'.repeat(64) },
    registration_sha256: '1'.repeat(64), original_managed_terminal: null,
    original_native_target: target, original_native_observation: failedObs,
    outcome: 'failed_without_receipt_before_crash', receipt_absent: true, receipt_sha256: null,
  }
  const unlaunchedCheck: JsonObject = {
    calculation_id: 'unlaunched-pre', execution_id: 'e', participant_id: 'pi', workspace_root: '/w', native_thread_id: 'root',
    launch_scope: { custodyId: 'old-root', afterCommandSequence: 3 }, registration: { sha256: '2'.repeat(64) },
    registration_sha256: '2'.repeat(64), original_managed_terminal: null,
    original_native_target: null, original_native_observation: notLaunchedObs,
    outcome: 'not_launched_before_crash', receipt_absent: true, receipt_sha256: null,
  }
  f.checks.push(failedCheck, unlaunchedCheck)
  assert.deepEqual(f.run().proof.calculation_checks, [failedCheck, unlaunchedCheck])

  // Negative checks for failed_without_receipt_before_crash.
  for (const mutate of [
    (c: JsonObject) => { c.receipt_absent = false },
    (c: JsonObject) => { c.receipt_sha256 = '3'.repeat(64) },
    (c: JsonObject) => { ((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).custodyId = 'other' },
    (c: JsonObject) => { (((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).result as JsonObject).exitCode = 0 },
    (c: JsonObject) => { (((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).result as JsonObject).controlApplied = true },
    (c: JsonObject) => { (c.original_native_target as JsonObject).processId = 'wrong' },
  ]) {
    const bad = structuredClone(failedCheck); mutate(bad)
    f.checks[0] = bad
    assert.throws(f.run, /failed_before_crash_evidence_missing/)
  }
  f.checks[0] = failedCheck

  // Negative checks for not_launched_before_crash.
  for (const mutate of [
    (c: JsonObject) => { c.receipt_absent = false },
    (c: JsonObject) => { c.receipt_sha256 = '3'.repeat(64) },
    (c: JsonObject) => { (c.original_native_observation as JsonObject).state = 'pending' },
    (c: JsonObject) => { c.original_native_target = target },
  ]) {
    const bad = structuredClone(unlaunchedCheck); mutate(bad)
    f.checks[1] = bad
    assert.throws(f.run, /not_launched_evidence_missing/)
  }
})

test('preserves untouched pre-crash lastNativeState (wrapped parked/retained_execution and unwrapped direct readback) and fails closed on tampering', () => {
  const when = '2026-12-02T18:50:00.000Z', closedAt = '2026-12-02T19:00:00.000Z'
  const physical = {
    basis: 'original_service_crash_and_maintenance_scope_closed',
    evidence_sha256: 'b'.repeat(64),
    original_invocation: 'orig-inv',
    maintenance_invocation: 'maint-inv',
    observed_at: closedAt,
  }
  const target = { executionId: 'e', participantId: 'pi', nativeThreadId: 'root', turnId: 't1', itemId: 'i1', processId: 'p1' }

  const makeWrapped = (opts: { mode?: 'goal' | 'turn'; state?: 'parked' | 'retained_execution'; calcStatus?: 'ready' | 'pending'; unregistered?: JsonObject[] } = {}) => {
    const mode = opts.mode ?? 'goal'
    const state = opts.state ?? 'parked'
    const members = [
      { threadId: 'open', parentThreadId: 'root', custodyId: 'old-open', closed: false },
      { threadId: 'closed', parentThreadId: 'root', custodyId: 'old-closed', closed: true },
    ]
    const native: JsonObject = {
      threadId: 'root', executionId: 'e', mode, freshness: 'fresh',
      lifecycle: state === 'parked' ? 'suspended' : 'parking',
      observedAt: when, threadStatus: { type: 'idle' }, latestTurn: { id: 't1', status: 'completed' },
      activeTurnId: state === 'parked' ? null : 't-live',
      pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [],
      commands: [{ itemId: 'c1', status: 'completed', descendantStatus: 'settled' }],
      commandCoverage: 'connection_lifetime',
      goalStatus: mode === 'goal' ? 'usageLimited' : null,
      control: {
        executionId: 'e', custodyId: 'old-root', helpersCoverage: 'current_family_incarnation',
        helperMembers: members, helperGeneration: 2, held: true,
        waitingInference: state === 'parked' ? 0 : 1, blockedTools: 0, commandSequence: 5,
      },
    }
    const calculations: JsonObject = {
      status: opts.calcStatus ?? (state === 'parked' ? 'ready' : 'pending'),
      command_coverage: 'connection_lifetime',
      observed_at: when,
      unregistered_pending_commands: opts.unregistered ?? [],
      unresolved_native_helpers: [],
      calculations: [
        { calculation_id: 'c-done', state: 'stopped', reason: 'closed_native_terminal_workload_state_retained',
          disposition: 'completed', target, receipt: { calculationId: 'c-done', disposition: 'completed' },
          settlement: { source: 'original_closed_native_command', descendantStatus: 'settled' }, nativeOutcome: null, files: [] },
        { calculation_id: 'c-fail', state: 'failed_without_receipt', reason: 'calculation_workload_receipt_or_material_missing',
          disposition: 'unresolved', target, receipt: null,
          settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
          nativeOutcome: { state: 'completed', custodyId: 'old-root', result: { exited: true, exitCode: 1 } }, files: [] },
      ],
    }
    const nativeOutputs: JsonObject = { status: 'ready', execution_id: 'e', receipts: [{ id: 'out-1' }], pending: [] }
    const prior = { custodyId: 'old-closed', executionId: 'e', nativeThreadId: 'closed', commands: [], closedAt: when, finalCommandSequence: 0 }
    const execution = {
      executionId: 'e', participantId: 'pi', workspaceRoot: '/w', nativeThreadId: 'root', nativeCustodyId: 'old-root',
      closedNativeCustodies: {}, phase: 'suspending', nativeCodeModeCollections: {}, request: { mode },
      lastNativeState: { state, pause_operation_id: 'quota-1', participant: native, calculations, nativeOutputs },
      nativeHelpers: {
        open: { nativeThreadId: 'open', nativeCustodyId: 'old-open', parentThreadId: 'root', closedNativeCustodies: {}, nativeCodeModeCollections: {} },
        closed: { nativeThreadId: 'closed', nativeCustodyId: 'old-closed', parentThreadId: 'root', closedNativeCustodies: { 'old-closed': prior }, nativeCodeModeCollections: {} },
      },
      failure: {
        execution_id: 'e', site: 'recover_native_participant', outcome: 'unresolved', error_class: 'Error',
        phase: state === 'parked' ? 'suspended' : 'suspending',
        source_locations: ['codex-thread-core/boundary', 'participant-host', 'participant-host'].map((module, i) => ({ module, line: i + 1, column: 1 })),
      },
    } as unknown as ParticipantExecutionRecord
    return { execution, native, calculations, nativeOutputs }
  }

  // 1. Wrapped goal parked execution
  const parkedGoal = makeWrapped()
  const resGoal = lostSessionFamily(parkedGoal.execution, physical, ['op-pause', 'quota-1'], [])
  assert.equal(resGoal.closed.custodyId, 'old-root')
  assert.equal(resGoal.closed.finalCommandSequence, null)
  assert.deepEqual(resGoal.helpers.map(h => [h.nativeThreadId, h.custodyId]), [['open', 'old-open']])
  assert.equal(resGoal.proof.original_pause_id, 'quota-1')
  assert.equal(resGoal.proof.maintenance_root_custody_id, null)
  assert.equal(resGoal.proof.pre_crash_readback_custody_id, 'old-root')
  assert.deepEqual(resGoal.proof.previously_closed_helpers, ['closed'])
  assert.deepEqual(lostSessionFamily(parkedGoal.execution, physical, ['op-pause', 'quota-1'], []), resGoal)

  // 2. Wrapped turn parked execution
  const parkedTurn = makeWrapped({ mode: 'turn' })
  assert.equal(lostSessionFamily(parkedTurn.execution, physical, ['quota-1'], []).closed.custodyId, 'old-root')

  // 3. Wrapped retained_execution (9ddafb02 shape: unregistered pending command with ready nativeOutputs)
  const retained = makeWrapped({
    state: 'retained_execution',
    calcStatus: 'pending',
    unregistered: [{ nativeThreadId: 'open', itemId: 'exec-1', turnId: 't-1', processId: null, status: 'failed', exitCode: -1, descendantStatus: 'unestablished' }],
  })
  const resRetained = lostSessionFamily(retained.execution, physical, ['quota-1'], [])
  assert.equal(resRetained.closed.custodyId, 'old-root')
  assert.equal(resRetained.proof.maintenance_root_custody_id, null)

  // 4. Unwrapped direct operational readback (af188944 shape: failure.phase='completed', goalStatus='complete', lifecycle='suspended')
  const direct = {
    executionId: 'e-direct', participantId: 'pi', workspaceRoot: '/w', nativeThreadId: 'root', nativeCustodyId: 'old-root',
    closedNativeCustodies: {}, phase: 'suspending', nativeCodeModeCollections: {}, request: { mode: 'goal' },
    lastNativeState: {
      threadId: 'root', executionId: 'e-direct', mode: 'goal', freshness: 'fresh', lifecycle: 'suspended',
      observedAt: when, threadStatus: { type: 'idle' }, latestTurn: { id: 't1', status: 'completed' },
      activeTurnId: null, pendingOwnerOperations: 0, uncertainInputs: [], readErrors: [],
      commands: [], commandCoverage: 'connection_lifetime', goalStatus: 'complete',
      control: { executionId: 'e-direct', custodyId: 'old-root', helpersCoverage: 'current_family_incarnation', helperMembers: [], helperGeneration: 0, held: true },
    },
    nativeHelpers: {},
    failure: {
      execution_id: 'e-direct', site: 'recover_native_participant', outcome: 'unresolved', error_class: 'Error', phase: 'completed',
      source_locations: ['codex-thread-core/boundary', 'participant-host', 'participant-host'].map((module, i) => ({ module, line: i + 1, column: 1 })),
    },
  } as unknown as ParticipantExecutionRecord
  const resDirect = lostSessionFamily(direct, physical, ['op-pause', 'quota-1'], [])
  assert.equal(resDirect.closed.custodyId, 'old-root')
  assert.equal(resDirect.proof.original_pause_id, 'op-pause')
  assert.equal(resDirect.proof.maintenance_root_custody_id, null)
  assert.equal(resDirect.proof.pre_crash_readback_custody_id, 'old-root')
  assert.deepEqual(lostSessionFamily(direct, physical, ['op-pause', 'quota-1'], []), resDirect)

  // 5. Negative fail-closed mutations
  const denyWrapped = (mutate: (w: ReturnType<typeof makeWrapped>) => void, pattern: RegExp, checks: JsonObject[] = []) => {
    const w = makeWrapped()
    mutate(w)
    assert.throws(() => lostSessionFamily(w.execution, physical, ['quota-1'], checks), pattern)
  }
  denyWrapped(w => { (w.native.control as JsonObject).custodyId = 'other-custody' }, /original_binding/)
  denyWrapped(w => { w.native.observedAt = '2026-12-02T19:01:00.000Z' }, /pre_crash_session/)
  denyWrapped(w => { w.native.freshness = 'stale' }, /pre_crash_session/)
  denyWrapped(w => { w.native.readErrors = ['boom'] }, /pre_crash_session/)
  denyWrapped(w => { w.native.commandCoverage = 'recovered_partial' }, /pre_crash_session/)
  denyWrapped(w => { w.nativeOutputs.status = 'pending' }, /output_census/)
  denyWrapped(w => { (w.nativeOutputs.pending as JsonObject[]).push({ reason: 'x' }) }, /output_census/)
  denyWrapped(w => { w.calculations.status = 'pending' }, /old_calculation_census/)
  denyWrapped(w => { (w.calculations.unregistered_pending_commands as JsonObject[]).push({ itemId: 'u1' }) }, /old_calculation_census/)
  denyWrapped(w => { (w.calculations.unresolved_native_helpers as string[]).push('open') }, /old_calculation_census/)
  denyWrapped(w => { w.calculations.command_coverage = 'recovered_partial' }, /old_calculation_census/)
  denyWrapped(w => { ((w.native.control as JsonObject).helperMembers as JsonObject[])[0]!.custodyId = 'wrong' }, /pre_crash_helper/)
  denyWrapped(w => { ((w.native.control as JsonObject).helperMembers as JsonObject[]).shift() }, /family_membership/)
  denyWrapped(w => { (w.execution.lastNativeState as JsonObject).pause_operation_id = 'unknown-pause' }, /original_binding/)
  denyWrapped(() => {}, /extra_calculation_check/, [{ calculation_id: 'extra' }])

  // Negative checks on unwrapped direct readback
  const badDirectCustody = structuredClone(direct)
  ;((badDirectCustody.lastNativeState as JsonObject).control as JsonObject).custodyId = 'wrong'
  assert.throws(() => lostSessionFamily(badDirectCustody, physical, ['op-pause'], []), /pre_crash_session/)
  assert.throws(() => lostSessionFamily(direct, physical, ['op-pause'], [{ calculation_id: 'c1' }]), /pre_crash_direct_readback/)
  const badDirectLifecycle = structuredClone(direct)
  badDirectLifecycle.failure!.phase = 'running'
  ;(badDirectLifecycle.lastNativeState as JsonObject).lifecycle = 'running'
  assert.throws(() => lostSessionFamily(badDirectLifecycle, physical, ['op-pause'], []), /original_binding/)
})

test('lostSessionFamily accepts completed_by_verified_receipt_before_crash checks and physically_closed reports while rejecting tampering', () => {
  const target = { executionId: 'e', participantId: 'pi', nativeThreadId: 'root', turnId: 't1', itemId: 'i1', processId: 'p1' }
  const nativeOutcome: JsonObject = {
    state: 'completed', executionId: 'e', custodyId: 'old-root', operationId: 'op-1', reason: null,
    result: { exited: true, exitCode: 0, sourceCommandMatches: true, controlApplied: false,
      itemId: target.itemId, turnId: target.turnId, processId: target.processId, descendantStatus: 'settled' },
  }

  // 1) Already-settled physically_closed report with completed_by_verified_receipt_before_crash requires no ownerCheck and rejects tampering.
  const settled = fixture()
  const settledReport: JsonObject = {
    calculation_id: 'done-pre', state: 'physically_closed', reason: 'original_process_scope_closed_after_host_crash',
    disposition: 'completed', target, nativeOutcome, receipt: null, files: [],
    settlement: {
      source: 'authenticated_stopped_service_recovery', descendantStatus: 'settled',
      workload: { outcome: 'completed_by_verified_receipt_before_crash' },
    },
  }
  settled.calculations.calculations.push(settledReport)
  assert.deepEqual(settled.run().proof.calculation_checks, [])
  for (const mutate of [
    (r: JsonObject) => { r.disposition = 'unresolved' },
    (r: JsonObject) => { (r.settlement as JsonObject).descendantStatus = 'unestablished' },
    (r: JsonObject) => { (r.settlement as JsonObject).source = 'other' },
    (r: JsonObject) => { ((r.settlement as JsonObject).workload as JsonObject).outcome = 'completed_by_receipt' },
    (r: JsonObject) => { r.nativeOutcome = null },
  ]) {
    const f = fixture()
    const bad = structuredClone(settledReport); mutate(bad)
    f.calculations.calculations.push(bad)
    assert.throws(f.run, /calculation_physically_closed_changed/)
  }
  settled.checks.push({ calculation_id: 'done-pre', execution_id: 'e' })
  assert.throws(settled.run, /calculation_physically_closed_changed/)

  // 2) Pending report paired with completed_by_verified_receipt_before_crash ownerCheck.
  const f = fixture()
  const obs: JsonObject = {
    state: 'pending', reason: 'calculation_metadata_file_invalid', disposition: 'unresolved',
    target, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome,
  }
  f.calculations.calculations.push({
    calculation_id: 'done-pre', state: 'pending', disposition: 'unresolved', reason: 'original_command_coverage_incomplete',
    target, settlement: null, nativeOutcome: null, receipt: null, files: [],
  })
  const check: JsonObject = {
    calculation_id: 'done-pre', execution_id: 'e', participant_id: 'pi', workspace_root: '/w', native_thread_id: 'root',
    launch_scope: { custodyId: 'old-root', afterCommandSequence: 2 }, registration: { sha256: '1'.repeat(64) },
    registration_sha256: '1'.repeat(64), original_managed_terminal: null,
    original_native_target: target, original_native_observation: obs,
    outcome: 'completed_by_verified_receipt_before_crash',
    receipt: { path: '/w/receipt.json', bytes: 85000, sha256: '4'.repeat(64) },
    receipt_sha256: '4'.repeat(64), receipt_exit_code: 0,
    completed_units: 316, total_units: 316,
    files: [{ path: '/w/out-0.json', bytes: 120, sha256: '5'.repeat(64) }],
  }
  f.checks.push(check)
  assert.deepEqual(f.run().proof.calculation_checks, [check])

  for (const mutate of [
    (c: JsonObject) => { (c.original_native_observation as JsonObject).reason = 'calculation_workload_receipt_or_material_missing' },
    (c: JsonObject) => { (((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).result as JsonObject).exitCode = 1 },
    (c: JsonObject) => { (((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).result as JsonObject).controlApplied = true },
    (c: JsonObject) => { ((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).custodyId = 'other' },
    (c: JsonObject) => { (c.original_native_target as JsonObject).processId = 'wrong' },
    (c: JsonObject) => { c.receipt_sha256 = '9'.repeat(64) },
    (c: JsonObject) => { c.receipt_exit_code = 1 },
    (c: JsonObject) => { c.completed_units = 315 },
    (c: JsonObject) => { c.total_units = 0; c.completed_units = 0 },
    (c: JsonObject) => { c.files = [] },
    (c: JsonObject) => { c.files = [{ path: '/w/out-0.json', bytes: -1, sha256: '5'.repeat(64) }] },
    (c: JsonObject) => { c.files = [{ path: '/w/out-0.json', bytes: 120, sha256: 'not-a-hash' }] },
  ]) {
    const bad = structuredClone(check); mutate(bad)
    f.checks[0] = bad
    assert.throws(f.run, /completed_before_crash_evidence_missing/)
  }
})
