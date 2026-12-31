import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import { planOpeningDelivery } from './opening-delivery.js'
import { PARTICIPANT_RESULT_PAGE_BYTES, ParticipantOperationCustody, ParticipantPageRequestError, ParticipantResultCustody } from './participant-results.js'

const caller: ParticipantBinding = {
  participantId: 'researcher-one', executionId: 'execution-one', nativeThreadId: 'native-thread-one',
}
const successor: ParticipantBinding = {
  participantId: 'researcher-two', executionId: 'execution-two', nativeThreadId: 'native-thread-two',
}

async function fixture(context: test.TestContext): Promise<Readonly<{ directory: string; store: ParticipantResultCustody }>> {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-participant-results-'))
  context.after(async () => { await fs.promises.rm(root, { recursive: true, force: true }) })
  const directory = path.join(root, 'results')
  return { directory, store: new ParticipantResultCustody(directory) }
}

function largeValue(): JsonObject {
  return { exact: `δ→0 ζ(s) ${'a'.repeat(PARTICIPANT_RESULT_PAGE_BYTES - 28)}${'🙂δ'.repeat(1000)}`, conditions: ['Retain α > 0.'] }
}

async function collect(store: ParticipantResultCustody, first: JsonObject, owner = caller): Promise<string> {
  let page = first
  let result = ''
  let offset = 0
  for (;;) {
    assert.equal(page.transport, 'host_private_json_pages')
    assert.equal(page.offset, offset)
    assert.equal(typeof page.content, 'string')
    assert.ok(Buffer.byteLength(page.content as string, 'utf8') <= PARTICIPANT_RESULT_PAGE_BYTES)
    assert.equal(Buffer.byteLength(page.content as string, 'utf8'), (page.next_offset as number) - offset)
    result += page.content as string
    offset = page.next_offset as number
    if (page.complete) break
    page = await store.read({ handle: page.handle, offset }, owner)
  }
  assert.equal(Buffer.byteLength(result), page.total_bytes)
  return result
}

async function onlyPayload(directory: string): Promise<string> {
  const owners = await fs.promises.readdir(directory)
  assert.equal(owners.length, 1)
  const ownerDirectory = path.join(directory, owners[0]!)
  const files = await fs.promises.readdir(ownerDirectory)
  assert.equal(files.length, 1)
  assert.match(files[0]!, /\.json-page$/)
  return path.join(ownerDirectory, files[0]!)
}

test('small results remain inline with the original native success value and no private copy', async (context) => {
  const { directory, store } = await fixture(context)
  const value = { status: 'completed', result: { retained: 'ζ(s)' } }
  assert.equal(await store.begin(value, caller, 'read-small'), value)
  assert.deepEqual(await store.project(value, false, caller, 'reported-failure'), {
    success: false, contentItems: [{ type: 'inputText', text: JSON.stringify(value) }],
  })
  await assert.rejects(fs.promises.lstat(directory), { code: 'ENOENT' })
})

test('inline delivery encodes once, preserves supplemental order and pages by UTF-8 bytes', async t => {
  const { directory, store } = await fixture(t)
  const payload = 'ζ'.repeat(Math.floor((PARTICIPANT_RESULT_PAGE_BYTES - Buffer.byteLength('{"text":""}')) / 2)) + 'a'
  const expected = JSON.stringify({ text: payload })
  assert.equal(Buffer.byteLength(expected), PARTICIPANT_RESULT_PAGE_BYTES)
  const extras = [{ type: 'inputText', text: 'fixture metadata' }, { type: 'inputImage', imageUrl: 'fixture-image' }] as const
  let reads = 0
  const reply = await store.project({ get text() { reads++; return payload } }, true, caller, 'inline-utf8', extras)
  assert.equal(reads, 1)
  assert.deepEqual(reply.contentItems, [{ type: 'inputText', text: expected }, ...extras])
  await assert.rejects(fs.promises.lstat(directory), { code: 'ENOENT' })
  const over = { text: payload + 'b' }
  const paged = await store.project(over, true, caller, 'paged-utf8', extras)
  assert.deepEqual(paged.contentItems.slice(1), extras)
  assert.equal(await collect(store, JSON.parse(paged.contentItems[0]!.text)), JSON.stringify(over))
})

