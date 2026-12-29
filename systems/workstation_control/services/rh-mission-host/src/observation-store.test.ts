import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { Worker } from 'node:worker_threads'

import {
  RhObservationStore,
  readRhObservationContent,
  readRhObservationManifest,
  readRhObservationRows,
  rhObservationContentFile,
  type RhObservationStoreContent,
  type RhObservationStoreInput,
  type RhObservationStoreLimits,
} from './observation-store.js'

const contentId = createHash('sha256').update('native-thread/native-item/output').digest('hex')

function observation(incarnation: string, sequence: number): RhObservationStoreInput {
  return {
    incarnation, sequence, received_at: new Date().toISOString(), source_time: null,
    kind: 'command', phase: 'received', source_method: 'item/commandExecution/outputDelta',
    identity: { mission_id: 'mission-test', epoch_id: 'epoch-test', root_thread_id: 'root',
      thread_id: 'worker', turn_id: 'turn', item_id: 'item', operation_id: 'item', parent_thread_id: 'root' },
    summary: 'Command output received', details: { status: 'running', output_mode: 'streaming' },
    caused_by: null,
  }
}

function content(text: string, start = 0, complete = false): RhObservationStoreContent {
  return { content_id: contentId, field: 'output', text, update_mode: 'append', start_byte: start, complete }
}

async function runtime(t: test.TestContext): Promise<string> {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-observation-store-'))
  await fs.promises.chmod(directory, 0o700)
  t.after(async () => { await fs.promises.rm(directory, { recursive: true, force: true }) })
  return directory
}

function store(runtimeDir: string, incarnation = 'incarnation-one', limits: Partial<RhObservationStoreLimits> = {}): RhObservationStore {
  return new RhObservationStore({ runtimeDir, incarnation,
    selection: { mission_id: 'mission-test', epoch_id: null, root_thread_id: null, incarnation },
    source: { host_id: 'fixture', release_sha: null, selected_release_sha: null, bound_release_sha: null,
      codex_version: 'fixture', boot_id: 'fixture-boot', invocation_id: incarnation, origin: 'live' },
    limits: { diskReserveBytes: 0, flushMilliseconds: 60_000, ...limits },
  })
}

test('committed growing UTF-8 content is readable during execution and revisions retain exact ranges', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'live', { pageBytes: 12 })
  t.after(() => writer.close())
  assert.equal(writer.admit(observation('live', 1), [content('first €🙂 output')]), true)
  await writer.flush()
  const first = await readRhObservationRows(directory, 'live')
  assert.equal(first.manifest.clean_shutdown, false)
  assert.equal(first.manifest.watermark.sequence, 1)
  assert.equal(first.observations.length, 1)
  assert.ok(first.observations[0].content.length > 1)
  let reconstructed = ''
  for (const handle of first.observations[0].content) {
    assert.equal(handle.complete, false)
    let offset = handle.start_byte
    do {
      const page = await readRhObservationContent(directory, handle, offset, 4)
      reconstructed += page.text
      assert.ok(page.next_offset > offset || page.next_offset === handle.end_byte)
      offset = page.next_offset
    } while (offset < handle.end_byte)
  }
  assert.equal(reconstructed, 'first €🙂 output')
  const size = Buffer.byteLength(reconstructed)
  assert.equal(writer.admit(observation('live', 2), [content(' / still running', size)]), true)
  await writer.flush()
  const second = await readRhObservationRows(directory, 'live', 1)
  assert.equal(second.observations[0].content[0].start_byte, size)
  assert.equal(second.observations[0].content[0].revision, 2)
  assert.deepEqual((await readRhObservationRows(directory, 'live', 0, 1)).observations, first.observations)
  assert.deepEqual(JSON.parse(await fs.promises.readFile(path.join(directory, 'observations/current.json'), 'utf8')),
    { schema_version: 'rh_observation.v1', incarnation: 'live' })
  await writer.close()
  assert.equal((await readRhObservationManifest(directory, 'live')).clean_shutdown, true)
})

test('large source output is fully available through finite immutable content chunks', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'large')
  t.after(() => writer.close())
  const text = 'output €🙂\n'.repeat(350_000)
  assert.ok(Buffer.byteLength(text) > 4 * 1024 * 1024)
  assert.equal(writer.admit(observation('large', 1), [content(text)]), true)
  await writer.flush()
  const { observations } = await readRhObservationRows(directory, 'large')
  let restored = ''
  for (const handle of observations[0].content) {
    assert.ok(handle.end_byte - handle.start_byte <= 512 * 1024)
    restored += (await readRhObservationContent(directory, handle)).text
  }
  assert.equal(restored, text)
  assert.equal(writer.health().queued_bytes, 0)
})

test('slow sink retains in-flight reservation, drops bounded admissions and allows later work', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'slow', { queueBytes: 10_000 })
  t.after(() => writer.close())
  await writer.flush()
  const original = fs.promises.rename.bind(fs.promises)
  let release!: () => void
  let entered!: () => void
  const gate = new Promise<void>((resolve) => { release = resolve })
  const blocked = new Promise<void>((resolve) => { entered = resolve })
  let held = false
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    if (!held && String(destination).includes('segment.')) { held = true; entered(); await gate }
    return original(source, destination)
  })
  assert.equal(writer.admit(observation('slow', 1), [content('x'.repeat(1000))]), true)
  const flushing = writer.flush()
  await blocked
  assert.ok(writer.health().queued_bytes > 0)
  assert.equal(writer.admit(observation('slow', 2), [content('x'.repeat(3000))]), false)
  assert.ok(writer.health().queued_bytes <= 10_000)
  release()
  await flushing
  mock.mock.restore()
  assert.equal(writer.admit(observation('slow', 3), [content('ok', 1000)]), true)
  await writer.flush()
  const { manifest, observations } = await readRhObservationRows(directory, 'slow')
  assert.deepEqual(observations.map((entry) => entry.sequence), [1, 3])
  assert.ok(manifest.coverage.some((gap) => gap.reason === 'queue_full' && gap.from_sequence === 2 && gap.to_sequence === 2))
})

