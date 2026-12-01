import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { isPriorTerminalMaterialUnavailable, type CalculationDisposition, type CalculationRecord } from './participant-calculations.js'
import type { ParticipantClosedNativeCustody, ParticipantExecutionRecord } from './participant-state.js'

/** Carry a historical process terminal through a later service stop. This
 * checks its original command and negative material readback, and issues no
 * fresh result or permission to restart the calculation. */
export async function verifyHistoricalCalculation(execution: ParticipantExecutionRecord, record: CalculationRecord,
  report: JsonObject, pauseId: string, readPrior: (record: CalculationRecord) => Promise<CalculationDisposition|null>,
  closures: readonly Omit<ParticipantClosedNativeCustody,'closedAt'>[] = []): Promise<void> {
  const {registeredBy, launchScope, target} = record
  const member = registeredBy.nativeThreadId === execution.nativeThreadId ? execution : execution.nativeHelpers?.[registeredBy.nativeThreadId]
  const matchesScope = (c: Omit<ParticipantClosedNativeCustody,'closedAt'>) => c.custodyId === launchScope.custodyId
    && c.nativeThreadId === registeredBy.nativeThreadId && c.executionId === execution.executionId
  const closed = member?.closedNativeCustodies[launchScope.custodyId] ?? closures.find(matchesScope)
  const {calculation_id, ...observed} = report, outcome = observed as unknown as CalculationDisposition
  const commands = closed?.commands.filter(c => c.turnId === target?.turnId && c.itemId === target?.itemId)
  if (!pauseId || record.stop?.pauseOperationIds.includes(pauseId) || record.schemaVersion !== 'workstation_control.rh_calculation_custody.v1'
      || registeredBy.executionId !== execution.executionId || registeredBy.participantId !== execution.participantId
      || record.workspaceRoot !== execution.workspaceRoot || !member || !closed || !matchesScope(closed) || !target
      || calculation_id !== record.plan.calculationId || !same(target,outcome.target)
      || target.nativeThreadId !== registeredBy.nativeThreadId || target.executionId !== registeredBy.executionId
      || target.participantId !== registeredBy.participantId || commands?.length !== 1 || commands[0]!.processId !== target.processId
      || !['completed','failed'].includes(commands[0]!.status) || commands[0]!.descendantStatus !== 'settled'
      || !Number.isSafeInteger(commands[0]!.exitCode) || commands[0]!.exitCode !== outcome.nativeOutcome?.result?.exitCode
      || outcome.state !== 'historical_terminal' || outcome.reason !== 'historical_terminal_material_unavailable'
      || outcome.disposition !== 'unresolved' || outcome.receipt !== null || !same(outcome.files,[])) {
    throw new Error('stopped_recovery_historical_command_changed')
  }
  if (record.retainedTerminal) {
    if (!isPriorTerminalMaterialUnavailable(record,outcome,pauseId) || !same(record.observation,observed)) {
      throw new Error('stopped_recovery_historical_terminal_changed')
    }
  } else {
    // Only a previously authenticated retirement can supply this result for
    // an original that did not have a Host-verified material receipt.
    const prior = await readPrior(record)
    if (!prior || !same(prior,observed)) throw new Error('stopped_recovery_historical_retirement_changed')
  }
}
