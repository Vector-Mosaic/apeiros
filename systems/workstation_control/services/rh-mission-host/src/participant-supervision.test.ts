import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { ParticipantCommunications, type ParticipantCommunication, type ParticipantCommunicationOwners } from './participant-communications.js'
import { deliverSupervision } from './participant-supervision.js'
import type { JsonObject } from './mission-bridge.js'

const move = 'supervision.move'
function family() {
  const member = (id: string, assignment: string, active = true) => ({ record_kind: 'participant', record_id: id,
    document: { assignment_id: assignment, responsibility_id: 'new', status: active ? 'active' : 'retired' } })
  const assignment = (id: string, holder: string, active = true) => ({ record_kind: 'assignment',
    record_id: id, revision: 6, payload_digest: 'd'.repeat(64),
    document: { current_holder_participant_id: holder, lifecycle: active ? 'active' : 'suspended',
      parent_assignment_id: id === 'a' ? null : 'a', responsibility_id: 'new', role: id === 'a' ? 'researcher' : 'helper',
      ...(id === 'a' ? { supervision: { operation_id: move, source_responsibility_id: 'old',
        destination_responsibility_id: 'new', assignment_revision: 5, obligations: 'Check the boundary',
        shared_work: 'Existing table', reason: 'Connection with the other estimate' } } : {}) } })
  return [assignment('a', 'current'), assignment('b', 'helper'), assignment('c', 'held', false),
    member('current', 'a'), member('retired', 'a', false), member('helper', 'b'), member('held', 'c')]
}

test('committed supervision reaches both owners and active holders once, with held delivery deferred across restart', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-supervision-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  let held = true
  const calls = new Map<string, string>()
  const owners: ParticipantCommunicationOwners = {
    authorize: async () => {},
    resolve: async ({ id }) => ({ participantId: id, executionId: 'exec-' + id,
      nativeThreadId: 'thread-' + id, acceptsInput: id !== 'helper' || !held }),
    present: async (target, input) => {
      assert.equal(calls.has(target.participantId), false)
      calls.set(target.participantId, input.text)
      return { state: 'accepted', nativeTurnId: 'turn-' + target.participantId }
    },
    reconcile: async () => { throw new Error('no uncertain deliveries') },
  }
  const send = () => deliverSupervision(move, family(), new ParticipantCommunications(directory, owners))
  const first = await send()
  assert.deepEqual([...calls.keys()].sort(), ['current', 'new', 'old'])
  assert.deepEqual(first.map(x => x.state), ['accepted', 'accepted', 'accepted', 'pending'])
  for (const [id, input] of calls) {
    const message = JSON.parse(input)
    const body = JSON.parse(message.body)
    assert.equal(body.operation, 'transfer_supervision')
    assert.equal(body.holder_changed, false)
    assert.deepEqual(body.root_assignment, message.references[0])
    assert.equal(body.root_assignment.revision, 6)
    assert.equal(body.root_assignment.payload_digest, 'd'.repeat(64))
    assert.equal(body.obligations, id === 'new' ? 'Check the boundary' : undefined)
    assert.equal(body.shared_work, id === 'new' ? 'Existing table' : undefined)
    const reference = { owner: 'mission_organization', operation_id: move, kind: 'assignment', id: 'a',
      revision: 6, payload_digest: 'd'.repeat(64) }
    assert.equal(message.body, JSON.stringify({ kind: 'organization_owner_change', operation: 'transfer_supervision',
      original_operation_id: move, root_assignment: reference, previous_responsibility_id: 'old',
      responsibility_id: 'new', holder_changed: false,
      meaning: 'Only supervision changed at this revision. Existing work, authorship and independent holds remain. Check current organization authority before acting.',
      ...(id === 'new' ? { obligations: 'Check the boundary', shared_work: 'Existing table', reason: 'Connection with the other estimate' }
        : id === 'current' ? { assignment_id: 'a' } : {}) }))
  }
  held = false
  const resumed = await send()
  assert.deepEqual(resumed.map(x => x.message_id), first.map(x => x.message_id))
  assert.equal(resumed.every(x => x.state === 'accepted'), true)
  assert.equal(calls.size, 4)
  assert.equal(calls.has('helper'), true)
  assert.deepEqual(await send(), resumed)
})

