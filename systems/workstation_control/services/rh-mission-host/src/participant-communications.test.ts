import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { constants } from 'node:fs'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { ParticipantCommunications, type ParticipantActiveHelperTurn, type ParticipantCaller, type ParticipantCommunicationOwners,
  type ParticipantCommunication, type ParticipantDeliveryTarget, type ParticipantInputOutcome,
  participantCommunicationUsage, participantDigest, participantEffectiveInputOutcome } from './participant-communications.js'
import type { ParticipantRecoveryReference } from './participant-state.js'
import { role1ProofNotices } from './participant-proof-attention.js'
import { ParticipantTimings } from './participant-timing.js'

const caller: ParticipantCaller = { participantId: 'author', executionId: 'author-execution', nativeThreadId: 'author-thread' }
const target = { kind: 'responsibility' as const, id: 'mission.role1' }
const beforeOpportunity = { participantId: 'role1-before', executionId: 'before-execution', responsibilityId: target.id }
const afterOpportunity = { participantId: 'role1-after', executionId: 'after-execution', responsibilityId: target.id }
const successorOpportunity = { participantId: 'successor', executionId: 'successor-execution', responsibilityId: target.id }

async function fixture(t: { after(fn: () => Promise<void>): void }) {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-participant-messages-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  let current: ParticipantDeliveryTarget = { participantId: 'role1-before', executionId: 'before-execution', nativeThreadId: 'before-thread', acceptsInput: true }
  const personal = new Map<string, ParticipantDeliveryTarget>()
  let outcome: ParticipantInputOutcome = { state: 'accepted', nativeTurnId: 'turn' }
  let reconciliation: ParticipantInputOutcome = { state: 'uncertain', reason: 'original_input_unavailable' }
  const calls: Array<{ recipient: ParticipantDeliveryTarget; deliveryId: string; text: string; requireHeld?: true; activeHelperTurn?: ParticipantActiveHelperTurn }> = []
  let denied = false
  let reconciles = 0
  const owners: ParticipantCommunicationOwners = {
    authorize: async () => { if (denied) throw new Error('caller_not_authorized') },
    resolve: async (destination) => destination.kind === 'participant'
      ? personal.get(destination.id) ?? { participantId: destination.id, executionId: 'exact-author-execution', nativeThreadId: 'exact-author-thread', acceptsInput: true }
      : current,
    present: async (recipient, input) => { calls.push({ recipient: { ...recipient }, ...input }); return outcome },
    reconcile: async () => { reconciles++; return reconciliation },
  }
  return { directory, owners, calls, instance: new ParticipantCommunications(directory, owners),
    setPersonal: (value: ParticipantDeliveryTarget) => { personal.set(value.participantId, value) },
    setCurrent: (value: ParticipantDeliveryTarget) => { current = value }, setOutcome: (value: ParticipantInputOutcome) => { outcome = value },
    setReconcile: (value: ParticipantInputOutcome) => { reconciliation = value }, deny: () => { denied = true }, reconciles: () => reconciles }
}

const noticeRecipient = { participantId: 'p.constant', executionId: 'run.constant', nativeThreadId: 'thread.constant' }
const noticeOpportunity = { ...noticeRecipient, responsibilityId: null }
function workNotice(operation: 'set_work_state' | 'revise_assignment' | 'revise_investigation', revision: number,
  id = 'assignment.constant', lifecycle = 'active') {
  const kind = operation === 'revise_investigation' ? 'responsibility' : 'assignment'
  const op = [operation, id, revision].join('.')
  const document = { mission_id: 'mission', record_kind: kind, record_id: id, lifecycle,
    current_holder_participant_id: noticeRecipient.participantId, reason: 'Direction at ' + revision }
  const row = { record_kind: kind, record_id: id, revision, payload_digest: participantDigest(document), document }
  return { owner: 'mission_organization', operation_id: op + ':participant:' + noticeRecipient.participantId,
    target: { kind: 'participant' as const, id: noticeRecipient.participantId },
    body: JSON.stringify({ kind: 'organization_owner_change', original_operation_id: op, operation, changes: [row] }),
    references: [{ owner: 'mission_organization', operation_id: op }] }
}

type NoticeView = {
  message_id: string
  awaiting_current_recipient?: boolean
  direction_context?: { superseded: boolean; head_revision: number; read_current: unknown }
}
function checkEarlierDirection(row: NoticeView, revision: number, kind: string, id: string) {
  assert.ok(row.direction_context)
  assert.equal(row.direction_context.superseded, true)
  assert.equal(row.direction_context.head_revision, revision)
  assert.deepEqual(row.direction_context.read_current, { operation: 'read', input: { kind, id } })
  assert.notEqual(row.awaiting_current_recipient, true)
}

test('an undelivered suspension stays historical after activation, restart and carry-forward', async t => {
  const f = await fixture(t)
  let head = 3
  f.owners.workRevision = (kind, id) => kind === 'assignment' && id === 'assignment.constant' ? head : undefined
  f.setPersonal({ ...noticeRecipient, acceptsInput: false })
  const suspension = workNotice('set_work_state', 3, 'assignment.constant', 'suspended')
  const original = await f.instance.reportOwnerEvent(suspension)
  assert.equal(original.awaiting_current_recipient, true)
  assert.equal(f.calls.length, 0)

  head = 4
  f.setPersonal({ ...noticeRecipient, acceptsInput: true })
  const activation = await f.instance.reportOwnerEvent(workNotice('set_work_state', 4))
  await f.instance.onParticipantInputOpportunity(noticeOpportunity)
  const cold = new ParticipantCommunications(f.directory, f.owners)
  await cold.onParticipantInputOpportunity(noticeOpportunity)
  await cold.reportOwnerEvent(suspension)
  const message_id = original.message_id
  const handling = await cold.execute({ operation: 'attention_note', message_id, text: 'Check the original reason.',
    carry_forward: true }, noticeRecipient)
  checkEarlierDirection(handling.communication as NoticeView, head, 'assignment', 'assignment.constant')
  await cold.onParticipantInputOpportunity(noticeOpportunity)
  assert.deepEqual(f.calls.map(row => JSON.parse(row.text).message_id), [activation.message_id])
  const history = await cold.execute({ operation: 'read', message_id }, noticeRecipient)
  const earlier = history.communication as ParticipantCommunication & NoticeView
  checkEarlierDirection(earlier, head, 'assignment', 'assignment.constant')
  assert.equal(earlier.body, suspension.body)
  assert.equal(earlier.body_digest, original.body_digest)
  assert.deepEqual(earlier.deliveries, [])
  assert.equal(earlier.attention_notes[0]!.carry_forward, true)
  for (const extra of [{}, { view: 'recent' }]) {
    const page = await cold.execute({ operation: 'list', target: suspension.target, ...extra }, noticeRecipient)
    const rows = page.communications as NoticeView[]
    assert.equal(rows.length, 2)
    checkEarlierDirection(rows.find(row => row.message_id === message_id)!, head, 'assignment', 'assignment.constant')
    assert.notEqual(rows.find(row => row.message_id === activation.message_id)!.direction_context?.superseded, true)
  }
})

test('unknown work defers only its notice and a reactivation cannot overtake its earlier native presentation', async t => {
  const f = await fixture(t)
  f.setPersonal({ ...noticeRecipient, acceptsInput: true })
  let head: number | undefined
  f.owners.workRevision = () => head
  const old = await f.instance.reportOwnerEvent(workNotice('set_work_state', 3, 'assignment.constant', 'suspended'))
  assert.equal(f.calls.length, 0)
  const pending = await f.instance.execute({ operation: 'read', message_id: old.message_id }, noticeRecipient)
  assert.equal((pending.communication as NoticeView).direction_context?.superseded, false)

  let entered!: () => void, proceed!: () => void
  const started = new Promise<void>(resolve => { entered = resolve })
  const allowed = new Promise<void>(resolve => { proceed = resolve })
  const present = f.owners.present
  f.owners.present = async (recipient, input, prepare) => {
    if (JSON.parse(input.text).message_id === old.message_id) {
      entered()
      await allowed
    }
    return present(recipient, input, prepare)
  }
  head = 3
  const recovering = f.instance.onParticipantInputOpportunity(noticeOpportunity)
  await started
  head = 4
  const active = f.instance.reportOwnerEvent(workNotice('set_work_state', 4))
  try {
    const other = await f.instance.execute({ operation: 'send', operation_id: 'another-worker',
      target: { kind: 'participant', id: 'p.linear' }, body: 'The comparison failed at one.' }, caller)
    assert.deepEqual(f.calls.map(row => JSON.parse(row.text).message_id), [(other.communication as NoticeView).message_id])
  } finally { proceed() }
  await recovering
  const newer = await active
  assert.deepEqual(f.calls.slice(1).map(row => JSON.parse(row.text).message_id), [old.message_id, newer.message_id])
})

test('a newer direction during recipient resolution affects only the authenticated revision of that work', async t => {
  const f = await fixture(t)
  f.setPersonal({ ...noticeRecipient, acceptsInput: true })
  let revision = 3
  f.owners.workRevision = (kind, id) => kind === 'responsibility' && id === 'investigation.constant' ? revision : 3
  const resolve = f.owners.resolve
  f.owners.resolve = async destination => { revision = 4; return resolve(destination) }
  const event = workNotice('revise_investigation', 3, 'investigation.constant')
  const old = await f.instance.reportOwnerEvent(event)
  assert.equal(revision, 4)
  assert.equal(f.calls.length, 0)
  const history = await f.instance.execute({ operation: 'read', message_id: old.message_id }, noticeRecipient)
  checkEarlierDirection(history.communication as NoticeView, 4, 'responsibility', 'investigation.constant')
  const adjacent = await f.instance.reportOwnerEvent(workNotice('revise_investigation', 3, 'investigation.other'))
  const quoted = await f.instance.execute({ operation: 'send', target: event.target, attention: 'next_input',
    operation_id: event.operation_id, references: event.references, body: event.body }, caller)
  assert.equal((quoted.communication as NoticeView).direction_context, undefined)
  const alert = await f.instance.execute({ operation: 'send', target: event.target, operation_id: 'challenge',
    body: 'The sign in the new comparison is reversed.' }, caller)
  await f.instance.onParticipantInputOpportunity(noticeOpportunity)
  assert.deepEqual(f.calls.map(row => JSON.parse(row.text).message_id),
    [adjacent.message_id, (quoted.communication as NoticeView).message_id, (alert.communication as NoticeView).message_id])
})

test('supersession preserves prior attempts and reconciles an uncertain original without reissuing it', async t => {
  const f = await fixture(t)
  f.setPersonal({ ...noticeRecipient, acceptsInput: true })
  let head = 1
  f.owners.workRevision = () => head
  const records: ParticipantCommunication[] = []
  for (const state of ['accepted', 'unavailable', 'uncertain'] as const) {
    f.setOutcome({ state })
    records.push(await f.instance.reportOwnerEvent(workNotice('revise_assignment', head)))
    head++
  }
  assert.equal(f.calls.length, 3)
  f.setOutcome({ state: 'accepted' })
  const cold = new ParticipantCommunications(f.directory, f.owners)
  const read = async (original: ParticipantCommunication) => {
    const result = await cold.execute({ operation: 'read', message_id: original.message_id }, noticeRecipient)
    const row = result.communication as ParticipantCommunication & NoticeView
    checkEarlierDirection(row, head, 'assignment', 'assignment.constant')
    assert.equal(row.body, original.body)
    assert.equal(row.body_digest, original.body_digest)
    return row.deliveries
  }
  await cold.onParticipantInputOpportunity(noticeOpportunity)
  assert.equal(f.reconciles(), 1)
  for (const original of records) assert.deepEqual(await read(original), original.deliveries)
  const refusal = { state: 'unavailable' as const, reason: 'original_was_not_prepared' }
  f.setReconcile(refusal)
  await cold.reconcileExecutionDeliveries(noticeRecipient.executionId)
  assert.equal(f.reconciles(), 2)
  const last = records[2]!
  assert.deepEqual(await read(last), [{ ...last.deliveries[0]!, outcome: refusal }])
  await cold.onParticipantInputOpportunity(noticeOpportunity)
  assert.equal(f.calls.length, 3)
})

const blockedResearcher = { operationId: 'blocked-turn-1', executionId: 'worker-execution', participantId: 'p.worker',
  assignmentId: 'assignment.checked', responsibilityId: 'investigation.checked', turnId: 'turn1', deliveryId: 'delivery1',
  status: 'failed' as const }

test('researcher execution block follows the current executive once per holder and stays inert across restart until reconfirmed', async t => {
  const f = await fixture(t)
  const block = blockedResearcher
  let current = true
  f.owners.researchBlockCurrent = (id, operation) => current && id === block.executionId && operation === block.operationId
  const send = () => f.instance.reportResearchBlock(block)
  await Promise.all([send(), send()])
  assert.equal(f.calls.length, 1)
  const original = JSON.parse(f.calls[0]!.text)
  assert.deepEqual(original.target, { kind: 'responsibility', id: block.responsibilityId })
  assert.deepEqual(original.author, { owner: 'mission_participant_host', operation_id: block.operationId })
  assert.equal(original.references[0].execution_id, block.executionId)
  assert.equal(original.references[0].turn_id, block.turnId)
  assert.match(original.body, /researcher p\.worker on assignment assignment\.checked/)
  assert.equal(f.calls[0]!.recipient.executionId, beforeOpportunity.executionId)

  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.reportResearchBlock(block)
  assert.equal(f.calls.length, 1)
  current = false
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'after-thread', acceptsInput: true })
  const cold = new ParticipantCommunications(f.directory, f.owners)
  await cold.onResponsibilityChanged(block.responsibilityId)
  assert.equal(f.calls.length, 1)
  current = true
  await cold.reportResearchBlock(block)
  await cold.onResponsibilityChanged(block.responsibilityId)
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[1]!.recipient.executionId, afterOpportunity.executionId)
  assert.equal(JSON.parse(f.calls[1]!.text).message_id, original.message_id)
  assert.notEqual(f.calls[1]!.deliveryId, f.calls[0]!.deliveryId)
  current = false // Worker superseded or assignment ended.
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'third-thread', acceptsInput: true })
  await cold.onResponsibilityChanged(block.responsibilityId)
  await cold.onParticipantInputOpportunity({ ...successorOpportunity, responsibilityId: block.responsibilityId })
  assert.equal(f.calls.length, 2)
})

test('researcher execution block cannot cross a pause, contested delivery or changed assignment', async t => {
  const f = await fixture(t)
  const block = blockedResearcher
  let paused = true, current = true
  f.owners.ordinaryInputPaused = () => paused
  f.owners.researchBlockCurrent = () => current
  await f.instance.reportResearchBlock(block)
  assert.equal(f.calls.length, 0)
  paused = false
  f.setOutcome({ state: 'uncertain' })
  await f.instance.reportResearchBlock(block)
  await f.instance.reportResearchBlock(block)
  assert.equal(f.calls.length, 1)
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'after-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(block.responsibilityId)
  assert.equal(f.calls.length, 1)
  f.setReconcile({ state: 'accepted' })
  await f.instance.reconcileExecutionDeliveries(beforeOpportunity.executionId)
  const resolve = f.owners.resolve
  f.owners.resolve = async destination => { current = false; return resolve(destination) }
  await f.instance.reportResearchBlock(block)
  assert.equal(f.calls.length, 1)
})

test('personal message receipt reports retirement, verifies the original sender and never redirects a replay', async t => {
  const f = await fixture(t)
  const former = { kind: 'participant', id: 'former' } as const
  const alternate = { basis: 'current_assignment_holder', holder_participant_id: 'successor',
    target: { kind: 'participant', id: 'successor' } }
  const authorize = async (_caller: ParticipantCaller, _target: unknown, effect: string) => {
    if (effect === 'inspect') throw new Error('outside_inspection_scope')
    return { personal_recipient: { reason: 'recipient_retired', alternative: alternate } }
  }
  const owners = { ...f.owners, authorize }
  const communications = new ParticipantCommunications(f.directory, owners)
  const request = { operation: 'send', operation_id: 'finding', target: former, body: 'An exact signed operand.' }
  const initial = await communications.execute(request, caller)
  const message = initial.communication as ParticipantCommunication
  const id = message.message_id
  const receipt = initial.delivery_receipt as Record<string, unknown>
  assert.equal(receipt.state, 'recipient_retired')
  assert.deepEqual(receipt.target, former)
  assert.deepEqual(receipt.alternative, alternate)
  assert.equal(message.awaiting_current_recipient, undefined)
  assert.equal(message.deliveries.length, 0)
  const restarted = new ParticipantCommunications(f.directory, owners)
  const read = { operation: 'read', message_id: id, receipt_only: true }
  assert.deepEqual(await restarted.execute(read, caller), { operation: 'read', delivery_receipt: receipt })
  await assert.rejects(restarted.execute(read, { ...caller, participantId: 'other' }), /unavailable/)
  await assert.rejects(restarted.execute({ operation: 'read', message_id: id }, caller), /outside_inspection_scope/)
  assert.equal((await restarted.execute(request, caller)).replay, true)
  await assert.rejects(restarted.execute({ ...request, target: alternate.target }, caller), /operation_conflict/)
  await restarted.onParticipantInputOpportunity({ participantId: 'successor', executionId: 'e-successor', responsibilityId: null })
  await restarted.onParticipantInputOpportunity({ participantId: 'former', executionId: 'e-former', responsibilityId: null })
  assert.equal(f.calls.length, 0)
})

