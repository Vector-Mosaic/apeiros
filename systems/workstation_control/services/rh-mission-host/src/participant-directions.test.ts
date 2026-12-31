import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type { JsonObject, OrganizationOperationRequest, ParticipantBinding } from './mission-bridge.js'
import { ParticipantDirectionCustody } from './participant-directions.js'
import { checkCrashPendingDirections, checkFailedHelperDirections, checkFailedScheduler } from './participant-stopped-directions.js'
import { ParticipantOperationCustody } from './participant-results.js'

const author: ParticipantBinding = { participantId: 'executive-A1', executionId: 'execution-A1', nativeThreadId: 'native-A1' }
const provision: OrganizationOperationRequest = { operation_id: 'create-team', operation: 'provision_supervisor',
  input: { responsibility_id: 'inv.apeiros.team.1', participant_id: 'p.apeiros.team.1', launch_id: 'launch.apeiros.team.1' } }
const member = (assignment_id: string) => ({ assignment_id, expected_revision: 2, expected_payload_digest: 'a'.repeat(64),
  obligations: 'Keep the open estimate.', shared_work: 'Retain the source.', reason: 'Balance continuing supervision.' })
const balance: OrganizationOperationRequest = { operation_id: 'balance-team', operation: 'balance_supervision',
  input: { ...member('first'), additional_assignments: [member('second')], source_responsibility_id: 'role1',
    expected_source_revision: 2, expected_source_payload_digest: 'b'.repeat(64), destination_responsibility_id: 'inv.apeiros.team.1',
    expected_destination_revision: 1, expected_destination_payload_digest: 'c'.repeat(64) } }
const direction = (id = 'change-one'): OrganizationOperationRequest => ({ operation_id: id, operation: 'revise_assignment',
  input: { assignment_id: 'researcher-assignment', expected_revision: 3, expected_payload_digest: 'a'.repeat(64),
    instructions: 'Examine the averaged condition; retain the original uniform argument with its actual scope.', reason: 'The consumer changed.' } })
const result = (id = 'change-one'): JsonObject => ({ operation_id: id, operation: 'revise_assignment', status: 'completed',
  result: { assignment_id: 'researcher-assignment', revision: 4 }, changes: [{ record_kind: 'assignment', record_id: 'researcher-assignment', revision: 4 }] })
const applied = () => ({ dispositions: [{ execution_id: 'researcher-execution', native_thread_id: 'researcher-native',
  native_fence: 'acknowledged', direction_delivery: 'accepted', disposition: 'continue' }],
  meaning: 'Native admission and input presentation are established; comprehension is not asserted.' })

async function fixture(t: test.TestContext) {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-directions-'))
  const directory = path.join(root, 'directions')
  const open = () => new ParticipantDirectionCustody(directory, 'mission-one', () => new Date('2026-10-29T10:00:00Z'))
  const custody = open()
  t.after(async () => { await custody.drain(); await fs.promises.rm(root, { recursive: true, force: true }) })
  const recordPath = (id: string, kind: string) => path.join(directory, 'records', `${createHash('sha256').update(JSON.stringify(id)).digest('hex')}.${kind}.json`)
  return { root, directory, custody, open, recordPath }
}

test('admission survives restart with exact original author and request before any Core result exists', async t => {
  const h = await fixture(t)
  const admitted = await h.custody.admit(direction(), author)
  assert.equal(admitted.state, 'admitted')
  assert.equal(admitted.original_result, null)
  assert.deepEqual(admitted.binding, author)
  const pending = await h.open().pending()
  assert.equal(pending.length, 1)
  assert.deepEqual(pending[0], admitted)
  assert.deepEqual(pending[0]!.request, direction())
})

test('only private supervision can be unbound and neither private command can impersonate an agent', async t => {
  const h = await fixture(t)
  for (const command of [direction(), { ...balance, operation: 'transfer_supervision' }, { ...provision, operation: 'authorize_dispatch' }]) {
    await assert.rejects(h.custody.admit(command, null), /binding_invalid/)
  }
  for (const command of [provision, balance]) {
    await assert.rejects(h.custody.admit(command, author), /binding_invalid/)
    await assert.rejects(h.custody.admit({ ...command, input: { ...command.input, instructions: 'Replace the objective.' } }, null), /host_input_invalid/)
  }
  await assert.rejects(h.custody.admit({ ...balance, input: { ...balance.input,
    additional_assignments: [{ ...member('second'), instructions: 'Edit during transfer.' }] } }, null), /host_input_invalid/)
  assert.equal(fs.existsSync(h.directory), false)
})

