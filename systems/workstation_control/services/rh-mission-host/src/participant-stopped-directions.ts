import { promises as fs } from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import { ParticipantDirectionCustody, type ParticipantDirectionRecord } from './participant-directions.js'
import type { ParticipantOperationCustody } from './participant-results.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

function check(condition: unknown): asserts condition {
  if (!condition) throw new Error('stopped_recovery_failed_scheduler_or_direction_unestablished')
}
function object(value: unknown): JsonObject {
  check(value && typeof value === 'object' && !Array.isArray(value))
  return value as JsonObject
}
function list(value: unknown): unknown[] {
  check(Array.isArray(value))
  return value
}
function date(value: unknown): number {
  check(typeof value === 'string' && Number.isFinite(Date.parse(value)))
  return Date.parse(value)
}

// The private Host has no native author or tool receipt. A missing participant
// binding alone can never substitute for a verified non-targeting Host plan.
function checkHostPlacement(record: ParticipantDirectionRecord): void {
  check(record.binding === null && ['provision_supervisor', 'balance_supervision'].includes(record.request.operation)
    && record.plan !== null && same(record.plan.execution_ids, []) && same(record.plan.preflight.affected_targets, []))
}

function checkUncommittedDirection(record: ParticipantDirectionRecord, row: JsonObject,
  hasAuthor: (binding: ParticipantBinding) => boolean): void {
  check(row.operation === record.request.operation && row.operation_id === record.operation_id
    && row.request_digest === record.request_digest && row.core_state === 'no_command_result' && record.original_result === null
    && record.plan !== null && record.plan.execution_ids.length === 0)
  if (record.binding === null) {
    checkHostPlacement(record)
    check((!Object.hasOwn(row, 'binding') || row.binding === null)
      && (!Object.hasOwn(row, 'execution_ids') || same(row.execution_ids, [])))
  } else {
    check(['assign_work', 'grant_maintenance'].includes(record.request.operation) && hasAuthor(record.binding))
  }
}

export async function checkFailedScheduler(input: {
  missionId: string; release: string; pauseId: string; operationId: string; receiptDigest: string
  host: JsonObject; pauses: unknown; before: JsonObject; after: JsonObject; record: JsonObject
  directions: ParticipantDirectionCustody
}): Promise<Array<{operationId: string; evidence: JsonObject}>> {
  const {record, host, before, after} = input, unit = object(before.unit), participants = object(host.participants)
  const failure = object(record.failure), owner = object(failure.owner_command), cause = object(owner.owner_failure_diagnostic)
  const pauses = list(input.pauses), pause = object(pauses[0])
  check(record.schema_version === 'workstation_control.rh_stopped_scheduler_failure.v1' && record.mission_id === input.missionId
    && record.release_sha === input.release && record.pause_id === input.pauseId && record.invocation_id === unit.InvocationID
    && String(record.host_pid) === String(unit.MainPID) && unit.ActiveState === 'deactivating'
    && host.initialized === true && host.closing === false && participants.stopping === false && participants.restriction_active === true
    && pauses.length === 1 && pause.reason === 'operator' && pause.operation_id === input.pauseId && pause.detail === 'Native operator requested this Host to stop.'
    && failure.site === 'read_started_participant' && failure.error_class === 'MissionBridgeError' && failure.outcome === 'unresolved'
    && owner.action === 'read_organization' && cause.stage === 'owner_open' && cause.sqlite_errorname === 'SQLITE_BUSY_RECOVERY' && cause.sqlite_errorcode === 261
    && list(participants.executions).some(row => object(row).executionId === failure.execution_id)
    && date(record.core_checked_at) >= date(after.observed_at))
  const executions = list(participants.executions).map(object)
  const originals = list(record.directions).map(object), ids = originals.map(r => r.operation_id)
  const statusIds = list(participants.pending_direction_operations)
  check(ids.length && ids.every(id => typeof id === 'string') && ids.length === new Set(ids).size && same([...ids].sort(),[...statusIds].sort()))
  const pending = await input.directions.readStoppedPendingIds()
  check(pending.every(id => ids.includes(id)))
  const decisions: Array<{operationId: string; evidence: JsonObject}> = []
  for (const row of originals) {
    const id = String(row.operation_id), retained = await input.directions.read(id)
    checkUncommittedDirection(retained, row, author => executions.some(ex => ex.executionId === author.executionId
      && ex.participantId === author.participantId && ex.nativeThreadId === author.nativeThreadId))
    const evidence = {operation_id:id, noncommit_established:true, request_replayed:false,
      stop_operation_id:input.operationId, original_pause_id:input.pauseId, closed_writer_invocation:record.invocation_id,
      no_committed_original_evidence_sha256:input.receiptDigest, core_checked_at:record.core_checked_at}
    check((retained.state === 'admitted' && pending.includes(id)) || (retained.state === 'not_committed' && same(retained.application,evidence)))
    decisions.push({operationId:id,evidence})
  }
  return decisions
}

