import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { isCollectionSettled, participantRequestBindingMetadata, type ParticipantExecutionRecord } from './participant-state.js'

/** A closed, completed original is preserved as it was. No stop or native
 * closure is inferred from the later, unsuccessful preflight. */
export function verifyClosedRetiredPreflight(execution: ParticipantExecutionRecord, row: JsonObject, authority: JsonObject): void {
  const reject = () => new Error('stopped_recovery_closed_retired_preflight_unestablished')
  const failure = execution.failure, last = execution.lastNativeState
  if (!failure || execution.pendingStoppedRecovery || execution.role !== 'executive' || execution.assignmentId !== null
      || execution.phase !== 'unknown' || execution.disposition !== 'stop' || execution.request.mode !== 'goal'
      || execution.continuation !== undefined || row.continuation !== undefined
      || failure.stage !== 'request_binding' || failure.site !== 'request_binding' || failure.execution_id !== execution.executionId
      || failure.recovery_code !== 'instruction_source_invalid' || failure.native_submission_started !== false
      || failure.recovery_required !== true || failure.native_boundary_closed !== true || failure.outcome !== 'unresolved'
      || !last || last.executionId !== execution.executionId || last.threadId !== execution.nativeThreadId
      || last.goalStatus !== 'complete' || last.mode !== 'goal' || last.lifecycle !== 'suspended' || last.freshness !== 'fresh'
      || last.pendingOwnerOperations !== 0 || last.activeTurnId !== null || !same(last.uncertainInputs, [])
      || !execution.nativeHelpers || !same(row.failure, failure) || !same(row.lastNativeState, last)
      || !same(row.pending_native_output_collections, []) || !same(row.requestBindingMetadata,participantRequestBindingMetadata(execution.request))) throw reject()
  for (const key of ['executionId','participantId','nativeThreadId','nativeCustodyId','workspaceRoot','role','launchId','assignmentId','responsibilityId','disposition','phase'] as const) {
    if (!same(row[key],execution[key])) throw reject()
  }
  const control = last.control as JsonObject | null
  if (control?.custodyId !== execution.nativeCustodyId || control?.held !== true || control?.executionId !== execution.executionId
      || !same(authority,{participant_id:execution.participantId,execution_id:execution.executionId,native_thread_id:execution.nativeThreadId,
        status:'retired',execution_state:'stopped',goal_status:'complete'})) throw reject()
  for (const member of [execution,...Object.values(execution.nativeHelpers)]) {
    const closed = member.nativeCustodyId && member.closedNativeCustodies[member.nativeCustodyId]
    if (!closed || closed.executionId !== execution.executionId || !member.nativeThreadId || closed.nativeThreadId !== member.nativeThreadId
        || closed.custodyId !== member.nativeCustodyId || !Number.isSafeInteger(closed.finalCommandSequence) || Number(closed.finalCommandSequence) < 0
        || !Number.isFinite(Date.parse(closed.closedAt)) || closed.commands.some(command =>
          !(command.status === 'declined' && command.processId === null) && !(['failed','completed'].includes(command.status) && command.descendantStatus === 'settled'))
        || !Object.values(member.nativeCodeModeCollections).every(isCollectionSettled)) throw reject()
  }
}
