import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { readVerifiedHelperRecovery, readVerifiedWorkerTransfer } from './participant-worker-transfer.js'
import { helperRecoveryText } from './participant-helper-recovery.js'
import { deliverHeldHelperRecovery } from './participant-runtime-policy.js'
import { ParticipantOperationCustody } from './participant-results.js'
import type { ParticipantClosedNativeCustody } from './participant-state.js'
import { ParticipantDirectionCustody, type ParticipantDirectionRecord } from './participant-directions.js'
import type { JsonObject } from './mission-bridge.js'

function recovery() {
  const binding = { participantId: 'p1', executionId: 'e1', nativeThreadId: 'root' }
  const at = (n: number) => new Date(1700000000000 + n * 1000).toISOString()
  const closed = (thread: string): Record<string, ParticipantClosedNativeCustody> => {
    const item = (id: string, when: number) => ({ nativeThreadId: thread, executionId: 'e1',
      custodyId: id, closedAt: at(when), finalCommandSequence: 3, commands: [] })
    return { [thread + '1']: item(thread + '1', 1), [thread + '2']: item(thread + '2', thread === 'root' ? 3 : 2) }
  }
  const state = (threadId: string) => ({
    threadId, executionId: 'e1', freshness: 'fresh', lifecycle: 'retired', pendingOwnerOperations: 0,
    activeTurnId: null, readErrors: [], uncertainInputs: [] as string[], commandCoverage: 'closed_custody',
    control: { executionId: 'e1', custodyId: threadId + '2', commandSequence: 3, held: true, activeInference: 0,
      waitingInference: 0, activeOwnerOperations: 0, admittedTools: 0, unresolvedCodeModeExecutions: [], unsupportedReason: null },
  })
  const threads = ['z', 'a', 'settled']
  const nativeHelpers = Object.fromEntries(threads.map(id => [id, { nativeThreadId: id, parentThreadId: 'root',
    nativeCustodyId: id + '2', closedNativeCustodies: closed(id), nativeCodeModeCollections: {} }]))
  const internalHelpers = threads.map(id => ({ ...state(id), internalHelperClosed: true, internalHelperParentThreadId: 'root',
    latestTurn: { id: 'turn-' + id, status: id === 'settled' ? 'completed' : 'interrupted' } }))
  const helperMembers = threads.map(threadId => ({ threadId, parentThreadId: 'root', custodyId: threadId + '2', closed: true, finalCommandSequence: 3 }))
  const root = state('root')
  const participant = { ...root, internalHelpers, control: { ...root.control, helpersCoverage: 'current_family_incarnation', helperMembers } }
  const old = { ...binding, nativeCustodyId: 'root2', nativeHelpers, closedNativeCustodies: closed('root'),
    lastNativeState: { state: 'retired', participant } }
  const parked = { rootCustodyId: 'root1', turns: threads.slice(0, 2).map(threadId => ({
    threadId, custodyId: threadId + '1', turnId: 'turn-' + threadId })) }
  const text = helperRecoveryText('root', [{ thread_id: 'z', turn_id: 'turn-z', agent_path: '/root/first' },
    { thread_id: 'a', turn_id: 'turn-a' }])
  const deliveryId = 'rh-helper-recovery.' + createHash('sha256').update(JSON.stringify(['e1', 'root', 'root1'])).digest('hex')
  const locator = { version: 1 as const, threadId: 'root', executionId: 'e1', custodyId: 'root2', deliveryId,
    nativeItemId: '33333333-3333-4333-8333-333333333333', sourceName: 'rollout.jsonl', byteOffset: 769, nextOrdinal: 25 }
  const original = { state: 'completed' as const, success: true, operationId: deliveryId, requestDigest: 'authenticated', binding,
    request: { operation: 'prepare_helper_recovery_input', deliveryId, text }, response: { kind: 'helper_recovery_prepared', locator } }
  return { old, parked, participant, internalHelpers, helperMembers, original, locator, text, binding, at,
    read: () => readVerifiedHelperRecovery(old, parked, async () => original) }
}