for (const failCleanup of [false, true]) {
  test(`a committed batch frees admission space before segment retirement ${failCleanup ? 'fails' : 'succeeds'}`, async (t) => {
    const directory = await runtime(t)
    const writer = store(directory, 'retiring', { queueBytes: 10_000, maxSegments: 1 })
    t.after(() => writer.close())
    assert.equal(writer.admit(observation('retiring', 1)), true)
    await writer.flush()
    assert.equal(writer.admit(observation('retiring', 2), [content('x'.repeat(1000))]), true)
    const reserved = writer.health().queued_bytes
    assert.ok(2 * reserved > writer.limits.queueBytes)

    const unlink = fs.promises.unlink.bind(fs.promises)
    let atRetirement = writer.health()
    let admitted = false
    const mock = t.mock.method(fs.promises, 'unlink', async (file: fs.PathLike) => {
      if (path.basename(String(file)) === 'segment.1.1.jsonl') {
        atRetirement = writer.health()
        admitted = writer.admit(observation('retiring', 3), [content('y'.repeat(1000), 1000)])
        if (failCleanup) throw new Error('fixture retirement failure')
      }
      return unlink(file)
    })
    await writer.flush()
    mock.mock.restore()
    assert.equal(atRetirement.committed_sequence, 2)
    assert.equal(atRetirement.queued_bytes, 0)
    assert.equal(admitted, true)
    assert.equal(writer.health().error_code, failCleanup ? 'write_failed' : null)
    assert.equal(writer.health().queued_bytes, reserved)
    assert.deepEqual((await readRhObservationRows(directory, 'retiring')).observations.map((row) => row.sequence), [2])

    await writer.flush()
    assert.equal(writer.health().queued_bytes, 0)
    assert.equal(writer.health().dropped_observations, 0)
    const { manifest, observations } = await readRhObservationRows(directory, 'retiring')
    assert.deepEqual(manifest.coverage.map((gap) => gap.kind), ['cursor_expired'])
    assert.deepEqual(observations.map((row) => row.sequence), [3])
    assert.equal((await readRhObservationContent(directory, observations[0].content[0])).text, 'y'.repeat(1000))
  })
}

const backlogText = 'x'.repeat(18_000)

async function backlog(directory: string, incarnation: string, sequences = [1, 2, 3, 4]): Promise<RhObservationStore> {
  const writer = store(directory, incarnation, { queueBytes: 256 * 1024 })
  await writer.flush()
  // Four ~58 KiB receipts fit. The first two publish individually, the last
  // two together. A fifth fits only after one prefix has settled.
  for (const sequence of sequences) {
    assert.equal(writer.admit(observation(incarnation, sequence), [content(backlogText, (sequence - 1) * backlogText.length)]), true)
  }
  return writer
}

test('backlog publishes exact prefixes while later arrivals retain their own flush horizon', async (t) => {
  const directory = await runtime(t)
  const writer = await backlog(directory, 'prefix', [1, 3, 4, 5])
  const full = writer.health().queued_bytes
  const rename = fs.promises.rename.bind(fs.promises)
  const attempts: [number, boolean][] = []
  const cuts: [number, number, (number | null)[]][] = []
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    const file = path.basename(String(destination))
    if (file === 'segment.1.1.jsonl' || file === 'segment.3.3.jsonl') {
      const sequence = file === 'segment.1.1.jsonl' ? 6 : 7
      attempts.push([writer.health().queued_bytes,
        writer.admit(observation('prefix', sequence), [content(backlogText, (sequence - 1) * backlogText.length)])])
    }
    await rename(source, destination)
    if (file === 'manifest.json') {
      const { watermark, coverage } = await readRhObservationManifest(directory, 'prefix')
      cuts.push([watermark.sequence, watermark.content_sequence, coverage.map((gap) => gap.to_sequence)])
    }
  })
  await writer.flush()
  mock.mock.restore()
  assert.deepEqual(attempts, [[full, false], [3 * full / 4, true]])
  assert.deepEqual(cuts, [[2, 1, [2]], [3, 3, [2]], [5, 5, [2]]])
  assert.equal(writer.health().queued_bytes, full / 4)
  assert.equal(writer.health().observed_sequence, 7)
  await writer.close()
  const { observations, manifest } = await readRhObservationRows(directory, 'prefix')
  assert.deepEqual(observations.map((row) => row.sequence), [1, 3, 4, 5, 7])
  assert.deepEqual(manifest.coverage.map((gap) => [gap.reason, gap.from_sequence, gap.to_sequence]),
    [['producer_sequence_gap', 2, 2], ['queue_full', 6, 6]])
  assert.equal(manifest.clean_shutdown, true)
  assert.equal(writer.health().queued_bytes, 0)
  assert.equal(writer.health().dropped_observations, 2)
})

test('close after a failed middle prefix preserves the published cut and drains only the untouched tail', async (t) => {
  const directory = await runtime(t)
  const writer = await backlog(directory, 'prefix-fail')
  const rename = fs.promises.rename.bind(fs.promises)
  const files: string[] = []
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    const file = path.basename(String(destination))
    if (file.startsWith('segment.')) files.push(file)
    if (file === 'segment.2.2.jsonl') throw new Error('fixture write failed')
    await rename(source, destination)
  })
  await writer.close()
  mock.mock.restore()
  assert.deepEqual(files, ['segment.1.1.jsonl', 'segment.2.2.jsonl', 'segment.3.4.jsonl'])
  const { manifest, observations } = await readRhObservationRows(directory, 'prefix-fail')
  assert.deepEqual(observations.map((row) => row.sequence), [1, 3, 4])
  assert.deepEqual(manifest.coverage.map((gap) => [gap.reason, gap.from_sequence, gap.to_sequence]), [['write_failed', 2, 2]])
  assert.equal(manifest.clean_shutdown, true)
  assert.equal(writer.health().queued_bytes, 0)
  assert.equal(writer.health().dropped_observations, 1)
  for (const row of observations) assert.equal((await readRhObservationContent(directory, row.content[0])).text, backlogText)
})