test('Host placement survives restart without targeting executions or discarding the unchanged assignment documents', async t => {
  const h = await fixture(t)
  for (const command of [provision, balance]) {
    const { operation_id: id, operation } = command
    const admitted = await h.open().admit(command, null)
    assert.equal(admitted.binding, null)
    assert.deepEqual(await h.open().pending(), [admitted])
    const changes = command === balance ? ['first', 'second'].map(record_id => ({ record_kind: 'assignment', record_id,
      document: { instructions: 'Retain my assignment.', responsibility_id: 'inv.apeiros.team.1' } })) : []
    const owner = { operation, operation_id: id, state: 'proposed_only', proposed_changes: changes }
    const preflight = { owner_result: owner, affected_targets: [] }
    const completed = { operation_id: id, operation, status: 'completed', result: {}, changes }
    await assert.rejects(h.open().committed(id, completed), /host_commitment_mismatch/)
    await assert.rejects(h.open().planned(id, { preflight, execution_ids: [author.executionId] }), /host_native_target/)
    await assert.rejects(h.open().planned(id, { preflight: { owner_result: owner }, execution_ids: [] }), /host_native_target/)
    await assert.rejects(h.open().planned(id, { preflight: { ...preflight, affected_targets: [{ kind: 'assignment', id: 'first' }] },
      execution_ids: [] }), /host_native_target/)
    await assert.rejects(h.open().planned(id, { preflight: { ...preflight, owner_result: { ...owner, operation: 'assign_work' } },
      execution_ids: [] }), /host_plan_mismatch/)
    const planned = await h.open().planned(id, { preflight, execution_ids: [] })
    assert.deepEqual((await h.open().read(id)).plan, { preflight, execution_ids: [] })
    await assert.rejects(h.open().committed(id, { ...completed, operation: 'revise_assignment' }), /host_commitment_mismatch/)
    assert.deepEqual(await h.open().pending(), [planned])
    const committed = await h.open().committed(id, completed)
    await assert.rejects(h.open().markApplied(id, applied()), /host_native_target/)
    assert.deepEqual(await h.open().pending(), [committed])
    const appliedRecord = await h.open().markApplied(id, { dispositions: [], deliveries: [{ state: 'accepted' }] })
    assert.deepEqual(await h.open().read(id), appliedRecord)
    assert.deepEqual(await h.open().pending(), [])
  }
})

test('cold custody rejects forged binding, native targets and application dispositions on Host records', async t => {
  const h = await fixture(t), id = provision.operation_id
  await h.custody.admit(provision, null)
  await h.custody.planned(id, { preflight: { affected_targets: [] }, execution_ids: [] })
  await h.custody.committed(id, { operation_id: id, operation: provision.operation, status: 'completed', changes: [] })
  await h.custody.markApplied(id, { dispositions: [] })
  const corrupt = async (kind: string, changes: JsonObject, error: RegExp) => {
    const file = h.recordPath(id, kind)
    const original = await fs.promises.readFile(file, 'utf8')
    await fs.promises.writeFile(file, JSON.stringify({ ...JSON.parse(original), ...changes }))
    await assert.rejects(h.open().read(id), error)
    await fs.promises.writeFile(file, original)
  }
  await corrupt('admission', { binding: author }, /binding_invalid/)
  await corrupt('planning', { plan: { preflight: { affected_targets: [] }, execution_ids: [author.executionId] } }, /host_native_target/)
  await corrupt('settlement', { evidence: applied() }, /host_native_target/)
})

test('same operation ID cannot change its request or actual original execution', async t => {
  const h = await fixture(t)
  const first = await h.custody.admit(direction(), author)
  assert.deepEqual(await h.custody.admit(direction(), author), first)
  await assert.rejects(h.custody.admit({ ...direction(), input: { ...direction().input, instructions: 'A different investigation.' } }, author), /operation_id_reused/)
  await assert.rejects(h.custody.admit(direction(), { ...author, executionId: 'successor-execution' }), /operation_id_reused/)
  assert.deepEqual((await h.custody.pending())[0]!.binding, author)
})

