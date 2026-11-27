import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import test from 'node:test'
import type { JsonObject } from './mission-bridge.js'
import { participantDigest } from './participant-communications.js'
import { requireCurrentStoppedCrashScope, verifyStoppedCrashScope } from './participant-stopped-crash.js'

// The readback covers the original desktop command bytes, protected command
// observations, and PID1 journal. Synthetic metadata cannot stand in for it.
// Select a protected *staging* copy and its digest together to exercise this
// historical evidence, leaving authentic native Sessions and production alone.
const fixture = process.env.RH_STAGING_CRASH_SCOPE
const pin = process.env.RH_STAGING_CRASH_SCOPE_SHA256

test('same-boot service crash and later maintenance closure reproduce the qualified physical observations', {
  skip: !fixture && !pin && 'requires a protected staging copy of the source absence and service-manager evidence',
}, () => {
  assert.match(String(pin), /^[0-9a-f]{64}$/)
  assert.equal(fs.readFileSync('/etc/hostname','utf8').trim(), 'staging.example.invalid')
  assert.ok(fixture && fs.realpathSync(fixture) === fixture)
  const metadata = fs.lstatSync(fixture)
  assert.equal(metadata.uid, 0)
  assert.equal(metadata.mode & 0o022, 0)
  const bytes = fs.readFileSync(fixture)
  assert.equal(createHash('sha256').update(bytes).digest('hex'), pin)
  const original = JSON.parse(bytes.toString('utf8')) as JsonObject
  const proof = verifyStoppedCrashScope(original)
  assert.equal(proof.basis, 'original_service_crash_and_maintenance_scope_closed')
  assert.equal(proof.evidence_sha256, participantDigest(original))
  assert.equal(proof.boot_id, (original.maintenance_before as JsonObject).boot_id)
  assert.notEqual(proof.original_invocation, proof.maintenance_invocation)
  const records = (value: unknown) => value as JsonObject[]
  const record = (value: unknown) => value as JsonObject
  const firstGapRow = (s: JsonObject) => records(record(s.source_gap).observations)[0]!
  const unit = (s: JsonObject) => record(record(s.maintenance_before).unit)
  const events = (s: JsonObject) => records(s.manager_events)
  const changes: Array<(s: JsonObject) => void> = [
    s => { firstGapRow(s).truncated = true },
    s => { firstGapRow(s).command = "printf 'MainPID=0'" },
    s => { records(record(s.source_gap).observations)[1]!.output = 'cgroup exists True pids 0' },
    s => { record(s.source_gap).turn_end = record(s.maintenance_before).observed_at },
    s => { events(s)[0]!.COMMAND = 'ExecStop' },
    s => { events(s)[0]!.EXIT_STATUS = '0' },
    s => { events(s)[3]!.INVOCATION_ID = s.original_invocation },
    s => { (s.journal_invocations as string[]).push('1'.repeat(32)) },
    s => { events(s)[0]!._PID = '2' },
    s => { unit(s).ExecMainStartTimestampMonotonic = 1 },
    s => { s.journal_observed_monotonic_usec = 1 },
    s => { record(s.maintenance_after).unit = {...record(record(s.maintenance_after).unit), MainPID: '1'} },
    s => { const hierarchy = record(record(s.maintenance_before).hierarchy)
      records(records(hierarchy.nodes)[0]!.members)[0]!.start_ticks = 1 },
    s => { const hierarchy = record(record(s.maintenance_before).hierarchy)
      records(records(hierarchy.nodes)[0]!.members)[0]!.effective_caps = '0000000000000080' },
  ]
  for (const change of changes) {
    const value = structuredClone(original)
    change(value)
    assert.throws(() => verifyStoppedCrashScope(value), /stopped_recovery_(crash_)?command_service_scope|stopped_recovery_crash_service_scope/)
  }
})

const liveFixture = process.env.RH_STAGING_LIVE_CRASH_SCOPE
const livePin = process.env.RH_STAGING_LIVE_CRASH_SCOPE_SHA256
test('the original kernel gap and later cleanup bind to the real stopped staging service', {
  skip: !liveFixture && !livePin && 'select real same-boot staging service observations',
}, async () => {
  assert.equal(fs.readFileSync('/etc/hostname', 'utf8').trim(), 'staging.example.invalid')
  assert.ok(liveFixture && fs.realpathSync(liveFixture) === liveFixture && fs.lstatSync(liveFixture).uid === 0)
  const bytes = fs.readFileSync(liveFixture)
  assert.equal(createHash('sha256').update(bytes).digest('hex'), livePin)
  const data = JSON.parse(bytes.toString('utf8')) as JsonObject
  const proof = verifyStoppedCrashScope(data)
  assert.equal(proof.source_gap_observed_by, 'systemd_and_cgroup_v2')
  await requireCurrentStoppedCrashScope(data)
  const source = (s: JsonObject) => (s.source_gap as JsonObject).scope as JsonObject
  for (const bad of [
    (s: JsonObject) => { source(s).hierarchy = {populated: 0, nodes: []} },
    (s: JsonObject) => { source(s).boot_id = '0'.repeat(32) },
    (s: JsonObject) => { source(s).monotonic_usec = (s.maintenance_after as JsonObject).monotonic_usec },
    (s: JsonObject) => { (source(s).unit as JsonObject).MainPID = '15' },
    (s: JsonObject) => { (s.source_gap as JsonObject).release_working_directory = '/tmp/releases/' + '0'.repeat(40) },
  ]) {
    const mutated = structuredClone(data)
    bad(mutated)
    assert.throws(() => verifyStoppedCrashScope(mutated), /stopped_recovery_crash_service_scope_unestablished/)
  }
})
