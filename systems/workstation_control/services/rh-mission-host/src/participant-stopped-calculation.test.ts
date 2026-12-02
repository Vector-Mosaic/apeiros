import assert from 'node:assert/strict'
import test from 'node:test'
import { calculationPlanDigest, type CalculationRecord } from './participant-calculations.js'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantRecoveryReference } from './participant-state.js'
import { matchLostCalculationProof, verifyUnlaunchedCalculation } from './participant-stopped-calculation.js'

function example() {
  const pin = (file:string) => ({path:'/workspace/'+file,bytes:100,sha256:'8'.repeat(64)})
  const plan = {calculationId:'F4',stateReceiptPath:'/workspace/end',progress:{reference:'/workspace/progress'},
    runToken:'original-run',source:{identity:'source-digest',reference:'source-ref'}} as CalculationRecord['plan']
  const registration = {registeredBy:{executionId:'execution',nativeThreadId:'original-thread',participantId:'participant'},
    missionId:'bsd',launchScope:{custodyId:'original-session',afterCommandSequence:19},
    workspaceRoot:'/workspace',registrationOperationId:'register',createdAt:'then',plan,
    admission:{state:'supported',planDigest:calculationPlanDigest(plan),evidence:{}}} as CalculationRecord
  const check:JsonObject = {calculation_id:'F4',execution_id:'execution',participant_id:'participant',
    native_thread_id:'original-thread',workspace_root:'/workspace',registration_operation_id:'register',registered_at:'then',
    source_identity:'source-digest',source_reference:'source-ref',receipt_path:plan.stateReceiptPath,plan_sha256:registration.admission.planDigest,
    launch_scope:{...registration.launchScope},registration_sha256:'7'.repeat(64),registration:{sha256:'7'.repeat(64)},
    original_managed_terminal:null,original_native_target:null,original_native_observation:null,
    outcome:'completed_by_receipt',files:[pin('data')],receipt:pin('end'),receipt_sha256:'8'.repeat(64),receipt_exit_code:0,
    completed_units:12,total_units:12}
  const receipt = {operationId:'original-child',evidence:{payloadSha256:'9'.repeat(64)}} as ParticipantRecoveryReference
  const verified = {missionId:'bsd',checks:[check]}
  return {check,registration,verified,match:()=>matchLostCalculationProof(registration,receipt,verified)}
}

test('saved workload evidence is scoped to the original calculation, registration, plan and native custody',()=>{
  const f=example(), matched=f.match()
  assert.equal(matched?.outcome,'completed_by_receipt')
  assert.equal(matched?.registrationSha256,'7'.repeat(64))
  assert.equal(matched?.recoveryEvidenceSha256,'9'.repeat(64))
  f.verified.checks=[]; assert.equal(f.match(),null)
  f.verified.checks=[f.check,f.check]; assert.throws(f.match,/registration_changed/)
  for (const [key,value] of Object.entries({execution_id:'different',native_thread_id:'different',registered_at:'different',
    plan_sha256:'0'.repeat(64),source_identity:'other',receipt_path:'/workspace/wrong',original_native_target:{},
    launch_scope:{custodyId:'maintenance-session',afterCommandSequence:19},
    receipt:{path:'/different/root',sha256:'8'.repeat(64),bytes:1}})) {
    f.verified.checks=[{...f.check,[key]:value}]; assert.throws(f.match,/registration_changed/)
  }
})

test('an interrupted workload gives file and progress pins with its original partial count',()=>{
  const f=example()
  Object.assign(f.check,{outcome:'interrupted_with_partial_files',progress:{path:'/workspace/progress',bytes:20,sha256:'6'.repeat(64)},
    progress_sha256:'6'.repeat(64),completed_units:3,total_units:12})
  delete f.check.receipt_sha256;delete f.check.receipt
  const proof=f.match()
  assert.equal(proof?.outcome,'interrupted_with_partial_files')
  assert.equal(proof?.completedUnits,3)
  assert.equal(proof?.outcome==='interrupted_with_partial_files' && proof.progress.sha256,'6'.repeat(64))
  f.check.files=[{path:'/workspace/sub/../../escape',bytes:3,sha256:'a'.repeat(64)}];assert.throws(f.match,/registration_changed/)
})

