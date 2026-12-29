import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { ParticipantCommunications, type ParticipantCommunicationOwners } from './participant-communications.js'
import { deliverSupervision } from './participant-supervision.js'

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
