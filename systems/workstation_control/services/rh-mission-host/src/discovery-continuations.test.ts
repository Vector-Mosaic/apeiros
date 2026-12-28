import assert from 'node:assert/strict'
import test from 'node:test'
import { DiscoveryContinuations } from './discovery-continuations.js'
import type { JsonObject } from './mission-bridge.js'

const owner = { participantId: 'researcher', executionId: 'execution', nativeThreadId: 'thread' }
const schema = 'mathematical_research.participant_research_read_result.v1'
const resume = {
  mode: 'discover', purpose: 'Assess methods', query: 'A selected mathematical obstacle',
  cursor: 'inquiry.' + 'x'.repeat(2600), delivery: 'complete', collections: ['project', 'mission-archive'],
}
const page = (selection: JsonObject) => ({ mode: 'discover', state: 'unavailable',
  coverage: { collections: [{ large: 'x'.repeat(16000) }], resume: selection }, items: [] })
const reply = (result: JsonObject) => ({ schema_version: schema, mode: 'retrieve', result })
const coverage = (answer: JsonObject) => (answer.result as JsonObject).coverage as JsonObject

test('an issued reference exposes the exact original search only to its issuing reader', () => {
  const cache = new DiscoveryContinuations()
  const answer = reply(page(resume))
  const view = cache.project(answer, owner)
  const short = coverage(view).continue_request as JsonObject
  const selection = short.selection as JsonObject
  assert.equal(Object.keys(coverage(view))[0], 'continue_request')
  assert.ok(JSON.stringify(short).length < 300)
  assert.equal(selection.delivery, 'complete')
  assert.deepEqual(selection.collections, resume.collections)
  assert.ok(!('matching' in selection))
  assert.deepEqual(view, cache.project(structuredClone(answer), { ...owner }))
  assert.equal(coverage(answer).continue_request, undefined)
  assert.deepEqual(coverage(view).resume, resume)
  const full = { mode: 'retrieve', selection: resume }
  assert.deepEqual(cache.expand(short, owner), full)
  assert.deepEqual(cache.expand(JSON.parse(JSON.stringify(short)), owner), full)
  for (const key of Object.keys(owner)) {
    assert.equal(cache.expand(short, { ...owner, [key]: 'different' }), undefined)
  }
  for (const changed of [{ ...short, extra: true }, { ...short, mode: 'usage' },
    ...[{ query: 'other' }, { delivery: 'early' }, { collections: ['project'] }, { page_size: 3 },
      { cursor: String(selection.cursor) + 'x' }].map(fields => ({ ...short, selection: { ...selection, ...fields } }))]) {
    assert.equal(cache.expand(changed, owner), undefined)
  }
  const restarted = new DiscoveryContinuations()
  assert.equal(restarted.expand(short, owner), undefined)
  assert.equal(restarted.expand(full, owner), full)
})

test('batch and comparison replies keep distinct offers, original filters and independent method cursors', () => {
  const cache = new DiscoveryContinuations()
  const quoted = { ...resume, query: '"quoted"', cursor: resume.cursor + 'y', exclude: ['private phrase'] }
  const other = { ...resume, cursor: resume.cursor + 'z', matching: 'description', ranking_depth: 'preview' }
  const independent = { ...resume, cursor: 'individual-selector' }
  const batch = { mode: 'discover_batch', items: [quoted, other, independent].map((v, query_index) =>
    ({ query_index, result: page(v) })) }
  for (const comparison of [false, true]) {
    const raw = reply(comparison ? { mode: 'compare', coverage: { discovery: batch } } : batch)
    const result = cache.project(raw, owner)
    const output = (comparison ? coverage(result).discovery : result.result) as JsonObject
    const [one, two, three] = (output.items as JsonObject[]).map(v => coverage(v).continue_request as JsonObject)
    assert.equal((one!.selection as JsonObject).matching, 'text')
    assert.equal((two!.selection as JsonObject).matching, 'description')
    assert.deepEqual(cache.expand(one, owner), { mode: 'retrieve', selection: quoted })
    assert.deepEqual(cache.expand(two, owner), { mode: 'retrieve', selection: other })
    assert.equal(three, undefined)
  }
  const material = reply({ mode: 'read', items: [batch] })
  assert.equal(cache.project(material, owner), material)
})

test('eviction drops only shorthand and oversized selections retain the original recovery route', () => {
  const cache = new DiscoveryContinuations(4000)
  const answer = reply(page(resume))
  const one = coverage(cache.project(answer, owner)).continue_request
  const another = { ...resume, cursor: resume.cursor + 'y' }
  const two = coverage(cache.project(reply(page(another)), owner)).continue_request
  assert.ok(one && two)
  assert.equal(cache.expand(one, owner), undefined)
  assert.deepEqual(cache.expand(two, owner), { mode: 'retrieve', selection: another })
  assert.equal(new DiscoveryContinuations(1).project(answer, owner), answer)
})