function byOperation(value: unknown): Map<string, JsonObject> {
  const result = new Map<string, JsonObject>()
  for (const entry of list(value)) {
    const row = object(entry)
    check(typeof row.operation_id === 'string' && row.operation_id.length && !result.has(row.operation_id))
    result.set(row.operation_id, row)
  }
  return result
}

function sha256(value: unknown): boolean {
  return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)
}

/** The caller verifies physical writer closure and the selected helper's failure.
 * Read the original scientific outcome after that cut. A previous failed reply
 * or an empty Core read taken while the original service was live cannot settle it. */
export async function checkFailedHelperDirections(input: {
  missionId: string; release: string; pauseId: string; operationId: string; receiptDigest: string
  host: JsonObject; pauses: unknown; before: JsonObject; after: JsonObject
  writerClosedAt: unknown; original: JsonObject; final: JsonObject; directions: ParticipantDirectionCustody; operations: ParticipantOperationCustody
}): Promise<Array<{operationId: string; evidence: JsonObject}>> {
  const {host, before, after, original, final} = input
  const participants = object(host.participants), pauses = list(input.pauses), pause = object(pauses[0])
  const pauseRequest = object(pause.original_request), binding = object(pauseRequest.binding)
  check(sha256(input.receiptDigest) && participants.mission_id === input.missionId && participants.restriction_active === true
    && pauses.length === 1 && pause.reason === 'operator' && pause.operation_id === input.pauseId
    && pauseRequest.operation === 'pause' && pauseRequest.operation_id === input.pauseId
    && binding.mission_id === input.missionId && binding.release_sha === input.release
    && typeof binding.workspace_root === 'string' && path.isAbsolute(binding.workspace_root))
  const store = await fs.lstat(path.join(binding.workspace_root, 'workspace.sqlite3'))
  const originalUnit = object(original.unit), finalUnit = object(final.unit)
  const preUnit = object(before.unit), postUnit = object(after.unit)
  check(store.isFile() && same(original.store_stat, [store.dev, store.ino]) && same(final.store_stat, original.store_stat)
    && typeof preUnit.InvocationID === 'string' && preUnit.InvocationID.length > 0 && originalUnit.InvocationID === preUnit.InvocationID
    && Number(preUnit.MainPID) > 1 && String(originalUnit.MainPID) === String(preUnit.MainPID) && originalUnit.ControlGroup === preUnit.ControlGroup
    && [originalUnit, preUnit].every(unit => ['active', 'deactivating'].includes(String(unit.ActiveState)))
    && ['inactive', 'failed'].includes(String(postUnit.ActiveState)) && String(postUnit.MainPID) === '0' && !list(after.processes).length
    && ['inactive', 'failed'].includes(String(finalUnit.ActiveState)) && String(finalUnit.MainPID) === '0'
    && (!finalUnit.InvocationID || finalUnit.InvocationID === preUnit.InvocationID)
    && (!finalUnit.ControlGroup || finalUnit.ControlGroup === preUnit.ControlGroup))
  for (const [cut, phase] of [[original, 'before'], [final, 'after']] as const) {
    check(cut.schema === 'bsd1_direction_recovery_observation_v1' && cut.phase === phase && cut.mission_id === input.missionId
      && cut.release_sha === input.release && cut.pause_id === input.pauseId && cut.original_invocation_id === preUnit.InvocationID
      && sha256(cut.last_pause_request_digest) && date(cut.core_checked_from) <= date(cut.core_checked_at))
  }
  check(date(original.core_checked_at) <= date(after.observed_at) && date(before.observed_at) <= date(after.observed_at)
    && date(after.observed_at) <= date(input.writerClosedAt) && date(input.writerClosedAt) <= date(final.core_checked_from)
    && original.last_pause_request_digest === final.last_pause_request_digest)
  const activeCore = object(original.core), stoppedCore = object(final.core)
  const oldMeta = object(activeCore.metadata), newMeta = object(stoppedCore.metadata)
  check(typeof oldMeta.project_id === 'string' && oldMeta.project_id === newMeta.project_id
    && [oldMeta, newMeta].every(meta => Number.isSafeInteger(meta.current_project_commit) && Number.isSafeInteger(meta.current_writer_epoch)
      && sha256(meta.current_root_digest)) && Number(newMeta.current_project_commit) >= Number(oldMeta.current_project_commit)
    && Number(newMeta.current_writer_epoch) >= Number(oldMeta.current_writer_epoch)
    && (newMeta.current_project_commit !== oldMeta.current_project_commit || newMeta.current_root_digest === oldMeta.current_root_digest))
  const rows = byOperation(original.direction_records), ids = [...rows.keys()].sort()
  const statusIds = list(participants.pending_direction_operations), pending = await input.directions.readStoppedPendingIds()
  check(ids.length && same([...statusIds].sort(), ids) && pending.every(id => rows.has(id)))
  const executions = new Map(list(participants.executions).map(entry => {
    const row = object(entry)
    return [row.executionId, row] as const
  }))
  const originalResults = object(activeCore.results), finalResults = object(stoppedCore.results)
  const summaries = byOperation(original.directions)
  check(same(original.direction_records, final.direction_records) && same(original.directions, final.directions)
    && same([...summaries.keys()].sort(), ids) && same(Object.keys(originalResults).sort(), ids) && same(Object.keys(finalResults).sort(), ids))
  const decisions = []
  for (const id of ids) {
    const record = await input.directions.read(id), plan = record.plan
    const admitted = { ...record, state: 'admitted', application: null, settled_at: null }
    check(same(rows.get(id), admitted) && record.original_result === null && record.committed_at === null && plan !== null
      && plan.execution_ids.every(target => executions.has(target)))
    if (record.binding === null) {
      checkHostPlacement(record)
    } else {
      const author = executions.get(record.binding.executionId)
      check(author?.participantId === record.binding.participantId && author?.nativeThreadId === record.binding.nativeThreadId)
    }
    check(same(summaries.get(id), { operation_id: id, operation: record.request.operation, state: 'admitted',
      request_digest: record.request_digest, binding: record.binding, execution_ids: plan.execution_ids,
      core_state: 'no_committed_effects', original_result_present: false }))
    for (const result of [object(originalResults[id]), object(finalResults[id])]) {
      check(result.schema_version === 'mathematical_research.participant_original_operation.v1' && result.operation_id === id
        && result.mission_id === input.missionId && result.state === 'no_committed_effects' && same(result.effects, [])
        && same(result.units, []) && result.may_reexecute_original_request === false && result.original_binding === null
        && result.operation_request_sha256 === null && result.operation === null && result.complete_semantic_response === null
        && !Object.hasOwn(result, 'original_command_result'))
    }
    if (record.binding !== null) {
      const tool = await input.operations.read(id, record.binding), request = object(tool.request), response = object(tool.response)
      check(tool.state === 'completed' && tool.success === false && request.tool === 'rh_mission_organization'
        && same(request.arguments, { operation: record.request.operation, input: record.request.input })
        && response.status === 'not_confirmed' && response.operation_id === id)
    }
    const evidence = { operation_id: id, noncommit_established: true, request_replayed: false, request_digest: record.request_digest,
      stop_operation_id: input.operationId, original_pause_id: input.pauseId, closed_writer_invocation: preUnit.InvocationID,
      no_committed_original_evidence_sha256: input.receiptDigest, core_checked_at: final.core_checked_at }
    check((record.state === 'admitted' && pending.includes(id)) || (record.state === 'not_committed' && same(record.application, evidence)))
    decisions.push({ operationId: id, evidence })
  }
  return decisions
}

