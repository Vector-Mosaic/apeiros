import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import os from 'node:os'
import { join } from 'node:path'
import test, { type TestContext } from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import { participantDigest } from './participant-communications.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { ParticipantScientificReading } from './participant-scientific-reading.js'

const secret = 'private-content-never-persist'
const focus = (since: number) => ({ view: 'changes', since })
function token(since: number, cut: number, end: number, last = '') {
  // Core uses canonical JSON for the focus digest, ordinary json.dumps for position.
  return [participantDigest(['mission', focus(since), cut]), '[' + cut + ', ' + end + ', "' + last + '"]']
}
function query(since: number, after?: string[]) {
  return { tool: 'rh_mission_organization', operation: 'list', input: {
    kind: 'research_decisions', focus: focus(since), ...(after ? { after } : {}) } }
}

function response(since: number, cut: number, next: string[] | null, rows = 0, omissions = 0): JsonObject {
  const { tool, ...update } = query(cut)
  return { mission_id: 'mission', project_commit_cut: cut, focus: focus(since), state: rows ? 'present' : 'none',
    records: Array.from({ length: rows }, () => ({ excerpts: [secret] })), omissions: Array(omissions).fill(secret),
    next_after: next, ...(!next && { updates_after_examination: update }) }
}

function member(nativeThreadId: string, parentThreadId: string) {
  return { nativeThreadId, parentThreadId, nativeCustodyId: secret + nativeThreadId, closedNativeCustodies: {} }
}

function root(): ParticipantExecutionRecord {
  return { participantId: 'top', executionId: 'e', nativeThreadId: 'root', responsibilityId: 'mission-office',
    phase: 'running', disposition: 'continue', role: 'role1', assignmentId: null, nativeCustodyId: secret,
    closedNativeCustodies: {}, nativeHelpers: {
      first: member('first', 'root'), second: member('second', 'first'), third: member('third', 'second'),
      orphan: member('orphan', 'absent'), loop: member('loop', 'loop'),
    },
  } as unknown as ParticipantExecutionRecord
}

async function setup(t: TestContext) {
  const runtime = await fs.mkdtemp(join(os.tmpdir(), 'scientific-queries-'))
  t.after(() => fs.rm(runtime, { recursive: true, force: true }))
  const build = (workspace = 'science') => new ParticipantScientificReading({ mission: 'mission', runtime, workspace })
  const directory = join(runtime, 'participant-scientific-reading')
  const actor = root()
  const aid = build()
  const show = (owner = aid, e = actor) => owner.overview(e, true)!
  const observe = (since: number, cut: number, next: string[] | null, after?: string[], thread = 'root', rows = 0, omissions = 0) =>
    aid.observe(actor, thread, query(since, after).input, response(since, cut, next, rows, omissions))
  return { runtime, directory, aid, actor, build, show, observe }
}

test('no read is presumed on first observation, cold recovery, or succession', async t => {
  const { aid, actor, build, show } = await setup(t)
  assert.equal(aid.overview(actor, true, 119)!.state, 'loading')
  await aid.flush()
  const view = show()
  assert.equal(view.first_observed_cut, 119)
  assert.equal(view.latest, null)
  assert.deepEqual(view.history, query(0))
  assert.deepEqual(view.newer, query(119))
  const fresh = build()
  fresh.overview(actor, false, 340)
  await fresh.flush()
  assert.equal(show(fresh).first_observed_cut, 119)
  assert.deepEqual(show(fresh).newer, query(119))
  const successor = { ...actor, participantId: 'second-top', executionId: 'next', nativeThreadId: 'new' }
  fresh.overview(successor, true, 341)
  await fresh.flush()
  assert.deepEqual(show(fresh, successor).newer, query(341))
  assert.equal(show(fresh, successor).first_observed_cut, 341)
  const other = build('another-workspace')
  other.overview(actor, false, 8)
  await other.flush()
  assert.equal(show(other).first_observed_cut, 8)
})

test('resume exact sparse windows after restart alongside later work without skipping the gap', async t => {
  const { aid, actor, build, show, observe } = await setup(t)
  aid.overview(actor, false, 14)
  const first = token(14, 191, 127)
  const second = token(14, 191, 63)
  observe(14, 191, first)
  observe(14, 191, first)
  observe(191, 232, null, undefined, 'root', 3)
  await aid.flush()
  const pending = show()
  assert.deepEqual(pending.newer, query(232))
  assert.deepEqual(pending.revisit, query(14))
  assert.deepEqual((pending.resume as JsonObject).request, query(14, first))
  assert.equal(pending.pending_intervals, 1)
  assert.equal((pending.resume as JsonObject).pages, 1)
  const fresh = build()
  actor.nativeCustodyId = 'fresh-session'
  fresh.observe(actor, 'root', query(14, first).input, response(14, 191, second))
  await fresh.flush()
  assert.deepEqual((show(fresh).resume as JsonObject).request, query(14, second))
  fresh.observe(actor, 'root', query(14, second).input, response(14, 191, null, 1))
  fresh.observe(actor, 'root', query(14, second).input, response(14, 191, null, 1))
  await fresh.flush()
  const done = show(fresh)
  assert.equal(done.resume, null)
  assert.equal(done.revisit, undefined)
  assert.deepEqual(done.newer, query(232))
  const interval = (done.intervals as JsonObject[])[0]!
  assert.equal(interval.pages, 3)
  assert.equal(interval.rows, 1)
  assert.equal(interval.terminal_page, true)
  assert.match(String(done.meaning), /No proof of delivery, reading, understanding, acceptance or action/)
})

