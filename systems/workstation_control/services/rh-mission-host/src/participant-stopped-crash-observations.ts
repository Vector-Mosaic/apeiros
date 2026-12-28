import type { RhObservation } from '../../../packages/codex-remote-core/dist/rh-observation.js'
import type { JsonObject } from './mission-bridge.js'
import { visitSealedRhObservationCut } from './observation-store.js'

const uuid = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/
const invocation = /^[\da-f]{32}$/
const rpcMethods = new Set(['initialize', 'config/read', 'thread/read', 'thread/goal/get', 'thread/resume',
  'thread/managed/control', 'thread/goal/set', 'thread/managed/commands', 'thread/turns/list', 'thread/items/list', 'thread/managed/commandStates/read'])

function requireEvidence(value: unknown): asserts value {
  if (!value) throw new Error('stopped_recovery_maintenance_observations_unestablished')
}
function isUuid(value: unknown): value is string {
  return typeof value === 'string' && uuid.test(value)
}
interface Exchange {
  operation_id: string
  thread_id: string
  request_sequence: number
  response_sequence: number
}
interface Epoch {
  requests: Map<string, { method: string; thread: string | null; sequence: number }>
  notifications: Set<number>
  registered: Map<string, string | null>
  threads: Set<string>
  roots: Set<string>
  itemHistory?: boolean
  commandStates?: boolean
  correspondence?: Set<string>
  resume?: Exchange
  goalSet?: Exchange
}
function epochState(): Epoch {
  return { requests: new Map(), notifications: new Set(), registered: new Map(), threads: new Set(), roots: new Set() }
}

function readEvent(row: RhObservation, epoch: Epoch): void {
  const id = row.identity
  requireEvidence(id.turn_id === null && id.item_id === null && Number.isFinite(Date.parse(row.received_at)))
  for (const thread of [id.thread_id, id.root_thread_id, id.parent_thread_id]) {
    if (thread !== null) { requireEvidence(isUuid(thread)); epoch.threads.add(thread) }
  }
  if (id.root_thread_id !== null) epoch.roots.add(id.root_thread_id)
  if (row.caused_by !== null) {
    requireEvidence(row.caused_by.incarnation === row.incarnation && Number.isSafeInteger(row.caused_by.sequence)
      && row.caused_by.sequence > 0 && row.caused_by.sequence < row.sequence)
  }
  if (row.source_method === 'core/native_process/stderr') {
    requireEvidence(row.kind === 'error' && row.phase === 'received' && row.details.code === 'native_stderr'
      && row.caused_by === null && row.content.every(handle =>
        handle.incarnation === row.incarnation && handle.revision === row.sequence && handle.field === 'error'))
    return
  }
  // Reconciliation of mail from the lost Session can read the original
  // transcript while the replacement is held. This observation records the
  // result of that read. Never accept a new delivery or a worker turn here.
  if (row.source_method === 'rh_mission/participant_exposure') {
    requireEvidence(row.kind === 'work' && row.phase === 'processed' && row.caused_by === null
      && row.details.action === 'correspondence' && row.details.status === 'uncertain'
      && isUuid(id.thread_id) && id.thread_id === id.root_thread_id && id.parent_thread_id === null
      && typeof id.operation_id === 'string' && /^[a-f0-9]{64}$/.test(id.operation_id)
      && row.content.length === 1 && row.content.every(handle =>
        handle.incarnation === row.incarnation && handle.revision === row.sequence && handle.field === 'result'))
    ;(epoch.correspondence ??= new Set()).add(id.operation_id)
    return
  }
  requireEvidence(row.content.length === 0)
  if (row.source_method === 'core/worker/ownership') {
    requireEvidence(row.kind === 'work' && row.phase === 'processed' && isUuid(id.thread_id)
      && id.thread_id === row.details.child_thread_id && isUuid(id.root_thread_id))
    if (row.details.action === 'registered') {
      requireEvidence(row.details.status === 'pending' && row.caused_by === null && !epoch.registered.has(id.thread_id))
      epoch.registered.set(id.thread_id, id.parent_thread_id)
    } else requireEvidence(row.details.action === 'status' && row.details.status === 'idle'
      && epoch.registered.get(id.thread_id) === id.parent_thread_id)
    return
  }
  requireEvidence(row.kind === 'lifecycle')
  const stage = row.details.stage
  if (row.source_method === 'core/boundary/lifecycle') {
    requireEvidence(row.phase === 'processed' && stage === 'native_startup' && ['starting', 'ready'].includes(row.details.state ?? '')
      && row.caused_by === null)
    return
  }
  if (row.source_method === 'thread/status/changed') {
    if (stage === 'native_receipt') {
      requireEvidence(row.phase === 'received' && row.caused_by === null)
      epoch.notifications.add(row.sequence)
    } else {
      requireEvidence(row.caused_by && epoch.notifications.has(row.caused_by.sequence) && (
        (stage === 'thread_status' && row.phase === 'received' && row.details.state === 'idle')
        || (stage === 'native_processing' && row.phase === 'processed')))
    }
    return
  }
  requireEvidence(rpcMethods.has(row.source_method))
  if (row.source_method === 'initialize' && stage === 'native_handshake') {
    requireEvidence(row.phase === 'processed' && id.operation_id === null && row.caused_by === null)
    return
  }
  const operation = id.operation_id
  requireEvidence(typeof operation === 'string' && /^req-[1-9]\d*$/.test(operation))
  const createsExchange = row.source_method === 'thread/resume' || row.source_method === 'thread/goal/set'
  if (createsExchange) requireEvidence(isUuid(id.thread_id) && id.root_thread_id === null && id.parent_thread_id === null)
  if (row.phase === 'received') {
    requireEvidence(stage === 'request_dispatch' && row.caused_by === null && !epoch.requests.has(operation))
    epoch.requests.set(operation, { method: row.source_method, thread: id.thread_id, sequence: row.sequence })
    return
  }
  const req = epoch.requests.get(operation)
  requireEvidence(row.phase === 'processed' && stage === 'request_response' && req && req.method === row.source_method
    && req.thread === id.thread_id && req.sequence === row.caused_by?.sequence)
  if (req.method === 'thread/items/list' || req.method === 'thread/managed/commandStates/read') {
    requireEvidence(isUuid(req.thread) && req.thread === id.root_thread_id && id.parent_thread_id === null)
    if (req.method === 'thread/items/list') epoch.itemHistory = true
    else epoch.commandStates = true
  }
  epoch.requests.delete(operation)
  if (createsExchange) {
    const key = row.source_method === 'thread/resume' ? 'resume' : 'goalSet'
    requireEvidence(epoch[key] === undefined && isUuid(id.thread_id))
    epoch[key] = { operation_id: operation, thread_id: id.thread_id, request_sequence: req.sequence, response_sequence: row.sequence }
  }
}