test('backlog reserve checks include still queued receipts and isolate a failed prefix', async (t) => {
  const directory = await runtime(t)
  const writer = await backlog(directory, 'prefix-disk')
  const full = writer.health().queued_bytes
  const statfs = fs.promises.statfs.bind(fs.promises)
  const mock = t.mock.method(fs.promises, 'statfs', async (...args: Parameters<typeof fs.promises.statfs>) =>
    ({ ...(await statfs(...args)), bsize: 1, bavail: full - 1 }))
  await writer.flush()
  mock.mock.restore()
  assert.equal(writer.health().error_code, 'disk_reserve')
  assert.equal(writer.health().committed_sequence, 0)
  assert.equal(writer.health().queued_bytes, 3 * full / 4)
  await writer.close()
  const { manifest, observations } = await readRhObservationRows(directory, 'prefix-disk')
  assert.deepEqual(observations.map((row) => row.sequence), [2, 3, 4])
  assert.deepEqual(manifest.coverage.map((gap) => [gap.reason, gap.from_sequence, gap.to_sequence]), [['disk_reserve', 1, 1]])
})

test('receipts larger than the prefix target stay atomic through repeated retirement', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'prefix-retire', { queueBytes: 512 * 1024, maxSegments: 1 })
  let offset = 0
  for (const sequence of [1, 2, 3, 4]) {
    const text = 'y'.repeat(sequence === 1 ? 80_000 : 24_000)
    assert.equal(writer.admit(observation('prefix-retire', sequence), [content(text, offset)]), true)
    offset += text.length
  }
  await writer.close()
  const { manifest, observations } = await readRhObservationRows(directory, 'prefix-retire')
  assert.deepEqual(observations.map((row) => row.sequence), [4])
  assert.deepEqual(manifest.coverage.map((gap) => [gap.kind, gap.from_sequence, gap.to_sequence]), [['cursor_expired', 1, 3]])
  assert.equal((await readRhObservationContent(directory, observations[0].content[0])).text, 'y'.repeat(24_000))
  assert.equal(writer.health().dropped_observations, 0)
  const names = await fs.promises.readdir(path.join(directory, 'observations', 'prefix-retire'))
  assert.deepEqual(names.sort(), [rhObservationContentFile(observations[0].content[0]), 'manifest.json', 'segment.4.4.jsonl'])
})

test('ambiguous middle prefix blocks later publication until readback succeeds', async (t) => {
  const directory = await runtime(t)
  const writer = await backlog(directory, 'prefix-uncertain')
  const full = writer.health().queued_bytes
  const rename = fs.promises.rename.bind(fs.promises)
  const lstat = fs.promises.lstat.bind(fs.promises)
  let manifests = 0
  const renameMock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    await rename(source, destination)
    if (String(destination).endsWith('manifest.json') && ++manifests === 2) throw new Error('fixture after rename')
  })
  const statMock = t.mock.method(fs.promises, 'lstat', async (...args: Parameters<typeof fs.promises.lstat>) => {
    if (manifests === 2 && String(args[0]).endsWith('manifest.json')) throw Object.assign(new Error('fixture unavailable'), { code: 'EIO' })
    return lstat(...args)
  })
  await writer.flush()
  await writer.flush()
  assert.equal(manifests, 2)
  assert.equal(writer.health().committed_sequence, 1)
  assert.equal(writer.health().queued_bytes, full / 2)
  renameMock.mock.restore()
  statMock.mock.restore()
  assert.equal((await readRhObservationManifest(directory, 'prefix-uncertain')).watermark.sequence, 2)
  await writer.close()
  const { manifest, observations } = await readRhObservationRows(directory, 'prefix-uncertain')
  assert.deepEqual(observations.map((row) => row.sequence), [1, 2, 3, 4])
  assert.equal(manifest.clean_shutdown, true)
  assert.equal(writer.health().dropped_observations, 0)
  assert.equal(writer.health().queued_bytes, 0)
  assert.equal((await readRhObservationContent(directory, observations[1].content[0])).text, backlogText)
})

test('a single page worker transfers each UTF-8 allocation once and closes after pending publication', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'page-transfer', { pageBytes: 17 })
  const text = '🙂αΩ'.repeat(45)
  const send = Worker.prototype.postMessage
  const workers = new Set<Worker>()
  const transfers: [number, number, boolean][] = []
  t.mock.method(Worker.prototype, 'postMessage', function (this: Worker, ...args: Parameters<Worker['postMessage']>) {
    const { pages } = args[0] as { pages: { chunk: Uint8Array }[] }
    const size = pages[0].chunk.buffer.byteLength
    workers.add(this)
    send.apply(this, args)
    transfers.push([size, Array.isArray(args[1]) ? args[1].length : 0, pages.every(({ chunk }) => chunk.byteLength === 0)])
  })
  assert.equal(writer.admit(observation('page-transfer', 1), [content(text)]), true)
  await writer.flush()
  assert.equal(writer.admit(observation('page-transfer', 2), [content(text, Buffer.byteLength(text))]), true)
  const writing = writer.flush()
  await Promise.all([writing, writer.close()])
  assert.equal(workers.size, 1)
  assert.equal([...workers][0].threadId, -1)
  assert.deepEqual(transfers, [[Buffer.byteLength(text), 1, true], [Buffer.byteLength(text), 1, true]])
  assert.equal(writer.health().queued_bytes, 0)
  const { manifest, observations } = await readRhObservationRows(directory, 'page-transfer')
  assert.equal(manifest.clean_shutdown, true)
  assert.deepEqual(observations.map((row) => row.sequence), [1, 2])
  for (const row of observations) {
    let restored = ''
    for (const handle of row.content) restored += (await readRhObservationContent(directory, handle)).text
    assert.equal(restored, text)
  }
})