test('personal message receipt distinguishes a stopped execution and a temporary hold and preserves later acceptance', async t => {
  const f = await fixture(t)
  const current = { participantId: 'worker', executionId: 'worker-execution', nativeThreadId: 'worker-thread', acceptsInput: false }
  const target = { kind: 'participant' as const, id: current.participantId }
  f.setPersonal(current)
  let stopped = true
  const owners = { ...f.owners, authorize: async () => ({ personal_recipient: stopped ? { reason: 'execution_stopped' } : undefined }) }
  const communications = new ParticipantCommunications(f.directory, owners)
  const request = { operation: 'send', operation_id: 'missing-input', target, body: 'Which specialization suffices?' }
  const sent = await communications.execute(request, caller)
  const id = (sent.communication as ParticipantCommunication).message_id
  assert.equal((sent.delivery_receipt as Record<string, unknown>).state, 'execution_stopped')
  assert.equal((sent.communication as ParticipantCommunication).awaiting_current_recipient, true)
  const read = { operation: 'read', message_id: id, receipt_only: true }
  stopped = false
  assert.equal(((await communications.execute(read, caller)).delivery_receipt as Record<string, unknown>).state, 'awaiting_recipient')
  f.setPersonal({ ...current, acceptsInput: true })
  await communications.onParticipantInputOpportunity({ ...current, responsibilityId: null })
  stopped = true
  assert.equal(((await communications.execute(read, caller)).delivery_receipt as Record<string, unknown>).state, 'accepted')
  assert.equal(f.calls.length, 1)
})

test('personal message receipt preserves uncertain original attempts and legacy waiting records through retirement', async t => {
  const f = await fixture(t)
  const current = { participantId: 'worker', executionId: 'worker-execution', nativeThreadId: 'worker-thread', acceptsInput: false }
  const request = { operation: 'send', operation_id: 'pending', target: { kind: 'participant', id: current.participantId }, body: 'Exact qualification.' }
  f.setPersonal(current)
  const pending = await f.instance.execute(request, caller)
  const pendingId = (pending.communication as ParticipantCommunication).message_id
  f.setPersonal({ ...current, acceptsInput: true })
  f.setOutcome({ state: 'uncertain' })
  const second = { ...request, operation_id: 'uncertain' }
  await f.instance.execute(second, caller)
  const owners = { ...f.owners, authorize: async () => ({ personal_recipient: { reason: 'recipient_retired' } }) }
  const restarted = new ParticipantCommunications(f.directory, owners)
  const fresh = await restarted.execute({ operation: 'read', message_id: pendingId, receipt_only: true }, caller)
  assert.equal((fresh.delivery_receipt as Record<string, unknown>).state, 'recipient_retired')
  const history = await restarted.execute({ operation: 'read', message_id: pendingId }, caller)
  const original = history.communication as ParticipantCommunication
  assert.equal(original.awaiting_current_recipient, undefined)
  assert.deepEqual(original.deliveries, [])
  assert.equal(original.body, request.body)
  const replay = await restarted.execute(second, caller)
  assert.equal((replay.delivery_receipt as Record<string, unknown>).state, 'uncertain')
  assert.equal((replay.delivery_receipt as Record<string, unknown>).alternative, undefined)
  f.setReconcile({ state: 'accepted' })
  await restarted.reconcileExecutionDeliveries(current.executionId)
  const resolved = await restarted.execute(second, caller)
  assert.equal((resolved.delivery_receipt as Record<string, unknown>).state, 'accepted')
  assert.equal(f.calls.length, 1)
})

test('quota Evidence handoff reaches the researcher without its helper or a synthetic input opportunity', async t => {
  const f = await fixture(t)
  const helper = { participantId: 'researcher', executionId: 'exact-author-execution', nativeThreadId: 'former-helper' }
  const root = { ...helper, nativeThreadId: 'exact-author-thread' }
  const opportunity = { executionId: root.executionId, participantId: root.participantId, responsibilityId: null }
  const ref = (id: string) => ({ tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: id } } })
  const evidence = { evidenceId: 'evidence:sign-correction', submissionDigest: participantDigest({ private: 'helper mathematics' }),
    rootThreadId: root.nativeThreadId }
  const notice = { recipient: helper, operationId: 'original-private-1', body: 'private author body', references: [ref('original-private-1')],
    quotaHelperEvidence: evidence }
  await f.instance.queueStoppedScientificCall(notice)
  await f.instance.queueStoppedScientificCall(notice)
  assert.equal(f.calls.length, 0)
  const projection = participantDigest({ owner: 'participant_quota_evidence_handoff', operation_id: participantDigest({ helper, ...evidence }) })
  // Simulate interruption after recording the author's private notice and before writing the projection.
  await fs.unlink(path.join(f.directory, 'communication.' + projection + '.json'))
  const afterRestart = new ParticipantCommunications(f.directory, f.owners)
  await afterRestart.onParticipantInputOpportunity({ ...opportunity, participantId: 'other-researcher' })
  const replacement = new ParticipantCommunications(f.directory, { ...f.owners,
    resolve: async () => ({ ...root, nativeThreadId: 'replacement-root', acceptsInput: true }) })
  await replacement.onParticipantInputOpportunity(opportunity)
  assert.equal(f.calls.length, 0)
  await afterRestart.onParticipantInputOpportunity(opportunity)
  assert.equal(f.calls.length, 1)
  assert.equal(f.calls[0]!.recipient.nativeThreadId, root.nativeThreadId)
  assert.match(f.calls[0]!.text, /evidence:sign-correction/)
  assert.deepEqual(JSON.parse(f.calls[0]!.text).original_read, ref('original-private-1'))
  assert.doesNotMatch(f.calls[0]!.text, /former-helper|private author|helper mathematics/)
  // A later identical attempt under another admission hold has its own recoverable original.
  // The researcher already received the original-operation reference for these exact contents.
  await afterRestart.queueStoppedScientificCall({ ...notice, operationId: 'original-private-2', references: [ref('original-private-2')] })
  await new ParticipantCommunications(f.directory, f.owners).onParticipantInputOpportunity(opportunity)
  assert.equal(f.calls.length, 1)
  await afterRestart.deliverStoppedScientificCalls(helper)
  assert.deepEqual(f.calls.slice(1).map(r => JSON.parse(r.text).original_read), [ref('original-private-1'), ref('original-private-2')])
})

test('stopped scientific calls stay private and reach only their original held native author, once', async t => {
  const f = await fixture(t)
  f.owners.deferOrdinaryInput = () => true
  const root = { participantId: 'review-participant', executionId: 'review-execution', nativeThreadId: 'review-root' }
  const helper = { ...root, nativeThreadId: 'original-helper' }
  const reference = { tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: 'original' } } }
  const notice = { recipient: helper, operationId: 'host/original', body: 'Your submission stopped before dispatch.', references: [reference] }
  const id = participantDigest({ owner: 'participant_stopped_scientific_call', operation_id: notice.operationId })
  const communicationTarget = { kind: 'participant' as const, id: root.participantId }
  await Promise.all([f.instance.queueStoppedScientificCall(notice), f.instance.queueStoppedScientificCall(notice)])
  assert.equal(f.calls.length, 0)
  await assert.rejects(f.instance.queueStoppedScientificCall({ ...notice, recipient: root }), /operation_conflict/)
  await assert.rejects(f.instance.queueStoppedScientificCall({ ...notice, body: 'Different original.' }), /operation_conflict/)
  await assert.rejects(f.instance.queueStoppedScientificCall({ ...notice, references: [{ tool: 'rh_mission', arguments: { operation: 'record_strategy' } }] }), /reference_invalid/)
  const second = new ParticipantCommunications(f.directory, f.owners)
  const list = await second.execute({ operation: 'list', target: communicationTarget }, caller)
  assert.deepEqual(list.communications, [])
  await assert.rejects(second.execute({ operation: 'read', message_id: id }, caller), /unavailable/)
  await assert.rejects(second.execute({ operation: 'attention_note', message_id: id, text: 'suppress', carry_forward: false }, caller), /unavailable/)
  await second.onParticipantInputOpportunity({ ...root, responsibilityId: 'mission.role1' })
  await second.onResponsibilityChanged('mission.role1')
  for (const other of [root, { ...helper, nativeThreadId: 'sibling' }, { ...helper, executionId: 'new-execution' },
    { ...helper, participantId: 'successor' }]) await second.deliverStoppedScientificCalls(other)
  assert.equal(f.calls.length, 0)
  await second.deliverStoppedScientificCalls(helper)
  const [actual] = f.calls
  assert.deepEqual(actual!.recipient, { ...helper, acceptsInput: true })
  assert.deepEqual(JSON.parse(actual!.text), { kind: 'stopped_scientific_call', body: notice.body, original_read: reference })
  assert.equal(actual!.requireHeld, true)
  await second.queueStoppedScientificCall(notice)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.deliverStoppedScientificCalls(helper)
  assert.equal(f.calls.length, 1)
})

test('a completed root turn notice survives restart and reaches only the same active author once', async t => {
  const f = await fixture(t)
  const recipient = { participantId: 'original', executionId: 'exact-author-execution', nativeThreadId: 'exact-author-thread' }
  const notice = { recipient, completedRootTurn: true as const, operationId: 'original-operation', body: 'Read the original filing.',
    references: [{ tool: 'rh_mission_page', arguments: { handle: 'original-input', offset: 0 } }] }
  await f.instance.queueStoppedScientificCall(notice)
  assert.equal(f.calls.length, 0)
  const opportunity = { ...recipient, responsibilityId: null }
  for (const replacement of [{ ...recipient, executionId: 'other-execution' }, { ...recipient, nativeThreadId: 'other-thread' }]) {
    const wrong = new ParticipantCommunications(f.directory, { ...f.owners, resolve: async () => ({ ...replacement, acceptsInput: true }) })
    await wrong.onParticipantInputOpportunity(opportunity)
  }
  assert.equal(f.calls.length, 0)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.onParticipantInputOpportunity(opportunity)
  await restarted.queueStoppedScientificCall(notice)
  await restarted.onParticipantInputOpportunity(opportunity)
  assert.equal(f.calls.length, 1)
  assert.equal(f.calls[0]!.requireHeld, undefined)
  assert.deepEqual(JSON.parse(f.calls[0]!.text), { kind: 'stopped_scientific_call', body: notice.body, original_read: notice.references[0] })
})

test('an exact held author reconciles its original uncertain append without starting a second presentation', async t => {
  const f = await fixture(t)
  const recipient = { participantId: 'p', executionId: 'execution', nativeThreadId: 'root' }
  const notice = { recipient, operationId: 'native-turn/call', body: 'Read the original submission.',
    references: [{ tool: 'rh_mission_page', arguments: { handle: 'private-author-handle', offset: 0 } }] }
  let presentations = 0
  const locators: unknown[] = []
  const owners: ParticipantCommunicationOwners = { ...f.owners,
    resolve: async () => { throw new Error('held author must not be replaced by organization lookup') },
    present: async (actual, input, retainPrepared) => {
      assert.equal(input.requireHeld, true)
      assert.deepEqual(actual, { ...recipient, acceptsInput: true })
      await retainPrepared({ exact: 'native-locator' })
      presentations++
      return { state: 'uncertain', reason: 'lost acknowledgement' }
    },
    reconcile: async (actual, deliveryId, prepared) => {
      assert.equal(actual.nativeThreadId, recipient.nativeThreadId)
      assert.ok(deliveryId)
      locators.push(prepared?.locator)
      return { state: locators.length === 1 ? 'uncertain' : 'accepted' }
    } }
  const owner = new ParticipantCommunications(f.directory, owners)
  await owner.queueStoppedScientificCall(notice)
  await owner.deliverStoppedScientificCalls(recipient)
  const restarted = new ParticipantCommunications(f.directory, owners)
  await restarted.onParticipantInputOpportunity({ ...recipient, responsibilityId: null })
  await restarted.reconcileExecutionDeliveries(recipient.executionId)
  assert.deepEqual(locators, [])
  for (let i = 0; i < 3; i++) await restarted.deliverStoppedScientificCalls(recipient)
  assert.deepEqual(locators, [{ exact: 'native-locator' }, { exact: 'native-locator' }])
  assert.equal(presentations, 1)
})

test('reopened helper canonical opportunity selects only that author and keeps the original notice identity', async t => {
  const f = await fixture(t)
  const helper = { participantId: 'researcher', executionId: 'research-exec', nativeThreadId: 'original-helper' }
  const turn = { turnId: 'working-helper-turn', custodyId: 'reopened-helper-custody' }
  const add = (id: string) => f.instance.queueStoppedScientificCall({ recipient: helper, operationId: id, body: 'Review the original submission.',
    references: [{ tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: id } } }] })
  await add('first-submission')
  await add('second-submission')
  f.setOutcome({ state: 'unavailable', reason: 'helper_already_closed' })
  await f.instance.deliverStoppedScientificCalls(helper)
  const held = f.calls.slice()
  assert.equal(held.length, 2)
  assert.ok(held.every(attempt => attempt.requireHeld && attempt.activeHelperTurn === undefined))
  const resumed = new ParticipantCommunications(f.directory, f.owners)
  assert.equal(await resumed.hasPendingStoppedScientificCalls(helper), true)
  for (const actor of [{ ...helper, nativeThreadId: 'root' }, { ...helper, nativeThreadId: 'other-helper' }, { ...helper, executionId: 'successor' }]) {
    assert.equal(await resumed.hasPendingStoppedScientificCalls(actor), false)
    await resumed.deliverStoppedScientificCalls(actor, turn)
  }
  assert.equal(f.calls.length, 2)
  f.setOutcome({ state: 'accepted' })
  await resumed.deliverStoppedScientificCalls(helper, turn)
  const active = f.calls.slice(held.length)
  assert.deepEqual(active.map(c => c.deliveryId).sort(), held.map(c => c.deliveryId).sort())
  for (const attempt of active) {
    assert.equal(attempt.requireHeld, undefined)
    assert.deepEqual(attempt.activeHelperTurn, turn)
    assert.equal(attempt.text, held.find(old => old.deliveryId === attempt.deliveryId)!.text)
    assert.deepEqual(attempt.recipient, { ...helper, acceptsInput: true })
  }
  const again = new ParticipantCommunications(f.directory, f.owners)
  assert.equal(await again.hasPendingStoppedScientificCalls(helper), false)
  await again.deliverStoppedScientificCalls(helper, turn)
  assert.equal(f.calls.length, 4)
})

test('an unresolved helper queue reconciles the original turn and custody across a later reopen', async t => {
  const f = await fixture(t)
  const helper = { participantId: 'p', executionId: 'execution', nativeThreadId: 'helper' }
  const first = { turnId: 'first', custodyId: 'c1' }
  const later = { turnId: 'later', custodyId: 'c2' }
  const locator = { custodyId: first.custodyId, expectedTurnId: first.turnId }
  let submissions = 0
  let confirmations = 0
  const owners: ParticipantCommunicationOwners = { ...f.owners,
    present: async (recipient, input, retainPrepared) => {
      assert.equal(recipient.nativeThreadId, helper.nativeThreadId)
      assert.deepEqual(input.activeHelperTurn, first)
      await retainPrepared(locator)
      submissions++
      return { state: 'uncertain', reason: 'native_queue_has_not_confirmed_context_application' }
    },
    reconcile: async (recipient, _id, prepared, original) => {
      assert.equal(recipient.nativeThreadId, helper.nativeThreadId)
      assert.deepEqual(original, first)
      assert.deepEqual(prepared?.locator, locator)
      confirmations++
      return { state: confirmations === 1 ? 'uncertain' : 'accepted' }
    } }
  await f.instance.queueStoppedScientificCall({ recipient: helper, operationId: 'reopen-test', body: 'Review original submission.',
    references: [{ tool: 'rh_mission_page', arguments: { handle: 'private-author-handle', offset: 0 } }] })
  const owner = new ParticipantCommunications(f.directory, owners)
  await owner.deliverStoppedScientificCalls(helper, first)
  const restored = new ParticipantCommunications(f.directory, owners)
  await restored.reconcileExecutionDeliveries('different-execution')
  assert.equal(confirmations, 0)
  await restored.reconcileExecutionDeliveries(helper.executionId)
  assert.equal(await restored.hasPendingStoppedScientificCalls(helper), true)
  await restored.deliverStoppedScientificCalls(helper, later)
  assert.equal(await restored.hasPendingStoppedScientificCalls(helper), false)
  assert.equal(submissions, 1)
  assert.equal(confirmations, 2)
})