test('large exact JSON survives UTF-8 boundaries, process restart and repeated page access', async (context) => {
  const { directory, store } = await fixture(context)
  const value = largeValue()
  const first = await store.begin(value, caller, 'read-original')
  assert.equal(first.complete, false)
  assert.equal(first.operation_id, 'read-original')
  assert.deepEqual(first.original, {
    participant_id: caller.participantId, execution_id: caller.executionId,
    native_thread_id: caller.nativeThreadId, operation_id: 'read-original', payload_sha256: first.payload_sha256,
  })
  assert.equal(await collect(store, first), JSON.stringify(value))
  const reopened = new ParticipantResultCustody(directory)
  assert.deepEqual(await reopened.read({ handle: first.handle, offset: 0 }, caller), first)
  assert.equal(await collect(reopened, first), JSON.stringify(value))
  const payloadPath = await onlyPayload(directory)
  if (process.platform !== 'win32') {
    assert.equal((await fs.promises.stat(payloadPath)).mode & 0o777, 0o600)
    assert.equal((await fs.promises.stat(path.dirname(payloadPath))).mode & 0o777, 0o700)
  }
})

test('a caller change never grants access to another private handle', async (context) => {
  const { directory, store } = await fixture(context)
  const first = await store.begin(largeValue(), caller, 'private-read')
  for (const other of [
    successor,
    { ...caller, executionId: 'replacement-execution' },
    { ...caller, nativeThreadId: 'other-native-thread' },
    { ...caller, participantId: 'other-participant' },
  ]) {
    await assert.rejects(store.read({ handle: first.handle, offset: 0 }, other))
  }
  // Reopening the Host store does not reinterpret files as the latest caller.
  await assert.rejects(new ParticipantResultCustody(directory).read({ handle: first.handle, offset: 0 }, successor))
  assert.equal(await collect(store, first), JSON.stringify(largeValue()))
})

test('page requests require the closed shape and a real UTF-8 page boundary', async (context) => {
  const { store } = await fixture(context)
  const first = await store.begin(largeValue(), caller, 'bounded-pages')
  for (const request of [
    {}, null, [], { handle: first.handle }, { offset: 0 },
    { handle: first.handle, offset: -1 },
    { handle: first.handle, offset: 1.5 },
    { handle: first.handle, offset: Number.MAX_SAFE_INTEGER + 1 },
    { handle: first.handle, offset: '0' },
    { handle: first.handle, offset: 0, authority: 'successor' },
    { handle: '../outside', offset: 0 },
  ]) await assert.rejects(store.read(request, caller), { code: 'participant_page_request_invalid' })
  for (const offset of [1, Number(first.next_offset) - 1, Number(first.total_bytes) + 1]) {
    await assert.rejects(store.read({ handle: first.handle, offset }, caller), { code: 'participant_page_offset_invalid' })
  }
  const last = await store.read({ handle: first.handle, offset: first.next_offset }, caller)
  assert.equal(last.complete, true)
  const eof = { handle: first.handle, offset: last.next_offset }
  await assert.rejects(store.read(eof, caller), { code: 'participant_page_already_complete' })
  // An outsider cannot use EOF distinctions to probe private result sizes.
  await assert.rejects(store.read(eof, successor), (error: unknown) =>
    error instanceof Error && !(error instanceof ParticipantPageRequestError))
  assert.deepEqual(await store.read({ handle: first.handle, offset: 0 }, caller), first)
  assert.deepEqual(await store.read({ handle: first.handle, offset: first.next_offset }, caller), last)
})

test('same original operation recovers its one file, while changed content is rejected', async (context) => {
  const { directory, store } = await fixture(context)
  const value = largeValue()
  const [first, repeated] = await Promise.all([
    store.begin(value, caller, 'one-original'), store.begin(value, caller, 'one-original'),
  ])
  assert.deepEqual(repeated, first)
  await onlyPayload(directory)
  await assert.rejects(store.begin({ ...value, changed: true }, caller, 'one-original'), /reused/)
  assert.deepEqual(await new ParticipantResultCustody(directory).begin(value, caller, 'one-original'), first)
})