test('the exact original Core result remains distinct from later native application', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  const committed = await h.custody.committed('change-one', result())
  assert.equal(committed.state, 'committed')
  assert.deepEqual(committed.original_result, result())
  assert.equal(committed.application, null)
  assert.equal((await h.open().pending())[0]!.state, 'committed')
  const terminal = await h.custody.markApplied('change-one', applied())
  assert.equal(terminal.state, 'applied')
  assert.deepEqual(terminal.original_result, result())
  assert.deepEqual(terminal.application, applied())
  assert.deepEqual(await h.open().pending(), [])
  assert.deepEqual(await h.open().read('change-one'), terminal)
})

test('application cannot substitute for a missing original commitment', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await assert.rejects(h.custody.markApplied('change-one', applied()), /settlement_without_original_outcome/)
  assert.equal((await h.custody.pending())[0]!.state, 'admitted')
})

test('a different or rewritten original result cannot replace the recorded Core outcome', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await assert.rejects(h.custody.committed('change-one', result('different-operation')), /identity_mismatch/)
  const first = await h.custody.committed('change-one', result())
  assert.deepEqual(await h.custody.committed('change-one', result()), first)
  await assert.rejects(h.custody.committed('change-one', { ...result(), changes: [] }), /original_result_changed/)
})

test('settlement is immutable and does not retroactively change its earlier delivery evidence', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await h.custody.committed('change-one', result())
  const first = await h.custody.markApplied('change-one', applied())
  assert.deepEqual(await h.custody.markApplied('change-one', applied()), first)
  await assert.rejects(h.custody.markApplied('change-one', { dispositions: [], meaning: 'Pretend no recipient existed.' }), /settlement_changed/)
  await assert.rejects(h.custody.markNotCommitted('change-one', { operation_id: 'change-one', noncommit_established: true }), /settlement_changed/)
})

test('crash after settlement publication but before pending-index removal is reconciled without repeating effects', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  const before = await fs.promises.readFile(path.join(h.directory, 'pending.json'), 'utf8')
  await h.custody.committed('change-one', result())
  await h.custody.markApplied('change-one', applied())
  // Restore the exact older durable index, representing that crash boundary.
  await fs.promises.writeFile(path.join(h.directory, 'pending.json'), before, { mode: 0o600 })
  const recovered = h.open()
  assert.deepEqual(await recovered.pending(), [])
  assert.equal((await recovered.read('change-one')).state, 'applied')
  assert.deepEqual(JSON.parse(await fs.promises.readFile(path.join(h.directory, 'pending.json'), 'utf8')).operation_ids, [])
})

test('an admission published before its pending index can be completed idempotently before dispatch', async t => {
  const h = await fixture(t)
  const first = await h.custody.admit(direction(), author)
  // The Host cannot dispatch until admit returns. This represents the earlier
  // crash boundary, not deletion of an index after a running operation.
  await fs.promises.unlink(path.join(h.directory, 'pending.json'))
  const recovered = h.open()
  assert.deepEqual(await recovered.admit(direction(), author), first)
  assert.equal((await recovered.pending()).length, 1)
})

test('unknown original outcome stays pending unless the original owner establishes noncommit', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await assert.rejects(h.custody.markNotCommitted('change-one', { reply_missing: true }), /positive_noncommit_required/)
  const evidence = { owner: 'mission_organization', operation_id: 'change-one', noncommit_established: true, disposition: 'rejected_before_effect' }
  const settled = await h.custody.markNotCommitted('change-one', evidence)
  assert.equal(settled.state, 'not_committed')
  assert.equal(settled.original_result, null)
  assert.deepEqual(await h.open().pending(), [])
  await assert.rejects(h.custody.committed('change-one', result()), /noncommit_already_established/)
})

test('committed original effect cannot be erased by a later noncommit claim', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await h.custody.committed('change-one', result())
  await assert.rejects(h.custody.markNotCommitted('change-one', { operation_id: 'change-one', noncommit_established: true }), /settlement_without_original_outcome/)
  assert.equal((await h.custody.pending())[0]!.state, 'committed')
})