test('same-commit member ordering and exact wire cursors reject discontinuity, regression and stale cuts', async t => {
  const { aid, actor, show, observe } = await setup(t)
  aid.overview(actor, false, 10)
  const first = token(10, 33, 30, 'candidate:a@1')
  const second = token(10, 33, 30, 'candidate:b@1')
  observe(10, 33, first)
  observe(10, 33, first, first)
  observe(10, 33, null, second)
  observe(10, 34, null, first)
  observe(10, 33, null, [first[0]!, first[1]!.replaceAll(' ', '')])
  observe(10, 33, second, first)
  observe(10, 33, first, second)
  observe(10, 33, second, first)
  await aid.flush()
  const snapshot = show()
  assert.equal(snapshot.pending_intervals, 1)
  assert.equal((snapshot.resume as JsonObject).pages, 2)
  assert.deepEqual((snapshot.resume as JsonObject).request, query(10, second))
  assert.equal(snapshot.unjoined_pages, 5)
  assert.deepEqual(snapshot.revisit, query(10))
})

test('two verified helper levels have independent progress and cannot complete the root chain', async t => {
  const { aid, actor, show, observe } = await setup(t)
  aid.overview(actor, false, 8)
  const next = token(8, 100, 36)
  observe(8, 100, next)
  observe(8, 100, null, next, 'first')
  observe(8, 100, next, undefined, 'first')
  observe(8, 100, null, next, 'first')
  observe(8, 100, next, undefined, 'second')
  observe(8, 100, null, next, 'second')
  observe(100, 147, null, undefined, 'second')
  for (const thread of ['third', 'orphan', 'loop', 'unknown']) observe(100, 148, null, undefined, thread)
  const helper = actor.nativeHelpers!.first!
  helper.closedNativeCustodies[helper.nativeCustodyId] = {} as never
  for (const thread of ['first', 'second']) observe(100, 149, null, undefined, thread)
  await aid.flush()
  const snapshot = show()
  assert.deepEqual(snapshot.newer, query(100))
  assert.deepEqual((snapshot.resume as JsonObject).reader, { depth: 0 })
  assert.equal(snapshot.unjoined_pages, 1)
  assert.deepEqual((snapshot.intervals as JsonObject[]).map(r => r.reader), [
    { depth: 2, thread: 'second', parent: 'first' }, { depth: 2, thread: 'second', parent: 'first' },
    { depth: 1, thread: 'first' }, { depth: 0 },
  ])
  assert.equal(aid.overview({ ...actor, role: 'executive' }, true), undefined)
  assert.equal(aid.overview({ ...actor, disposition: 'suspend' }, true), undefined)
  assert.equal(aid.overview({ ...actor, phase: 'retired' }, true), undefined)
  assert.equal(aid.overview({ ...actor, assignmentId: 'a' }, true), undefined)
})

test('omissions survive terminal pages, duplicate delivery and restart without saving content or custody', async t => {
  const { aid, actor, directory, build, show, observe } = await setup(t)
  aid.overview(actor, false, 11)
  const first = token(11, 132, 68)
  observe(11, 132, first, undefined, 'root', 1, 2)
  observe(11, 132, first, undefined, 'root', 1, 2)
  observe(11, 132, null, first, 'root', 0, 1)
  observe(11, 132, null, first, 'root', 0, 1)
  await aid.flush()
  const files = await fs.readdir(directory)
  assert.equal(files.length, 1)
  const path = join(directory, files[0]!)
  assert.ok(!(await fs.readFile(path, 'utf8')).includes(secret))
  if (process.platform !== 'win32') {
    assert.equal((await fs.stat(directory)).mode & 0o077, 0)
    assert.equal((await fs.stat(path)).mode & 0o077, 0)
  }
  const fresh = build()
  fresh.overview(actor, false, 150)
  await fresh.flush()
  const snapshot = show(fresh)
  assert.equal(snapshot.resume, null)
  assert.equal(snapshot.omissions, 3)
  assert.equal((snapshot.latest as JsonObject).omissions, 3)
  assert.deepEqual(snapshot.revisit, query(11))
  assert.deepEqual(snapshot.newer, query(132))
  assert.ok(!JSON.stringify(snapshot).includes(secret))
})