test('parking reconciles only the original active-helper attempt and leaves an expired notice pending for actual resume', async t => {
  const f = await fixture(t)
  const author = { participantId: 'p', executionId: 'exec', nativeThreadId: 'helper' }
  const original = { turnId: 'earlier', custodyId: 'original-custody' }
  const attempted: string[] = []
  let reconciles = 0
  const owners: ParticipantCommunicationOwners = { ...f.owners,
    present: async (recipient, input) => {
      assert.equal(recipient.nativeThreadId, author.nativeThreadId)
      attempted.push(input.deliveryId)
      return { state: input.activeHelperTurn ? 'uncertain' : 'accepted' }
    },
    reconcile: async (recipient, id, prepared, opportunity) => {
      assert.equal(id, attempted[0])
      assert.equal(recipient.nativeThreadId, author.nativeThreadId)
      assert.equal(prepared, undefined)
      assert.deepEqual(opportunity, original)
      reconciles++
      return { state: 'unavailable', reason: 'confirmed_expired_before_application' }
    } }
  const owner = new ParticipantCommunications(f.directory, owners)
  await owner.queueStoppedScientificCall({ recipient: author, operationId: 'expired', body: 'Check the original.',
    references: [{ tool: 'rh_mission_page', arguments: { handle: 'author-only', offset: 0 } }] })
  await owner.reconcileExecutionDeliveries(author.executionId)
  assert.equal(reconciles, 0)
  await owner.deliverStoppedScientificCalls(author, original)
  const restored = new ParticipantCommunications(f.directory, owners)
  await restored.reconcileExecutionDeliveries(author.executionId)
  await restored.reconcileExecutionDeliveries(author.executionId)
  assert.equal(reconciles, 1)
  assert.equal(attempted.length, 1)
  assert.equal(await restored.hasPendingStoppedScientificCalls(author), true)
  await restored.deliverStoppedScientificCalls(author)
  assert.deepEqual(attempted, [attempted[0], attempted[0]])
  assert.equal(await restored.hasPendingStoppedScientificCalls(author), false)
})

test('A1 attention follows live exact stages through native unavailability, restart and Role1 succession', async t => {
  const f = await fixture(t)
  const candidate_ref = { mission_id: 'mission', candidate_id: 'complete-RH', revision: 4, digest_sha256: 'a'.repeat(64) }
  const initial = { stage: 'awaiting_a1_review', claim_disposition: 'disproof', candidate_ref,
    stage_ref: { kind: 'candidate', identity: 'complete-RH', revision: 4, payload_sha256: 'a'.repeat(64) },
    review_disposition: null, assignments: [] }
  const project = (claim: Record<string, unknown>) => role1ProofNotices('mission', [claim])
  const opened = project(initial)
  f.setCurrent({ ...beforeOpportunity, nativeThreadId: 'before-thread', acceptsInput: false })
  await f.instance.reconcileProofAttention('mission', opened)
  assert.equal(f.calls.length, 0)
  f.setCurrent({ ...beforeOpportunity, nativeThreadId: 'before-thread', acceptsInput: true })
  const recovered = new ParticipantCommunications(f.directory, f.owners)
  await recovered.onParticipantInputOpportunity(beforeOpportunity)
  assert.equal(f.calls.length, 0) // old mail requires the current Core cut
  await recovered.reconcileProofAttention('mission', opened)
  await recovered.reconcileProofAttention('mission', opened)
  assert.equal(f.calls.length, 1)
  assert.match(f.calls[0]!.text, /independent triage.*private human-facing manuscript in parallel/)
  const staffed = { assignment_id: 'triage-1', role: 'candidate_a1_reviewer', assignment_revision: 1, participant_id: 'reviewer',
    participant_status: 'active', execution_id: 'triage-turn', execution_state: 'running', lifecycle: 'active',
    launch_state: 'materialized', work_disposition: 'continue' }
  await recovered.reconcileProofAttention('mission', project({ ...initial, assignments: [staffed] }))
  await recovered.reconcileProofAttention('mission', project({ ...initial, assignments: [{ ...staffed, work_disposition: 'suspend' }] }))
  assert.equal(f.calls.length, 1)
  const ended = project({ ...initial, assignments: [{ ...staffed, execution_state: 'stopped' }] })
  await recovered.reconcileProofAttention('mission', ended)
  assert.match(f.calls[1]!.text, /ended without the required recorded disposition/)
  assert.equal(f.calls.length, 2)
  const interrupted = { ...staffed, execution_state: 'stopped', blockers: ['participant_formal_context_absent', 'execution_stopped'] }
  const blocked = project({ ...initial, assignments: [interrupted] })
  assert.match(blocked[0]!.body, /entire stored name/)
  assert.match(blocked[0]!.body, /commission_a1_review/)
  const grantDetails = (formalGrant: Record<string, unknown> | null) => role1ProofNotices('mission',
    [{ ...initial, assignments: [interrupted] }], undefined,
    () => ({ participantId: 'reviewer', assignmentId: 'triage-1', formalGrant }))[0]!
  assert.match(grantDetails(null).body, /No personal grant retained/)
  const participant_binding = { participant_id: 'reviewer', assignment_id: 'triage-1', execution_id: 'triage-turn', assignment_revision: 1 }
  assert.match(grantDetails({ participant_binding }).body, /retained for this assignment revision/)
  assert.match(grantDetails({ participant_binding: { ...participant_binding, assignment_revision: 2 } }).body,
    /different assignment revision/)
  assert.doesNotMatch(grantDetails({ participant_binding: { ...participant_binding, participant_id: 'another' } }).body,
    /grant was retained|different assignment revision/)
  assert.notEqual(blocked[0]!.operationId, ended[0]!.operationId)
  assert.deepEqual(project({ ...initial, assignments: [interrupted] }), blocked)
  assert.deepEqual(project({ ...initial, assignments: [interrupted, { ...staffed, assignment_id: 'replacement' }] }), opened)
  const ready = project({ ...initial, stage: 'awaiting_admission_case',
    stage_ref: { kind: 'evidence', identity: 'triage', revision: 1, payload_sha256: 'b'.repeat(64) } })
  f.setOutcome({ state: 'uncertain', reason: 'reply lost after native admission' })
  await recovered.reconcileProofAttention('mission', ready)
  assert.equal(f.calls.length, 3)
  const again = new ParticipantCommunications(f.directory, f.owners)
  f.setReconcile({ state: 'accepted', nativeTurnId: 'already-reached' })
  await again.reconcileProofAttention('mission', ready)
  assert.equal(f.calls.length, 3)
  f.setOutcome({ state: 'accepted' })
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true })
  await again.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 4)
  assert.match(f.calls[3]!.text, /Open the Admission Case/)
  assert.deepEqual(f.calls.slice(3).map(call => call.recipient.nativeThreadId), ['successor-thread'])
  await again.reconcileProofAttention('mission', [])
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'after-thread', acceptsInput: true })
  await again.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 4)
})

test('A1 instructions distinguish exact reviews, correction and canonical rebind', () => {
  const candidate_ref = { mission_id: 'mission', candidate_id: 'claim', revision: 1, digest_sha256: 'f'.repeat(64) }
  const current = { candidate_ref, claim_disposition: 'proof', assignments: [],
    stage_ref: { kind: 'evidence', identity: 'case', revision: 1, payload_sha256: '1'.repeat(64) } }
  const build = (stage: string, disposition = '', digest = '1'.repeat(64)) => role1ProofNotices('mission', [{
    ...current, stage, stage_ref: { ...current.stage_ref, payload_sha256: digest }, review_disposition: disposition }])[0]!
  assert.match(build('awaiting_admission_review').body, /independent examination of the exact frozen Case/)
  const objection = build('awaiting_admission_decision', 'material_objection')
  assert.match(objection.body, /source-backed challenge/)
  const corrected = build('awaiting_admission_decision', 'no_material_objection', '2'.repeat(64))
  assert.notEqual(corrected.operationId, objection.operationId)
  assert.match(corrected.body, /favorable Review requires a separate admitter/)
  assert.match(build('awaiting_external_canonical_rebind').body, /separate canonical writer/)
  assert.throws(() => role1ProofNotices('another-mission', [{ ...current, stage: 'awaiting_a1_review' }]))
})

test('different authors can send to a busy responsibility while a sender and its retries stay ordered', async t => {
  const f = await fixture(t)
  const peer = { participantId: 'peer', executionId: 'peer-work', nativeThreadId: 'peer-thread' }
  const direct = { kind: 'participant', id: beforeOpportunity.participantId }
  let release!: () => void, enter!: () => void
  const waiting = new Promise<void>(resolve => { enter = resolve })
  const gate = new Promise<void>(resolve => { release = resolve })
  const authorized: string[] = []
  f.owners.authorize = async author => {
    authorized.push(author.executionId)
    if (authorized.length === 1) { enter(); await gate }
  }
  const request = { operation: 'send', target, body: 'qualified statement', operation_id: 'same-local-id' }
  const first = f.instance.execute(request, caller)
  const replay = f.instance.execute(request, caller)
  const conflict = assert.rejects(f.instance.execute({ ...request, target: direct }, caller), /operation_conflict/)
  await waiting
  try {
    await f.instance.onParticipantInputOpportunity(afterOpportunity)
    const second = await f.instance.execute({ ...request, body: 'independent caution' }, peer)
    assert.equal(second.replay, false)
    assert.deepEqual(authorized, [caller.executionId, peer.executionId])
    assert.deepEqual(f.calls.map(c => JSON.parse(c.text).body), ['independent caution'])
  } finally { release() }
  assert.equal((await first).replay, false)
  assert.equal((await replay).replay, true)
  await conflict
  assert.equal(f.calls.length, 2)
  const restart = new ParticipantCommunications(f.directory, f.owners)
  const again = await Promise.all([restart.execute(request, caller),
    restart.execute({ ...request, body: 'independent caution' }, peer)])
  assert.ok(again.every(v => v.replay))
  assert.equal(f.calls.length, 2)
})

test('a pending presentation and repeated proof checks cannot fence other correspondence', async t => {
  const f = await fixture(t)
  const proof = [{ operationId: 'active', body: 'An open claim needs review.', references: [] }]
  await f.instance.reconcileProofAttention('mission', proof)
  const peer = { participantId: 'reviewer', executionId: 'reviewer-work', nativeThreadId: 'reviewer-thread' }
  let release!: () => void, enter!: () => void
  const waiting = new Promise<void>(resolve => { enter = resolve })
  const gate = new Promise<void>(resolve => { release = resolve })
  const present = f.owners.present
  f.owners.present = async (...args) => {
    if (JSON.parse(args[1].text).body === 'initial') { enter(); await gate }
    return present(...args)
  }
  const request = { operation: 'send', operation_id: 'first', target, body: 'initial' }
  const first = f.instance.execute(request, caller)
  await waiting
  const opportunities = Array.from({ length: 20 }, () => f.instance.onParticipantInputOpportunity(beforeOpportunity))
  const replay = f.instance.execute(request, caller)
  let drained = false
  const drain = f.instance.drain().then(() => { drained = true })
  try {
    // Includes a second, unrelated send to the same holder. Only its actual
    // presentation is subject to that execution's native ordering boundary.
    const sends = await Promise.all([
      f.instance.reconcileProofAttention('mission', proof),
      f.instance.execute({ ...request, body: 'comparison' }, peer),
      f.instance.execute({ ...request, body: 'other follow-up', operation_id: 'second',
        target: { kind: 'participant', id: 'another' } }, peer),
    ])
    assert.equal(sends[1].replay, false)
    assert.equal(sends[2].replay, false)
    assert.equal(drained, false)
    assert.equal(f.reconciles(), 0)
  } finally { release() }
  await Promise.all([first, drain, ...opportunities])
  assert.equal((await replay).replay, true)
  assert.equal(f.reconciles(), 0)
  assert.equal(f.calls.length, 4)
  assert.equal(new Set(f.calls.map(call => call.deliveryId)).size, 4)
})

test('input selection behind a fence sees the holder change and waits for the original receipt', async t => {
  const f = await fixture(t)
  let enter!: () => void, release!: () => void
  const entered = new Promise<void>(resolve => { enter = resolve })
  const gate = new Promise<void>(resolve => { release = resolve })
  const original = f.owners.present
  f.owners.present = async (...args) => {
    if (!f.calls.length) { enter(); await gate }
    return original(...args)
  }
  const sent = f.instance.execute({ operation: 'send', operation_id: 'slow', target,
    attention: 'next_input', body: 'timely observation' }, caller)
  await entered
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'thread-after', acceptsInput: false })
  const moved = f.instance.onResponsibilityChanged(target.id)
  const oldChance = f.instance.onParticipantInputOpportunity(beforeOpportunity)
  const newChance = f.instance.onParticipantInputOpportunity(afterOpportunity)
  const reconcile = f.instance.reconcileExecutionDeliveries(beforeOpportunity.executionId)
  release()
  await Promise.all([sent, moved, oldChance, newChance, reconcile])
  assert.equal(f.calls.length, 1)
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'thread-after', acceptsInput: true })
  await Promise.all(Array.from({ length: 12 }, () => f.instance.onParticipantInputOpportunity(afterOpportunity)))
  assert.deepEqual(f.calls.map(x => x.recipient.executionId), [beforeOpportunity.executionId, afterOpportunity.executionId])
  assert.equal(f.reconciles(), 0)
})

test('a delayed presentation cannot erase a handling decision or cross a holder change and later send', async t => {
  const f = await fixture(t)
  const peer = { participantId: 'peer', executionId: 'peer-work', nativeThreadId: 'peer-thread' }
  let release!: () => void, enter!: () => void
  const waiting = new Promise<void>(resolve => { enter = resolve })
  const gate = new Promise<void>(resolve => { release = resolve })
  const present = f.owners.present
  f.owners.present = async (...args) => {
    if (f.calls.length === 0) { enter(); await gate }
    return present(...args)
  }
  const first = f.instance.execute({ operation: 'send', target, body: 'earlier result', operation_id: 'first',
    attention: 'next_input' }, caller)
  await waiting
  const id = participantDigest({ author: caller, operation_id: 'first' })
  const handled = f.instance.execute({ operation: 'attention_note', message_id: id, text: 'Resolved locally.',
    carry_forward: false }, peer)
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'thread-after', acceptsInput: true })
  const changed = f.instance.onResponsibilityChanged(target.id)
  const later = f.instance.execute({ operation: 'send', target, body: 'separate result', operation_id: 'later' }, peer)
  release()
  await Promise.all([first, handled, changed, later])
  const restart = new ParticipantCommunications(f.directory, f.owners)
  await restart.onResponsibilityChanged(target.id)
  assert.deepEqual(f.calls.map(c => [c.recipient.executionId, JSON.parse(c.text).body]),
    [['before-execution', 'earlier result'], ['after-execution', 'separate result']])
  const retained = await restart.execute({ operation: 'read', message_id: id }, peer)
  assert.match(JSON.stringify(retained.communication), /Resolved locally/)
})

test('message timing separates the queued send, current authority, recipient and native preparation', async t => {
  const f = await fixture(t)
  let enter!: () => void, unblock!: () => void
  const entered = new Promise<void>(resolve => { enter = resolve })
  const blocked = new Promise<void>(resolve => { unblock = resolve })
  let clock = 0
  const timings = new ParticipantTimings(() => clock)
  const present = f.owners.present
  f.owners.present = async (...args) => {
    if (!f.calls.length) { enter(); await blocked }
    else {
      await args[2]({ version: 1, deliveryId: args[1].deliveryId })
      clock += 500
    }
    return present(...args)
  }
  const send = (operation_id: string, measurement?: ParticipantTimings) =>
    f.instance.execute({ operation: 'send', operation_id, target, body: 'fixture payload' }, caller, measurement)
  const first = send('first')
  await entered
  const second = send('second', timings)
  const waiting = timings.snapshot()
  clock += 3000
  unblock()
  const [, result] = await Promise.all([first, second])
  assert.deepEqual(waiting, {})
  const stages = timings.snapshot()
  assert.equal(stages.communication_queue?.wall_inclusive_seconds, 3)
  assert.equal(stages.communication_authorize?.calls, 1)
  assert.equal(stages.communication_store?.calls, 5) // original lookup, new message, intent, preparation and outcome
  assert.equal(stages.communication_delivery?.wall_inclusive_seconds, 0.5)
  assert.equal(stages.delivery_resolve?.calls, 1)
  assert.equal(stages.delivery_present?.wall_inclusive_seconds, 0.5)
  assert.equal(stages.delivery_prepare?.calls, 1)
  assert.equal(stages.delivery_reconcile, undefined)
  assert.equal(JSON.stringify(result).includes('wall_inclusive_seconds'), false)
  const replay = new ParticipantTimings()
  assert.equal((await send('second', replay)).replay, true)
  assert.equal(replay.snapshot().communication_authorize?.calls, 1)
  assert.equal(replay.snapshot().communication_delivery, undefined)
  assert.equal(f.calls.length, 2)
  f.deny()
  await assert.rejects(send('denied', replay), /caller_not_authorized/)
  assert.equal(replay.snapshot().communication_authorize?.failed_calls, 1)
  assert.equal(f.calls.length, 2)
})