test('pending discovery does not scan settled history and original records remain separately addressable', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction('finished'), author)
  await h.custody.committed('finished', result('finished'))
  await h.custody.markApplied('finished', applied())
  await h.custody.admit(direction('active'), author)
  // An unreadable unrelated historical record must not turn every ordinary wake
  // into a historical inventory read. Exact original read still reports its fault.
  await fs.promises.writeFile(h.recordPath('finished', 'admission'), 'invalid historical bytes', { mode: 0o600 })
  assert.deepEqual((await h.open().pending()).map(record => record.operation_id), ['active'])
  await assert.rejects(h.open().read('finished'))
})

test('returned caller values cannot mutate retained requests, commitments or application evidence', async t => {
  const h = await fixture(t)
  const input = direction()
  const admitted = await h.custody.admit(input, author)
  input.input.instructions = 'caller mutation'
  assert.ok(admitted.binding)
  admitted.binding.participantId = 'caller mutation'
  assert.deepEqual((await h.custody.read('change-one')).request, direction())
  const original = result()
  const committed = await h.custody.committed('change-one', original)
  original.changes = []
  committed.original_result!.changes = []
  assert.deepEqual((await h.custody.read('change-one')).original_result, result())
})

test('concurrent duplicate admissions retain one exact original and reject a conflicting request', async t => {
  const h = await fixture(t)
  const values = await Promise.allSettled([
    h.custody.admit(direction(), author),
    h.custody.admit(direction(), author),
    h.custody.admit({ ...direction(), operation: 'withdraw_assignment' }, author),
  ])
  assert.deepEqual(values.map(value => value.status), ['fulfilled', 'fulfilled', 'rejected'])
  assert.equal((await h.custody.pending()).length, 1)
})

test('the custody owner rejects another Mission and an indexed missing original', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await assert.rejects(new ParticipantDirectionCustody(h.directory, 'another-mission').pending(), /pending_index_invalid/)
  await fs.promises.unlink(h.recordPath('change-one', 'admission'))
  await assert.rejects(h.open().pending(), /original_missing/)
})

test('the original preflight and affected executions survive interruption before the Core reply', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  const plan = { preflight: { target_revision: 3, target_digest: 'a'.repeat(64), disposition: 'eligible' },
    execution_ids: ['researcher-original', 'helper-original'] }
  const planned = await h.custody.planned('change-one', plan)
  assert.equal(planned.state, 'admitted')
  assert.equal(planned.original_result, null)
  assert.deepEqual((await h.open().pending())[0]!.plan, plan)
  // The recovered Core result does not replace the original affected execution
  // selection with whoever currently holds the work.
  await h.open().committed('change-one', result())
  assert.deepEqual((await h.open().read('change-one')).plan, plan)
  assert.deepEqual(await h.custody.planned('change-one', plan), await h.open().read('change-one'))
})

test('a later holder or changed preflight cannot rewrite an already retained direction plan', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  const plan = { preflight: { target_revision: 3 }, execution_ids: ['researcher-original'] }
  await h.custody.planned('change-one', plan)
  await assert.rejects(h.custody.planned('change-one', { ...plan, execution_ids: ['researcher-successor'] }), /original_plan_changed/)
  await assert.rejects(h.custody.planned('change-one', { ...plan, preflight: { target_revision: 4 } }), /original_plan_changed/)
  plan.execution_ids.push('caller mutation')
  assert.deepEqual((await h.custody.read('change-one')).plan!.execution_ids, ['researcher-original'])
})

test('a recorded original outcome is preserved even if its plan is missing, without inventing retrospective preflight', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await h.custody.committed('change-one', result())
  assert.equal((await h.custody.read('change-one')).plan, null)
  await assert.rejects(h.custody.planned('change-one', { preflight: {}, execution_ids: [] }), /plan_cannot_follow_outcome/)
  assert.deepEqual((await h.custody.read('change-one')).original_result, result())
})

test('a direction plan requires distinct actual execution identities without a fixed participant count', async t => {
  const h = await fixture(t)
  await h.custody.admit(direction(), author)
  await assert.rejects(h.custody.planned('change-one', { preflight: {}, execution_ids: ['same', 'same'] }), /duplicate_execution/)
  await h.custody.planned('change-one', { preflight: { no_active_recipient: true }, execution_ids: [] })
  assert.deepEqual((await h.custody.read('change-one')).plan!.execution_ids, [])
})


