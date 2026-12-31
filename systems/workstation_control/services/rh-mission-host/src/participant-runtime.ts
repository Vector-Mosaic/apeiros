import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual } from 'node:util'

import { scientificProject } from './scientific-project.js'
import { deliverSupervision } from './participant-supervision.js'
import type { A1VisibleActor } from './participant-a1-archive.js'
import type { DynamicToolSpec, ManagedCapacityObservation, ManagedCapacityWindow, ManagedParticipantCommandOperation, ManagedParticipantCommandOutcome, ManagedParticipantContinuingCommand, ManagedParticipantInputLocator,
  ManagedParticipantItemPage, ManagedParticipantItemPageRequest, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import { assertSelectedAccountAvailable, type MissionHostConfig } from './config.js'
import type { MissionExecutionObserver } from './execution-observer.js'
import type {
  FormalAttemptRequest, JsonObject, ParticipantBinding,
  ParticipantMissionOwnerBridge, RecoverySourceFinalizerObservation, RecoverySourceRequest,
} from './mission-bridge.js'
import { ParticipantCommunications, participantCommunicationUsage, participantEffectiveInputOutcome, type ParticipantDeliveryTarget, type ParticipantInputOutcome } from './participant-communications.js'
import {
  ParticipantControl, ParticipantControlServer, preemptedBeforeSourceDispatch, type ParticipantCapacityObservation,
  type ParticipantControlEffect, type ParticipantControlOperationRecord, type ParticipantControlRequest,
  type ParticipantControlSnapshot, type ParticipantPause,
} from './participant-control.js'
import {
  ParticipantMissionHost, originalOperationRead, type ParticipantBoundaryCallbacks, type ParticipantBoundaryFactory,
  type ParticipantNativeExecution, type ParticipantToolOwners,
} from './participant-host.js'
import {
  LocalParticipantObservationReader, ParticipantInspection, participantInspectionUsage, type ParticipantInspectionExecution,
  type ParticipantObservationSource,
} from './participant-inspection.js'
import { retainedOpening } from './participant-exposure.js'
import { ParticipantDecisionDelivery } from './participant-decision-delivery.js'
import type { ParticipantNotifications } from './participant-notifications.js'
import { timeParticipantStage } from './participant-timing.js'
import { ParticipantGpu } from './participant-gpu.js'
import { CalculationDeployment, sharedMemory } from './participant-calculation-deployment.js'
import { memberCommandReads, ownedCommandRow, ownedRefusal, ownedSelector, trialSelector } from './participant-owned-command.js'
import { CalculationRegistrationAttempt, ParticipantCalculations, calculationPlanDigest, calculationInlineCommand, hasUnverifiedLocalExit, isFailedCalculationWithoutReceipt, isPriorTerminalMaterialUnavailable, participantCalculationCustodyUsage,
  parseCalculationDemonstrationReference, verifyCalculationPlanSupport,
  type CalculationOriginal, type CalculationOwners, type CalculationPlan, type CalculationLaunchScope, type CalculationDemonstrationWitness, type CalculationRecord, type CalculationDisposition } from './participant-calculations.js'
import {
  AcpRole1PeerBackend,
  Role1PeerDeliberationController,
  buildDefaultPeerReadOnlyTools,
  type Role1PeerBackend,
} from './participant-peer-discuss.js'
import { ParticipantResultCustody } from './participant-results.js'
import { role1ResponsibilityId, type ParticipantClosedNativeCustody, type ParticipantExecutionRecord, type ParticipantNativeHelperCustody, type ParticipantRole } from './participant-state.js'

function object(value: unknown): JsonObject {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error('participant_runtime_owner_object_invalid')
  return value as JsonObject
}
function text(value: unknown): string {
  if (typeof value !== 'string' || !value.trim() || value.includes('\0')) throw new Error('participant_runtime_owner_text_invalid')
  return value
}

/** Current Host diagnostic publication only. Never read the journal, flush
 * the queue or let unavailable telemetry hide the rest of Role1's view. */
export function participantDiagnosticOverview(store?: Pick<MissionExecutionObserver['store'], 'health'>): JsonObject {
  const history = 'For incomplete diagnostics use rh_mission_inspect operation=history with the authorized target and execution_id. Missing history is inconclusive.'
  try {
    const health = store?.health()
    if (health) {
      const { state, queued_bytes, observed_sequence, committed_sequence, dropped_observations, error_code } = health
      if (['initializing', 'healthy', 'degraded', 'closed'].includes(state)
          && (error_code === null || ['invalid_admission', 'queue_full', 'disk_reserve', 'unsafe_path', 'write_failed'].includes(error_code))
          && [queued_bytes, observed_sequence, committed_sequence, dropped_observations].every(n => Number.isSafeInteger(n) && n >= 0)
          && committed_sequence <= observed_sequence) {
        return { state, queued_bytes, observed_sequence, committed_sequence, dropped_observations, error_code,
          publication_pending: committed_sequence < observed_sequence,
          meaning: 'Current Host diagnostics only. Sequences can include gaps. Drops are cumulative. Science lag is separate. ' + history }
      }
    }
  } catch { /* diagnostic health remains independent of research */ }
  return { state: 'unavailable', meaning: history }
}

const CODE_MODE_LIST_GUIDANCE = 'List the execution once for its root and retained helpers. Match native_thread_id in the returned collection rows. If next_after is present, pass it as after for the next page. Read a selected collection with code_mode_receipt using its execution_id, collection_key and ordinal.'
const CODE_MODE_RECEIPT_GUIDANCE = 'Use native_thread_id to find the desired row in code_mode_list. Send only action=code_mode_receipt, the list response’s execution_id, the row’s collection_key and the ordinal you want to inspect. The row shows the current ordinal.'

function codeModeReadFailure(operationId: string, code: string, args: JsonObject, meaning: string): JsonObject {
  return { status: 'read_failed', operation_id: operationId, error: { code },
    correction: { call: { tool: 'rh_mission_calculation', arguments: args }, meaning } }
}

function codeModeListInputFailure(input: JsonObject, operationId: string): JsonObject | null {
  const validExecution = typeof input.execution_id === 'string' && input.execution_id.trim() !== '' && !input.execution_id.includes('\0')
  const validAfter = typeof input.after === 'string' && input.after.trim() !== '' && !input.after.includes('\0')
  const validSize = Number.isSafeInteger(input.page_size) && Number(input.page_size) >= 1 && Number(input.page_size) <= 200
  let code: string
  if (Object.keys(input).some(key => !['action', 'execution_id', 'after', 'page_size'].includes(key))) code = 'participant_calculation_fields_invalid'
  else if (!validExecution) code = 'participant_calculation_execution_id_required'
  else if (input.after !== undefined && !validAfter) code = 'participant_native_output_cursor_invalid'
  else if (input.page_size !== undefined && !validSize) code = 'participant_native_output_page_size_invalid'
  else return null
  const args = validExecution ? { action: 'code_mode_list', execution_id: input.execution_id,
    ...(validAfter ? { after: input.after } : {}), ...(validSize ? { page_size: input.page_size } : {}) } : { action: 'usage' }
  return codeModeReadFailure(operationId, code, args, CODE_MODE_LIST_GUIDANCE)
}

function codeModeReceiptInputFailure(input: JsonObject, operationId: string): JsonObject | null {
  const { execution_id, collection_key, ordinal } = input
  if (typeof execution_id !== 'string' || !execution_id.trim() || execution_id.includes('\0')) {
    return codeModeReadFailure(operationId, 'participant_calculation_execution_id_required', { action: 'usage' }, CODE_MODE_RECEIPT_GUIDANCE)
  }
  const list = { action: 'code_mode_list', execution_id }
  if (typeof collection_key !== 'string' || !/^[a-f0-9]{64}$/.test(collection_key)) {
    return codeModeReadFailure(operationId, 'participant_native_output_collection_key_invalid', list, CODE_MODE_RECEIPT_GUIDANCE)
  }
  if (typeof ordinal !== 'number' || !Number.isSafeInteger(ordinal) || ordinal < 0) {
    return codeModeReadFailure(operationId, 'participant_native_output_ordinal_invalid', list, CODE_MODE_RECEIPT_GUIDANCE)
  }
  const selection = { action: 'code_mode_receipt', execution_id, collection_key, ordinal }
  if (Object.keys(input).some(key => !Object.hasOwn(selection, key))) {
    return codeModeReadFailure(operationId, 'participant_calculation_fields_invalid', selection, CODE_MODE_RECEIPT_GUIDANCE)
  }
  return null
}

function hash(value: string): string { return createHash('sha256').update(value).digest('hex') }
function nextPage(value: JsonObject): readonly [string, string] | undefined {
  if (value.next_after === null || value.next_after === undefined) return undefined
  if (!Array.isArray(value.next_after) || value.next_after.length !== 2) throw new Error('participant_runtime_owner_cursor_invalid')
  return [text(value.next_after[0]), text(value.next_after[1])]
}
function rows(value: JsonObject): JsonObject[] {
  if (!Array.isArray(value.records)) throw new Error('participant_runtime_owner_records_invalid')
  return value.records.map(object)
}

/** Scientific permission stays with the parent participant. Native command
 * custody retains the exact member that actually ran it. */
export function resolveParticipantCalculationMember(execution: ParticipantExecutionRecord | null, caller: ParticipantBinding): {
  execution: ParticipantExecutionRecord
  principal: ParticipantBinding
  custody: ParticipantExecutionRecord | ParticipantNativeHelperCustody
} {
  if (!execution?.nativeThreadId || execution.executionId !== caller.executionId || execution.participantId !== caller.participantId) {
    throw new Error('participant_calculation_execution_not_retained')
  }
  const helper = execution.nativeHelpers?.[caller.nativeThreadId]
  if (caller.nativeThreadId !== execution.nativeThreadId && (!helper || helper.nativeThreadId !== caller.nativeThreadId)) {
    throw new Error('participant_calculation_native_member_not_retained')
  }
  return { execution, custody: caller.nativeThreadId === execution.nativeThreadId ? execution : helper!,
    principal: { participantId: execution.participantId, executionId: execution.executionId, nativeThreadId: execution.nativeThreadId } }
}

/** After Core authorizes a poll, an immutable closed Session can answer only
 * the process question. Never turn it into a native operation snapshot or
 * use a process number alone to locate a command in another Session. */
function historicalCommandPoll(member: ParticipantExecutionRecord | ParticipantNativeHelperCustody,
  executionId: string, threadId: string, operationId: string, itemId: string, processId: string,
  custodyId: string | undefined): JsonObject | null {
  const closed = member.closedNativeCustodies
  const unavailable = () => ({ status: 'read_failed', operation_id: operationId,
    error: { code: 'closed_command_identity_unconfirmed' },
    meaning: 'The closed Session cannot establish this exact command exit. Check the original execution, thread, item, process and any supplied custody ID. No command was started or controlled.' })
  let match: JsonObject | undefined
  for (const [id, session] of Object.entries(closed)) {
    for (const command of session.commands) {
      if (command.itemId !== itemId) continue
      if (match || session.lostSession || session.unsubmittedInitialTurnSha256 !== undefined
          || !id || session.custodyId !== id || session.executionId !== executionId || session.nativeThreadId !== threadId
          || (custodyId !== undefined && custodyId !== id) || !Number.isFinite(Date.parse(session.closedAt))
          || !Number.isSafeInteger(session.finalCommandSequence) || (session.finalCommandSequence ?? 0) < 1
          || command.processId !== processId || !command.turnId || !['completed', 'failed'].includes(command.status)
          || command.descendantStatus !== 'settled' || !Number.isSafeInteger(command.exitCode)) return unavailable()
      match = { custody_id: id, closed_at: session.closedAt, turn_id: command.turnId, item_id: itemId,
        process_id: processId, status: command.status, exit_code: command.exitCode, descendant_status: command.descendantStatus }
    }
  }
  if (!match) return custodyId !== undefined && Object.hasOwn(closed, custodyId) ? unavailable() : null
  return { status: 'historical_exit', operation_id: operationId, execution_id: executionId, native_thread_id: threadId,
    historical_exit: match, source_command_matches: null, result: null,
    meaning: 'The original Session closed. Only the process exit and settled descendants are known. No output, source comparison, control or proof of a saved or completed calculation is available from this poll. For registered work use list and read to check the original receipt and any continuation.' }
}

/** The production calculation-stop adapter is shared with the recovery
 * integration checks. Missing native custody alone never proves safe stopping. */
export function createParticipantCalculationStop(
  host: Pick<ParticipantMissionHost, 'lookupExecution' | 'boundaryForExecution'>,
  calculations: ParticipantCalculations, activePauses: () => readonly Pick<ParticipantPause, 'operation_id' | 'reason'>[] = () => [],
): ParticipantToolOwners['stopCalculations'] {
  return async (executionId, pauseOperationId, closedCustodyId, quotaOnly = false, options) => {
    const pauses = activePauses()
    const originalPause = pauses.find(pause => pause.operation_id === pauseOperationId)
    // A quota denial may own this stop pass while a separate deliberate hold
    // requires a full park. Keep the original ID on every command operation.
    const deliberate = originalPause?.reason === 'quota' ? pauses.find(pause => pause.reason !== 'quota') : originalPause
    // A confirmed failure in an already closed Session predates this stop.
    // Any installed operational hold can verify it without controlling a command.
    const acceptClosedFailure = originalPause !== undefined
    const withFailureBasis = (result: JsonObject): JsonObject =>
      !quotaOnly && deliberate && deliberate !== originalPause && Array.isArray(result.calculations)
        && result.calculations.some(report => report.state === 'failed_without_receipt')
        ? { ...result, deliberate_pause_operation_id: deliberate.operation_id } : result
    const execution = host.lookupExecution(executionId)
    const boundary = host.boundaryForExecution(executionId)
    if (closedCustodyId !== undefined) {
      const closed = execution?.closedNativeCustodies[closedCustodyId]
      if (boundary || !execution?.nativeThreadId || execution.nativeCustodyId !== closedCustodyId
          || closed?.custodyId !== closedCustodyId || closed.executionId !== executionId
          || closed.nativeThreadId !== execution.nativeThreadId) {
        return { status: 'pending', reason: 'closed_original_execution_custody_unavailable' }
      }
      const members = [execution, ...Object.values(execution.nativeHelpers ?? {})]
      const memberIds = new Set(members.map(member => member.nativeThreadId))
      if ((await calculations.listForExecution(executionId)).some(record => record.registeredBy.participantId !== execution.participantId
          || !memberIds.has(record.registeredBy.nativeThreadId))) return { status: 'pending', reason: 'closed_calculation_native_member_unknown' }
      const outcomes: JsonObject[] = []
      for (const member of members) {
        const original = member.nativeCustodyId === null ? undefined : member.closedNativeCustodies[member.nativeCustodyId]
        if (!original || original.executionId !== executionId || original.nativeThreadId !== member.nativeThreadId) {
          return { status: 'pending', reason: 'closed_helper_execution_custody_unavailable', native_thread_id: member.nativeThreadId }
        }
        outcomes.push(await calculations.reconcileClosedCustody({ participantId: execution.participantId, executionId,
          nativeThreadId: member.nativeThreadId! }, original, Object.values(member.closedNativeCustodies), pauseOperationId, acceptClosedFailure))
      }
      if (outcomes.length === 1) return withFailureBasis(outcomes[0]!)
      return withFailureBasis({ status: outcomes.every(outcome => outcome.status === 'ready') ? 'ready' : 'pending', members: outcomes,
        calculations: outcomes.flatMap(outcome => Array.isArray(outcome.calculations) ? outcome.calculations : []),
        unregistered_pending_commands: outcomes.flatMap(outcome => Array.isArray(outcome.unregistered_pending_commands) ? outcome.unregistered_pending_commands : []) })
    }
    if (!execution?.nativeThreadId || !boundary) return { status: 'pending', reason: 'original_execution_custody_unavailable' }
    const registered = await calculations.listForExecution(executionId)
    const outcomes: JsonObject[] = []
    const failed: Array<{ record: CalculationRecord; outcome: CalculationDisposition; report: JsonObject }> = []
    const continuing: ManagedParticipantContinuingCommand[] = []
    const unverifiedTerminals: (ManagedParticipantContinuingCommand & { calculationId: string; exitCode: number | null })[] = []
    const historicalTerminals: (ManagedParticipantContinuingCommand & { exitCode: number; closed?: ParticipantClosedNativeCustody })[] = []
    for (const record of registered) {
      const member = resolveParticipantCalculationMember(execution, record.registeredBy).custody
      const custodyId = record.launchScope.custodyId
      const closed = member.closedNativeCustodies[custodyId]
      const outcome = await calculations.stop(executionId, record.plan.calculationId, pauseOperationId, closed, quotaOnly, acceptClosedFailure)
      const report = { calculation_id: record.plan.calculationId, ...outcome }
      outcomes.push(report)
      if (!quotaOnly && deliberate && outcome.state === 'pending' && outcome.nativeOutcome?.result?.exited && !closed) {
        const bound = await calculations.read(executionId, record.plan.calculationId)
        if (bound && isDeepStrictEqual(bound.observation, outcome)) failed.push({ record: bound, outcome, report })
      }
      if (outcome.state === 'historical_terminal' && outcome.target && outcome.disposition === 'unresolved'
          && outcome.receipt === null && outcome.files.length === 0) {
        const exitCode = outcome.nativeOutcome?.result?.exitCode
        // Without a prior Host pin, only the calculation owner's authenticated
        // stopped-recovery reader can return this state for an original natural exit.
        const proved = record.retainedTerminal ? isPriorTerminalMaterialUnavailable(record, outcome, pauseOperationId)
          : record.stop === null && record.observation?.state === 'pending'
            && outcome.nativeOutcome?.custodyId === custodyId && outcome.nativeOutcome.executionId === executionId
            && isDeepStrictEqual(record.observation.nativeOutcome, outcome.nativeOutcome)
            && isDeepStrictEqual(record.observation.settlement, outcome.settlement)
            && isDeepStrictEqual(record.target, outcome.target)
        if (proved && typeof exitCode === 'number') historicalTerminals.push({ ...outcome.target, custodyId, exitCode, closed })
      }
      if (quotaOnly && outcome.target && outcome.nativeOutcome && outcome.nativeOutcome.custodyId === member.nativeCustodyId
          && outcome.nativeOutcome.custodyId === record.launchScope.custodyId && outcome.target.executionId === executionId
          && outcome.target.nativeThreadId === member.nativeThreadId && outcome.target.participantId === execution.participantId) {
        const { nativeThreadId, turnId, itemId, processId } = outcome.target
        const target = { executionId, nativeThreadId, custodyId: record.launchScope.custodyId, turnId, itemId, processId }
        const native = outcome.nativeOutcome.result
        if (outcome.state === 'continuing') continuing.push(target)
        else if (native?.exited && outcome.disposition === 'unresolved' && record.plan.quotaPolicy === 'finish_local') {
          // The first stop may itself have bound a launch whose command already exited.
          const original = record.target ? record : await calculations.read(executionId, record.plan.calculationId)
          if (original && hasUnverifiedLocalExit(original, outcome)) {
            unverifiedTerminals.push({ ...target, calculationId: record.plan.calculationId, exitCode: native.exitCode })
          }
        }
      }
    }
    const covered = new Set(outcomes.flatMap(outcome => outcome.target
      ? [JSON.stringify([text(object(outcome.target).nativeThreadId), text(object(outcome.target).itemId)])] : []))
    const readObservation = (state: ManagedParticipantState) => {
      const members = [state, ...(state.internalHelpers ?? [])]
      const pending = members.flatMap(member => member.commands.filter(command => !(command.status === 'declined' && command.processId === null)
        && (command.status === 'inProgress' || command.descendantStatus !== 'settled')).map(command => ({ nativeThreadId: member.threadId, ...command })))
      const unknown = pending.filter(command => !covered.has(JSON.stringify([command.nativeThreadId, command.itemId])))
      const missing = Object.values(execution.nativeHelpers ?? {}).filter(helper => !helper.closedNativeCustodies[helper.nativeCustodyId]
        && !members.some(member => member.threadId === helper.nativeThreadId && member.control?.custodyId === helper.nativeCustodyId))
      const unlaunchedIsSafe = members.every(member => member.freshness === 'fresh' && member.control?.held === true && member.control.admittedTools === 0)
        && (state.control?.familyAdmittedTools ?? 0) === 0 && (state.control?.familyActiveInference ?? 0) === 0
        && (state.control?.familyActiveOwnerOperations ?? 0) === 0
      return { actual: state, members, pending, unknown, missing, unlaunchedIsSafe }
    }
    let observed = readObservation(await boundary.readManagedParticipantState(execution.nativeThreadId))
    if (options?.stopUnregisteredCommands === true && !quotaOnly && typeof boundary.controlManagedCommand === 'function') {
      const targets: Array<{ threadId: string; custodyId: string; itemId: string; processId: string }> = []
      if ((observed.actual.control?.familyAdmittedTools ?? 0) === 0) {
        for (const command of observed.unknown) {
          if (command.status !== 'inProgress' || command.processId === null) continue
          const member = observed.members.find(candidate => candidate.threadId === command.nativeThreadId)
          if (!member || member.freshness !== 'fresh' || member.control?.held !== true
              || !member.control.custodyId || member.control.admittedTools !== 0) continue
          targets.push({ threadId: member.threadId, custodyId: member.control.custodyId, itemId: command.itemId, processId: command.processId })
        }
      }
      let dispatched = 0
      for (const target of targets) {
        const operationId = hash(JSON.stringify(['host-unregistered-sigterm-v1', pauseOperationId, executionId,
          target.threadId, target.custodyId, target.itemId, target.processId]))
        try {
          await boundary.controlManagedCommand(target.threadId, {
            operationId, custodyId: target.custodyId, itemId: target.itemId, processId: target.processId, action: 'sigterm',
          })
          dispatched += 1
        } catch {
          // Leave the command pending for the next readback/pass rather than promoting settlement.
        }
      }
      if (dispatched > 0) {
        const deadline = Date.now() + 3_000
        for (;;) {
          observed = readObservation(await boundary.readManagedParticipantState(execution.nativeThreadId))
          const allSettled = targets.every(target => {
            const member = observed.members.find(candidate => candidate.threadId === target.threadId)
            const current = member?.commands.find(command => command.itemId === target.itemId && command.processId === target.processId)
            return current !== undefined && current.status !== 'inProgress' && current.descendantStatus === 'settled'
          })
          if (allSettled || Date.now() >= deadline) break
          await new Promise(resolve => setTimeout(resolve, Math.min(100, Math.max(0, deadline - Date.now()))))
        }
      }
    }
    const { actual, members, pending, unknown, missing, unlaunchedIsSafe } = observed
    for (const { record, outcome, report } of failed) {
      const member = members.find(candidate => candidate.threadId === record.registeredBy.nativeThreadId)
      if (member?.freshness === 'fresh' && member.control?.held && member.control.custodyId
          && await isFailedCalculationWithoutReceipt(record, outcome, { executionId: member.executionId, nativeThreadId: member.threadId,
            custodyId: member.control.custodyId, commands: member.commands })) report.state = 'failed_without_receipt'
    }
    const completed = outcomes.filter(outcome => outcome.state === 'stopped' || outcome.state === 'physically_closed' || outcome.state === 'failed_without_receipt'
      || (unlaunchedIsSafe && outcome.state === 'not_launched'))
    const coveredFamily = members.every(member => member.freshness === 'fresh' && member.commandCoverage !== 'recovered_partial')
      && missing.length === 0 && unknown.length === 0
    // The subsequent native park verifies this same set at its own observation boundary.
    // A process that exits between these reads is collected on the next original poll.
    const stillRunning = continuing.every(target => members.some(member => member.executionId === target.executionId
      && member.threadId === target.nativeThreadId && member.control?.custodyId === target.custodyId
      && member.commands.some(command => command.status === 'inProgress' && command.exitCode === null
        && command.turnId === target.turnId && command.itemId === target.itemId && command.processId === target.processId)))
    const settledTerminal = (target: ManagedParticipantContinuingCommand & { exitCode: number | null; closed?: ParticipantClosedNativeCustody }) => {
      const live = members.find(member => member.executionId === target.executionId && member.threadId === target.nativeThreadId
        && member.control?.custodyId === target.custodyId)
      const closed = target.closed
      const commands = live?.commands ?? (closed?.executionId === target.executionId && closed.nativeThreadId === target.nativeThreadId
        && closed.custodyId === target.custodyId ? closed.commands : [])
      return commands.some(command => ['completed', 'failed'].includes(command.status) && command.exitCode === target.exitCode
        && command.descendantStatus === 'settled' && command.turnId === target.turnId && command.itemId === target.itemId && command.processId === target.processId)
    }
    const exited = unverifiedTerminals.every(settledTerminal)
    // An earlier verified calculation can be physically over even after its files
    // are gone. Its own disposition remains unresolved and supplies no current checkpoint.
    const settledCount = completed.length + historicalTerminals.filter(settledTerminal).length
    const ready = coveredFamily && pending.length === 0 && settledCount === outcomes.length
    const quotaSettled = coveredFamily && stillRunning && exited && pending.length === continuing.length
      && settledCount + continuing.length + unverifiedTerminals.length === outcomes.length
    let status = 'pending'
    if (ready) status = 'ready'
    else if (quotaSettled && continuing.length) status = 'continuing_local'
    else if (quotaSettled && unverifiedTerminals.length) status = 'local_terminal_unverified'
    return withFailureBasis({ status, ...(status === 'continuing_local' ? { continuing_targets: continuing } : {}),
      ...(quotaSettled && unverifiedTerminals.length ? { unverified_terminals: unverifiedTerminals } : {}),
      calculations: outcomes, unregistered_pending_commands: unknown,
      unresolved_native_helpers: missing.map(helper => helper.nativeThreadId),
      command_coverage: actual.commandCoverage, observed_at: actual.observedAt })
  }
}

function codexMeter(value: ManagedCapacityObservation) {
  // The native Codex meter is explicit. A legacy unlabelled single bucket is the
  // previous account/rateLimits response. Unrelated named meters do not govern
  // this Mission merely because they are present in the same account response.
  return value.buckets.find(item => item.limitId === 'codex')
    ?? (value.buckets.length === 1 && value.buckets[0]?.limitId === null ? value.buckets[0] : undefined)
}

/** An allowance read is not proof that a model request will be accepted. */
export function interpretParticipantCapacity(value: ManagedCapacityObservation, accountBinding: string): ParticipantCapacityObservation {
  const bucket = codexMeter(value)
  let availability: ParticipantCapacityObservation['availability'] = 'unknown'
  let reset: number | null = null
  if (bucket) {
    const windows = [bucket.primary, bucket.secondary].filter(window => window !== null)
    const exhausted = windows.filter(window => window.usedPercent >= 100)
    const individualExhausted = bucket.individualLimit !== null && bucket.individualLimit.remainingPercent <= 0
    const reached = bucket.rateLimitReachedType !== null || bucket.spendControlReached === true
    if (reached || exhausted.length || individualExhausted) availability = 'unavailable'
    else if (windows.length > 0 && windows.every(window => window.usedPercent < 100)
      && (bucket.individualLimit === null || bucket.individualLimit.remainingPercent > 0)) availability = 'available'
    const resets = exhausted.flatMap(window => window.resetsAt === null ? [] : [window.resetsAt])
    if (individualExhausted && bucket.individualLimit) resets.push(bucket.individualLimit.resetsAt)
    if (resets.length) reset = Math.max(...resets)
  }
  return { account_binding: accountBinding, observation_id: randomUUID(), observed_at: value.observedAt,
    fresh: true, availability, reset_at: reset === null ? null : new Date(reset * 1000).toISOString(), native_account_id: value.accountId }
}


/** Single operator, with no external registration, identity lookup or reassignment. */
export async function readSelectedParticipantAllowance(
  selectedModel: string,
  readNative: () => Promise<ManagedCapacityObservation | null>,
  onVerifiedNative?: (native: ManagedCapacityObservation) => void,
): Promise<JsonObject> {
  const identity = () => ({
    deployment_id: null, selected_account_id: null, selection_revision: null, email: null, selected_model: selectedModel,
  })
  const unavailable = (reason: string): JsonObject => ({
    ...identity(), status: 'unavailable', reason, observed_at: null, meters: [], reset_credit_count: null,
  })
  let native: ManagedCapacityObservation | null
  try { native = await readNative() } catch { return unavailable('provider_read_unavailable') }
  if (!native) return unavailable('no_attached_account_connection')
  onVerifiedNative?.(native)
  const ordinary = codexMeter(native)
  // Pinned native Codex watches ordinary usage and meters named for the
  // selected model. The map key is the billing meter, not necessarily the model.
  const applicable = native.buckets.filter(meter => meter === ordinary || meter.limitName === selectedModel)
  if (!applicable.length) return unavailable('applicable_meter_unavailable')
  const projectWindow = (window: ManagedCapacityWindow | null) => window === null ? null : ({
    used_percent: window.usedPercent, remaining_percent: Math.max(0, Math.min(100, 100 - window.usedPercent)),
    window_duration_minutes: window.windowDurationMins, resets_at_unix: window.resetsAt,
  })
  const meters = applicable.map(meter => ({
    scope: meter === ordinary ? 'codex' : 'selected_model', limit_id: meter.limitId, limit_name: meter.limitName,
    primary: projectWindow(meter.primary), secondary: projectWindow(meter.secondary),
    individual_limit: meter.individualLimit === null ? null : {
      remaining_percent: meter.individualLimit.remainingPercent, resets_at_unix: meter.individualLimit.resetsAt },
    rate_limit_reached_type: meter.rateLimitReachedType, spend_control_reached: meter.spendControlReached,
  }))
  return { ...identity(), status: 'observed', reason: null, observed_at: native.observedAt, meters,
    reset_credit_count: native.resetCreditCount ?? null }
}

/** Prefer an already attached participant boundary; otherwise lazily open and
 * reuse the Host-owned read-only capacity reader while initialized and open. */
export async function readParticipantAllowanceConnection(owners: {
  isInitialized(): boolean
  isClosing(): boolean
  matchesAccountHome(): Promise<boolean>
  attachedBoundary(): ParticipantNativeExecution | null
  readers: Pick<ParticipantReadonlyReaders, 'read'>
  workspaceRoot: string
}): Promise<ManagedCapacityObservation | null> {
  if (!owners.isInitialized() || owners.isClosing()) return null
  if (!(await owners.matchesAccountHome()) || owners.isClosing()) return null
  const attached = owners.attachedBoundary()
  if (attached) return attached.readCapacity(undefined, { liveAllowance: true })
  try {
    return await owners.readers.read('capacity', owners.workspaceRoot, boundary => boundary.readCapacity(undefined, { liveAllowance: true }))
  } catch (error) {
    if (owners.isClosing()) return null
    throw error
  }
}

/** Resolve the native account attribution for a live quota denial without
 * ever discarding the denial hold when live capacity or disk reads fail. */
export async function resolveQuotaDenialAttribution(owners: {
  cached: ParticipantCapacityObservation | null
  readCapacity(): Promise<ParticipantCapacityObservation>
}): Promise<{ native_account_id: string | null; reset_at: string | null }> {
  let nativeAccountId = owners.cached?.native_account_id ?? null
  let resetAt = owners.cached?.availability === 'unavailable' ? (owners.cached.reset_at ?? null) : null
  if (!nativeAccountId) {
    try {
      const current = await owners.readCapacity()
      nativeAccountId = current.native_account_id ?? null
      if (current.availability === 'unavailable') resetAt = current.reset_at ?? null
    } catch {
      // Transient capacity read failure must not drop or delay the native-denial hold.
    }
  }
  return { native_account_id: nativeAccountId, reset_at: resetAt }
}

const RECOVERY_TERMINALS = new Set(['published', 'source_available', 'no_newer_cut', 'safe_skip', 'unsafe_failure'])

function recoveryEffect(value: JsonObject, operationId: string): ParticipantControlEffect {
  if (value.operation_id !== operationId) throw new Error('participant_runtime_recovery_identity_mismatch')
  if (RECOVERY_TERMINALS.has(String(value.status))) return { state: 'completed', result: value }
  if (value.status === 'acquired' || value.status === 'outcome_unresolved') return { state: 'pending', result: value }
  throw new Error('participant_runtime_recovery_result_invalid')
}

function inspectionOnlyCallbacks(): ParticipantBoundaryCallbacks {
  const rejected = async (): Promise<never> => { throw new Error('participant_runtime_readonly_boundary_effect_rejected') }
  return {
    onGoalEpochDiagnostic: () => undefined,
    onExecutionObservation: () => undefined,
    isIndependentDynamicToolRead: () => false,
    onDynamicToolCall: rejected,
    onNativeMaterialObserved: rejected,
    onGoalTermination: rejected,
    onMissionFence: rejected,
    onManagedParticipantIdentityMaterialized: rejected,
    onManagedParticipantBeforeRelease: rejected,
    mayReleaseManagedParticipant: () => false,
    onParticipantInputOpportunity: () => undefined,
  }
}

export interface ParticipantRuntime {
  host: ParticipantMissionHost
  control: ParticipantControl
  server: ParticipantControlServer
  beginShutdown(operationId?: string): string
  close(): Promise<void>
}

/** Keeps the operator route and custody available until the actual owners close. */
export class ParticipantRuntimeClosure {
  closing = false
  closed = false
  failure: string | null = null
  private attempt: Promise<void> | null = null
  private phase = 0

  constructor(private readonly owners: {
    settleOriginals(): Promise<void>
    closeHost(): Promise<void>
    closeReaders(): Promise<void>
    closeServer(): Promise<void>
  }) {}

  close(): Promise<void> {
    if (this.attempt) return this.attempt
    this.closing = true
    const steps = [this.owners.settleOriginals, this.owners.closeHost, this.owners.closeReaders, this.owners.closeServer]
    const attempt = (async () => {
      try {
        while (this.phase < steps.length) {
          await steps[this.phase]!()
          this.phase += 1
        }
        this.closed = true
      } catch (error) {
        this.failure = 'participant_runtime_owner_close_failed'
        throw error
      }
    })().finally(() => {
      // A later explicit owner close can reconcile the unfinished phase. Earlier
      // successful phases and the original failure remain retained.
      if (!this.closed && this.attempt === attempt) this.attempt = null
    })
    this.attempt = attempt
    return attempt
  }
}

/** These App Servers perform only authenticated reads, never research turns. */
export class ParticipantReadonlyReaders {
  private readonly entries = new Map<string, { boundary: ParticipantNativeExecution;
    opening: Promise<ParticipantNativeExecution>; closing: Promise<void> | null; failure: string | null }>()
  constructor(private readonly owners: {
    create(workspace: string): ParticipantNativeExecution
    validateSelection(): Promise<void>
    isClosing(): boolean
  }) {}

  status(): JsonObject[] { return [...this.entries].map(([owner, entry]) => ({ owner, failure: entry.failure })) }

  existing(key: string): Promise<ParticipantNativeExecution> | null {
    const entry = this.entries.get(key)
    return !this.owners.isClosing() && entry && !entry.closing && entry.failure === null ? entry.opening : null
  }

  private async get(key: string, workspace: string): Promise<ParticipantNativeExecution> {
    if (this.owners.isClosing()) throw new Error('participant_runtime_closing')
    await this.owners.validateSelection()
    if (this.owners.isClosing()) throw new Error('participant_runtime_closing')
    const old = this.entries.get(key)
    if (old) {
      if (old.closing) { await old.closing; return this.get(key, workspace) }
      if (old.failure === null) return old.opening
      await this.close(key, old.boundary)
    }
    if (this.owners.isClosing()) throw new Error('participant_runtime_closing')
    const concurrent = this.entries.get(key)
    if (concurrent) return concurrent.opening
    const boundary = this.owners.create(workspace)
    const entry = { boundary, opening: null as unknown as Promise<ParticipantNativeExecution>,
      closing: null as Promise<void> | null, failure: null as string | null }
    entry.opening = (async () => {
      try {
        await boundary.start()
        if (this.owners.isClosing()) throw new Error('participant_runtime_closing')
        return boundary
      } catch (error) {
        entry.failure = 'readonly_reader_start_or_containment_failed'
        try {
          await boundary.stop()
          if (this.entries.get(key) === entry) this.entries.delete(key)
        } catch { /* Keep the exact created process in owner custody. */ }
        throw error
      }
    })()
    this.entries.set(key, entry)
    return entry.opening
  }

  async read<T>(key: string, workspace: string, operation: (boundary: ParticipantNativeExecution) => Promise<T>): Promise<T> {
    const boundary = await this.get(key, workspace)
    try { return await operation(boundary) }
    catch (error) { await this.close(key, boundary); throw error }
  }

  private async close(key: string, expected: ParticipantNativeExecution): Promise<void> {
    const entry = this.entries.get(key)
    if (!entry || entry.boundary !== expected) return
    if (entry.closing) return entry.closing
    const closing = (async () => {
      await entry.opening.catch(() => undefined)
      if (this.entries.get(key) !== entry) return
      try {
        await entry.boundary.stop()
        if (this.entries.get(key) === entry) this.entries.delete(key)
      } catch (error) { entry.failure = 'readonly_reader_close_unresolved'; throw error }
    })().finally(() => { if (entry.closing === closing) entry.closing = null })
    entry.closing = closing
    return closing
  }

  async closeAll(): Promise<void> {
    const outcomes = await Promise.allSettled([...this.entries].map(([key, entry]) => this.close(key, entry.boundary)))
    const failure = outcomes.find((result): result is PromiseRejectedResult => result.status === 'rejected')
    if (failure) throw failure.reason
  }
}

/** Called only after main has acquired the existing exclusive Mission runtime lock. */
export async function createParticipantRuntime(
  config: MissionHostConfig,
  bridge: ParticipantMissionOwnerBridge,
  boundaryFactory: ParticipantBoundaryFactory,
  observer: MissionExecutionObserver | null = null,
  notifications: ParticipantNotifications | null = null,
  onControlReady?: (control: ParticipantControl) => void | Promise<void>,
  options?: { researchActivity?: () => unknown; onBeforeAdmission?: () => Promise<void>; peerDiscussBackend?: Role1PeerBackend },
): Promise<ParticipantRuntime> {
  const host = new ParticipantMissionHost(config, bridge, boundaryFactory, observer, undefined, notifications)
  const accountHome = await fs.promises.realpath(config.codexHome)
  const accountBinding = hash(accountHome)
  const binding = { mission_id: config.missionId, release_sha: config.releaseSha, workspace_root: config.missionWorkspaceRoot }
  let restrictions: ParticipantControlSnapshot | null = null
  let initialized = false
  let closing = false
  let closed = false
  let closeFailure: string | null = null
  let closeAttemptActive = false
  let capacityDue = 0
  let capacityBackoffMs = 60_000
  let fastCapacityBackoffMs = 2_000
  let capacityRead: Promise<ParticipantCapacityObservation> | null = null
  let lastCapacity: ParticipantCapacityObservation | null = null
  let decisions: ParticipantDecisionDelivery | undefined
  const observeRestrictions = (snapshot: ParticipantControlSnapshot): void => {
    // A gap can follow an uncertain state-file write. Even if both endpoints
    // are quota-only, participants may have run between those observations.
    if (restrictions && snapshot.revision !== restrictions.revision + 1) host.setQuotaParkingActive(false)
    restrictions = snapshot
    decisions?.update()
    if (initialized) void bridge.setWalLifetime?.(!control.activationBlocked())
    host.setQuotaParkingActive(snapshot.pauses.length > 0 && snapshot.pauses.every(pause => pause.reason === 'quota'))
  }
  const readers = new ParticipantReadonlyReaders({
    create: workspace => boundaryFactory.create(workspace, inspectionOnlyCallbacks()),
    validateSelection: async () => {
      assertSelectedAccountAvailable(config.codexHome)
      if (await fs.promises.realpath(config.codexHome) !== accountHome) throw new Error('participant_control_account_changed')
    },
    isClosing: () => closing || closed,
  })
  const activeSources = new Map<string, Promise<ParticipantControlEffect>>()
  const sourceProgress = new Map<string, JsonObject>()
  let workspaceIdentity: Promise<string> | null = null

  const readCapacity = async (): Promise<ParticipantCapacityObservation> => {
    if (capacityRead) return capacityRead
    const reading = (async () => {
      assertSelectedAccountAvailable(config.codexHome)
      if (await fs.promises.realpath(config.codexHome) !== accountHome) throw new Error('participant_control_account_changed')
      const native = await readers.read('capacity', config.missionWorkspaceRoot, boundary => boundary.readCapacity())
      const actual = interpretParticipantCapacity(native, accountBinding)
      lastCapacity = actual
      return actual
    })()
    capacityRead = reading
    try { return await reading }
    finally { if (capacityRead === reading) capacityRead = null }
  }

  const sourceRequest = async (request: ParticipantControlRequest): Promise<RecoverySourceRequest> => {
    if (request.binding.mission_id !== binding.mission_id || request.binding.release_sha !== binding.release_sha
      || request.binding.workspace_root !== binding.workspace_root) throw new Error('participant_runtime_original_recovery_binding_changed')
    if (workspaceIdentity === null) {
      const reading = bridge.readOrganization({ mode: 'workspace_binding' }).then(value => {
        if (value.mission_id !== config.missionId) throw new Error('participant_runtime_workspace_identity_mismatch')
        return text(value.workspace_root_identity)
      }).catch(error => { if (workspaceIdentity === reading) workspaceIdentity = null; throw error })
      workspaceIdentity = reading
    }
    const identity = await workspaceIdentity
    return {
      operation_id: request.operation_id, mission_id: config.missionId, expected_release_sha: config.releaseSha,
      expected_workspace_root_identity: identity,
      protected_cut: request.input.protected_cut as RecoverySourceRequest['protected_cut'],
      protected_position: request.input.protected_position as RecoverySourceRequest['protected_position'],
    }
  }

  const prepareSource = (request: ParticipantControlRequest, updatePreemption?: AbortSignal): Promise<ParticipantControlEffect> => {
    const previous = activeSources.get(request.operation_id)
    if (previous) return previous
    const operation = (async () => {
      if (!initialized || closing || closed || control.isShuttingDown()) throw new Error('participant_control_admission_closed')
      const exactRequest = await sourceRequest(request)
      if (updatePreemption?.aborted) return preemptedBeforeSourceDispatch(request.operation_id)
      let finalized!: (value: RecoverySourceFinalizerObservation) => void
      const finalizer = new Promise<RecoverySourceFinalizerObservation>(resolve => { finalized = resolve })
      const early = await control.acquireRecoverySource(() => {
        if (updatePreemption?.aborted) return Promise.resolve(preemptedBeforeSourceDispatch(request.operation_id).result)
        if (!initialized || closing || closed || control.isShuttingDown()) throw new Error('participant_control_admission_closed')
        return bridge.prepareRecoverySource(exactRequest, undefined, {
          updatePreemption, finalizer: finalized,
          progress: value => { sourceProgress.set(request.operation_id, { ...value, observed_at: new Date().toISOString() }) },
        })
      })
      if (early.status !== 'acquired') return recoveryEffect(early, request.operation_id)
      // Native child collection, verification and publication are distinct from
      // snapshot acquisition. A disconnected operator cannot cancel this owner.
      const terminal = await finalizer
      if (terminal.result?.status === 'unsafe_failure') return recoveryEffect(terminal.result, request.operation_id)
      if (!terminal.result || terminal.continuationSafety !== 'safe' || terminal.error !== null) {
        return { state: 'unknown' as const, result: { operation_id: request.operation_id,
          status: 'outcome_unresolved', phase: 'finalizer', continuation_safety: terminal.continuationSafety,
          process_exit_code: terminal.process.exitCode, owner_result: terminal.result } }
      }
      return recoveryEffect(terminal.result, request.operation_id)
    })()
    activeSources.set(request.operation_id, operation)
    void operation.finally(() => {
      if (activeSources.get(request.operation_id) === operation) { activeSources.delete(request.operation_id); sourceProgress.delete(request.operation_id) }
    }).catch(() => undefined)
    return operation
  }

  const reconcileSource = async (original: ParticipantControlOperationRecord): Promise<ParticipantControlEffect> => {
    if (activeSources.has(original.request.operation_id)) return { state: 'pending', result: {
      operation_id: original.request.operation_id, status: 'outcome_unresolved', phase: 'active_host_finalizer',
    } }
    // This owner proves the original operation's surviving state under its own
    // source/execution exclusion. It never prepares another snapshot or copy.
    const value = await bridge.reconcileRecoverySource(await sourceRequest(original.request))
    return recoveryEffect(value, original.request.operation_id)
  }

  const sourceReadiness = async (): Promise<JsonObject> => {
    const pending = await control.pendingOperations('prepare_recovery_source')
    const results: JsonObject[] = []
    for (const original of pending) {
      const current = await control.execute({ operation_id: randomUUID(), operation: 'operation', binding,
        input: { operation_id: original.request.operation_id } })
      const record = object(current.operation)
      const result = record.result === null ? null : object(record.result)
      if (record.state !== 'completed' || result?.status === 'unsafe_failure') results.push({
        operation_id: original.request.operation_id, state: record.state, result,
        progress: sourceProgress.get(original.request.operation_id) ?? null,
      })
    }
    for (const id of activeSources.keys()) if (!results.some(row => row.operation_id === id)) {
      results.push({ operation_id: id, state: 'pending', result: { phase: 'active_host_finalizer' }, progress: sourceProgress.get(id) ?? null })
    }
    return { status: results.length ? 'pending' : 'ready', operations: results }
  }

  const stop = async (reason: 'quota' | 'operator' | 'maintenance', pauseOperationId: string): Promise<ParticipantControlEffect> => {
    if (!initialized) return { state: 'pending', result: { status: 'pending', reason: 'initialization_in_progress' } }
    if (closed) return { state: 'completed', result: { status: 'stopped', owner_closed: true } }
    if (closing && closeAttemptActive) return { state: 'pending', result: { status: 'pending', reason: 'participant_runtime_closing' } }
    const detached = bridge.setWalLifetime?.(false)
    const recoveryRead = async (): Promise<JsonObject> => {
      try { return await sourceReadiness() }
      catch { return { status: 'pending', reason: 'original_source_reconciliation_unavailable' } }
    }
    // An unsafe source continuation can fence ordinary Core reporting. Give
    // that exact owner a chance to settle its original before parking reports,
    // and still reconcile it if participant parking/reporting itself fails.
    await recoveryRead()
    let participants: JsonObject
    try { participants = await host.pause(reason === 'quota' ? 'usage_limited' : 'operator_stop', pauseOperationId) }
    catch (error) { participants = { status: 'pending', reason: 'participant_stopping_outcome_unresolved',
      failure: host.describeFailure(error), custody: await host.readStatus() } }
    const recovery = await recoveryRead()
    await detached
    const achieved = recovery.status === 'ready' && (participants.status === 'stopped'
      || (reason === 'quota' && participants.status === 'inference_held'))
    return { state: achieved ? 'completed' : 'pending',
      result: { status: achieved ? participants.status : 'pending', participants, recovery } }
  }

  const control: ParticipantControl = new ParticipantControl({ directory: path.join(config.runtimeDir, 'participant-control'), binding, accountBinding,
    owners: {
      closeNativeAdmission: pauseId => { void host.closeNativeAdmission(pauseId) },
      stop: pause => stop(pause.reason, pause.operation_id),
      canReleaseAdmission: () => initialized && !closing && !closed,
      role1Requests: {
        send: (id, body, references) => communications.sendRole1Request(config.missionId, id, body, references),
        read: id => communications.readRole1Request(config.missionId, id),
      },
      prepareResume: async (_request, pauses): Promise<{ ready: boolean; result: JsonObject }> => {
        if (!initialized || closing || closed || control.isShuttingDown()) return { ready: false, result: { status: 'pending',
          reason: !initialized ? 'initialization_in_progress' : 'participant_runtime_closing' } }
        const unresolvedStops = await control.settlePauseStops(pauses)
        const participants = await host.prepareResume()
        const recovery = await sourceReadiness()
        return { ready: initialized && !closing && !closed && !control.isShuttingDown() && unresolvedStops.length === 0 && participants.status === 'ready' && recovery.status === 'ready',
          result: { participants, recovery, unresolved_stop_operation_ids: unresolvedStops } }
      },
      prepareRecoverySource: prepareSource,
      reconcileOperation: async (original): Promise<ParticipantControlEffect | { state: 'not_started'; result: JsonObject }> => {
        if (original.request.operation === 'prepare_recovery_source') return reconcileSource(original)
        if (original.request.operation === 'pause') return stop(original.request.input.reason as 'quota' | 'operator' | 'maintenance', original.request.operation_id)
        if (original.request.operation === 'resume') {
          const selected = original.request.input.pause_operation_ids as string[]
          const remaining = (await control.snapshot()).pauses.filter(pause => selected.includes(pause.operation_id))
          if (!remaining.length) return { state: 'completed', result: { status: 'already_released', released_pause_operation_ids: selected } }
          // prepareResume is read-only. Persisted still-active exact pause IDs
          // prove that their release did not commit; recheck that original release.
          return { state: 'not_started', result: { status: 'pause_release_not_committed', remaining_pause_operation_ids: remaining.map(pause => pause.operation_id) } }
        }
        return { state: 'unknown', result: { status: 'owner_outcome_unknown' } }
      },
      readCapacity,
      readWorkerTransfer: async (id, parked) => initialized && !closing && !closed && !control.isShuttingDown()
        ? host.readWorkerTransfer(id, parked) : null,
      // The current deployment's native auth manager retains its ordinary guarded
      // renewal. Observation does not select/copy credentials or consume a reset.
      readAllowance: () => readSelectedParticipantAllowance(config.expectedModel, () =>
        readParticipantAllowanceConnection({
          isInitialized: () => initialized,
          isClosing: () => closing || closed,
          matchesAccountHome: async () => await fs.promises.realpath(config.codexHome) === accountHome,
          attachedBoundary: () => host.attachedAccountBoundary(),
          readers,
          workspaceRoot: config.missionWorkspaceRoot,
        }),
        native => {
          try {
            if (fs.realpathSync(config.codexHome) === accountHome) {
              lastCapacity = interpretParticipantCapacity(native, accountBinding)
            }
          } catch { /* Preserve existing capacity cache if account home cannot be re-verified. */ }
        },
      ),
      status: async () => ({ initialized, closing, closed, shutting_down: control.isShuttingDown(), close_failure: closeFailure,
        participants: initialized ? await host.readStatus() : { status: 'initializing' }, recovery: await sourceReadiness(),
        retained_readers: readers.status(), writer: control.writerActivity(),
        wal_lifetime: bridge.walLifetimeStatus?.() ?? null,
        decision_delivery: decisions?.status() ?? null,
        research_activity: options?.researchActivity?.() ?? null, observation: observer?.store?.health?.() ?? null,
        tool_activity: host.toolActivity.read(performance.now()),
        capacity: lastCapacity, capacity_next_check_at: capacityDue > 0 ? new Date(capacityDue).toISOString() : null }),
      restrictionsChanged: snapshot => { observeRestrictions(snapshot); host.wake() },
      onShutdown: () => { decisions?.update(); void bridge.setWalLifetime?.(false); host.wake() },
    },
  })
  observeRestrictions(await control.snapshot())
  await onControlReady?.(control)

  const inspectAuthorization = async (caller: ParticipantBinding, target: { kind: 'participant' | 'responsibility' | 'assignment'; id: string },
    selection: { executionId?: string; after?: readonly [string, string]; limit?: number } = {}) => {
    const exact = selection.executionId === undefined ? null : host.lookupExecution(selection.executionId)
    if (selection.executionId !== undefined && !exact) throw new Error('participant_inspection_source_not_retained')
    const current = await bridge.readOrganization({ mode: 'inspect', ...target,
      ...(exact ? { participant_id: exact.participantId } : {
        ...(selection.after ? { after: selection.after } : {}), ...(selection.limit ? { page_size: selection.limit } : {}),
      }),
    }, caller)
    const memberRows = rows(current)
    const executions: ParticipantInspectionExecution[] = []
    for (const row of memberRows) {
      if (row.record_kind !== 'participant') continue
      const document = object(row.document)
      if (typeof document.execution_id !== 'string' || typeof document.native_thread_id !== 'string') continue
      const retained = host.lookupExecution(document.execution_id)
      if (!retained || retained.participantId !== row.record_id || retained.nativeThreadId !== document.native_thread_id) continue
      const observations: ParticipantObservationSource[] = retained.observationIncarnations.map(incarnation => ({
        selection: { mission_id: config.missionId, epoch_id: retained.executionId, root_thread_id: retained.nativeThreadId, incarnation },
        authorizedThreadIds: [document.native_thread_id as string],
        ...(incarnation === observer?.incarnation && process.env.INVOCATION_ID ? {
          sourceLiveness: { active: true, invocation_id: process.env.INVOCATION_ID },
        } : {}),
      }))
      const authoredReason = await host.settledContinuationReason(retained)
      executions.push({ participantId: retained.participantId, executionId: retained.executionId,
        nativeThreadId: document.native_thread_id, responsibilityId: retained.responsibilityId, assignmentId: retained.assignmentId,
        ...(typeof document.responsibility_id === 'string' ? { currentResponsibilityId: document.responsibility_id } : {}),
        ...(!exact ? { opening: retainedOpening(retained) } : {}),
        ...(retained.turnProgress ? { continuation: { state: retained.turnProgress.state,
          phase: retained.phase, updatedAt: retained.updatedAt, ...(authoredReason ? { authoredReason } : {}) } } : {}),
        ...(observations.length ? { observation: observations[observations.length - 1], observations } : {}),
      })
    }
    return { organization: current, executions }
  }
  const inspection = new ParticipantInspection(path.join(config.runtimeDir, 'participant-inspection'), {
    authorize: inspectAuthorization,
    listNativeItems: async (execution, options) => {
      const retained = host.lookupExecution(execution.executionId)
      if (!retained || retained.nativeThreadId !== execution.nativeThreadId) throw new Error('participant_inspection_source_not_retained')
      const live = host.boundaryForExecution(execution.executionId)
      let result
      if (live) result = await live.listManagedParticipantItems(execution.nativeThreadId, options)
      else {
        const key = `history:${execution.executionId}`
        result = await readers.read(key, retained.workspaceRoot, boundary =>
          boundary.listRetainedParticipantItems(execution.nativeThreadId, retained.request, options))
      }
      return { ...result, data: [...result.data] }
    },
  }, new LocalParticipantObservationReader({ python: config.pythonPath, sourceRoot: config.repoRoot, runtimeDir: config.runtimeDir }))

  const resolveDelivery = async (target: { kind: 'participant' | 'responsibility'; id: string }): Promise<ParticipantDeliveryTarget | null> => {
    const current = await bridge.readOrganization({ mode: 'read', ...target })
    let row = rows(current)[0]
    if (!row) return null
    if (target.kind === 'responsibility') {
      const holder = object(row.document).current_holder_participant_id
      if (typeof holder !== 'string') return null
      row = rows(await bridge.readOrganization({ mode: 'read', kind: 'participant', id: holder }))[0]
      if (!row) return null
    }
    const document = object(row.document)
    if (typeof document.execution_id !== 'string' || typeof document.native_thread_id !== 'string') return null
    const execution = host.lookupExecution(document.execution_id)
    if (!execution || execution.participantId !== row.record_id || execution.nativeThreadId !== document.native_thread_id) return null
    return { participantId: execution.participantId, executionId: execution.executionId, nativeThreadId: document.native_thread_id,
      acceptsInput: !closing && !closed && !control.isShuttingDown() && restrictions?.pauses.length === 0 && ['preparing', 'active'].includes(String(document.status))
        && ['materialized', 'running', 'suspending', 'suspended'].includes(execution.phase) && host.boundaryForExecution(execution.executionId) !== null }
  }
  function reportDelivery(target: ParticipantDeliveryTarget, id: string, outcome: ParticipantInputOutcome, reconciled: boolean) {
    try {
      observer?.observeCorrespondence?.(host.lookupExecution(target.executionId), target, id, outcome, reconciled)
    } catch { /* A lookup failure after native acceptance must not trigger a redelivery. */ }
  }
  const communications = new ParticipantCommunications(path.join(config.runtimeDir, 'participant-communications'), {
    authorize: async (caller, target, effect, includeFormalCorrespondence) => {
      const authorization = await bridge.readOrganization({ mode: 'authorize_communication', ...target, effect,
        ...(includeFormalCorrespondence ? { include_formal_correspondence: true as const } : {}) }, caller)
      return { formal_correspondence: authorization.formal_correspondence, personal_recipient: authorization.personal_recipient }
    },
    formalOutcomes: {
      role1ResponsibilityId: role1ResponsibilityId(config.missionId),
      read: async correspondence =>
        (await bridge.readOrganization({ mode: 'formal_correspondence_outcome', correspondence })).outcome,
    },
    ordinaryInputPaused: () => !!restrictions?.pauses.length,
    workRevision: (kind, id) => host.workRevision(kind, id),
    deferOrdinaryInput: recipient => host.deferOrdinaryInput(recipient),
    researchBlockCurrent: (id, operationId, recipient) => host.researchBlockCurrent(id, operationId, recipient),
    resolve: resolveDelivery,
    present: async (target, input, retainPrepared) => {
      const boundary = host.boundaryForExecution(target.executionId)
      if (!boundary || closing || closed || control.isShuttingDown() || restrictions?.pauses.length !== 0) return { state: 'unavailable', reason: 'participant_not_currently_accepting_input' }
      if (input.activeHelperTurn && !host.activeHelperNoticeAllowed(target, input.activeHelperTurn.custodyId)) {
        return { state: 'unavailable', reason: 'original_helper_is_not_accepting_a_notice' }
      }
      // A direction can still enter held history when an ordinary model
      // request would be unsafe, including a provider cooldown.
      const progress = !input.activeHelperTurn ? host.lookupExecution(target.executionId)?.turnProgress : undefined
      const heldOnly = progress && (progress.pending || ['cooldown', 'uncertain', 'blocked'].includes(progress.state))
      if (input.requireActiveTurn && (heldOnly || progress?.state !== 'active' || progress.decision)) {
        return { state: 'unavailable', reason: 'original_research_turn_unavailable' }
      }
      const outcome = await boundary.presentParticipantInput(target.nativeThreadId, { deliveryId: input.deliveryId, text: input.text }, {
        onPrepared: locator => retainPrepared({ ...locator }),
        requireHeld: heldOnly ? true : input.requireHeld,
        activeHelperTurn: input.activeHelperTurn,
        ...(input.requireActiveTurn ? { requireActiveTurn: input.requireActiveTurn } : {}),
      })
      reportDelivery(target, input.deliveryId, outcome, false)
      if (!input.activeHelperTurn && !input.requireActiveTurn && outcome.state === 'accepted') await host.confirmParticipantInput(target.executionId, outcome.nativeTurnId)
      return outcome
    },
    reconcile: async (target, deliveryId, prepared, originalActiveHelperTurn, commandAdvisory): Promise<ParticipantInputOutcome> => {
      // These serialized helper-only attempts cannot dispatch APPEND before the
      // communication owner durably retains PREPARE's exact locator.
      if (originalActiveHelperTurn && !prepared) return { state: 'unavailable', deliveryId,
        reason: 'original helper notice append was never dispatched' }
      if (originalActiveHelperTurn && (prepared?.locator.expectedTurnId !== originalActiveHelperTurn.turnId
          || prepared?.locator.custodyId !== originalActiveHelperTurn.custodyId)) {
        return { state: 'uncertain', deliveryId, reason: 'the original helper notice locator does not match its turn and custody' }
      }
      const boundary = host.boundaryForExecution(target.executionId)
      if (!boundary) return { state: 'uncertain', reason: 'original_execution_not_currently_loaded' }
      let cursor: string | null = null
      const seen = new Set<string>()
      while (true) {
        const read = await boundary.reconcileParticipantInput(target.nativeThreadId, deliveryId, cursor,
          prepared === undefined ? undefined : { text: prepared.text, locator: prepared.locator as unknown as ManagedParticipantInputLocator })
        if (read.result.state === 'accepted' || read.nextCursor === null) {
          reportDelivery(target, deliveryId, read.result, true)
          if (!originalActiveHelperTurn && !commandAdvisory && read.result.state === 'accepted') await host.confirmParticipantInput(target.executionId, read.result.nativeTurnId)
          return read.result
        }
        if (seen.has(read.nextCursor)) throw new Error('participant_runtime_native_cursor_repeated')
        seen.add(read.nextCursor)
        cursor = read.nextCursor
      }
    },
  })

  decisions = new ParticipantDecisionDelivery({
    mission: config.missionId, runtime: config.runtimeDir, workspace: config.missionWorkspaceRoot,
    office: participant => host.scientificOffice(participant),
    enabled: () => initialized && !closing && !closed && !control.isShuttingDown() &&
      restrictions?.pauses.length === 0 && !control.activationBlocked(),
    read: (request, signal) => bridge.readOrganization(request, undefined, signal),
    opening: (id, participant, thread) => {
      const current = host.lookupExecution(id)
      if (!current || current.participantId !== participant || current.nativeThreadId !== thread ||
          !['researcher', 'executive', 'role1'].includes(current.role)) return null
      return retainedOpening(current)?.initial ?? 'unknown'
    },
    report: input => communications.reportOwnerEvent(input),
  })

  const organizationChanged = async (event: { operationId: string; operation: string; changes: unknown[]; request: unknown;
    result: unknown; binding?: ParticipantBinding | null }): Promise<JsonObject[]> => {
    // Creating an empty office changes no worker's supervision. Its ordinary
    // launch provides the mandate, even if delivery is reconciled much later.
    if (event.operation === 'provision_supervisor') {
      if (event.binding !== null || object(event.request).operation !== event.operation) throw new Error('Invalid supervisor provision authority')
      return []
    }
    if (event.operation === 'transfer_supervision' || event.operation === 'balance_supervision') {
      return deliverSupervision(event.operationId, event.changes, communications, event, config.missionId)
    }
    const affected = event.changes.map(object).filter(change => change.record_kind === 'responsibility' || change.record_kind === 'assignment')
    const notified = new Set<string>()
    const deliveries: JsonObject[] = []
    for (const change of affected) {
      const kind = change.record_kind as 'responsibility' | 'assignment'
      const id = text(change.record_id)
      let after: readonly [string, string] | undefined
      const cursors = new Set<string>()
      // This is the actual affected-scope effect, processed one owner page at a
      // time. Ordinary observation never drains the whole Mission inventory.
      do {
        const page = await bridge.readOrganization({ mode: 'inspect', kind, id, ...(after ? { after } : {}) })
        for (const member of rows(page)) {
          if (member.record_kind !== 'participant') continue
          const participantId = text(member.record_id)
          const current = object(member.document)
          if (notified.has(participantId) || !['active', 'preparing'].includes(String(current.status))) continue
          if (typeof current.execution_id !== 'string' || typeof current.native_thread_id !== 'string') continue
          notified.add(participantId)
          const notice = await communications.reportOwnerEvent({ owner: 'mission_organization',
            operation_id: `${event.operationId}:participant:${participantId}`,
            target: { kind: 'participant', id: participantId },
            body: JSON.stringify({ kind: 'organization_owner_change', original_operation_id: event.operationId,
              operation: event.operation, changes: affected,
              meaning: 'These are committed shared-owner changes. Reconcile the applicable current mandate, assignment and reliance before continuing affected work; a message is not a new scientific assertion or authority outside those records.' }),
            references: [{ owner: 'mission_organization', operation_id: event.operationId }],
          })
          const delivery = notice.deliveries.filter(attempt => attempt.target.executionId === current.execution_id).at(-1)
          deliveries.push({ execution_id: current.execution_id, native_thread_id: current.native_thread_id,
            participant_id: participantId, message_id: notice.message_id, delivery_id: delivery?.delivery_id ?? null,
            state: delivery ? participantEffectiveInputOutcome(delivery).state : 'pending', delivery: delivery ?? null,
            owner_operation_id: event.operationId })
        }
        after = nextPage(page)
        if (after) { const cursor = JSON.stringify(after); if (cursors.has(cursor)) throw new Error('participant_runtime_owner_cursor_repeated'); cursors.add(cursor) }
      } while (after)
    }
    return deliveries
  }

  const calculationExecution = (caller: ParticipantBinding) => {
    return resolveParticipantCalculationMember(host.lookupExecution(caller.executionId), caller).execution
  }
  const calculationPrincipal = (caller: ParticipantBinding): ParticipantBinding =>
    resolveParticipantCalculationMember(host.lookupExecution(caller.executionId), caller).principal
  const calculationCustody = (caller: ParticipantBinding) =>
    resolveParticipantCalculationMember(host.lookupExecution(caller.executionId), caller).custody
  const authorizeCalculation = async (caller: ParticipantBinding, executionId: string,
    action: 'poll' | 'write' | 'interrupt' | 'terminate' | 'readOperation'): Promise<JsonObject> => {
    const execution = host.lookupExecution(executionId)
    if (!execution?.nativeThreadId) throw new Error('participant_calculation_execution_not_retained')
    const authorized = await bridge.readOrganization({ mode: 'authorize_execution_control', id: execution.participantId, action }, calculationPrincipal(caller))
    const facts = object(authorized.authorization)
    if (authorized.mission_id !== config.missionId || facts.target_participant_id !== execution.participantId
      || facts.target_execution_id !== execution.executionId || facts.target_native_thread_id !== execution.nativeThreadId
      || facts.action !== action) throw new Error('participant_calculation_authorization_binding_changed')
    return authorized
  }
  const authorizeCalculationDelivery = async (caller: ParticipantBinding, sourceExecutionId: string): Promise<void> => {
    await authorizeCalculation(caller, sourceExecutionId, 'poll')
    await authorizeCalculation(caller, caller.executionId, 'write')
    calculationExecution(caller)
  }

  const activeMemberCommands = async (executionId: string, threadId: string, processId?: string, expectedCustodyId?: string) => {
    const execution = host.lookupExecution(executionId)
    if (!execution) throw new Error('participant_calculation_execution_not_retained')
    const target = { executionId, participantId: execution.participantId, nativeThreadId: threadId }
    let { custody } = resolveParticipantCalculationMember(execution, target)
    const boundary = host.boundaryForExecution(executionId)
    if (!boundary || (expectedCustodyId && custody.closedNativeCustodies[expectedCustodyId])) return null
    if ('parentThreadId' in custody && custody.closedNativeCustodies[custody.nativeCustodyId]) {
      // A scope resume can reopen this exact helper before the periodic family census.
      // The native root and Store validate the previous close and the new member together.
      await host.reconcileHelperCustody(executionId)
      custody = resolveParticipantCalculationMember(host.lookupExecution(executionId), target).custody
    }
    const custodyId = custody.nativeCustodyId
    if (!custodyId || custody.closedNativeCustodies[custodyId] || (expectedCustodyId && expectedCustodyId !== custodyId)) return null
    const actual = await boundary.readManagedParticipantState(threadId)
    const latest = resolveParticipantCalculationMember(host.lookupExecution(executionId), target).custody
    if (host.boundaryForExecution(executionId) !== boundary || latest.nativeCustodyId !== custodyId || latest.closedNativeCustodies[custodyId]
        || actual.freshness !== 'fresh' || !['connection_lifetime', 'closed_custody'].includes(actual.commandCoverage) || actual.lifecycle === 'retired'
        || actual.internalHelperClosed || actual.executionId !== executionId || actual.threadId !== threadId
        || actual.control?.executionId !== executionId || actual.control.custodyId !== custodyId
        || ('parentThreadId' in latest && actual.internalHelperParentThreadId !== latest.parentThreadId)) return null
    const historical = new Set(Object.values(latest.closedNativeCustodies).flatMap(closed =>
      closed.commands.map(command => command.itemId)))
    const commands = actual.commands.flatMap(command => command.status === 'inProgress' && command.exitCode === null
      && command.processId !== null && (!processId || command.processId === processId)
      && !historical.has(command.itemId) ? [{ ...target, itemId: command.itemId, turnId: command.turnId, processId: command.processId }] : [])
    // A resumed member can have complete coverage including closed custody.
    // Historical items were removed above. Only this open Session can act.
    const active = actual.lifecycle === 'active'
      && !actual.control.held && !actual.control.unsupportedReason
    return { commands, target, boundary, active, held: actual.control.held, observedAt: actual.observedAt, custodyId }
  }

  // Only current selectors and registered context, never raw command text,
  // private output or credentials. Poll and read remain independent checks.
  const listActiveMemberCommands = async (caller: ParticipantBinding, executionId: string, threadId: string,
    processId?: string, expectedCustodyId?: string): Promise<JsonObject> => {
    const selected = await activeMemberCommands(executionId, threadId, processId, expectedCustodyId)
    if (!selected) return { status: 'unavailable', reason: 'current_native_command_custody_unconfirmed',
      execution_id: executionId, native_thread_id: threadId }
    const { target, custodyId } = selected
    const own = caller.executionId === executionId
    const launcher = caller.nativeThreadId === threadId
    const eligible = own && config.expectedModelProvider === 'openai' &&
      (launcher || caller.nativeThreadId === calculationPrincipal(caller).nativeThreadId)
    const registrations = own ? await calculations.memberCommands(target, custodyId, selected.commands) : null
    const commands = selected.commands.map(command => {
      const ids = { execution_id: executionId, native_thread_id: threadId, custody_id: custodyId, item_id: command.itemId, process_id: command.processId }
      if (!registrations) return { ...ids, turn_id: command.turnId,
        interrupt: { tool: 'rh_mission_calculation', arguments: { action: 'interrupt', ...ids } } }
      return { ...ids, turn_id: command.turnId,
        ...ownedCommandRow(ids, registrations.get(command.itemId)!, launcher, eligible && selected.active) }
    })
    const control = !own
      ? { target_family_held: selected.held, meaning: 'An authorized director can use the managed interrupt after this target family is held and its admitted tools have settled. Add source_command for qualification.' }
      : { target_family_held: selected.held, meaning: 'The launcher or responsible root can use interrupt_owned for one active command after checking other users, saved work and consequences. Declared consumers may be incomplete. No family pause. For your own bounded unregistered trial use plan={interruptOwned:true,trialOwned:true} with the original formatted source_command. A separate director can also qualify a trial.' }
    return { status: 'available', execution_id: executionId, native_thread_id: threadId, custody_id: custodyId, observed_at: selected.observedAt, control, commands }
  }

  const interruptOwnedCommand = async (caller: ParticipantBinding, operationId: string, input: JsonObject): Promise<JsonObject> => {
    if (config.expectedModelProvider !== 'openai') return ownedRefusal(operationId, 'owned_interrupt_not_supported_by_native_owner')
    const trial = trialSelector(input)
    if (trial && trial.native_thread_id !== caller.nativeThreadId) return ownedRefusal(operationId, 'trial_requires_original_launcher')
    const ids = trial ?? ownedSelector(input)
    if (!ids) return ownedRefusal(operationId, 'owned_interrupt_requires_exact_selector')
    const { execution_id: executionId, native_thread_id: threadId, custody_id: custodyId } = ids
    if (executionId !== caller.executionId || (caller.nativeThreadId !== threadId && caller.nativeThreadId !== calculationPrincipal(caller).nativeThreadId)) {
      return ownedRefusal(operationId, 'owned_interrupt_requires_root_or_launcher')
    }
    const authorization = await authorizeCalculation(caller, executionId, 'interrupt')
    const selected = await activeMemberCommands(executionId, threadId, ids.process_id, custodyId)
    const commands = selected?.commands.filter(command => command.itemId === ids.item_id)
    if (!selected?.active || commands?.length !== 1) return ownedRefusal(operationId, 'owned_interrupt_requires_current_live_command')
    const requester = host.ownedCommandRequester(caller, operationId, threadId, custodyId)
    if (!requester) return ownedRefusal(operationId, 'owned_interrupt_requester_unavailable')
    const current = () => host.boundaryForExecution(executionId) === selected.boundary &&
      isDeepStrictEqual(host.ownedCommandRequester(caller, operationId, threadId, custodyId), requester)
    const outcome = await calculations.interruptOwned(commands[0]!, custodyId, ids.calculation_id, operationId, requester, current,
      trial ? text(input.source_command) : undefined)
    return { ...outcome, native_thread_id: threadId, authorization }
  }

  const captureCalculationLaunchScope = async (caller: ParticipantBinding): Promise<CalculationLaunchScope> => {
    calculationExecution(caller)
    const boundary = host.boundaryForExecution(caller.executionId)
    if (!boundary) throw new Error('calculation_scope_native_owner_unavailable')
    const before = await boundary.readManagedParticipantState(caller.nativeThreadId)
    const held = (state: typeof before) => state.freshness === 'fresh' && state.control?.held === true
      && !state.control.unsupportedReason && state.commandCoverage !== 'recovered_partial'
      && (state.control.admittedTools === 0 || host.calculationRegistrationCurrent(caller))
    if (!held(before)) throw new Error('calculation_scope_admission_not_drained')
    const cut = await boundary.captureManagedCommandScope(caller.nativeThreadId)
    const after = await boundary.readManagedParticipantState(caller.nativeThreadId)
    if (!held(after) || cut.executionId !== caller.executionId || cut.custodyId !== before.control!.custodyId
      || after.control!.custodyId !== cut.custodyId) throw new Error('calculation_scope_custody_changed')
    return { custodyId: cut.custodyId, afterCommandSequence: cut.commandSequence }
  }
  const findCalculationOriginal: CalculationOwners['findOriginal'] = async (caller, plan, scope) => {
    calculationExecution(caller)
    const boundary = host.boundaryForExecution(caller.executionId)
    if (!boundary) return { fresh: false, complete: false, matches: [] }
    const actual = await boundary.readManagedParticipantState(caller.nativeThreadId)
    if (actual.freshness !== 'fresh' || !actual.control || actual.commandCoverage === 'recovered_partial') return { fresh: false, complete: false, matches: [] }
    let selected = scope
    let transition: JsonObject | null = null
    if (scope.custodyId !== actual.control.custodyId) {
      const closed = calculationCustody(caller).closedNativeCustodies[scope.custodyId]
      if (!closed || closed.executionId !== caller.executionId || closed.nativeThreadId !== caller.nativeThreadId
        || closed.custodyId !== scope.custodyId || closed.finalCommandSequence === null
        || closed.finalCommandSequence !== scope.afterCommandSequence) return { fresh: true, complete: false, matches: [] }
      // The prior interval was fully examined before its physical owner closed.
      // Start at the beginning of the new owner, including any launch already
      // made since recovery; capturing its current tip would hide that work.
      selected = { custodyId: actual.control.custodyId, afterCommandSequence: 0 }
      transition = { kind: 'closed_custody_prepared_interval_transfer', closed_custody_id: closed.custodyId,
        closed_at: closed.closedAt, final_command_sequence: closed.finalCommandSequence }
    }
    let afterCommandSequence = selected.afterCommandSequence
    let throughCommandSequence: number | undefined
    const matches: CalculationOriginal[] = []
    while (true) {
      const page = await boundary.listManagedCommands(caller.nativeThreadId, { custodyId: selected.custodyId,
        afterCommandSequence, ...(throughCommandSequence === undefined ? {} : { throughCommandSequence }),
        limit: 100, expectedSourceCommand: plan.command })
      if (page.executionId !== caller.executionId || page.custodyId !== selected.custodyId
        || page.afterCommandSequence !== afterCommandSequence
        || (throughCommandSequence !== undefined && page.throughCommandSequence !== throughCommandSequence)
        || page.throughCommandSequence < afterCommandSequence) throw new Error('calculation_command_census_binding_changed')
      throughCommandSequence ??= page.throughCommandSequence
      let last = afterCommandSequence
      for (const command of page.commands) {
        if (command.commandSequence <= last || command.commandSequence > throughCommandSequence) throw new Error('calculation_command_census_order_changed')
        last = command.commandSequence
        if (command.cwd !== plan.cwd) continue
        if (command.sourceCommandMatches !== true && command.sourceCommandMatches !== false) return { fresh: true, complete: false, matches }
        if (!command.sourceCommandMatches) continue
        matches.push({ target: { ...caller, turnId: command.turnId, itemId: command.itemId, processId: command.processId },
          command: plan.command, cwd: plan.cwd, sourceCommandMatches: true })
      }
      if (!page.hasMore) break
      if (page.nextAfterCommandSequence === null || page.nextAfterCommandSequence !== last || last <= afterCommandSequence) {
        throw new Error('calculation_command_census_cursor_invalid')
      }
      afterCommandSequence = page.nextAfterCommandSequence
    }
    if (matches.length === 0 && actual.control.held && (actual.control.admittedTools === 0 || host.calculationRegistrationCurrent(caller))) {
      const next = await captureCalculationLaunchScope(caller)
      if (next.custodyId !== selected.custodyId || next.afterCommandSequence !== throughCommandSequence) {
        return { fresh: true, complete: false, matches: [] }
      }
      return { fresh: true, complete: true, matches, heldInterval: { ...selected, throughCommandSequence: next.afterCommandSequence },
        scopeUpdate: { scope: next,
        evidence: { kind: 'held_complete_native_interval_without_launch', custody_id: next.custodyId,
          through_command_sequence: next.afterCommandSequence, ...(transition ? { prior_custody: transition } : {}) } } }
    }
    return { fresh: true, complete: true, matches,
      ...(transition ? { scopeUpdate: { scope: selected, evidence: transition } } : {}) }
  }
  const calculationDeployment = new CalculationDeployment()
  const gpu = new ParticipantGpu(config, calculationDeployment)
  const calculations: ParticipantCalculations = new ParticipantCalculations({ directory: path.join(config.runtimeDir, 'participant-calculations'),
    deployment: calculationDeployment, writerActivity: () => control.writerActivity(),
    missionId: config.missionId, owners: {
      readLostCalculationProof: record => host.lostCalculationProof(record),
      readHistoricalMaterial: record => host.historicalCalculationMaterial(record),
      authorizeRegistration: async (caller, action) => { await authorizeCalculation(caller, caller.executionId, action) },
      authorizeDelivery: authorizeCalculationDelivery,
      publishDelivery: (caller, sourceExecutionId, publish) => control.admit(async () => {
        await authorizeCalculationDelivery(caller, sourceExecutionId)
        if (!initialized || closing || closed || control.isShuttingDown() || !host.calculationDeliveryMayProceed(caller)) throw new Error('calculation_delivery_admission_closed')
        await publish()
      }),
      publishRegistration: (caller, action, publish, timings) => control.admit(() => timeParticipantStage(timings, 'calculation_publication', async () => {
        await authorizeCalculation(caller, caller.executionId, action)
        const execution = calculationExecution(caller)
        const boundary = host.boundaryForExecution(execution.executionId)
        if (!boundary) throw new Error('calculation_registration_original_owner_unavailable')
        const current = await boundary.readManagedParticipantState(caller.nativeThreadId)
        if (current.freshness !== 'fresh' || current.lifecycle !== 'active' || current.control?.held !== true
          || current.control.unsupportedReason || !host.calculationRegistrationCurrent(caller)) throw new Error('calculation_registration_hold_not_current')
        await publish()
      }), 'ordered', timings?.calculationWriter('calculation_publication_queue')),
      workspaceRoot: caller => calculationExecution(caller).workspaceRoot,
      admissionHeld: async caller => {
        const execution = calculationExecution(caller)
        const boundary = host.boundaryForExecution(execution.executionId)
        if (!boundary) return false
        const actual = await boundary.readManagedParticipantState(caller.nativeThreadId)
        return actual.freshness === 'fresh' && actual.control?.held === true
      },
      captureLaunchScope: captureCalculationLaunchScope,
      canRetryUnlaunched: async (caller, operationId, issued) => {
        if (!host.calculationLaunchCallHeld(caller, operationId)) return false
        const current = await captureCalculationLaunchScope(caller)
        return current.custodyId === issued.custodyId && current.afterCommandSequence === issued.afterCommandSequence
          && host.calculationLaunchCallHeld(caller, operationId)
      },
      findOriginal: findCalculationOriginal,
      readPlanSupport: async (caller, plan) => {
        if (plan.resumeFrom) await authorizeCalculation(caller, plan.resumeFrom.executionId, 'poll')
        const references = [plan.source, ...plan.inputs, ...plan.resume.needed]
        const materialReadback = await bridge.readOrganization({ mode: 'calculation_materials',
          materials: references.map(item => ({ ...item, include_text: item === plan.source })),
        }, calculationPrincipal(caller))
        const sourceRow = Array.isArray(materialReadback.materials) ? materialReadback.materials.map(object).find(row =>
          row.reference === plan.source.reference && row.requested_identity === plan.source.identity
          && row.actual_identity === plan.source.identity && row.state === 'bound' && row.content_rehashed === true) : undefined
        const programText = typeof sourceRow?.text === 'string' ? sourceRow.text : null
        if (programText === null) return verifyCalculationPlanSupport(config.missionId, plan, materialReadback, [])
        const witnesses: CalculationDemonstrationWitness[] = []
        for (const reference of plan.qualification.evidence) {
          try {
            const selected = parseCalculationDemonstrationReference(reference)
            const original = await host.readCalculationDemonstration(selected.executionId, selected.operationId, calculationPrincipal(caller))
            const request = object(original.request)
            const arguments_ = object(request.arguments)
            const outcome = object(original.response)
            const result = object(outcome.result)
            const executionId = text(arguments_.execution_id)
            const itemId = text(arguments_.item_id)
            const processId = text(arguments_.process_id)
            const turnId = text(result.turnId)
            const suppliedSource = typeof arguments_.source_command === 'string' ? arguments_.source_command : null
            await authorizeCalculation(caller, executionId, 'poll')
            const retained = host.lookupExecution(executionId)
            if (!retained?.nativeThreadId) throw new Error('calculation_demonstration_execution_not_retained')
            const sourceThreadId = arguments_.native_thread_id === undefined ? retained.nativeThreadId : text(arguments_.native_thread_id)
            resolveParticipantCalculationMember(retained, { participantId: retained.participantId, executionId, nativeThreadId: sourceThreadId })
            const live = host.boundaryForExecution(executionId)
            const key = `history:${executionId}:${sourceThreadId}`
            let cursor: string | null = null
            const seen = new Set<string>()
            let command: CalculationOriginal | null = null
            while (true) {
              const selection: ManagedParticipantItemPageRequest = { cursor, turnId, limit: 100, sortDirection: 'asc' }
              const page: ManagedParticipantItemPage = live ? await live.listManagedParticipantItems(sourceThreadId, selection)
                : await readers.read(key, retained.workspaceRoot, boundary => {
                  if (sourceThreadId === retained.nativeThreadId) {
                    return boundary.listRetainedParticipantItems(retained.nativeThreadId!, retained.request, selection)
                  }
                  // The read-only native owner verifies original ancestry. Do
                  // not load/resume the helper or substitute root history.
                  if (!boundary.listRetainedInternalHelperItems) throw new Error('calculation_helper_history_owner_unavailable')
                  return boundary.listRetainedInternalHelperItems(retained.nativeThreadId!, sourceThreadId, retained.request, selection)
                })
              const exact = page.data.find(entry => entry.turnId === turnId && entry.item.id === itemId)
              if (exact) {
                if (exact.item.type === 'commandExecution' && exact.item.processId === processId
                  && typeof exact.item.cwd === 'string' && suppliedSource !== null && result.sourceCommandMatches === true) command = {
                    target: { participantId: retained.participantId, executionId, nativeThreadId: sourceThreadId, turnId, itemId, processId },
                    command: suppliedSource, cwd: exact.item.cwd, sourceCommandMatches: true,
                  }
                break
              }
              if (page.nextCursor === null) break
              if (seen.has(page.nextCursor)) throw new Error('calculation_demonstration_history_cursor_repeated')
              seen.add(page.nextCursor); cursor = page.nextCursor
            }
            const terminal = command && programText !== null && result.exited === true
              ? await calculations.readDemonstrationReceipt(programText, command, outcome as unknown as ManagedParticipantCommandOutcome)
              : null
            witnesses.push({ reference, original, command, terminal })
          } catch {
            // A missing/unauthorized original is not a substitute demonstration.
            return { state: 'unverified', planDigest: calculationPlanDigest(plan), evidence: {
              materialReadback, reason: 'actual_demonstration_original_unavailable', reference,
            } }
          }
        }
        return verifyCalculationPlanSupport(config.missionId, plan, materialReadback, witnesses)
      },
      control: async (target, operation) => {
        calculationExecution(target)
        const boundary = host.boundaryForExecution(target.executionId)
        if (!boundary) return { executionId: target.executionId, custodyId: operation.custodyId ?? '',
          operationId: operation.operationId, state: 'uncertain', reason: 'original_native_session_not_available', result: null }
        return boundary.controlManagedCommand(target.nativeThreadId, operation)
      },
    } })

  const isPlannedPause = (id: string) => restrictions?.pauses.some(pause => pause.operation_id === id && pause.reason !== 'quota') === true
    || (control.shutdownOperationId() !== null && control.shutdownOperationId() === id)
  const stopCalculations = createParticipantCalculationStop(host, calculations, () => {
    const pauses = restrictions?.pauses ?? []
    const shutdownId = control.shutdownOperationId()
    return shutdownId !== null && !pauses.some(pause => pause.operation_id === shutdownId)
      ? [...pauses, { operation_id: shutdownId, reason: 'operator' as const }]
      : pauses
  })

  // This shape is authenticated by config.validateAdmissionRequestSchema and comes
  // from Core's admission_child_request_schema. Reuse its exact role-owned branches.
  const submissionBranches = config.admissionRequestSchema.oneOf as JsonObject[]
  const { reviewPublishesIntermediate } = scientificProject(config.projectId)
  const admissionTool = (role: 'admission_reviewer' | 'admitter'): DynamicToolSpec => ({
    type: 'function', name: 'rh_mission_admission',
    description: role === 'admission_reviewer'
      ? 'Begin with mode=retrieve,page_size=1 from your root thread to open the assigned Case with its guidance. A corrected review must answer every indexed objection to the unchanged Case with exact sources.'
        + (reviewPublishesIntermediate ? ' For an ordinary intermediate Case a favorable Review publishes the exact claim with your qualifications. To request a separate admitter before publication, include the specific mathematical issue in second_judgment_reason. A1 retains its separate admitter.' : '')
      : 'Begin with mode=retrieve,page_size=1 from your root thread to open the assigned Case with guidance for the separate decision on the independent Review.',
    inputSchema: { oneOf: submissionBranches.filter(branch => {
      const properties = branch.properties as JsonObject
      return (properties.mode as JsonObject).const !== 'submit'
        || Object.hasOwn(properties, role === 'admitter' ? 'decision_basis' : 'review_finding')
    }) },
  })
  const calculation: DynamicToolSpec = { type: 'function', name: 'rh_mission_calculation', description: 'Launch a self-contained calculation with automatic registration, inspect exact native work, collect output and deliver saved material. Use action=usage for installed methods, pressure and recovery, or supply plan.design for a feasibility check. List the execution and native member for exact interrupt_owned selectors. Check shared work first. Reconcile uncertain actions by original operation ID.', inputSchema: {
      type: 'object', properties: { action: { enum: ['usage', 'launch', 'register', 'read', 'list', 'continuation', 'poll', 'write', 'interrupt', 'terminate', 'readOperation', 'code_mode_list', 'code_mode_collect', 'code_mode_receipt', 'delivery_prepare', 'delivery_read', 'delivery_advance', 'delivery_run'] },
        plan: { type: 'object', additionalProperties: true }, calculation_id: { type: 'string', description: 'For action=read, supply the registered plan.calculationId together with its execution_id.' },
        execution_id: { type: 'string', description: 'For action=read, supply the execution that owns the registration. Use action=list with this ID to find registered calculations.' }, native_thread_id: { type: 'string', description: 'Select the native member for command list, poll, write, interrupt, terminate or readOperation. code_mode_list takes only execution_id and optional after/page_size, and returns each member’s native_thread_id.' }, item_id: { type: 'string' }, process_id: { type: 'string' },
        original_operation_id: { type: 'string' }, custody_id: { type: 'string' }, chars: { type: 'string' },
        source_command: { type: 'string' }, after: { type: 'string', description: 'For code_mode_list, use next_after from the preceding page.' }, page_size: { type: 'integer', minimum: 1, maximum: 200, description: 'For code_mode_list. The list action reads one execution without pagination.' },
        collection_key: { type: 'string', description: 'For code_mode_receipt, copy collection_key from the selected code_mode_list row.' },
        ordinal: { type: 'integer', minimum: 0, description: 'Required for code_mode_receipt. Select the desired ordinal for that collection.' },
        source_execution_id: { type: 'string' }, delivery_id: { type: 'string' }, expected_revision: { type: 'integer', minimum: 0 } }, required: ['action'], additionalProperties: false } }
  const grant: DynamicToolSpec = { type: 'function', name: 'rh_mission_formal_grant', description: 'After launch, the assigned participant can resolve its own personal formal grant for the current assignment revision. Role1 can also resolve it once the worker is bound. Grant issuance requires a participant root thread.', inputSchema: {
      type: 'object', properties: { participant_id: { type: 'string' }, assignment_revision: { type: 'integer', minimum: 1 } }, required: ['participant_id', 'assignment_revision'], additionalProperties: false } }
  const a1Review: DynamicToolSpec = { type: 'function', name: 'rh_mission_a1_review', description: 'Begin with mode=retrieve,page_size=1 from your root thread to open your assigned A1 with its guidance. Independent review and its evidence retain their actual Core owners.', inputSchema: config.candidateA1ReviewRequestSchema }
  const openCase: DynamicToolSpec = { type: 'function', name: 'rh_mission_admission_open', description: 'Role1 opens a Case over an exact Candidate revision. Intermediate review accepts a lemma or mathematical_statement. For a proposition derived from a construction, preserve the proposition as a linked Candidate first. Include the claim identity, expected head (null for a new claim), exact dependencies and mathematical reason. A complete claim about this Mission’s target requires its own admission-ready A1.'
    + (reviewPublishesIntermediate ? ' An ordinary favorable intermediate Review publishes the claim. For a pivotal issue, request a separate admitter by including second_judgment_reason in intermediate when opening, or by sending case_ref and second_judgment_reason before publication. If already requested, check research_decisions with focus.view="reviews". Use formal_target for a needed independent admitter after review.' : ''),
    inputSchema: config.participantAdmissionCaseInputSchema }
  const attempt: DynamicToolSpec = { type: 'function', name: 'rh_formal_attempt', description: 'Request the existing formal attempt preparation from the exact selected scientific bet; it does not certify a proof.', inputSchema: {
      type: 'object', properties: { selected_bet_sha256: { type: 'string', pattern: '^[a-f0-9]{64}$' }, correction_basis: { type: ['string', 'null'] } }, required: ['selected_bet_sha256', 'correction_basis'], additionalProperties: false } }
  function proofSource(actor: A1VisibleActor) {
    const retained = host.lookupExecution(actor.principal.executionId)
    if (!retained?.nativeThreadId || retained.participantId !== actor.principal.participantId
      || retained.nativeThreadId !== actor.principal.nativeThreadId) throw new Error('a1_visible_execution_not_retained')
    const key = 'a1-history:' + retained.executionId + ':' + actor.threadId
    return { retained, root: retained.nativeThreadId, key }
  }
  const resolvePersonalGrant = async (request: unknown, caller: ParticipantBinding, signal: AbortSignal): Promise<JsonObject> => {
    const ownGrant = request !== null && typeof request === 'object'
      && 'participant_id' in request && request.participant_id === caller.participantId
      ? host.lookupExecution(caller.executionId)?.formalGrant : null
    const grant = await bridge.issueParticipantFormalGrant(request, caller, signal, ownGrant ?? undefined)
    const retained = await host.retainFirstFormalGrant(grant)
    if (isDeepStrictEqual(grant, retained)) return grant
    // Another authorized call can reach this execution at a different scientific cut.
    // Only Core can confirm that the first receipt still binds the exact current assignment.
    const confirmed = await bridge.issueParticipantFormalGrant(request, caller, signal, retained)
    if (!isDeepStrictEqual(confirmed, retained)) throw new Error('Formal owner did not confirm the retained personal grant')
    return confirmed
  }
  const researchTools = [calculation, attempt]
  const formalToolsByRole: Record<ParticipantRole, readonly DynamicToolSpec[]> = {
    role1: [...researchTools, grant, openCase],
    executive: researchTools, researcher: researchTools, helper: researchTools, advisory: researchTools,
    candidate_a1_reviewer: [calculation, grant, a1Review],
    admission_reviewer: [calculation, grant, admissionTool('admission_reviewer')],
    admitter: [calculation, grant, admissionTool('admitter')],
    closeout: [],
  }
  const formalNames = [...new Set(Object.values(formalToolsByRole).flat().map(tool => tool.name))]
  const peerPages = new ParticipantResultCustody(path.join(config.runtimeDir, 'role1-peer-pages'))
  const peerCursorMacKeyFor = (caller: ParticipantBinding): string =>
    createHash('sha256')
      .update(`${config.missionId}\0peer-read-cursor\0${caller.participantId}\0${caller.executionId}`)
      .digest('hex')
  const peerBackend: Role1PeerBackend | null = options?.peerDiscussBackend ?? (config.agyCliPath
    ? new AcpRole1PeerBackend({
      runtimeDir: config.runtimeDir,
      repoRoot: config.repoRoot,
      projectId: config.projectId,
      agyCliPath: config.agyCliPath,
      agyCliSha256: config.agyCliSha256,
      agyHome: config.agyHome,
      agyAuthMode: config.agyAuthMode ?? 'oauth_personal',
      agyGeminiBaseUrl: config.agyGeminiBaseUrl,
      agyGeminiApiKey: config.agyGeminiApiKey,
      readOnlyTools: buildDefaultPeerReadOnlyTools(config.researchReadRequestSchema as Record<string, unknown> | undefined),
      readOnlyToolHandler: async (toolName, args, caller) => {
        const peerOpId = `peer-read-${randomUUID()}`
        const peerCursorMacKey = peerCursorMacKeyFor(caller)
        let output: JsonObject
        if (toolName === 'rh_mission_page' || toolName === 'rh_mission_research_read_page') {
          output = await peerPages.read(args, caller) as unknown as JsonObject
          return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify(output) }] }
        }
        if (toolName === 'rh_mission_research_read') {
          output = await bridge.executeParticipantResearchRead(args, caller, undefined, { cursor_mac_key: peerCursorMacKey })
        } else if (toolName === 'rh_mission_inspect') {
          output = args.mode === 'usage' || args.operation === 'usage'
            ? (await bridge.readOrganization({ mode: 'usage' }, caller), participantInspectionUsage())
            : await inspection.execute(args as JsonObject, caller)
        } else if (toolName === 'rh_mission_organization') {
          const op = String(args.operation) as 'usage' | 'read' | 'list'
          const input = (args.input && typeof args.input === 'object' && !Array.isArray(args.input)) ? args.input as JsonObject : {}
          output = await bridge.readOrganization({ ...input, mode: op }, caller)
        } else {
          const op = String(args.operation)
          const input = (args.input && typeof args.input === 'object' && !Array.isArray(args.input)) ? args.input as JsonObject : {}
          if (op === 'usage') {
            await bridge.readOrganization({ mode: 'usage' }, caller)
            output = { status: 'ok', allowed_operations: ['usage', 'orient', 'retrieve'], meaning: 'Read-only peer Mission Store access.' }
          } else {
            output = await bridge.executeParticipantSemanticOperation(
              { schema_version: 'mathematical_research.mission_semantic_request.v1', operation: op, input },
              caller,
              undefined,
              { cursor_mac_key: peerCursorMacKey },
              undefined,
              undefined,
              peerOpId,
            )
          }
        }
        const paged = await peerPages.begin(output, caller, peerOpId)
        return { success: output.error === null || output.error === undefined, contentItems: [{ type: 'inputText', text: JSON.stringify(paged) }] }
      },
    })
    : null)
  const peerDiscuss = new Role1PeerDeliberationController({
    missionId: config.missionId,
    runtimeDir: config.runtimeDir,
    backend: peerBackend,
    requestPause: async (reason, detail) => {
      await control.execute({
        operation_id: `role1-peer-pause-${randomUUID()}`,
        operation: 'pause',
        binding,
        input: {
          reason: 'operator',
          detail: `${reason}: ${JSON.stringify(detail).slice(0, 512)}`,
        },
      })
    },
  })
  host.installOwners({
    peerDiscuss,
    a1ArchiveHistory: {
      items: async (actor, options) => {
        const { retained, root, key } = proofSource(actor)
        return readers.read(key, retained.workspaceRoot, boundary => {
          if (actor.threadId === root) return boundary.listRetainedParticipantItems(root, retained.request, options)
          if (!boundary.listRetainedInternalHelperItems) throw new Error('a1_visible_helper_history_unavailable')
          return boundary.listRetainedInternalHelperItems(root, actor.threadId, retained.request, options)
        })
      },
      turnStatus: async actor => {
        const { retained, root, key } = proofSource(actor)
        return readers.read(key, retained.workspaceRoot, boundary => {
          if (!boundary.readRetainedParticipantTurnStatus) throw new Error('a1_visible_turn_status_unavailable')
          return boundary.readRetainedParticipantTurnStatus(root, actor.threadId, retained.request, actor.turnId)
        })
      },
    },
    inspect: async (request, caller, timings) => {
      const input = object(request)
      if (input.mode === 'usage' || input.operation === 'usage') {
        await bridge.readOrganization({ mode: 'usage' }, caller)
        return participantInspectionUsage()
      }
      return inspection.execute(input, caller, timings)
    },
    communicate: async (request, caller, timings, internalHelper) => {
      const input = object(request)
      if (input.mode === 'usage' || input.operation === 'usage') {
        await bridge.readOrganization({ mode: 'usage' }, caller)
        return participantCommunicationUsage()
      }
      return communications.execute(input, caller, timings, internalHelper)
    },
    handbacks: (participant, assignment) => communications.handbacks(participant, assignment),
    inputOpportunity: opportunity => communications.onParticipantInputOpportunity(opportunity),
    queueStoppedScientificCall: input => communications.queueStoppedScientificCall(input),
    hasPendingStoppedScientificCalls: author => communications.hasPendingStoppedScientificCalls(author),
    deliverStoppedScientificCalls: (author, turn) => communications.deliverStoppedScientificCalls(author, turn),
    reconcileInput: executionId => communications.reconcileExecutionDeliveries(executionId),
    responsibilityChanged: responsibilityId => communications.onResponsibilityChanged(responsibilityId),
    organizationChanged,
    scientificOverview: () => decisions?.overview(),
    serviceOverview: () => {
      const current = readers.status()
      return { observed_at: new Date().toISOString(), writer: control.writerActivity(),
        retained_readers: { total: current.length, failed: current.filter(row => row.failure !== null).length },
        diagnostics: participantDiagnosticOverview(observer?.store),
        meaning: 'Writer covers all ordered work. Reader counts describe the retained processes, not search index freshness.' }
    },
    memberCommands: (member, custody, commands) => calculations.memberCommands(member, custody, commands),
    proofAttention: notices => communications.reconcileProofAttention(config.missionId, notices),
    researchBlock: block => communications.reportResearchBlock(block),
    ordinaryCommand: async ({ command, custodyId }) => {
      const { executionId, participantId, nativeThreadId, itemId } = command
      const row = (await calculations.memberCommands({ executionId, participantId, nativeThreadId }, custodyId, [command])).get(itemId)
      // A known registration can be ineligible for an owned interrupt. That
      // limitation must not turn it into an ordinary-command reminder.
      return row?.record ? false : !row || row.issue ? null : true
    },
    commandFeedback: async (observation, turnId, current, observedMs) => {
      // Only after checking registration and the second live command read.
      // Process handles are Session-local selectors, never Linux PIDs.
      const memory = await sharedMemory()
      return communications.reportCommandFeedback(observation, turnId, current, observedMs,
        { memory, writer: control.writerActivity(), sampledAt: new Date().toISOString() })
    },
    stopCalculations,
    calculationMaterials: executionId => calculations.protectedMaterials(executionId),
    calculation: async (request, caller, originalId, timings) => {
      const input = object(request)
      const action = text(input.action)
      if (action === 'register' || action === 'launch') {
        if (input.plan && typeof input.plan === 'object' && Object.hasOwn(input.plan, 'recurrence32')) {
          // One bounded numerical tool call. It has its own durable job identity,
          // no registration hold, no cross-family writer and no launch directive.
          return gpu.submit(input, caller, originalId, calculationExecution(caller).workspaceRoot, async () => {
            await authorizeCalculation(caller, caller.executionId, 'write')
            const custody = calculationCustody(caller).nativeCustodyId
            if (!initialized || closing || closed || control.isShuttingDown() || !custody
                || !host.ownedCommandRequester(caller, originalId, caller.nativeThreadId, custody)) {
              throw new Error('calculation_gpu_admission_closed')
            }
          }, () => host.calculationDeliveryMayProceed(caller))
        }
        const attempt = new CalculationRegistrationAttempt(timings)
        let originalFailure: JsonObject | undefined
        try {
          if (Object.keys(input).some(key => !['action', 'plan'].includes(key))) throw new Error('participant_calculation_fields_invalid')
          attempt.stage = 'native_admission'
          const principal = calculationPrincipal(caller)
          return await host.withCalculationRegistration(caller, originalId, async () => {
            try {
              attempt.stage = 'plan_validation'
              let plan = { ...object(input.plan) }
              // Earlier retained tool schemas include register and an open plan object.
              const launch = action === 'launch' || plan.launch === true
              if (plan.launch === true) delete plan.launch
              if (launch) {
                const id = text(plan.calculationId)
                if (plan.runToken === undefined) {
                  plan.runToken = createHash('sha256').update(JSON.stringify([config.missionId, caller.executionId, caller.nativeThreadId, id])).digest('hex')
                }
                if (plan.cwd === undefined) plan.cwd = calculationExecution(caller).workspaceRoot
                if (plan.command === undefined) {
                  const previous = await calculations.read(caller.executionId, id)
                  if (previous?.automaticLaunch && previous.registeredBy.nativeThreadId === caller.nativeThreadId) {
                    plan.command = previous.plan.command
                  }
                }
              }
              if (plan.command === undefined) {
                attempt.stage = 'inline_source'
                const source = object(plan.source)
                const material = await bridge.readOrganization({ mode: 'calculation_materials', materials: [{
                  reference: text(source.reference), identity: text(source.identity), include_text: true,
                }] }, principal)
                if (material.mission_id !== config.missionId || !Array.isArray(material.materials)) throw new Error('calculation_source_owner_unavailable')
                const exact = material.materials.map(object).find(row => row.reference === source.reference
                  && row.requested_identity === source.identity && row.actual_identity === source.identity
                  && row.state === 'bound' && row.content_rehashed === true && typeof row.text === 'string')
                if (!exact) throw new Error('calculation_exact_inline_source_unavailable')
                plan = { ...plan, command: calculationInlineCommand(exact.text as string, plan as unknown as Omit<CalculationPlan, 'command'>) }
              }
              if (launch) return await timeParticipantStage(timings, 'calculation_launch_request', () =>
                calculations.requestLaunch(originalId, caller, plan, attempt))
              return { registration: await calculations.register(originalId, caller, plan, attempt) }
            } catch (error) {
              originalFailure = attempt.failure(originalId, error)
              return originalFailure
            } finally {
              attempt.stage = 'native_hold_release'
            }
          }, timings)
        } catch (error) {
          const failure = attempt.failure(originalId, error)
          // Preserve a definitive earlier rejection even if restoring this family's native admission also fails.
          return originalFailure ? { ...originalFailure, native_hold_release: failure.error } : failure
        }
      }
      const principal = calculationPrincipal(caller)
      if (action === 'usage') {
        if (Object.keys(input).some(key => key !== 'action' && key !== 'plan')) throw new Error('participant_calculation_fields_invalid')
        await bridge.readOrganization({ mode: 'usage' }, principal)
        if (Object.hasOwn(input, 'plan')) return calculations.trial(input.plan, caller)
        const capabilities = await calculations.capabilities(caller)
        return { custody: participantCalculationCustodyUsage(), ...capabilities, ...await gpu.usage(capabilities.calculationTools),
          actions: ['poll', 'write', 'interrupt', 'terminate', 'readOperation'],
          required: ['action', 'execution_id', 'item_id', 'process_id'],
          additional_required: { write: ['chars', 'custody_id'], interrupt: ['custody_id'], terminate: ['custody_id'], readOperation: ['original_operation_id'] },
          optional: { poll: ['source_command', 'native_thread_id'], write: ['source_command', 'native_thread_id'],
            interrupt: ['source_command', 'native_thread_id'], terminate: ['source_command', 'native_thread_id'], readOperation: ['native_thread_id'] },
          native_member: { caller_native_thread_id: caller.nativeThreadId, default_target_native_thread_id: principal.nativeThreadId,
            active_commands: { action: 'list', execution_id: caller.executionId, native_thread_id: caller.nativeThreadId },
            command_discovery: 'List your execution for member_reads. List a member and optionally match its process_id (the native session_id as a string). After checking other users and partial work, only the launcher or its root can use the exact interrupt_owned selector for an active command. Raw write_stdin Ctrl-C from the launcher may signal a non-TTY command or send the byte to a TTY. It supplies no managed receipt. For a bounded unregistered qualification trial you launched yourself, give that exact selector with plan={interruptOwned:true,trialOwned:true} and the formatted source_command. Alternatively, an authorized director holds the target assignment with set_work_state and uses interrupt without a plan and with exact original source_command. Poll with that same source, verify saved exit and settled descendants and demonstrate resumption. Release any trial hold through its owner.',
            meaning: 'For command poll, write, interrupt, terminate and readOperation, native_thread_id selects a retained helper Session inside execution_id. Omission selects the original root. Parent responsibility supplies permission.' },
          code_mode: { actions: ['code_mode_list', 'code_mode_collect', 'code_mode_receipt'], required: ['action', 'execution_id'],
            list_optional: ['after', 'page_size'], list_example: { action: 'code_mode_list', execution_id: caller.executionId, page_size: 20 },
            list_guidance: CODE_MODE_LIST_GUIDANCE, receipt_required: ['collection_key', 'ordinal'], receipt_guidance: CODE_MODE_RECEIPT_GUIDANCE,
            meaning: 'Read retained code-mode collection heads and exact original output receipts, or collect available output from the original native cell. Collection preserves the actual response before native acknowledgement; it never starts a script, Goal or model turn. Pending or missing custody remains unresolved.' },
          source_binding: 'source_command is your exact expected original source, never a new execution. The native owner compares it privately and returns true/false/null. Only true binds supplied bytes; null remains unknown. When supplied, mutating control requires a positive match before effects. Include source_command in actual qualification control/read requests so their original custody retains the compared bytes.',
          output_scope: 'Live polls return a non-draining head/tail snapshot. A historical_exit poll gives the settled exit from the exact closed Session only. It cannot establish output, source identity, a checkpoint or calculation success. readOperation addresses a native operation in its original Session.',
          meaning: 'The exact original Session owns command input, output and control. readOperation requires its original operation ID. Missing or uncertain custody never permits a replacement process or repeated input.' }
      }
      if (['read', 'list', 'continuation'].includes(action)) {
        const memberList = action === 'list' && input.native_thread_id !== undefined
        const allowed = memberList ? ['action', 'execution_id', 'native_thread_id', 'process_id', 'custody_id']
          : action === 'list' ? ['action', 'execution_id'] : ['action', 'execution_id', 'calculation_id']
        if (Object.keys(input).some(key => !allowed.includes(key))) throw new Error('participant_calculation_fields_invalid')
        const executionId = text(input.execution_id)
        const authorization = await authorizeCalculation(caller, executionId, 'poll')
        if (memberList) return { ...await listActiveMemberCommands(caller, executionId, text(input.native_thread_id),
          input.process_id === undefined ? undefined : text(input.process_id), input.custody_id === undefined ? undefined : text(input.custody_id)), authorization }
        if (action === 'list') return { calculations: await calculations.listForExecution(executionId), authorization,
          ...(executionId === caller.executionId ? { member_reads: memberCommandReads(calculationExecution(caller)) } : {}) }
        const calculationId = text(input.calculation_id)
        if (action === 'read') return { ...await calculations.inspect(executionId, calculationId), authorization }
        return { ...(await calculations.continuation(executionId, calculationId)), authorization }
      }
      if (['delivery_prepare', 'delivery_read', 'delivery_advance', 'delivery_run'].includes(action)) {
        const allowed = ['action', ...(action === 'delivery_prepare' ? ['source_execution_id', 'calculation_id'] : ['delivery_id']),
          ...(['delivery_advance', 'delivery_run'].includes(action) ? ['expected_revision'] : [])]
        if (Object.keys(input).some(key => !allowed.includes(key))) throw new Error('participant_calculation_fields_invalid')
        if (action === 'delivery_prepare') return { delivery: await calculations.prepareDelivery(originalId, caller,
          text(input.source_execution_id), text(input.calculation_id)) }
        const deliveryId = text(input.delivery_id)
        if (action === 'delivery_read') return { delivery: await calculations.readDelivery(caller, deliveryId) }
        if (!Number.isSafeInteger(input.expected_revision) || Number(input.expected_revision) < 0) throw new Error('calculation_delivery_revision_invalid')
        if (action === 'delivery_run') return { delivery: await calculations.runDelivery(originalId, caller, deliveryId,
          input.expected_revision as number, async () => !initialized || closing || closed || control.isShuttingDown() || !host.calculationDeliveryMayProceed(caller)) }
        return { delivery: await calculations.advanceDelivery(originalId, caller, deliveryId, input.expected_revision as number) }
      }
      if (['code_mode_list', 'code_mode_collect', 'code_mode_receipt'].includes(action)) {
        if (action === 'code_mode_list') {
          const failure = codeModeListInputFailure(input, originalId)
          if (failure) return failure
        } else if (action === 'code_mode_receipt') {
          const failure = codeModeReceiptInputFailure(input, originalId)
          if (failure) return failure
        } else if (Object.keys(input).some(key => !['action', 'execution_id'].includes(key))) {
          throw new Error('participant_calculation_fields_invalid')
        }
        const executionId = text(input.execution_id)
        const authorization = await authorizeCalculation(caller, executionId, 'poll')
        if (action === 'code_mode_collect') return { ...(await host.collectNativeCodeMode(executionId)), authorization }
        if (action === 'code_mode_receipt') {
          return { ...(await host.readNativeCodeModeReceipt(executionId, text(input.collection_key), input.ordinal as number, principal)), authorization }
        }
        const after = input.after === undefined ? null : text(input.after)
        const pageSize = input.page_size === undefined ? 64 : input.page_size
        return { ...host.nativeCodeModeCollections(executionId, after, pageSize as number), receipt_selection: CODE_MODE_RECEIPT_GUIDANCE, authorization }
      }
      if (action === 'interrupt' && Object.hasOwn(input, 'plan')) return interruptOwnedCommand(caller, originalId, input)
      if (!['poll', 'write', 'interrupt', 'terminate', 'readOperation'].includes(action)) throw new Error('participant_calculation_action_invalid')
      const allowed = ['action', 'execution_id', 'native_thread_id', 'item_id', 'process_id', 'custody_id', ...(action === 'write' ? ['chars'] : []),
        ...(action === 'readOperation' ? ['original_operation_id'] : ['source_command'])]
      if (Object.keys(input).some(key => !allowed.includes(key))) throw new Error('participant_calculation_fields_invalid')
      const executionId = text(input.execution_id)
      const itemId = text(input.item_id)
      const processId = text(input.process_id)
      if (action === 'write' && typeof input.chars !== 'string') throw new Error('participant_calculation_chars_required')
      if (input.source_command !== undefined && (typeof input.source_command !== 'string' || input.source_command.includes('\0'))) throw new Error('participant_calculation_source_invalid')
      const execution = host.lookupExecution(executionId)
      if (!execution?.nativeThreadId) throw new Error('participant_calculation_execution_not_retained')
      const targetThreadId = input.native_thread_id === undefined ? execution.nativeThreadId : text(input.native_thread_id)
      resolveParticipantCalculationMember(execution, { participantId: execution.participantId, executionId, nativeThreadId: targetThreadId })
      const authorization = await bridge.readOrganization({ mode: 'authorize_execution_control', id: execution.participantId,
        action: action as 'poll' | 'write' | 'interrupt' | 'terminate' | 'readOperation' }, principal)
      const facts = object(authorization.authorization)
      if (authorization.mission_id !== config.missionId || facts.target_participant_id !== execution.participantId
        || facts.target_execution_id !== execution.executionId || facts.target_native_thread_id !== execution.nativeThreadId
        || facts.action !== action) throw new Error('participant_calculation_authorization_binding_changed')
      const operationId = action === 'readOperation' ? text(input.original_operation_id) : originalId
      if (action === 'poll') {
        const latest = host.lookupExecution(executionId)
        if (latest?.nativeThreadId !== execution.nativeThreadId) throw new Error('participant_calculation_authorization_binding_changed')
        const member = resolveParticipantCalculationMember(latest, { participantId: execution.participantId,
          executionId, nativeThreadId: targetThreadId })
        const historical = historicalCommandPoll(member.custody, executionId, targetThreadId, operationId,
          itemId, processId, input.custody_id === undefined ? undefined : text(input.custody_id))
        if (historical) return historical
      }
      const boundary = host.boundaryForExecution(executionId)
      if (!boundary) return { executionId, operationId, state: 'uncertain', reason: 'original_native_session_not_available',
        result: null, authorization }
      const operation: ManagedParticipantCommandOperation = action === 'poll' || action === 'readOperation'
        ? { operationId, itemId, processId, action, ...(input.custody_id === undefined ? {} : { custodyId: text(input.custody_id) }),
          ...(input.source_command === undefined ? {} : { expectedSourceCommand: input.source_command as string }) }
        : { operationId, itemId, processId, action: action as 'write' | 'interrupt' | 'terminate',
          custodyId: text(input.custody_id), ...(action === 'write' ? { chars: input.chars as string } : {}),
          ...(input.source_command === undefined ? {} : { expectedSourceCommand: input.source_command as string }) }
      if (action === 'interrupt' || action === 'write' || action === 'terminate') {
        const sameFamily = caller.executionId === executionId
        // Independent controls require the target family held with zero admitted tools.
        // The requesting callback itself makes that impossible inside the same family.
        const target = sameFamily ? null : await boundary.readManagedParticipantState(targetThreadId)
        const current = target?.freshness === 'fresh' && target.control?.custodyId === operation.custodyId ? target.control : null
        if (sameFamily || (current && (!current.held || (current.familyAdmittedTools ?? current.admittedTools) > 0))) {
          const reason = sameFamily ? 'same_family_command_control_requires_independent_caller' : 'target_command_family_requires_held_settled_admission'
          return { status: 'rejected', state: 'rejected', reason, error: { code: reason, outcome: 'not_executed' },
            executionId, custodyId: operation.custodyId, operationId, result: null, native_thread_id: targetThreadId, authorization,
            meaning: 'No independent control was dispatched. For ordinary work list the exact native member for interrupt_owned. For your own bounded unregistered trial include plan={interruptOwned:true,trialOwned:true} and the original formatted source_command. An authorized director in a separate execution can instead hold the target assignment, interrupt the original with source_command and poll it to settled saved exit, then resume the assignment.' }
        }
      }
      const outcome = await boundary.controlManagedCommand(targetThreadId, operation)
      return { ...outcome, native_thread_id: targetThreadId, authorization }
    },
    formalTools: role => formalToolsByRole[role],
    excludedFormalToolNames: role => formalNames.filter(name => !formalToolsByRole[role].some(tool => tool.name === name)),
    formal: async (tool, request, caller, signal, operationId, nativeCallerThreadId) => {
      if (tool === 'rh_mission_formal_grant') return resolvePersonalGrant(request, caller, signal)
      if (tool === 'rh_mission_admission_open') return bridge.openParticipantAdmissionCase(request, caller, signal, operationId)
      if (tool === 'rh_formal_attempt') return bridge.executeParticipantFormalAttempt(request as FormalAttemptRequest, caller, signal, operationId)
      const execution = host.lookupExecution(caller.executionId)
      if (!execution || execution.participantId !== caller.participantId || execution.nativeThreadId !== caller.nativeThreadId) throw new Error('participant_runtime_formal_binding_not_retained')
      if (tool === 'rh_mission_a1_review' && execution.role !== 'candidate_a1_reviewer') throw new Error('participant_runtime_formal_role_mismatch')
      if (tool === 'rh_mission_admission' && !['admission_reviewer', 'admitter'].includes(execution.role)) throw new Error('participant_runtime_formal_role_mismatch')
      if (!['rh_mission_a1_review', 'rh_mission_admission'].includes(tool)) throw new Error('participant_runtime_formal_tool_invalid')
      const input = object(request)
      let grant = execution.formalGrant
      if (!grant && nativeCallerThreadId === execution.nativeThreadId && execution.assignmentId
          && input.mode === 'retrieve' && input.cursor === undefined) {
        const current = await bridge.readOrganization({ mode: 'read', kind: 'assignment', id: execution.assignmentId }, caller, signal)
        const assignment = rows(current).find(row => row.record_kind === 'assignment' && row.record_id === execution.assignmentId)
        if (!assignment || !Number.isSafeInteger(assignment.revision)) throw new Error('participant_runtime_formal_assignment_not_current')
        grant = await resolvePersonalGrant({ participant_id: caller.participantId, assignment_revision: assignment.revision }, caller, signal)
      }
      if (!grant) {
        const read = ['usage', 'retrieve'].includes(String(object(request).mode))
        return { status: read ? 'read_failed' : 'rejected', operation_id: operationId,
          error: { code: 'participant_runtime_formal_grant_required', outcome: 'not_executed' },
          assignment_id: execution.assignmentId, participant_id: caller.participantId,
          ...(read ? {} : { owner_read: originalOperationRead(operationId) }),
          meaning: 'The Host did not send this call to Core. From the assigned participant’s root thread, call rh_mission_formal_grant with the participant_id and current assignment_revision. After receiving the grant, check the current Case or A1 and make a fresh call if it still applies.' }
      }
      const result = await bridge.executeParticipantFormal(request, grant, caller, signal, operationId)
      if (tool === 'rh_mission_a1_review' && input.mode === 'submit' && result.status === 'rejected') {
        const refusal = object(result.error)
        if (refusal.code === 'candidate_a1_review_request_invalid' && refusal.outcome === 'not_executed') {
          return { ...result, operation_id: operationId, owner_read: originalOperationRead(operationId) }
        }
      }
      return result
    },
  }, {
    admit: (admission, order, timings, waiting) => control.admit(admission, order, timings, waiting),
    admitTurn: reserve => control.admitTurn(reserve),
    settle: (settlement, order, timings) => control.settle(settlement, order, timings),
    blocked: () => control.activationBlocked(),
    isShuttingDown: () => control.isShuttingDown() || closing || closed,
    quotaOnlyBlocked: () => control.quotaOnlyBlocked(),
    changed: () => host.wake(),
    pauseOperationIdentity: async () => {
      const { pauses } = await control.snapshot()
      return pauses.find(pause => pause.reason !== 'quota')?.operation_id
        ?? control.shutdownOperationId()
        ?? pauses[0]?.operation_id ?? null
    },
    isPlannedPause,
    quotaSuspended: async evidence => {
      const observedAt = text(evidence.observed_at)
      // The native usage-limited outcome is the denial evidence. A later rate
      // read may be unavailable or have already reset; it does not erase it.
      const resolved = await resolveQuotaDenialAttribution({
        cached: lastCapacity,
        readCapacity,
      })
      const actual: ParticipantCapacityObservation = { account_binding: accountBinding,
        observation_id: `native-denial:${hash(JSON.stringify(evidence))}`, observed_at: observedAt,
        availability: 'unavailable', fresh: true, native_account_id: resolved.native_account_id,
        reset_at: resolved.reset_at }
      capacityDue = Math.max(capacityDue, Date.now() + 60_000)
      const effect = await control.recordQuotaSuspension({ operation_id: actual.observation_id, detail: 'Selected account returned a native usage-limit outcome.', evidence: actual })
      if (effect.result.coalesced_into_operation_id === undefined) {
        notifications?.usageSuspended(actual.observation_id)
      }
    },
    refreshCapacity: async () => {
      if (!initialized || closing || closed || control.isShuttingDown()
        || !restrictions?.pauses.some(pause => pause.reason === 'quota') || Date.now() < capacityDue) return
      capacityDue = Date.now() + capacityBackoffMs
      try {
        const read = await control.checkCapacity()
        if (read.cleared_pause_operation_ids.length) {
          capacityBackoffMs = 60_000
          fastCapacityBackoffMs = 2_000
          capacityDue = 0
          return
        }
        if (read.observation.fresh && read.observation.availability === 'unavailable' && read.observation.native_account_id
            && restrictions?.pauses.some(pause => pause.reason === 'quota')
            && !restrictions.pauses.some(pause => pause.reason === 'quota' && pause.native_account_id)) {
          await control.recordQuotaSuspension({
            operation_id: `capacity-unavailable:${read.observation.observation_id}`,
            detail: 'Selected account confirmed unavailable on capacity check.',
            evidence: read.observation,
          })
        }
        if (read.observation.fresh && read.observation.availability === 'available') {
          const delay = fastCapacityBackoffMs
          fastCapacityBackoffMs = Math.min(fastCapacityBackoffMs * 2, 5_000)
          capacityBackoffMs = 60_000
          capacityDue = Date.now() + delay
          return
        }
        fastCapacityBackoffMs = 2_000
        capacityBackoffMs = Math.min(capacityBackoffMs * 2, 15 * 60_000)
        const reset = read.observation.reset_at === null || read.observation.reset_at === undefined ? NaN : Date.parse(read.observation.reset_at)
        capacityDue = Number.isFinite(reset) && reset > Date.now()
          ? Math.max(Date.now() + 60_000, Math.min(reset + 1_000, Date.now() + capacityBackoffMs))
          : Date.now() + capacityBackoffMs
      } catch {
        // Unreadable, ambiguous or changed account state preserves every pause.
        // This is an observation retry, never a model request or account switch.
        lastCapacity = { account_binding: accountBinding, observation_id: randomUUID(), observed_at: new Date().toISOString(), fresh: false, availability: 'unknown' }
        fastCapacityBackoffMs = 2_000
        capacityBackoffMs = Math.min(capacityBackoffMs * 2, 15 * 60_000)
        capacityDue = Date.now() + capacityBackoffMs
      }
    },
  })
  try {
    await host.initialize(options?.onBeforeAdmission)
  }
  catch (error) {
    closing = true
    // onControlReady can already have published a durable signal-triggered pause.
    // Join its writer before the caller can release the runtime owner lease.
    await control.close()
    throw error
  }
  initialized = true
  decisions.update()
  void bridge.setWalLifetime?.(!control.activationBlocked())
  const server = new ParticipantControlServer({ socketPath: path.join(config.runtimeDir, 'mission-control.sock'),
    exclusiveRuntimeLockHeld: true, control })
  const closure = new ParticipantRuntimeClosure({
    settleOriginals: async () => {
      await Promise.all([decisions?.close(), bridge.setWalLifetime?.(false), control.close()])
      await communications.drain()
      if ((await sourceReadiness()).status !== 'ready') throw new Error('participant_runtime_recovery_not_settled')
    },
    closeHost: () => host.close(),
    closeReaders: () => readers.closeAll(),
    closeServer: () => server.close(),
  })
  return { host, control, server,
    beginShutdown: (operationId?: string) => {
      const id = control.beginShutdown(operationId)
      host.wake()
      return id
    },
    close: () => {
      closing = true
      closeAttemptActive = true
      return closure.close().then(() => { closed = true }, error => {
        closeFailure = closure.failure
        throw error
      }).finally(() => { closeAttemptActive = false })
    } }
}