test('durable exact operation replay does not duplicate native input; changed body conflicts', async (t) => {
  const f = await fixture(t)
  const request = { operation: 'send', operation_id: 'original-op', target, body: 'The uniformity condition remains unresolved.' }
  const result = await f.instance.execute(request, caller)
  assert.equal(f.calls.length, 1)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  assert.equal((await restarted.execute(request, caller)).replay, true)
  assert.equal(f.calls.length, 1)
  await assert.rejects(restarted.execute({ ...request, body: 'Changed claim' }, caller), /operation_conflict/)
  const message = result.communication as { message_id: string }
  const read = await restarted.execute({ operation: 'read', message_id: message.message_id }, caller)
  assert.deepEqual(read.communication, result.communication)
})

test('interrupted restart during durable mail intent defers presentation without losing the original', async t => {
  const f = await fixture(t)
  let checks = 0
  f.owners.deferOrdinaryInput = () => ++checks > 1
  const request = await f.instance.sendRole1Request('mission', 'during-write', 'Preserve the original.', [])
  assert.equal(request.delivery_state, 'pending')
  assert.equal(checks, 2)
  assert.equal(f.calls.length, 0)
  const recovered = new ParticipantCommunications(f.directory, f.owners)
  await recovered.onParticipantInputOpportunity(beforeOpportunity)
  assert.equal(f.calls.length, 0)
  f.owners.deferOrdinaryInput = () => false
  await recovered.onParticipantInputOpportunity(beforeOpportunity)
  await recovered.onParticipantInputOpportunity(beforeOpportunity)
  const final = await recovered.readRole1Request('mission', 'during-write')
  assert.ok(final.status === 'found')
  assert.equal(final.delivery_state, 'accepted')
  assert.equal(final.message_id, request.message_id)
  assert.equal(f.calls.length, 1)
  assert.equal(JSON.parse(f.calls[0]!.text).body, 'Preserve the original.')
  assert.equal(f.reconciles(), 0)
})

test('operator request follows the first available Role1 across restart and remains a single delivered request', async t => {
  const f = await fixture(t)
  const original = { participantId: 'first', executionId: 'first-execution', nativeThreadId: 'first-thread', acceptsInput: false }
  f.setCurrent(original)
  const send = (owner: ParticipantCommunications) => owner.sendRole1Request('mission', 'original', 'Check the complete grade.', ['context:grade@2'])
  const pending = await send(f.instance)
  assert.equal(pending.delivery_state, 'pending')
  assert.equal(f.calls.length, 0)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  assert.deepEqual(await restarted.readRole1Request('mission', 'original'), pending)
  assert.equal(f.calls.length, 0)
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'after-thread', acceptsInput: true })
  await restarted.onParticipantInputOpportunity(afterOpportunity)
  const delivered = await restarted.readRole1Request('mission', 'original')
  assert.ok(delivered.status === 'found')
  assert.equal(delivered.delivery_state, 'accepted')
  assert.equal(delivered.message_id, pending.message_id)
  assert.equal(f.calls[0]!.recipient.nativeThreadId, 'after-thread')
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true })
  await restarted.onResponsibilityChanged(target.id)
  assert.deepEqual(await send(restarted), delivered)
  assert.equal(f.calls.length, 1)
})

test('operator receipt reads preserve uncertainty; changing holders never blindly presents an uncertain original', async t => {
  const f = await fixture(t)
  const send = (owner: ParticipantCommunications) => owner.sendRole1Request('mission', 'unknown', 'Research the signed form.', [])
  f.setOutcome({ state: 'uncertain', reason: 'reply lost' })
  const unknown = await send(f.instance)
  assert.equal(unknown.delivery_state, 'uncertain')
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true })
  f.setOutcome({ state: 'accepted' })
  await restarted.onResponsibilityChanged(target.id)
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  assert.deepEqual(await send(restarted), unknown)
  assert.deepEqual(await restarted.readRole1Request('mission', 'unknown'), unknown)
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 0)
  f.setReconcile({ state: 'unavailable', reason: 'original_not_admitted' })
  await restarted.reconcileExecutionDeliveries(beforeOpportunity.executionId)
  const pending = await restarted.readRole1Request('mission', 'unknown')
  assert.ok(pending.status === 'found')
  assert.equal(pending.delivery_state, 'pending')
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  const delivered = await restarted.readRole1Request('mission', 'unknown')
  assert.ok(delivered.status === 'found')
  assert.equal(delivered.delivery_state, 'accepted')
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[1]!.recipient.nativeThreadId, 'successor-thread')
})

test('95 pending messages across 58 recipients rebuild once and only matching opportunities spend owner reads', async t => {
  const f = await fixture(t)
  let reachable = false
  const resolved: string[] = []
  f.owners.resolve = async destination => {
    resolved.push(destination.id)
    return reachable ? { participantId: destination.id, executionId: `exec-${destination.id}`,
      nativeThreadId: `thread-${destination.id}`, acceptsInput: true } : null
  }
  f.setOutcome({ state: 'unavailable' })
  for (let i = 0; i < 95; i++) {
    reachable = i >= 91
    await f.instance.execute({ operation: 'send', operation_id: `pending-${i}`,
      target: { kind: 'participant', id: `researcher-${i % 58}` }, body: `Retained result ${i}` }, caller)
  }
  assert.equal(f.calls.length, 4)
  f.calls.length = 0
  resolved.length = 0
  f.setOutcome({ state: 'accepted' })

  const open = fs.open.bind(fs)
  let recordReads = 0
  t.mock.method(fs, 'open', async (...args: Parameters<typeof fs.open>) => {
    if (path.dirname(String(args[0])) === f.directory && /^communication\.[a-f0-9]{64}\.json$/.test(path.basename(String(args[0])))) recordReads++
    return open(...args)
  })
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  const other = { participantId: 'other', executionId: 'exec-other', responsibilityId: null }
  await restarted.onParticipantInputOpportunity(other)
  assert.equal(recordReads, 95, 'cold startup loads each original once')
  assert.deepEqual(resolved, [])
  recordReads = 0
  await Promise.all(Array.from({ length: 12 }, () => restarted.onParticipantInputOpportunity(other)))
  assert.equal(recordReads, 0, 'unrelated warm opportunities open no communication records')
  assert.deepEqual(resolved, [])

  const selected = { participantId: 'researcher-0', executionId: 'exec-researcher-0', responsibilityId: null }
  await Promise.all([restarted.onParticipantInputOpportunity(selected), restarted.onParticipantInputOpportunity(selected)])
  assert.equal(recordReads, 2)
  assert.deepEqual(resolved, ['researcher-0', 'researcher-0'])
  assert.deepEqual(f.calls.map(call => JSON.parse(call.text).body).sort(), ['Retained result 0', 'Retained result 58'])

  const send = (body: string) => restarted.execute({ operation: 'send', operation_id: body,
    target: { kind: 'participant', id: 'other' }, body }, caller)
  await Promise.all([restarted.onParticipantInputOpportunity(other), send('first new message'),
    restarted.onParticipantInputOpportunity(selected), send('second new message')])
  assert.deepEqual(resolved, ['researcher-0', 'researcher-0', 'other', 'other'])
  assert.deepEqual(f.calls.slice(2).map(call => JSON.parse(call.text).body), ['first new message', 'second new message'])
})

test('a held restart and scope revisions resolve 233 settled messages once per batch without rewrites', async t => {
  const f = await fixture(t)
  for (let i = 0; i < 233; ++i) {
    await f.instance.execute({ operation: 'send', operation_id: 'carried-' + i, target,
      body: 'Retained result ' + i, attention: 'next_input' }, caller)
  }
  const held = { ...beforeOpportunity, nativeThreadId: 'before-thread', acceptsInput: false }
  f.setCurrent(held)
  const resolved: string[] = []
  const restarted = new ParticipantCommunications(f.directory, { ...f.owners, resolve: async destination => {
    resolved.push(destination.id)
    return f.owners.resolve(destination)
  } })
  const open = fs.open.bind(fs)
  let reads = 0
  t.mock.method(fs, 'open', async (...args: Parameters<typeof fs.open>) => {
    if (path.dirname(String(args[0])) === f.directory && String(args[0]).endsWith('.json')) ++reads
    return open(...args)
  })
  const writes = t.mock.method(fs, 'rename')
  await restarted.onResponsibilityChanged(target.id)
  assert.equal(reads, 233)
  assert.deepEqual(resolved, [target.id])
  f.setCurrent({ ...held, acceptsInput: true })
  await Promise.all(Array.from({ length: 9 }, () => restarted.onResponsibilityChanged(target.id)))
  assert.deepEqual(resolved, Array(10).fill(target.id))
  assert.equal(reads, 233)
  assert.equal(writes.mock.callCount(), 0)
  assert.equal(f.calls.length, 233)
  await Promise.all([restarted.onResponsibilityChanged(target.id), restarted.execute({
    operation: 'send', operation_id: 'other', target: { kind: 'participant', id: 'other' }, body: 'New result' }, caller)])
  assert.deepEqual(resolved.slice(10), [target.id, 'other'])
  assert.equal(f.calls.length, 234)
  assert.equal(f.calls.at(-1)!.recipient.participantId, 'other')
})

test('a changed address is resolved afresh and a failed lookup still leaves recoverable work', async t => {
  const f = await fixture(t)
  const sent = await f.instance.execute({ operation: 'send', operation_id: 'carry', target,
    body: 'Correct this step', attention: 'next_input' }, caller)
  const id = (sent.communication as ParticipantCommunication).message_id
  const original = { ...beforeOpportunity, nativeThreadId: 'before-thread', acceptsInput: true }
  const resolve = f.owners.resolve
  let calls = 0
  f.owners.resolve = async destination => { ++calls; return resolve(destination) }
  for (const changed of [{ participantId: 'other' }, { nativeThreadId: 'different' }]) {
    calls = 0
    f.setCurrent({ ...original, ...changed })
    await f.instance.onResponsibilityChanged(target.id)
    assert.equal(calls, 2, 'an incomplete identity match cannot skip the normal delivery path')
  }
  assert.equal(f.calls.length, 1)
  f.owners.resolve = async () => { throw new Error('owner_unavailable') }
  await assert.rejects(f.instance.onResponsibilityChanged(target.id), /owner_unavailable/)
  const read = async () => (await f.instance.execute({ operation: 'read', message_id: id }, caller)).communication as ParticipantCommunication
  assert.equal((await read()).awaiting_current_recipient, true)
  f.owners.resolve = resolve
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'new-thread', acceptsInput: true })
  const cold = new ParticipantCommunications(f.directory, f.owners)
  await cold.onParticipantInputOpportunity(successorOpportunity)
  await cold.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls.at(-1)!.recipient.nativeThreadId, 'new-thread')
  assert.equal((await read()).awaiting_current_recipient, undefined)
})

test('an interrupted replacement cannot leave an old acceptance eligible for a skip', async t => {
  const f = await fixture(t)
  const result = await f.instance.execute({ operation: 'send', operation_id: 'interrupted', target,
    body: 'Still relevant', attention: 'next_input' }, caller)
  const id = (result.communication as ParticipantCommunication).message_id
  const rename = fs.rename.bind(fs)
  const replace = t.mock.method(fs, 'rename', async (...args: Parameters<typeof fs.rename>) => {
    await rename(...args)
    throw new Error('sync_failed_after_replace')
  })
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: false })
  await assert.rejects(f.instance.onResponsibilityChanged(target.id), /sync_failed_after_replace/)
  replace.mock.restore()
  f.setCurrent({ ...beforeOpportunity, nativeThreadId: 'before-thread', acceptsInput: false })
  await f.instance.onResponsibilityChanged(target.id)
  const read = await f.instance.execute({ operation: 'read', message_id: id }, caller)
  assert.equal((read.communication as ParticipantCommunication).awaiting_current_recipient, undefined)
  assert.equal(f.calls.length, 1)
})

test('a change between the batch lookup and actual delivery cannot redirect a presentation', async t => {
  const f = await fixture(t)
  for (const key of ['first', 'second']) {
    await f.instance.execute({ operation: 'send', operation_id: key, target, body: key, attention: 'next_input' }, caller)
  }
  const resolutions = [afterOpportunity, successorOpportunity, successorOpportunity]
  f.owners.resolve = async () => ({ ...resolutions.shift()!, nativeThreadId: 'current', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(resolutions.length, 0)
  assert.deepEqual(f.calls.slice(2).map(c => [c.recipient.participantId, JSON.parse(c.text).body]),
    [['successor', 'first'], ['successor', 'second']])
})

test('opportunities select exact and governing targets in order and recheck the current execution', async t => {
  const f = await fixture(t)
  let reachable = false
  const resolutions: string[] = []
  f.owners.resolve = async destination => {
    resolutions.push(destination.id)
    return reachable ? { ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true } : null
  }
  const direct = { kind: 'participant', id: successorOpportunity.participantId }
  for (const [id, destination] of [['first', target], ['second', direct], ['third', target]] as const) {
    await f.instance.execute({ operation: 'send', operation_id: id, target: destination, body: id }, caller)
  }
  reachable = true
  resolutions.length = 0
  await f.instance.onParticipantInputOpportunity({ ...beforeOpportunity, responsibilityId: null })
  assert.deepEqual(resolutions, [], 'an attached researcher does not use the executive responsibility channel')
  await f.instance.onParticipantInputOpportunity(beforeOpportunity)
  assert.deepEqual(resolutions, [target.id, target.id])
  assert.equal(f.calls.length, 0, 'the former holder cannot trigger presentation to its successor')
  resolutions.length = 0
  await f.instance.onParticipantInputOpportunity(successorOpportunity)
  assert.deepEqual(resolutions, [target.id, direct.id, target.id])
  assert.deepEqual(f.calls.map(call => JSON.parse(call.text).body), ['first', 'second', 'third'])
})

test('unknown native reply is reconciled, never replayed on absence', async (t) => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain', reason: 'reply_lost' })
  await f.instance.execute({ operation: 'send', operation_id: 'uncertain', target, body: 'Inspect the original derivation.' }, caller)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.onParticipantInputOpportunity(beforeOpportunity)
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 1)
  f.setReconcile({ state: 'accepted', nativeInputId: f.calls[0].deliveryId })
  await restarted.onParticipantInputOpportunity(beforeOpportunity)
  await restarted.onParticipantInputOpportunity(beforeOpportunity)
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 2)
})

test('a carried message with two uncertain attempts settles only the original execution selected', async t => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain' })
  const sent = await f.instance.execute({ operation: 'send', operation_id: 'carried', target,
    body: 'The original input still needs reconciliation.', attention: 'next_input' }, caller)
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 2)
  const recovered: string[] = []
  f.owners.reconcile = async original => { recovered.push(original.executionId); return { state: 'accepted' } }
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.reconcileExecutionDeliveries('unrelated-execution')
  await restarted.reconcileExecutionDeliveries(beforeOpportunity.executionId)
  await restarted.reconcileExecutionDeliveries(beforeOpportunity.executionId)
  assert.deepEqual(recovered, [beforeOpportunity.executionId])
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  assert.deepEqual(recovered, [beforeOpportunity.executionId, successorOpportunity.executionId])
  assert.equal(f.calls.length, 2, 'reconciliation of either execution never re-presents an accepted input')
  const message = sent.communication as ParticipantCommunication
  const final = (await restarted.execute({ operation: 'read', message_id: message.message_id }, caller)).communication as ParticipantCommunication
  assert.deepEqual(final.deliveries.map(attempt => participantEffectiveInputOutcome(attempt).state), ['accepted', 'accepted'])
})