test('selected opening portions register unchanged before use and keep their exact qualification relationships', async (context) => {
  const { directory, store } = await fixture(context)
  const orientation: JsonObject = {
    mission: { handle: 'mission:rh', purpose: 'An independently checkable RH resolution.' },
    current_strategy: { handle: 'strategy:rh@19', integrated_comparison: 'An explicitly provisional direction.' },
    scientific_context: {
      restrictions: ['Only fixed order.'], known_omissions: ['Endpoint remains open.'],
      treatments: Array.from({ length: 80 }, (_, index) => ({
        treatment_id: `piece-${index}`, content: { account: `Exact argument ${index}: ${'δ→0. '.repeat(1700)}` },
      })),
      source_changes: [{ qualification_ref: '#/scientific_context/restrictions/0' }],
    },
  }
  const plan = planOpeningDelivery(orientation, { resumed: false }, '/execution-one')
  assert.ok(plan.portions.length > 1)
  await store.registerOpening(plan.portions, caller, 'opening-native-materialization')
  await store.registerOpening(plan.portions, caller, 'opening-native-materialization')
  const reopened = new ParticipantResultCustody(directory)
  for (const portion of plan.portions) {
    const first = await reopened.read({ handle: portion.handle, offset: 0 }, caller)
    assert.equal(await collect(reopened, first), portion.text)
    assert.equal(first.operation_id, 'opening-native-materialization')
    await assert.rejects(reopened.read({ handle: portion.handle, offset: 0 }, successor))
  }
  const firstPortion = plan.portions[0]!
  await assert.rejects(store.registerOpening([{ ...firstPortion, text: '{"replaced":true}' }], caller,
    'opening-native-materialization'), /reused/)
})

test('authorized historical access creates a new bound view and preserves original authorship', async (context) => {
  const { store } = await fixture(context)
  const value = largeValue()
  const original = await store.begin(value, caller, 'old-query-at-exact-cut')
  const view = await store.reissue(original.handle as string, caller, successor, 'authorized-historical-access')
  assert.notEqual(view.handle, original.handle)
  assert.equal(view.operation_id, 'authorized-historical-access')
  assert.deepEqual(view.original, original.original)
  assert.equal(await collect(store, view, successor), JSON.stringify(value))
  await assert.rejects(store.read({ handle: original.handle, offset: 0 }, successor))
  await assert.rejects(store.read({ handle: view.handle, offset: 0 }, caller))
  // The new access is real custody, so its predecessor's obsolete transport can
  // be released without losing this historical answer or relabeling its author.
  await store.release(original.handle as string, caller, {
    operationId: 'old-query-at-exact-cut', payloadSha256: original.payload_sha256 as string,
  })
  assert.equal(await collect(store, view, successor), JSON.stringify(value))
  await assert.rejects(store.read({ handle: original.handle, offset: 0 }, caller), { code: 'ENOENT' })
})

test('changed persisted bytes are rejected after restart without trusting valid JSON syntax', async (context) => {
  const { directory, store } = await fixture(context)
  const first = await store.begin(largeValue(), caller, 'integrity-original')
  const payloadPath = await onlyPayload(directory)
  const file = await fs.promises.open(payloadPath, 'r+')
  try {
    const stat = await file.stat()
    await file.write(Buffer.from('X'), 0, 1, stat.size - 5)
    await file.sync()
  } finally { await file.close() }
  await assert.rejects(store.read({ handle: first.handle, offset: 0 }, caller), /changed/)
  await assert.rejects(new ParticipantResultCustody(directory).read({
    handle: first.handle, offset: first.next_offset,
  }, caller), /changed/)
})

test('release requires exact original operation and payload identity and touches no sibling result', async (context) => {
  const { store } = await fixture(context)
  const first = await store.begin(largeValue(), caller, 'one-release')
  const sibling = await store.begin(largeValue(), caller, 'retained-pending-operation')
  await assert.rejects(store.release(first.handle as string, caller, {
    operationId: 'wrong-operation', payloadSha256: first.payload_sha256 as string,
  }), /does not match/)
  await assert.rejects(store.release(first.handle as string, caller, {
    operationId: 'one-release', payloadSha256: '0'.repeat(64),
  }), /does not match/)
  await store.release(first.handle as string, caller, {
    operationId: 'one-release', payloadSha256: first.payload_sha256 as string,
  })
  await store.release(first.handle as string, caller, {
    operationId: 'one-release', payloadSha256: first.payload_sha256 as string,
  })
  assert.equal(await collect(store, sibling), JSON.stringify(largeValue()))
})