test('self-stopped scheduler settles only the specific original Core noncommits after competing writers have exited', async t => {
  const h = await fixture(t)
  const original = {operation_id:'assignment',operation:'assign_work',input:{instructions:'Investigate the bound.'}}
  const admitted = await h.custody.admit(original, author)
  await h.custody.planned('assignment',{execution_ids:[],preflight:{outcome:'eligible'}})
  const stop = 'original-pause', observedAt = '2026-11-24T14:31:00Z', invocation = 'original-unit'
  const disposition = {operation_id:'assignment',operation:'assign_work',request_digest:admitted.request_digest,core_state:'no_command_result'}
  const failure = {site:'read_started_participant',error_class:'MissionBridgeError',outcome:'unresolved',execution_id:author.executionId,
    owner_command:{action:'read_organization',owner_failure_diagnostic:{stage:'owner_open',sqlite_errorname:'SQLITE_BUSY_RECOVERY',sqlite_errorcode:261}}}
  const record = {schema_version:'workstation_control.rh_stopped_scheduler_failure.v1',mission_id:'mission-one',release_sha:'donor',
    pause_id:stop,invocation_id:invocation,host_pid:25,failure,directions:[disposition],core_checked_at:observedAt}
  const participants = {executions:[author],pending_direction_operations:['assignment'],stopping:false,restriction_active:true}
  const input = {missionId:'mission-one',release:'donor',pauseId:stop,operationId:'cold-original',receiptDigest:'a'.repeat(64),
    record,host:{initialized:true,closing:false,participants},pauses:[{reason:'operator',operation_id:stop,detail:'Native operator requested this Host to stop.'}],
    before:{unit:{InvocationID:invocation,MainPID:'25',ActiveState:'deactivating'}},after:{observed_at:observedAt},directions:h.open()}
  const [decision] = await checkFailedScheduler(input)
  assert.equal(decision?.operationId,'assignment'); assert.equal((await h.custody.read('assignment')).state,'admitted')
  const rejected = async (changes: Partial<typeof record>) =>
    assert.rejects(checkFailedScheduler({...input,record:{...record,...changes}}),/failed_scheduler_or_direction/)
  await rejected({host_pid:26})
  await rejected({core_checked_at:'2026-11-24T14:30:59Z'})
  await rejected({directions:[{...disposition,core_state:'unknown'}]})
  await rejected({directions:[{...disposition,request_digest:'b'.repeat(64)}]})
  await rejected({failure:{...failure,site:'another_read'}})
  await assert.rejects(checkFailedScheduler({...input,host:{...input.host,participants:{...participants,
    executions:[{...author,nativeThreadId:'other-curator'}]}}}),/failed_scheduler_or_direction/)
  await assert.rejects(checkFailedScheduler({...input,host:{...input.host,participants:{...participants,
    pending_direction_operations:['assignment','unaccounted']}}}),/failed_scheduler_or_direction/)
  await h.custody.markNotCommitted('assignment',decision!.evidence)
  assert.deepEqual((await checkFailedScheduler({...input,directions:h.open()}))[0],decision)
  const final = await h.open().read('assignment')
  assert.deepEqual(final.request,original); assert.deepEqual(final.binding,author)
  assert.equal(final.state,'not_committed'); assert.equal(final.original_result,null)
  assert.deepEqual(await h.open().readStoppedPendingIds(),[])

  const id = provision.operation_id, privateRow = await h.open().admit(provision, null)
  await h.open().planned(id, { preflight: { affected_targets: [] }, execution_ids: [] })
  const summary = { operation_id: id, operation: provision.operation, request_digest: privateRow.request_digest,
    core_state: 'no_command_result' }
  const mixed = { ...input, directions: h.open(), record: { ...record, directions: [disposition, summary] },
    host: { ...input.host, participants: { ...participants, pending_direction_operations: ['assignment', id] } } }
  assert.deepEqual((await checkFailedScheduler(mixed)).map(item => item.operationId), ['assignment', id])
  await assert.rejects(checkFailedScheduler({ ...mixed, record: { ...mixed.record,
    directions: [disposition, { ...summary, binding: author }] } }), /failed_scheduler_or_direction/)
  await assert.rejects(checkFailedScheduler({ ...mixed, host: { ...mixed.host, participants: {
    ...mixed.host.participants, executions: [{ ...author, participantId: 'wrong-author' }] } } }), /failed_scheduler_or_direction/)
})

