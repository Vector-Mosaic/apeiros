import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { ParticipantCommunications, type ParticipantCaller, type ParticipantCommunicationOwners,
  type ParticipantDeliveryTarget, type ParticipantInputOutcome, participantCommunicationUsage } from './participant-communications.js'

const caller: ParticipantCaller = { participantId: 'author', executionId: 'author-execution', nativeThreadId: 'author-thread' }
const target = { kind: 'responsibility' as const, id: 'mission.role1' }

async function fixture(t: { after(fn: () => Promise<void>): void }) {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-participant-messages-'))
  t.after(() => fs.rm(directory, { recursive: true, force: true }))
  let current: ParticipantDeliveryTarget = { participantId: 'role1-before', executionId: 'before-execution', nativeThreadId: 'before-thread', acceptsInput: true }
  let outcome: ParticipantInputOutcome = { state: 'accepted', nativeTurnId: 'turn' }
  let reconciliation: ParticipantInputOutcome = { state: 'uncertain', reason: 'original_input_unavailable' }
  const calls: Array<{ recipient: ParticipantDeliveryTarget; deliveryId: string; text: string }> = []
  let denied = false
  let reconciles = 0
  const owners: ParticipantCommunicationOwners = {
    authorize: async () => { if (denied) throw new Error('caller_not_authorized') },
    resolve: async (destination) => destination.kind === 'participant'
      ? { participantId: destination.id, executionId: 'exact-author-execution', nativeThreadId: 'exact-author-thread', acceptsInput: true }
      : current,
    present: async (recipient, input) => { calls.push({ recipient: { ...recipient }, ...input }); return outcome },
    reconcile: async () => { reconciles++; return reconciliation },
  }
  return { directory, owners, calls, instance: new ParticipantCommunications(directory, owners),
    setCurrent: (value: ParticipantDeliveryTarget) => { current = value }, setOutcome: (value: ParticipantInputOutcome) => { outcome = value },
    setReconcile: (value: ParticipantInputOutcome) => { reconciliation = value }, deny: () => { denied = true }, reconciles: () => reconciles }
}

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

test('unknown native reply is reconciled, never replayed on absence', async (t) => {
  const f = await fixture(t)
  f.setOutcome({ state: 'uncertain', reason: 'reply_lost' })
  await f.instance.execute({ operation: 'send', operation_id: 'uncertain', target, body: 'Inspect the original derivation.' }, caller)
  const restarted = new ParticipantCommunications(f.directory, f.owners)
  await restarted.onParticipantInputOpportunity('before-execution')
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 1)
  f.setReconcile({ state: 'accepted', nativeInputId: f.calls[0].deliveryId })
  await restarted.onParticipantInputOpportunity('before-execution')
  await restarted.onParticipantInputOpportunity('before-execution')
  assert.equal(f.calls.length, 1)
  assert.equal(f.reconciles(), 2)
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
  await restarted.onParticipantInputOpportunity('before-execution')
  await restarted.onParticipantInputOpportunity('before-execution')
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
  await restarted.onParticipantInputOpportunity('successor-execution')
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
  await f.instance.onParticipantInputOpportunity('after-execution')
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
  await f.instance.onParticipantInputOpportunity('before-execution')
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
  await restarted.onParticipantInputOpportunity('successor-execution')
  await restarted.onParticipantInputOpportunity('successor-execution')
  assert.equal(f.calls.length, 2)
  assert.equal(f.calls[1].recipient.participantId, 'successor')
})

test('communication usage names the actual expressive handling operation', () => {
  const usage = participantCommunicationUsage()
  assert.deepEqual(Object.keys(usage.operations as object).sort(), ['attention_note', 'list', 'read', 'send'])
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