test('worker transfer returns only the exact registered helper recovery locator and digest across restart', async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-retired-helper-'))
  t.after(() => fs.rm(dir, { recursive: true, force: true }))
  const { old, parked, binding, text, locator } = recovery()
  const read = () => readVerifiedHelperRecovery(old, parked, id => new ParticipantOperationCustody(dir).readIfAdmitted(id, binding))
  assert.equal(await read(), null)
  let deliveries = 0
  await deliverHeldHelperRecovery({ binding, operations: new ParticipantOperationCustody(dir), boundary: {
    async presentParticipantInput(thread, input, options) {
      deliveries++
      assert.equal(thread, 'root')
      assert.deepEqual(input, { deliveryId: locator.deliveryId, text })
      assert.equal(options?.requireHeld, true)
      await options!.onPrepared!(locator)
      return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: locator.nativeItemId, reason: null }
    },
    async reconcileParticipantInput() { throw new Error('unexpected reconciliation') },
  } }, parked.rootCustodyId, text)
  const expected = { locator, text_sha256: createHash('sha256').update(text).digest('hex') }
  assert.deepEqual(await read(), expected)
  assert.deepEqual(await read(), expected)
  assert.equal(deliveries, 1)
})

test('worker transfer rejects stale families, incomplete or uncertain notices and altered PREPARE records', async () => {
  const corrupt: Array<(s: ReturnType<typeof recovery>) => void> = [
    s => { s.parked.turns.reverse() }, s => { s.parked.turns.pop() }, s => { s.parked.turns.length = 0 },
    s => { s.parked.rootCustodyId = 'root2' }, s => { s.parked.turns[0].custodyId = 'z2' },
    s => { s.parked.turns[0].turnId = 'later' }, s => { s.old.nativeHelpers.z.parentThreadId = 'a' },
    s => { s.old.nativeHelpers.z.closedNativeCustodies.z1.closedAt = s.at(0) },
    s => { delete s.old.nativeHelpers.a.closedNativeCustodies.a2 }, s => { delete s.old.closedNativeCustodies.root1 },
    s => { s.old.closedNativeCustodies.root2.finalCommandSequence = null },
    s => { s.old.closedNativeCustodies.extra = { ...s.old.closedNativeCustodies.root1, custodyId: 'extra', closedAt: s.at(2) } },
    s => { Object.assign(s.old, { parkedHelperTurns: [s.parked] }) },
    s => { s.participant.uncertainInputs.push('unsettled') }, s => { s.participant.control.held = false },
    s => { s.helperMembers[0].closed = false }, s => { s.helperMembers[0].custodyId = 'z1' },
    s => { s.helperMembers[0].finalCommandSequence++ }, s => { s.participant.commandCoverage = 'recovered_partial' },
    s => { s.internalHelpers[0].control.commandSequence++ }, s => { s.internalHelpers[0].freshness = 'partial' },
    s => { s.internalHelpers[0].latestTurn.status = 'completed' }, s => { s.internalHelpers[0].control.waitingInference++ },
    s => { s.internalHelpers.shift() }, s => { s.internalHelpers.push(s.internalHelpers[0]) },
    s => { Object.assign(s.original, { state: 'pending' }) }, s => { s.original.success = false },
    s => { Object.assign(s.original, { nativeSource: { threadId: 'z', turnId: 'turn-z', callId: 'call' } }) },
    s => { s.original.binding.executionId = 'e2' }, s => { s.original.operationId = 'other' },
    s => { s.original.request.operation = 'prepare_runtime_policy_input' }, s => { s.original.request.deliveryId = 'wrong' },
    s => { s.original.request.text += ' added' }, s => { s.original.request.text = 'invalid' },
    s => { s.original.request.text = s.text.replace('turn-z', 'other') },
    s => { s.original.request.text = s.text.replace('"/root/first"', '42') },
    s => { Object.assign(s.original.request, { inputKind: 'runtime_policy' }) },
    s => { s.original.response.kind = 'other' }, s => { s.locator.threadId = 'other' }, s => { s.locator.custodyId = 'root1' },
    s => { s.locator.nextOrdinal = -1 }, s => { s.locator.byteOffset = 1.2 }, s => { s.locator.nativeItemId = 'invalid' },
    s => { s.locator.sourceName = '../other' }, s => { Object.assign(s.locator, { expectedTurnId: 'turn-z' }) },
    s => { Object.assign(s.locator, { inputKind: 'runtime_policy' }) }, s => { Object.assign(s.locator, { text: 'extra' }) },
  ]
  for (const mutate of corrupt) {
    const s = recovery()
    mutate(s)
    assert.equal(await s.read(), null, String(mutate))
  }
})

