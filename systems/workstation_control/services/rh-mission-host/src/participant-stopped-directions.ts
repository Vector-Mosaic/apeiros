import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { ParticipantDirectionCustody } from './participant-directions.js'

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
    check(['assign_work','grant_maintenance'].includes(retained.request.operation) && row.operation === retained.request.operation
      && row.request_digest === retained.request_digest && row.core_state === 'no_command_result' && retained.original_result === null
      && retained.plan !== null && retained.plan.execution_ids.length === 0 && retained.operation_id === id
      && executions.some(row => row.executionId === retained.binding.executionId && row.participantId === retained.binding.participantId
        && row.nativeThreadId === retained.binding.nativeThreadId))
    const evidence = {operation_id:id, noncommit_established:true, request_replayed:false,
      stop_operation_id:input.operationId, original_pause_id:input.pauseId, closed_writer_invocation:record.invocation_id,
      no_committed_original_evidence_sha256:input.receiptDigest, core_checked_at:record.core_checked_at}
    check((retained.state === 'admitted' && pending.includes(id)) || (retained.state === 'not_committed' && same(retained.application,evidence)))
    decisions.push({operationId:id,evidence})
  }
  return decisions
}