for (const fault of ['collision', 'lost-reply', 'directory-sync'] as const) {
  test('page worker rollback and recovery after ' + fault, { skip: fault === 'directory-sync' && process.platform === 'win32' }, async (t) => {
    const directory = await runtime(t)
    const writer = store(directory, 'page-failure')
    await writer.flush()
    const files = path.join(directory, 'observations/page-failure')
    const collision = 'content.' + contentId + '.5.16-20.txt'
    const retained = ['manifest.json']
    const send = Worker.prototype.postMessage
    const open = fs.promises.open.bind(fs.promises)
    const workers = new Set<Worker>()
    let lost = false
    let failedSync = false
    if (fault === 'collision') {
      await fs.promises.writeFile(path.join(files, collision), 'existing', { mode: 0o600 })
      retained.push(collision)
    }
    t.mock.method(Worker.prototype, 'postMessage', function (this: Worker, ...args: Parameters<Worker['postMessage']>) {
      workers.add(this)
      if (fault === 'lost-reply' && !lost) {
        // The actual worker finishes every page but exits before the publisher
        // receives its result. Only acknowledged renames may be rolled back.
        this.removeAllListeners('message')
        this.once('message', () => { lost = true; void this.terminate() })
      }
      send.apply(this, args)
    })
    t.mock.method(fs.promises, 'open', async (...args: Parameters<typeof fs.promises.open>) => {
      const file = await open(...args)
      if (fault === 'directory-sync' && !failedSync && String(args[0]) === files) {
        t.mock.method(file, 'sync', async () => { failedSync = true; throw new Error('fixture directory sync failed') })
      }
      return file
    })
    const offer = (start: number) => {
      for (let sequence = start; sequence < start + 20; sequence += 1) {
        assert.equal(writer.admit(observation('page-failure', sequence), [content('data', 4 * (sequence - 1))]), true)
      }
    }
    offer(1)
    await writer.flush()
    assert.equal(workers.size, 1)
    assert.equal(lost, fault === 'lost-reply')
    assert.equal(failedSync, fault === 'directory-sync')
    assert.equal(writer.health().error_code, fault === 'collision' ? 'unsafe_path' : 'write_failed')
    assert.equal(writer.health().committed_sequence, 0)
    assert.equal(writer.health().dropped_observations, 20)
    assert.equal(writer.health().queued_bytes, 0)
    assert.deepEqual((await fs.promises.readdir(files)).sort(), retained.sort())
    if (fault === 'collision') assert.equal(await fs.promises.readFile(path.join(files, collision), 'utf8'), 'existing')
    offer(21)
    await writer.close()
    assert.equal(workers.size, fault === 'lost-reply' ? 2 : 1)
    const { manifest, observations } = await readRhObservationRows(directory, 'page-failure')
    assert.equal(manifest.clean_shutdown, true)
    assert.equal(manifest.watermark.sequence, 40)
    assert.deepEqual(manifest.coverage.map((gap) => [gap.from_sequence, gap.to_sequence]), [[1, 20]])
    assert.deepEqual(observations.map((row) => row.sequence), Array.from({ length: 20 }, (_, i) => i + 21))
    assert.equal((await readRhObservationContent(directory, observations[0].content[0])).text, 'data')
  })
}

test('close waits for a queued cut taken by another flush waiter', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'waiters')
  await writer.flush()
  const rename = fs.promises.rename.bind(fs.promises)
  let release!: () => void
  let entering!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const delayed = new Promise<void>(resolve => { entering = resolve })
  const published: [number, boolean][] = []
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    if (String(destination).endsWith('segment.1.1.jsonl')) { entering(); await gate }
    if (String(destination).endsWith('manifest.json')) {
      const manifest = JSON.parse(await fs.promises.readFile(source, 'utf8'))
      published.push([manifest.watermark.sequence, manifest.clean_shutdown])
    }
    await rename(source, destination)
  })
  writer.admit(observation('waiters', 1))
  const first = writer.flush()
  await delayed
  writer.admit(observation('waiters', 2), [content('last')])
  const second = writer.flush()
  const closing = writer.close()
  release()
  await Promise.all([first, second, closing])
  mock.mock.restore()
  assert.deepEqual(published, [[1, false], [2, false], [2, true]])
  const { manifest, observations } = await readRhObservationRows(directory, 'waiters')
  assert.ok(manifest.clean_shutdown)
  assert.equal(observations.length, 2)
  assert.equal((await readRhObservationContent(directory, observations[1].content[0])).text, 'last')
})

test('a failed page waits for the other writes before rollback and a subsequent cut', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'overlap')
  t.after(() => writer.close())
  await writer.flush()
  const files = path.join(directory, 'observations/overlap')
  const rename = fs.promises.rename.bind(fs.promises)
  let release!: () => void
  let entering!: () => void
  let failing!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const delayed = new Promise<void>(resolve => { entering = resolve })
  const failed = new Promise<void>(resolve => { failing = resolve })
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    const file = path.basename(String(destination))
    if (file === `content.${contentId}.1.0-4.txt`) { entering(); await gate }
    if (file === `content.${contentId}.2.4-8.txt`) {
      failing()
      throw Object.assign(new Error('write failed'), { code: 'ENOSPC' })
    }
    return rename(source, destination)
  })
  writer.admit(observation('overlap', 1), [content('late')])
  writer.admit(observation('overlap', 2), [content('lost', 4)])
  const reserved = writer.health().queued_bytes
  const flushing = writer.flush()
  let timer: NodeJS.Timeout | undefined
  try {
    await Promise.race([Promise.all([delayed, failed]), new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error('page writes did not overlap')), 5000)
    })])
    assert.equal((await readRhObservationManifest(directory, 'overlap')).watermark.sequence, 0)
    assert.equal(writer.health().queued_bytes, reserved)
    assert.equal(writer.health().dropped_observations, 0)
  } finally {
    clearTimeout(timer)
    release()
    await flushing
    mock.mock.restore()
  }
  assert.deepEqual(await fs.promises.readdir(files), ['manifest.json'])
  assert.equal(writer.health().queued_bytes, 0)
  assert.equal(writer.health().dropped_observations, 2)
  assert.equal(writer.admit(observation('overlap', 3), [content('safe', 8)]), true)
  await writer.flush()
  const { manifest, observations } = await readRhObservationRows(directory, 'overlap')
  assert.deepEqual(manifest.coverage, [{ kind: 'known_loss', reason: 'write_failed', from_sequence: 1, to_sequence: 2 }])
  assert.deepEqual(observations.map(row => row.sequence), [3])
  assert.equal((await readRhObservationContent(directory, observations[0].content[0])).text, 'safe')
})

test('rollback preserves a colliding immutable file it did not publish', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'collision')
  t.after(() => writer.close())
  await writer.flush()
  const files = path.join(directory, 'observations/collision')
  const existing = `content.${contentId}.2.4-8.txt`
  await fs.promises.writeFile(path.join(files, existing), 'original', { mode: 0o600 })
  writer.admit(observation('collision', 1), [content('page')])
  writer.admit(observation('collision', 2), [content('next', 4)])
  await writer.flush()
  assert.equal(writer.health().error_code, 'unsafe_path')
  assert.deepEqual((await fs.promises.readdir(files)).sort(), [existing, 'manifest.json'])
  assert.equal(await fs.promises.readFile(path.join(files, existing), 'utf8'), 'original')
  assert.equal((await readRhObservationManifest(directory, 'collision')).watermark.sequence, 0)
})

