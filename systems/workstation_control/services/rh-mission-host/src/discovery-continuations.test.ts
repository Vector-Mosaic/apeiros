import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { DiscoveryContinuations } from './discovery-continuations.js'
import { ParticipantResultCustody } from './participant-results.js'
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

test('an issued reference exposes the exact original search only to its issuing reader', async () => {
  const cache = new DiscoveryContinuations()
  const answer = reply(page(resume))
  const view = await cache.project(answer, owner)
  const short = coverage(view).continue_request as JsonObject
  const selection = short.selection as JsonObject
  assert.equal(Object.keys(coverage(view))[0], 'continue_request')
  assert.ok(JSON.stringify(short).length < 300)
  assert.equal(selection.delivery, 'complete')
  assert.deepEqual(selection.collections, resume.collections)
  assert.ok(!('matching' in selection))
  assert.deepEqual(view, await cache.project(structuredClone(answer), { ...owner }))
  assert.equal(coverage(answer).continue_request, undefined)
  assert.deepEqual(coverage(view).resume, resume)
  const full = { mode: 'retrieve', selection: resume }
  assert.deepEqual(await cache.expand(short, owner), full)
  assert.deepEqual(await cache.expand(JSON.parse(JSON.stringify(short)), owner), full)
  for (const key of Object.keys(owner)) {
    assert.equal(await cache.expand(short, { ...owner, [key]: 'different' }), undefined)
  }
  for (const changed of [{ ...short, extra: true }, { ...short, mode: 'usage' },
    ...[{ query: 'other' }, { delivery: 'early' }, { collections: ['project'] }, { page_size: 3 },
      { cursor: String(selection.cursor) + 'x' }].map(fields => ({ ...short, selection: { ...selection, ...fields } }))]) {
    assert.equal(await cache.expand(changed, owner), undefined)
  }
  const restarted = new DiscoveryContinuations()
  assert.equal(await restarted.expand(short, owner), undefined)
  assert.equal(await restarted.expand(full, owner), full)
})

test('compact references honor the issued delivery and fail closed on a change', async () => {
  const cache = new DiscoveryContinuations()
  for (const delivery of ['progressive', 'early', 'complete']) {
    const selected = { ...resume, delivery }
    const request = coverage(await cache.project(reply(page(selected)), owner)).continue_request as JsonObject
    const selection = request.selection as JsonObject
    assert.equal(selection.delivery, delivery)
    assert.deepEqual(await cache.expand(request, owner), { mode: 'retrieve', selection: selected })
    const changed = { ...selection, delivery: delivery === 'early' ? 'complete' : 'early' }
    assert.equal(await cache.expand({ ...request, selection: changed }, owner), undefined)
  }
  const invalid = { ...resume, delivery: 'unknown' }
  assert.equal(coverage(await cache.project(reply(page(invalid)), owner)).continue_request, undefined)
})

test('batch and comparison replies keep distinct offers, original filters and independent method cursors', async () => {
  const cache = new DiscoveryContinuations()
  const quoted = { ...resume, query: '"quoted"', cursor: resume.cursor + 'y', exclude: ['private phrase'] }
  const other = { ...resume, cursor: resume.cursor + 'z', matching: 'description', ranking_depth: 'preview' }
  const independent = { ...resume, cursor: 'individual-selector' }
  const batch = { mode: 'discover_batch', items: [quoted, other, independent].map((v, query_index) =>
    ({ query_index, result: page(v) })) }
  for (const comparison of [false, true]) {
    const raw = reply(comparison ? { mode: 'compare', coverage: { discovery: batch } } : batch)
    const result = await cache.project(raw, owner)
    const output = (comparison ? coverage(result).discovery : result.result) as JsonObject
    const [one, two, three] = (output.items as JsonObject[]).map(v => coverage(v).continue_request as JsonObject)
    assert.equal((one!.selection as JsonObject).matching, 'text')
    assert.equal((two!.selection as JsonObject).matching, 'description')
    assert.deepEqual(await cache.expand(one, owner), { mode: 'retrieve', selection: quoted })
    assert.deepEqual(await cache.expand(two, owner), { mode: 'retrieve', selection: other })
    assert.equal(three, undefined)
  }
  const material = reply({ mode: 'read', items: [batch] })
  assert.equal(await cache.project(material, owner), material)
})

test('eviction drops only shorthand and oversized selections retain the original recovery route', async () => {
  const cache = new DiscoveryContinuations(4000)
  const answer = reply(page(resume))
  const one = coverage(await cache.project(answer, owner)).continue_request
  const another = { ...resume, cursor: resume.cursor + 'y' }
  const two = coverage(await cache.project(reply(page(another)), owner)).continue_request
  assert.ok(one && two)
  assert.equal(await cache.expand(one, owner), undefined)
  assert.deepEqual(await cache.expand(two, owner), { mode: 'retrieve', selection: another })
  assert.equal(await new DiscoveryContinuations(1).project(answer, owner), answer)
})