test('stopped crash can establish a private noncommit only for the exact uncommitted Host plan at the closed cut', async t => {
  const h = await fixture(t)
  const id = balance.operation_id, admitted = await h.custody.admit(balance, null)
  const row = { operation_id: id, operation: balance.operation, request_digest: admitted.request_digest,
    core_state: 'no_command_result' }
  const observed = '2026-12-01T12:05:00Z'
  const record = { schema_version: 'workstation_control.rh_stopped_crash_pending_directions.v1',
    mission_id: 'mission-one', release_sha: 'donor', pause_id: 'held', invocation_id: 'unit', core_checked_at: observed, directions: [row] }
  const input = { missionId: 'mission-one', release: 'donor', pauseId: 'held', operationId: 'recovery', receiptDigest: 'd'.repeat(64),
    maintenanceInvocation: 'unit', physicalObservedAt: observed, baselines: [], record, directions: h.open() }
  await assert.rejects(checkCrashPendingDirections(input), /failed_scheduler_or_direction/)
  await h.custody.planned(id, { preflight: { affected_targets: [] }, execution_ids: [] })
  const decisions = await checkCrashPendingDirections(input)
  assert.deepEqual(decisions.map(item => item.operationId), [id])
  for (const bad of [{ operation: 'transfer_supervision' }, { request_digest: 'a'.repeat(64) }, { core_state: 'unknown' },
    { binding: author }, { execution_ids: [author.executionId] }]) {
    await assert.rejects(checkCrashPendingDirections({ ...input, record: { ...record, directions: [{ ...row, ...bad }] } }),
      /failed_scheduler_or_direction/)
  }
  await assert.rejects(checkCrashPendingDirections({ ...input, physicalObservedAt: '2026-12-01T12:05:01Z' }), /failed_scheduler_or_direction/)
  await h.custody.markNotCommitted(id, decisions[0]!.evidence)
  assert.deepEqual(await checkCrashPendingDirections({ ...input, directions: h.open() }), decisions)
  assert.deepEqual(await h.open().readStoppedPendingIds(), [])
})