function scenario() {
  const op = 'transfer-5'
  const old = { executionId: 'e1', participantId: 'p1', role: 'researcher' as const, nativeThreadId: 't1',
    responsibilityId: 'r', assignmentId: 'a', launchId: 'l1', transferOperationId: op }
  const binding = { participantId: 'responsible', executionId: 'ex', nativeThreadId: 'tx' }
  const actor = { participant_id: 'responsible', execution_id: 'ex', native_thread_id: 'tx' }
  function row(kind: string, id: string, doc: JsonObject, revision = 1) {
    const identity = { record_kind: kind, record_id: id }
    return { ...identity, revision, payload_digest: createHash('sha256').update([kind, id, revision].join('-')).digest('hex'),
      document: { ...identity, mission_id: 'm', ...doc } as JsonObject }
  }
  const prior = row('assignment', 'a', { holder_generation: 2, current_holder_participant_id: 'p1', role: 'researcher',
    lifecycle: 'active', responsibility_id: 'r', formal_scope: null, instructions: 'original' }, 4)
  const next = row('assignment', 'a', { ...prior.document, current_holder_participant_id: 'p2', holder_generation: 3 }, 5)
  const participant = { role: 'researcher', assignment_id: 'a', responsibility_id: 'r' }
  const exit = row('participant', 'p1', { ...participant, execution_id: 'e1', native_thread_id: 't1', launch_id: 'l1',
    status: 'retired', execution_state: 'suspended' }, 6)
  const enter = row('participant', 'p2', { ...participant, execution_id: 'e2', native_thread_id: 't2', launch_id: 'l2',
    status: 'active', execution_state: 'not_started' }, 2)
  const retired = row('participant', 'p1', { ...exit.document, execution_state: 'stopped' }, 7)
  const active = row('participant', 'p2', { ...enter.document, execution_state: 'running' }, 3)
  const launch = row('launch', 'l2', { purpose: 'succession', target_kind: 'assignment', target_id: 'a',
    state: 'materialized', participant_id: 'p2', execution_id: 'e2', native_thread_id: 't2' }, 3)
  const responsibility = row('responsibility', 'r', { lifecycle: 'active', current_holder_participant_id: 'responsible' })
  const current = structuredClone(next)
  const result = { target_kind: 'assignment', target_id: 'a', current_holder_participant_id: 'p2',
    previous_holder_participant_id: 'p1', holder_generation: 3, assignments_reissued: false }
  const receipt = { mission_id: 'm', binding: actor, result, changes: [next, exit, enter] }
  const original = { mission_id: 'm', state: 'organization_operation_recorded', operation_id: op, project_commit: 32,
    original_binding: actor, original_command_result: { project_commit: 32, result: { organization: receipt } } }
  const accepted = { state: 'accepted' }
  const request = { operation_id: op, operation: 'transfer_responsibility', input: { target_kind: 'assignment',
    target_id: 'a', expected_holder_participant_id: 'p1', successor_participant_id: 'p2', expected_revision: 4,
    expected_payload_digest: prior.payload_digest } }
  const direction: ParticipantDirectionRecord = {
    schema_version: 'workstation_control.rh_participant_direction_custody.v1', mission_id: 'm', operation_id: op, request,
    binding, request_digest: 'receipt', admitted_at: '2026-12-28T09:48:02Z', committed_at: '2026-12-28T09:48:12Z',
    settled_at: '2026-12-28T09:48:49Z', state: 'applied', plan: null, planned_at: null,
    original_result: { operation_id: op, status: 'completed', operation: request.operation,
      result: structuredClone(result), changes: structuredClone(receipt.changes) },
    application: { dispositions: [{ execution_id: 'e1', disposition: 'stop' },
      { execution_id: 'e2', disposition: 'continue', arrival: accepted }] },
  }
  const extras = new Map<string, JsonObject>()
  const read = (directionRead?: Parameters<typeof readVerifiedWorkerTransfer>[4]) =>
    readVerifiedWorkerTransfer('m', { async readOrganization(q): Promise<JsonObject> {
    if (q.mode === 'original_operation' && q.id === op) return original
    const extra = extras.get([q.mode, q.id].join(':'))
    if (extra) return extra
    const records = q.mode === 'execution_authority' && q.id === 'p2' ? [current, responsibility, active]
      : q.mode !== 'read' ? [] : q.kind === 'assignment' && q.id === 'a' && q.revision === 4 ? [prior]
        : q.kind === 'participant' && q.id === 'p1' ? [retired] : q.kind === 'launch' && q.id === 'l2' ? [launch] : []
    return { state: 'present', mission_id: 'm', records }
  } }, direction, old, directionRead)
  return { old, original, direction, prior, accepted, current, active, retired, launch, responsibility, read, row, extras }
}