test('wrong supervision receipt or wrong materialized holder produces no notices', async () => {
  const never = { reportOwnerEvent: async (): Promise<never> => { throw new Error('unexpected delivery') } }
  await assert.rejects(deliverSupervision('other', family(), never), /committed assignment/)
  await assert.rejects(deliverSupervision(move, family().filter(m => m.record_id !== 'current'), never), /Missing transferred/)
  await assert.rejects(deliverSupervision(move, family().filter(m => m.record_id !== 'b'), never), /bind the assignment holder/)
})

function group() {
  const route = { source_responsibility_id: 'old', destination_responsibility_id: 'new' }
  function build(id: string, n: number) {
    const item = { assignment_id: id, expected_revision: n, expected_payload_digest: String(n).repeat(64),
      obligations: id + ' boundary ' + 'π'.repeat(750), shared_work: id + ' notes', reason: id + ' rationale' }
    const supervision = { ...route, operation_id: move, source_participant_id: 'ev1', destination_participant_id: 'ev2',
      assignment_revision: n, assignment_payload_digest: item.expected_payload_digest,
      obligations: item.obligations, shared_work: item.shared_work, reason: item.reason }
    const row = (kind: string, key: string, doc: JsonObject) => ({
      record_kind: kind, record_id: key, revision: n + 1, payload_digest: String(n + 1).repeat(64),
      document: { mission_id: 'm', responsibility_id: 'new', record_id: key, record_kind: kind, ...doc } as JsonObject })
    const jobs = [id + '1', id + '2', id]
    const assignments = jobs.map((key, i) => row('assignment', key, {
      current_holder_participant_id: 'p' + key, role: key === id ? 'researcher' : 'helper', formal_scope: null,
      lifecycle: i === 1 ? 'suspended' : 'active', parent_assignment_id: i === 0 ? id : i === 1 ? jobs[0] : null,
      ...(key === id ? { supervision, last_direction_by: 'leader', reason: item.reason } : {}) }))
    const participants = [...jobs, id].map((key, i) => row('participant', (i === 3 ? 'old' : 'p') + key, {
      status: i === 3 ? 'retired' : 'active', assignment_id: key, role: key === id ? 'researcher' : 'helper' }))
    const result = { assignment_id: id, assignment_ids: jobs, participant_ids: participants.map(r => r.record_id),
      previous_responsibility_id: 'old', responsibility_id: 'new', previous_executive_participant_id: 'ev1',
      executive_participant_id: 'ev2', holder_changed: false, delivery: 'not_established', supervision }
    return { assignments, participants, result, item }
  }
  const a = build('z', 2), b = build('a', 5)
  const request = { operation_id: move, operation: 'transfer_supervision', input: { ...route,
    expected_source_revision: 1, expected_source_payload_digest: 'f'.repeat(64),
    expected_destination_revision: 2, expected_destination_payload_digest: 'a'.repeat(64),
    ...a.item, additional_assignments: [b.item] } }
  const result = { ...a.result, additional_transfers: [b.result] }
  return { request, result, a, b, changes: [...a.assignments, ...a.participants, ...b.assignments, ...b.participants] }
}

function balance(grouped: boolean) {
  const s = group()
  for (const family of [s.a, s.b]) family.assignments[2].document.last_direction_by = 'host'
  s.request.operation = 'balance_supervision'
  if (!grouped) {
    Reflect.deleteProperty(s.request.input, 'additional_assignments')
    Reflect.deleteProperty(s.result, 'additional_transfers')
    s.changes = [...s.a.assignments, ...s.a.participants]
  }
  return { ...s, operation: s.request.operation, binding: null }
}