test('private storage rejects symlinks and cannot replace an externally supplied target', { skip: process.platform === 'win32' }, async (context) => {
  const { directory, store } = await fixture(context)
  const first = await store.begin(largeValue(), caller, 'symlink-check')
  const payloadPath = await onlyPayload(directory)
  const outside = path.join(path.dirname(directory), 'unrelated.json')
  await fs.promises.writeFile(outside, 'protected unrelated bytes', { mode: 0o600 })
  await fs.promises.unlink(payloadPath)
  await fs.promises.symlink(outside, payloadPath)
  await assert.rejects(new ParticipantResultCustody(directory).read({ handle: first.handle, offset: 0 }, caller), /private ordinary file/)
  await assert.rejects(store.release(first.handle as string, caller, {
    operationId: 'symlink-check', payloadSha256: first.payload_sha256 as string,
  }))
  assert.equal(await fs.promises.readFile(outside, 'utf8'), 'protected unrelated bytes')
})

test('original invocation is admitted once and remains pending across restart without a received final reply', async (context) => {
  const { directory, store } = await fixture(context)
  const operationDirectory = path.join(path.dirname(directory), 'operations')
  const operations = new ParticipantOperationCustody(operationDirectory, store)
  const request = { tool: 'rh_mission', arguments: { operation: 'record_evidence', input: { claim: 'A qualified result.' } } }
  const [first, duplicate] = await Promise.all([
    operations.begin('original-save', caller, request), operations.begin('original-save', caller, request),
  ])
  assert.equal(first.state, 'new')
  assert.equal(duplicate.state, 'pending')
  assert.equal(duplicate.response, undefined)
  assert.equal(duplicate.requestDigest, first.requestDigest)
  const reopened = new ParticipantOperationCustody(operationDirectory, new ParticipantResultCustody(directory))
  const admittedAt = await reopened.retainedRequestTime('original-save', caller)
  assert.ok(admittedAt && new Date(admittedAt).toISOString() === admittedAt)
  assert.equal(await operations.retainedRequestTime('original-save', caller), admittedAt)
  await assert.rejects(reopened.retainedRequestTime('original-save', { ...caller, nativeThreadId: 'wrong-thread' }))
  const recovered = await reopened.begin('original-save', caller, request)
  assert.equal(recovered.state, 'pending')
  assert.equal(recovered.response, undefined)
  assert.deepEqual(recovered.request, request)
  // Pending is an original unresolved invocation, not permission to execute the
  // request again or evidence that no Core transaction committed.
  assert.equal((await reopened.read('original-save', caller)).state, 'pending')
  await assert.rejects(reopened.read('never-admitted', caller), { code: 'ENOENT' })
})

test('exact small and error responses are retained before delivery with their original success outcome', async (context) => {
  const { directory, store } = await fixture(context)
  const operationDirectory = path.join(path.dirname(directory), 'operations')
  const operations = new ParticipantOperationCustody(operationDirectory, store)
  const request = { operation: 'record_context', input: { expected_revision: 4 } }
  const response = { status: 'failed', error: { code: 'revision_conflict', actual_revision: 5 }, result: null }
  assert.equal((await operations.begin('original-conflict', caller, request)).state, 'new')
  await operations.complete('original-conflict', caller, request, response, false)
  const reopened = new ParticipantOperationCustody(operationDirectory, new ParticipantResultCustody(directory))
  const recovered = await reopened.begin('original-conflict', caller, request)
  assert.equal(recovered.state, 'completed')
  assert.equal(recovered.success, false)
  assert.deepEqual(recovered.response, response)
  assert.deepEqual(recovered.binding, caller)
  await onlyPayload(directory)
  await operations.complete('original-conflict', caller, request, response, false)
  await assert.rejects(operations.complete('original-conflict', caller, request, response, true), /cannot be changed/)
})