test('held native input preparation is durable before append and survives a missing append reply', async t => {
  const f = await fixture(t)
  const locator = { version: 1, threadId: 'before-thread', executionId: 'before-execution',
    custodyId: 'original-native-custody', deliveryId: '', nativeItemId: 'original-owner-input',
    sourceName: 'canonical-original-history', byteOffset: 412, nextOrdinal: 7 }
  let presentations = 0
  let exactText = ''
  f.owners.present = async (_recipient, input, retainPrepared) => {
    presentations++
    exactText = input.text
    locator.deliveryId = input.deliveryId
    await retainPrepared(locator)
    const names = (await fs.readdir(f.directory)).filter(name => name.startsWith('communication.') && name.endsWith('.json'))
    assert.equal(names.length, 1)
    const saved = JSON.parse(await fs.readFile(path.join(f.directory, names[0]!), 'utf8'))
    assert.deepEqual(saved.deliveries[0].native_prepared, locator,
      'native append must not precede durable custody of its canonical reconciliation location')
    assert.equal(saved.deliveries[0].presentation, exactText)
    throw new Error('append accepted, response lost')
  }
  await f.instance.reportOwnerEvent({ owner: 'organization', operation_id: 'held-correction', target,
    body: 'The actual current commitment changed while this participant was held.' })
  f.owners.reconcile = async (recipient, deliveryId, prepared) => {
    assert.equal(recipient.nativeThreadId, 'before-thread')
    assert.equal(deliveryId, locator.deliveryId)
    assert.deepEqual(prepared, { text: exactText, locator })
    return { state: 'accepted', nativeInputId: locator.nativeItemId, deliveryId }
  }
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.onParticipantInputOpportunity(beforeOpportunity)
  await restarted.onParticipantInputOpportunity(beforeOpportunity)
  assert.equal(presentations, 1, 'recovery reads the exact original instead of appending the correction twice')
})

test('pause and changed responsibility do not block original input recovery or admit fresh presentation', async t => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain', reason: 'original_native_reply_missing' })
  const result = await f.instance.execute({ operation: 'send', operation_id: 'old-holder-original', target,
    body: 'Preserve the actual original input outcome.', attention: 'next_input' }, caller)
  const message = result.communication as { message_id: string }
  f.setCurrent({ participantId: 'successor', executionId: 'successor-execution', nativeThreadId: 'successor-thread', acceptsInput: false })
  await f.instance.onResponsibilityChanged(target.id)
  await f.instance.execute({ operation: 'attention_note', message_id: message.message_id,
    text: 'No further scientific attention is requested; original execution custody still needs settlement.', carry_forward: false }, caller)
  let reconciled = 0
  f.owners.reconcile = async (original, deliveryId) => {
    reconciled++
    assert.equal(original.executionId, 'before-execution', 'reconcile the actual former execution, not its successor')
    assert.equal(deliveryId, f.calls[0]!.deliveryId)
    return { state: 'accepted', nativeInputId: 'original-input', deliveryId }
  }
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.reconcileExecutionDeliveries('before-execution')
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  assert.equal(reconciled, 1)
  assert.equal(f.calls.length, 1, 'original reconciliation under pause cannot present new input to either execution')
  const recovered = (await restarted.execute({ operation: 'read', message_id: message.message_id }, caller)).communication as {
    deliveries: Array<{ outcome: ParticipantInputOutcome }>
  }
  assert.equal(recovered.deliveries[0]!.outcome.state, 'accepted')
})

test('restricted input remains pending and follows current continuing responsibility', async (t) => {
  const f = await fixture(t)
  f.setCurrent({ participantId: 'role1-before', executionId: 'before-execution', nativeThreadId: 'before-thread', acceptsInput: false })
  await f.instance.execute({ operation: 'send', operation_id: 'during-pause', target, body: 'A consequential result arrived.' }, caller)
  assert.equal(f.calls.length, 0)
  f.setCurrent({ participantId: 'role1-after', executionId: 'after-execution', nativeThreadId: 'after-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 1)
  assert.equal(f.calls[0].recipient.participantId, 'role1-after')
  assert.equal(JSON.parse(f.calls[0].text).author.participantId, 'author')
})

test('timely unfinished matter carries across succession; attributed handling is not certification', async (t) => {
  const f = await fixture(t)
  const result = await f.instance.execute({ operation: 'send', operation_id: 'timely', target,
    body: 'This correction may affect the current reliance.', attention: 'next_input' }, caller)
  f.setCurrent({ participantId: 'role1-after', executionId: 'after-execution', nativeThreadId: 'after-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 2)
  const message = result.communication as { message_id: string }
  const handling = await f.instance.execute({ operation: 'attention_note', message_id: message.message_id,
    text: 'The relevant consumer has been examined; the argument remains conditional.', carry_forward: false }, caller)
  assert.match(String(handling.meaning), /no scientific record, assignment or execution changed/)
  f.setCurrent({ participantId: 'role1-third', executionId: 'third-execution', nativeThreadId: 'third-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 2)
})

test('ordinary accepted correspondence stays retained without perpetual successor input flooding', async (t) => {
  const f = await fixture(t)
  const result = await f.instance.execute({ operation: 'send', operation_id: 'ordinary', target, body: 'Here is the requested calculation.' }, caller)
  f.setCurrent({ participantId: 'role1-after', executionId: 'after-execution', nativeThreadId: 'after-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 1)
  assert.ok((await f.instance.execute({ operation: 'list', target }, caller)).communications)
  const message = result.communication as { message_id: string }
  await f.instance.execute({ operation: 'attention_note', message_id: message.message_id, text: 'Please retain this unresolved question in succession.', carry_forward: true }, caller)
  await f.instance.onParticipantInputOpportunity(afterOpportunity)
  assert.equal(f.calls.length, 2)
})

test('exact participant addressing is not redirected, and fresh authorization still governs replay', async (t) => {
  const f = await fixture(t)
  const request = { operation: 'send', operation_id: 'author-specific', target: { kind: 'participant', id: 'original-author' }, body: 'What did this exact inference mean?' }
  await f.instance.execute(request, caller)
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 1)
  assert.equal(f.calls[0].recipient.participantId, 'original-author')
  f.deny()
  await assert.rejects(f.instance.execute(request, caller), /not_authorized/)
})

test('known not-submitted delivery can proceed at a later supported input opportunity', async (t) => {
  const f = await fixture(t)
  f.setOutcome({ state: 'unavailable', reason: 'native_input_not_submitted' })
  await f.instance.execute({ operation: 'send', operation_id: 'busy-input', target, body: 'Await a supported input boundary.' }, caller)
  f.setOutcome({ state: 'accepted' })
  await f.instance.onParticipantInputOpportunity(beforeOpportunity)
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[0].deliveryId, f.calls[1].deliveryId)
})

test('timely predecessor acceptance does not lose delivery to a temporarily restricted successor after restart', async (t) => {
  const f = await fixture(t)
  await f.instance.execute({ operation: 'send', operation_id: 'carry-through-recovery', target,
    body: 'The current consumer must examine this unresolved correction.', attention: 'next_input' }, caller)
  f.setCurrent({ participantId: 'successor', executionId: 'successor-execution', nativeThreadId: 'successor-thread', acceptsInput: false })
  await f.instance.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 1)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  f.setCurrent({ participantId: 'successor', executionId: 'successor-execution', nativeThreadId: 'successor-thread', acceptsInput: true })
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[1].recipient.participantId, 'successor')
})

test('filing a report never steers a turn or creates a pending delivery during replay or succession', async t => {
  const f = await fixture(t)
  const resolves = t.mock.method(f.owners, 'resolve')
  const request = { operation: 'send', operation_id: 'record', target, attention: 'report',
    references: [{ source: 'S', revision: 1 }], body: 'The original question and provisional argument remain available.' }
  const result = await f.instance.execute(request, caller)
  const report = result.communication as ParticipantCommunication
  assert.equal((result.delivery_receipt as Record<string, unknown>).state, 'recorded_report')
  assert.equal(report.awaiting_current_recipient, undefined)
  assert.equal(report.attention, 'report')
  assert.deepEqual(report.deliveries, [])
  assert.deepEqual(report.attention_notes, [])
  await f.instance.onParticipantInputOpportunity(beforeOpportunity)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'after-thread', acceptsInput: true })
  await restarted.onResponsibilityChanged(target.id)
  await restarted.onParticipantInputOpportunity(afterOpportunity)
  const retried = await restarted.execute({ ...request, attention: undefined, requested_attention: 'report' }, caller)
  assert.equal(retried.replay, true)
  assert.deepEqual(retried.communication, report)
  assert.deepEqual((await restarted.execute({ operation: 'read', message_id: report.message_id }, caller)).communication, report)
  await assert.rejects(restarted.execute({ ...request, attention: 'normal' }, caller), /operation_conflict/)
  await assert.rejects(restarted.execute({ ...request, requested_attention: 'next_input' }, caller), /must agree/)
  assert.equal(resolves.mock.callCount(), 0)
  assert.equal(f.calls.length, 0)
  // A later correction or escalation can use exactly the same wording.
  // Retain the original alongside the new notice, including across reboots.
  const attention = { ...request, operation_id: 'escalate', attention: 'next_input' }
  const escalation = (await restarted.execute(attention, caller)).communication as ParticipantCommunication
  assert.notEqual(escalation.message_id, report.message_id)
  assert.equal(f.calls.length, 1)
  assert.equal(JSON.parse(f.calls[0].text).requested_attention, 'next_input')
  const cold = new ParticipantCommunications(f.directory, f.owners)
  await cold.onResponsibilityChanged(target.id)
  assert.equal(f.calls.length, 1)
  const ordinary = await cold.execute({ operation: 'send', operation_id: 'legacy', target, body: 'report',
    references: [{ report: true, attention: 'report' }] }, caller)
  assert.equal((ordinary.communication as ParticipantCommunication).attention, 'normal')
  assert.equal(f.calls.length, 2)
  const listed = await cold.execute({ operation: 'list', target }, caller)
  assert.equal((listed.communications as unknown[]).length, 3)
  const reports = await cold.execute({ operation: 'list', target, view: 'reports' }, caller)
  assert.deepEqual((reports.communications as { message_id: string }[]).map(x => x.message_id), [report.message_id])
})

// Exact historical schema and digests, independent of the current reader.
const worker = { participantId: 'p.1', executionId: 'exec.1', nativeThreadId: 'worker-thread' }
const workerAddress = { kind: 'participant' as const, id: worker.participantId }
const originalReport: ParticipantCommunication = {
  schema_version: 1, message_id: '7f715ce38662044a996fa57d937aacb435cb3a480aa6c21e90d1c0daa62aba1e',
  operation_id: '24d84e1489422ce8c1d74ec9cff5cef97c8f3ecf898b0d437f136cf898574aad',
  body_digest: '0e1ff2a624644fcc73cc5729f7cc03ea23d568a3761e3ef2f258d274e5e09062',
  author: { owner: 'research_handback', operation_id: '24d84e1489422ce8c1d74ec9cff5cef97c8f3ecf898b0d437f136cf898574aad' },
  body: 'Private argument returned for a new choice.', target: workerAddress, attention: 'report',
  references: [{ kind: 'research_handback', assignment_id: 'a.1' },
    { kind: 'continuation_wait', participant_id: 'p.1', assignment_id: 'a.1', execution_id: 'exec.1',
      turn_id: 'turn.1', operation_id: 'wait.1', requested_at: '2026-12-30T10:00:01.000Z', time_basis: 'request_mtime' }],
  created_at: '2026-12-30T10:01:00.000Z', deliveries: [], attention_notes: [],
}

async function historicalReceipt(directory: string) {
  const file = path.join(directory, 'communication.' + originalReport.message_id + '.json')
  await fs.writeFile(file, JSON.stringify(originalReport) + '\n', { mode: 0o600, flag: 'wx' })
  return file
}

test('historical handbacks remain readable across restart without a filing or delivery path', async t => {
  const f = await fixture(t)
  const resolves = t.mock.method(f.owners, 'resolve')
  const filename = await historicalReceipt(f.directory)
  const bytes = await fs.readFile(filename)
  const { message_id, references, body, operation_id } = originalReport
  for (const mail of [f.instance, new ParticipantCommunications(f.directory, f.owners)]) {
    assert.equal(mail.handbacks(worker.participantId, 'a.1'), undefined)
    await mail.onParticipantInputOpportunity({ ...worker, responsibilityId: null })
    assert.deepEqual(mail.handbacks(worker.participantId, 'a.1'), [{ message_id, requested_at: '2026-12-30T10:00:01.000Z',
      time_basis: 'request_mtime', recorded_at: originalReport.created_at }])
    assert.deepEqual(mail.handbacks(worker.participantId, 'other'), [])
    assert.deepEqual(mail.handbacks('other', 'a.1'), [])
    assert.deepEqual((await mail.execute({ operation: 'read', message_id }, caller)).communication, originalReport)
    const page = await mail.execute({ operation: 'list', target: workerAddress, view: 'reports', reference: references[0] }, caller)
    assert.deepEqual((page.communications as ParticipantCommunication[]).map(row => row.message_id), [message_id])
    const event = { owner: 'research_handback', operation_id, target: workerAddress, body, references }
    await assert.rejects(mail.reportOwnerEvent(event, 'report'), /owner_reserved/)
    await assert.rejects(mail.reportOwnerEvent({ ...event, operation_id: 'another' }), /owner_reserved/)
    assert.deepEqual(await fs.readFile(filename), bytes)
    assert.deepEqual(await fs.readdir(f.directory), [path.basename(filename)])
  }
  assert.equal(resolves.mock.callCount(), 0)
  assert.equal(f.calls.length, 0)
})

test('only an authorized root can record passive handback handling and later input does not change it', async t => {
  const f = await fixture(t)
  const mail = f.instance
  await historicalReceipt(f.directory)
  const { message_id } = originalReport
  const note = { operation: 'attention_note', message_id, text: 'Keep the result until the independent check returns.', carry_forward: false }
  const reference = originalReport.references[0]
  const mimic = { operation: 'send', target: workerAddress, operation_id: 'wait.1', body: originalReport.body,
    references: [reference], attention: 'report' }
  await mail.execute(mimic, worker)
  assert.deepEqual(mail.handbacks(worker.participantId, 'a.1')?.map(row => row.message_id), [message_id])
  await assert.rejects(mail.reportOwnerEvent({ ...mimic, owner: 'research_handback' }, 'report'), /owner_reserved/)
  const current = () => mail.handbacks(worker.participantId, 'a.1')?.[0]
  await assert.rejects(mail.execute(note, caller), /requires_supervising_root/)
  await assert.rejects(mail.execute(note, caller, undefined, true), /requires_supervising_root/)
  await assert.rejects(mail.execute(note, worker, undefined, false), /requires_supervising_root/)
  await assert.rejects(mail.execute({ ...note, carry_forward: true }, caller, undefined, false), /without_delivery/)
  await assert.rejects(mail.execute({ ...note, root_author: true }, caller, undefined, true), /request_invalid/)
  await assert.rejects(mail.execute({ ...note, author: caller }, worker, undefined, false), /request_invalid/)
  assert.equal(current()?.handling, undefined)
  const saved = (await mail.execute(note, caller, undefined, false)).communication as ParticipantCommunication
  assert.deepEqual(current()?.handling, { participant_id: caller.participantId, text: note.text,
    recorded_at: saved.attention_notes[0].recorded_at, carry_forward: false })
  assert.deepEqual(saved.deliveries, [])
  assert.equal(f.calls.length, 0)
  const before = current()
  await mail.execute({ ...mimic, operation_id: 'new-decision', attention: 'next_input', body: 'Apply the new condition.' }, caller)
  assert.equal(f.calls.length, 1)
  assert.equal(current(), before)
  const cold = new ParticipantCommunications(f.directory, f.owners)
  await cold.onParticipantInputOpportunity({ ...worker, responsibilityId: null })
  assert.deepEqual(cold.handbacks(worker.participantId, 'a.1'), [before])
  assert.equal(f.calls.length, 1)
  f.deny()
  await assert.rejects(cold.execute(note, caller, undefined, false), /caller_not_authorized/)
  await assert.rejects(cold.execute({ operation: 'read', message_id }, caller), /caller_not_authorized/)
  assert.deepEqual(cold.handbacks(worker.participantId, 'a.1'), [before])
})

test('cold handback inspection refuses a changed recipient or missing root provenance', async t => {
  const f = await fixture(t)
  const file = await historicalReceipt(f.directory)
  const { message_id } = originalReport
  await f.instance.execute({ operation: 'attention_note', message_id, text: 'Needs a further check.', carry_forward: false },
    caller, undefined, false)
  const original = JSON.parse(await fs.readFile(file, 'utf8')) as ParticipantCommunication
  for (const edit of ['recipient', 'unknown root']) {
    const record = structuredClone(original)
    if (edit === 'recipient') {
      record.target.id = 'other'
      const { author, target, body, attention, references } = record
      record.body_digest = participantDigest({ author, target, body, attention, references })
    } else delete record.attention_notes[0].root_author
    await fs.writeFile(file, JSON.stringify(record))
    const cold = new ParticipantCommunications(f.directory, f.owners)
    await assert.rejects(cold.onParticipantInputOpportunity({ ...worker, responsibilityId: null }), /custody_invalid/)
    assert.equal(cold.handbacks(worker.participantId, 'a.1'), undefined)
  }
})

test('automatic placement is inspectable without waking the holder or swallowing a later executive decision', async t => {
  const f = await fixture(t)
  const resolves = t.mock.method(f.owners, 'resolve')
  const receiver = { participantId: 'worker', executionId: 'exact-author-execution', nativeThreadId: 'exact-author-thread' }
  const address = { kind: 'participant' as const, id: receiver.participantId }
  const reference = { owner: 'mission_organization', operation_id: 'balance1', kind: 'assignment',
    id: 'a', revision: 3, payload_digest: 'd'.repeat(64) }
  const change = { kind: 'organization_owner_change', operation: 'balance_supervision', original_operation_id: 'balance1',
    root_assignment: reference, previous_responsibility_id: 'old', responsibility_id: 'new',
    holder_changed: false, assignment_id: 'a' }
  const event = { owner: 'mission_organization', operation_id: 'balance1:participant:worker',
    target: address, references: [reference], body: JSON.stringify(change) }
  for (const invalid of [
    { ...event, target }, { ...event, owner: 'other' }, { ...event, operation_id: 'balance1:participant:other' },
    { ...event, references: [{ ...reference, revision: 4 }] }, { ...event, body: 'not a placement notice' },
    { ...event, body: JSON.stringify({ ...change, operation: 'transfer_supervision' }) },
    { ...event, body: JSON.stringify({ ...change, holder_changed: true }) },
  ]) await assert.rejects(f.instance.reportOwnerEvent(invalid, 'report'), /custody_invalid/)
  const [first, duplicate] = await Promise.all([f.instance.reportOwnerEvent(event, 'report'), f.instance.reportOwnerEvent(event, 'report')])
  assert.deepEqual(duplicate, first)
  assert.deepEqual(first.author, { owner: event.owner, operation_id: event.operation_id })
  const cold = new ParticipantCommunications(f.directory, f.owners)
  const opportunity = { ...receiver, responsibilityId: null }
  await cold.onParticipantInputOpportunity(opportunity)
  const page = await cold.execute({ operation: 'list', target: address, view: 'reports', reference }, receiver)
  assert.deepEqual((page.communications as { message_id: string }[]).map(item => item.message_id), [first.message_id])
  assert.deepEqual((await cold.execute({ operation: 'read', message_id: first.message_id }, receiver)).communication, first)
  await assert.rejects(cold.reportOwnerEvent(event), /operation_conflict/)
  assert.equal(resolves.mock.callCount(), 0)
  assert.equal(f.calls.length, 0)
  await cold.execute({ operation: 'send', operation_id: 'direction', target: address, attention: 'next_input',
    body: 'Proceed with the revised argument.', references: [reference] }, caller)
  assert.deepEqual(await cold.reportOwnerEvent(event, 'report'), first)
  await cold.onParticipantInputOpportunity(opportunity)
  assert.equal(f.calls.length, 1)
  assert.equal(JSON.parse(f.calls[0].text).body, 'Proceed with the revised argument.')
  f.deny()
  await assert.rejects(cold.execute({ operation: 'read', message_id: first.message_id }, caller), /caller_not_authorized/)
})

test('a personal report retains the exact sender and target and requires current inspection or disposition authority', async t => {
  const f = await fixture(t)
  const address = { kind: 'participant', id: 'team.member' }
  const receiver = { participantId: address.id, executionId: 'my-execution', nativeThreadId: 'my-thread' }
  let retired = false
  f.owners.authorize = async (actor, _, effect) => {
    if (effect !== 'communicate' && actor.participantId !== receiver.participantId) throw new Error('no_personal_access')
    if (retired) return { personal_recipient: { reason: 'recipient_retired' } }
  }
  const input = { operation: 'send', operation_id: 'draft', target: address, attention: 'report', body: 'Pilot only' }
  const sent = await f.instance.execute(input, caller)
  const message_id = (sent.communication as ParticipantCommunication).message_id
  const read = { operation: 'read', message_id, receipt_only: true }
  const list = { operation: 'list', target: address, view: 'reports' }
  const request = { operation: 'attention_note', message_id, text: 'Other researchers will need this input.', carry_forward: true }
  const next = new ParticipantCommunications(f.directory, f.owners)
  assert.deepEqual((await next.execute(read, caller)).delivery_receipt, sent.delivery_receipt)
  await assert.rejects(next.execute(read, { ...caller, nativeThreadId: 'other-thread' }), /communication_unavailable/)
  await assert.rejects(next.execute(list, caller), /no_personal_access/)
  await assert.rejects(next.execute(request, caller), /no_personal_access/)
  assert.equal(f.calls.length, 0)
  await next.execute(request, receiver)
  assert.equal(f.calls.length, 1)
  assert.equal(JSON.parse(f.calls[0].text).prior_attention[0].author.participantId, receiver.participantId)
  assert.equal(((await next.execute(read, caller)).delivery_receipt as Record<string, unknown>).state, 'accepted')
  assert.equal(((await next.execute(list, receiver)).communications as unknown[]).length, 1)
  retired = true
  const ended = await next.execute({ ...input, operation_id: 'retired' }, caller)
  assert.equal((ended.delivery_receipt as Record<string, unknown>).recipient_state, 'recipient_retired')
  assert.equal((ended.delivery_receipt as Record<string, unknown>).state, 'recorded_report')
  assert.equal(f.calls.length, 1)
})

test('recent mail keeps distinct voices, scopes exact references and pages across cold and late arrivals', async t => {
  const f = await fixture(t)
  const exact = { candidate_id: 'source', revision: 3, digest: 'd' }
  const archive = { ...exact, revision: 2 }
  const dispute = { ...exact, digest: 'e' }
  const later = { ...caller, nativeThreadId: 'sibling' }
  const unrelated = { kind: 'participant', id: target.id }
  const body = 'x'.repeat(383) + '🛈 conditional'
  const input = { operation: 'send', operation_id: 'a', attention: 'report', body, target, references: [exact, exact] }
  const first = (await f.instance.execute(input, caller)).communication as ParticipantCommunication
  const same = await f.instance.execute(input, caller)
  assert.equal(same.replay, true)
  const second = (await f.instance.execute(input, later)).communication as ParticipantCommunication
  assert.notEqual(first.message_id, second.message_id)
  const old = await f.instance.execute({ ...input, operation_id: 'old', references: [archive] }, caller)
  await f.instance.execute({ ...input, operation_id: 'dispute', references: [dispute] }, caller)
  await f.instance.execute({ ...input, operation_id: 'different', target: unrelated }, caller)
  await f.instance.execute({ ...input, operation_id: 'immediate', attention: 'normal' }, caller)
  const fired = new ParticipantCommunications(f.directory, f.owners, () => '2080-01-01T01:02:03.000Z')
  const selection = { operation: 'list', view: 'reports', target, reference: { revision: 3, digest: 'd', candidate_id: 'source' } }
  const seen = await fired.execute(selection, caller)
  type Summary = { message_id: string; body_excerpt: string; body_complete: boolean; author: ParticipantCaller }
  const summaries = seen.communications as Summary[]
  const ids = summaries.map(m => m.message_id)
  assert.deepEqual(new Set(ids), new Set([first.message_id, second.message_id]))
  assert.equal(summaries.length, 2)
  assert.deepEqual(seen.reference_groups, [{ reference: exact, message_ids: ids }])
  assert.deepEqual(new Set(summaries.map(m => m.author.nativeThreadId)), new Set([caller.nativeThreadId, later.nativeThreadId]))
  for (const summary of summaries) {
    assert.equal(summary.body_complete, false)
    assert.equal(summary.body_excerpt, 'x'.repeat(383))
    const read = await fired.execute({ operation: 'read', message_id: summary.message_id }, caller)
    assert.equal((read.communication as ParticipantCommunication).body, body)
  }
  const original = await fired.execute({ ...selection, reference: archive }, caller)
  assert.deepEqual((original.communications as Summary[]).map(m => m.message_id), [(old.communication as ParticipantCommunication).message_id])
  const recent = await fired.execute({ ...selection, view: 'recent' }, caller)
  assert.equal((recent.communications as Summary[]).length, 3)
  const page = await fired.execute({ ...selection, limit: 1 }, caller)
  assert.equal((page.communications as Summary[])[0].message_id, ids[0])
  assert.equal(page.has_more, true)
  const tail = { ...selection, after: page.next_cursor }
  await assert.rejects(fired.execute({ ...tail, view: 'recent' }, caller), /cursor_invalid/)
  await assert.rejects(fired.execute({ ...tail, target: unrelated }, caller), /cursor_invalid/)
  await assert.rejects(fired.execute({ ...tail, reference: dispute }, caller), /cursor_invalid/)
  await assert.rejects(fired.execute({ operation: 'list', target, reference: exact }, caller), /request_invalid/)
  const current = await fired.execute({ ...input, operation_id: 'newer' }, caller)
  const reopened = new ParticipantCommunications(f.directory, f.owners)
  const continued = await reopened.execute(tail, caller)
  assert.deepEqual((continued.communications as Summary[]).map(m => m.message_id), [ids[1]])
  assert.equal(continued.has_more, false)
  assert.equal(continued.next_cursor, null)
  const open = fs.open.bind(fs)
  const opened: string[] = []
  t.mock.method(fs, 'open', async (...args: Parameters<typeof fs.open>) => {
    if (path.dirname(String(args[0])) === f.directory) opened.push(path.basename(String(args[0])))
    return open(...args)
  })
  const newest = await reopened.execute({ ...selection, limit: 1 }, caller)
  const newestId = (current.communication as ParticipantCommunication).message_id
  assert.equal((newest.communications as Summary[])[0].message_id, newestId)
  assert.deepEqual(opened, ['communication.' + newestId + '.json'])
  const absent = await reopened.execute({ ...selection, reference: { ...exact, revision: 4 } }, caller)
  assert.deepEqual(absent.communications, [])
  assert.equal(opened.length, 1)
  f.deny()
  await assert.rejects(reopened.execute(tail, caller), /caller_not_authorized/)
  assert.equal(opened.length, 1)
})

test('communication usage names the actual expressive handling operation', () => {
  const usage = participantCommunicationUsage()
  assert.deepEqual(Object.keys(usage.operations as object).sort(),
    ['attention_note', 'list', 'pack_files', 'read', 'send', 'unpack_files'])
})

test('exact owner event re-entry attempts only known not-submitted input and preserves original identity', async (t) => {
  const f = await fixture(t)
  const event = { owner: 'organization', operation_id: 'original-commitment-change', target, body: 'The governing assignment revision changed.' }
  f.setOutcome({ state: 'unavailable', reason: 'no_supported_input_yet' })
  const first = await f.instance.reportOwnerEvent(event)
  f.setOutcome({ state: 'accepted' })
  const accepted = await f.instance.reportOwnerEvent(event)
  assert.equal(accepted.message_id, first.message_id)
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[0].deliveryId, f.calls[1].deliveryId)
  await f.instance.reportOwnerEvent(event)
  assert.equal(f.calls.length, 2)
})

test('an organization notice retries its exact native rendering after a handling note', async t => {
  const f = await fixture(t)
  const event = { owner: 'mission_organization', operation_id: 'original-assignment-change',
    target: { kind: 'participant' as const, id: 'worker' }, body: 'A frozen organization notice.' }
  f.setOutcome({ state: 'unavailable', reason: 'not_submitted' })
  const first = await f.instance.reportOwnerEvent(event)
  f.setOutcome({ state: 'accepted' })
  const note = await f.instance.execute({ operation: 'attention_note', message_id: first.message_id,
    text: 'The original event should still reach this worker.', carry_forward: true }, caller)
  assert.equal((note.communication as ParticipantCommunication).attention_notes.length, 1)
  assert.match(f.calls[0]!.deliveryId, /^org-notice:[a-f0-9]{64}:[a-f0-9]{40}$/)
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[1]!.deliveryId, f.calls[0]!.deliveryId)
  assert.equal(f.calls[1]!.text, f.calls[0]!.text)
})

