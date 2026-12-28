import { continuingRole } from './participant-continuation.js'
import type { JsonObject } from './mission-bridge.js'
import { isCollectionSettled, type ParticipantExecutionRecord } from './participant-state.js'

export function nativeOutputCollections(execution: ParticipantExecutionRecord) {
  return [...Object.values(execution.nativeCodeModeCollections),
    ...Object.values(execution.nativeHelpers ?? {}).flatMap(helper => Object.values(helper.nativeCodeModeCollections))]
}

export function retainedHelperCustodyClosed(execution: ParticipantExecutionRecord): boolean {
  return Object.values(execution.nativeHelpers ?? {}).every(helper => {
    const closed = helper.closedNativeCustodies[helper.nativeCustodyId]
    return closed?.executionId === execution.executionId && closed.nativeThreadId === helper.nativeThreadId
      && closed.custodyId === helper.nativeCustodyId
  })
}

export function familyClosed(execution: ParticipantExecutionRecord): boolean {
  const closed = execution.nativeCustodyId === null ? undefined : execution.closedNativeCustodies[execution.nativeCustodyId]
  return !execution.pendingStoppedRecovery && execution.nativeThreadId !== null
    && closed?.executionId === execution.executionId && closed.nativeThreadId === execution.nativeThreadId
    && closed.custodyId === execution.nativeCustodyId && retainedHelperCustodyClosed(execution)
    && nativeOutputCollections(execution).every(isCollectionSettled)
}

export function closedCompletedCustody(execution: ParticipantExecutionRecord): boolean {
  return execution.phase === 'completed' && familyClosed(execution)
}

const record = (value: unknown): JsonObject | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value) ? value as JsonObject : null
const empty = (value: unknown) => Array.isArray(value) && value.length === 0

/** A later assignment close has no native work to restart. An interrupted
 * retirement also requires independent physical containment of the failed
 * attempt before a cold successor may use the original completion records. */
export function closedTerminalResearchGoal(e: ParticipantExecutionRecord): boolean {
  if (!continuingRole(e.role) || e.request.mode !== 'goal' || e.continuation !== undefined
      || e.turnProgress !== undefined || !e.nativeHelpers || !familyClosed(e)) return false
  const failure = e.failure
  if (e.phase === 'retiring') {
    if (e.disposition !== 'stop' || failure?.phase !== 'completed' || failure.execution_id !== e.executionId
        || failure.site !== 'recover_native_participant' || failure.outcome !== 'unresolved') return false
  } else if (e.phase !== 'completed' || failure !== null) return false
  const last = e.lastNativeState, control = record(last?.control)
  if (!last || last.executionId !== e.executionId || last.threadId !== e.nativeThreadId
      || last.mode !== 'goal' || last.freshness !== 'fresh' || last.lifecycle !== 'suspended'
      || last.goalStatus !== 'complete' || last.activeTurnId !== null || record(last.latestTurn)?.status !== 'completed'
      || last.pendingOwnerOperations !== 0 || !empty(last.uncertainInputs) || !empty(last.readErrors)
      || last.commandCoverage !== 'closed_custody' || !control || control.held !== true
      || control.executionId !== e.executionId || control.custodyId !== e.nativeCustodyId || control.unsupportedReason
      || control.helpersCoverage !== 'current_family_incarnation' || !empty(control.unresolvedCodeModeExecutions)
      || !empty(control.admittedToolCalls) || !['admittedTools', 'blockedTools', 'activeInference', 'waitingInference',
        'activeOwnerOperations', 'familyAdmittedTools', 'familyActiveInference', 'familyWaitingInference',
        'familyActiveOwnerOperations'].every(k => control[k] === 0)) return false
  return Array.isArray(control.helperMembers) && control.helperMembers.every(value => {
    const member = record(value)
    if (!member || typeof member.threadId !== 'string') return false
    const helper = e.nativeHelpers?.[member.threadId]
    return !!helper && helper.nativeThreadId === member.threadId && helper.nativeCustodyId === member.custodyId
      && helper.parentThreadId === member.parentThreadId
  })
}
