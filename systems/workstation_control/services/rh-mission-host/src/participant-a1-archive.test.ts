import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { ParticipantA1Archive, a1ArchiveIntent, type A1ArchiveInputs, type A1ScientificSource, type A1VisibleActor } from './participant-a1-archive.js'
import { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'

const actor: A1VisibleActor = { operationId: 'filing', threadId: 'actual-helper', turnId: 'filing-turn', callId: 'filing-call',
  principal: { participantId: 'p', executionId: 'execution', nativeThreadId: 'root' } }
const writer = { participant_id: 'p', execution_id: 'execution', native_thread_id: 'root' }
const ref = { candidate_id: 'C1', revision: 3, payload_sha256: 'a'.repeat(64) }
const scientific: A1ScientificSource = { stage: 'candidate', candidate_ref: ref,
  scientific_ref: { identity: 'C1', revision: 3, payload_sha256: ref.payload_sha256 }, author: writer,
  publisher: writer, submitter: writer, author_operation_id: actor.operationId }
const origin = { state: 'completed' as const, operationId: 'filing', binding: actor.principal, requestDigest: 'a'.repeat(64), request: {} }
const entry = (turnId: string, id: string, data: object) => ({ turnId, item: { id, ...data } })
async function temp(t: test.TestContext) {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-private-a1-'))
  t.after(() => fs.rm(root, { recursive: true, force: true }))
  const folder = path.join(root, createHash('sha256').update('mission\0filing').digest('hex'))
  return { root, folder, json: async (file: string) => JSON.parse(await fs.readFile(path.join(folder, file), 'utf8')) }
}

test('A1 archive retains ordered selected words from the actual member, prior pages, last pre-filing summary and late final, across restart and replay', async t => {
  const { root, folder, json } = await temp(t)
  let closed = false
  const submitted = entry(actor.turnId, actor.callId, { type: 'dynamicToolCall', arguments: { private: 'tool-secret' } })
  const earlier = entry('prior-turn', 'a', { type: 'reasoning', summary: ['Earlier public idea.'], content: ['hidden-internal'] })
  const ordered = () => [
    entry(actor.turnId, 'summary-one', { type: 'reasoning', summary: ['First public paragraph.', 'Second paragraph.'], content: ['hidden-internal'] }),
    entry(actor.turnId, 'comment', { type: 'agentMessage', phase: 'commentary', text: 'This is the visible remark.' }),
    submitted,
    ...(closed ? [entry(actor.turnId, 'late', { type: 'reasoning', summary: ['Later summary.'] }),
      entry(actor.turnId, 'final', { type: 'agentMessage', phase: 'final_answer', text: 'Exact public final.' })] : []),
  ]
  const inputs: A1ArchiveInputs = {
    scientific: async () => [scientific], original: async () => origin,
    turnStatus: async member => { assert.deepEqual(member, actor); return closed ? 'completed' : 'inProgress' },
    items: async (member, opts) => {
      assert.equal(member.threadId, 'actual-helper')
      const data = opts.turnId ? ordered() : opts.cursor ? [submitted, entry('later-turn', 'later', { type: 'agentMessage', text: 'unrelated-future' })] : [earlier]
      return { data, nextCursor: !opts.turnId && !opts.cursor ? 'next' : null, backwardsCursor: null }
    },
  }
  let archive = new ParticipantA1Archive(root, 'mission', inputs)
  await archive.track(actor); await archive.refresh()
  assert.equal((await json('account.json')).status, 'collecting')
  assert.equal((await json('submitting_agent/turn.json')).completeNativeTurn, false)
  closed = true
  archive = new ParticipantA1Archive(root, 'mission', inputs)
  await archive.track(actor); await archive.refresh(); await archive.refresh()
  const account = await json('account.json')
  assert.deepEqual(account.scientific, scientific)
  assert.equal(account.authorLocator, 'same_operation')
  assert.equal(account.status, 'retained')
  const turn = await json('submitting_agent/turn.json')
  assert.equal(turn.lastVisibleSummaryBeforeCall, 'summary-one')
  assert.equal(turn.lastVisibleSummaryInTurn, 'late')
  assert.deepEqual(turn.items.map((v: {itemId: string}) => v.itemId), ['summary-one', 'comment', 'late', 'final'])
  assert.deepEqual(turn.items[0].parts, ['First public paragraph.', 'Second paragraph.'])
  assert.deepEqual(turn.items[3].parts, ['Exact public final.'])
  assert.equal((await json('submitting_agent/earlier-00000000.json')).items[0].itemId, 'a')
  assert.deepEqual((await json('submitting_agent/earlier-00000001.json')).items, [])
  assert.equal((await fs.stat(folder)).mode & 0o777, 0o700)
  assert.equal((await fs.stat(path.join(folder, 'submitting_agent/turn.json'))).mode & 0o777, 0o600)
  const disk = JSON.stringify([turn, account, await json('submitting_agent/earlier-00000000.json')])
  for (const excluded of ['hidden-internal', 'tool-secret', 'unrelated-future']) assert.equal(disk.includes(excluded), false)
})

test('independent triage, Admission review and decision retain exact verdict refs even with no published summary; intermediate admissions are excluded', async t => {
  for (const stage of ['triage', 'review', 'decision'] as const) {
    const { root, json } = await temp(t)
    const source = { ...scientific, stage, scientific_ref: { ...scientific.scientific_ref, identity: 'E-' + stage } }
    const archive = new ParticipantA1Archive(root, 'mission', { scientific: async () => [source], original: async () => origin,
      items: async () => ({ data: [entry(actor.turnId, 'tool', { type: 'dynamicToolCall' })], nextCursor: null, backwardsCursor: null }),
      turnStatus: async () => 'completed' })
    await archive.track(actor); await archive.refresh()
    assert.deepEqual((await json('account.json')).scientific, source)
    assert.equal((await json('submitting_agent/turn.json')).summaryAvailability, 'no_visible_summary_in_retained_turn')
    assert.equal((await json('submitting_agent/turn.json')).lastVisibleSummaryBeforeCall, null)
  }
  assert.equal(a1ArchiveIntent('rh_mission_a1_review', { mode: 'retrieve' }, null), false)
  assert.equal(a1ArchiveIntent('rh_mission_admission', { mode: 'submit' }, { case_ref: { evidence_id: 'evidence:intermediate-admission-case:X' } }), false)
  assert.equal(a1ArchiveIntent('rh_mission_admission', { mode: 'submit' }, { case_ref: { evidence_id: 'evidence:complete-claim-admission-case:X' } }), true)
  assert.equal(a1ArchiveIntent('rh_mission', { operation: 'record_candidate', input: { complete_target_claim: {} } }, null), true)
})

test('an inherited Candidate traces its recorded author operation separately from the exact submitting helper', async t => {
  const { root, json } = await temp(t)
  const author = { participant_id: 'old', execution_id: 'old-exec', native_thread_id: 'old-root' }
  const archive = new ParticipantA1Archive(root, 'mission', { scientific: async () => [{ ...scientific, author, author_operation_id: 'old-op' }],
    original: async (binding, id) => ({ ...origin, binding, operationId: id, ...(id === 'old-op' ? {
      nativeSource: { threadId: 'old-helper', turnId: 'old-turn', callId: 'old-call' } } : {}) }),
    items: async (member) => ({ data: [entry(member.turnId, 'message', { type: 'agentMessage', text: member.threadId })], backwardsCursor: null, nextCursor: null }),
    turnStatus: async () => 'completed' })
  await archive.track(actor); await archive.refresh()
  assert.equal((await json('account.json')).authorLocator, 'retained')
  assert.deepEqual((await json('original_candidate_author/turn.json')).items[0].parts, ['old-helper'])
  assert.deepEqual((await json('submitting_agent/turn.json')).items[0].parts, ['actual-helper'])
})

test('a pre-commit intent waits for the actual scientific receipt and outcomes remain independent of history availability', async t => {
  const { root, json } = await temp(t)
  let committed = false, available = false
  const inputs: A1ArchiveInputs = {
    original: async () => ({ ...origin, state: 'pending' }), scientific: async () => committed ? [scientific] : [],
    turnStatus: async () => { if (!available) throw new Error('secret operational detail'); return 'completed' },
    items: async () => ({ data: [entry(actor.turnId, actor.callId, { type: 'dynamicToolCall' })], nextCursor: null, backwardsCursor: null }),
  }
  const archive = new ParticipantA1Archive(root, 'mission', inputs)
  await archive.track(actor); await archive.refresh()
  assert.equal((await json('account.json')).status, 'awaiting_scientific_receipt')
  committed = true; await archive.refresh()
  assert.equal(JSON.stringify(archive.status()).includes('secret operational detail'), false)
  available = true; await archive.refresh()
  assert.equal((await json('account.json')).status, 'retained')
})

test('native scientific coordinates persist with the original operation without changing its request digest or historical receipts', async t => {
  const { root } = await temp(t)
  const store = new ParticipantOperationCustody(path.join(root, 'ops'), new ParticipantResultCustody(path.join(root, 'results')))
  const source = { threadId: actor.threadId, turnId: actor.turnId, callId: actor.callId }
  await store.begin('old', actor.principal, { same: true })
  await store.begin('new', actor.principal, { same: true }, source)
  assert.equal((await store.read('new', actor.principal)).requestDigest, (await store.read('old', actor.principal)).requestDigest)
  assert.deepEqual((await store.read('new', actor.principal)).nativeSource, source)
  assert.equal((await store.read('old', actor.principal)).nativeSource, undefined)
})

test('a synthesis retains each exact A1 including a later partial commit even when the Host reply was lost', async t => {
  const { root, json } = await temp(t)
  const args = { operation: 'synthesize', input: { consequences: [
    { kind: 'evidence' }, { kind: 'candidate', candidate: { complete_target_claim: {} } }] } }
  assert.equal(a1ArchiveIntent('rh_mission', args, null), true)
  const second = { ...scientific, candidate_ref: { ...ref, candidate_id: 'C2' }, scientific_ref: { ...scientific.scientific_ref, identity: 'C2' } }
  let final = false
  const archive = new ParticipantA1Archive(root, 'mission', {
    original: async () => ({ ...origin, state: 'pending', request: { tool: 'rh_mission', arguments: args } }),
    scientific: async () => final ? [scientific, second] : [scientific],
    turnStatus: async () => final ? 'completed' : 'inProgress',
    items: async () => ({ data: [entry(actor.turnId, actor.callId, { type: 'dynamicToolCall' })], backwardsCursor: null, nextCursor: null }),
  })
  await archive.track(actor); await archive.refresh()
  assert.equal((await json('account.json')).scientificRecords.length, 1)
  final = true; await archive.refresh(); await archive.refresh()
  const result = await json('account.json')
  assert.equal(result.status, 'retained')
  assert.deepEqual(result.scientificRecords.map((r: {source: A1ScientificSource}) => r.source.candidate_ref.candidate_id), ['C1', 'C2'])
})