for (const failBarrier of [false, true]) {
  test(`the Linux directory sync shared by all pages and their segment ${failBarrier ? 'fails before publication' : 'precedes publication'}`,
    { skip: process.platform !== 'linux' }, async (t) => {
      const directory = await runtime(t)
      const writer = store(directory, 'barrier')
      t.after(() => writer.close())
      await writer.flush()
      const files = path.join(directory, 'observations/barrier')
      const open = fs.promises.open.bind(fs.promises)
      const rename = fs.promises.rename.bind(fs.promises)
      const order: string[] = []
      const handles = t.mock.method(fs.promises, 'open', async (...args: Parameters<typeof fs.promises.open>) => {
        const handle = await open(...args)
        const name = String(args[0])
        const sync = handle.sync.bind(handle)
        t.mock.method(handle, 'sync', async () => {
          if (name === files && failBarrier) { order.push('barrier failed'); throw new Error('fixture sync failure') }
          await sync()
          order.push(name === files ? 'directory' : 'synced ' + path.basename(name).split('.')[1])
        })
        return handle
      })
      const renames = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
        await rename(source, destination)
        order.push('renamed ' + path.basename(String(destination)).split('.')[0])
      })
      writer.admit(observation('barrier', 1), [content('first')])
      writer.admit(observation('barrier', 2), [content('second', 5)])
      await writer.flush()
      handles.mock.restore()
      renames.mock.restore()
      assert.deepEqual(order.slice(0, 4).sort(), ['renamed content', 'renamed content', 'synced content', 'synced content'])
      assert.deepEqual(order.slice(4), ['synced segment', 'renamed segment',
        ...failBarrier ? ['barrier failed'] : ['directory', 'synced manifest', 'renamed manifest', 'directory']])
      const { manifest, observations } = await readRhObservationRows(directory, 'barrier')
      assert.equal(manifest.watermark.sequence, failBarrier ? 0 : 2)
      assert.equal(observations.length, failBarrier ? 0 : 2)
      if (failBarrier) {
        assert.equal(writer.health().dropped_observations, 2)
        assert.deepEqual(await fs.promises.readdir(files), ['manifest.json'])
      } else {
        assert.equal((await readRhObservationContent(directory, observations[1].content[0])).text, 'second')
      }
    })
}

test('failed publication preserves old cut and reports exact loss, without admitting orphan content', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'failure')
  t.after(() => writer.close())
  assert.equal(writer.admit(observation('failure', 1), [content('retained')]), true)
  await writer.flush()
  const original = fs.promises.rename.bind(fs.promises)
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    if (String(destination).endsWith('manifest.json')) throw Object.assign(new Error('fixture'), { code: 'ENOSPC' })
    return original(source, destination)
  })
  writer.admit(observation('failure', 2), [content('not committed', 8)])
  await writer.flush()
  assert.equal(writer.health().state, 'degraded')
  assert.deepEqual((await readRhObservationRows(directory, 'failure')).observations.map((entry) => entry.sequence), [1])
  mock.mock.restore()
  await writer.flush()
  const manifest = await readRhObservationManifest(directory, 'failure')
  assert.equal(manifest.watermark.sequence, 2)
  assert.ok(manifest.coverage.some((gap) => gap.from_sequence === 2 && gap.to_sequence === 2 && gap.kind === 'known_loss'))
  assert.equal((await fs.promises.readdir(path.join(directory, 'observations/failure'))).some((file) => file.includes(`.${2}.`)), false)
})

test('failure after manifest rename never removes now-committed bytes or invents data loss', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'renamed')
  t.after(() => writer.close())
  await writer.flush()
  const original = fs.promises.rename.bind(fs.promises)
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    await original(source, destination)
    if (String(destination).endsWith('manifest.json')) throw new Error('fixture after rename')
  })
  writer.admit(observation('renamed', 1), [content('committed')])
  await writer.flush()
  mock.mock.restore()
  const { manifest, observations } = await readRhObservationRows(directory, 'renamed')
  assert.equal(observations.length, 1)
  assert.equal((await readRhObservationContent(directory, observations[0].content[0])).text, 'committed')
  assert.equal(manifest.coverage.some((gap) => gap.kind === 'known_loss'), false)
  assert.equal(writer.health().dropped_observations, 0)
})

test('indeterminate manifest readback preserves possibly committed files until recovery', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'uncertain')
  t.after(() => writer.close())
  await writer.flush()
  const rename = fs.promises.rename.bind(fs.promises)
  const lstat = fs.promises.lstat.bind(fs.promises)
  let unavailable = false
  const renameMock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    await rename(source, destination)
    if (String(destination).endsWith('manifest.json')) { unavailable = true; throw new Error('fixture after rename') }
  })
  const statMock = t.mock.method(fs.promises, 'lstat', async (...args: Parameters<typeof fs.promises.lstat>) => {
    if (unavailable && String(args[0]).endsWith('manifest.json')) throw Object.assign(new Error('fixture unavailable'), { code: 'EIO' })
    return lstat(...args)
  })
  writer.admit(observation('uncertain', 1), [content('possibly committed')])
  await writer.flush()
  renameMock.mock.restore()
  statMock.mock.restore()
  const before = await readRhObservationRows(directory, 'uncertain')
  assert.equal((await readRhObservationContent(directory, before.observations[0].content[0])).text, 'possibly committed')
  await writer.flush()
  assert.equal(writer.health().dropped_observations, 0)
  assert.equal((await readRhObservationRows(directory, 'uncertain')).manifest.watermark.sequence, 1)
})

test('size-tier compaction preserves every receipt and exact content handle', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'compacted')
  t.after(() => writer.close())
  let firstHandle
  for (let sequence = 1; sequence <= 65; sequence += 1) {
    writer.admit(observation('compacted', sequence), [content('a', sequence - 1)])
    await writer.flush()
    if (sequence === 1) firstHandle = (await readRhObservationRows(directory, 'compacted')).observations[0].content[0]
  }
  const { manifest, observations } = await readRhObservationRows(directory, 'compacted')
  assert.equal(observations.length, 65)
  assert.deepEqual(observations.map((entry) => entry.sequence), Array.from({ length: 65 }, (_, index) => index + 1))
  assert.equal(manifest.segments.length, 3)
  assert.ok(manifest.segments.some((entry) => entry.level === 1))
  assert.equal((await readRhObservationContent(directory, firstHandle!)).text, 'a')
  assert.equal((await fs.promises.readdir(path.join(directory, 'observations/compacted'))).filter((name) => name.startsWith('segment.')).length, 3)
})