for (const kind of ['Role1 group', 'Host group', 'Host single']) test(
  'one exact notice per supervisor and family-local notices survive a cold retry for ' + kind, async t => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-supervision-group-'))
  t.after(() => fs.rm(dir, { recursive: true, force: true }))
  const messages = new Map<string, string>()
  const automatic = kind !== 'Role1 group'
  let held = true
  const owners: ParticipantCommunicationOwners = {
    authorize: async () => {},
    resolve: async ({ id, kind }) => {
      // Placement never replaces ordinary continuation, even on a cold retry.
      if (automatic) assert.equal(kind, 'responsibility')
      return { participantId: id, executionId: 'e-' + id, nativeThreadId: 't-' + id,
        acceptsInput: id !== (automatic ? 'new' : 'pz1') || !held }
    },
    present: async (target, input) => {
      assert.equal(messages.has(target.participantId), false)
      messages.set(target.participantId, input.text)
      return { state: 'accepted', nativeTurnId: 'turn-' + target.participantId }
    },
    reconcile: async () => { throw new Error('unexpected reconciliation') },
  }
  const grouped = kind !== 'Host single'
  const s = automatic ? balance(grouped) : group()
  const send = () => deliverSupervision(move, structuredClone(s.changes), new ParticipantCommunications(dir, owners), s, 'm')
  const initial = await send()
  assert.equal(initial.filter(d => d.state === 'pending').length, 1)
  held = false
  const resumed = await send()
  assert.deepEqual(initial.map(d => d.message_id), resumed.map(d => d.message_id))
  const expectedIds = grouped ? ['new', 'old', 'pa', 'pa1', 'pz', 'pz1'] : ['new', 'old', 'pz', 'pz1']
  assert.deepEqual([...messages.keys()].sort(), automatic ? ['new', 'old'] : expectedIds)
  assert.deepEqual(resumed.map(d => (d.target as JsonObject).id).sort(), expectedIds)
  const cold = new ParticipantCommunications(dir, owners)
  for (const receipt of resumed) {
    const id = (receipt.target as { id: string }).id
    const actor = { participantId: id, executionId: 'e-' + id, nativeThreadId: 't-' + id }
    const message = (await cold.execute({ operation: 'read', message_id: receipt.message_id }, actor)).communication as ParticipantCommunication
    if (automatic && id.startsWith('p')) {
      assert.equal(receipt.state, 'recorded_report')
      for (const key of ['delivery_id', 'execution_id', 'participant_id', 'native_thread_id']) assert.equal(receipt[key], null)
      assert.equal(message.attention, 'report')
      assert.deepEqual(message.deliveries, [])
      assert.equal(message.awaiting_current_recipient, undefined)
      await cold.onParticipantInputOpportunity({ ...actor, responsibilityId: null })
    } else {
      assert.equal(receipt.state, 'accepted')
      assert.equal(message.attention, 'next_input')
      assert.equal(message.deliveries.length, 1)
      assert.equal(receipt.delivery_id, message.deliveries[0].delivery_id)
      const presented = JSON.parse(messages.get(id)!)
      assert.equal(presented.body, message.body)
      assert.deepEqual(presented.references, message.references)
    }
    const body = JSON.parse(message.body)
    assert.equal(body.operation, kind === 'Role1 group' ? 'transfer_supervision' : 'balance_supervision')
    assert.equal(body.holder_changed, false)
    assert.match(body.meaning, /Existing work, authorship and independent holds remain/)
    assert.doesNotMatch(body.meaning, /wait|park|suspend/i)
    assert.equal(body.responsibility_id, 'new')
    assert.equal(body.previous_responsibility_id, 'old')
    const expected = (grouped ? [s.a, s.b] : [s.a]).filter(f => id === 'new' || id === 'old' || id.startsWith('p' + f.item.assignment_id))
    assert.deepEqual(message.references, expected.map(f => ({ owner: 'mission_organization', operation_id: move,
      kind: 'assignment', id: f.item.assignment_id, revision: f.item.expected_revision + 1,
      payload_digest: f.assignments[2].payload_digest })))
    if (grouped && (id === 'new' || id === 'old')) {
      assert.deepEqual(body.transfers, expected.map(({ item }) => ({ assignment_id: item.assignment_id,
        ...(id === 'new' ? { obligations: item.obligations, shared_work: item.shared_work, reason: item.reason } : {}) })))
    } else {
      assert.deepEqual(body.root_assignment, message.references[0])
      assert.equal(body.assignment_id, id.startsWith('p') ? id.slice(1) : undefined)
      assert.equal(body.obligations, id === 'new' ? s.a.item.obligations : undefined)
      assert.equal(body.transfers, undefined)
    }
    if (id !== 'new') assert.doesNotMatch(message.body, /boundary|rationale|notes/)
  }
  assert.deepEqual(await send(), resumed)
})