function transferredThenRegrouped() {
  const s = scenario()
  s.current.document.parent_assignment_id = null
  s.prior.document.parent_assignment_id = null
  const original = s.original.original_command_result.result.organization.changes[0]!
  original.document.parent_assignment_id = null
  s.direction.original_result!.changes = structuredClone(s.original.original_command_result.result.organization.changes)
  const handoff = { operation_id: 'move', source_responsibility_id: 'r', destination_responsibility_id: 'other',
    source_participant_id: 'responsible', destination_participant_id: 'receiving',
    assignment_revision: 5, assignment_payload_digest: s.current.payload_digest,
    obligations: 'Still investigate', shared_work: 'Calculation', reason: 'Common estimate' }
  const after = s.row('assignment', 'a', { ...s.current.document, supervision: handoff, responsibility_id: 'other',
    reason: handoff.reason, last_direction_by: 'leader' }, 6)
  const next = s.row('responsibility', 'other', { lifecycle: 'active', current_holder_participant_id: 'receiving' })
  const binding = { participant_id: 'leader', execution_id: 'root', native_thread_id: 't0' }
  const receipt = { mission_id: 'm', binding, result: { assignment_id: 'a', holder_changed: false,
    previous_responsibility_id: 'r', responsibility_id: 'other', supervision: handoff }, changes: [after] }
  const moved = { state: 'organization_operation_recorded', mission_id: 'm', original_binding: binding,
    operation_id: 'move', project_commit: 41, original_command_result: { project_commit: 41, result: { organization: receipt } } }
  s.active.document.responsibility_id = s.retired.document.responsibility_id = 'other'
  s.extras.set('original_operation:move', moved)
  s.extras.set('execution_authority:p2', { mission_id: 'm', records: [after, s.active, next] })
  s.extras.set('read:r', { state: 'present', mission_id: 'm', records: [s.responsibility] })
  return { ...s, after, moved, next, handoff }
}

test('only exact supervision changes preserve a pending successor receipt after replacement', async () => {
  assert.deepEqual(await transferredThenRegrouped().read(), await scenario().read())
  const corrupt: Array<(s: ReturnType<typeof transferredThenRegrouped>) => void> = [
    s => { s.handoff.assignment_payload_digest = 'wrong' },
    s => { s.after.document.instructions = 'new work' },
    s => { s.moved.project_commit = 31; s.moved.original_command_result.project_commit = 31 },
    s => { s.next.document.current_holder_participant_id = 'unrelated' },
    s => { s.retired.document.responsibility_id = 'r' },
    s => { s.moved.original_command_result.result.organization.result.holder_changed = true },
    s => { s.moved.original_command_result.result.organization.changes.pop() },
    s => { s.responsibility.document.lifecycle = 'suspended' },
    s => { s.extras.delete('original_operation:move') },
  ]
  for (const mutate of corrupt) {
    const s = transferredThenRegrouped()
    mutate(s)
    assert.equal(await s.read(), null, String(mutate))
  }
})

test('a moved researcher retains the original launch and the separately authenticated responsibility at retirement', async () => {
  const s = scenario()
  s.old.responsibilityId = 'original-group'
  assert.equal(await s.read(), null)
  Object.assign(s.old, { transferResponsibilityId: 'r' })
  assert.equal((await s.read())?.responsibility_id, 'r')
  assert.equal(s.old.responsibilityId, 'original-group')
  Object.assign(s.old, { transferResponsibilityId: 'unrelated' })
  assert.equal(await s.read(), null)
})

