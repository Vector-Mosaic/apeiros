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

function crossBootFixture(): JsonObject {
  const unitName = 'vector-mosaic-rh-mission.service'
  const cgroupPath = '/system.slice/' + unitName
  const machineId = '11'.repeat(16)
  const originalBoot = '4cd0803399c544c794e156c6a66533b3'
  const bootUuid = 'feedface-6083-47f4-8a57-9f2569ca3766'
  const bootId = bootUuid.replaceAll('-', '')
  const originalInv = 'f19b38bc3e5d4a37b401a40fa8c46306'
  const maintInv = '5d11078709244b5b95d6ff682ef7db70'
  const releaseSha = '0000000000000000000000000000000000000000'
  const rootPerm = { directory: { uid: 0, gid: 0, mode: 0o555 }, procs: { uid: 0, gid: 0, mode: 0o644 }, threads: { uid: 0, gid: 0, mode: 0o644 } }
  const before: JsonObject = {
    phase: 'before',
    machine_id: machineId,
    boot_id: bootUuid,
    monotonic_usec: 20_000_000,
    observed_at: '2026-12-02T14:15:00.000Z',
    principal_uid: 999,
    cgroup_path: cgroupPath,
    migration_permissions: [
      { path: '/', ...rootPerm },
      { path: '/system.slice', ...rootPerm },
      { path: cgroupPath, ...rootPerm },
    ],
    unit: {
      Id: unitName,
      MainPID: '4200',
      ExecMainPID: '4200',
      ExecMainStartTimestampMonotonic: '11500000',
      ActiveState: 'deactivating',
      InvocationID: maintInv,
      ControlGroup: cgroupPath,
      Delegate: 'no',
      User: 'research-user',
      KillMode: 'control-group',
    },
    hierarchy: {
      device: 29,
      inode: 888,
      populated: 1,
      nodes: [{
        path: cgroupPath,
        pids: [4200, 4201],
        members: [
          { pid: 4200, start_ticks: 1150, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath },
          { pid: 4201, start_ticks: 1160, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath },
        ],
      }],
    },
  }
  const after: JsonObject = {
    phase: 'after',
    machine_id: machineId,
    boot_id: bootUuid,
    monotonic_usec: 30_000_000,
    observed_at: '2026-12-02T14:15:10.000Z',
    principal_uid: 999,
    cgroup_path: cgroupPath,
    migration_permissions: [
      { path: '/', ...rootPerm },
      { path: '/system.slice', ...rootPerm },
    ],
    unit: {
      Id: unitName,
      MainPID: '0',
      ExecMainPID: '4200',
      ExecMainStartTimestampMonotonic: '11500000',
      ActiveState: 'failed',
      InvocationID: maintInv,
      ControlGroup: '',
      Delegate: 'no',
      User: 'research-user',
      KillMode: 'control-group',
    },
    hierarchy: null,
  }
  const ev = (boot: string, inv: string, msg: string, mono: number, rt: number, extra: JsonObject = {}): JsonObject => ({
    _BOOT_ID: boot,
    _MACHINE_ID: machineId,
    _PID: '1',
    UNIT: unitName,
    INVOCATION_ID: inv,
    MESSAGE_ID: msg,
    __MONOTONIC_TIMESTAMP: String(mono),
    __REALTIME_TIMESTAMP: String(rt),
    ...extra,
  })
  return {
    schema: 'workstation_control.rh_stopped_crash_scope.v1',
    unit: unitName,
    original_invocation: originalInv,
    original_boot_id: originalBoot,
    original_release_sha: releaseSha,
    original_events: [
      ev(originalBoot, originalInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 1_000_000, 1_796_210_000_000_000, { JOB_TYPE: 'start' }),
      ev(originalBoot, originalInv, '39f53479d3a045ac8e11786248231fbf', 1_500_000, 1_796_210_000_500_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
    ],
    maintenance_before: before,
    maintenance_after: after,
    clock_ticks_per_second: 100,
    machine_id: machineId,
    boot_id: bootId,
    journal_invocations: [maintInv, originalInv],
    manager_events: [
      ev(bootId, maintInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 10_000_000, 1_796_220_000_000_000, { JOB_TYPE: 'start' }),
      ev(bootId, maintInv, '39f53479d3a045ac8e11786248231fbf', 12_000_000, 1_796_220_002_000_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
      ev(bootId, maintInv, 'de5b426a63be47a7b6ac3eaac82e2f6f', 18_000_000, 1_796_220_008_000_000, { JOB_TYPE: 'stop' }),
      ev(bootId, maintInv, '98e322203f7a4ed290d09fe03c09fe15', 22_000_000, 1_796_220_012_000_000, { COMMAND: 'ExecStart', EXIT_CODE: 'killed', EXIT_STATUS: '9' }),
      ev(bootId, maintInv, 'd9b373ed55a64feb8242e02dbe79a49c', 23_000_000, 1_796_220_013_000_000, { UNIT_RESULT: 'signal' }),
      ev(bootId, maintInv, '9d1aaa27d60140bd96365438aad20286', 24_000_000, 1_796_220_014_000_000, { JOB_TYPE: 'stop', JOB_RESULT: 'done' }),
    ],
    journal_observed_monotonic_usec: 31_000_000,
  }
}

test('cross-boot power-loss scope verifies original startup and maintenance closure while rejecting tampering', () => {
  const original = crossBootFixture()
  const proof = verifyStoppedCrashScope(original)
  assert.equal(proof.basis, 'original_service_crash_and_maintenance_scope_closed')
  assert.equal(proof.evidence_sha256, participantDigest(original))
  assert.equal(proof.original_invocation, original.original_invocation)
  assert.equal(proof.original_boot_id, original.original_boot_id)
  assert.equal(proof.source_gap_observed_by, 'kernel_boot_change')
  assert.equal(proof.release_sha, original.original_release_sha)
  assert.equal(proof.boot_id, (original.maintenance_before as JsonObject).boot_id)
  assert.equal(proof.observed_at, (original.maintenance_after as JsonObject).observed_at)

  const records = (value: unknown) => value as JsonObject[]
  const record = (value: unknown) => value as JsonObject
  const mutations: Array<(s: JsonObject) => void> = [
    s => { s.source_gap = { schema: 'workstation_control.crash_original_kernel_gap.v1' } },
    s => { s.original_boot_id = s.boot_id },
    s => { s.original_boot_id = '0'.repeat(32) },
    s => { s.original_release_sha = 'bad' },
    s => { records(s.original_events).pop() },
    s => { records(s.original_events)[1]!.JOB_RESULT = 'failed' },
    s => { records(s.original_events)[0]!._BOOT_ID = s.boot_id },
    s => { records(s.original_events)[1]!.__MONOTONIC_TIMESTAMP = '500000' },
    s => { records(s.original_events)[1]!.__REALTIME_TIMESTAMP = records(s.manager_events)[0]!.__REALTIME_TIMESTAMP },
    s => { records(s.manager_events)[3]!.EXIT_STATUS = '15' },
    s => { records(s.manager_events)[4]!.UNIT_RESULT = 'exit-code' },
    s => { records(s.manager_events)[0]!.INVOCATION_ID = s.original_invocation },
    s => { records(s.manager_events).pop() },
    s => { record(record(s.maintenance_before).unit).ExecMainStartTimestampMonotonic = '13000000' },
    s => { record(s.maintenance_before).monotonic_usec = 17_000_000 },
    s => { record(s.maintenance_before).monotonic_usec = 22_000_000 },
    s => { record(s.maintenance_after).monotonic_usec = 24_000_000 },
    s => { s.journal_observed_monotonic_usec = 29_000_000 },
    s => { records(records(record(record(s.maintenance_before).hierarchy).nodes)[0]!.members)[0]!.start_ticks = 1400 },
    s => { records(records(record(record(s.maintenance_before).hierarchy).nodes)[0]!.members)[1]!.start_ticks = 1100 },
    s => { (s.journal_invocations as string[]).push('cc'.repeat(16)) },
  ]
  for (const mutate of mutations) {
    const copy = structuredClone(original)
    mutate(copy)
    assert.throws(() => verifyStoppedCrashScope(copy), /stopped_recovery_(crash_)?command_service_scope|stopped_recovery_crash_service_scope/)
  }
})

function sameBootForcedStopFixture(gapActiveState: 'inactive' | 'failed' = 'inactive'): JsonObject {
  const unitName = 'vector-mosaic-rh-mission.service'
  const cgroupPath = '/system.slice/' + unitName
  const machineId = '22'.repeat(16)
  const bootUuid = 'feedface-58c3-41a2-9434-d4440b1bf9b0'
  const bootId = bootUuid.replaceAll('-', '')
  const originalInv = 'cf074069442e478ab7435a9a1674ddca'
  const maintInv = 'e0a6619718ac4335a0f2649c637fceaf'
  const releaseSha = '0000000000000000000000000000000000000000'
  const rootPerm = { directory: { uid: 0, gid: 0, mode: 0o555 }, procs: { uid: 0, gid: 0, mode: 0o644 }, threads: { uid: 0, gid: 0, mode: 0o644 } }
  const gap: JsonObject = {
    schema: 'workstation_control.crash_original_kernel_gap.v1',
    release_working_directory: '/example/research-install/rh-mission/releases/' + releaseSha,
    scope: {
      phase: 'after',
      machine_id: machineId,
      boot_id: bootUuid,
      monotonic_usec: 18_063_982_527,
      observed_at: '2026-12-02T19:02:00.000Z',
      principal_uid: 999,
      cgroup_path: cgroupPath,
      migration_permissions: [
        { path: '/', ...rootPerm },
        { path: '/system.slice', ...rootPerm },
      ],
      unit: {
        Id: unitName,
        MainPID: '0',
        ExecMainPID: '0',
        ExecMainStartTimestampMonotonic: '0',
        ActiveState: gapActiveState,
        InvocationID: gapActiveState === 'inactive' ? '' : originalInv,
        ControlGroup: '',
        Delegate: 'no',
        User: 'research-user',
        KillMode: 'control-group',
      },
      hierarchy: null,
    },
  }
  const before: JsonObject = {
    phase: 'before',
    machine_id: machineId,
    boot_id: bootUuid,
    monotonic_usec: 18_160_000_000,
    observed_at: '2026-12-02T19:04:00.000Z',
    principal_uid: 999,
    cgroup_path: cgroupPath,
    migration_permissions: [
      { path: '/', ...rootPerm },
      { path: '/system.slice', ...rootPerm },
      { path: cgroupPath, ...rootPerm },
    ],
    unit: {
      Id: unitName,
      MainPID: '5100',
      ExecMainPID: '5100',
      ExecMainStartTimestampMonotonic: '18149500000',
      ActiveState: 'deactivating',
      InvocationID: maintInv,
      ControlGroup: cgroupPath,
      Delegate: 'no',
      User: 'research-user',
      KillMode: 'control-group',
    },
    hierarchy: {
      device: 29,
      inode: 999,
      populated: 1,
      nodes: [{
        path: cgroupPath,
        pids: [5100, 5101],
        members: [
          { pid: 5100, start_ticks: 1_814_950, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath },
          { pid: 5101, start_ticks: 1_814_960, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath },
        ],
      }],
    },
  }
  const after: JsonObject = {
    phase: 'after',
    machine_id: machineId,
    boot_id: bootUuid,
    monotonic_usec: 18_175_000_000,
    observed_at: '2026-12-02T19:04:15.000Z',
    principal_uid: 999,
    cgroup_path: cgroupPath,
    migration_permissions: [
      { path: '/', ...rootPerm },
      { path: '/system.slice', ...rootPerm },
    ],
    unit: {
      Id: unitName,
      MainPID: '0',
      ExecMainPID: '5100',
      ExecMainStartTimestampMonotonic: '18149500000',
      ActiveState: 'failed',
      InvocationID: maintInv,
      ControlGroup: '',
      Delegate: 'no',
      User: 'research-user',
      KillMode: 'control-group',
    },
    hierarchy: null,
  }
  const ev = (inv: string, msg: string, mono: number, rt: number, extra: JsonObject = {}): JsonObject => ({
    _BOOT_ID: bootId,
    _MACHINE_ID: machineId,
    _PID: '1',
    UNIT: unitName,
    INVOCATION_ID: inv,
    MESSAGE_ID: msg,
    __MONOTONIC_TIMESTAMP: String(mono),
    __REALTIME_TIMESTAMP: String(rt),
    ...extra,
  })
  const baseRt = Date.parse('2026-12-02T19:00:00.000Z') * 1000
  return {
    schema: 'workstation_control.rh_stopped_crash_scope.v1',
    unit: unitName,
    original_invocation: originalInv,
    source_gap: gap,
    maintenance_before: before,
    maintenance_after: after,
    clock_ticks_per_second: 100,
    machine_id: machineId,
    boot_id: bootId,
    journal_invocations: [originalInv, maintInv],
    manager_events: [
      ev(originalInv, '98e322203f7a4ed290d09fe03c09fe15', 17_549_800_000, baseRt + 10_000_000, { COMMAND: 'ExecStart', EXIT_CODE: 'killed', EXIT_STATUS: '9' }),
      ev(originalInv, 'd9b373ed55a64feb8242e02dbe79a49c', 17_549_850_000, baseRt + 10_050_000, { UNIT_RESULT: 'signal' }),
      ev(originalInv, '9d1aaa27d60140bd96365438aad20286', 17_549_868_566, baseRt + 10_068_566, { JOB_TYPE: 'stop', JOB_RESULT: 'done' }),
      ev(maintInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 18_148_877_210, baseRt + 180_000_000, { JOB_TYPE: 'start' }),
      ev(maintInv, '39f53479d3a045ac8e11786248231fbf', 18_150_000_000, baseRt + 181_000_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
      ev(maintInv, 'de5b426a63be47a7b6ac3eaac82e2f6f', 18_158_000_000, baseRt + 189_000_000, { JOB_TYPE: 'stop' }),
      ev(maintInv, '98e322203f7a4ed290d09fe03c09fe15', 18_165_000_000, baseRt + 196_000_000, { COMMAND: 'ExecStart', EXIT_CODE: 'killed', EXIT_STATUS: '9' }),
      ev(maintInv, 'd9b373ed55a64feb8242e02dbe79a49c', 18_166_000_000, baseRt + 197_000_000, { UNIT_RESULT: 'signal' }),
      ev(maintInv, '9d1aaa27d60140bd96365438aad20286', 18_167_000_000, baseRt + 198_000_000, { JOB_TYPE: 'stop', JOB_RESULT: 'done' }),
    ],
    journal_observed_monotonic_usec: 18_180_000_000,
  }
}

test('same-boot SIGTERM+SIGKILL 9-event crash scope verifies inactive/failed reset-failed gap and rejects tampering', () => {
  for (const state of ['inactive', 'failed'] as const) {
    const original = sameBootForcedStopFixture(state)
    const proof = verifyStoppedCrashScope(original)
    assert.equal(proof.basis, 'original_service_crash_and_maintenance_scope_closed')
    assert.equal(proof.evidence_sha256, participantDigest(original))
    assert.equal(proof.original_invocation, original.original_invocation)
    assert.equal(proof.maintenance_invocation, (original.maintenance_before as JsonObject & { unit: JsonObject }).unit.InvocationID)
    assert.equal(proof.source_gap_observed_by, 'systemd_and_cgroup_v2')
    assert.equal(proof.release_sha, '0000000000000000000000000000000000000000')
  }

  const original = sameBootForcedStopFixture('inactive')
  const events = (s: JsonObject) => s.manager_events as JsonObject[]
  const gapScope = (s: JsonObject) => (s.source_gap as JsonObject).scope as JsonObject
  const mutations: Array<(s: JsonObject) => void> = [
    s => { (gapScope(s).unit as JsonObject).ActiveState = 'active' },
    s => { (gapScope(s).unit as JsonObject).ActiveState = 'deactivating' },
    s => { (gapScope(s).unit as JsonObject).MainPID = '42' },
    s => { gapScope(s).monotonic_usec = 17_549_868_566 }, // not strictly greater than original STOPPED
    s => { gapScope(s).monotonic_usec = 18_148_877_210 }, // not strictly less than maintenance STARTING
    s => { events(s)[0]!.EXIT_STATUS = '15' },
    s => { events(s)[0]!.EXIT_CODE = 'dumped' },
    s => { events(s)[1]!.UNIT_RESULT = 'core-dump' },
    s => { events(s)[2]!.JOB_RESULT = 'failed' },
    s => { events(s)[2]!.INVOCATION_ID = (s.maintenance_before as JsonObject & { unit: JsonObject }).unit.InvocationID },
    s => { events(s).splice(2, 1) }, // 8-event sequence with killed/9 instead of dumped/6 must fail
    s => { events(s).push(structuredClone(events(s)[8]!)) },
  ]
  for (const mutate of mutations) {
    const copy = structuredClone(original)
    mutate(copy)
    assert.throws(() => verifyStoppedCrashScope(copy), /stopped_recovery_(crash_)?command_service_scope|stopped_recovery_crash_service_scope/)
  }
})

function sameBootSignalKillFixture(rootPrefix: '/example/research-install/rh-mission' | '/example/research-install/bsd-live-staging' = '/example/research-install/rh-mission'): JsonObject {
  const unitName = 'vector-mosaic-rh-mission.service'
  const cgroupPath = '/system.slice/' + unitName
  const machineId = '33'.repeat(16)
  const bootUuid = 'feedface-8c28-40de-87d3-71d688b17b1d'
  const bootId = bootUuid.replaceAll('-', '')
  const originalInv = '01e0ed85442e478ab7435a9a1674ddca'
  const maintInv = '99ff862218ac4335a0f2649c637fceaf'
  const releaseSha = '0000000000000000000000000000000000000000'
  const rootPerm = { directory: { uid: 0, gid: 0, mode: 0o555 }, procs: { uid: 0, gid: 0, mode: 0o644 }, threads: { uid: 0, gid: 0, mode: 0o644 } }
  const before: JsonObject = {
    phase: 'before',
    machine_id: machineId,
    boot_id: bootUuid,
    monotonic_usec: 18_160_000_000,
    observed_at: '2026-12-02T22:04:00.000Z',
    principal_uid: 999,
    cgroup_path: cgroupPath,
    migration_permissions: [
      { path: '/', ...rootPerm },
      { path: '/system.slice', ...rootPerm },
      { path: cgroupPath, ...rootPerm },
    ],
    unit: {
      Id: unitName,
      MainPID: '6100',
      ExecMainPID: '6100',
      ExecMainStartTimestampMonotonic: '18149500000',
      ActiveState: 'deactivating',
      InvocationID: maintInv,
      ControlGroup: cgroupPath,
      Delegate: 'no',
      User: 'research-user',
      KillMode: 'mixed',
    },
    hierarchy: {
      device: 29,
      inode: 1001,
      populated: 1,
      nodes: [{
        path: cgroupPath,
        pids: [6100, 6101],
        members: [
          { pid: 6100, start_ticks: 1_814_950, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath },
          { pid: 6101, start_ticks: 1_814_960, uid: [999, 999, 999, 999], effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16), cgroup: cgroupPath },
        ],
      }],
    },
  }
  const after: JsonObject = {
    phase: 'after',
    machine_id: machineId,
    boot_id: bootUuid,
    monotonic_usec: 18_175_000_000,
    observed_at: '2026-12-02T22:04:15.000Z',
    principal_uid: 999,
    cgroup_path: cgroupPath,
    migration_permissions: [
      { path: '/', ...rootPerm },
      { path: '/system.slice', ...rootPerm },
    ],
    unit: {
      Id: unitName,
      MainPID: '0',
      ExecMainPID: '6100',
      ExecMainStartTimestampMonotonic: '18149500000',
      ActiveState: 'failed',
      InvocationID: maintInv,
      ControlGroup: '',
      Delegate: 'no',
      User: 'research-user',
      KillMode: 'mixed',
    },
    hierarchy: null,
  }
  const ev = (inv: string, msg: string, mono: number, rt: number, extra: JsonObject = {}): JsonObject => ({
    _BOOT_ID: bootId,
    _MACHINE_ID: machineId,
    _PID: '1',
    UNIT: unitName,
    INVOCATION_ID: inv,
    MESSAGE_ID: msg,
    __MONOTONIC_TIMESTAMP: String(mono),
    __REALTIME_TIMESTAMP: String(rt),
    ...extra,
  })
  const baseRt = Date.parse('2026-12-02T22:00:00.000Z') * 1000
  return {
    schema: 'workstation_control.rh_stopped_crash_scope.v1',
    unit: unitName,
    original_invocation: originalInv,
    original_release_sha: releaseSha,
    maintenance_release_working_directory: `${rootPrefix}/releases/${releaseSha}`,
    maintenance_before: before,
    maintenance_after: after,
    clock_ticks_per_second: 100,
    machine_id: machineId,
    boot_id: bootId,
    journal_invocations: [originalInv, maintInv],
    manager_events: [
      ev(originalInv, '98e322203f7a4ed290d09fe03c09fe15', 17_549_800_000, baseRt + 10_000_000, { COMMAND: 'ExecStart', EXIT_CODE: 'killed', EXIT_STATUS: '9' }),
      ev(originalInv, 'd9b373ed55a64feb8242e02dbe79a49c', 17_549_850_000, baseRt + 10_050_000, { UNIT_RESULT: 'signal' }),
      ev(maintInv, '7d4958e842da4a758f6c1cdc7b36dcc5', 18_148_877_210, baseRt + 180_000_000, { JOB_TYPE: 'start' }),
      ev(maintInv, '39f53479d3a045ac8e11786248231fbf', 18_150_000_000, baseRt + 181_000_000, { JOB_TYPE: 'start', JOB_RESULT: 'done' }),
      ev(maintInv, 'de5b426a63be47a7b6ac3eaac82e2f6f', 18_158_000_000, baseRt + 189_000_000, { JOB_TYPE: 'stop' }),
      ev(maintInv, '98e322203f7a4ed290d09fe03c09fe15', 18_165_000_000, baseRt + 196_000_000, { COMMAND: 'ExecStart', EXIT_CODE: 'killed', EXIT_STATUS: '9' }),
      ev(maintInv, 'd9b373ed55a64feb8242e02dbe79a49c', 18_166_000_000, baseRt + 197_000_000, { UNIT_RESULT: 'signal' }),
      ev(maintInv, '9d1aaa27d60140bd96365438aad20286', 18_167_000_000, baseRt + 198_000_000, { JOB_TYPE: 'stop', JOB_RESULT: 'done' }),
    ],
    journal_observed_monotonic_usec: 18_180_000_000,
  }
}

test('same-boot direct-SIGKILL crash scope without source_gap verifies KillMode=mixed 8-event sequence and rejects tampering', () => {
  for (const prefix of ['/example/research-install/rh-mission', '/example/research-install/bsd-live-staging'] as const) {
    const original = sameBootSignalKillFixture(prefix)
    const proof = verifyStoppedCrashScope(original)
    assert.equal(proof.basis, 'original_service_crash_and_maintenance_scope_closed')
    assert.equal(proof.evidence_sha256, participantDigest(original))
    assert.equal(proof.original_invocation, original.original_invocation)
    assert.equal(proof.maintenance_invocation, (original.maintenance_before as JsonObject & { unit: JsonObject }).unit.InvocationID)
    assert.equal(proof.source_gap_observed_by, 'systemd_signal_kill_journal')
    assert.equal(proof.release_sha, original.original_release_sha)
    assert.equal(proof.boot_id, (original.maintenance_before as JsonObject).boot_id)
    assert.equal(proof.observed_at, (original.maintenance_after as JsonObject).observed_at)
    assert.equal(proof.original_closed_by, new Date(Math.floor(Number((original.manager_events as JsonObject[])[1]!.__REALTIME_TIMESTAMP) / 1000)).toISOString())
  }

  const original = sameBootSignalKillFixture()
  const events = (s: JsonObject) => s.manager_events as JsonObject[]
  const record = (value: unknown) => value as JsonObject
  const mutations: Array<(s: JsonObject) => void> = [
    s => { record(record(s.maintenance_before).unit).KillMode = 'control-group' },
    s => { record(record(s.maintenance_before).unit).Delegate = 'yes' },
    s => { s.original_release_sha = 'bad' },
    s => { s.maintenance_release_working_directory = '/tmp/releases/' + s.original_release_sha },
    s => { s.maintenance_release_working_directory = '/example/research-install/rh-mission/releases/' + 'a'.repeat(40) },
    s => { s.original_events = [] },
    s => { events(s)[0]!.EXIT_STATUS = '15' },
    s => { events(s)[0]!.EXIT_CODE = 'dumped' },
    s => { events(s)[1]!.UNIT_RESULT = 'core-dump' },
    s => { events(s)[5]!.EXIT_STATUS = '15' },
    s => { events(s)[2]!.INVOCATION_ID = s.original_invocation },
    s => { events(s)[2]!.__MONOTONIC_TIMESTAMP = events(s)[1]!.__MONOTONIC_TIMESTAMP },
    s => { record(record(s.maintenance_before).unit).ExecMainStartTimestampMonotonic = events(s)[1]!.__MONOTONIC_TIMESTAMP },
    s => { record(record(s.maintenance_before).unit).ExecMainStartTimestampMonotonic = '18151000000' },
    s => { record(s.maintenance_before).monotonic_usec = 18_157_000_000 },
    s => { record(s.maintenance_before).monotonic_usec = 18_165_000_000 },
    s => { record(s.maintenance_after).monotonic_usec = 18_167_000_000 },
    s => { s.journal_observed_monotonic_usec = 18_174_000_000 },
    s => { (((record(record(s.maintenance_before).hierarchy).nodes as JsonObject[])[0]!.members as JsonObject[])[0]!).start_ticks = 1_754_900 },
    s => { (((record(record(s.maintenance_before).hierarchy).nodes as JsonObject[])[0]!.members as JsonObject[])[1]!).start_ticks = 1_814_900 },
    s => { (s.journal_invocations as string[]).push('cc'.repeat(16)) },
    s => { events(s).pop() },
    s => { events(s).push(structuredClone(events(s)[7]!)) },
  ]
  for (const mutate of mutations) {
    const copy = structuredClone(original)
    mutate(copy)
    assert.throws(() => verifyStoppedCrashScope(copy), /stopped_recovery_(crash_)?command_service_scope|stopped_recovery_crash_service_scope/)
  }
})