test('readers continue at the changed committed cut when compaction removes their old segment', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'reader-race')
  t.after(() => writer.close())
  for (let sequence = 1; sequence <= 31; sequence += 1) {
    writer.admit(observation('reader-race', sequence), [content('x', sequence - 1)])
    await writer.flush()
  }
  const first = (await readRhObservationRows(directory, 'reader-race')).observations[0].content[0]
  const lstat = fs.promises.lstat.bind(fs.promises)
  let release!: () => void
  let entered!: () => void
  const gate = new Promise<void>((resolve) => { release = resolve })
  const blocked = new Promise<void>((resolve) => { entered = resolve })
  let pendingReaders = 0
  let hold = true
  const mock = t.mock.method(fs.promises, 'lstat', async (...args: Parameters<typeof fs.promises.lstat>) => {
    if (hold && String(args[0]).endsWith('segment.1.1.jsonl')) {
      pendingReaders += 1
      if (pendingReaders === 2) entered()
      await gate
    }
    return lstat(...args)
  })
  const rowRead = readRhObservationRows(directory, 'reader-race')
  const contentRead = readRhObservationContent(directory, first)
  await blocked
  hold = false
  writer.admit(observation('reader-race', 32), [content('x', 31)])
  await writer.flush()
  release()
  assert.equal((await rowRead).observations.length, 32)
  assert.equal((await contentRead).text, 'x')
  mock.mock.restore()
})

test('retention spans restarts and expires cursors without touching model results or unrelated files', async (t) => {
  const directory = await runtime(t)
  const modelResults = path.join(directory, '.rh-mission-owner-results')
  await fs.promises.mkdir(modelResults)
  await fs.promises.writeFile(path.join(modelResults, 'user-owned'), 'unchanged')
  const first = store(directory, 'first', { retainedBytes: 49_152 })
  first.admit(observation('first', 1), [content('one')])
  await first.close()
  const second = store(directory, 'second', { retainedBytes: 49_152 })
  second.admit(observation('second', 1), [content('two')])
  await second.close()
  assert.equal((await readRhObservationRows(directory, 'first')).observations.length, 1)
  const third = store(directory, 'third', { retainedBytes: 49_152 })
  third.admit(observation('third', 1), [content('three')])
  await third.close()
  const expired = await readRhObservationManifest(directory, 'first')
  assert.equal(expired.segments.length, 0)
  assert.ok(expired.coverage.some((gap) => gap.kind === 'cursor_expired'))
  assert.equal((await readRhObservationRows(directory, 'second')).observations.length, 1)
  assert.equal(await fs.promises.readFile(path.join(modelResults, 'user-owned'), 'utf8'), 'unchanged')
})

for (const clean of [true, false]) {
  test(`restart verifies and retires a ${clean ? 'closed' : 'crashed'} predecessor with one read-only worker`, async (t) => {
    const directory = await runtime(t)
    const prior = store(directory, 'prior')
    prior.admit(observation('prior', 1), [content('first')])
    await prior.flush()
    prior.admit(observation('prior', 2), [content('second', 5)])
    if (clean) await prior.close()
    else await prior.flush() // No finalizer in the interrupted process.
    const oldDir = path.join(directory, 'observations/prior')
    const { observations } = await readRhObservationRows(directory, 'prior')
    const firstPage = rhObservationContentFile(observations[0].content[0])
    const residue = ['segment.3.3.jsonl', `content.${contentId}.3.11-14.txt`,
      '.manifest.json.00000000-0000-0000-0000-000000000000.tmp']
    for (const name of [...residue, 'unknown']) await fs.promises.writeFile(path.join(oldDir, name), 'old', { mode: 0o600 })

    const scans: string[] = []
    const readers = new Set<Worker>()
    const send = Worker.prototype.postMessage
    t.mock.method(Worker.prototype, 'postMessage', function (this: Worker, request: { kind: string }) {
      readers.add(this)
      scans.push(request.kind)
      send.call(this, request)
    })
    const unlink = fs.promises.unlink.bind(fs.promises)
    const retirementCuts: number[] = []
    t.mock.method(fs.promises, 'unlink', async (file: fs.PathLike) => {
      if (String(file) === path.join(oldDir, firstPage) || String(file) === path.join(oldDir, 'segment.1.1.jsonl')) {
        retirementCuts.push((await readRhObservationManifest(directory, 'prior')).first_available_sequence)
      }
      return unlink(file)
    })
    const current = store(directory, 'current', { maxSegments: 1 })
    current.admit(observation('current', 1))
    await current.flush()
    current.admit(observation('current', 2))
    await current.close()
    assert.equal(current.health().error_code, null)
    assert.deepEqual(scans, ['residue', 'retired'])
    assert.equal(readers.size, 1)
    assert.equal([...readers][0].threadId, -1)
    assert.deepEqual(retirementCuts, [2, 2])
    const remaining = await readRhObservationManifest(directory, 'prior')
    assert.equal(remaining.clean_shutdown, clean)
    assert.deepEqual(remaining.coverage, [
      { kind: 'cursor_expired', reason: 'diagnostic_retention', from_sequence: 1, to_sequence: 1 },
      ...clean ? [] : [{ kind: 'uncertain_tail', reason: 'prior_process_uncommitted_tail', from_sequence: 3, to_sequence: null }],
    ])
    for (const name of [...residue, firstPage, 'segment.1.1.jsonl']) {
      await assert.rejects(fs.promises.lstat(path.join(oldDir, name)), { code: 'ENOENT' })
    }
    assert.equal((await readRhObservationContent(directory, observations[1].content[0])).text, 'second')
    assert.equal(await fs.promises.readFile(path.join(oldDir, 'unknown'), 'utf8'), 'old')
  })
}