function preparationRecovery(): ParticipantRecoveryReference {
  return { operationId: 'stopped-preparation-recovery', requestDigest: participantDigest({ original: 'negative prepare response' }),
    evidence: { handle: 'retained-negative-prepare', operationId: 'retained-preparation-evidence',
      payloadSha256: participantDigest({ exactOriginal: 'native preparation rejected before admission' }), totalBytes: 192 } }
}

function preparationRequest(message: ParticipantCommunication, attemptIndex = 0) {
  const attempt = message.deliveries[attemptIndex]!
  return { messageId: message.message_id, deliveryId: attempt.delivery_id, attemptIndex,
    expectedAttemptSha256: participantDigest(attempt), executionId: attempt.target.executionId,
    nativeThreadId: attempt.target.nativeThreadId,
    presentationSha256: createHash('sha256').update(attempt.presentation!).digest('hex'), recovery: preparationRecovery() }
}

test('stopped preparation reads only the exact existing attempt without writes, initialization or delivery', async t => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain', reason: 'original_preparation_reply_unavailable' })
  const message = (await f.instance.execute({ operation: 'send', operation_id: 'read-only-original', target,
    body: 'Keep the original preparation and exact rendering.' }, caller)).communication as ParticipantCommunication
  const original = message.deliveries[0]!
  f.setCurrent({ participantId: 'other-participant', executionId: 'other-execution', nativeThreadId: 'other-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  const second = ((await f.instance.execute({ operation: 'read', message_id: message.message_id }, caller))
    .communication as ParticipantCommunication).deliveries[1]!
  const filename = path.join(f.directory, `communication.${message.message_id}.json`)
  const before = await fs.readFile(filename, 'utf8')
  const beforeStat = await fs.stat(filename, { bigint: true })
  const reader = new ParticipantCommunications(f.directory, f.owners)
  const queued = reader as unknown as { serial(work: () => Promise<unknown>): Promise<unknown> }
  t.mock.method(queued, 'serial', async () => { assert.fail('stopped inspection must not initialize or enter the delivery queue') })
  for (const name of ['authorize', 'resolve', 'present', 'reconcile'] as const) {
    t.mock.method(f.owners, name, async () => { assert.fail('stopped inspection must not call participant or native delivery owners') })
  }
  t.mock.method(fs, 'mkdir', async () => { assert.fail('stopped inspection must not create custody directories') })
  t.mock.method(fs, 'rename', async () => { assert.fail('stopped inspection must not publish custody') })
  const open = fs.open.bind(fs)
  t.mock.method(fs, 'open', async (...args: Parameters<typeof fs.open>) => {
    assert.equal(typeof args[1], 'number')
    assert.equal((args[1] as number) & (constants.O_WRONLY | constants.O_RDWR | constants.O_CREAT | constants.O_TRUNC | constants.O_APPEND), 0)
    return open(...args)
  })
  const read = await reader.readStoppedPreparation(message.message_id, original.delivery_id, 0)
  assert.deepEqual(read, original)
  read.target.executionId = 'caller-mutated'
  read.outcome.reason = 'caller-mutated'
  assert.deepEqual(await reader.readStoppedPreparation(message.message_id, original.delivery_id, 0), original)
  const listing = await reader.readStoppedExecutionPreparations(original.target.executionId)
  const exactListing = [{ messageId: message.message_id, deliveryId: original.delivery_id, attemptIndex: 0, attempt: original }]
  assert.deepEqual(listing, exactListing, 'other executions in the same message are excluded')
  listing[0]!.attempt.target.executionId = 'caller-mutated-listing'
  assert.deepEqual(await reader.readStoppedExecutionPreparations(original.target.executionId), exactListing)
  assert.deepEqual(await reader.readStoppedExecutionPreparations(second.target.executionId),
    [{ messageId: message.message_id, deliveryId: second.delivery_id, attemptIndex: 1, attempt: second }])
  assert.deepEqual(await reader.readStoppedExecutionPreparations('absent-execution'), [])
  await assert.rejects(reader.readStoppedPreparation(message.message_id, 'wrong-delivery', 0), /attempt_changed/)
  await assert.rejects(reader.readStoppedPreparation(message.message_id, original.delivery_id, 1), /attempt_changed/)
  const missingDirectory = path.join(f.directory, 'missing-custody')
  await assert.rejects(new ParticipantCommunications(missingDirectory, f.owners)
    .readStoppedPreparation(message.message_id, original.delivery_id, 0), { code: 'ENOENT' })
  await assert.rejects(new ParticipantCommunications(missingDirectory, f.owners)
    .readStoppedExecutionPreparations(original.target.executionId), { code: 'ENOENT' })
  await assert.rejects(fs.lstat(missingDirectory), { code: 'ENOENT' })
  assert.equal(await fs.readFile(filename, 'utf8'), before)
  assert.equal((await fs.stat(filename, { bigint: true })).mtimeNs, beforeStat.mtimeNs)
  assert.equal(f.calls.length, 2)
  assert.equal(f.reconciles(), 0)
})