function groupedTransfer(first: boolean) {
  const s = transferredThenRegrouped()
  const receipt = s.moved.original_command_result.result.organization
  const family = (id: string, participantIds: string[], handoff: typeof s.handoff) => {
    const item = { assignment_id: id, expected_revision: handoff.assignment_revision,
      expected_payload_digest: handoff.assignment_payload_digest, obligations: handoff.obligations,
      shared_work: handoff.shared_work, reason: handoff.reason }
    const result = { ...receipt.result, assignment_id: id, assignment_ids: [id], participant_ids: participantIds,
      previous_executive_participant_id: 'responsible', executive_participant_id: 'receiving',
      delivery: 'not_established', supervision: handoff }
    return { item, result }
  }
  const a = { ...family('a', ['p1', 'p2'], s.handoff), rows: [s.after, s.retired, s.active] }
  const handoff = { ...s.handoff, assignment_revision: 3, assignment_payload_digest: 'b'.repeat(64),
    reason: 'Distinct direction', obligations: 'Independent obligation' }
  const b = { ...family('b', ['p3'], handoff), rows: [
    s.row('assignment', 'b', { role: 'researcher', formal_scope: null, parent_assignment_id: null, lifecycle: 'active',
      current_holder_participant_id: 'p3', supervision: handoff, responsibility_id: 'other', reason: handoff.reason,
      last_direction_by: 'leader' }, 4),
    s.row('participant', 'p3', { role: 'researcher', status: 'active', assignment_id: 'b', responsibility_id: 'other' }, 4),
  ] }
  const [one, two] = first ? [a, b] : [b, a]
  const request = { operation: 'transfer_supervision', operation_id: 'move', input: {
    source_responsibility_id: 'r', destination_responsibility_id: 'other',
    expected_source_revision: s.responsibility.revision, expected_source_payload_digest: s.responsibility.payload_digest,
    expected_destination_revision: s.next.revision, expected_destination_payload_digest: s.next.payload_digest,
    ...one.item, additional_assignments: [two.item] } }
  const result = { ...one.result, additional_transfers: [two.result] }
  receipt.result = result
  receipt.changes = [...one.rows, ...two.rows]
  s.extras.set('read:other', { state: 'present', mission_id: 'm', records: [s.next] })
  const direction: ParticipantDirectionRecord = { ...s.direction, operation_id: 'move', request,
    binding: { participantId: 'leader', executionId: 'root', nativeThreadId: 't0' },
    original_result: { status: 'completed', operation: request.operation, operation_id: 'move',
      result: structuredClone(result), changes: structuredClone(receipt.changes) } }
  const proof = () => s.read(async op => op === 'move' ? direction : null)
  return { ...s, proof, request, supervision: direction, receipt, result, a, b }
}

test('cold successor proof selects either family by its own exact supervision request and indexed changes', async () => {
  const original = await scenario().read()
  assert.ok(original)
  for (const first of [false, true]) {
    const s = groupedTransfer(first)
    assert.deepEqual(await s.proof(), original)
    assert.equal(await s.read(), null)
    assert.equal(await s.read(async () => { throw new Error('unavailable direction') }), null)
  }
})

test('cold grouping refuses a missing direction, a changed request, or another family in the same commit', async () => {
  const corrupt: Array<(s: ReturnType<typeof groupedTransfer>) => void> = [
    s => { s.supervision.state = 'committed' },
    s => { s.supervision.binding!.participantId = 'impostor' },
    s => { s.supervision.binding = null },
    s => { s.supervision.original_result!.changes = [] },
    s => { s.request.operation_id = 'other' },
    s => { s.request.input.expected_destination_payload_digest = 'a'.repeat(64) },
    s => { s.request.input.expected_source_revision++ },
    s => { s.request.input.additional_assignments[0].assignment_id = 'b' },
    s => { s.request.input.additional_assignments[0].expected_payload_digest = 'd'.repeat(64) },
    s => { s.request.input.obligations = 'Different obligation' },
    s => { s.a.result.participant_ids.pop() },
    s => { s.receipt.changes.pop() },
    s => { s.result.additional_transfers.length = 0 },
    s => { s.b.rows[0].document.last_direction_by = 'other' },
  ]
  for (const mutate of corrupt) {
    const s = groupedTransfer(false)
    mutate(s)
    assert.equal(await s.proof(), null, String(mutate))
  }
  // A retired holder missing from the operation must fail even if the Host
  // and Core copies agree and the currently active holder is still present.
  const s = groupedTransfer(false)
  s.a.result.participant_ids.shift()
  s.receipt.changes = s.receipt.changes.filter(r => r.record_id !== 'p1')
  Object.assign(s.supervision.original_result!, structuredClone({ result: s.result, changes: s.receipt.changes }))
  assert.equal(await s.proof(), null)
})