async function fixture(context: test.TestContext) {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-private-discovery-'))
  context.after(async () => { await fs.promises.rm(root, { recursive: true, force: true }) })
  const directory = path.join(root, 'participant-discovery')
  const make = (bytes?: number) => new DiscoveryContinuations(bytes, new ParticipantResultCustody(directory))
  return { directory, make }
}

const status = (args: JsonObject = {}) => ({ mode: 'retrieve', selection: { mode: 'discovery_status', purpose: 'Coverage', ...args } })
const usage = async (cache: DiscoveryContinuations, who = owner) => {
  const view = await cache.project({ schema_version: schema, mode: 'usage', result: {} }, who, { mode: 'usage' })
  return (view.result as JsonObject).open_discovery as { offers: JsonObject[]; more: boolean; retention: string }
}
const ordinary = (fields: JsonObject = {}) => ({
  mode: 'retrieve', selection: { mode: 'discover', purpose: 'Investigate another opportunity', query: 'other question', ...fields },
})
const delivered = reply({ mode: 'discover', state: 'present', coverage: { page_delivery: { state: 'delivered' } },
  items: [{ passage: { text: 'newly available' }, known_notices: [{ kind: 'correction' }] }] })

test('grouped and scoped selectors survive a boot without caching any passages, shared authority or old results', async context => {
  const { make } = await fixture(context)
  const first = make(1)
  const scoped = { mode: 'discover', purpose: 'Find a usable construction', query: 'A mathematical construction',
    cursor: 'signed-individual-selector', collection: 'shared-library', matching: 'description',
    ranking_depth: 'preview', delivery: 'early', page_size: 2, corpora: ['external'] }
  const standalone = reply({ mode: 'discover', state: 'unavailable', next_cursor: scoped.cursor,
    coverage: { method_state: 'deferred', resume: scoped }, items: [] })
  const answers = await Promise.all([first.project(reply(page(resume)), owner), first.project(standalone, owner)])
  const [bundle, individual] = answers.map(answer => coverage(answer).continue_request as JsonObject)
  assert.match(String((individual.selection as JsonObject).cursor), /^single\.ref\.[A-Za-z0-9_-]{43}$/)
  assert.equal((individual.selection as JsonObject).collection, scoped.collection)
  assert.match(String((bundle.selection as JsonObject).cursor), /^inquiry\.ref\.[A-Za-z0-9_-]{43}$/)
  assert.ok(answers.every(answer => coverage(answer).continuation_retention === 'available'))
  const next = make()
  for (const key of Object.keys(owner)) {
    const another = { ...owner, [key]: 'different' }
    assert.equal(await next.expand(individual, another), undefined)
    assert.equal(await next.expand(bundle, another), undefined)
    assert.deepEqual((await usage(next, another)).offers, [])
  }
  assert.equal(await next.expand({ ...individual, selection: { ...(individual.selection as JsonObject), matching: 'combined' } }, owner), undefined)
  const pending = await usage(next)
  assert.equal(pending.retention, 'available')
  assert.equal(pending.offers.length, 2)
  assert.ok(pending.offers.every(item => !JSON.stringify(item).includes('signed-individual-selector')))
  const listings = reply({ mode: 'discovery_status', coverage: { collections: [] }, items: [] })
  assert.deepEqual(coverage(await next.project(listings, owner, status())).open_discovery, pending)
  assert.equal(await next.project(listings, owner, status({ collection: 'project' })), listings)
  const exact = await next.expand(individual, owner)
  assert.deepEqual(exact, { mode: 'retrieve', selection: scoped })
  assert.deepEqual(await next.expand(bundle, owner), { mode: 'retrieve', selection: resume })
  await next.delivered(exact, standalone, owner)
  assert.equal((await usage(next)).offers.length, 2)
  // An unconfirmed outcome cannot close the question. A qualified response can.
  await next.delivered(exact, delivered, owner)
  const again = make()
  assert.deepEqual((await usage(again)).offers.map(offer => offer.continue_request), [bundle])
  assert.equal(await again.expand(individual, owner), undefined)
  assert.deepEqual(await again.expand(exact, owner), exact)
})