test('an incomplete predecessor audit degrades only diagnostics and retries before deleting residue', async (t) => {
  const directory = await runtime(t)
  const prior = store(directory, 'prior')
  prior.admit(observation('prior', 1), [content('committed')])
  await prior.close()
  const oldDir = path.join(directory, 'observations/prior')
  const oldManifest = await readRhObservationManifest(directory, 'prior')
  const segment = path.join(oldDir, oldManifest.segments[0].file)
  const original = await fs.promises.readFile(segment)
  const orphan = path.join(oldDir, 'segment.2.2.jsonl')
  await fs.promises.writeFile(orphan, 'orphan', { mode: 0o600 })
  const current = store(directory, 'current')
  const interrupted = t.mock.method(Worker.prototype, 'postMessage', function (this: Worker) { void this.terminate() })
  current.admit(observation('current', 1))
  await current.flush()
  interrupted.mock.restore()
  assert.equal(current.health().error_code, 'write_failed')
  assert.equal(current.health().committed_sequence, 1)
  assert.equal(await fs.promises.readFile(orphan, 'utf8'), 'orphan')

  const damaged = Buffer.from(original)
  damaged[0] ^= 1
  await fs.promises.writeFile(segment, damaged)
  current.admit(observation('current', 2))
  await current.flush()
  assert.equal(current.health().error_code, 'write_failed')
  assert.equal(current.health().committed_sequence, 2)
  assert.equal(await fs.promises.readFile(orphan, 'utf8'), 'orphan')
  await fs.promises.writeFile(segment, original)
  const unsafe = path.join(oldDir, `content.${contentId}.2.9-10.txt`)
  await fs.promises.mkdir(unsafe)
  await current.flush()
  assert.equal(current.health().error_code, 'unsafe_path')
  assert.equal(await fs.promises.readFile(orphan, 'utf8'), 'orphan')
  assert.deepEqual(await readRhObservationManifest(directory, 'prior'), oldManifest)
  await fs.promises.rmdir(unsafe)
  current.admit(observation('current', 3))
  await current.close()
  assert.equal(current.health().error_code, null)
  assert.equal(current.health().dropped_observations, 0)
  assert.deepEqual((await readRhObservationRows(directory, 'current')).observations.map(row => row.sequence), [1, 2, 3])
  await assert.rejects(fs.promises.lstat(orphan), { code: 'ENOENT' })
})

test('a visible predecessor retirement still needs a directory barrier before retry cleanup',
  { skip: process.platform !== 'linux' }, async (t) => {
    const directory = await runtime(t)
    const prior = store(directory, 'prior')
    prior.admit(observation('prior', 1), [content('first')])
    await prior.flush()
    prior.admit(observation('prior', 2), [content('second', 5)])
    await prior.close()
    const oldDir = path.join(directory, 'observations/prior')
    const { observations } = await readRhObservationRows(directory, 'prior')
    const page = path.join(oldDir, rhObservationContentFile(observations[0].content[0]))
    const segment = path.join(oldDir, 'segment.1.1.jsonl')
    const open = fs.promises.open.bind(fs.promises)
    const barrier = t.mock.method(fs.promises, 'open', async (...args: Parameters<typeof fs.promises.open>) => {
      const file = await open(...args)
      if (String(args[0]) === oldDir) t.mock.method(file, 'sync', async () => { throw new Error('fixture barrier failure') })
      return file
    })
    const current = store(directory, 'current', { maxSegments: 1 })
    current.admit(observation('current', 1))
    for (let attempt = 0; attempt < 2; attempt++) {
      await current.flush()
      assert.equal(current.health().error_code, 'write_failed')
      assert.equal((await readRhObservationManifest(directory, 'prior')).first_available_sequence, 2)
      assert.equal(await fs.promises.readFile(page, 'utf8'), 'first')
      assert.ok((await fs.promises.lstat(segment)).isFile())
    }
    barrier.mock.restore()
    await current.close()
    assert.equal(current.health().error_code, null)
    for (const file of [page, segment]) await assert.rejects(fs.promises.lstat(file), { code: 'ENOENT' })
    assert.equal((await readRhObservationContent(directory, observations[1].content[0])).text, 'second')
  })

test('disk reserve failure is isolated and recovery can commit subsequent source observations', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'disk')
  t.after(() => writer.close())
  await writer.flush()
  const statfs = fs.promises.statfs.bind(fs.promises)
  const mock = t.mock.method(fs.promises, 'statfs', async (...args: Parameters<typeof fs.promises.statfs>) => ({ ...(await statfs(...args)), bavail: 0 }))
  writer.admit(observation('disk', 1), [content('not stored')])
  await writer.flush()
  assert.equal(writer.health().error_code, 'disk_reserve')
  mock.mock.restore()
  writer.admit(observation('disk', 2), [content('new source', 10)])
  await writer.flush()
  assert.deepEqual((await readRhObservationRows(directory, 'disk')).observations.map((entry) => entry.sequence), [2])
})

test('committed corruption, invalid UTF-8 offsets, forged handles and symlinks fail closed', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'safe')
  writer.admit(observation('safe', 1), [content('€safe')])
  await writer.close()
  const { observations } = await readRhObservationRows(directory, 'safe')
  const handle = observations[0].content[0]
  const reordered = Object.fromEntries(Object.entries(handle).reverse()) as typeof handle
  assert.equal((await readRhObservationContent(directory, reordered)).text, '€safe')
  await assert.rejects(readRhObservationContent(directory, handle, 1))
  await assert.rejects(readRhObservationContent(directory, { ...handle, content_id: '../outside' }))
  const contentPath = path.join(directory, 'observations/safe', rhObservationContentFile(handle))
  await fs.promises.writeFile(contentPath, 'tampered')
  await assert.rejects(readRhObservationContent(directory, handle))
  const outside = path.join(directory, 'outside')
  await fs.promises.writeFile(outside, 'outside bytes')
  await fs.promises.unlink(contentPath)
  try { await fs.promises.symlink(outside, contentPath) } catch (error) {
    if (process.platform !== 'win32' || !['EPERM', 'EACCES'].includes(String((error as NodeJS.ErrnoException).code))) throw error
    t.diagnostic('Windows principal cannot create symlink; Linux no-follow fixture remains required')
    return
  }
  await assert.rejects(readRhObservationContent(directory, handle))
  assert.equal(await fs.promises.readFile(outside, 'utf8'), 'outside bytes')
})