test('an unlaunched registration requires the exact closed original Session and matching held command frontier', () => {
  const {registration} = example()
  const observation = {state:'not_launched' as const,reason:'complete_held_interval_without_launch',disposition:'unresolved' as const,
    target:null,nativeOutcome:null,settlement:null,receipt:null,files:[]}
  const record = {...registration,schemaVersion:'workstation_control.rh_calculation_custody.v1' as const,
    scopeTransitions:[],observation,target:null,stop:null,retainedTerminal:null}
  const report = {calculation_id:record.plan.calculationId,...observation}
  const execution = {...record.registeredBy,workspaceRoot:record.workspaceRoot}
  const closed = {executionId:execution.executionId,nativeThreadId:execution.nativeThreadId,custodyId:record.launchScope.custodyId,
    closedAt:'2026-11-27T11:55:00Z',commands:[],finalCommandSequence:record.launchScope.afterCommandSequence}
  verifyUnlaunchedCalculation(record,report,record.missionId,execution,[closed])
  for (const wrong of [{...closed,finalCommandSequence:closed.finalCommandSequence+1},{...closed,custodyId:'other-session'},
    {...closed,executionId:'another-execution'}]) {
    assert.throws(()=>verifyUnlaunchedCalculation(record,report,record.missionId,execution,[wrong]),/unlaunched_calculation_original_changed/)
  }
  assert.throws(()=>verifyUnlaunchedCalculation({...record,observation:null},report,record.missionId,execution,[closed]),/unlaunched_calculation_original_changed/)
  for (const heldInterval of [{custodyId:'other',afterCommandSequence:18,throughCommandSequence:19},
    {custodyId:'original-session',afterCommandSequence:18,throughCommandSequence:20},
    {custodyId:'original-session',afterCommandSequence:20,throughCommandSequence:19}]) {
    const changed = {...observation, heldInterval}
    assert.throws(()=>verifyUnlaunchedCalculation({...record,observation:changed},{...report,heldInterval},record.missionId,execution,[closed]),
      /unlaunched_calculation_original_changed/)
  }
})