function balancedTransfer(grouped: boolean, first = true) {
  const s = groupedTransfer(first)
  s.next.document.role = 'investigation'
  s.supervision.binding = null
  s.request.operation = 'balance_supervision'
  Object.assign(s.moved, { original_binding: null })
  Object.assign(s.receipt, { binding: null })
  s.a.rows[0].document.last_direction_by = s.b.rows[0].document.last_direction_by = 'host'
  if (!grouped) {
    Reflect.deleteProperty(s.request.input, 'additional_assignments')
    Reflect.deleteProperty(s.result, 'additional_transfers')
    s.receipt.changes = [...s.a.rows]
  }
  Object.assign(s.supervision.original_result!, structuredClone({ operation: s.request.operation,
    result: s.receipt.result, changes: s.receipt.changes }))
  s.supervision.plan = { execution_ids: [], preflight: { affected_targets: [],
    owner_result: { operation: s.request.operation, operation_id: s.request.operation_id,
      state: 'proposed_only', proposed_changes: structuredClone(s.receipt.changes) } } }
  const application = { dispositions: [], deliveries: [{ state: 'pending' }], atomic_core_native_effect: false }
  s.supervision.application = application
  return { ...s, application }
}

test('single and grouped Host balances preserve the exact worker transfer across cold private custody reads', async t => {
  const original = await scenario().read()
  assert.ok(original)
  for (const s of [balancedTransfer(false), balancedTransfer(true), balancedTransfer(true, false)]) {
    const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-balance-transfer-'))
    t.after(() => fs.rm(dir, { recursive: true, force: true }))
    const open = () => new ParticipantDirectionCustody(dir, 'm')
    const id = s.request.operation_id
    const read = () => s.read(operation => open().read(operation))
    await open().admit(s.request, null)
    await open().planned(id, s.supervision.plan!)
    await open().committed(id, s.supervision.original_result!)
    assert.equal(await read(), null)
    await open().markApplied(id, s.application)
    // A pending owner notice is not a receipt for the successor's own
    // transfer. The latter is still required from the executive direction.
    assert.deepEqual(await read(), original)
    s.accepted.state = 'pending'
    assert.equal(await read(), null)
    s.accepted.state = 'accepted'
    assert.equal(await s.read(), null)
    assert.equal(await s.read(async () => { throw new Error('unavailable Host direction') }), null)
  }
})

test('Host balance requires matching private authority, historical office pins and the complete committed family', async () => {
  const corrupt: Array<(s: ReturnType<typeof balancedTransfer>) => void> = [
    s => { s.supervision.state = 'committed' },
    s => { s.supervision.binding = s.direction.binding },
    s => { Object.assign(s.receipt, { binding: s.original.original_binding }) },
    s => { Object.assign(s.moved, { original_binding: s.original.original_binding }) },
    s => { Reflect.deleteProperty(s.receipt, 'binding') },
    s => { Reflect.deleteProperty(s.moved, 'original_binding') },
    s => { s.request.operation = 'transfer_supervision' },
    s => { s.supervision.original_result!.operation = 'transfer_supervision' },
    s => { s.supervision.original_result!.changes = [] },
    s => { s.request.input.expected_source_revision++ },
    s => { s.request.input.expected_destination_payload_digest = 'd'.repeat(64) },
    s => { s.next.document.role = 'role1' },
    s => { s.request.input.obligations += ' changed' },
    s => {
      s.after.document.last_direction_by = 'leader'
      s.supervision.original_result!.changes = structuredClone(s.receipt.changes)
    },
    s => {
      s.a.result.participant_ids.shift()
      s.receipt.changes = s.receipt.changes.filter(r => r.record_id !== 'p1')
      Object.assign(s.supervision.original_result!, structuredClone({ result: s.receipt.result, changes: s.receipt.changes }))
    },
  ]
  for (const grouped of [true, false]) for (const mutate of corrupt) {
    const s = balancedTransfer(grouped)
    mutate(s)
    assert.equal(await s.proof(), null, String(mutate))
  }
})

test('a settled direction and current Core authority identify an exact direct successor, never a response', async () => {
  assert.deepEqual(await scenario().read(), { operation_id: 'transfer-5', project_commit: 32,
    applied_at: '2026-12-28T09:48:49Z', executive_participant_id: 'responsible', assignment_id: 'a', responsibility_id: 'r',
    previous_holder_participant_id: 'p1', current_holder_participant_id: 'p2', previous_generation: 2, holder_generation: 3,
    previous_execution_id: 'e1', current_execution_id: 'e2', current_launch_id: 'l2', current_native_thread_id: 't2' })
})