test('chunk-handle expansion is bounded before queue admission', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'small-pages', { pageBytes: 4 })
  t.after(() => writer.close())
  assert.equal(writer.admit(observation('small-pages', 1), [content('x'.repeat(1024 * 1024))]), false)
  assert.equal(writer.health().queued_bytes, 0)
  assert.equal(writer.admit(observation('small-pages', 2), [content('ok')]), true)
  await writer.flush()
  assert.deepEqual((await readRhObservationRows(directory, 'small-pages')).observations.map((row) => row.sequence), [2])
})

test('private observation directory cannot redirect writes to an outside directory', async (t) => {
  const directory = await runtime(t)
  const outside = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-observation-outside-'))
  t.after(() => fs.promises.rm(outside, { recursive: true, force: true }))
  await fs.promises.writeFile(path.join(outside, 'sentinel'), 'unchanged')
  try { await fs.promises.symlink(outside, path.join(directory, 'observations'), process.platform === 'win32' ? 'junction' : 'dir') } catch (error) {
    if (process.platform !== 'win32' || !['EPERM', 'EACCES'].includes(String((error as NodeJS.ErrnoException).code))) throw error
    t.diagnostic('Windows principal cannot create directory link; Linux no-follow fixture remains required')
    return
  }
  const writer = store(directory, 'outside-blocked')
  writer.admit(observation('outside-blocked', 1), [content('must not escape')])
  await writer.close()
  assert.equal(writer.health().error_code, 'unsafe_path')
  assert.deepEqual(await fs.promises.readdir(outside), ['sentinel'])
})

test('restart discards uncommitted residue truthfully and bounds expired incarnation manifests', async (t) => {
  const directory = await runtime(t)
  const first = store(directory, 'old', { maxIncarnations: 2 })
  first.admit(observation('old', 1), [content('committed before crash')])
  await first.flush()
  const oldDirectory = path.join(directory, 'observations/old')
  const orphan = `content.${contentId}.2.22-28.txt`
  await fs.promises.writeFile(path.join(oldDirectory, orphan), 'orphan', { mode: 0o600 })
  const second = store(directory, 'middle', { maxIncarnations: 2 })
  await second.close()
  const recovered = await readRhObservationManifest(directory, 'old')
  assert.equal(recovered.watermark.sequence, 1)
  assert.ok(recovered.coverage.some((gap) => gap.kind === 'uncertain_tail' && gap.from_sequence === 2))
  await assert.rejects(fs.promises.lstat(path.join(oldDirectory, orphan)), { code: 'ENOENT' })
  assert.equal((await readRhObservationRows(directory, 'old')).observations.length, 1)
  const third = store(directory, 'new', { maxIncarnations: 2 })
  await third.close()
  const names = await fs.promises.readdir(path.join(directory, 'observations'))
  assert.equal(names.filter((name) => name !== 'current.json').length, 2)
  // No old-process finalizer runs: the fixture intentionally models a crash.
})

test('worker snapshot requires successful registration and preserves status through retention', async (t) => {
  const directory = await runtime(t)
  const writer = store(directory, 'workers', { maxSegments: 1 })
  t.after(() => writer.close())
  const registration = { ...observation('workers', 1), kind: 'work' as const, phase: 'rejected' as const,
    details: { action: 'registered', child_thread_id: 'worker', status: 'active' } }
  writer.admit(registration)
  await writer.flush()
  assert.equal((await readRhObservationManifest(directory, 'workers')).workers.length, 0)
  writer.admit({ ...registration, sequence: 2, phase: 'processed' })
  await writer.flush()
  const sibling = observation('workers', 3)
  writer.admit({ ...sibling, identity: { ...sibling.identity, epoch_id: 'other-execution',
    root_thread_id: 'other-root', thread_id: 'other-root', parent_thread_id: null } })
  await writer.flush()
  const manifest = await readRhObservationManifest(directory, 'workers')
  assert.equal(manifest.workers[0].thread_id, 'worker')
  assert.equal(manifest.workers[0].epoch_id, 'epoch-test')
  assert.equal(manifest.segments[0].first_sequence, 3)
  assert.ok((await readRhObservationRows(directory, 'workers', 1)).expired)
  writer.admit({ ...registration, sequence: 4, phase: 'processed',
    identity: { ...registration.identity, epoch_id: 'successor-execution' },
    details: { action: 'status', child_thread_id: 'worker', status: 'pending' } })
  await writer.flush()
  const updated = (await readRhObservationManifest(directory, 'workers')).workers[0]
  assert.equal(updated.epoch_id, 'successor-execution')
  assert.equal(updated.status, 'pending')
})

test('native handshake version enriches the committed source once without overwriting observed facts', async (t) => {
  const directory = await runtime(t)
  const writer = new RhObservationStore({ runtimeDir: directory, incarnation: 'handshake',
    selection: { mission_id: 'mission-test', epoch_id: null, root_thread_id: null, incarnation: 'handshake' },
    source: { host_id: 'fixture', release_sha: null, selected_release_sha: null, bound_release_sha: null,
      codex_version: null, boot_id: null, invocation_id: null, origin: 'live' },
    limits: { diskReserveBytes: 0, flushMilliseconds: 60_000 },
  })
  t.after(() => writer.close())
  await writer.flush()
  assert.equal((await readRhObservationManifest(directory, 'handshake')).source.codex_version, null)
  const rename = fs.promises.rename.bind(fs.promises)
  let release!: () => void
  let entered!: () => void
  const gate = new Promise<void>((resolve) => { release = resolve })
  const blocked = new Promise<void>((resolve) => { entered = resolve })
  let held = false
  const mock = t.mock.method(fs.promises, 'rename', async (source: fs.PathLike, destination: fs.PathLike) => {
    if (!held && String(destination).endsWith('manifest.json')) { held = true; entered(); await gate }
    return rename(source, destination)
  })
  writer.admit(observation('handshake', 1))
  const precedingCut = writer.flush()
  await blocked
  assert.equal(writer.recordCodexVersion('0.149.1'), true)
  assert.equal(writer.recordCodexVersion('0.149.1'), true)
  assert.equal(writer.recordCodexVersion('0.150.0'), false)
  writer.admit(observation('handshake', 2))
  release()
  await precedingCut
  mock.mock.restore()
  await writer.flush()
  assert.equal((await readRhObservationManifest(directory, 'handshake')).source.codex_version, '0.149.1')
})