export async function checkCrashPendingDirections(input: {
  missionId: string; release: string; pauseId: string; operationId: string; receiptDigest: string
  maintenanceInvocation: string; physicalObservedAt: string
  baselines: readonly Pick<ParticipantExecutionRecord, 'executionId' | 'participantId' | 'nativeThreadId'>[]
  record: JsonObject; directions: ParticipantDirectionCustody
}): Promise<Array<{operationId: string; evidence: JsonObject}>> {
  const { record } = input
  check(record.schema_version === 'workstation_control.rh_stopped_crash_pending_directions.v1'
    && record.mission_id === input.missionId && record.release_sha === input.release
    && record.pause_id === input.pauseId && record.invocation_id === input.maintenanceInvocation
    && date(record.core_checked_at) >= date(input.physicalObservedAt))
  const originals = list(record.directions).map(object), ids = originals.map(r => r.operation_id)
  check(ids.length > 0 && ids.every(id => typeof id === 'string' && id.length > 0) && ids.length === new Set(ids).size)
  const pending = await input.directions.readStoppedPendingIds()
  check(pending.every(id => ids.includes(id)))
  const decisions: Array<{operationId: string; evidence: JsonObject}> = []
  for (const row of originals) {
    const id = String(row.operation_id), retained = await input.directions.read(id)
    checkUncommittedDirection(retained, row, author => input.baselines.some(ex => ex.executionId === author.executionId
      && ex.participantId === author.participantId && ex.nativeThreadId === author.nativeThreadId))
    const evidence: JsonObject = { operation_id: id, noncommit_established: true, request_replayed: false,
      stop_operation_id: input.operationId, original_pause_id: input.pauseId, closed_writer_invocation: record.invocation_id,
      no_committed_original_evidence_sha256: input.receiptDigest, core_checked_at: record.core_checked_at }
    check((retained.state === 'admitted' && pending.includes(id)) || (retained.state === 'not_committed' && same(retained.application, evidence)))
    decisions.push({ operationId: id, evidence })
  }
  return decisions
}