test('matchLostCalculationProof verifies failed_without_receipt_before_crash and not_launched_before_crash strictly', () => {
  const f = example()
  const receiptRef = { operationId: 'original-child', evidence: { payloadSha256: '9'.repeat(64) } } as ParticipantRecoveryReference
  const target = { executionId: 'execution', participantId: 'participant', nativeThreadId: 'original-thread',
    turnId: 'turn-1', itemId: 'item-1', processId: 'proc-1' }
  const failedObs: CalculationRecord['observation'] = {
    state: 'pending', reason: 'calculation_workload_receipt_or_material_missing', disposition: 'unresolved',
    target, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      executionId: 'execution', custodyId: 'original-session', operationId: 'poll-1', state: 'completed', reason: null,
      result: { itemId: 'item-1', turnId: 'turn-1', processId: 'proc-1', totalOutputBytes: 0, omittedOutputBytes: 0,
        outputScope: 'retained_head_tail_snapshot', outputOwner: 'original_native_operation', exited: true, exitCode: 1,
        controlApplied: false, descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true },
    },
  }
  const failedRecord: CalculationRecord = { ...f.registration, schemaVersion: 'workstation_control.rh_calculation_custody.v1',
    scopeTransitions: [], target, stop: null, retainedTerminal: null, observation: failedObs }
  const failedCheck: JsonObject = {
    ...f.check, outcome: 'failed_without_receipt_before_crash', receipt_absent: true, receipt_sha256: null,
    original_native_target: target, original_native_observation: failedObs as unknown as JsonObject,
  }
  delete failedCheck.files; delete failedCheck.receipt; delete failedCheck.receipt_exit_code
  delete failedCheck.completed_units; delete failedCheck.total_units

  const matchedFailed = matchLostCalculationProof(failedRecord, receiptRef, { missionId: 'bsd', checks: [failedCheck] })
  assert.deepEqual(matchedFailed, {
    calculationId: 'F4', custodyId: 'original-session', registrationSha256: '7'.repeat(64),
    recoveryEvidenceSha256: '9'.repeat(64), operationId: 'original-child',
    files: [], completedUnits: 0, totalUnits: 0, outcome: 'failed_without_receipt_before_crash', receiptAbsent: true,
  })
  for (const mutate of [
    (c: JsonObject) => { c.receipt_absent = false },
    (c: JsonObject) => { c.receipt_sha256 = '1'.repeat(64) },
    (c: JsonObject) => { c.original_native_target = null },
    (c: JsonObject) => { (((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).result as JsonObject).exitCode = 0 },
  ]) {
    const bad = structuredClone(failedCheck); mutate(bad)
    assert.throws(() => matchLostCalculationProof(failedRecord, receiptRef, { missionId: 'bsd', checks: [bad] }), /registration_changed/)
  }

  const unlaunchedObs: CalculationRecord['observation'] = {
    state: 'not_launched', reason: 'complete_held_interval_without_launch', disposition: 'unresolved',
    target: null, receipt: null, files: [], settlement: null, nativeOutcome: null,
  }
  const unlaunchedRecord: CalculationRecord = { ...f.registration, schemaVersion: 'workstation_control.rh_calculation_custody.v1',
    scopeTransitions: [], target: null, stop: null, retainedTerminal: null, observation: unlaunchedObs }
  const unlaunchedCheck: JsonObject = {
    ...failedCheck, outcome: 'not_launched_before_crash', original_native_target: null,
    original_native_observation: unlaunchedObs as unknown as JsonObject,
  }
  const matchedUnlaunched = matchLostCalculationProof(unlaunchedRecord, receiptRef, { missionId: 'bsd', checks: [unlaunchedCheck] })
  assert.deepEqual(matchedUnlaunched, {
    calculationId: 'F4', custodyId: 'original-session', registrationSha256: '7'.repeat(64),
    recoveryEvidenceSha256: '9'.repeat(64), operationId: 'original-child',
    files: [], completedUnits: 0, totalUnits: 0, outcome: 'not_launched_before_crash', receiptAbsent: true,
  })
  assert.throws(() => matchLostCalculationProof(unlaunchedRecord, receiptRef,
    { missionId: 'bsd', checks: [{ ...unlaunchedCheck, receipt_absent: false }] }), /registration_changed/)
  assert.throws(() => matchLostCalculationProof({ ...unlaunchedRecord, target }, receiptRef,
    { missionId: 'bsd', checks: [unlaunchedCheck] }), /registration_changed/)

  // Pre-crash not_launched and failed_without_receipt accept admission.state === 'unverified',
  // reject invalid admission states, while unbound crash outcomes still require 'supported'.
  const unverifiedAdmission = { ...f.registration.admission, state: 'unverified' as const,
    evidence: { reason: 'actual_demonstration_original_unavailable' } }
  const matchedUnverifiedUnlaunched = matchLostCalculationProof(
    { ...unlaunchedRecord, admission: unverifiedAdmission }, receiptRef, { missionId: 'bsd', checks: [unlaunchedCheck] })
  assert.deepEqual(matchedUnverifiedUnlaunched, matchedUnlaunched)
  const matchedUnverifiedFailed = matchLostCalculationProof(
    { ...failedRecord, admission: unverifiedAdmission }, receiptRef, { missionId: 'bsd', checks: [failedCheck] })
  assert.deepEqual(matchedUnverifiedFailed, matchedFailed)

  const bogusAdmission = { ...f.registration.admission, state: 'rejected' as unknown as 'supported' }
  assert.throws(() => matchLostCalculationProof({ ...unlaunchedRecord, admission: bogusAdmission }, receiptRef,
    { missionId: 'bsd', checks: [unlaunchedCheck] }), /registration_changed/)
  assert.throws(() => matchLostCalculationProof({ ...failedRecord, admission: bogusAdmission }, receiptRef,
    { missionId: 'bsd', checks: [failedCheck] }), /registration_changed/)

  // Unbound completed_by_receipt and interrupted_with_partial_files still reject 'unverified'.
  assert.throws(() => matchLostCalculationProof({ ...f.registration, admission: unverifiedAdmission }, receiptRef,
    { missionId: 'bsd', checks: [f.check] }), /registration_changed/)
  const interruptedCheck: JsonObject = {
    ...f.check, outcome: 'interrupted_with_partial_files',
    progress: { path: '/workspace/progress', bytes: 20, sha256: '6'.repeat(64) },
    progress_sha256: '6'.repeat(64), completed_units: 3, total_units: 12,
  }
  delete interruptedCheck.receipt_sha256; delete interruptedCheck.receipt; delete interruptedCheck.receipt_exit_code
  assert.throws(() => matchLostCalculationProof({ ...f.registration, admission: unverifiedAdmission }, receiptRef,
    { missionId: 'bsd', checks: [interruptedCheck] }), /registration_changed/)
})