/** The native observation protocol does not record the requested Goal value or the control action.
 * The caller establishes held custody and the original Goal from separate evidence. An unclean
 * cut witnesses the named exchanges only through its last committed sequence. */
export async function readCrashMaintenanceObservations(runtimeDir: string,
  input: { maintenance_incarnation: string; maintenance_manifest_sha256: string },
  binding: { mission_id: string; release_sha: string }, physical: JsonObject): Promise<Map<string, JsonObject>> {
  const { maintenance_incarnation: incarnation, maintenance_manifest_sha256: digest } = input
  requireEvidence(isUuid(incarnation) && /^[\da-f]{64}$/.test(digest)
    && typeof physical.maintenance_invocation === 'string' && invocation.test(physical.maintenance_invocation)
    && typeof physical.original_invocation === 'string' && invocation.test(physical.original_invocation)
    && physical.original_invocation !== physical.maintenance_invocation)
  const epochs = new Map<string, Epoch>()
  const manifest = await visitSealedRhObservationCut(runtimeDir, incarnation, digest, row => {
    requireEvidence(row.identity?.mission_id === binding.mission_id && isUuid(row.identity.epoch_id))
    const key = row.identity.epoch_id
    let epoch = epochs.get(key)
    if (!epoch) { epoch = epochState(); epochs.set(key, epoch) }
    readEvent(row, epoch)
  })
  const { source, selection } = manifest
  requireEvidence(selection.mission_id === binding.mission_id && selection.epoch_id === null && selection.root_thread_id === null
    && source.release_sha === binding.release_sha && source.invocation_id === physical.maintenance_invocation && source.origin === 'live'
    && isUuid(source.boot_id) && source.boot_id === physical.boot_id
    && typeof manifest.clean_shutdown === 'boolean' && epochs.size > 0)
  const result = new Map<string, JsonObject>()
  const owners = new Set<string>()
  for (const [key, epoch] of epochs) {
    const resume = epoch.resume
    requireEvidence(resume && !owners.has(resume.thread_id) && epoch.roots.size === 1 && epoch.roots.has(resume.thread_id)
      && epoch.registered.get(resume.thread_id) === null)
    // Only metadata reads can remain in flight at the committed cut.
    for (const { method } of epoch.requests.values()) requireEvidence(method !== 'thread/resume' && method !== 'thread/goal/set')
    for (const thread of epoch.threads) requireEvidence(epoch.registered.has(thread))
    for (const thread of epoch.registered.keys()) {
      requireEvidence(!owners.has(thread))
      owners.add(thread)
      const seen = new Set<string>()
      let node = thread
      while (node !== resume.thread_id) {
        const parent = epoch.registered.get(node)
        requireEvidence(parent && !seen.has(node))
        seen.add(node)
        node = parent
      }
    }
    if (epoch.goalSet) requireEvidence(epoch.goalSet.thread_id === resume.thread_id
      && epoch.goalSet.response_sequence < resume.request_sequence)
    result.set(key, { epoch_id: key, ...resume, maintenance_incarnation: incarnation, maintenance_manifest_sha256: digest,
      maintenance_invocation: source.invocation_id, original_invocation: physical.original_invocation, boot_id: source.boot_id,
      ...(epoch.itemHistory && epoch.commandStates ? { inspected_command_history: true } : {}),
      ...(epoch.correspondence ? { uncertain_correspondence: [...epoch.correspondence].sort() } : {}),
      goal_set: epoch.goalSet ?? null, committed_sequence: manifest.watermark.sequence, clean_shutdown: manifest.clean_shutdown })
  }
  return result
}