test('stopped helper family requires the original failed tool receipt, its affected executions, and Core read after writer exit', async t => {
  const h = await fixture(t), operations = new ParticipantOperationCustody(path.join(h.root, 'operations'))
  const request = direction(), id = request.operation_id
  await h.custody.admit(request, author)
  const target = { executionId: 'affected-researcher' }, plan = { preflight: {}, execution_ids: [target.executionId] }
  const retained = await h.custody.planned(id, plan)
  const toolRequest = { tool: 'rh_mission_organization', arguments: { operation: request.operation, input: request.input } }
  await operations.begin(id, author, toolRequest)
  const db = path.join(h.root, 'workspace.sqlite3')
  await fs.promises.writeFile(db, '')
  const stat = await fs.promises.stat(db)
  const missionId = 'mission-one', release = 'release', pauseId = 'operator-pause', invocation = 'original-unit'
  const unit = { InvocationID: invocation, MainPID: '25', ControlGroup: '/system.slice/mission.service', ActiveState: 'active' }
  const zero = { ...unit, MainPID: '0', ActiveState: 'inactive' }
  const beforeTime = '2026-12-01T12:00:00Z', closedAt = '2026-12-01T12:05:00Z', sampledAt = '2026-12-01T12:06:00Z'
  const coreResult = { schema_version: 'mathematical_research.participant_original_operation.v1', operation_id: id, mission_id: missionId,
    state: 'no_committed_effects', effects: [], units: [], may_reexecute_original_request: false,
    original_binding: null, operation_request_sha256: null, operation: null, complete_semantic_response: null }
  const summary = { operation_id: id, operation: request.operation, state: 'admitted', request_digest: retained.request_digest,
    binding: author, execution_ids: plan.execution_ids, core_state: 'no_committed_effects', original_result_present: false }
  const core = { results: { [id]: coreResult }, metadata: { project_id: 'project-one', current_root_digest: 'c'.repeat(64),
    current_project_commit: 45, current_writer_epoch: 2 } }
  const original = { schema: 'bsd1_direction_recovery_observation_v1', phase: 'before', mission_id: missionId, release_sha: release,
    pause_id: pauseId, original_invocation_id: invocation, unit, last_pause_request_digest: 'a'.repeat(64),
    core_checked_from: beforeTime, core_checked_at: beforeTime, store_stat: [stat.dev, stat.ino], core,
    directions: [summary], direction_records: [retained] }
  const final = { ...original, phase: 'after', unit: zero, core_checked_from: sampledAt, core_checked_at: sampledAt }
  const participants = { mission_id: missionId, restriction_active: true, executions: [author, target], pending_direction_operations: [id] }
  const input = { missionId, release, pauseId, operationId: 'recovery', receiptDigest: 'd'.repeat(64), operations, directions: h.open(),
    host: { participants }, pauses: [{ reason: 'operator', operation_id: pauseId, original_request: { operation: 'pause',
      operation_id: pauseId, binding: { mission_id: missionId, release_sha: release, workspace_root: h.root } } }],
    before: { unit: { ...unit, ActiveState: 'deactivating' }, observed_at: beforeTime },
    after: { unit: zero, processes: [], observed_at: closedAt }, writerClosedAt: closedAt, original, final }
  const fails = (changes: Partial<Parameters<typeof checkFailedHelperDirections>[0]>) =>
    assert.rejects(checkFailedHelperDirections({ ...input, ...changes }), /failed_scheduler_or_direction/)
  await fails({})
  await operations.complete(id, author, toolRequest, { operation_id: id, status: 'not_confirmed' }, false)
  const decisions = await checkFailedHelperDirections(input)
  assert.deepEqual(decisions.map(item => item.operationId), [id])
  assert.deepEqual(await h.open().readStoppedPendingIds(), [id])
  await fails({ final: { ...final, core_checked_from: beforeTime } })
  await fails({ writerClosedAt: '2026-12-01T12:06:01Z' })
  await fails({ original: { ...original, original_invocation_id: 'different-unit' } })
  await fails({ final: { ...final, store_stat: [stat.dev, stat.ino + 1] } })
  await fails({ final: { ...final, core: { ...core, results: { [id]: { ...coreResult, state: 'organization_operation_recorded' } } } } })
  await fails({ final: { ...final, core: { ...core, results: { [id]: { ...coreResult, effects: ['unexpected'] } } } } })
  await fails({ host: { participants: { ...participants, executions: [author] } } })
  await fails({ host: { participants: { ...participants, pending_direction_operations: [id, 'unreported'] } } })
  await h.custody.markNotCommitted(id, decisions[0]!.evidence)
  assert.deepEqual(await checkFailedHelperDirections({ ...input, directions: h.open() }), decisions)
  await fails({ receiptDigest: 'e'.repeat(64), directions: h.open() })
  assert.equal((await operations.read(id, author)).response!.status, 'not_confirmed')

  // A private direction can be pending beside a failed participant direction.
  // The former has no tool receipt. The latter still needs its own proven one.
  const placementId = balance.operation_id
  await h.open().admit(balance, null)
  const placement = await h.open().planned(placementId, { preflight: { affected_targets: [] }, execution_ids: [] })
  const mixedCore = { ...core, results: { ...core.results, [placementId]: { ...coreResult, operation_id: placementId } } }
  const mixedRows = { core: mixedCore, direction_records: [retained, placement], directions: [summary,
    { ...summary, operation_id: placementId, operation: balance.operation, request_digest: placement.request_digest, binding: null, execution_ids: [] }] }
  const mixed = { ...input, directions: h.open(), host: { participants: { ...participants, pending_direction_operations: [id, placementId] } },
    original: { ...original, ...mixedRows }, final: { ...final, ...mixedRows } }
  assert.deepEqual((await checkFailedHelperDirections(mixed)).map(item => item.operationId), [id, placementId].sort())
  await assert.rejects(checkFailedHelperDirections({ ...mixed, operations: new ParticipantOperationCustody(path.join(h.root, 'missing')) }))
  await assert.rejects(checkFailedHelperDirections({ ...mixed, final: { ...mixed.final, core: { ...mixedCore,
    results: { ...mixedCore.results, [placementId]: { ...coreResult, operation_id: placementId, effects: ['unexpected'] } } } } }),
    /failed_scheduler_or_direction/)
})
