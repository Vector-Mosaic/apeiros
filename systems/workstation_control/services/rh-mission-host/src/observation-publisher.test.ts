import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { Worker } from 'node:worker_threads'

import {
  RhObservationPublisher,
  readRhObservationContent,
  readRhObservationManifest,
  readRhObservationRows,
  type RhObservationStoreContent,
  type RhObservationStoreHealth,
  type RhObservationStoreInput,
  type RhObservationStoreLimits,
} from './observation-store.js'

const incarnation = 'publisher-test'
const contentId = createHash('sha256').update('fixture/output').digest('hex')

function row(sequence: number): RhObservationStoreInput {
  return {
    incarnation, sequence, received_at: new Date().toISOString(), source_time: null,
    kind: 'command', phase: 'received', source_method: 'item/commandExecution/outputDelta',
    identity: { mission_id: 'mission-test', epoch_id: 'epoch-test', root_thread_id: 'root',
      thread_id: 'worker', turn_id: 'turn', item_id: 'item', operation_id: 'item', parent_thread_id: 'root' },
    summary: 'Command output received', details: { status: 'running', output_mode: 'streaming' },
    caused_by: null,
  }
}

function output(text: string, start_byte = 0): RhObservationStoreContent {
  return { content_id: contentId, field: 'output', text, update_mode: 'append', start_byte, complete: false }
}

async function fixture(t: test.TestContext, limits: Partial<RhObservationStoreLimits> = {},
  onHealth?: (health: RhObservationStoreHealth) => void) {
  const runtimeDir = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-observation-publisher-'))
  const updates: RhObservationStoreHealth[] = []
  const writer = new RhObservationPublisher({
    runtimeDir, incarnation,
    selection: { mission_id: 'mission-test', epoch_id: null, root_thread_id: null, incarnation },
    source: { host_id: 'fixture', release_sha: null, selected_release_sha: null, bound_release_sha: null,
      codex_version: null, boot_id: null, invocation_id: incarnation, origin: 'live' },
    limits: { diskReserveBytes: 0, flushMilliseconds: 60_000, ...limits },
    onHealth: health => { updates.push({ ...health }); onHealth?.(health) },
  })
  const worker = () => (writer as unknown as { worker: Worker | null }).worker
  t.after(async () => {
    await worker()?.terminate()
    await fs.promises.rm(runtimeDir, { recursive: true, force: true })
  })
  return { writer, runtimeDir, updates, worker }
}

test('ordinary admission publishes without a manual flush or shutdown', async t => {
  let observe!: () => void
  const published = new Promise<void>(resolve => { observe = resolve })
  const { writer, runtimeDir } = await fixture(t, { flushMilliseconds: 5 }, health => {
    if (health.committed_sequence === 1) observe()
  })
  assert.equal(writer.admit(row(1), [output('live')]), true)
  let timer: NodeJS.Timeout | undefined
  try {
    await Promise.race([published, new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error('no committed publisher health update')), 15_000)
    })])
    const { manifest, observations } = await readRhObservationRows(runtimeDir, incarnation)
    assert.equal(manifest.clean_shutdown, false)
    assert.equal(manifest.watermark.sequence, 1)
    assert.equal((await readRhObservationContent(runtimeDir, observations[0].content[0])).text, 'live')
  } finally {
    clearTimeout(timer)
  }
  await writer.close()
})

async function running(t: test.TestContext, limits: Partial<RhObservationStoreLimits> = {}) {
  const fixtureState = await fixture(t, limits)
  const { writer, runtimeDir } = fixtureState
  assert.equal(writer.admit(row(1)), true)
  await writer.flush()
  assert.equal((await readRhObservationManifest(runtimeDir, incarnation)).watermark.sequence, 1)
  const worker = fixtureState.worker()
  assert.ok(worker instanceof Worker)
  return { ...fixtureState, worker }
}

// Withhold sends on this one transport. The real Worker still performs all
// publication. No sleeps, timing assumptions or changes to the worker script.
function holdTransport(t: test.TestContext, worker: Worker) {
  const pending: Parameters<Worker['postMessage']>[] = []
  const send = worker.postMessage
  let sent!: () => void
  const started = new Promise<void>(resolve => { sent = resolve })
  const mock = t.mock.method(worker, 'postMessage', (...args: Parameters<Worker['postMessage']>) => {
    pending.push(args)
    sent()
  })
  return { started, pending, release() {
    mock.mock.restore()
    for (const args of pending) send.apply(worker, args)
    pending.length = 0
  } }
}