test('Host supervision rejects unbound, participant, mismatched or incomplete evidence before sending', async () => {
  let attempts = 0
  const never = { reportOwnerEvent: async (): Promise<never> => { attempts++; throw new Error('unexpected delivery') } }
  const corrupt: Array<(s: ReturnType<typeof balance>) => void> = [
    s => { Reflect.deleteProperty(s, 'binding') },
    s => { Object.assign(s, { binding: { participantId: 'leader', executionId: 'e', nativeThreadId: 't' } }) },
    s => { s.operation = 'transfer_supervision' },
    s => { s.request.operation = s.operation = 'transfer_supervision' },
    s => { s.a.assignments[2].document.last_direction_by = 'leader' },
    s => { s.request.input.expected_revision++ },
    s => { s.a.result.participant_ids.pop() },
    s => { s.request.input.additional_assignments = [] },
    s => { s.result.additional_transfers = [] },
  ]
  for (const grouped of [true, false]) {
    for (const mutate of corrupt) {
      const s = balance(grouped)
      mutate(s)
      await assert.rejects(deliverSupervision(move, s.changes, never, s, 'm'), Error, String(mutate))
    }
    const s = balance(grouped)
    await assert.rejects(deliverSupervision(move, s.changes, never, s, 'foreign'), /committed family/)
  }
  assert.equal(attempts, 0)
})

test('no partial delivery for unproven grouping, membership or dispositions', async () => {
  let attempts = 0
  const never = { reportOwnerEvent: async (): Promise<never> => { attempts++; throw new Error('unexpected delivery') } }
  const corrupt: Array<(s: ReturnType<typeof group>) => void> = [
    s => { s.request.input.additional_assignments.length = 0 },
    s => { s.result.additional_transfers.length = 0 },
    s => { s.b.item.assignment_id = s.a.item.assignment_id },
    s => { s.b.item.obligations += ' changed' },
    s => { s.b.item.expected_revision++ },
    s => { s.b.result.supervision.destination_participant_id = 'someone-else' },
    s => { s.b.result.participant_ids.reverse() },
    s => { s.b.assignments[0].document.parent_assignment_id = 'z' },
    s => { s.b.assignments[0].document.parent_assignment_id = 'a2' },
    s => { s.b.participants[0].document.assignment_id = 'z' },
    s => { s.b.participants[3].document.mission_id = 'foreign' },
    s => { s.b.participants[3].document.status = 'active' },
    s => { s.changes.pop() },
    s => { s.changes.push(s.a.assignments[0]) },
  ]
  for (const mutate of corrupt) {
    const s = group()
    mutate(s)
    await assert.rejects(deliverSupervision(move, s.changes, never, s), Error, String(mutate))
  }
  await assert.rejects(deliverSupervision(move, group().changes, never), /one committed root/)
  assert.equal(attempts, 0)
})