function role1Transfer(s: ReturnType<typeof scenario>) {
  const role1 = s.row('responsibility', 'm.role1', { lifecycle: 'active', role: 'role1',
    current_holder_participant_id: 'leader', parent_responsibility_id: null })
  Object.assign(s.responsibility.document, { role: 'investigation', parent_responsibility_id: 'm.role1' })
  s.direction.binding = { participantId: 'leader', executionId: 'root', nativeThreadId: 't0' }
  Object.assign(s.original.original_binding, { participant_id: 'leader', execution_id: 'root', native_thread_id: 't0' })
  const key = 'execution_authority:p2'
  const records = s.extras.get(key)?.records ?? [s.current, s.responsibility, s.active]
  assert.ok(Array.isArray(records))
  s.extras.set(key, { mission_id: 'm', records: [...records, role1] })
  return role1
}

test('Role1 replacement keeps the issuing and supervising offices separate across later balances', async () => {
  const expected = { ...await scenario().read(), executive_participant_id: 'leader',
    supervising_executive_participant_id: 'responsible' }
  const direct = scenario()
  const role1 = role1Transfer(direct)
  assert.deepEqual(await direct.read(), expected)
  role1.document.current_holder_participant_id = 'different'
  assert.equal(await direct.read(), null)
  for (const moved of [balancedTransfer(false), balancedTransfer(true, false)]) {
    role1Transfer(moved)
    assert.deepEqual(await moved.proof(), expected)
    moved.responsibility.document.current_holder_participant_id = 'new-lead'
    assert.equal(await moved.proof(), null)
  }
  const regrouped = transferredThenRegrouped()
  role1Transfer(regrouped)
  assert.deepEqual(await regrouped.read(), expected)
  regrouped.handoff.source_participant_id = 'different'
  assert.equal(await regrouped.read(), null)
})

test('Role1 replacement rejects missing, unrelated or inactive authority and changed evidence', async () => {
  const corrupt: Array<(s: ReturnType<typeof scenario>, r: JsonObject) => void> = [
    s => { s.extras.delete('execution_authority:p2') },
    s => { s.responsibility.document.parent_responsibility_id = 'other.role1' },
    s => { s.responsibility.document.lifecycle = 'suspended' },
    s => { s.responsibility.document.current_holder_participant_id = '' },
    s => { s.responsibility.document.role = 'role1' },
    (s, r) => { r.role = 'investigation' }, (s, r) => { r.lifecycle = 'suspended' },
    (s, r) => { r.parent_responsibility_id = 'other' },
    s => { s.direction.binding!.executionId = 'other' },
    s => { s.original.original_binding.native_thread_id = 'other' },
    s => { s.current.document.instructions = 'changed' }, s => { s.accepted.state = 'pending' },
  ]
  for (const mutate of corrupt) {
    const s = scenario()
    mutate(s, role1Transfer(s).document)
    assert.equal(await s.read(), null, String(mutate))
  }
})

test('transfer proof rejects an uncommitted, stale, changed, suspended or different appointment', async () => {
  const corrupt: Array<(s: ReturnType<typeof scenario>) => void> = [
    s => { s.direction.state = 'committed' }, s => { s.direction.binding!.participantId = 'other' },
    s => { s.direction.binding = null },
    s => { s.original.project_commit++ }, s => { s.accepted.state = 'uncertain' },
    s => { s.original.original_command_result.result.organization.changes.pop() },
    s => { s.prior.document.holder_generation = 1 }, s => { s.prior.document.instructions = 'unrelated' },
    s => { s.prior.payload_digest = 'mismatch' }, s => { s.current.revision++ },
    s => { s.active.document.execution_state = 'suspended' }, s => { s.retired.document.execution_state = 'running' },
    s => { s.launch.document.purpose = 'initial' }, s => { s.active.document.native_thread_id = 't1' },
    s => { s.responsibility.document.lifecycle = 'suspended' }, s => { s.responsibility.document.current_holder_participant_id = 'other' },
  ]
  for (const mutate of corrupt) {
    const s = scenario()
    mutate(s)
    assert.equal(await s.read(), null, String(mutate))
  }
})