test('publisher holds in-flight credit and coalesces a refusal burst before crossing IPC', async t => {
  const queueBytes = 12_288
  const { writer, runtimeDir, worker } = await running(t, { queueBytes })
  const gate = holdTransport(t, worker)
  const first = 'x'.repeat(2_000)
  assert.equal(writer.admit(row(2), [output(first)]), true)
  const draining = writer.flush()
  await gate.started
  const reserved = writer.health().queued_bytes
  assert.ok(reserved > queueBytes / 2 && reserved <= queueBytes)
  const last = 4_098
  for (let i = 3; i <= last; i++) assert.equal(writer.admit(row(i), [output(first)]), false)
  await new Promise<void>(resolve => setImmediate(resolve))
  const blocked = writer.health()
  assert.equal(blocked.queued_bytes, reserved)
  assert.equal(blocked.observed_sequence, last)
  assert.equal(blocked.committed_sequence, 1)
  assert.equal(blocked.dropped_observations, last - 2)
  assert.equal(blocked.error_code, 'queue_full')
  // At most the admitted batch, a flush request and a coalesced gap.
  assert.ok(gate.pending.length <= 3)
  gate.release()
  await draining
  await writer.flush()
  assert.equal(writer.health().queued_bytes, 0)
  // No later admission can be needed to make a dropped tail visible.
  const cut = await readRhObservationManifest(runtimeDir, incarnation)
  assert.equal(cut.watermark.sequence, last)
  assert.equal(cut.watermark.content_sequence, 2)
  assert.deepEqual(cut.coverage, [{ kind: 'known_loss', reason: 'queue_full', from_sequence: 3, to_sequence: last }])
  const tail = 'continued π🙂'
  assert.equal(writer.admit(row(last + 1), [output(tail, Buffer.byteLength(first))]), true)
  await writer.close()
  const { manifest, observations } = await readRhObservationRows(runtimeDir, incarnation)
  assert.equal(manifest.clean_shutdown, true)
  assert.equal(manifest.watermark.sequence, last + 1)
  assert.equal(manifest.watermark.content_sequence, last + 1)
  assert.deepEqual(manifest.coverage, cut.coverage)
  assert.deepEqual(observations.map(r => r.sequence), [1, 2, last + 1])
  assert.equal((await readRhObservationContent(runtimeDir, observations[1].content[0])).text, first)
  assert.equal((await readRhObservationContent(runtimeDir, observations[2].content[0])).text, tail)
  assert.equal(writer.health().dropped_observations, last - 2)
})

test('overlapping flushes and close include the later accepted tail and handshake', async t => {
  const { writer, runtimeDir, worker } = await running(t, { pageBytes: 16 })
  const gate = holdTransport(t, worker)
  assert.equal(writer.admit(row(2), [output('open')]), true)
  const earlier = writer.flush()
  await gate.started
  assert.equal(writer.recordCodexVersion('fixture-version'), true)
  assert.equal(writer.recordCodexVersion('conflicting-version'), false)
  const tail = '€🙂'.repeat(55)
  assert.equal(writer.admit(row(3), [output(tail, 4)]), true)
  const later = writer.flush()
  const closing = writer.close()
  gate.release()
  await Promise.all([earlier, later, closing])
  const { manifest, observations } = await readRhObservationRows(runtimeDir, incarnation)
  assert.equal(manifest.clean_shutdown, true)
  assert.equal(manifest.source.codex_version, 'fixture-version')
  assert.deepEqual(manifest.coverage, [])
  assert.deepEqual(observations.map(r => r.sequence), [1, 2, 3])
  assert.ok(observations[2].content.length > 1)
  let restored = ''
  for (const handle of observations[2].content) restored += (await readRhObservationContent(runtimeDir, handle)).text
  assert.equal(restored, tail)
  assert.equal(writer.health().committed_sequence, 3)
  assert.equal(writer.health().queued_bytes, 0)
  assert.equal(writer.health().state, 'closed')
  assert.equal(writer.admit(row(4)), false)
})

test('publisher cannot acknowledge a write refused by worker disk reserve', async t => {
  const { writer, runtimeDir, updates } = await fixture(t, { diskReserveBytes: Number.MAX_SAFE_INTEGER })
  assert.equal(writer.admit(row(1), [output('not committed')]), true)
  await writer.flush()
  assert.equal(writer.health().state, 'degraded')
  assert.equal(writer.health().error_code, 'disk_reserve')
  assert.equal(writer.health().committed_sequence, 0)
  assert.equal(writer.health().dropped_observations, 1)
  await writer.close()
  assert.ok(updates.every(h => h.committed_sequence === 0))
  const { manifest, observations } = await readRhObservationRows(runtimeDir, incarnation)
  assert.equal(manifest.watermark.sequence, 0)
  assert.equal(manifest.clean_shutdown, false)
  assert.deepEqual(observations, [])
})

test('publisher worker exit settles outstanding flush without claiming a newer cut', async t => {
  const { writer, runtimeDir, worker, updates } = await running(t)
  const gate = holdTransport(t, worker)
  assert.equal(writer.admit(row(2), [output('no reply')]), true)
  const flush = writer.flush()
  await gate.started
  await worker.terminate()
  await flush
  assert.equal(writer.health().state, 'degraded')
  assert.equal(writer.health().error_code, 'write_failed')
  assert.equal(writer.health().committed_sequence, 1)
  await writer.close()
  assert.ok(updates.every(h => h.committed_sequence <= 1))
  const { manifest, observations } = await readRhObservationRows(runtimeDir, incarnation)
  assert.equal(manifest.clean_shutdown, false)
  assert.deepEqual(observations.map(r => r.sequence), [1])
})

test('publisher retention expires old cursors and removes only retired content', async t => {
  const { writer, runtimeDir } = await running(t, { maxSegments: 1 })
  assert.equal(writer.admit(row(2), [output('old')]), true)
  await writer.flush()
  const prior = (await readRhObservationRows(runtimeDir, incarnation)).observations[0].content[0]
  assert.equal((await readRhObservationContent(runtimeDir, prior)).text, 'old')
  assert.equal(writer.admit(row(3), [output('kept', 3)]), true)
  await writer.close()
  const { manifest, observations, expired } = await readRhObservationRows(runtimeDir, incarnation, 1)
  assert.equal(expired, true)
  assert.equal(manifest.clean_shutdown, true)
  assert.equal(manifest.first_available_sequence, 3)
  assert.deepEqual(manifest.coverage, [{ kind: 'cursor_expired', reason: 'diagnostic_retention', from_sequence: 1, to_sequence: 2 }])
  assert.deepEqual(observations.map(r => r.sequence), [3])
  assert.equal((await readRhObservationContent(runtimeDir, observations[0].content[0])).text, 'kept')
  await assert.rejects(readRhObservationContent(runtimeDir, prior))
})