test('large operation receipt and model paging share the same immutable final response', async (context) => {
  const { directory, store } = await fixture(context)
  const operations = new ParticipantOperationCustody(path.join(path.dirname(directory), 'operations'), store)
  const request = { operation: 'retrieve', input: { mode: 'history_read', identity: 'retained-exact-source' } }
  const response = largeValue()
  await operations.begin('original-historical-read', caller, request)
  await operations.complete('original-historical-read', caller, request, response)
  const payloadBefore = await onlyPayload(directory)
  const first = await store.begin(response, caller, 'original-historical-read')
  assert.equal(await onlyPayload(directory), payloadBefore)
  assert.equal(await collect(store, first), JSON.stringify(response))
  const recovered = await operations.read('original-historical-read', caller)
  assert.equal(recovered.state, 'completed')
  assert.equal(recovered.success, true)
  assert.deepEqual(recovered.response, response)
})

test('an operation identity cannot silently acquire a different request or final response', async (context) => {
  const { directory, store } = await fixture(context)
  const operations = new ParticipantOperationCustody(path.join(path.dirname(directory), 'operations'), store)
  const request = { operation: 'contribute', input: { argument: 'Exact argument.', qualifications: ['Conditional.'] } }
  await operations.begin('one-write', caller, request)
  // Object-property order is not a changed JSON request.
  assert.equal((await operations.begin('one-write', caller, {
    input: { qualifications: ['Conditional.'], argument: 'Exact argument.' }, operation: 'contribute',
  })).state, 'pending')
  await assert.rejects(operations.begin('one-write', caller, { ...request, operation: 'revise' }), /different request/)
  await assert.rejects(operations.complete('one-write', caller, { ...request, operation: 'revise' }, { status: 'completed' }), /differs/)
  await operations.complete('one-write', caller, request, { status: 'completed', revision: 3 })
  await assert.rejects(operations.complete('one-write', caller, request, { status: 'completed', revision: 4 }), /reused/)
  assert.deepEqual((await operations.read('one-write', caller)).response, { status: 'completed', revision: 3 })
  await assert.rejects(operations.complete('no-admission', caller, request, { status: 'completed' }), { code: 'ENOENT' })
})

test('an actual final partial response differs from an invocation with no final response', async (context) => {
  const { directory, store } = await fixture(context)
  const operations = new ParticipantOperationCustody(path.join(path.dirname(directory), 'operations'), store)
  const request = { operation: 'contribute_many', input: { entries: ['one', 'two'] } }
  const response = { status: 'partial', committed: ['one'], remaining: ['two'], error: 'second_effect_failed' }
  await operations.begin('known-partial', caller, request)
  await operations.complete('known-partial', caller, request, response, false)
  await operations.begin('missing-reply', caller, request)
  assert.equal((await operations.read('known-partial', caller)).state, 'completed')
  assert.deepEqual((await operations.read('known-partial', caller)).response, response)
  assert.equal((await operations.read('missing-reply', caller)).state, 'pending')
  assert.equal((await operations.read('missing-reply', caller)).response, undefined)
})

test('competent owner recovery exposes original authorship without lending a successor the old caller binding', async (context) => {
  const { directory, store } = await fixture(context)
  const operations = new ParticipantOperationCustody(path.join(path.dirname(directory), 'operations'), store)
  const request = { operation: 'record_evidence', input: { account: 'Qualified result.' } }
  const response = { status: 'completed', record_id: 'evidence:original', author: caller.participantId }
  await operations.begin('prior-result', caller, request)
  await operations.complete('prior-result', caller, request, response)
  await assert.rejects(operations.read('prior-result', successor), { code: 'ENOENT' })
  // The Host invokes this only after the current owner authorizes the exact
  // historical access. Original binding and authorship remain unchanged.
  const recovered = await operations.readAuthorized('prior-result', caller, successor)
  assert.deepEqual(recovered.binding, caller)
  assert.deepEqual(recovered.response, response)
})

test('malformed original requests are rejected before any execution admission', async (context) => {
  const { directory, store } = await fixture(context)
  const operationDirectory = path.join(path.dirname(directory), 'operations')
  const operations = new ParticipantOperationCustody(operationDirectory, store)
  for (const request of [{ value: undefined }, { value: NaN }, { value: () => undefined }, { value: new Date() }]) {
    await assert.rejects(operations.begin('invalid-request', caller, request), /non-JSON/)
  }
  await assert.rejects(fs.promises.lstat(operationDirectory), { code: 'ENOENT' })
})
