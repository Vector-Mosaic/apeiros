import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { RhObservationStore, type RhObservationStoreInput } from './observation-store.js'

export async function writeCrashMaintenanceFixture(runtimeDir: string, binding: { mission_id: string; release_sha: string },
  physical: { boot_id: string; maintenance_invocation: string },
  executions: readonly { epoch_id: string; thread_id: string; goal_set?: boolean }[]) {
  const incarnation = randomUUID()
  const store = new RhObservationStore({ runtimeDir, incarnation,
    selection: { mission_id: binding.mission_id, incarnation, epoch_id: null, root_thread_id: null },
    source: { host_id: 'research-staging', release_sha: binding.release_sha, selected_release_sha: null, bound_release_sha: null,
      codex_version: null, boot_id: physical.boot_id, invocation_id: physical.maintenance_invocation, origin: 'live' },
    limits: { diskReserveBytes: 0 } })
  let sequence = 0
  type Event = Pick<RhObservationStoreInput, 'source_method' | 'phase' | 'caused_by'>
  for (const { epoch_id, thread_id, goal_set } of executions) {
    const add = (event: Event, kind: 'work' | 'lifecycle', details: Record<string, unknown>, operation: string | null) => {
      assert.ok(store.admit({ ...event, kind, details, incarnation, sequence: ++sequence,
        source_time: null, received_at: new Date().toISOString(), summary: 'Fixture metadata',
        identity: { mission_id: binding.mission_id, epoch_id, thread_id, parent_thread_id: null, turn_id: null,
          item_id: null, operation_id: operation, root_thread_id: kind === 'work' ? thread_id : null } }))
    }
    const rpc = (source_method: string, operation: string) => {
      add({ source_method, phase: 'received', caused_by: null }, 'lifecycle', { stage: 'request_dispatch' }, operation)
      add({ source_method, phase: 'processed', caused_by: { incarnation, sequence } }, 'lifecycle', { stage: 'request_response' }, operation)
    }
    if (goal_set) rpc('thread/goal/set', 'req-4')
    rpc('thread/resume', 'req-5')
    add({ source_method: 'core/worker/ownership', phase: 'processed', caused_by: null }, 'work',
      { action: 'registered', status: 'pending', child_thread_id: thread_id, depth: 0, sender_thread_id: null }, null)
  }
  await store.close()
  const raw = await fs.readFile(path.join(runtimeDir, 'observations', incarnation, 'manifest.json'))
  return { maintenance_incarnation: incarnation, maintenance_manifest_sha256: createHash('sha256').update(raw).digest('hex') }
}