test('stopped negative preparation preserves its uncertain original and only a later ordinary opportunity retries', async t => {
  const f = await fixture(t)
  const present = f.owners.present
  f.owners.present = async (...args) => {
    await present(...args)
    throw new Error('managed input requires held, settled tool and inference admission')
  }
  const original = (await f.instance.execute({ operation: 'send', operation_id: 'cold-original', target,
    body: 'The bound remains conditional on λ > 0.', attention: 'next_input' }, caller)).communication as ParticipantCommunication
  const originalAttempt = structuredClone(original.deliveries[0]!)
  assert.deepEqual(originalAttempt.outcome, { state: 'uncertain', reason: 'presentation_reply_unavailable' })
  assert.equal(originalAttempt.native_prepared, undefined, 'rejected PREPARE did not create a locator')
  const request = preparationRequest(original)
  const exact = structuredClone(request)
  f.setCurrent({ ...originalAttempt.target, acceptsInput: false })
  await f.instance.onResponsibilityChanged(target.id)
  const beforeRecovery = (await f.instance.execute({ operation: 'read', message_id: original.message_id }, caller))
    .communication as ParticipantCommunication
  assert.equal(beforeRecovery.awaiting_current_recipient, true)
  await f.instance.reconcileStoppedPreparation(request)
  request.recovery.evidence.handle = 'caller-modified-after-publication'
  assert.equal(f.calls.length, 1, 'cold recovery never presents the message again')
  assert.equal(f.reconciles(), 0, 'cold recovery uses supplied retained proof, not a new native exchange')
  const recovered = (await f.instance.execute({ operation: 'read', message_id: original.message_id }, caller)).communication as ParticipantCommunication
  const { reconciliation, ...retainedOriginal } = recovered.deliveries[0]!
  assert.deepEqual(retainedOriginal, originalAttempt)
  assert.deepEqual(reconciliation, { state: 'unavailable', reason: 'native_prepare_not_admitted', recovery: exact.recovery })
  assert.equal(recovered.deliveries.length, 1)
  assert.equal(recovered.awaiting_current_recipient, true, 'physical recovery does not discharge the pending notice')
  assert.deepEqual(recovered.attention_notes, beforeRecovery.attention_notes)
  assert.equal(recovered.attention, beforeRecovery.attention)
  assert.equal(recovered.deliveries[0]!.outcome.state, 'uncertain', 'the original response cannot be rewritten as a successful native rejection reply')
  assert.equal(participantEffectiveInputOutcome(recovered.deliveries[0]!).state, 'unavailable')
  const filename = path.join(f.directory, `communication.${original.message_id}.json`)
  const published = await fs.readFile(filename, 'utf8')
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.reconcileStoppedPreparation(exact)
  assert.equal(await fs.readFile(filename, 'utf8'), published, 'exact restart replay does not republish the retained attempt')
  await restarted.reconcileExecutionDeliveries(originalAttempt.target.executionId)
  await restarted.onParticipantInputOpportunity({ ...originalAttempt.target, responsibilityId: target.id })
  assert.equal(f.calls.length, 1, 'a restricted participant remains restricted after recovery')
  assert.equal(f.reconciles(), 0, 'the settled original is never sent back to native reconciliation')
  f.setCurrent(originalAttempt.target)
  f.owners.present = present
  f.setOutcome({ state: 'accepted', nativeInputId: 'newly-admitted-input' })
  await restarted.onParticipantInputOpportunity({ ...originalAttempt.target, responsibilityId: target.id })
  await restarted.onParticipantInputOpportunity({ ...originalAttempt.target, responsibilityId: target.id })
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[1]!.deliveryId, originalAttempt.delivery_id, 'ordinary retry retains the message and recipient identity')
  const final = (await restarted.execute({ operation: 'read', message_id: original.message_id }, caller)).communication as ParticipantCommunication
  assert.equal(final.deliveries.length, 2)
  assert.deepEqual(final.deliveries[0], recovered.deliveries[0], 'the original attempt and its separate recovery survive the new accepted attempt')
  assert.equal(final.deliveries[1]!.outcome.state, 'accepted')
  await restarted.reconcileStoppedPreparation(exact)
  assert.equal(f.calls.length, 2)
})

test('stopped preparation recovery binds exact attempt, presentation and recipient and rejects replacement provenance', async t => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain', reason: 'original_reply_missing' })
  const original = (await f.instance.execute({ operation: 'send', operation_id: 'exact-cold-proof', target,
    body: 'Preserve the exact hypotheses.' }, caller)).communication as ParticipantCommunication
  const exact = preparationRequest(original)
  const filename = path.join(f.directory, `communication.${original.message_id}.json`)
  const before = await fs.readFile(filename, 'utf8')
  for (const changed of [
    { ...exact, expectedAttemptSha256: 'a'.repeat(64) },
    { ...exact, presentationSha256: 'b'.repeat(64) },
    { ...exact, executionId: 'another-execution' },
    { ...exact, nativeThreadId: 'another-thread' },
    { ...exact, deliveryId: 'another-delivery' },
    { ...exact, attemptIndex: 1 },
    { ...exact, attemptIndex: -1 },
    { ...exact, recovery: { ...exact.recovery, requestDigest: 'malformed' } },
    { ...exact, recovery: { ...exact.recovery, evidence: { ...exact.recovery.evidence, payloadSha256: 'malformed' } } },
    { ...exact, recovery: { ...exact.recovery, evidence: { ...exact.recovery.evidence, totalBytes: 0 } } },
    { ...exact, recovery: { ...exact.recovery, evidence: { ...exact.recovery.evidence, operationId: exact.recovery.operationId } } },
  ]) {
    await assert.rejects(f.instance.reconcileStoppedPreparation(changed))
    assert.equal(await fs.readFile(filename, 'utf8'), before)
  }
  await f.instance.reconcileStoppedPreparation(exact)
  const published = await fs.readFile(filename, 'utf8')
  await assert.rejects(f.instance.reconcileStoppedPreparation({ ...exact,
    recovery: { ...exact.recovery, operationId: 'different-recovery' } }), /recovery_conflict/)
  assert.equal(await fs.readFile(filename, 'utf8'), published)
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 0)
})

test('interrupted stopped preparation publication recovers the same original without native delivery', async t => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain', reason: 'presentation_reply_unavailable' })
  const original = (await f.instance.execute({ operation: 'send', operation_id: 'cold-publication-interruption', target,
    body: 'Keep this pending scientific notice through physical recovery.', attention: 'next_input' }, caller))
    .communication as ParticipantCommunication
  f.setCurrent({ ...original.deliveries[0]!.target, acceptsInput: false })
  await f.instance.onResponsibilityChanged(target.id)
  const exact = preparationRequest(original)
  const filename = path.join(f.directory, `communication.${original.message_id}.json`)
  const before = await fs.readFile(filename, 'utf8')
  const rename = fs.rename.bind(fs)
  const publication = t.mock.method(fs, 'rename', async (...args: Parameters<typeof fs.rename>) => {
    if (args[1] === filename) throw new Error('Fixture stopped-reconciliation publication interrupted.')
    return rename(...args)
  })
  await assert.rejects(f.instance.reconcileStoppedPreparation(exact), /publication interrupted/)
  publication.mock.restore()
  assert.equal(await fs.readFile(filename, 'utf8'), before, 'an unpublished reconciliation does not alter the original attempt')
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.reconcileStoppedPreparation(exact)
  const recoveredBytes = await fs.readFile(filename, 'utf8')
  const recovered = JSON.parse(recoveredBytes) as ParticipantCommunication
  const { reconciliation, ...retainedOriginal } = recovered.deliveries[0]!
  assert.deepEqual(retainedOriginal, original.deliveries[0])
  assert.deepEqual(reconciliation, { state: 'unavailable', reason: 'native_prepare_not_admitted', recovery: exact.recovery })
  assert.equal(recovered.awaiting_current_recipient, true)
  await new ParticipantCommunications(f.directory, f.owners).reconcileStoppedPreparation(exact)
  assert.equal(await fs.readFile(filename, 'utf8'), recoveredBytes, 'a lost successful return is recovered without replacing its receipt')
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 0)
})

test('unknown original reconciliation preserves exact uncertainty and a restricted successor notice', async t => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain', reason: 'presentation_reply_unavailable' })
  const original = (await f.instance.execute({ operation: 'send', operation_id: 'unresolved-original-under-pause', target,
    body: 'No absence-based inference about the original input.', attention: 'next_input' }, caller))
    .communication as ParticipantCommunication
  f.setCurrent({ participantId: 'successor', executionId: 'successor-execution', nativeThreadId: 'successor-thread', acceptsInput: false })
  await f.instance.onResponsibilityChanged(target.id)
  const filename = path.join(f.directory, `communication.${original.message_id}.json`)
  const before = await fs.readFile(filename, 'utf8')
  f.setReconcile({ state: 'uncertain', reason: 'canonical_original_unavailable' })
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.reconcileExecutionDeliveries('before-execution')
  assert.equal(await fs.readFile(filename, 'utf8'), before, 'a failed evidence read cannot replace the original retained uncertainty')
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  const retained = JSON.parse(await fs.readFile(filename, 'utf8')) as ParticipantCommunication
  assert.deepEqual(retained.deliveries, original.deliveries)
  assert.equal(retained.awaiting_current_recipient, true)
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 1)
})

test('stopped negative preparation cannot erase an accepted or canonically prepared native input', async t => {
  for (const kind of ['accepted', 'prepared'] as const) {
    const f = await fixture(t)
    if (kind === 'prepared') {
      f.owners.present = async (_recipient, input, retainPrepared) => {
        await retainPrepared({ version: 1, threadId: 'before-thread', executionId: 'before-execution',
          custodyId: 'actual-session', deliveryId: input.deliveryId, nativeItemId: 'original-native-input',
          sourceName: 'canonical-history', byteOffset: 412, nextOrdinal: 7 })
        throw new Error('Native preparation succeeded before response loss.')
      }
    }
    const original = (await f.instance.execute({ operation: 'send', operation_id: `protected-${kind}`, target,
      body: 'Do not reinterpret admitted input as a rejected preparation.' }, caller)).communication as ParticipantCommunication
    const exact = preparationRequest(original)
    const filename = path.join(f.directory, `communication.${original.message_id}.json`)
    const before = await fs.readFile(filename, 'utf8')
    await assert.rejects(f.instance.reconcileStoppedPreparation(exact), /recovery_attempt_changed/)
    assert.equal(await fs.readFile(filename, 'utf8'), before)
    assert.equal(f.reconciles(), 0)
  }
})

for (const recoveryPath of ['execution reconciliation', 'owner event re-entry'] as const) {
  test(`known unavailable input survives a lost post-call save through ${recoveryPath} before any retry`, async t => {
    const f = await fixture(t)
    f.setOutcome({ state: 'unavailable', reason: 'native_prepare_not_admitted' })
    const present = f.owners.present
    let failPublication = false
    f.owners.present = async (...args) => {
      const outcome = await present(...args)
      failPublication = true
      return outcome
    }
    const rename = fs.rename.bind(fs)
    const publication = t.mock.method(fs, 'rename', async (...args: Parameters<typeof fs.rename>) => {
      if (failPublication && String(args[1]).includes('communication.')) {
        failPublication = false
        throw new Error('Fixture post-call outcome publication failed.')
      }
      return rename(...args)
    })
    const event = { owner: 'organization', operation_id: 'lost-unavailable-publication', target,
      body: 'Preserve the exact pending direction.' }
    await assert.rejects(f.instance.reportOwnerEvent(event), /post-call outcome publication failed/)
    publication.mock.restore()
    f.owners.present = present
    const messageId = participantDigest({ owner: event.owner, operation_id: event.operation_id })
    const filename = path.join(f.directory, `communication.${messageId}.json`)
    const durable = JSON.parse(await fs.readFile(filename, 'utf8')) as ParticipantCommunication
    assert.equal(durable.deliveries[0]!.outcome.state, 'uncertain', 'the native return was lost before it became durable')
    assert.equal(f.calls.length, 1)
    f.setReconcile({ state: 'unavailable', reason: 'native_prepare_not_admitted' })
    const restarted = new ParticipantCommunications(f.directory, f.owners)
    if (recoveryPath === 'execution reconciliation') await restarted.reconcileExecutionDeliveries('before-execution')
    else await restarted.reportOwnerEvent(event)
    const recovered = JSON.parse(await fs.readFile(filename, 'utf8')) as ParticipantCommunication
    assert.equal(recovered.deliveries.length, 1)
    assert.deepEqual(recovered.deliveries[0], { ...durable.deliveries[0], outcome: { state: 'unavailable', reason: 'native_prepare_not_admitted' } })
    assert.equal(f.calls.length, 1, 'settling the original response is not a second native presentation')
    assert.equal(f.reconciles(), 1)
    f.setOutcome({ state: 'accepted', nativeInputId: 'later-input' })
    const resumed = new ParticipantCommunications(f.directory, f.owners)
    await resumed.onParticipantInputOpportunity(beforeOpportunity)
    await resumed.onParticipantInputOpportunity(beforeOpportunity)
    assert.equal(f.calls.length, 2)
    assert.equal(f.reconciles(), 1, 'the durable known-unavailable outcome does not need another original read')
    const final = JSON.parse(await fs.readFile(filename, 'utf8')) as ParticipantCommunication
    assert.deepEqual(final.deliveries[0], recovered.deliveries[0])
    assert.equal(final.deliveries[1]!.outcome.state, 'accepted')
  })
}

test('Role1 succession presents the original message and the exact sender’s later formal objection once', async t => {
  const f = await fixture(t)
  const sender = { participant_id: caller.participantId, execution_id: caller.executionId, native_thread_id: caller.nativeThreadId }
  const actorScope = { mission_id: 'mission', sender, role: 'admission_reviewer', assignment_id: 'assignment.fixed-height',
    assignment_revision: 2, addressed_holder_id: beforeOpportunity.participantId,
    case_ref: { evidence_id: 'case.fixed-height', revision: 1, payload_sha256: '1'.repeat(64) },
    candidate_ref: { mission_id: 'mission', candidate_id: 'height', revision: 3, digest_sha256: '2'.repeat(64) },
    project_commit: 90 }
  const formalResult = { kind: 'review', disposition: 'material_objection', record_handle: 'evidence:review.fixed-height@1',
    assignment_id: actorScope.assignment_id, assignment_revision: 2, case_handle: 'evidence:case.fixed-height@1',
    candidate_handle: 'candidate:height@3', objections: ['The bound fails for the fourth term.'], project_commit: 92,
    addressed_holder_id: beforeOpportunity.participantId, subsequent_records: [] }
  const sentAt = '2026-11-20T19:52:49.780Z'
  const original = 'Please check my access. The fourth term may invalidate the bound.'
  let ownerReads = 0
  f.owners.authorize = async (_caller, destination, effect, withScope) => {
    if (effect === 'communicate') assert.equal(withScope, destination.id === target.id)
    return { formal_correspondence: actorScope }
  }
  f.owners.formalOutcomes = { role1ResponsibilityId: target.id, read: async query => {
    assert.deepEqual(query, { sender, sent_at: sentAt, scope: actorScope })
    ownerReads++
    return formalResult
  } }
  const send = { operation: 'send', operation_id: 'original-access', target, body: original, attention: 'next_input' }
  const initial = new ParticipantCommunications(f.directory, f.owners, () => sentAt)
  const result = await initial.execute(send, caller)
  const message = result.communication as ParticipantCommunication
  assert.equal(Object.hasOwn(message, 'formal_correspondence'), false)
  const custody = JSON.parse(await fs.readFile(path.join(f.directory, `communication.${message.message_id}.json`), 'utf8'))
  assert.deepEqual(custody.formal_correspondence, actorScope)
  assert.equal(JSON.parse(f.calls[0]!.text).subsequent_formal_outcome, undefined)
  assert.equal(ownerReads, 0)
  // A new execution of the same Role1 has no successor-specific annotation.
  f.setCurrent({ ...beforeOpportunity, executionId: 'reopened', nativeThreadId: 'reopened-thread', acceptsInput: true })
  await initial.onResponsibilityChanged(target.id)
  assert.equal(ownerReads, 0)
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true })
  f.setOutcome({ state: 'unavailable', reason: 'native_input_temporarily_unavailable' })
  const handoff = new ParticipantCommunications(f.directory, f.owners)
  await handoff.onResponsibilityChanged(target.id)
  const handoffText = f.calls.at(-1)!.text
  const delivered = JSON.parse(handoffText)
  assert.equal(delivered.body, original)
  assert.deepEqual(delivered.prior_attention, [])
  assert.deepEqual(delivered.references, [])
  assert.deepEqual(delivered.subsequent_formal_outcome, { ...formalResult, meaning: delivered.subsequent_formal_outcome.meaning })
  assert.equal(ownerReads, 1)
  // A changed later result cannot silently rewrite the same native delivery ID.
  f.owners.formalOutcomes.read = async () => assert.fail('retry must reuse the durable original presentation')
  f.setOutcome({ state: 'accepted' })
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.onParticipantInputOpportunity(successorOpportunity)
  assert.equal(f.calls.at(-1)!.text, handoffText)
  assert.equal(f.calls.at(-1)!.deliveryId, f.calls.at(-2)!.deliveryId)
  const read = (await restarted.execute({ operation: 'read', message_id: message.message_id }, caller)).communication as ParticipantCommunication
  assert.equal(read.body_digest, message.body_digest)
  assert.deepEqual(read.attention_notes, [])
})