test('an explicit directory reaches offers beyond the usage preview without following unrelated questions', async context => {
  const { make } = await fixture(context)
  const cache = make()
  const expected = Array.from({ length: 8 }, (_, index) => ({
    ...resume, query: 'x'.repeat(159) + '𝓡' + index, cursor: resume.cursor + String(index),
  }))
  await Promise.all(expected.map(query => cache.project(reply(page(query)), owner)))
  const next = make()
  const preview = await usage(next)
  assert.equal(preview.offers.length, 6)
  assert.equal(preview.more, true)
  const listings = reply({ mode: 'discovery_status', coverage: { collections: [] }, items: [] })
  const full = coverage(await next.project(listings, owner, status())).open_discovery as typeof preview
  assert.equal(full.more, false)
  assert.equal(full.retention, 'available')
  assert.equal(full.offers.length, 8)
  const found = await Promise.all(full.offers.map(async item => {
    assert.equal(item.query_excerpt, 'x'.repeat(159) + '…')
    return await next.expand(item.continue_request, owner)
  }))
  assert.deepEqual(new Set(found), new Set(expected.map(selection => ({ mode: 'retrieve', selection }))))
})

test('reordering a signed selection and changing its wait closes only the same pending inquiry', async context => {
  const { make } = await fixture(context)
  const cache = make()
  const earlier = { ...resume, delivery: 'early' }
  const different = { ...resume, cursor: resume.cursor + 'x' }
  await cache.project(reply(page(earlier)), owner)
  const keep = coverage(await cache.project(reply(page(different)), owner)).continue_request
  const selection = Object.fromEntries(Object.entries(resume).reverse())
  await make().delivered({ mode: 'retrieve', selection }, delivered, owner)
  assert.deepEqual((await usage(make())).offers.map(item => item.continue_request), [keep])
})

test('one reminder stays private, respects narrow scopes, and never replaces the current answer', async context => {
  const { make } = await fixture(context)
  const cache = make()
  const first = await cache.project(reply(page(resume)), owner, ordinary())
  for (const args of [{ collection: 'project' }, { collections: ['mission-archive'] }, { cursor: 'signed' },
    { corpora: ['internal'] }, { query: '"exact phrase"' }, { matching: 'text' }]) {
    assert.equal(await cache.project(delivered, owner, ordinary(args)), delivered)
  }
  assert.equal(await cache.project(delivered, { ...owner, nativeThreadId: 'helper' }, ordinary()), delivered)
  const watching = await cache.project(delivered, owner, ordinary())
  assert.deepEqual((coverage(watching).earlier_pending as JsonObject).continue_request, coverage(first).continue_request)
  assert.deepEqual((watching.result as JsonObject).items, delivered.result.items)
  assert.equal(await cache.project(delivered, owner, ordinary()), delivered)
  assert.equal((await usage(cache)).offers.length, 1)
})

test('only a retained narrowed offer supersedes the original, including repeated simultaneous offers', async context => {
  const { make } = await fixture(context)
  const cache = make()
  const offer = coverage(await cache.project(reply(page(resume)), owner)).continue_request
  const exact = await cache.expand(offer, owner)
  const narrowed = { ...resume, cursor: resume.cursor + 'a' }
  const next = reply({ ...page(narrowed), coverage: { page_delivery: { state: 'pending' }, resume: narrowed } })
  await cache.delivered(exact, next, owner)
  assert.deepEqual((await usage(make())).offers.map(item => item.continue_request), [offer])
  const [one, two] = await Promise.all([cache.project(next, owner), cache.project(next, owner)])
  assert.deepEqual(one, two)
  await cache.delivered(exact, one, owner)
  const replacement = coverage(one).continue_request
  assert.deepEqual((await usage(make())).offers.map(item => item.continue_request), [replacement])
  assert.deepEqual(await make().expand(replacement, owner), { mode: 'retrieve', selection: narrowed })
})

test('private cache failure preserves the signed fallback and corruption cannot disclose or redirect a query', async context => {
  const { directory, make } = await fixture(context)
  const view = await make().project(reply(page(resume)), owner)
  const [folder] = await fs.promises.readdir(directory)
  const [file] = await fs.promises.readdir(path.join(directory, folder))
  await fs.promises.truncate(path.join(directory, folder, file), 1)
  assert.equal(await make().expand(coverage(view).continue_request, owner), undefined)
  assert.equal((await usage(make())).retention, 'unconfirmed')
  const sound = await make().project(reply(page({ ...resume, cursor: resume.cursor + 'z' })), owner)
  const available = await usage(make())
  assert.equal(available.retention, 'unconfirmed')
  assert.deepEqual(available.offers.map(item => item.continue_request), [coverage(sound).continue_request])
  const fresh = await make().project(reply(page(resume)), owner)
  assert.equal(coverage(fresh).continuation_retention, 'unconfirmed')
  assert.deepEqual(coverage(fresh).resume, resume)
  assert.deepEqual((fresh.result as JsonObject).items, [])
  const entry = { mode: 'retrieve', selection: resume }
  assert.equal(await make().expand(entry, owner), entry)
})