test('unrelated views and invalid or cross-Mission pages cannot establish a query interval', async t => {
  const { aid, actor, show } = await setup(t)
  aid.overview(actor, true, 9)
  const input = query(9).input
  const result = response(9, 86, null)
  aid.observe(actor, 'root', { ...input, kind: 'contacts' }, result)
  aid.observe(actor, 'root', { ...input, focus: { view: 'repairs', since: 9 } }, result)
  for (const p of [
    { mission_id: 'foreign' }, { error: secret }, { focus: focus(10) }, { project_commit_cut: 8 },
    { updates_after_examination: undefined }, { updates_after_examination: query(85) },
    { next_after: undefined }, { next_after: [secret, secret] }, { omissions: [null] },
    { records: Array(101).fill({}), state: 'present' },
  ]) aid.observe(actor, 'root', input, { ...result, ...p })
  await aid.flush()
  assert.equal(show().unjoined_pages, 10)
  assert.deepEqual(show().intervals, [])
  assert.deepEqual(show().newer, query(9))
  assert.ok(!JSON.stringify(show()).includes(secret))
})

test('cold overflow and retention leave conservative restart points for both reader groups', async t => {
  const { aid, actor, show, observe, build } = await setup(t)
  aid.overview(actor, false, 2)
  const first = token(2, 82, 18)
  observe(2, 82, first)
  observe(2, 82, first, undefined, 'second')
  for (let n = 82; n < 123; n++) {
    for (const who of ['root', 'first']) observe(n, n + 1, null, undefined, who)
  }
  await aid.flush()
  const fresh = build()
  fresh.overview(actor, false, 140)
  await fresh.flush()
  const snapshot = show(fresh)
  assert.equal(snapshot.pending_intervals, 2)
  assert.equal((snapshot.intervals as JsonObject[]).length, 24)
  assert.equal(snapshot.evicted_intervals, 40)
  assert.equal(snapshot.unjoined_pages, 20)
  assert.deepEqual(snapshot.revisit, query(2))
  assert.deepEqual(snapshot.newer, query(113))
  assert.deepEqual((snapshot.resume as JsonObject).request, query(2, first))
  assert.equal(fresh.overview(actor, false)!.intervals, undefined)
})

test('untrusted position data is neither advertised nor replaced with an invented checkpoint', async t => {
  const { aid, actor, directory, build, show, observe } = await setup(t)
  observe(3, 4, null)
  await aid.flush()
  const path = join(directory, (await fs.readdir(directory))[0]!)
  const previous = JSON.parse(await fs.readFile(path, 'utf8'))
  for (const edit of [
    { digest: 'wrong' },
    { key: 'wrong' },
    { version: 2 },
    { summary: { ...previous.summary, rootFloor: 99 } },
    { summary: { ...previous.summary, intervals: [...previous.summary.intervals, ...previous.summary.intervals] } },
    { summary: { ...previous.summary, intervals: [{ ...previous.summary.intervals[0], reader: { depth: 0, secret } }] } },
  ]) {
    const record = { ...previous, ...edit }
    if ('summary' in edit) record.digest = participantDigest([record.key, record.summary])
    const corrupted = JSON.stringify(record)
    await fs.writeFile(path, corrupted)
    const fresh = build()
    fresh.observe(actor, 'root', query(4).input, response(4, 5, null))
    await fresh.flush()
    assert.equal(show(fresh).state, 'unavailable')
    assert.deepEqual(show(fresh).history, query(0))
    assert.equal(show(fresh).newer, undefined)
    assert.ok(!JSON.stringify(show(fresh)).includes(secret))
    assert.equal(await fs.readFile(path, 'utf8'), corrupted)
  }
})

test('a failed private save never holds up the caller and later retries preserve progress', async t => {
  const { aid, actor, directory, show, observe, build } = await setup(t)
  aid.overview(actor, false, 50)
  await aid.flush()
  const retained = directory + '-retained'
  await fs.rename(directory, retained)
  await fs.writeFile(directory, 'blocked')
  assert.equal(observe(50, 55, null), undefined)
  assert.deepEqual(show().newer, query(55))
  await aid.flush()
  assert.equal(show().persistence, 'failed')
  await aid.flush()
  await fs.unlink(directory)
  await fs.rename(retained, directory)
  show()
  await aid.flush()
  assert.equal(show().persistence, 'saved')
  const fresh = build()
  fresh.overview(actor)
  await fresh.flush()
  assert.deepEqual(show(fresh).newer, query(55))
})