test('a legacy formal message remains fully visible when the sender’s historical scope is unknown or the owner is unavailable', async t => {
  for (const historical of ['exact', 'ambiguous', 'unavailable'] as const) {
    const f = await fixture(t)
    const sentAt = '2026-11-20T19:52:49.780Z'
    const original = 'Please check my personal grant so I can read the exact case.'
    // The old Host stored no formal scope and the sender offered no structured references.
    const originalHost = new ParticipantCommunications(f.directory, f.owners, () => sentAt)
    await originalHost.execute({ operation: 'send', operation_id: 'legacy-message', target, body: original, attention: 'next_input' }, caller)
    let lookups = 0
    f.owners.formalOutcomes = { role1ResponsibilityId: target.id, read: async query => {
      lookups++
      assert.deepEqual(query, { sender: { participant_id: caller.participantId, execution_id: caller.executionId,
        native_thread_id: caller.nativeThreadId }, sent_at: sentAt })
      if (historical === 'unavailable') throw new Error('historical scope unavailable')
      if (historical === 'ambiguous') return null
      return { kind: 'decision', disposition: 'reject', record_handle: 'evidence:decision.fixed-height@1',
        case_handle: 'evidence:case.fixed-height@1', candidate_handle: 'candidate:height@3',
        objections: ['A different curve occurs in the second argument.'], project_commit: 93,
        addressed_holder_id: beforeOpportunity.participantId, subsequent_records: [] }
    } }
    const successor = new ParticipantCommunications(f.directory, f.owners)
    f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true })
    await successor.onResponsibilityChanged(target.id)
    assert.equal(lookups, 1)
    assert.equal(f.calls.length, 2)
    const delivered = JSON.parse(f.calls[1]!.text)
    assert.equal(delivered.body, original)
    assert.deepEqual(delivered.references, [])
    assert.equal(delivered.subsequent_formal_outcome?.record_handle,
      historical === 'exact' ? 'evidence:decision.fixed-height@1' : undefined)
  }
})

test('a pending A1 reviewer message at first delivery to the new Role1 carries Candidate-scoped triage and its defects', async t => {
  const f = await fixture(t)
  const owner = beforeOpportunity.participantId
  f.setCurrent({ ...beforeOpportunity, nativeThreadId: 'before-thread', acceptsInput: false })
  const frozen = { mission_id: 'mission', candidate_id: 'candidate.complete-bsd', revision: 7, digest_sha256: 'f'.repeat(64) }
  f.owners.authorize = async () => ({ formal_correspondence: { mission_id: 'mission',
    role: 'candidate_a1_reviewer', addressed_holder_id: owner, assignment_id: 'assignment.a1', assignment_revision: 1,
    case_ref: null, candidate_ref: frozen, project_commit: 72 } })
  f.owners.formalOutcomes = { role1ResponsibilityId: target.id, read: async query => {
    assert.deepEqual(query.scope?.candidate_ref, frozen)
    return { kind: 'triage', disposition: 'invalidated', record_handle: 'evidence:triage.target@1', case_handle: null,
      candidate_handle: 'candidate:candidate.complete-bsd@7', objections: ['The sign assumption fails at zero.'],
      assignment_id: 'assignment.a1', assignment_revision: 1, project_commit: 74, addressed_holder_id: owner,
      subsequent_records: [] }
  } }
  await f.instance.execute({ operation: 'send', operation_id: 'before-access', target,
    body: 'Please check my access. The sign at zero needs independent attention.', attention: 'next_input' }, caller)
  assert.equal(f.calls.length, 0)
  f.setCurrent({ ...successorOpportunity, nativeThreadId: 'successor-thread', acceptsInput: true })
  await new ParticipantCommunications(f.directory, f.owners).onParticipantInputOpportunity(successorOpportunity)
  const handoff = JSON.parse(f.calls[0]!.text)
  assert.equal(handoff.subsequent_formal_outcome.kind, 'triage')
  assert.equal(handoff.subsequent_formal_outcome.case_handle, null)
  assert.deepEqual(handoff.subsequent_formal_outcome.objections, ['The sign assumption fails at zero.'])
  assert.equal(handoff.subsequent_formal_outcome.candidate_handle, 'candidate:candidate.complete-bsd@7')
  assert.deepEqual(handoff.prior_attention, [])
})

test('list uses per-target index after cold rebuild without reading unrelated records, preserves pagination, sees new writes, and excludes held_author', async t => {
  const f = await fixture(t)
  const targetA = { kind: 'responsibility' as const, id: 'responsibility.target-a' }
  const targetB = { kind: 'participant' as const, id: 'participant-unrelated-b' }
  const targetC = { kind: 'responsibility' as const, id: 'responsibility.target-c' }
  const personTarget = { kind: 'participant' as const, id: 'participant-mixed-person' }
  const expectedA: string[] = []
  const expectedPerson: string[] = []
  const unrelatedIds = new Set<string>()

  for (let i = 0; i < 7; i++) {
    const res = await f.instance.execute({ operation: 'send', operation_id: `a-${i}`, target: targetA, body: `Target A message ${i}` }, caller)
    expectedA.push((res.communication as ParticipantCommunication).message_id)
  }
  for (let i = 0; i < 20; i++) {
    const res = await f.instance.execute({ operation: 'send', operation_id: `b-${i}`, target: targetB, body: `Unrelated B message ${i}` }, caller)
    unrelatedIds.add((res.communication as ParticipantCommunication).message_id)
  }
  for (let i = 0; i < 3; i++) {
    const res = await f.instance.execute({ operation: 'send', operation_id: `c-${i}`, target: targetC, body: `Unrelated C message ${i}` }, caller)
    unrelatedIds.add((res.communication as ParticipantCommunication).message_id)
  }
  for (let i = 0; i < 2; i++) {
    const res = await f.instance.execute({ operation: 'send', operation_id: `person-${i}`, target: personTarget, body: `Direct message ${i}` }, caller)
    expectedPerson.push((res.communication as ParticipantCommunication).message_id)
  }
  for (let i = 0; i < 2; i++) {
    await f.instance.queueStoppedScientificCall({
      recipient: { participantId: personTarget.id, executionId: 'exec-mixed', nativeThreadId: `helper-${i}` },
      operationId: `held-stop-${i}`,
      body: 'Private stopped scientific call',
      references: [{ tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: `held-stop-${i}` } } }],
    })
  }
  expectedA.sort()
  expectedPerson.sort()

  const open = fs.open.bind(fs)
  const mkdir = fs.mkdir.bind(fs)
  const openedIds: string[] = []
  let mkdirCalls = 0
  t.mock.method(fs, 'open', async (...args: Parameters<typeof fs.open>) => {
    const match = /^communication\.([a-f0-9]{64})\.json$/.exec(path.basename(String(args[0])))
    if (path.dirname(String(args[0])) === f.directory && match) openedIds.push(match[1]!)
    return open(...args)
  })
  t.mock.method(fs, 'mkdir', async (...args: Parameters<typeof fs.mkdir>) => {
    if (String(args[0]) === f.directory) mkdirCalls++
    return mkdir(...args)
  })

  // Cold start: rebuilds index once from disk (34 records) with minimal directory preparation, then loads only page 1 (limit + 1 = 4).
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  const page1 = await restarted.execute({ operation: 'list', target: targetA, limit: 3 }, caller)
  const p1Items = page1.communications as ParticipantCommunication[]
  assert.deepEqual(p1Items.map(m => m.message_id), expectedA.slice(0, 3))
  assert.equal(page1.has_more, true)
  assert.equal(page1.next_cursor, expectedA[2])
  assert.equal(openedIds.length, 34 + 4, 'cold init reads each record once plus the 4-record page probe')
  assert.ok(mkdirCalls <= 4, `expected batched directory preparation, got ${mkdirCalls} mkdir calls`)

  // Warm paginated reads: ONLY matching target records are opened (zero unrelated files).
  openedIds.length = 0
  mkdirCalls = 0
  const page2 = await restarted.execute({ operation: 'list', target: targetA, after: page1.next_cursor, limit: 3 }, caller)
  const p2Items = page2.communications as ParticipantCommunication[]
  assert.deepEqual(p2Items.map(m => m.message_id), expectedA.slice(3, 6))
  assert.equal(page2.has_more, true)
  assert.equal(page2.next_cursor, expectedA[5])
  assert.equal(openedIds.length, 4)
  assert.equal(openedIds.some(id => unrelatedIds.has(id)), false)
  assert.equal(mkdirCalls, 1)

  openedIds.length = 0
  const page3 = await restarted.execute({ operation: 'list', target: targetA, after: page2.next_cursor, limit: 3 }, caller)
  const p3Items = page3.communications as ParticipantCommunication[]
  assert.deepEqual(p3Items.map(m => m.message_id), expectedA.slice(6))
  assert.equal(page3.has_more, false)
  assert.equal(page3.next_cursor, null)
  assert.equal(openedIds.length, 1)
  assert.equal(openedIds.some(id => unrelatedIds.has(id)), false)

  // Absent target opens zero communication files on a warm index.
  openedIds.length = 0
  const empty = await restarted.execute({ operation: 'list', target: { kind: 'responsibility', id: 'responsibility.absent' } }, caller)
  assert.deepEqual(empty.communications, [])
  assert.equal(empty.has_more, false)
  assert.equal(empty.next_cursor, null)
  assert.equal(openedIds.length, 0)

  // held_author records targeting the same participant are excluded and not read on list.
  openedIds.length = 0
  const personList = await restarted.execute({ operation: 'list', target: personTarget }, caller)
  assert.deepEqual((personList.communications as ParticipantCommunication[]).map(m => m.message_id), expectedPerson)
  assert.equal(openedIds.length, 2)

  // Newly saved message is immediately visible in sorted order without scanning unrelated targets.
  const sentNew = await restarted.execute({ operation: 'send', operation_id: 'a-new', target: targetA, body: 'Fresh Target A message' }, caller)
  expectedA.push((sentNew.communication as ParticipantCommunication).message_id)
  expectedA.sort()
  openedIds.length = 0
  const afterSend = await restarted.execute({ operation: 'list', target: targetA, limit: 20 }, caller)
  assert.deepEqual((afterSend.communications as ParticipantCommunication[]).map(m => m.message_id), expectedA)
  assert.equal(afterSend.has_more, false)
  assert.equal(afterSend.next_cursor, null)
  assert.equal(openedIds.length, expectedA.length)
  assert.equal(openedIds.some(id => unrelatedIds.has(id)), false)
})

test('a reviewer with no held notices can start during a send but an earlier registration still fences release', async t => {
  const f = await fixture(t)
  let release!: () => void
  const blocked = new Promise<void>(resolve => { release = resolve })
  let entered!: () => void
  const sending = new Promise<void>(resolve => { entered = resolve })
  const owner = new ParticipantCommunications(f.directory, { ...f.owners,
    authorize: async () => { entered(); await blocked } })
  const send = owner.execute({ operation: 'send', operation_id: 'load', target, body: 'One' }, caller)
  await sending
  let started = false
  const empty = owner.deliverStoppedScientificCalls(caller).then(() => { started = true })
  await new Promise<void>(resolve => setImmediate(resolve))
  const fast = started
  const notice = owner.queueStoppedScientificCall({ recipient: caller, operationId: 'before-release', body: 'Review.',
    references: [{ tool: 'rh_mission_page', arguments: { handle: 'author-only', offset: 0 } }] })
  let passed = false
  const delivery = owner.deliverStoppedScientificCalls(caller).then(() => { passed = true })
  await new Promise<void>(resolve => setImmediate(resolve))
  const premature = passed
  release()
  await Promise.all([send, empty, notice, delivery])
  assert.equal(fast, true)
  assert.equal(premature, false)
  assert.equal(f.calls.filter(x => x.requireHeld && x.recipient.executionId === caller.executionId).length, 1)
  assert.equal(await owner.hasPendingStoppedScientificCalls(caller), false)
})

test('a pause crossing input opportunities leaves queued correspondence for a fresh lookup on return', async t => {
  const f = await fixture(t)
  let paused = false
  let resolutions = 0
  const owner = new ParticipantCommunications(f.directory, { ...f.owners, ordinaryInputPaused: () => paused,
    resolve: async destination => { resolutions++; return f.owners.resolve(destination) } })
  f.setCurrent({ participantId: beforeOpportunity.participantId, executionId: beforeOpportunity.executionId, nativeThreadId: 'before-thread', acceptsInput: false })
  const n = 64
  for (let i = 0; i < n; i++) {
    await owner.execute({ operation: 'send', target, operation_id: 'message-' + i, body: 'Pending' }, caller)
  }
  const first = owner.onParticipantInputOpportunity(beforeOpportunity)
  paused = true
  await Promise.all([first, ...Array.from({ length: 15 }, () => owner.onParticipantInputOpportunity(beforeOpportunity))])
  assert.equal(resolutions, n)
  assert.equal(f.calls.length, 0)
  f.setCurrent({ participantId: beforeOpportunity.participantId, executionId: beforeOpportunity.executionId, nativeThreadId: 'before-thread', acceptsInput: true })
  paused = false
  await owner.onParticipantInputOpportunity(beforeOpportunity)
  await owner.onParticipantInputOpportunity(beforeOpportunity)
  assert.equal(resolutions, n * 2)
  assert.equal(new Set(f.calls.map(c => c.deliveryId)).size, n)
})

test('a stalled send cannot delay new proof attention, operational input or an original held author', { timeout: 10_000 }, async t => {
  const f = await fixture(t)
  const reviewer = { participantId: 'reviewer', executionId: 'review-work', nativeThreadId: 'review-thread' }
  const ref = { tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: 'original' } } }
  await f.instance.queueStoppedScientificCall({
    recipient: reviewer, operationId: 'old/reviewer', body: 'Read the original operation.', references: [ref],
  })
  let enter!: () => void, release!: () => void
  const entered = new Promise<void>(resolve => { enter = resolve })
  const gate = new Promise<void>(resolve => { release = resolve })
  const original = f.owners.present
  f.owners.present = async (...args) => {
    if (JSON.parse(args[1].text).body === 'busy') { enter(); await gate }
    return original(...args)
  }
  const send = f.instance.execute({ operation: 'send', operation_id: 'blocked', target, body: 'busy' }, caller)
  await entered
  try {
    const proof = [{ operationId: 'new', body: 'This claim needs review.', references: [] }]
    await Promise.all([
      f.instance.reconcileProofAttention('mission', proof),
      f.instance.reconcileProofAttention('mission', []),
      f.instance.sendRole1Request('mission', 'request', 'Check the operational status.', []),
      ...Array.from({ length: 5 }, () => f.instance.deliverStoppedScientificCalls(reviewer)),
    ])
    assert.equal(f.calls.filter(x => x.recipient.nativeThreadId === reviewer.nativeThreadId).length, 1)
    assert.equal(new Set(f.calls.map(x => x.deliveryId)).size, 3)
    assert.equal(f.calls.length, 3)
  } finally { release() }
  await send
  f.setCurrent({ ...afterOpportunity, nativeThreadId: 'new-thread', acceptsInput: true })
  await f.instance.onResponsibilityChanged(target.id)
  // The withdrawn case must not follow the new holder.
  assert.equal(f.calls.length, 4)
})
