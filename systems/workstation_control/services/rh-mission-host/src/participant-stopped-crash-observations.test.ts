import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import type { RhObservation } from '../../../packages/codex-remote-core/dist/rh-observation.js'
import type { RhObservationStoreManifest } from './observation-store.js'
import { readCrashMaintenanceObservations } from './participant-stopped-crash-observations.js'
import { writeCrashMaintenanceFixture } from './participant-stopped-crash-observations.fixture.js'

const hash = (bytes: Buffer | string) => createHash('sha256').update(bytes).digest('hex')
async function fixture(t: test.TestContext) {
  const runtime = await fs.mkdtemp(path.join(os.tmpdir(), 'rh-maintenance-observations-'))
  t.after(() => fs.rm(runtime, { force: true, recursive: true }))
  const physical = { boot_id: randomUUID(), original_invocation: 'c'.repeat(32), maintenance_invocation: 'd'.repeat(32) }
  const binding = { mission_id: 'fixture-mission', release_sha: 'a'.repeat(40) }
  const workers = Array.from({ length: 4 }, (_, i) => ({ epoch_id: randomUUID(), thread_id: randomUUID(), goal_set: i < 3 }))
  const input = await writeCrashMaintenanceFixture(runtime, binding, physical, workers)
  const dir = path.join(runtime, 'observations', input.maintenance_incarnation)
  const mf = path.join(dir, 'manifest.json')
  const manifest = JSON.parse(await fs.readFile(mf, 'utf8')) as RhObservationStoreManifest
  const resign = async () => {
    const bytes = JSON.stringify(manifest) + '\n'
    await fs.writeFile(mf, bytes)
    input.maintenance_manifest_sha256 = hash(bytes)
  }
  const read = () => readCrashMaintenanceObservations(runtime, input, binding, physical)
  return { workers, input, manifest, dir, mf, physical, binding, runtime, read, resign }
}

test('actual observation writer binds each root resume and any pre-resume Goal update at an unclean retained cut', async t => {
  const f = await fixture(t)
  f.manifest.clean_shutdown = false
  await f.resign()
  const proofs = await f.read()
  assert.equal(proofs.size, 4)
  const ends = f.manifest.watermark.sequence
  for (const [index, worker] of f.workers.entries()) {
    const p = proofs.get(worker.epoch_id)!
    assert.equal(p.epoch_id, worker.epoch_id)
    assert.equal(p.thread_id, worker.thread_id)
    assert.equal(p.boot_id, f.physical.boot_id)
    assert.equal(p.maintenance_manifest_sha256, f.input.maintenance_manifest_sha256)
    assert.equal(p.committed_sequence, ends)
    assert.equal(p.clean_shutdown, false)
    assert.equal(p.goal_set !== null, index < 3)
  }
  f.manifest.coverage.push({ kind: 'uncertain_tail', reason: 'prior_process_uncommitted_tail', from_sequence: ends + 1, to_sequence: null })
  await f.resign()
  assert.equal((await f.read()).size, 4)
})

test('exact manifest pin, segment custody, selection and invocation exclude changed or incomplete observations', async t => {
  const f = await fixture(t)
  const original = structuredClone(f.manifest), { maintenance_manifest_sha256: pinned } = f.input
  await fs.appendFile(f.mf, ' ')
  await assert.rejects(f.read)
  await f.resign(); assert.equal(f.input.maintenance_manifest_sha256, pinned)
  for (const fn of [
    () => { f.manifest.coverage.push({ kind: 'known_loss', reason: 'gap', from_sequence: 1, to_sequence: 2 }) },
    () => { f.manifest.first_available_sequence++ }, () => { f.manifest.watermark.sequence++ },
    () => { f.manifest.selection.mission_id = 'other' }, () => { f.manifest.source.release_sha = 'b'.repeat(40) },
    () => { f.manifest.source.boot_id = randomUUID() }, () => { f.manifest.source.invocation_id = '0'.repeat(32) },
    () => { f.manifest.segments[0]!.file = '../unowned.jsonl' }, () => { f.manifest.segments[0]!.bytes++ },
    () => { f.manifest.segments[0]!.sha256 = 'a'.repeat(64) },
  ]) {
    Object.assign(f.manifest, structuredClone(original)); fn(); await f.resign()
    await assert.rejects(f.read)
  }
  Object.assign(f.manifest, original); await f.resign()
  const segment = path.join(f.dir, f.manifest.segments[0]!.file)
  await fs.rename(segment, segment + '.moved'); await fs.symlink(segment + '.moved', segment)
  await assert.rejects(f.read)
})

test('even faithfully rehashed rows cannot hide a scientific turn, broken causality or a different root', async t => {
  const f = await fixture(t), seg = f.manifest.segments[0]!
  const file = path.join(f.dir, seg.file)
  const rows = (await fs.readFile(file, 'utf8')).trimEnd().split('\n').map(s => JSON.parse(s) as RhObservation)
  const request = rows.findIndex(row => row.source_method === 'thread/resume' && row.phase === 'received')
  const response = rows.findIndex(row => row.source_method === 'thread/resume' && row.phase === 'processed')
  const corruptions: ((rs: RhObservation[]) => void)[] = [
    rs => { rs[request]!.source_method = 'turn/start' },
    rs => { rs[request]!.identity.turn_id = 'unexpected-turn' },
    rs => { rs[response]!.caused_by!.sequence-- },
    rs => { rs[response]!.identity.thread_id = randomUUID() },
    rs => { rs[response]!.identity.operation_id = 'req-999' },
    rs => { rs[request]!.identity.epoch_id = f.workers[3]!.epoch_id },
    rs => { rs[response]!.incarnation = randomUUID() },
    rs => { rs.splice(request, 1) },
    rs => { rs[response]!.phase = 'rejected' },
  ]
  for (const change of corruptions) {
    const altered = structuredClone(rows); change(altered)
    const bytes = altered.map(x => JSON.stringify(x)).join('\n') + '\n'
    await fs.writeFile(file, bytes); seg.sha256 = hash(bytes); seg.bytes = Buffer.byteLength(bytes)
    await f.resign(); await assert.rejects(f.read)
  }
})
