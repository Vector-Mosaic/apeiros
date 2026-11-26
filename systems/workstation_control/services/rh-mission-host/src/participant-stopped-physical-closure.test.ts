import assert from 'node:assert/strict'
import test from 'node:test'

import { participantDigest } from './participant-communications.js'
import type { JsonObject } from './mission-bridge.js'
import { verifyStoppedCommandScope } from './participant-stopped-physical-closure.js'

const group = '/system.slice/original-fixture.service'
const invocation = 'd'.repeat(32)
const start = '2026-11-26T19:30:07.000Z'
const ended = '2026-11-26T20:32:10.000Z'
const pathModes = (names: string[]) => names.map(path => ({
  path, directory: { uid: 0, gid: 0, mode: 0o755 }, procs: { uid: 0, gid: 0, mode: 0o644 }, threads: { uid: 0, gid: 0, mode: 0o644 },
}))

function fixture() {
  const unit = { Id: 'original-fixture.service', InvocationID: invocation, ActiveState: 'deactivating', MainPID: '200',
    ExecMainPID: '200', ControlGroup: group, Delegate: 'no', KillMode: 'mixed', User: 'fixture' }
  const closed = { ...unit, ActiveState: 'inactive', MainPID: '0', ControlGroup: '', InvocationID: '' }
  const process = (pid: number, ticks: number, cgroup: string) => ({ pid, start_ticks: ticks, uid: [1001,1001,1001,1001],
    cgroup, effective_caps: '0'.repeat(16), permitted_caps: '0'.repeat(16), ambient_caps: '0'.repeat(16) })
  const root = process(200, 100, group), helper = process(330, 122, group + '/nested')
  const before = { unit, observed_at: start, processes: [{ pid: 200, start_ticks: 100 }, { pid: 330, start_ticks: 122 }] }
  const after = { unit: closed, observed_at: ended, processes: [] }
  const metadata = { boot_id: 'feedface-d552-a188-174f-a4717b310084', machine_id: 'f'.repeat(32), principal_uid: 1001, cgroup_path: group }
  const pre = { ...metadata, phase: 'before', unit, monotonic_usec: 100, observed_at: start, migration_permissions: pathModes(['/', '/system.slice', group]),
    hierarchy: { device: 25, inode: 33000, populated: 1, nodes: [
      { path: group, pids: [200], members: [root] }, { path: group + '/nested', pids: [330], members: [helper] }] } }
  const post = { ...metadata, phase: 'after', unit: closed, monotonic_usec: 135, observed_at: ended,
    migration_permissions: pathModes(['/', '/system.slice', group]), hierarchy: { device: 25, inode: 33000, populated: 0,
      nodes: [{ path: group, pids: [] as number[], members: [] as typeof root[] }] } }
  return { before, after, evidence: { schema: 'workstation_control.command_scope_closure.v1', before: pre, after: post } }
}

test('stopped command scope uses the entire original service subtree and preserves the later observation time', () => {
  const f = fixture(), later = '2026-11-26T20:32:11.000Z'
  f.evidence.after.observed_at = later
  const receipt = verifyStoppedCommandScope(f.before, f.after, f.evidence)
  assert.deepEqual(receipt, { basis: 'verified_service_cgroup_closure', observed_at: later, evidence_sha256: participantDigest(f.evidence) })
  const absent: JsonObject = { ...f.evidence, after: { ...f.evidence.after, hierarchy: null, migration_permissions: pathModes(['/', '/system.slice']) } }
  assert.equal(verifyStoppedCommandScope(f.before, f.after, absent).basis, 'verified_service_cgroup_closure')
})

test('stopped command scope cannot be established from the outer PID, an incomplete sample or a re-used identity', () => {
  type Fixture = ReturnType<typeof fixture>
  const invalid: Array<(f: Fixture) => void> = [
    f => { f.evidence.after.hierarchy.populated = 1 },
    f => { f.evidence.after.hierarchy.nodes.push(f.evidence.before.hierarchy.nodes[1]!) },
    f => { f.evidence.before.hierarchy.nodes.pop() },
    f => { f.before.processes[1]!.start_ticks++ },
    f => { f.evidence.after.hierarchy.inode++ },
    f => { f.evidence.after.monotonic_usec = f.evidence.before.monotonic_usec },
    f => { f.evidence.after.boot_id = 'feedface-9a82-afc3-1ffc-6a8dcbe7d856' },
    f => { f.evidence.after.unit = { ...f.evidence.after.unit, InvocationID: '1'.repeat(32) } },
    f => { f.evidence.before.unit = { ...f.evidence.before.unit, Delegate: 'yes' } },
    f => { f.evidence.before.hierarchy.nodes[1]!.members[0]!.permitted_caps = '0000000000200000' },
    f => { f.evidence.before.migration_permissions[1]!.procs.mode = 0o664 },
    f => { f.evidence.before.hierarchy.nodes[1]!.members[0]!.cgroup = '/' },
    f => { f.evidence.after.observed_at = '2026-11-25T00:00:00.000Z' },
  ]
  for (const change of invalid) {
    const f = fixture(); change(f)
    assert.throws(() => verifyStoppedCommandScope(f.before, f.after, f.evidence), /command_service_scope_unestablished/)
  }
})