test('matchLostCalculationProof verifies completed_by_verified_receipt_before_crash strictly', () => {
  const f = example()
  const receiptRef = { operationId: 'original-child', evidence: { payloadSha256: '9'.repeat(64) } } as ParticipantRecoveryReference
  const target = { executionId: 'execution', participantId: 'participant', nativeThreadId: 'original-thread',
    turnId: 'turn-1', itemId: 'item-1', processId: 'proc-1' }
  const oversizedObs: CalculationRecord['observation'] = {
    state: 'pending', reason: 'calculation_metadata_file_invalid', disposition: 'unresolved',
    target, receipt: null, files: [],
    settlement: { source: 'original_native_command_owner', descendantStatus: 'settled' },
    nativeOutcome: {
      executionId: 'execution', custodyId: 'original-session', operationId: 'poll-1', state: 'completed', reason: null,
      result: { itemId: 'item-1', turnId: 'turn-1', processId: 'proc-1', totalOutputBytes: 0, omittedOutputBytes: 0,
        outputScope: 'retained_head_tail_snapshot', outputOwner: 'original_native_operation', exited: true, exitCode: 0,
        controlApplied: false, descendantStatus: 'settled', error: null, snapshotMode: 'current', sourceCommandMatches: true },
    },
  }
  const record: CalculationRecord = { ...f.registration, schemaVersion: 'workstation_control.rh_calculation_custody.v1',
    scopeTransitions: [], target, stop: null, retainedTerminal: null, observation: oversizedObs }
  const check: JsonObject = {
    ...f.check, outcome: 'completed_by_verified_receipt_before_crash',
    original_native_target: target, original_native_observation: oversizedObs as unknown as JsonObject,
  }
  const matched = matchLostCalculationProof(record, receiptRef, { missionId: 'bsd', checks: [check] })
  assert.deepEqual(matched, {
    calculationId: 'F4', custodyId: 'original-session', registrationSha256: '7'.repeat(64),
    recoveryEvidenceSha256: '9'.repeat(64), operationId: 'original-child',
    files: [{ path: '/workspace/data', bytes: 100, sha256: '8'.repeat(64) }],
    completedUnits: 12, totalUnits: 12,
    outcome: 'completed_by_verified_receipt_before_crash',
    receipt: { path: '/workspace/end', bytes: 100, sha256: '8'.repeat(64) },
  })
  for (const mutate of [
    (c: JsonObject) => { (c.original_native_observation as JsonObject).reason = 'calculation_workload_receipt_or_material_missing' },
    (c: JsonObject) => { (((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).result as JsonObject).exitCode = 1 },
    (c: JsonObject) => { (((c.original_native_observation as JsonObject).nativeOutcome as JsonObject).result as JsonObject).controlApplied = true },
    (c: JsonObject) => { c.receipt_exit_code = 1 },
    (c: JsonObject) => { c.receipt_sha256 = '0'.repeat(64) },
    (c: JsonObject) => { c.completed_units = 11 },
    (c: JsonObject) => { c.files = [] },
    (c: JsonObject) => { c.files = [{ path: '/workspace/data', bytes: 100, sha256: '8'.repeat(64) }, { path: '/workspace/data', bytes: 100, sha256: '8'.repeat(64) }] },
    (c: JsonObject) => { c.receipt = { path: '/other/end', bytes: 100, sha256: '8'.repeat(64) } },
  ]) {
    const bad = structuredClone(check); mutate(bad)
    assert.throws(() => matchLostCalculationProof(record, receiptRef, { missionId: 'bsd', checks: [bad] }), /registration_changed/)
  }
})
