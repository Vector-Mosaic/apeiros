import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import type { ManagedParticipantCommand } from '../../../packages/codex-thread-core/dist/index.js'
import { missionPermissionProfileId, RELEASE_CODEX_CLI_RELATIVE_PATH } from './config.js'
import { ParticipantCommunications, participantDigest, type ParticipantCommunicationOwners, type LostPresentation } from './participant-communications.js'
import { readStoppedParticipantControl, type ParticipantControlBinding } from './participant-control.js'
import { ParticipantDirectionCustody } from './participant-directions.js'
import { checkFailedScheduler, checkFailedHelperDirections, checkCrashPendingDirections } from './participant-stopped-directions.js'
import { ParticipantCalculations, isFailedCalculationWithoutReceipt, matchesFailedCalculationExit, isPriorTerminalMaterialUnavailable, verifyRetainedCompletedCalculation, type CalculationRecord, type CalculationDisposition } from './participant-calculations.js'
import { verifyPriorRetiredCalculation } from './participant-calculation-retirement.js'
import { heldFamilyAtReboot, verifyRebootWitness, verifyCurrentReboot } from './participant-stopped-reboot.js'
import { hasContinuation, sameContinuation, stoppedModeMatches } from './participant-stopped-mode.js'
import { verifyClosedRetiredPreflight } from './participant-stopped-former.js'
import { containedHelperCommandFamily, failedCommandFamily, readContainedHelperCommandOriginal, readFailedCommandOriginal, retainedCompletedFamily,
  type ContainedHelperCommand, type FailedCommandFamily, unstartedPeerFamily, verifyPeerNativeFiles } from './participant-stopped-family.js'
import { requireCurrentStoppedCommandScope, verifyStoppedCommandScope } from './participant-stopped-physical-closure.js'
import { identifyStoppedAuxiliaryReaders } from './participant-stopped-readers.js'
import { verifyStoppedCrashScope, requireCurrentStoppedCrashScope } from './participant-stopped-crash.js'
import { readCrashMaintenanceObservations } from './participant-stopped-crash-observations.js'
import { lostSessionFamily } from './participant-stopped-lost-session.js'
import { readStoppedStartupOriginal, verifyStoppedStartupOriginal } from './participant-stopped-startup.js'
import { readPriorCompletedCut, priorCompletedEvidence, checkedPriorCompletedRow } from './participant-stopped-prior-completion.js'
import { verifyInitialTurnWitness,replayInitialTurnWitness,checkInitialTurnCut,type InitialTurnCut } from './participant-stopped-initial-turn.js'
import { inspectMaintenanceFamily, maintenanceRefusalOriginals, pendingContainedHelperCommand, pendingRefusalCommands, stoppedOutputFamily, stoppedStartupFamily, stoppedPendingOutputFamily, withoutTerminalPollId, type HeldCommandInventory, type StoppedOutputHelper } from './participant-stopped-family.js'
import { parsePendingOutputCells, readPendingOutputTail, verifyPendingOutputTail, type PendingOutputCell } from './participant-stopped-pending-output.js'
import { verifyInterruptedOutputOriginal } from './participant-stopped-interrupted-output.js'
import { heldRestartFamily } from './participant-stopped-held.js'
import { parseClosedRetirement, verifyClosedRetirementRecord, verifyHeldRestartScope, verifyHeldRestartFiles,
  type ClosedRetirementSelector } from './participant-stopped-held-scope.js'
import { unloadedNativeFamily, type UnloadedFamilySelector } from './participant-stopped-unloaded.js'
import { failedHelperFamily, readOriginalExitRow } from './participant-stopped-helper-failure.js'
import { verifyHistoricalCalculation } from './participant-stopped-historical-calculation.js'
import { readLostCalculationProof, verifyUnlaunchedCalculation } from './participant-stopped-calculation.js'
import { participantInstructionSourceRoot, rebindParticipantInstructions } from './participant-instructions.js'
import { ParticipantNativeOutputCustody } from './participant-native-output.js'
import { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import { ParticipantStateStore, participantRequestBindingMetadata, isCollectionSettled, role1ResponsibilityId, type ParticipantExecutionRecord, type ParticipantRecoveryReference,
  type ParticipantCodeModeCollection, type ParticipantCodeModeRuntimeFailure, type ParticipantClosedNativeCustody, type ParticipantHostState } from './participant-state.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'

type Evidence = { path: string; sha256: string }
type HeldServiceEvidence = { status: Evidence; processes_before: Evidence; processes_after: Evidence; service_scope: Evidence }
export type InitialTurnSelector = {execution_id:string; native_thread_id:string; custody_id:string; witness?:Evidence}
type CalculationSelector = {execution_id:string; calculation_id:string}
type UnavailableCalculation = CalculationSelector & {retirement?:Evidence}
export type MaintenanceObligations = ParticipantControlBinding & {runtime_dir:string; original_pause:{operation_id:string};
  prior_completed_cut?:Evidence; unsubmitted_turns?:InitialTurnSelector[]; startup_refusals:FailedCommandFamily[];
  contained_helper_commands?:ContainedHelperCommand[]; cells?:PendingOutputCell[];
  failed_calculations:CalculationSelector[]; unavailable_calculations:UnavailableCalculation[]}
type InterruptedOutput = HeldServiceEvidence & { guard: Evidence; rollout: Evidence; drafts: Array<Evidence & {call_id: string}> }
type InterruptedCollection = { nativeThreadId: string; collectionKey: string; expectedHead: ParticipantCodeModeCollection; originalYieldsSha256: string; interruptedMissingCell?: true; runtimeFailure?: ParticipantCodeModeRuntimeFailure }
type Rejection = { requestSequence: number; responseSequence: number; error: Evidence }
export interface StoppedParticipantRecoveryRequest {
  schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1'
  operation_id: string
  mission_id: string
  release_sha: string
  workspace_root: string
  runtime_dir: string
  participant_index_sha256: string
  anchor_execution_id: string
  /** Actual new, held native incarnation which the Host never committed. */
  held_rebind?: { execution_id: string; prior_custody_id: string; resumed_custody_id: string;
    resume_request_sequence: number; resume_response_sequence: number }
  /** Original held native process whose bound scientific assignment never received its first turn. */
  unstarted_turn?: { execution_id: string; native_pid: number; start_request_sequence: number; start_response_sequence: number }
  /** A held family with a failed command proven to have created no process. */
  failed_command_family?: FailedCommandFamily
  /** The original supervisor could not establish settlement. Separate service closure settles its physical scope later. */
  contained_helper_command?: ContainedHelperCommand
  /** Former executives whose failed preflight never opened their already-closed original Session. */
  closed_retired_preflights?: { execution_ids: string[]; organization: Evidence; failed_scheduler?: Evidence }
  rebooted_parked?: { shutdown: Evidence; kernel: Evidence }
  /** A held restart after a completed lost-Session reconciliation. */
  held_restart?: { hold_release_sha: string; status: Evidence; processes_before: Evidence; processes_after: Evidence; service_scope: Evidence }
  contained_pending_outputs?: HeldServiceEvidence & {cells: PendingOutputCell[]; prior_completed_cut?:Evidence; unsubmitted_turns?:InitialTurnSelector[]; startup_refusals?: FailedCommandFamily[]; contained_helper_commands?: ContainedHelperCommand[]; failed_calculations?: CalculationSelector[]; unavailable_calculations?: UnavailableCalculation[]; unloaded?: UnloadedFamilySelector; closed_retirement?: ClosedRetirementSelector}
  interrupted_output?: InterruptedOutput
  contained_startup_failure?: HeldServiceEvidence & { command: FailedCommandFamily }
  crashed_service?: { physical_scope: Evidence; calculation_custody: Evidence; maintenance_incarnation: string;
    maintenance_manifest_sha256: string; source_release_root: string; pending_directions?: Evidence }
  original_pause: { operation_id: string; revision: number; state_sha256: string; operation_sha256: string }
  evidence: { status: Evidence; processes_before: Evidence; processes_after: Evidence; observations: Evidence; service_scope?: Evidence }
  input_reconciliations: Array<{ executionId: string; messageId: string; deliveryId: string; attemptIndex: number;
    expectedAttemptSha256: string; presentationSha256: string; rejection: Rejection }>
  collection_reconciliations: Array<{ executionId: string; collectionKey: string; expectedHead: ParticipantCodeModeCollection;
    rejection: Rejection; terminal: Evidence }>
}
// Reboot evidence is disjoint from before/after process-FD inventories.
export type RebootedParkedRecoveryRequest = Omit<StoppedParticipantRecoveryRequest,
  'evidence' | 'crashed_service' | 'rebooted_parked' | 'failed_command_family' | 'contained_helper_command' | 'held_rebind' | 'closed_retired_preflights' | 'unstarted_turn'> & {
    rebooted_parked: { shutdown: Evidence; kernel: Evidence }
  }
const hash = (value: string | Buffer): string => createHash('sha256').update(value).digest('hex')
const obj = (value: unknown, label = 'object'): JsonObject => {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('stopped_recovery_' + label + '_invalid')
  return value as JsonObject
}
const str = (value: unknown, label = 'text'): string => {
  if (typeof value !== 'string' || !value || value.trim() !== value || value.includes('\0')) throw new Error('stopped_recovery_' + label + '_invalid')
  return value
}
const list = (value: unknown, label = 'array'): unknown[] => {
  if (!Array.isArray(value)) throw new Error('stopped_recovery_' + label + '_invalid')
  return value
}
const sha = (value: unknown): string => {
  const text = str(value, 'sha256')
  if (!/^[a-f0-9]{64}$/.test(text)) throw new Error('stopped_recovery_sha256_invalid')
  return text
}
const time = (value: unknown): number => {
  const parsed = Date.parse(str(value, 'timestamp'))
  if (!Number.isFinite(parsed)) throw new Error('stopped_recovery_timestamp_invalid')
  return parsed
}
const same = (a: unknown, b: unknown): boolean => participantDigest(a) === participantDigest(b)
export function parseContainedHelperCommands(input: unknown): ContainedHelperCommand[] {
  const entries = list(input).map(v => {
    const r = obj(v), item = obj(r.canonical_item)
    if (!same(Object.keys(r).sort(), ['canonical_item','custody_id','execution_id','item_id','native_thread_id','process_id','turn_id'])
        || !same(Object.keys(item).sort(), ['end_byte','path','sha256','start_byte']) || !path.isAbsolute(str(item.path))
        || !Number.isSafeInteger(item.start_byte) || Number(item.start_byte) < 0 || !Number.isSafeInteger(item.end_byte)
        || Number(item.end_byte) <= Number(item.start_byte)) {
      throw new Error('stopped_recovery_contained_helper_selector_invalid')
    }
    sha(item.sha256); str(r.custody_id); str(r.process_id); str(r.execution_id); str(r.native_thread_id); str(r.turn_id); str(r.item_id)
    return r as unknown as ContainedHelperCommand
  })
  if (new Set(entries.map(v => v.execution_id)).size !== entries.length) {
    throw new Error('stopped_recovery_contained_helper_inventory_invalid')
  }
  return entries
}

function parseRequest(value: unknown): StoppedParticipantRecoveryRequest {
  const request = obj(value)
  if (request.schema_version !== 'workstation_control.rh_stopped_participant_recovery_request.v1') throw new Error('stopped_recovery_request_schema_invalid')
  for (const key of ['operation_id', 'mission_id', 'release_sha', 'anchor_execution_id']) str(request[key], key)
  for (const key of ['workspace_root', 'runtime_dir']) if (!path.isAbsolute(str(request[key], key))) throw new Error('stopped_recovery_path_invalid')
  sha(request.participant_index_sha256)
  const pause = obj(request.original_pause)
  str(pause.operation_id); sha(pause.state_sha256); sha(pause.operation_sha256)
  if (!Number.isSafeInteger(pause.revision) || (pause.revision as number) < 0) throw new Error('stopped_recovery_revision_invalid')
  if (request.contained_pending_outputs !== undefined) {
    const refs = obj(request.contained_pending_outputs)
    const retirement = refs.closed_retirement === undefined ? undefined : parseClosedRetirement(refs.closed_retirement)
    if (retirement && (refs.unloaded !== undefined || refs.prior_completed_cut !== undefined
        || retirement.execution_id === request.anchor_execution_id)) throw new Error('stopped_recovery_closed_retirement_scope_changed')
    if (refs.prior_completed_cut!==undefined) {
      if (!same(Object.keys(obj(refs.prior_completed_cut)).sort(),['path','sha256']) || refs.unloaded) throw new Error('stopped_recovery_prior_completed_selector_invalid')
      evidenceRef(refs.prior_completed_cut)
    }
    if (refs.unloaded !== undefined) {
      const u = obj(refs.unloaded)
      const required = ['custody_id','execution_id','native_evidence','native_pid','native_thread_id','start_ticks']
      if (u.failed_scheduler !== undefined) {
        required.push('failed_scheduler')
        const failure = obj(u.failed_scheduler)
        if (!same(Object.keys(failure).sort(), ['directions_after','directions_before','origin','process_exit'])) throw new Error('stopped_recovery_failed_helper_selector_invalid')
        for (const ref of Object.values(failure)) evidenceRef(ref)
      }
      if (!same(Object.keys(u).sort(),required.sort())
        || str(u.execution_id) !== request.anchor_execution_id || !str(u.native_thread_id) || !str(u.custody_id)
        || !Number.isSafeInteger(u.native_pid) || Number(u.native_pid) < 2 || !Number.isSafeInteger(u.start_ticks) || Number(u.start_ticks) < 1) {
        throw new Error('stopped_recovery_unloaded_selector_invalid')
      }
      evidenceRef(u.native_evidence)
    }
    const selected = refs.unavailable_calculations === undefined ? [] : list(refs.unavailable_calculations).map(value => {
      const row = obj(value), expected = ['calculation_id','execution_id']
      if (row.retirement !== undefined) { expected.push('retirement'); evidenceRef(row.retirement) }
      if (!same(Object.keys(row).sort(),expected.sort())) throw new Error('stopped_recovery_unavailable_calculation_selector_invalid')
      return { execution_id:str(row.execution_id), calculation_id:str(row.calculation_id) }
    })
    if (refs.unavailable_calculations !== undefined && (!selected.length || new Set(selected.map(v=>JSON.stringify(v))).size !== selected.length)) {
      throw new Error('stopped_recovery_unavailable_calculation_inventory_invalid')
    }
    const failed=refs.failed_calculations===undefined ? [] : list(refs.failed_calculations).map(v=>{
      const r=obj(v)
      if (!same(Object.keys(r).sort(),['calculation_id','execution_id'])) throw new Error('stopped_recovery_failed_calculation_selector_invalid')
      return {execution_id:str(r.execution_id),calculation_id:str(r.calculation_id)}
    })
    const refusals=refs.startup_refusals===undefined ? [] : list(refs.startup_refusals).map(v=>{
      const r=obj(v), item=obj(r.canonical_item)
      if (!same(Object.keys(r).sort(),['canonical_item','custody_id','execution_id','item_id','native_thread_id','turn_id'])
          || !same(Object.keys(item).sort(),['end_byte','path','sha256','start_byte']) || !path.isAbsolute(str(item.path))
          || !Number.isSafeInteger(item.start_byte) || Number(item.start_byte)<0 || !Number.isSafeInteger(item.end_byte)
          || Number(item.end_byte)<=Number(item.start_byte)) throw new Error('stopped_recovery_startup_refusal_selector_invalid')
      sha(item.sha256);str(r.custody_id)
      return {execution_id:str(r.execution_id),native_thread_id:str(r.native_thread_id),turn_id:str(r.turn_id),item_id:str(r.item_id)}
    })
    const containedHelpers = refs.contained_helper_commands === undefined ? [] : parseContainedHelperCommands(refs.contained_helper_commands)
    const unsubmitted=refs.unsubmitted_turns===undefined ? [] : list(refs.unsubmitted_turns).map(v=>{
      const r=obj(v)
      const keys=['custody_id','execution_id','native_thread_id']
      if (r.witness!==undefined) {
        keys.push('witness')
        if (!same(Object.keys(obj(r.witness)).sort(),['path','sha256'])) throw new Error('stopped_recovery_unsubmitted_turn_selector_invalid')
      }
      if (!same(Object.keys(r).sort(),keys)) throw new Error('stopped_recovery_unsubmitted_turn_selector_invalid')
      return {execution_id:str(r.execution_id),native_thread_id:str(r.native_thread_id),custody_id:str(r.custody_id),
        ...(r.witness===undefined ? {} : {witness:evidenceRef(r.witness)})}
    })
    if ((refs.unsubmitted_turns!==undefined && !unsubmitted.length) || new Set(unsubmitted.map(v=>v.execution_id)).size!==unsubmitted.length
        || new Set(unsubmitted.map(v=>v.native_thread_id)).size!==unsubmitted.length
        || unsubmitted.some(v=>[...selected,...failed,...refusals,...containedHelpers,...list(refs.cells).map(c=>obj(c))].some(other=>other.execution_id===v.execution_id))) {
      throw new Error('stopped_recovery_unsubmitted_turn_inventory_invalid')
    }
    if ((refs.failed_calculations!==undefined && !failed.length) || (refs.startup_refusals!==undefined && !refusals.length)
        || (refs.contained_helper_commands!==undefined && !containedHelpers.length)
        || new Set([...selected,...failed].map(v=>JSON.stringify([v.execution_id,v.calculation_id]))).size!==selected.length+failed.length
        || new Set(refusals.map(v=>JSON.stringify(v))).size!==refusals.length || ((failed.length || refusals.length || containedHelpers.length || unsubmitted.length) && refs.unloaded)) {
      throw new Error('stopped_recovery_maintenance_inventory_invalid')
    }
    if (['evidence','interrupted_output','contained_startup_failure','held_restart','rebooted_parked','crashed_service','failed_command_family',
      'contained_helper_command','unstarted_turn','closed_retired_preflights','held_rebind'].some(k=>request[k] !== undefined)
        || !same(Object.keys(refs).sort(),['cells','processes_after','processes_before','service_scope','status',
          ...(refs.prior_completed_cut ? ['prior_completed_cut'] : []),...(unsubmitted.length ? ['unsubmitted_turns'] : []),...(failed.length ? ['failed_calculations'] : []),...(refusals.length ? ['startup_refusals'] : []),
          ...(containedHelpers.length ? ['contained_helper_commands'] : []),
          ...(retirement ? ['closed_retirement'] : []),
          ...(selected.length ? ['unavailable_calculations'] : []),...(refs.unloaded ? ['unloaded'] : [])].sort())
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) throw new Error('stopped_recovery_pending_output_request_invalid')
    for (const key of ['status','processes_before','processes_after','service_scope']) evidenceRef(refs[key])
    const parsed = parsePendingOutputCells(refs.cells,str(request.anchor_execution_id),!!refs.unloaded || !!retirement || [...selected,...failed,...refusals,...containedHelpers,...unsubmitted].some(c=>c.execution_id === request.anchor_execution_id))
    if (refs.unloaded && (parsed.some(c=>c.execution_id === request.anchor_execution_id) || selected.some(c=>c.execution_id === request.anchor_execution_id))) {
      throw new Error('stopped_recovery_unloaded_open_material')
    }
  } else if (request.contained_startup_failure !== undefined) {
    const refs = obj(request.contained_startup_failure), command = obj(refs.command), item = obj(command.canonical_item)
    if (['evidence','interrupted_output','held_restart','rebooted_parked','crashed_service','failed_command_family','contained_helper_command','unstarted_turn','closed_retired_preflights','held_rebind'].some(k=>request[k] !== undefined)
        || !same(Object.keys(refs).sort(),['command','processes_after','processes_before','service_scope','status'])
        || !same(Object.keys(command).sort(),['canonical_item','custody_id','execution_id','item_id','native_thread_id','turn_id'])
        || !same(Object.keys(item).sort(),['end_byte','path','sha256','start_byte'])
        || command.execution_id !== request.anchor_execution_id || !path.isAbsolute(str(item.path)) || !Number.isSafeInteger(item.start_byte)
        || Number(item.start_byte) < 0 || !Number.isSafeInteger(item.end_byte) || Number(item.end_byte) <= Number(item.start_byte)
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) throw new Error('stopped_recovery_contained_startup_request_invalid')
    for (const key of ['status','processes_before','processes_after','service_scope']) evidenceRef(refs[key])
    for (const key of ['native_thread_id','custody_id','turn_id','item_id']) str(command[key])
    sha(item.sha256)
  } else if (request.interrupted_output !== undefined) {
    const supplied = obj(request.interrupted_output)
    if (['evidence','held_restart','rebooted_parked','crashed_service','failed_command_family','contained_helper_command','unstarted_turn','closed_retired_preflights','held_rebind'].some(k => request[k] !== undefined)
        || !same(Object.keys(supplied).sort(), ['drafts','guard','processes_after','processes_before','rollout','service_scope','status'])
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) throw new Error('stopped_recovery_interrupted_request_invalid')
    for (const k of ['status','processes_before','processes_after','service_scope','guard','rollout']) evidenceRef(supplied[k])
    const ids = list(supplied.drafts).map(value => { const ref = obj(value); evidenceRef(ref); return str(ref.call_id) })
    if (ids.length !== 2 || new Set(ids).size !== ids.length) throw new Error('stopped_recovery_interrupted_drafts_changed')
  } else if (request.held_restart !== undefined) {
    const held = obj(request.held_restart)
    if (['evidence','rebooted_parked','crashed_service','failed_command_family','contained_helper_command','unstarted_turn','closed_retired_preflights','held_rebind'].some(k => request[k] !== undefined)
        || !same(Object.keys(held).sort(), ['hold_release_sha','processes_after','processes_before','service_scope','status'])
        || !/^[a-f0-9]{40}$/.test(str(held.hold_release_sha)) || held.hold_release_sha !== request.release_sha
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) {
      throw new Error('stopped_recovery_held_restart_request_invalid')
    }
    for (const key of ['status','processes_before','processes_after','service_scope']) evidenceRef(held[key])
  } else if (request.crashed_service !== undefined) {
    const crash = obj(request.crashed_service)
    const expectedKeys = ['calculation_custody','maintenance_incarnation','maintenance_manifest_sha256','physical_scope','source_release_root']
    if (crash.pending_directions !== undefined) expectedKeys.push('pending_directions')
    if (['evidence', 'rebooted_parked', 'failed_command_family', 'contained_helper_command', 'unstarted_turn', 'closed_retired_preflights', 'held_rebind'].some(k => request[k] !== undefined)
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length
        || !same(Object.keys(crash).sort(), expectedKeys.sort())
        || !/^[a-f0-9-]{36}$/.test(str(crash.maintenance_incarnation))
        || !path.isAbsolute(str(crash.source_release_root)) || path.basename(str(crash.source_release_root)) !== request.release_sha) {
      throw new Error('stopped_recovery_crash_request_invalid')
    }
    evidenceRef(crash.physical_scope); evidenceRef(crash.calculation_custody); sha(crash.maintenance_manifest_sha256)
    if (crash.pending_directions !== undefined) evidenceRef(crash.pending_directions)
  } else if (request.rebooted_parked !== undefined) {
    const reboot = obj(request.rebooted_parked)
    if (['evidence','failed_command_family','contained_helper_command','unstarted_turn','closed_retired_preflights','held_rebind'].some(k => request[k] !== undefined)
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length
        || !same(Object.keys(reboot).sort(), ['kernel','shutdown'])) throw new Error('stopped_recovery_reboot_request_invalid')
    evidenceRef(reboot.kernel); evidenceRef(reboot.shutdown)
  } else {
    const proof = obj(request.evidence)
    for (const name of ['status','processes_before','processes_after','observations']) evidenceRef(proof[name])
    if ((proof.service_scope !== undefined) !== (request.contained_helper_command !== undefined)) throw new Error('stopped_recovery_service_scope_binding_invalid')
    if (proof.service_scope !== undefined) evidenceRef(proof.service_scope)
  }
  list(request.input_reconciliations); list(request.collection_reconciliations)
  if (request.failed_command_family !== undefined || request.contained_helper_command !== undefined) {
    const contained = request.contained_helper_command !== undefined
    if (contained && request.failed_command_family !== undefined) throw new Error('stopped_recovery_conflicting_command_sources')
    const failure = obj(contained ? request.contained_helper_command : request.failed_command_family), item = obj(failure.canonical_item)
    const required = ['canonical_item','custody_id','execution_id','item_id','native_thread_id','turn_id']
    if (contained) { required.push('process_id'); str(failure.process_id) }
    if (!same(Object.keys(failure).sort(), required.sort())
        || !same(Object.keys(item).sort(), ['end_byte','path','sha256','start_byte'])
        || request.held_rebind !== undefined || request.unstarted_turn !== undefined || request.closed_retired_preflights !== undefined
        || str(failure.execution_id) !== request.anchor_execution_id || !path.isAbsolute(str(item.path))
        || !Number.isSafeInteger(item.start_byte) || Number(item.start_byte) < 0
        || !Number.isSafeInteger(item.end_byte) || Number(item.end_byte) <= Number(item.start_byte)
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) {
      throw new Error('stopped_recovery_failed_command_request_invalid')
    }
    for (const key of ['native_thread_id','custody_id','turn_id','item_id']) str(failure[key])
    sha(item.sha256)
  }
  if (request.closed_retired_preflights !== undefined) {
    const former = obj(request.closed_retired_preflights)
    const ids = list(former.execution_ids).map(value => str(value))
    evidenceRef(former.organization)
    if (former.failed_scheduler !== undefined) evidenceRef(former.failed_scheduler)
    if (!same(Object.keys(former).sort(), former.failed_scheduler === undefined ? ['execution_ids','organization'] : ['execution_ids','failed_scheduler','organization']) || new Set(ids).size !== ids.length
        || !ids.includes(String(request.anchor_execution_id)) || request.unstarted_turn !== undefined || request.held_rebind !== undefined
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) {
      throw new Error('stopped_recovery_closed_retired_preflight_request_invalid')
    }
  }
  if (request.unstarted_turn !== undefined) {
    const item = obj(request.unstarted_turn)
    if (request.held_rebind !== undefined || str(item.execution_id) !== request.anchor_execution_id
        || !same(Object.keys(item).sort(), ['execution_id', 'native_pid', 'start_request_sequence', 'start_response_sequence'])
        || ['native_pid', 'start_request_sequence', 'start_response_sequence'].some(key => !Number.isSafeInteger(item[key]) || Number(item[key]) <= 0)
        || Number(item.start_response_sequence) <= Number(item.start_request_sequence)
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) {
      throw new Error('stopped_recovery_unstarted_turn_request_invalid')
    }
  }
  if (request.held_rebind !== undefined) {
    const bind = obj(request.held_rebind)
    if (!same(Object.keys(bind).sort(), ['execution_id', 'prior_custody_id', 'resume_request_sequence', 'resume_response_sequence', 'resumed_custody_id'])
        || str(bind.execution_id) !== request.anchor_execution_id || str(bind.prior_custody_id) === str(bind.resumed_custody_id)
        || !Number.isSafeInteger(bind.resume_request_sequence) || (bind.resume_request_sequence as number) < 1
        || !Number.isSafeInteger(bind.resume_response_sequence) || (bind.resume_response_sequence as number) <= (bind.resume_request_sequence as number)
        || list(request.input_reconciliations).length || list(request.collection_reconciliations).length) throw new Error('stopped_recovery_held_rebind_request_invalid')
  }
  return request as unknown as StoppedParticipantRecoveryRequest
}
function evidenceRef(value: unknown): Evidence {
  const ref = obj(value)
  if (!path.isAbsolute(str(ref.path))) throw new Error('stopped_recovery_evidence_path_invalid')
  return { path: ref.path as string, sha256: sha(ref.sha256) }
}
/** Sealed root-supplied originals are read with no-follow and exact byte identity.
 * The invoking Python domain owner additionally checks root custody and the
 * currently held runtime lease. This module never creates that authority. */
async function evidenceBytes(value: unknown): Promise<Buffer> {
  const ref = evidenceRef(value)
  let directory = path.dirname(ref.path)
  while (true) {
    const stat = await fs.promises.lstat(directory)
    if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('stopped_recovery_evidence_directory_invalid')
    const parent = path.dirname(directory); if (parent === directory) break; directory = parent
  }
  const file = await fs.promises.open(ref.path, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0))
  try {
    const before = await file.stat()
    if (!before.isFile() || before.nlink !== 1 || before.size <= 0 || before.size > 128 * 1024 * 1024
        || (process.platform !== 'win32' && (before.uid !== 0 || (before.mode & 0o022) !== 0))) throw new Error('stopped_recovery_evidence_file_invalid')
    const raw = await file.readFile(), after = await file.stat()
    if (before.dev !== after.dev || before.ino !== after.ino || before.size !== raw.length || after.size !== raw.length
        || before.mtimeMs !== after.mtimeMs || hash(raw) !== ref.sha256) throw new Error('stopped_recovery_evidence_changed')
    return raw
  } finally { await file.close() }
}
async function evidence(value: unknown): Promise<JsonObject> {
  const bytes = await evidenceBytes(value), text = bytes.toString('utf8')
  if (!Buffer.from(text).equals(bytes)) throw new Error('stopped_recovery_evidence_encoding_invalid')
  return obj(JSON.parse(text))
}
const binding = (execution: ParticipantExecutionRecord): ParticipantBinding => {
  if (execution.nativeThreadId === null) throw new Error('stopped_recovery_materialized_binding_required')
  return { participantId: execution.participantId, executionId: execution.executionId, nativeThreadId: execution.nativeThreadId }
}
const childOperation = (request: StoppedParticipantRecoveryRequest, id: string): string => request.operation_id + ':execution:' + id
export {evidence as readStoppedEvidence}

function owners(request: Pick<StoppedParticipantRecoveryRequest,'runtime_dir'|'mission_id'>) {
  const results = new ParticipantResultCustody(path.join(request.runtime_dir, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(request.runtime_dir, 'participant-operations'), results)
  const state = new ParticipantStateStore(path.join(request.runtime_dir, 'participants.json'), request.mission_id)
  const forbidden = async (): Promise<never> => { throw new Error('stopped_recovery_may_not_execute_native_or_scientific_work') }
  const communicationOwners: ParticipantCommunicationOwners = { authorize: forbidden, resolve: forbidden, present: forbidden, reconcile: forbidden }
  const communications = new ParticipantCommunications(path.join(request.runtime_dir, 'participant-communications'), communicationOwners)
  const directions = new ParticipantDirectionCustody(path.join(request.runtime_dir, 'participant-directions'),request.mission_id)
  return { results, operations, state, communications, directions, output: new ParticipantNativeOutputCustody(state, operations, () => undefined) }
}
async function pauseProof(request: StoppedParticipantRecoveryRequest) {
  const actual = await readStoppedParticipantControl(path.join(request.runtime_dir, 'participant-control'),
    { mission_id: request.mission_id, release_sha: request.release_sha, workspace_root: request.workspace_root }, request.original_pause.operation_id)
  if (actual.state.revision !== request.original_pause.revision || actual.stateSha256 !== request.original_pause.state_sha256
      || actual.operationSha256 !== request.original_pause.operation_sha256) throw new Error('stopped_recovery_original_pause_changed')
  return { ...request.original_pause, state: actual.operation.state }
}
async function absentProcess(pid: number, startTicks: number): Promise<void> {
  try {
    const raw = await fs.promises.readFile('/proc/' + pid + '/stat', 'utf8')
    const close = raw.lastIndexOf(')')
    const fields = raw.slice(close + 2).trim().split(/\s+/)
    if (Number(fields[19]) === startTicks) throw new Error('stopped_recovery_original_process_still_present')
  } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
}
export function previouslyClosed(execution: ParticipantExecutionRecord, includeCertifiedUnstarted = false): boolean {
  const formerUnstarted = includeCertifiedUnstarted && execution.phase === 'failed' && execution.nativeCustodyId
    && execution.unstartedTurnFailure && same(execution.unstartedTurnFailure, execution.closedNativeCustodyRecovery?.[execution.nativeCustodyId]?.recovery ?? null)
  const dormantSuspended = includeCertifiedUnstarted && execution.phase === 'suspended' && execution.disposition === 'suspend'
  if (!formerUnstarted && !dormantSuspended && execution.phase !== 'completed' && execution.phase !== 'retired') return false
  const members = [execution, ...Object.values(execution.nativeHelpers ?? {})]
  if (execution.pendingStoppedRecovery || members.some(member => {
    const id = member.nativeCustodyId, closed = id ? member.closedNativeCustodies[id] : null
    return !closed || !member.nativeThreadId || closed.custodyId !== id || closed.executionId !== execution.executionId
      || closed.nativeThreadId !== member.nativeThreadId || Object.values(member.nativeCodeModeCollections).some(head => !isCollectionSettled(head))
  })) throw new Error('stopped_recovery_terminal_original_not_closed')
  return true
}

async function containmentProof(request: StoppedParticipantRecoveryRequest, executions: ParticipantExecutionRecord[], host?: JsonObject) {
  const before = await evidence(request.evidence.processes_before), after = await evidence(request.evidence.processes_after)
  const preUnit = obj(before.unit), postUnit = obj(after.unit)
  const processes = list(before.processes).map(value => obj(value))
  if (!['deactivating', 'inactive', 'failed'].includes(String(preUnit.ActiveState)) || !str(preUnit.InvocationID)
      || !['inactive', 'failed'].includes(String(postUnit.ActiveState)) || String(postUnit.MainPID) !== '0'
      || list(after.processes).length !== 0 || time(after.observed_at) < time(before.observed_at)) throw new Error('stopped_recovery_physical_closure_unestablished')
  const cgroup = str(preUnit.ControlGroup)
  if (!cgroup.startsWith('/system.slice/') || cgroup.includes('..') || !cgroup.endsWith('.service')) throw new Error('stopped_recovery_cgroup_invalid')
  const seen = new Set<number>()
  for (const process of processes) {
    const pid = process.pid, ticks = process.start_ticks
    if (!Number.isSafeInteger(pid) || (pid as number) <= 1 || seen.has(pid as number) || !Number.isSafeInteger(ticks) || (ticks as number) < 1) throw new Error('stopped_recovery_process_identity_invalid')
    seen.add(pid as number); await absentProcess(pid as number, ticks as number)
  }
  if (!seen.has(Number(preUnit.MainPID))) throw new Error('stopped_recovery_host_process_missing')
  try {
    const remaining = await fs.promises.readFile('/sys/fs/cgroup' + cgroup + '/cgroup.procs', 'utf8')
    if (remaining.trim()) throw new Error('stopped_recovery_cgroup_not_empty')
  } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
  const canonical = processes.flatMap(process => list(process.canonical_fds).map(value => ({ process, fd: obj(value) })))
  const scopeEvidence = request.contained_helper_command ? await evidence(request.evidence.service_scope) : null
  const physicalClosure = scopeEvidence ? verifyStoppedCommandScope(before, after, scopeEvidence) : null
  if (scopeEvidence) await requireCurrentStoppedCommandScope(scopeEvidence)
  let readers = new Set<number>()
  if (request.contained_helper_command && scopeEvidence) {
    if (!host) throw new Error('stopped_recovery_verified_host_missing')
    const declared = host.retained_readers === undefined ? [] : list(host.retained_readers)
    if (declared.length || processes.some(p => Object.hasOwn(p, 'capacity_reader_workspace_root') || Object.hasOwn(p, 'native_control_stdio'))) {
      const anchor = executions.find(e => e.executionId === request.anchor_execution_id)
      const origins = canonical.filter(({ process, fd }) => process.workspace_root === anchor?.workspaceRoot
        && fd.path === request.contained_helper_command!.canonical_item.path)
      if (origins.length !== 1) throw new Error('stopped_recovery_original_helper_process_ambiguous')
      const original = origins[0]!.process, executable = str(original.exe)
      const profileId = missionPermissionProfileId(request.mission_id, request.release_sha)
      const serviceUid = obj(scopeEvidence.before).principal_uid as number
      if (original.ppid !== Number(preUnit.MainPID) || original.uid !== serviceUid || original.permission_profile_id !== profileId
          || !path.isAbsolute(executable) || path.normalize(executable) !== executable
          || !executable.endsWith('/' + request.release_sha + '/' + RELEASE_CODEX_CLI_RELATIVE_PATH)) {
        throw new Error('stopped_recovery_original_native_runtime_unestablished')
      }
      readers = identifyStoppedAuxiliaryReaders(before, host, executions, { workspace_root: request.workspace_root,
        release_sha: request.release_sha, native_executable: executable, permission_profile_id: profileId, service_uid: serviceUid })
    }
  }
  if (request.failed_command_family || request.contained_helper_command) {
    const roots = new Set(executions.map(execution => execution.workspaceRoot))
    if (processes.some(process => !readers.has(process.pid as number) && (process.workspace_root != null || list(process.canonical_fds).length > 0)
        && !roots.has(String(process.workspace_root)))) throw new Error('stopped_recovery_unbound_native_process')
  }
  for (const execution of executions) {
    if (execution.nativeThreadId === null) continue
    const candidates = canonical.filter(item => str(item.fd.path).endsWith('-' + execution.nativeThreadId + '.jsonl'))
    if (request.unstarted_turn?.execution_id === execution.executionId) {
      const owners = processes.filter(process => process.workspace_root === execution.workspaceRoot)
      if (candidates.length || owners.length !== 1 || owners[0]!.pid !== request.unstarted_turn.native_pid
          || owners[0]!.ppid !== Number(preUnit.MainPID) || list(owners[0]!.canonical_fds).length) {
        throw new Error('stopped_recovery_unstarted_native_process_unestablished')
      }
      continue
    }
    if (request.closed_retired_preflights?.execution_ids.includes(execution.executionId)) {
      const threads = [execution.nativeThreadId, ...Object.keys(execution.nativeHelpers ?? {})]
      if (processes.some(process => process.workspace_root === execution.workspaceRoot)
          || canonical.some(item => threads.some(thread => str(item.fd.path).endsWith('-' + thread + '.jsonl')))) {
        throw new Error('stopped_recovery_terminal_process_present')
      }
      continue
    }
    if (isClosedRecoveryPeer(request, execution)) {
      if (request.failed_command_family || request.contained_helper_command) {
        const threads = new Set([execution.nativeThreadId, ...Object.keys(execution.nativeHelpers ?? {})])
        const owners = processes.filter(process => process.workspace_root === execution.workspaceRoot && !readers.has(process.pid as number))
        if (canonical.some(({fd}) => [...threads].some(thread => str(fd.path).endsWith('-' + thread + '.jsonl')))
            || owners.length > 1 || (owners.length && (execution.phase !== 'completed' || owners[0]!.ppid !== Number(preUnit.MainPID)
              || list(owners[0]!.canonical_fds).length !== 0))) throw new Error('stopped_recovery_terminal_process_present')
        if (owners.length) {
          // An idle app server may outlive closure of its last Session. It may
          // retain no original rollout FD and must have no unclosed family work.
          const native = obj(execution.lastNativeState), control = obj(native.control)
          if (native.executionId !== execution.executionId || native.threadId !== execution.nativeThreadId
              || native.lifecycle !== 'suspended' || native.freshness !== 'fresh' || native.activeTurnId !== null
              || obj(native.threadStatus).type !== 'idle' || obj(native.latestTurn).status !== 'completed'
              || control.custodyId !== execution.nativeCustodyId || control.held !== true
              || control.helpersCoverage !== 'current_family_incarnation' || native.pendingOwnerOperations !== 0
              || ['admittedTools','blockedTools','activeInference','waitingInference','activeOwnerOperations','familyAdmittedTools',
                'familyActiveInference','familyWaitingInference','familyActiveOwnerOperations'].some(key => control[key] !== 0)
              || [native.readErrors,native.uncertainInputs,control.admittedToolCalls,control.unresolvedCodeModeExecutions].some(value => list(value).length)
              || list(control.helperMembers).some(value => obj(value).closed !== true)) throw new Error('stopped_recovery_terminal_owner_unsettled')
        }
      } else if (candidates.length) throw new Error('stopped_recovery_terminal_process_present')
      continue
    }
    if (candidates.length !== 1) throw new Error('stopped_recovery_original_thread_process_ambiguous')
    const sources = [candidates[0]!]
    if (request.held_rebind?.execution_id === execution.executionId) {
      const snapshot = obj(obj(execution.lastNativeState).participant)
      for (const value of list(snapshot.internalHelpers)) {
        const thread = str(obj(value).threadId), helper = canonical.filter(item => str(item.fd.path).endsWith('-' + thread + '.jsonl'))
        if (helper.length !== 1 || helper[0]!.process !== candidates[0]!.process) throw new Error('stopped_recovery_original_helper_process_ambiguous')
        sources.push(helper[0]!)
      }
    }
    for (const { fd: source } of sources) {
      const stat = await fs.promises.lstat(str(source.path))
      if (!stat.isFile() || stat.isSymbolicLink() || stat.nlink !== 1) throw new Error('stopped_recovery_canonical_history_unavailable')
      // Fresh containment inventory supplies identity; old pathname-only inventory
      // cannot establish that the retained original survived process closure.
      if (!Number.isSafeInteger(source.device) || !Number.isSafeInteger(source.inode) || !Number.isSafeInteger(source.bytes)
          || stat.dev !== source.device || stat.ino !== source.inode || stat.size < (source.bytes as number)) throw new Error('stopped_recovery_canonical_identity_changed')
    }
  }
  return { before, after, closedAt: str(after.observed_at), scopeEvidence, physicalClosure }
}
function nativeSnapshot(execution: ParticipantExecutionRecord, row: JsonObject, request: StoppedParticipantRecoveryRequest) {
  const unbound = request.held_rebind?.execution_id === execution.executionId ? request.held_rebind : undefined
  const custodyReadback = (value: unknown): unknown => {
    if (value === null) return null
    const read = structuredClone(obj(value))
    if (read.participant) {
      const participant = obj(read.participant)
      delete participant.observedAt
      if (unbound && Array.isArray(participant.internalHelpers)) {
        for (const helper of participant.internalHelpers) delete obj(helper).observedAt
      }
    }
    if (read.calculations) delete obj(read.calculations).observed_at
    return read
  }
  const preclose = execution.nativeThreadId === null ? null : obj(obj(row.lastNativeState).participant)
  const sameRetainedReadback = same(custodyReadback(row.lastNativeState), custodyReadback(execution.lastNativeState))
  // parkExecution records suspending before asking the native owner to hold.
  // A repeated original pause can stop at that first write after native exit,
  // leaving its earlier held census intact. This phase alone does not undo the
  // preserved custody or establish a new census; all other closure checks apply.
  const interruptedRepeatPause = row.phase === 'suspended' && execution.phase === 'suspending' && sameRetainedReadback
  let laterUnavailable = false
  if (preclose !== null && execution.lastNativeState !== null && !sameRetainedReadback) {
    const retained = obj(execution.lastNativeState), current = obj(retained.participant ?? retained)
    // An exited original process cannot supply a new fresh census. The native
    // reader retains command/input custody while reporting failed reads; accept
    // only that diagnostic envelope, never new work or a substitute fresh state.
    const errors = list(current.readErrors).map(value => obj(value))
    laterUnavailable = ['cached', 'partial'].includes(String(current.freshness)) && errors.length > 0
      && errors.every(error => ['thread', 'goal', 'control', 'commands'].includes(String(error.source)) && typeof error.reason === 'string')
      && current.executionId === preclose.executionId && current.threadId === preclose.threadId && current.mode === preclose.mode
      && current.pendingOwnerOperations === 0 && same(current.commands, preclose.commands)
      && current.commandCoverage === preclose.commandCoverage && same(current.uncertainInputs, preclose.uncertainInputs)
      && (current.control === null || same(current.control, preclose.control))
      && (errors.some(error => error.source === 'goal') || current.goalStatus === preclose.goalStatus)
      && (errors.some(error => error.source === 'thread')
        || (same(current.activeTurnId, preclose.activeTurnId) && same(current.latestTurn, preclose.latestTurn)))
      && time(current.observedAt) >= time(preclose.observedAt)
      && (retained.participant === undefined || (retained.pause_operation_id === request.original_pause.operation_id
        && same(custodyReadback({ calculations: retained.calculations }), custodyReadback({ calculations: obj(row.lastNativeState).calculations }))
        && same(retained.nativeOutputs, obj(row.lastNativeState).nativeOutputs)))
  }
  if (row.executionId !== execution.executionId || row.participantId !== execution.participantId
      || row.nativeThreadId !== execution.nativeThreadId || row.nativeCustodyId !== execution.nativeCustodyId
      || (!laterUnavailable && !sameRetainedReadback)
      || !sameContinuation(execution, row)
      || !same(row.requestBindingMetadata, participantRequestBindingMetadata(execution.request))
      || ['launchId', 'dispatchId', 'responsibilityId', 'assignmentId', 'role', 'workspaceRoot', 'disposition', 'originalOperationId']
        .some(key => !same(row[key], (execution as unknown as JsonObject)[key]))
      || (row.phase !== execution.phase && !interruptedRepeatPause && !(laterUnavailable && execution.phase === 'unknown'))
      || !same(row.dispatchRequest, execution.dispatchRequest) || !same(row.formalGrant, execution.formalGrant)) throw new Error('stopped_recovery_participant_binding_changed')
  if (execution.nativeThreadId === null) {
    if (!['dispatch_prepared', 'dispatch_authorized'].includes(execution.phase) || execution.nativeCustodyId !== null) throw new Error('stopped_recovery_unmaterialized_identity_changed')
    return null
  }
  const last = obj(row.lastNativeState), native = obj(last.participant), control = obj(native.control)
  const calculations = obj(last.calculations)
  if (last.pause_operation_id !== request.original_pause.operation_id || native.freshness !== 'fresh'
      || native.executionId !== execution.executionId || native.threadId !== execution.nativeThreadId
      || control.executionId !== execution.executionId || control.custodyId !== (unbound?.resumed_custody_id ?? execution.nativeCustodyId)
      || control.held !== true || control.activeInference !== 0 || control.activeOwnerOperations !== 0 || control.admittedTools !== 0
      || native.pendingOwnerOperations !== 0 || list(native.readErrors).length !== 0
      || list(control.unresolvedCodeModeExecutions).length !== 0 || list(control.admittedToolCalls).length !== 0
      || (!unbound && (native.commandCoverage === 'recovered_partial' || calculations.status !== 'ready'))
      || list(calculations.unregistered_pending_commands).length !== 0
      || (hasContinuation(execution)
        ? !stoppedModeMatches(execution, native, [])
        : execution.request.mode === 'goal' && native.goalStatus !== 'paused' && native.goalStatus !== 'complete' && native.goalStatus !== 'blocked')) {
    throw new Error('stopped_recovery_native_custody_not_held_and_drained')
  }
  // Blocked Goal scheduling remains active; it is never a cold close basis.
  if (native.goalStatus === 'active' || native.goalStatus === 'blocked') throw new Error('stopped_recovery_goal_scheduling_active')
  const commands = list(native.commands).map(value => obj(value))
  for (const command of commands) {
    if (!(command.status === 'declined' && command.processId === null)
        && (!['completed', 'failed'].includes(String(command.status)) || command.descendantStatus !== 'settled')) throw new Error('stopped_recovery_command_not_settled')
  }
  if (!Number.isSafeInteger(control.commandSequence) || (control.commandSequence as number) < 0) throw new Error('stopped_recovery_final_command_cut_invalid')
  return { native, control, commands: commands as unknown as ManagedParticipantCommand[] }
}
async function negativeProof(request: StoppedParticipantRecoveryRequest, execution: ParticipantExecutionRecord, proof: Rejection,
  observations: JsonObject, method: string, errorText: string) {
  const events = list(observations.observations).map(value => obj(value))
  const source = events.filter(value => value.sequence === proof.requestSequence), response = events.filter(value => value.sequence === proof.responseSequence)
  if (source.length !== 1 || response.length !== 1) throw new Error('stopped_recovery_original_rpc_missing')
  const sent = source[0]!, failed = response[0]!, identity = obj(sent.identity), failedIdentity = obj(failed.identity)
  if (!same(identity, failedIdentity) || sent.source_method !== method || failed.source_method !== method
      || sent.phase !== 'received' || obj(sent.details).stage !== 'request_dispatch' || failed.phase !== 'rejected'
      || obj(failed.details).actual !== -32600 || identity.epoch_id !== execution.executionId || identity.thread_id !== execution.nativeThreadId
      || identity.mission_id !== request.mission_id || sent.incarnation !== failed.incarnation
      || obj(failed.caused_by).sequence !== sent.sequence || obj(failed.caused_by).incarnation !== sent.incarnation) throw new Error('stopped_recovery_original_rpc_binding_changed')
  const original = await evidence(proof.error), data = obj(original.data), handle = obj(data.handle)
  if (data.availability !== 'available' || data.kind !== 'content' || data.text !== errorText || handle.complete !== true
      || handle.start_byte !== 0 || handle.end_byte !== Buffer.byteLength(errorText) || handle.total_bytes !== Buffer.byteLength(errorText)
      || handle.sha256 !== hash(errorText) || handle.revision !== failed.sequence || handle.incarnation !== failed.incarnation
      || !list(failed.content).some(value => same(value, handle)) || obj(data.source).release_sha !== request.release_sha
      || obj(data.selection).mission_id !== request.mission_id) throw new Error('stopped_recovery_original_negative_response_changed')
  return { sent, failed, original }
}
async function terminalProof(ref: Evidence, execution: ParticipantExecutionRecord, head: ParticipantCodeModeCollection, before: JsonObject) {
  const value = await evidence(ref), selected = obj(value.selection), validation = obj(value.validation), terminal = obj(value.terminal)
  const output = obj(value.terminal_output), source = obj(value.source), records = list(value.records).map(item => obj(item))
  if (value.schema_version !== 'workstation_control.rh_native_terminal_evidence.v1' || value.status !== 'terminal_preserved'
      || selected.thread_id !== execution.nativeThreadId || selected.original_turn_id !== head.turnId
      || selected.original_call_id !== head.callId || selected.cell_id !== head.cellId
      || validation.session_meta_thread_match !== true || validation.canonical_order_verified !== true || validation.complete_extent !== true
      || !['completed', 'failed', 'terminated'].includes(String(terminal.outcome))
      || !['native_execute_response', 'native_wait_live_response'].includes(String(terminal.status_provenance))
      || output.scope !== 'canonical_model_visible_result' || typeof output.raw_json !== 'string'
      || output.bytes !== Buffer.byteLength(output.raw_json) || output.sha256 !== hash(output.raw_json)
      || records.length === 0) throw new Error('stopped_recovery_terminal_preservation_unestablished')
  const rawTerminal: unknown = JSON.parse(output.raw_json)
  // record_index is the decoder's index into its selected records, not the
  // canonical ordinal. raw_json is the output field, not the enclosing line.
  const terminalRecord = Number.isSafeInteger(terminal.record_index) ? records[terminal.record_index as number] : undefined
  if (typeof terminal.item_id !== 'string' || !terminalRecord
      || typeof terminalRecord.raw_line !== 'string'
      || !same(obj(obj(JSON.parse(terminalRecord.raw_line)).payload).output, rawTerminal)
      || (selected.expected_terminal_item_id !== null && selected.expected_terminal_item_id !== terminal.item_id)) throw new Error('stopped_recovery_terminal_record_join_invalid')
  const terminalPayload = obj(obj(JSON.parse(terminalRecord.raw_line as string)).payload)
  const terminalMetadata = obj(terminalPayload.internal_chat_message_metadata_passthrough)
  const promptOriginatingCallId = terminalMetadata.cell_id ?? null
  if (terminalPayload.id !== terminal.item_id || terminalPayload.call_id !== terminal.call_id
      || terminalMetadata.turn_id !== terminal.turn_id
      || (promptOriginatingCallId !== null && promptOriginatingCallId !== head.callId)
      || terminal.prompt_originating_call_id !== promptOriginatingCallId) throw new Error('stopped_recovery_terminal_record_join_invalid')
  // The native prompt decorator's optional cell_id identifies the originating
  // call, not the runtime cell. A direct canonical output may have no such
  // decoration. Runtime identity comes independently from the actual retained
  // managed census head and its exact original pending collection operation.
  const callHeads = Object.values(execution.nativeCodeModeCollections).filter(value => value.custodyId === head.custodyId
    && value.turnId === head.turnId && value.callId === head.callId)
  if (callHeads.length !== 1 || callHeads[0]!.cellId !== head.cellId || head.cellId === null) throw new Error('stopped_recovery_terminal_collection_identity_ambiguous')
  if (terminal.origin === 'original_execute') {
    if (terminal.status_provenance !== 'native_execute_response' || terminal.turn_id !== head.turnId || terminal.call_id !== head.callId
        || terminal.native_source !== 'original_execute' || terminal.identity_basis !== 'original_execute_call' || terminal.runtime_cell_id !== null
        || terminalPayload.type !== 'custom_tool_call_output' || terminalRecord.kind !== 'execute_output') throw new Error('stopped_recovery_terminal_origin_invalid')
  } else if (terminal.origin === 'wait_for_original_execute') {
    if (terminal.status_provenance !== 'native_wait_live_response' || !['completed', 'terminated'].includes(String(terminal.outcome))
        || terminal.native_source !== 'live_cell' || terminal.identity_basis !== 'native_yield_wait_chain' || terminal.runtime_cell_id !== head.cellId
        || terminalPayload.type !== 'function_call_output' || terminalRecord.kind !== 'wait_output') throw new Error('stopped_recovery_terminal_origin_invalid')
  } else throw new Error('stopped_recovery_terminal_origin_invalid')
  const sourcePath = str(source.path)
  if (!path.isAbsolute(sourcePath) || !sourcePath.endsWith('-' + execution.nativeThreadId + '.jsonl')
      || source.rollout_id !== execution.nativeThreadId || !Number.isSafeInteger(source.extent_bytes)
      || (source.extent_bytes as number) <= 0 || typeof source.mtime_ns !== 'string' || !/^\d+$/.test(source.mtime_ns)
      || !Number.isSafeInteger(source.device) || !Number.isSafeInteger(source.inode) || !Number.isSafeInteger(source.uid)) throw new Error('stopped_recovery_canonical_source_invalid')
  if (await fs.promises.realpath(sourcePath) !== sourcePath) throw new Error('stopped_recovery_canonical_source_invalid')
  const descriptors = list(before.processes).flatMap(value => list(obj(value).canonical_fds).map(fd => obj(fd)))
    .filter(fd => fd.path === sourcePath)
  if (descriptors.length !== 1 || descriptors[0]!.device !== source.device || descriptors[0]!.inode !== source.inode
      || (descriptors[0]!.bytes as number) > (source.extent_bytes as number)) throw new Error('stopped_recovery_terminal_custody_join_invalid')
  sha(source.sha256)
  let end = 0, ordinal = -1
  for (const record of records) {
    if (typeof record.raw_line !== 'string' || record.sha256 !== hash(record.raw_line)
        || !Number.isSafeInteger(record.byte_offset) || !Number.isSafeInteger(record.end_byte_offset)
        || !Number.isSafeInteger(record.ordinal) || (record.ordinal as number) <= ordinal
        || (record.byte_offset as number) < end || (record.end_byte_offset as number) <= (record.byte_offset as number)
        || (record.end_byte_offset as number) - (record.byte_offset as number) !== Buffer.byteLength(record.raw_line)
        || (record.end_byte_offset as number) > Number(source.extent_bytes)) throw new Error('stopped_recovery_canonical_record_invalid')
    end = record.end_byte_offset as number; ordinal = record.ordinal as number
  }
  const canonical = await fs.promises.open(sourcePath, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0))
  try {
    const current = await canonical.stat({ bigint: true })
    if (!current.isFile() || current.nlink !== 1n || current.dev !== BigInt(source.device as number)
        || current.ino !== BigInt(source.inode as number) || current.uid !== BigInt(source.uid as number)
        || current.size !== BigInt(source.extent_bytes as number) || current.mtimeNs !== BigInt(String(source.mtime_ns))) {
      throw new Error('stopped_recovery_terminal_source_changed')
    }
    // The qualified decoder has already scanned/hash-verified this bound extent.
    // Re-read only the selected original records; no repeated whole-history scan.
    for (const record of records) {
      const bytes = Buffer.alloc(Buffer.byteLength(record.raw_line as string))
      const read = await canonical.read(bytes, 0, bytes.length, record.byte_offset as number)
      if (read.bytesRead !== bytes.length || !bytes.equals(Buffer.from(record.raw_line as string))) throw new Error('stopped_recovery_terminal_source_changed')
    }
    const after = await canonical.stat({ bigint: true })
    if (after.dev !== current.dev || after.ino !== current.ino || after.size !== current.size || after.mtimeNs !== current.mtimeNs) throw new Error('stopped_recovery_terminal_source_changed')
  } finally { await canonical.close() }
  // The qualified native decoder distinguishes real terminal state from the
  // MissingCell formatter. Retain its exact original records, not a header-based
  // reconstruction or a claimed Host collection acknowledgement.
  return { value, rawTerminal, terminalResultSha256: sha(output.sha256) }
}
function protectedExecution(execution: ParticipantExecutionRecord): JsonObject {
  const copy = structuredClone(execution) as unknown as JsonObject
  delete copy.updatedAt; delete copy.pendingStoppedRecovery
  return copy
}

function familyRecovery(request: StoppedParticipantRecoveryRequest): boolean {
  return Boolean(request.unstarted_turn || request.closed_retired_preflights || request.failed_command_family || request.contained_helper_command || request.rebooted_parked || request.crashed_service || request.held_restart || request.interrupted_output || request.contained_startup_failure || request.contained_pending_outputs)
}

function isClosedRecoveryPeer(request: StoppedParticipantRecoveryRequest, execution: ParticipantExecutionRecord): boolean {
  const current = execution.nativeCustodyId
  return Boolean((request.held_rebind || (familyRecovery(request) && current && Object.hasOwn(execution.closedNativeCustodies, current)))
    && previouslyClosed(execution, Boolean(request.closed_retired_preflights || request.failed_command_family || request.contained_helper_command)))
}

async function loadContext(value: unknown) {
  const request = parseRequest(value), owned = owners(request), stopped = await owned.state.readStoppedRecoveryState()
  if (stopped.state.missionId !== request.mission_id || stopped.state.materialCustodyFailures.some(item => obj(item).source !== 'retained_legacy_host_custody')) {
    throw new Error('stopped_recovery_mission_or_material_custody_changed')
  }
  const anchor = stopped.state.executions[request.anchor_execution_id]
  if (!anchor) throw new Error('stopped_recovery_anchor_unknown')
  const originalPause = await pauseProof(request), requestDigest = participantDigest(request)
  return { request, owned, stopped, anchor, originalPause, requestDigest }
}

async function readOperationOrNull(operations: ParticipantOperationCustody, id: string, caller: ParticipantBinding) {
  try { return await operations.read(id, caller) }
  catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null; throw error }
}
type Context = Awaited<ReturnType<typeof loadContext>>
type Plan = { execution: ParticipantExecutionRecord; restoreCompleted?:boolean; closed: ParticipantClosedNativeCustody;
  helperClosures?: ParticipantClosedNativeCustody[];
  interruptions?: InterruptedCollection[];
  lostPresentation?: LostPresentation;
  inputs: StoppedParticipantRecoveryRequest['input_reconciliations'];
  collections: Array<StoppedParticipantRecoveryRequest['collection_reconciliations'][number] & { terminalResultSha256: string }>;
  originals: JsonObject[] }

/** A family can already be held by its own genuine quota pause when the operator shuts the service.
 * Authenticate the original reason against the stopped control state, and retain it for replay. */
export function containedFamilyPause(request: HeldPauseRequest & {contained_helper_command?:unknown; interrupted_output?:unknown; contained_startup_failure?:unknown}, row: JsonObject, active: unknown[], execution: ParticipantExecutionRecord) {
  const operator = request.original_pause.operation_id
  if (!request.contained_helper_command && !request.interrupted_output && !request.contained_startup_failure && !request.contained_pending_outputs) return { id: operator, quota: null }
  const last = obj(row.lastNativeState)
  if (last.state !== 'parked' && last.state !== 'retained_execution') return { id: operator, quota: null }
  const id = str(last.pause_operation_id), native = obj(last.participant)
  // An inert Goal may retain the previous account's usageLimited label
  // indefinitely. It supplies no quota evidence and removes no real hold.
  const dormant = hasContinuation(execution) && stoppedModeMatches(execution, native, [])
    && same(row.continuation ?? null, execution.continuation ?? null)
  const nativeLimit = native.goalStatus === 'usageLimited' && !dormant
  if (id === operator && !nativeLimit) return { id, quota: null }
  if (maintenanceSelected(request) && !nativeLimit) {
    const hold = active.map(value=>obj(value)).find(value=>value.operation_id === id && value.reason === 'maintenance')
    if (hold) {
      const original = obj(hold.original_request), input = obj(original.input)
      if (original.operation_id !== id || original.operation !== 'pause' || input.reason !== hold.reason || input.detail !== hold.detail
          || !same(original.binding,{mission_id:request.mission_id,release_sha:request.release_sha,workspace_root:request.workspace_root})) {
        throw new Error('stopped_recovery_original_family_pause_unestablished')
      }
      return {id, quota:null, maintenance:hold}
    }
  }
  const quotas = active.map(value => obj(value)).filter(pause => pause.reason === 'quota' && (id === operator || pause.operation_id === id))
  const quota = quotas.find(pause => {
    const original = obj(pause.original_request), input = obj(original.input), evidence = obj(input.evidence)
    return original.operation_id === pause.operation_id && original.operation === 'pause' && input.reason === 'quota'
      && same(original.binding, { mission_id: request.mission_id, release_sha: request.release_sha, workspace_root: request.workspace_root })
      && evidence.fresh === true && evidence.availability === 'unavailable'
      && str(pause.account_binding) === evidence.account_binding && str(pause.observation_id) === evidence.observation_id
      && pause.observed_at === evidence.observed_at
  })
  if (!quota) throw new Error('stopped_recovery_original_family_pause_unestablished')
  return { id, quota }
}

async function heldRebindProof(context: Context, execution: ParticipantExecutionRecord, row: JsonObject, observations: JsonObject,
  physical: Awaited<ReturnType<typeof containmentProof>>, activePauses: unknown[]) {
  const { request, owned } = context, bind = request.held_rebind!, last = obj(row.lastNativeState)
  const native = obj(last.participant), control = obj(native.control), previous = execution.closedNativeCustodies[bind.prior_custody_id]
  const empty = (value: unknown) => Array.isArray(value) && value.length === 0
  const error = () => new Error('stopped_recovery_held_rebind_lineage_unestablished')
  if (execution.role !== 'role1' || execution.assignmentId !== null || execution.request.mode !== 'goal' || hasContinuation(execution)
      || execution.responsibilityId !== role1ResponsibilityId(request.mission_id) || execution.nativeCustodyId !== bind.prior_custody_id
      || previous?.executionId !== execution.executionId || previous.nativeThreadId !== execution.nativeThreadId
      || previous.finalCommandSequence === null || previous.commands.filter(command => command.processId !== null).length !== previous.finalCommandSequence
      || Object.hasOwn(execution.closedNativeCustodies, bind.resumed_custody_id) || execution.pendingStoppedRecovery
      || execution.failure?.site !== 'recover_native_participant' || execution.failure.execution_id !== execution.executionId
      || execution.failure.outcome !== 'unresolved' || !same(row.failure, execution.failure) || row.phase !== 'suspending'
      || control.custodyId !== bind.resumed_custody_id || native.commandCoverage !== 'recovered_partial' || native.goalStatus !== 'paused'
      || Object.values(execution.nativeCodeModeCollections).some(head => !isCollectionSettled(head))) throw error()

  const events = list(observations.observations).map(value => obj(value))
  const event = (sequence: number) => {
    const matches = events.filter(value => value.sequence === sequence)
    if (matches.length !== 1) throw error()
    return matches[0]!
  }
  const sent = event(bind.resume_request_sequence), answer = event(bind.resume_response_sequence), identity = obj(sent.identity)
  if (sent.source_method !== 'thread/resume' || answer.source_method !== 'thread/resume' || sent.phase !== 'received'
      || answer.phase !== 'processed' || obj(sent.details).stage !== 'request_dispatch' || obj(answer.details).stage !== 'request_response'
      || !same(identity, answer.identity) || identity.epoch_id !== execution.executionId || identity.thread_id !== execution.nativeThreadId
      || identity.mission_id !== request.mission_id || sent.incarnation !== execution.observationIncarnations.at(-1)
      || answer.incarnation !== sent.incarnation || !same(answer.caused_by, { incarnation: sent.incarnation, sequence: sent.sequence })
      || time(previous.closedAt) > time(sent.received_at) || time(sent.received_at) > time(answer.received_at)
      || time(answer.received_at) > time(native.observedAt) || time(native.observedAt) > time(physical.before.observed_at)) throw error()
  // A control pause is installed once, before admission closes; replaying its
  // original operation only reads the outcome. Its continued presence from
  // the prior close excludes an intervening release of scientific admission.
  const predecessor = activePauses.map(value => obj(value)).find(pause => {
    if (!['operator', 'maintenance'].includes(String(pause.reason)) || pause.operation_id === request.original_pause.operation_id
        || !pause.original_request || time(pause.requested_at) > time(previous.closedAt)) return false
    const original = obj(pause.original_request), bound = obj(original.binding), input = obj(original.input)
    return original.operation === 'pause' && original.operation_id === pause.operation_id && input.reason === pause.reason
      && bound.mission_id === request.mission_id && bound.workspace_root === request.workspace_root
  })
  if (!predecessor) throw new Error('stopped_recovery_held_rebind_predecessor_hold_missing')

  const correctionId = hash(execution.executionId + '\0reconcile-generated-role1-goal')
  const receipt = await owned.operations.read(correctionId, binding(execution)), goal = obj(receipt.response)
  const original = str(obj(receipt.request).original), current = execution.request.objective
  if (receipt.state !== 'completed' || receipt.success !== true || original === current
      || !same(receipt.request, role1GoalCorrection(execution, original, current).request)
      || goal.thread_id !== execution.nativeThreadId || goal.status !== 'paused' || goal.objective !== current
      || !Number.isSafeInteger(goal.created_at) || !Number.isSafeInteger(goal.tokens_used) || !Number.isSafeInteger(goal.time_used_seconds)
      || !(goal.token_budget === null || Number.isSafeInteger(goal.token_budget))) throw error()

  const helpers = list(native.internalHelpers).map(value => obj(value)), members = list(control.helperMembers).map(value => obj(value))
  const retained = execution.nativeHelpers
  if (!retained || members.length !== helpers.length || new Set(members.map(member => member.threadId)).size !== members.length
      || control.helpersCoverage !== 'current_family_incarnation' || !Number.isSafeInteger(control.helperGeneration)) throw error()
  for (const previousHelper of Object.values(retained)) {
    const old = previousHelper.closedNativeCustodies[previousHelper.nativeCustodyId]
    if (!old || old.executionId !== execution.executionId || old.nativeThreadId !== previousHelper.nativeThreadId
        || old.finalCommandSequence === null || old.commands.filter(command => command.processId !== null).length !== old.finalCommandSequence
        || Object.values(previousHelper.nativeCodeModeCollections).some(head => !isCollectionSettled(head))) throw error()
  }
  for (const item of [native, ...helpers]) {
    const actual = obj(item.control)
    if (item.executionId !== execution.executionId || actual.executionId !== execution.executionId || actual.held !== true
        || item.freshness !== 'fresh' || item.lifecycle !== 'parking' || item.activeTurnId !== null || obj(item.threadStatus).type !== 'idle'
        || item.pendingOwnerOperations !== 0 || !empty(item.commands) || !empty(item.uncertainInputs) || !empty(item.readErrors)
        || !empty(actual.admittedToolCalls) || !empty(actual.unresolvedCodeModeExecutions)
        || ['commandSequence', 'admittedTools', 'blockedTools', 'activeInference', 'waitingInference', 'activeOwnerOperations',
          'familyAdmittedTools', 'familyActiveInference', 'familyWaitingInference', 'familyActiveOwnerOperations'].some(key => actual[key] !== 0)
        || !same(actual.helperMembers, control.helperMembers) || actual.helperGeneration !== control.helperGeneration
        || actual.helpersCoverage !== 'current_family_incarnation') throw error()
    if (item !== native) {
      const id = str(item.threadId), preceding = retained[id]
      const member = members.find(value => value.threadId === id)
      if (!preceding || !member || item.commandCoverage !== 'connection_lifetime' || item.goalStatus !== null
          || member.parentThreadId !== preceding.parentThreadId || member.parentThreadId !== item.internalHelperParentThreadId
          || member.custodyId !== actual.custodyId || member.closed !== false
          || Object.hasOwn(preceding.closedNativeCustodies, str(actual.custodyId))) throw error()
    }
  }
  if (new Set(helpers.map(helper => helper.threadId)).size !== helpers.length) throw error()
  // These two readbacks really are pending. Their producers derive exactly
  // these markers from partial command history; do not generalize the exception
  // to a registered calculation, unresolved collection or unobserved helper.
  const calculations = obj(last.calculations), outputs = obj(last.nativeOutputs)
  if (calculations.status !== 'pending' || calculations.command_coverage !== 'recovered_partial'
      || !empty(calculations.calculations) || !empty(calculations.unregistered_pending_commands) || !empty(calculations.unresolved_native_helpers)
      || outputs.status !== 'pending' || outputs.execution_id !== execution.executionId || !empty(outputs.receipts)
      || !same(outputs.pending, [{ reason: 'native_execution_read_not_current' }])) throw error()
  return { execution_id: execution.executionId, native_thread_id: execution.nativeThreadId, previous_custody_id: bind.prior_custody_id,
    externally_closed_uncommitted_custody_id: bind.resumed_custody_id, native_helper_members: members, native_resume: { sent, answer },
    closed_at: physical.closedAt, predecessor_pause_id: predecessor.operation_id, goal_correction_request_digest: receipt.requestDigest }
}
async function readCrashGuardLocations(releaseRoot: string) {
  const modules = new Map<string,string[]>()
  const files = [
    ['codex-thread-core/boundary','systems/workstation_control/packages/codex-thread-core/dist/boundary.js'],
    ['participant-host','systems/workstation_control/services/rh-mission-host/dist/participant-host.js'],
  ] as const
  for (const [module, relative] of files) {
    const filename = path.join(releaseRoot, relative)
    if (await fs.promises.realpath(filename) !== filename) throw new Error('stopped_recovery_crash_source_path_changed')
    const handle = await fs.promises.open(filename, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
    try {
      const st = await handle.stat()
      if (!st.isFile() || st.uid !== 0 || (st.mode & 0o022) !== 0 || st.size > 128 * 1024 * 1024) throw new Error('stopped_recovery_crash_source_unprotected')
      modules.set(module,(await handle.readFile('utf8')).split('\n'))
    } finally { await handle.close() }
  }
  return (failure: unknown) => {
    const stack = list(obj(failure).source_locations).map(v=>obj(v))
    const expected = [
      ['codex-thread-core/boundary', "throw new Error('complete historical custody requires the immediately preceding closed Session and its actual final cut')"],
      ['participant-host','restoreClosedManagedCustody(threadId, Object.values(execution.closedNativeCustodies)'],
      ['participant-host','await callbacks.onManagedParticipantIdentityMaterialized(identity)'],
    ]
    if (stack.length !== expected.length || !expected.every(([module, code], i) => {
      const loc = stack[i]!
      return loc.module === module && Number.isSafeInteger(loc.line) && Number(loc.line) > 0
        && modules.get(module!)?.[Number(loc.line)-1]?.includes(code!) === true
    })) throw new Error('stopped_recovery_crash_original_guard_changed')
  }
}

async function crashEffects(context: Context, baselines: ParticipantExecutionRecord[]) {
  const {request,owned,stopped} = context, crash = request.crashed_service!
  const scope = await evidence(crash.physical_scope), physical = verifyStoppedCrashScope(scope)
  await requireCurrentStoppedCrashScope(scope)
  if (physical.release_sha !== request.release_sha) throw new Error('stopped_recovery_crash_release_changed')
  const checks = await evidence(crash.calculation_custody)
  if (checks.schema_version !== 'workstation_control.rh_stopped_calculation_evidence.v1'
      || checks.mission_id !== request.mission_id || checks.release_sha !== request.release_sha) throw new Error('stopped_recovery_crash_calculation_source_changed')
  const calculationRows = list(checks.checks).map(v=>obj(v))
  const control = await readStoppedParticipantControl(path.join(request.runtime_dir,'participant-control'), {
    mission_id: request.mission_id, release_sha: request.release_sha, workspace_root: request.workspace_root }, request.original_pause.operation_id)
  const pauses = control.state.pauses
  if (control.operation.request.input.reason !== 'operator'
      || !pauses.some(v => v.operation_id === request.original_pause.operation_id && v.reason === 'operator')
      || stopped.state.materialCustodyFailures.length
      || (!crash.pending_directions && (await owned.directions.readStoppedPendingIds()).length)) {
    throw new Error('stopped_recovery_crash_direction_or_material_unsettled')
  }
  const activePauseIds = pauses.filter(p => p.reason === 'quota' || p.reason === 'maintenance' || p.operation_id === request.original_pause.operation_id).map(p => p.operation_id)
  const directionNoncommits = crash.pending_directions
    ? await checkCrashPendingDirections({
        missionId: request.mission_id, release: request.release_sha,
        pauseId: request.original_pause.operation_id, operationId: request.operation_id,
        receiptDigest: crash.pending_directions.sha256,
        maintenanceInvocation: str(physical.maintenance_invocation),
        physicalObservedAt: str(physical.observed_at),
        baselines, record: await evidence(crash.pending_directions), directions: owned.directions,
      })
    : []
  const observations = await readCrashMaintenanceObservations(request.runtime_dir, crash, request, physical)
  const checkStack = await readCrashGuardLocations(crash.source_release_root)
  const seen = new Set<string>(), plans: Plan[] = []
  for (const execution of baselines) {
    const row = observations.get(execution.executionId)
    if (!row) {
      if (execution.phase === 'suspended') {
        if (!previouslyClosed(execution, true)) {
          throw new Error('stopped_recovery_crash_unaccounted_execution')
        }
        continue
      }
      if (!['completed','retired','failed'].includes(execution.phase) || execution.pendingStoppedRecovery) {
        throw new Error('stopped_recovery_crash_unaccounted_execution')
      }
      continue
    }
    if (row.epoch_id !== execution.executionId || row.thread_id !== execution.nativeThreadId) throw new Error('stopped_recovery_crash_resume_binding_changed')
    checkStack(execution.failure)
    const selected = calculationRows.filter(c=>c.execution_id === execution.executionId)
    const family = lostSessionFamily(execution,physical,activePauseIds,selected,row,
      { missionId: request.mission_id, retained: stopped.state.executions[execution.executionId]! })
    seen.add(execution.executionId)
    plans.push({execution,closed:family.closed,helperClosures:family.helpers,inputs:[],collections:[],originals:[{
      kind:'lost_native_family_after_host_crash', closed:family.closed, helpers:family.helpers, proof:family.proof,
      scope, maintenance_resume:row, quota_ids:activePauseIds, calculation_checks:selected }]})
  }
  if (observations.size !== seen.size || !seen.has(request.anchor_execution_id) || calculationRows.some(c=>!seen.has(str(c.execution_id)))) {
    throw new Error('stopped_recovery_crash_inventory_changed')
  }
  const attempts = await owned.communications.readStoppedPreparationsFor(seen)
  // A maintenance history lookup can encounter a participant message for
  // which the lost process never persisted a reply. No absence inference,
  // replay or reassignment follows. Preserve the exact original obligation.
  const ambiguous = attempts.filter(item=>item.attempt.outcome.state==='uncertain' && !item.attempt.reconciliation)
  const remaining = new Set(ambiguous)
  for (const plan of plans) {
    const source = plan.originals[0]!
    const ids = list(obj(source.proof).uncertain_prior_presentations ?? [])
    if (!ids.length) continue
    const execution = plan.execution
    const matches = attempts.filter(a=>a.deliveryId === ids[0] && a.attempt.target.executionId === execution.executionId)
    const found = matches[0]
    if (matches.length !== 1 || !found || found.attempt.outcome.state !== 'uncertain'
        || found.attempt.reconciliation && found.attempt.reconciliation.state !== 'uncertain') {
      throw new Error('stopped_recovery_crash_uncertain_presentation')
    }
    const original = {...found.attempt}
    delete original.reconciliation
    const preserved = {messageId:found.messageId, attemptIndex:found.attemptIndex, executionId:execution.executionId,
      participantId:execution.participantId, nativeThreadId:execution.nativeThreadId!, deliveryId:found.deliveryId,
      expectedAttemptSha256:participantDigest(original)}
    await owned.communications.preserveLostPresentation(preserved, 'inspect')
    source.uncertain_presentation = preserved
    plan.lostPresentation = preserved
    remaining.delete(found)
  }
  if (remaining.size) throw new Error('stopped_recovery_crash_uncertain_presentation')
  return {plans,heldRebind:null,directionNoncommits}
}

/** Select the unique latest physically lost native custody by closedAt timestamp. */
export function latestLostSessionCustody(execution: ParticipantExecutionRecord): ParticipantClosedNativeCustody {
  const lost = Object.values(execution.closedNativeCustodies).filter(closed => closed.lostSession)
  if (lost.length === 0) throw new Error('stopped_recovery_held_restart_predecessor_ambiguous')
  let latest: ParticipantClosedNativeCustody | null = null
  let latestMs = -Infinity
  let tied = false
  for (const closed of lost) {
    const raw = closed.closedAt
    const parsed = typeof raw === 'string' && raw.trim() === raw && !raw.includes('\0') ? Date.parse(raw) : Number.NaN
    if (!Number.isFinite(parsed)) throw new Error('stopped_recovery_held_restart_predecessor_ambiguous')
    if (parsed > latestMs) {
      latest = closed
      latestMs = parsed
      tied = false
    } else if (parsed === latestMs) {
      tied = true
    }
  }
  if (!latest || tied) throw new Error('stopped_recovery_held_restart_predecessor_ambiguous')
  return latest
}

export function priorCalculationReports(baseline: JsonObject): JsonObject[] | null {
  const last = baseline.lastNativeState
  if (!last || typeof last !== 'object' || Array.isArray(last)) return null
  const calculations = (last as JsonObject).calculations
  if (!calculations || typeof calculations !== 'object' || Array.isArray(calculations)) return null
  const reports = (calculations as JsonObject).calculations
  if (!Array.isArray(reports)) return null
  return reports.map(v => obj(v))
}

function resolveLostSessionRecovery(baseline: ParticipantExecutionRecord, custodyId: string): ParticipantRecoveryReference | null {
  const members = [baseline, ...Object.values(baseline.nativeHelpers ?? {})]
  const matched = members
    .map(member => member.closedNativeCustodies[custodyId])
    .filter((closed): closed is ParticipantClosedNativeCustody => Boolean(closed?.lostSession))
  if (matched.length !== 1) return null
  const closed = matched[0]!
  if (closed.lostSession?.basis !== 'physical_process_exit' || closed.finalCommandSequence !== null
      || closed.executionId !== baseline.executionId || closed.custodyId !== custodyId) return null
  const effects = Object.values(baseline.closedNativeCustodies)
    .filter(root => root.lostSession?.evidenceSha256 === closed.lostSession!.evidenceSha256)
  if (effects.length !== 1) return null
  const provenance = baseline.closedNativeCustodyRecovery?.[effects[0]!.custodyId]
  if (provenance?.kind !== 'external_containment_reconciled') return null
  return provenance.recovery
}

async function verifyHeldRestartLostCalculationFact(
  snapshotBaseline: ParticipantExecutionRecord,
  fact: JsonObject,
  operations: ParticipantOperationCustody,
  results: ParticipantResultCustody,
  selectedRepoRoot: string | undefined,
  verifiedCache: Map<string, { missionId: string; checks: JsonObject[] }>,
): Promise<void> {
  if (fact.basis !== 'original_lost_session') {
    throw new Error('stopped_recovery_held_restart_calculation_material_changed')
  }
  const disposition = obj(fact.result), material = obj(obj(disposition.settlement).workload)
  const custodyId = typeof material.custodyId === 'string' && material.custodyId.length > 0 ? material.custodyId : null
  const prov = custodyId ? resolveLostSessionRecovery(snapshotBaseline, custodyId) : null
  if (!prov) throw new Error('stopped_recovery_held_restart_calculation_material_changed')
  const cacheKey = participantDigest(prov)
  let verified = verifiedCache.get(cacheKey)
  if (!verified) {
    verified = await readVerifiedCrashCalculationChecks(snapshotBaseline, prov, operations, results, selectedRepoRoot)
    verifiedCache.set(cacheKey, verified)
  }
  const originalLoss = verified.checks.find(r => r.calculation_id === fact.calculation_id)
  const validCompletedBeforeCrash = disposition.state === 'physically_closed' && disposition.target !== null && disposition.nativeOutcome !== null
    && disposition.disposition === 'completed'
    && obj(disposition.settlement).source === 'authenticated_stopped_service_recovery'
    && obj(disposition.settlement).descendantStatus === 'settled'
    && material.outcome === 'completed_by_verified_receipt_before_crash'
  const validState = (disposition.state === 'physically_closed' && disposition.target === null && disposition.nativeOutcome === null
      && ['completed_by_receipt', 'interrupted_with_partial_files', 'not_launched_before_crash'].includes(String(material.outcome)))
    || (disposition.state === 'failed_without_receipt' && disposition.target !== null && disposition.nativeOutcome !== null
      && material.outcome === 'failed_without_receipt_before_crash')
    || validCompletedBeforeCrash
  if (!originalLoss || !validState || material.operationId !== prov.operationId
      || obj(originalLoss.launch_scope).custodyId !== custodyId
      || material.registrationSha256 !== originalLoss.registration_sha256 || material.outcome !== originalLoss.outcome
      || material.recoveryEvidenceSha256 !== prov.evidence.payloadSha256) {
    throw new Error('stopped_recovery_held_restart_calculation_material_changed')
  }
}

/** The new Session's counter cannot settle registrations from a physically lost
 * predecessor. Authenticate that predecessor's own stop census and compare the
 * complete present registration inventory under the stopped lease. */
async function heldRestartWork(context: Context, execution: ParticipantExecutionRecord) {
  const {request,owned} = context
  const latest = latestLostSessionCustody(execution)
  const prior = execution.closedNativeCustodyRecovery?.[latest.custodyId]?.recovery
  if (!prior) throw new Error('stopped_recovery_held_restart_predecessor_missing')
  const sourceRoot = participantInstructionSourceRoot(execution.request,execution.role)
  const child = await owned.operations.read(prior.operationId,binding(execution)), priorRequest = obj(child.request)
  const previous = obj(priorRequest.baseline), reports = priorCalculationReports(previous)
  const directory = path.join(request.runtime_dir,'participant-calculations')
  const records = await ParticipantCalculations.listStoppedForExecution(directory,request.mission_id,execution.executionId)
  const checked = []
  if (reports !== null) {
    await readVerifiedCrashCalculationChecks(execution,prior,owned.operations,owned.results,sourceRoot)
    if (!same(reports.map(row=>str(row.calculation_id)).sort(), records.map(record=>record.plan.calculationId).sort())) {
      throw new Error('stopped_recovery_held_restart_calculation_inventory_changed')
    }
    for (const record of records) {
      const id = record.plan.calculationId, report = reports.find(row=>row.calculation_id === id)!
      if (record.registeredBy.participantId !== execution.participantId || record.workspaceRoot !== execution.workspaceRoot) {
        throw new Error('stopped_recovery_held_restart_calculation_binding_changed')
      }
      if (report.state === 'stopped') {
        if (!record.target || !record.retainedTerminal || !same(record.target,report.target)
            || !same(record.retainedTerminal.receipt,report.receipt) || !same(record.retainedTerminal.files,report.files)
            || record.retainedTerminal.receipt.calculationId !== id || record.retainedTerminal.receipt.runToken !== record.plan.runToken
            || obj(report.settlement).descendantStatus !== 'settled') throw new Error('stopped_recovery_held_restart_saved_calculation_changed')
        checked.push({calculation_id:id,registration_digest:participantDigest(record),prior_disposition:report.disposition,
          basis:'prior_settled_calculation'})
      } else if (report.state === 'historical_terminal' || report.state === 'physically_closed' || report.state === 'failed_without_receipt') {
        checked.push({calculation_id:id,registration_digest:participantDigest(record),prior_disposition:report.disposition,
          prior_state:report.state,basis:'prior_settled_calculation'})
      } else {
        const result = await ParticipantCalculations.inspectLostServiceCalculation({directory,missionId:request.mission_id,
          executionId:execution.executionId,participantId:execution.participantId,workspaceRoot:execution.workspaceRoot,calculationId:id,
          readLostCalculationProof:r=>readLostCalculationProof(execution,r,owned.operations,owned.results,sourceRoot)})
        const validPhysicallyClosed = result?.state === 'physically_closed' && result.target === null && result.nativeOutcome === null
        const validFailedBeforeCrash = result?.state === 'failed_without_receipt' && result.target !== null && result.nativeOutcome !== null
          && obj(result.settlement).source === 'authenticated_stopped_service_recovery'
          && obj(obj(result.settlement).workload).outcome === 'failed_without_receipt_before_crash'
        const validCompletedBeforeCrash = result?.state === 'physically_closed' && result.target !== null && result.nativeOutcome !== null
          && result.disposition === 'completed'
          && obj(result.settlement).source === 'authenticated_stopped_service_recovery'
          && obj(result.settlement).descendantStatus === 'settled'
          && obj(obj(result.settlement).workload).outcome === 'completed_by_verified_receipt_before_crash'
        if (!validPhysicallyClosed && !validFailedBeforeCrash && !validCompletedBeforeCrash) {
          throw new Error('stopped_recovery_held_restart_calculation_unestablished')
        }
        checked.push({calculation_id:id,registration_digest:participantDigest(record),basis:'original_lost_session',result})
      }
    }
    return {prior,prior_master_operation_id:str(priorRequest.master_operation_id),calculations:checked}
  }
  await validateRecoveryReferences(execution,owned.operations,owned.results,sourceRoot,[prior])
  for (const record of records) {
    const id = record.plan.calculationId
    if (record.registeredBy.executionId !== execution.executionId || record.registeredBy.participantId !== execution.participantId
        || record.workspaceRoot !== execution.workspaceRoot) {
      throw new Error('stopped_recovery_held_restart_calculation_binding_changed')
    }
    if (record.target && record.retainedTerminal && record.observation?.state === 'stopped'
        && record.observation.settlement?.descendantStatus === 'settled') {
      if (!same(record.target,record.observation.target)
          || !same(record.retainedTerminal.receipt,record.observation.receipt)
          || !same(record.retainedTerminal.files,record.observation.files)
          || record.retainedTerminal.receipt.calculationId !== id
          || record.retainedTerminal.receipt.runToken !== record.plan.runToken) {
        throw new Error('stopped_recovery_held_restart_saved_calculation_changed')
      }
      checked.push({calculation_id:id,registration_digest:participantDigest(record),prior_disposition:record.observation.disposition,
        prior_state:'stopped',basis:'prior_settled_calculation'})
    } else if (record.observation && ['historical_terminal', 'physically_closed', 'failed_without_receipt'].includes(record.observation.state)) {
      checked.push({calculation_id:id,registration_digest:participantDigest(record),prior_disposition:record.observation.disposition,
        prior_state:record.observation.state,basis:'prior_settled_calculation'})
    } else {
      const member = record.registeredBy.nativeThreadId === execution.nativeThreadId
        ? execution : execution.nativeHelpers?.[record.registeredBy.nativeThreadId]
      const closed = member?.closedNativeCustodies[record.launchScope.custodyId]
      if (closed?.lostSession) {
        const result = await ParticipantCalculations.inspectLostServiceCalculation({directory,missionId:request.mission_id,
          executionId:execution.executionId,participantId:execution.participantId,workspaceRoot:execution.workspaceRoot,calculationId:id,
          readLostCalculationProof:r=>readLostCalculationProof(execution,r,owned.operations,owned.results,sourceRoot)})
        const validPhysicallyClosed = result?.state === 'physically_closed' && result.target === null && result.nativeOutcome === null
        const validFailedBeforeCrash = result?.state === 'failed_without_receipt' && result.target !== null && result.nativeOutcome !== null
          && obj(result.settlement).source === 'authenticated_stopped_service_recovery'
          && obj(obj(result.settlement).workload).outcome === 'failed_without_receipt_before_crash'
        const validCompletedBeforeCrash = result?.state === 'physically_closed' && result.target !== null && result.nativeOutcome !== null
          && result.disposition === 'completed'
          && obj(result.settlement).source === 'authenticated_stopped_service_recovery'
          && obj(result.settlement).descendantStatus === 'settled'
          && obj(obj(result.settlement).workload).outcome === 'completed_by_verified_receipt_before_crash'
        if (!validPhysicallyClosed && !validFailedBeforeCrash && !validCompletedBeforeCrash) {
          throw new Error('stopped_recovery_held_restart_calculation_unestablished')
        }
        checked.push({calculation_id:id,registration_digest:participantDigest(record),basis:'original_lost_session',result})
      } else {
        const retired = record.observation?.state === 'pending'
          ? await readVerifiedMaterialRetirement(execution,record,owned.operations,owned.results,sourceRoot) : null
        if (retired?.state === 'historical_terminal') {
          checked.push({calculation_id:id,registration_digest:participantDigest(record),prior_disposition:retired.disposition,
            prior_state:'historical_terminal',basis:'verified_material_retirement'})
        } else if (closed && !closed.lostSession && record.observation
            && await isFailedCalculationWithoutReceipt(record,record.observation,closed)) {
          checked.push({calculation_id:id,registration_digest:participantDigest(record),custody_id:closed.custodyId,
            prior_disposition:'unresolved',prior_state:'failed_without_receipt',basis:'prior_closed_failed_without_receipt'})
        } else {
          throw new Error('stopped_recovery_held_restart_calculation_unestablished')
        }
      }
    }
  }
  return {prior,prior_master_operation_id:str(priorRequest.master_operation_id),
    calculation_inventory_mode:'direct_stopped_records',calculations:checked}
}

async function heldRestartEffects(context: Context, baselines: ParticipantExecutionRecord[]) {
  const {request,owned,stopped} = context, held = request.held_restart!
  const [status,before,after,scope] = await Promise.all([evidence(held.status),evidence(held.processes_before),
    evidence(held.processes_after),evidence(held.service_scope)])
  const observed = obj(status.result), host = obj(observed.host), participants = obj(host.participants)
  const expected = {mission_id:request.mission_id,release_sha:request.release_sha,workspace_root:request.workspace_root}
  const control = await readStoppedParticipantControl(path.join(request.runtime_dir,'participant-control'),expected,request.original_pause.operation_id)
  const reported = list(participants.executions).map(v=>obj(v)), heldPauses = list(obj(observed.state).pauses)
  if (!same(observed.binding,expected) || participants.restriction_active !== true || obj(host.recovery).status !== 'ready'
      || !same(reported.map(row=>str(row.executionId)).sort(),baselines.map(e=>e.executionId).sort())
      || !heldPauses.some(value=>obj(value).reason === 'operator') || !heldPauses.every(value=>control.state.pauses.some(p=>same(p,value)))
      || control.operation.request.input.reason !== 'operator' || stopped.state.materialCustodyFailures.length
      || list(participants.pending_direction_operations).length || (await owned.directions.readStoppedPendingIds()).length) {
    throw new Error('stopped_recovery_held_restart_host_custody_changed')
  }
  const physical = verifyStoppedCommandScope(before,after,scope)
  await requireCurrentStoppedCommandScope(scope)
  const openFiles = list(before.processes).flatMap(value=>list(obj(value).canonical_fds).map(file=>str(obj(file).path)))
  const plans: Plan[] = [], currentFamilies = new Map<string,string[]>(), predecessors = new Set<string>()
  for (const execution of baselines) {
    if (!execution.nativeThreadId || !openFiles.some(file=>file.endsWith('-' + execution.nativeThreadId + '.jsonl'))) {
      if (!previouslyClosed(execution,true)) throw new Error('stopped_recovery_held_restart_execution_unaccounted')
      continue
    }
    const family = heldRestartFamily(execution,before,after,physical)
    const work = await heldRestartWork(context,execution)
    predecessors.add(work.prior_master_operation_id)
    currentFamilies.set(execution.executionId,list(family.proof.open_native_threads).map(v=>str(v)))
    plans.push({execution,closed:family.closed,helperClosures:family.helpers,inputs:[],collections:[],originals:[{
      kind:'held_restart_after_lost_session',closed:family.closed,helpers:family.helpers,proof:family.proof,work,before,after,scope}]})
  }
  if (!currentFamilies.has(request.anchor_execution_id) || predecessors.size !== 1) throw new Error('stopped_recovery_held_restart_predecessor_changed')
  const inventory = verifyHeldRestartScope(before,after,scope,host,baselines,currentFamilies,request)
  await verifyHeldRestartFiles(inventory)
  const presented = await owned.communications.readStoppedPreparationsFor(new Set(currentFamilies.keys()))
  if (presented.some(row=>row.attempt.outcome.state === 'uncertain' && !row.attempt.reconciliation)) {
    throw new Error('stopped_recovery_held_restart_presentation_uncertain')
  }
  return {plans,heldRebind:null,directionNoncommits:[]}
}

type InterruptedArchive = { guard: JsonObject; rollout: string; drafts: Record<string,string> }

async function interruptedArchive(request: InterruptedOutput): Promise<InterruptedArchive> {
  const [guard,rollout,drafts] = await Promise.all([evidence(request.guard),evidenceBytes(request.rollout),
    Promise.all(request.drafts.map(async ref=>[ref.call_id,(await evidenceBytes(ref)).toString('base64')]))])
  return {guard,rollout:rollout.toString('base64'),drafts:Object.fromEntries(drafts)}
}

async function interruptedMaterial(request: StoppedParticipantRecoveryRequest, output: ParticipantNativeOutputCustody,
  execution: ParticipantExecutionRecord, before: JsonObject, after: JsonObject, archive: InterruptedArchive) {
  const {guard} = archive, calls = list(guard.calls).map(v=>obj(v)), core = obj(guard.core), selected = request.interrupted_output!
  const release = list(before.processes).map(v=>obj(v)).find(proc=>proc.bridge_binding !== undefined)
  if (guard.workspace_root !== request.workspace_root || guard.release_sha !== request.release_sha
      || time(guard.observed_at) < time(after.observed_at) || obj(release?.bridge_binding).project_id !== core.project_id
      || calls.length !== selected.drafts.length || !same(calls.map(c=>c.call_id).sort(),selected.drafts.map(d=>d.call_id).sort())) {
    throw new Error('stopped_recovery_interrupted_core_binding_changed')
  }
  const rollout = Buffer.from(archive.rollout,'base64'), thread = str(calls[0]!.native_thread_id)
  const helper = execution.nativeHelpers?.[thread]
  if (!helper || request.anchor_execution_id !== execution.executionId) throw new Error('stopped_recovery_interrupted_helper_missing')
  const cells = [], facts = [], interruptions: InterruptedCollection[] = []
  for (const call of calls) {
    const id = str(call.call_id), turn = str(call.turn_id), cell = str(call.cell_id), source = obj(call.source), draft = obj(call.draft)
    const stored = selected.drafts.find(d=>d.call_id === id)!, bytes = Buffer.from(str(archive.drafts[id]),'base64')
    const holder = list(before.processes).map(v=>obj(v)).filter(proc=>proc.workspace_root === execution.workspaceRoot)
      .flatMap(proc=>list(proc.canonical_fds).map(v=>obj(v))).filter(file=>file.path === source.path)
    if (call.mission_id !== request.mission_id || call.participant_id !== execution.participantId || call.execution_id !== execution.executionId
        || call.workspace_root !== execution.workspaceRoot || call.native_thread_id !== thread || call.parent_native_thread_id !== execution.nativeThreadId
        || helper.parentThreadId !== execution.nativeThreadId || source.sha256 !== selected.rollout.sha256 || draft.sha256 !== stored.sha256
        || hash(rollout) !== source.sha256 || hash(bytes) !== draft.sha256
        || holder.length !== 1 || holder[0]!.device !== source.device || holder[0]!.inode !== source.inode
        || Number(holder[0]!.bytes) > rollout.length) throw new Error('stopped_recovery_interrupted_material_changed')
    const original = verifyInterruptedOutputOriginal(call,{rollout,draft:bytes},guard)
    const keys = Object.entries(helper.nativeCodeModeCollections).filter(([,h])=>
      h.turnId === turn && h.callId === id && h.cellId === cell && h.custodyId === helper.nativeCustodyId && !isCollectionSettled(h))
    if (keys.length !== 1) throw new Error('stopped_recovery_interrupted_head_missing')
    const [key,head] = keys[0]!, polls = await output.readInterruptedYields(execution,thread,key)
    cells.push({turnId:turn,callId:id,cellId:cell})
    facts.push({call_id:id,collection_key:key,original,polls})
    interruptions.push({nativeThreadId:thread,collectionKey:key,expectedHead:head,originalYieldsSha256:participantDigest(polls)})
  }
  return {allowed:{nativeThreadId:thread,custodyId:helper.nativeCustodyId,cells},facts,interruptions}
}

async function pendingOutputMaterial(request: Pick<HeldPauseRequest, 'contained_pending_outputs'>, output: ParticipantNativeOutputCustody,
  execution: ParticipantExecutionRecord, before: JsonObject, retained?: unknown) {
  const cells = (request.contained_pending_outputs?.cells ?? []).filter(cell=>cell.execution_id === execution.executionId)
  const saved = retained === undefined ? undefined : list(retained)
  if (saved && saved.length !== cells.length) throw new Error('stopped_recovery_pending_output_archive_changed')
  const allowed: StoppedOutputHelper[] = [], facts = [], interruptions: InterruptedCollection[] = [], tails = []
  for (const [index,cell] of cells.entries()) {
    const thread = cell.native_thread_id, member = thread === execution.nativeThreadId ? execution : execution.nativeHelpers?.[thread]
    const matches = Object.entries(member?.nativeCodeModeCollections ?? {}).filter(([,h])=>h.turnId === cell.turn_id
      && h.callId === cell.call_id && h.cellId === cell.cell_id && h.custodyId === cell.custody_id && !isCollectionSettled(h))
    if (matches.length !== 1) throw new Error('stopped_recovery_pending_output_head_missing')
    const [key,head] = matches[0]!
    const disposition = cell.runtime_failure ? { runtimeFailure: cell.runtime_failure }
      : cell.interrupted_missing_cell ? { interruptedMissingCell: true as const } : {}
    const polls = await output.readInterruptedYields(execution,thread,key,disposition)
    const tail = saved ? str(saved[index]) : await readPendingOutputTail(cell,execution,before)
    const original = verifyPendingOutputTail(cell,execution,before,tail,cells)
    tails.push(tail)
    facts.push({call_id:cell.call_id,collection_key:key,original,polls})
    let group = allowed.find(v=>v.nativeThreadId === thread)
    if (!group) { group={nativeThreadId:thread,custodyId:cell.custody_id,cells:[]}; allowed.push(group) }
    group.cells.push({turnId:cell.turn_id,callId:cell.call_id,cellId:cell.cell_id,...disposition})
    interruptions.push({nativeThreadId:thread,collectionKey:key,expectedHead:head,originalYieldsSha256:participantDigest(polls),...disposition})
  }
  return {allowed,facts,interruptions,tails}
}

function selectedUnavailable(request: HeldPauseRequest, executionId: string) {
  return request.contained_pending_outputs?.unavailable_calculations?.filter(c=>c.execution_id === executionId) ?? []
}

type HeldPauseRequest = ParticipantControlBinding & {
  original_pause: {operation_id: string}
  contained_pending_outputs?: {cells?: PendingOutputCell[]; unsubmitted_turns?:InitialTurnSelector[]; unavailable_calculations?: UnavailableCalculation[]; failed_calculations?: CalculationSelector[]; startup_refusals?: FailedCommandFamily[]; contained_helper_commands?: ContainedHelperCommand[]}
}
function maintenanceSelected(request: HeldPauseRequest) {
  const selected=request.contained_pending_outputs
  return !!(selected?.unsubmitted_turns?.length || selected?.unavailable_calculations?.length || selected?.failed_calculations?.length || selected?.startup_refusals?.length || selected?.contained_helper_commands?.length || selected?.cells?.length)
}
function failedCalculations(request:HeldPauseRequest,executionId:string) {
  return request.contained_pending_outputs?.failed_calculations?.filter(c=>c.execution_id===executionId) ?? []
}
function startupRefusals(request:HeldPauseRequest,executionId:string) {
  return request.contained_pending_outputs?.startup_refusals?.filter(c=>c.execution_id===executionId) ?? []
}
function containedHelperCommandFor(request:HeldPauseRequest,executionId:string): ContainedHelperCommand | undefined {
  const matches = request.contained_pending_outputs?.contained_helper_commands?.filter(c=>c.execution_id===executionId) ?? []
  if (matches.length > 1) throw new Error('stopped_recovery_contained_helper_inventory_invalid')
  return matches[0]
}
async function initialTurnAtCut(request:HeldPauseRequest, execution:ParticipantExecutionRecord, before:JsonObject, cut:InitialTurnCut, retained?:JsonObject) {
  const matches=request.contained_pending_outputs?.unsubmitted_turns?.filter(s=>s.execution_id===execution.executionId) ?? []
  if (!matches.length) {
    if (retained) throw new Error('stopped_recovery_unselected_initial_turn')
    return undefined
  }
  const selected=matches[0]!
  if (matches.length!==1 || selected.native_thread_id!==execution.nativeThreadId || selected.custody_id!==execution.nativeCustodyId) {
    throw new Error('stopped_recovery_unsubmitted_turn_binding_changed')
  }
  if (!selected.witness) {
    const native=checkInitialTurnCut(execution,before,cut)
    if (retained || typeof native.unsubmittedInitialTurnSha256!=='string' || !/^[a-f0-9]{64}$/.test(native.unsubmittedInitialTurnSha256)) {
      throw new Error('stopped_recovery_initial_turn_native_marker_missing')
    }
    // The family verifier compares the independently held status and original request to this exact native marker.
    return {digest:native.unsubmittedInitialTurnSha256,original:undefined}
  }
  let bytes:Buffer
  if (retained) {
    const encoded=str(retained.witness_bytes)
    bytes=Buffer.from(encoded,'base64')
    if (bytes.toString('base64')!==encoded || hash(bytes)!==selected.witness.sha256) throw new Error('stopped_recovery_initial_turn_original_changed')
  } else bytes=await evidenceBytes(selected.witness)
  const witness=obj(JSON.parse(bytes.toString('utf8')))
  if (retained) {
    const verified=replayInitialTurnWitness(execution,before,request,witness,obj(retained.proof),cut)
    return {digest:verified.unsubmittedInitialTurnSha256,original:retained}
  }
  const verified=await verifyInitialTurnWitness(execution,before,request,witness,evidenceBytes,cut)
  return {digest:verified.unsubmittedInitialTurnSha256,original:{witness_bytes:bytes.toString('base64'),proof:verified.proof}}
}

function pendingRegistrationIds(request:HeldPauseRequest,executionId:string) {
  return [...selectedUnavailable(request,executionId),...failedCalculations(request,executionId)].map(c=>c.calculation_id)

}

/** Identify the two original holds before the family verifier compares every other custody fact. */
export function repeatedHeldPause(request: HeldPauseRequest, row: JsonObject, execution: ParticipantExecutionRecord,
  active: unknown[], held: unknown[], before: JsonObject) {
  const observed = obj(row.lastNativeState).pause_operation_id, retained = obj(execution.lastNativeState).pause_operation_id
  if (!request.contained_pending_outputs || observed !== request.original_pause.operation_id
      || typeof retained !== 'string' || retained === observed) return undefined
  const originals = [observed,retained].map(id=>{
    const matching = active.map(p=>obj(p)).filter(p=>p.operation_id === id)
    if (matching.length !== 1) throw new Error('stopped_recovery_repeated_pause_not_held')
    const pause = matching[0]!, original = obj(pause.original_request), input = obj(original.input)
    if (original.operation_id !== id || original.operation !== 'pause' || pause.reason !== input.reason || pause.detail !== input.detail
        || !same(original.binding,{mission_id:request.mission_id,release_sha:request.release_sha,workspace_root:request.workspace_root})) {
      throw new Error('stopped_recovery_repeated_pause_original_changed')
    }
    return pause
  })
  const first = originals[0]!, second = originals[1]!
  const shutdownDetail = 'Native operator requested this Host to stop.'
  if (maintenanceSelected(request) && same(originals.map(p=>p.reason).sort(),['maintenance','operator'])
      && originals.find(p=>p.reason === 'operator')?.detail === shutdownDetail) {
    return {alternatePauseId:retained, originals}
  }
  if (first.reason !== 'operator' || second.reason !== 'operator' || first.detail === shutdownDetail || second.detail !== shutdownDetail
      || !originals.every(p=>same(obj(p.original_request).input,{reason:'operator',detail:p.detail}))
      || !originals.every(p=>held.some(h=>obj(h).operation_id === p.operation_id && same(h,p)))
      || obj(before.unit).ActiveState !== 'deactivating') throw new Error('stopped_recovery_repeated_pause_reason_changed')
  const firstTime = time(first.requested_at), shutdownTime = time(second.requested_at), censusTime = time(before.observed_at)
  const serviceStops = held.map(h=>obj(h)).filter(p=>p.reason === 'operator' && p.detail === shutdownDetail
    && time(p.requested_at) >= firstTime && time(p.requested_at) <= censusTime)
  if (firstTime >= shutdownTime || shutdownTime > censusTime || serviceStops.length !== 1
      || firstTime > time(obj(obj(row.lastNativeState).participant).observedAt)
      || shutdownTime > time(obj(obj(execution.lastNativeState).participant).observedAt)) {
    throw new Error('stopped_recovery_repeated_pause_order_changed')
  }
  return {shutdownId:retained, originals}
}

function verifyUnavailableCalculation(request: HeldPauseRequest, execution: ParticipantExecutionRecord,
  closures: readonly (HeldCommandInventory & {closedAt?:string})[], record: CalculationRecord, report: JsonObject,
  selected: UnavailableCalculation, retirement: unknown, observedPause: string) {
  const outcome = report as unknown as CalculationDisposition
  const member = record.registeredBy.nativeThreadId === execution.nativeThreadId ? execution : execution.nativeHelpers?.[record.registeredBy.nativeThreadId]
  const closedByScope = new Map<string,HeldCommandInventory & {closedAt?:string}>(Object.entries(member?.closedNativeCustodies ?? {}))
  for (const closed of closures) if (closed.nativeThreadId === record.registeredBy.nativeThreadId) closedByScope.set(closed.custodyId,closed)
  const actual = closedByScope.get(record.launchScope.custodyId), target = record.target
  const commands = actual?.commands.filter(c=>target && c.turnId === target.turnId && c.itemId === target.itemId)
  if (!member || selected.execution_id !== execution.executionId || record.schemaVersion !== 'workstation_control.rh_calculation_custody.v1'
      || record.missionId !== request.mission_id || record.workspaceRoot !== execution.workspaceRoot
      || record.registeredBy.executionId !== execution.executionId || record.registeredBy.participantId !== execution.participantId
      || !target || !same(target,outcome.target) || record.plan.calculationId !== selected.calculation_id
      || report.calculation_id !== selected.calculation_id || outcome.state !== 'pending' || outcome.disposition !== 'unresolved'
      || actual?.executionId !== execution.executionId || actual.nativeThreadId !== record.registeredBy.nativeThreadId
      || commands?.length !== 1 || commands[0]!.processId !== target.processId || commands[0]!.descendantStatus !== 'settled'
      || !['completed','failed'].includes(commands[0]!.status) || commands[0]!.exitCode !== outcome.nativeOutcome?.result?.exitCode
      || !record.observation || !same(withoutTerminalPollId({...record.observation,calculation_id:selected.calculation_id}),withoutTerminalPollId(report))) {
    throw new Error('stopped_recovery_unavailable_calculation_original_changed')
  }
  // A later terminal read can bind to a different pause than the original operator hold.
  const heldIds = new Set([request.original_pause.operation_id,observedPause,str(obj(execution.lastNativeState).pause_operation_id)])
  if (selected.retirement) {
    const raw = Buffer.from(str(retirement),'base64'), text = raw.toString('utf8')
    if (raw.toString('base64') !== retirement || !Buffer.from(text).equals(raw) || hash(raw) !== selected.retirement.sha256) {
      throw new Error('stopped_recovery_calculation_retirement_changed')
    }
    const material = obj(JSON.parse(text))
    for (const pauseId of heldIds) verifyPriorRetiredCalculation(record,outcome,pauseId,material,[...closedByScope.values()].filter((c):c is ParticipantClosedNativeCustody=>typeof c.closedAt==='string'))
  } else if (retirement !== undefined || [...heldIds].some(id=>!isPriorTerminalMaterialUnavailable(record,outcome,id))) {
    throw new Error('stopped_recovery_unavailable_calculation_prior_terminal_unestablished')
  }
}

function checkCompletedFamilyRegistration(missionId: string, execution: ParticipantExecutionRecord,
  closures: readonly HeldCommandInventory[], record: CalculationRecord) {
  const originals = closures.filter(closed => closed.executionId === execution.executionId
    && closed.nativeThreadId === record.registeredBy.nativeThreadId && closed.custodyId === record.launchScope.custodyId)
  if (record.schemaVersion !== 'workstation_control.rh_calculation_custody.v1' || record.missionId !== missionId
      || record.registeredBy.executionId !== execution.executionId || record.registeredBy.participantId !== execution.participantId
      || record.workspaceRoot !== execution.workspaceRoot || originals.length !== 1) {
    throw new Error('stopped_recovery_completed_calculation_binding_changed')
  }
  if (record.observation?.state === 'not_launched') {
    verifyUnlaunchedCalculation(record,{calculation_id:record.plan.calculationId,...record.observation},missionId,execution,originals)
    return 'not_launched'
  }
  verifyRetainedCompletedCalculation(record,originals[0]!)
  return 'completed'
}

export async function inspectCompletedFamilyRegistrations(directory: string, missionId: string, execution: ParticipantExecutionRecord,
  closures: readonly HeldCommandInventory[], records: CalculationRecord[]) {
  const checks = []
  for (const record of records) {
    const outcome = checkCompletedFamilyRegistration(missionId,execution,closures,record)
    const source = {calculation_id:record.plan.calculationId,registration_sha256:participantDigest(record)}
    if (outcome === 'not_launched') checks.push({...source,unlaunched_registration:record})
    else {
      await ParticipantCalculations.inspectRetainedCompletedMaterials(record,directory)
      checks.push({...source,completed_registration:record})
    }
  }
  return checks
}

export function replayCompletedFamilyRegistrations(missionId: string, execution: ParticipantExecutionRecord,
  closures: readonly HeldCommandInventory[], checks: JsonObject[]) {
  const ids = new Set<string>()
  for (const check of checks) {
    const unlaunched = check.unlaunched_registration !== undefined
    if (unlaunched === (check.completed_registration !== undefined)) throw new Error('stopped_recovery_completed_calculation_original_changed')
    const record = obj(unlaunched ? check.unlaunched_registration : check.completed_registration) as unknown as CalculationRecord
    if (check.calculation_id !== record.plan.calculationId || check.registration_sha256 !== participantDigest(record)
        || ids.has(record.plan.calculationId)) throw new Error('stopped_recovery_completed_calculation_original_changed')
    ids.add(record.plan.calculationId)
    const outcome = checkCompletedFamilyRegistration(missionId,execution,closures,record)
    if (unlaunched !== (outcome === 'not_launched')) throw new Error('stopped_recovery_completed_calculation_original_changed')
  }
}

type CalculationContext = {request:HeldPauseRequest & {runtime_dir:string; contained_startup_failure?:unknown};
  owned:Pick<Context['owned'],'operations'|'results'>}
async function heldServiceCalculations(context: CalculationContext, execution: ParticipantExecutionRecord, row: JsonObject,
  closures: readonly (HeldCommandInventory & {closedAt?:string})[], observedPause: string, startup?: FailedCommandFamily, verifiedPrior=false) {
  const directory = path.join(context.request.runtime_dir,'participant-calculations')
  const records = await ParticipantCalculations.listStoppedForExecution(directory,context.request.mission_id,execution.executionId)
  const status = obj(execution.lastNativeState), calculationStatus = status.calculations === undefined ? null : obj(status.calculations)
  const reports = calculationStatus ? list(calculationStatus.calculations).map(v=>obj(v)) : []
  const refused = startupRefusals(context.request,execution.executionId)
  const contained = containedHelperCommandFor(context.request,execution.executionId)
  const unknown = [
    ...pendingRefusalCommands(startup ? [startup] : refused),
    ...(contained ? [pendingContainedHelperCommand(contained)] : []),
  ]
  const selected = selectedUnavailable(context.request,execution.executionId), failed=failedCalculations(context.request,execution.executionId)
  const pendingIds=pendingRegistrationIds(context.request,execution.executionId)
  // A completed Goal stores a bare native snapshot. Each registration still has its own outcome.
  if (context.request.contained_pending_outputs && retainedCompletedFamily(execution,row,verifiedPrior) && !calculationStatus && !pendingIds.length && !unknown.length) {
    return inspectCompletedFamilyRegistrations(directory,context.request.mission_id,execution,closures,records)
  }
  if (!same(pendingIds.sort(),reports.filter(r=>r.state === 'pending').map(r=>r.calculation_id).sort())
      || (calculationStatus && (calculationStatus.status !== (unknown.length || pendingIds.length ? 'pending' : 'ready')
      || !same(list(calculationStatus.unregistered_pending_commands).map(participantDigest).sort(),unknown.map(participantDigest).sort())
      || !same(calculationStatus.unresolved_native_helpers,[])))
      || !same(reports.map(r=>r.calculation_id).sort(),records.map(r=>r.plan.calculationId).sort())) {
    throw new Error('stopped_recovery_interrupted_calculation_inventory_changed')
  }
  const checks = []
  for (const record of records) {
    const id = record.plan.calculationId, report = reports.find(r=>r.calculation_id === id)!
    if (record.registeredBy.participantId !== execution.participantId || record.workspaceRoot !== execution.workspaceRoot) {
      throw new Error('stopped_recovery_interrupted_calculation_binding_changed')
    }
    const unlaunched = (context.request.contained_startup_failure || context.request.contained_pending_outputs) && report.state === 'not_launched'
    const unavailable = selected.find(c=>c.calculation_id === id)
    const retirement = unavailable?.retirement ? (await evidenceBytes(unavailable.retirement)).toString('base64') : undefined
    const lostServiceRecovered = report.state === 'physically_closed'
      || (report.state === 'failed_without_receipt' && !failed.some(c=>c.calculation_id===id)
        && report.settlement !== null && typeof report.settlement === 'object' && !Array.isArray(report.settlement)
        && (report.settlement as JsonObject).source === 'authenticated_stopped_service_recovery')
    const failedWithoutReceipt = !lostServiceRecovered && (failed.some(c=>c.calculation_id===id) || report.state === 'failed_without_receipt')
    if (failedWithoutReceipt) {
      checks.push(await inspectFailedRegistration(context.request.mission_id,execution,closures,record,report))
      continue
    } else if (unavailable) {
      verifyUnavailableCalculation(context.request,execution,closures,record,report,unavailable,retirement,observedPause)
    } else if (report.state === 'historical_terminal') {
      await verifyHistoricalCalculation(execution,record,report,observedPause,r=>readVerifiedMaterialRetirement(execution,r,context.owned.operations,
        context.owned.results,participantInstructionSourceRoot(execution.request,execution.role)),closures)
    } else if (unlaunched) {
      verifyUnlaunchedCalculation(record,report,context.request.mission_id,execution,closures)
    } else if (lostServiceRecovered) {
      const original = await ParticipantCalculations.inspectLostServiceCalculation({directory,missionId:context.request.mission_id,
        executionId:execution.executionId,participantId:execution.participantId,workspaceRoot:execution.workspaceRoot,calculationId:id,
        readLostCalculationProof:r=>readLostCalculationProof(execution,r,context.owned.operations,context.owned.results,
          participantInstructionSourceRoot(execution.request,execution.role))})
      if (!original || !same(report,{calculation_id:id,...original})) throw new Error('stopped_recovery_interrupted_calculation_proof_changed')
    } else if (report.state !== 'stopped' || !record.retainedTerminal || !record.target || !same(report.target,record.target)
        || !same(report.receipt,record.retainedTerminal.receipt) || !same(report.files,record.retainedTerminal.files)
        || report.disposition !== record.retainedTerminal.receipt.disposition || obj(report.settlement).descendantStatus !== 'settled') {
      throw new Error('stopped_recovery_interrupted_calculation_unsettled')
    }
    checks.push({calculation_id:id,registration_sha256:participantDigest(record),report_sha256:participantDigest(report),
      ...(report.state === 'historical_terminal' ? {historical_registration:record} : {}),
      ...(unavailable ? {unavailable_registration:record,...(retirement ? {retirement_material:retirement} : {})} : {}),
      ...(unlaunched ? {unlaunched_registration:record} : {})})
  }
  return checks
}

function calculationCommandSource(execution:ParticipantExecutionRecord,record:CalculationRecord,
  inventories:readonly HeldCommandInventory[]) {
  const member=record.registeredBy.nativeThreadId===execution.nativeThreadId ? execution : execution.nativeHelpers?.[record.registeredBy.nativeThreadId]
  return member?.closedNativeCustodies[record.launchScope.custodyId] ?? inventories.find(c=>c.nativeThreadId===record.registeredBy.nativeThreadId && c.custodyId===record.launchScope.custodyId)
}

function failedRegistrationOutcome(report:JsonObject): CalculationDisposition {
  return (report.state === 'failed_without_receipt' ? {...report,state:'pending'} : report) as unknown as CalculationDisposition
}

function failedRegistrationSource(missionId:string, execution:ParticipantExecutionRecord, inventories:readonly HeldCommandInventory[],
  record:CalculationRecord, report:JsonObject) {
  if (record.missionId !== missionId || record.registeredBy.executionId !== execution.executionId ||
      record.registeredBy.participantId !== execution.participantId || record.workspaceRoot !== execution.workspaceRoot ||
      report.calculation_id !== record.plan.calculationId || record.observation?.state !== 'pending' ||
      (report.state !== 'pending' && report.state !== 'failed_without_receipt')) return null
  const expected = report.state === 'failed_without_receipt'
    ? {...record.observation,state:'failed_without_receipt',calculation_id:record.plan.calculationId}
    : {...record.observation,calculation_id:record.plan.calculationId}
  if (!same(withoutTerminalPollId(expected),withoutTerminalPollId(report))) return null
  return calculationCommandSource(execution,record,inventories)
}

export async function inspectFailedRegistration(missionId:string, execution:ParticipantExecutionRecord, inventories:readonly HeldCommandInventory[],
  record:CalculationRecord, report:JsonObject) {
  const source=failedRegistrationSource(missionId,execution,inventories,record,report)
  if (!source || !await isFailedCalculationWithoutReceipt(record,failedRegistrationOutcome(report),source)) {
    throw new Error('stopped_recovery_failed_calculation_unconfirmed')
  }
  return {calculation_id:record.plan.calculationId,registration_sha256:participantDigest(record),report_sha256:participantDigest(report),
    failed_registration:record,absent_receipt_path:record.plan.stateReceiptPath}
}

export function replayFailedRegistration(missionId:string, execution:ParticipantExecutionRecord, inventories:readonly HeldCommandInventory[],
  archived:JsonObject, report:JsonObject) {
  const record=obj(archived.failed_registration) as unknown as CalculationRecord
  const source=failedRegistrationSource(missionId,execution,inventories,record,report)
  if (!source || archived.calculation_id!==report.calculation_id || archived.report_sha256!==participantDigest(report)
      || archived.registration_sha256!==participantDigest(record) || archived.absent_receipt_path!==record.plan.stateReceiptPath
      || !matchesFailedCalculationExit(record,failedRegistrationOutcome(report),source)) {
    throw new Error('stopped_recovery_failed_calculation_original_changed')
  }
}

/** The same native/registration checks used by stopped recovery, without creating a closure or writing state. */
export async function verifyMaintenanceFamilyBefore(execution:ParticipantExecutionRecord,row:JsonObject,before:JsonObject,
  pauseId:string,operatorStopId:string,obligations:MaintenanceObligations,alternatePauseId?:string,liveReadAt?:string,verifiedPrior=false) {
  const cells = obligations.cells?.length ? parsePendingOutputCells(obligations.cells, execution.executionId, true) : []
  const containedHelpers = obligations.contained_helper_commands?.length ? parseContainedHelperCommands(obligations.contained_helper_commands) : []
  const selectors={cells,unsubmitted_turns:obligations.unsubmitted_turns,startup_refusals:obligations.startup_refusals,contained_helper_commands:containedHelpers,failed_calculations:obligations.failed_calculations,unavailable_calculations:obligations.unavailable_calculations}
  const request={...obligations,contained_pending_outputs:selectors}
  const owned=owners(request)
  const refused=startupRefusals(request,execution.executionId)
  await maintenanceRefusalOriginals(refused,execution,before)
  const containedTarget=containedHelperCommandFor(request,execution.executionId)
  const containedOriginal=containedTarget ? await readContainedHelperCommandOriginal(containedTarget,execution,before) : undefined
  const pending=await pendingOutputMaterial(request,owned.output,execution,before)
  const initial=await initialTurnAtCut(request,execution,before,{row,pauseId,operatorStopId,alternatePauseId,readThrough:liveReadAt ?? str(before.observed_at)})
  const family=inspectMaintenanceFamily(execution,row,before,pauseId,operatorStopId,pendingRegistrationIds(request,execution.executionId),refused,alternatePauseId,liveReadAt,initial?.digest,verifiedPrior,
    pending.allowed,containedTarget && containedOriginal ? {target:containedTarget,original:containedOriginal} : undefined)
  await verifyPeerNativeFiles(family.proof)
  await heldServiceCalculations({request,owned},execution,row,[family.root,...family.helpers],pauseId,undefined,verifiedPrior)
  return {open_native_threads:list(family.proof.open_native_threads).map(v=>str(v))}
}

async function heldServiceEffects(context: Context, baselines: ParticipantExecutionRecord[]) {
  const {request,owned,stopped} = context, refs = request.contained_pending_outputs ?? request.contained_startup_failure ?? request.interrupted_output!
  const [status,before,after,scope,archive] = await Promise.all([evidence(refs.status),evidence(refs.processes_before),
    evidence(refs.processes_after),evidence(refs.service_scope),request.interrupted_output ? interruptedArchive(request.interrupted_output) : undefined])
  const observed = obj(status.result), host = obj(observed.host), participants = obj(host.participants)
  const expected = {mission_id:request.mission_id,release_sha:request.release_sha,workspace_root:request.workspace_root}
  const control = await readStoppedParticipantControl(path.join(request.runtime_dir,'participant-control'),expected,request.original_pause.operation_id)
  const reported = list(participants.executions).map(v=>obj(v)), heldPauses = list(obj(observed.state).pauses)
  const originalReason = control.operation.request.input.reason
  const unloaded = request.contained_pending_outputs?.unloaded
  const retirement = request.contained_pending_outputs?.closed_retirement
  if (retirement && (originalReason !== 'operator' || !same(observed.state,control.state)
    || context.anchor.disposition !== 'continue' || context.anchor.phase !== 'suspended')) {
    throw new Error('stopped_recovery_closed_retirement_hold_changed')
  }
  const scheduler = unloaded?.failed_scheduler
  const acceptedReason = originalReason === 'operator' || (originalReason === 'maintenance' && maintenanceSelected(request))
  if (!same(observed.binding,expected) || participants.restriction_active !== true || obj(host.recovery).status !== 'ready'
      || !same(reported.map(row=>str(row.executionId)).sort(),baselines.map(e=>e.executionId).sort())
      || !acceptedReason || !heldPauses.some(v=>obj(v).operation_id === request.original_pause.operation_id && obj(v).reason === originalReason)
      || !heldPauses.every(value=>control.state.pauses.some(p=>same(p,value)))
      || stopped.state.materialCustodyFailures.length || (!scheduler && (list(participants.pending_direction_operations).length
      || (await owned.directions.readStoppedPendingIds()).length))) throw new Error('stopped_recovery_interrupted_host_custody_changed')
  const physical = verifyStoppedCommandScope(before,after,scope)
  await requireCurrentStoppedCommandScope(scope)
  const prior=await readPriorCompletedCut(request.contained_pending_outputs?.prior_completed_cut,request,observed,before,evidence)
  const openFiles = list(before.processes).flatMap(value=>list(obj(value).canonical_fds).map(file=>str(obj(file).path)))
  const plans: Plan[] = [], currentFamilies = new Map<string,string[]>()
  const verifiedShutdowns = new Set<string>()
  const directionNoncommits = scheduler ? await checkFailedHelperDirections({
    missionId:request.mission_id, release:request.release_sha, pauseId:request.original_pause.operation_id,
    operationId:request.operation_id, receiptDigest:scheduler.directions_after.sha256, host, pauses:heldPauses,
    before, after, writerClosedAt:physical.observed_at, original:await evidence(scheduler.directions_before), final:await evidence(scheduler.directions_after),
    directions:owned.directions, operations:owned.operations,
  }) : []
  for (const execution of baselines) {
    if (retirement?.execution_id === execution.executionId) {
      // Custody closed before this hold. A second closure would replace the
      // original history. The sealed scope rechecks the two idle transports.
      verifyClosedRetirementRecord(execution,reported.find(r=>r.executionId === execution.executionId)!,retirement)
      continue
    }
    if (unloaded?.execution_id === execution.executionId) {
      const row = reported.find(r=>r.executionId === execution.executionId)!
      const bytes = await evidenceBytes(unloaded.native_evidence), failure = obj(obj(obj(control.operation.result).participants).failure)
      const dispatch = scheduler ? await readFailedHelperSources(scheduler,request.runtime_dir) : undefined
      const family = dispatch ? await failedHelperFamily(execution,row,request,unloaded,before,physical,bytes,failure,dispatch,owned.operations,true)
        : await unloadedNativeFamily(execution,row,request,unloaded,before,physical,bytes,failure,true)
      const records = await ParticipantCalculations.listStoppedForExecution(path.join(request.runtime_dir,'participant-calculations'),
        request.mission_id,execution.executionId)
      if (records.length) throw new Error('stopped_recovery_unloaded_calculations_present')
      plans.push({execution,closed:family.closed,helperClosures:family.helpers,inputs:[],collections:[],originals:[{
        kind:'held_family_after_pending_outputs',closed:family.closed,helpers:family.helpers,proof:family.proof,
        held_status_execution:row,unloaded_original:bytes.toString('base64'),failure,calculations:[],before,after,scope,
        ...(dispatch ? {failed_helper_sources:dispatch} : {}),
      }]})
      continue
    }
    if (!execution.nativeThreadId || !openFiles.some(file=>file.endsWith('-' + execution.nativeThreadId + '.jsonl'))) {
      if (!previouslyClosed(execution,true)) throw new Error('stopped_recovery_interrupted_execution_unaccounted')
      continue
    }
    const finalRow=reported.find(r=>r.executionId===execution.executionId)!
    const restored=priorCompletedEvidence(prior,execution,finalRow,before)
    if (!restored && originalReason==='maintenance' && ['completed','suspending'].includes(execution.phase) && finalRow.phase==='suspending'
        && !obj(finalRow.lastNativeState).participant) throw new Error('stopped_recovery_prior_completed_cut_required')
    const row=restored?.prior_row ?? finalRow, pause=containedFamilyPause(request,row,heldPauses,execution)
    const repeated = repeatedHeldPause(request,row,execution,control.state.pauses,heldPauses,before)
    if (repeated?.shutdownId && !verifiedShutdowns.has(repeated.shutdownId)) {
      const shutdown = await readStoppedParticipantControl(path.join(request.runtime_dir,'participant-control'),expected,repeated.shutdownId)
      if (shutdown.stateSha256 !== request.original_pause.state_sha256) throw new Error('stopped_recovery_original_pause_changed')
      verifiedShutdowns.add(repeated.shutdownId)
    }
    const anchor = request.anchor_execution_id === execution.executionId
    const material = anchor && archive ? await interruptedMaterial(request,owned.output,execution,before,after,archive) : undefined
    const pending = request.contained_pending_outputs ? await pendingOutputMaterial(request,owned.output,execution,before) : undefined
    const startup = anchor ? request.contained_startup_failure?.command : undefined
    const original = startup ? await readStoppedStartupOriginal(startup,execution,before) : undefined
    const refused=startupRefusals(request,execution.executionId)
    const refusalOriginals=await maintenanceRefusalOriginals(refused,execution,before)
    const containedTarget=containedHelperCommandFor(request,execution.executionId)
    const containedOriginal=containedTarget ? await readContainedHelperCommandOriginal(containedTarget,execution,before) : undefined
    const initial=await initialTurnAtCut(request,execution,before,{row,pauseId:pause.id,operatorStopId:repeated?.shutdownId ?? request.original_pause.operation_id,
      alternatePauseId:repeated?.alternatePauseId,readThrough:str(after.observed_at)})
    const family = pending
      ? stoppedPendingOutputFamily(execution,row,before,after,pause.id,physical,repeated?.shutdownId ?? request.original_pause.operation_id,pending.allowed,
        pendingRegistrationIds(request,execution.executionId),repeated?.alternatePauseId,refused,initial?.digest,!!restored,
        containedTarget && containedOriginal ? {target:containedTarget,original:containedOriginal} : undefined)
      : request.contained_startup_failure
      ? stoppedStartupFamily(execution,row,before,after,pause.id,physical,request.original_pause.operation_id,startup)
      : stoppedOutputFamily(execution,row,before,after,pause.id,physical,material?.allowed,request.original_pause.operation_id)
    const calculations = await heldServiceCalculations(context,execution,row,[family.closed,...family.helpers],pause.id,startup,!!restored)
    currentFamilies.set(execution.executionId,list(family.proof.open_native_threads).map(v=>str(v)))
    plans.push({execution,restoreCompleted:!!restored && execution.phase==='suspending',closed:family.closed,helperClosures:family.helpers,inputs:[],collections:[],interruptions:pending?.interruptions ?? material?.interruptions,originals:[{
      kind:pending ? 'held_family_after_pending_outputs' : request.contained_startup_failure ? 'held_family_after_startup_failure' : 'held_family_after_output_interruption',
      ...(restored ? {prior_completed:restored,closing_status_execution:finalRow} : {}),
      ...(refused.length ? {startup_refusal_originals:refusalOriginals} : {}),...(containedOriginal ? {contained_helper_command_original:containedOriginal} : {}),...(initial?.original ? {initial_turn:initial.original} : {}),
      ...(original ? {original_command:original} : {}),closed:family.closed,helpers:family.helpers,proof:family.proof,
      held_status_execution:row,family_quota:pause.quota,...(pause.maintenance ? {family_maintenance:pause.maintenance} : {}),
      ...(repeated ? {repeated_pauses:repeated.originals} : {}),calculations,before,after,scope,
      ...(pending?.tails.length ? {pending_output_tails:pending.tails,interrupted_originals:pending.facts} : {}),
      ...(material ? {archive,interrupted_originals:material.facts} : {})}]})
  }
  const allCurrent = new Set(plans.map(p=>p.execution.executionId))
  if (!allCurrent.has(request.anchor_execution_id)
      || [...(request.contained_pending_outputs?.cells ?? []),...(request.contained_pending_outputs?.unavailable_calculations ?? []),
        ...(request.contained_pending_outputs?.failed_calculations ?? []),...(request.contained_pending_outputs?.startup_refusals ?? []),
        ...(request.contained_pending_outputs?.contained_helper_commands ?? []),...(request.contained_pending_outputs?.unsubmitted_turns ?? [])]
        .some(c=>!currentFamilies.has(c.execution_id))) throw new Error('stopped_recovery_interrupted_anchor_missing')
  const inventory = verifyHeldRestartScope(before,after,scope,host,baselines,currentFamilies,request,true,unloaded,scheduler ? 'absent' : 'code_mode',retirement)
  await verifyHeldRestartFiles(inventory)
  if (retirement) allCurrent.add(retirement.execution_id)
  const presentations = await owned.communications.readStoppedPreparationsFor(allCurrent)
  if (presentations.some(row=>row.attempt.outcome.state === 'uncertain' && !row.attempt.reconciliation)) {
    throw new Error('stopped_recovery_interrupted_presentation_uncertain')
  }
  return {plans,heldRebind:null,directionNoncommits}
}

async function readFailedHelperSources(selected: NonNullable<UnloadedFamilySelector['failed_scheduler']>, runtimeDir:string) {
  const [origin,exit] = await Promise.all([evidenceBytes(selected.origin),evidenceBytes(selected.process_exit)])
  const facts = obj(JSON.parse(origin.toString('utf8'))), incarnation = str(facts.incarnation)
  if (!/^[0-9a-f-]{36}$/.test(incarnation)) throw new Error('stopped_recovery_failed_helper_incarnation_invalid')
  const retained = obj(facts.observation_manifest)
  const [events,manifest,exitRow] = await Promise.all([evidenceBytes(facts.event_row_witness),
    evidenceBytes({path:retained.retained,sha256:retained.sha256}),
    readOriginalExitRow(obj(JSON.parse(exit.toString('utf8'))),path.join(runtimeDir,'observations',incarnation))])
  return {origin:origin.toString('base64'),exit:exit.toString('base64'),events:events.toString('base64'),manifest:manifest.toString('base64'),exit_row:exitRow}
}

async function replayHeldServiceSource(request: StoppedParticipantRecoveryRequest, baseline: ParticipantExecutionRecord,
  execution: ParticipantExecutionRecord, source: JsonObject, receipt: JsonObject, reference: ParticipantRecoveryReference,
  operations: ParticipantOperationCustody) {
  const before = obj(source.before), after = obj(source.after), scope = obj(source.scope), row = obj(source.held_status_execution)
  if (source.prior_completed) {
    const original=checkedPriorCompletedRow(request.contained_pending_outputs?.prior_completed_cut,baseline,obj(source.closing_status_execution),before,obj(source.prior_completed))
    // A prior_completed recovery preserved/restored 'completed' for that custody.
    // Later owner retirement (disposition === 'stop') legally advances the execution
    // from 'completed' through retiring/execution_custody to 'retired' while
    // retaining the historical recovery receipt.
    const validPriorCompletedPhase = execution.phase === 'completed'
      || (execution.disposition === 'stop' && ['retiring', 'execution_custody', 'retired'].includes(execution.phase))
    if (!same(original,row) || !validPriorCompletedPhase || receipt.restored_completed_phase!==(baseline.phase==='suspending' ? true : undefined)) throw new Error('stopped_recovery_prior_completed_receipt_changed')
  } else if (receipt.restored_completed_phase!==undefined) throw new Error('stopped_recovery_prior_completed_receipt_changed')
  const anchor = request.anchor_execution_id === execution.executionId
  const unloaded = request.contained_pending_outputs?.unloaded
  if (unloaded?.execution_id === execution.executionId) {
    const physical = verifyStoppedCommandScope(before,after,scope)
    const encoded = str(source.unloaded_original), bytes = Buffer.from(encoded,'base64')
    if (bytes.toString('base64') !== encoded || hash(bytes) !== unloaded.native_evidence.sha256) throw new Error('stopped_recovery_unloaded_evidence_changed')
    const family = unloaded.failed_scheduler
      ? await failedHelperFamily(baseline,row,request,unloaded,before,physical,bytes,obj(source.failure),obj(source.failed_helper_sources),operations,false)
      : await unloadedNativeFamily(baseline,row,request,unloaded,before,physical,bytes,obj(source.failure),false)
    if (!same(family.closed,source.closed) || !same(family.proof,source.proof) || !same(family.helpers,source.helpers)
        || !same(family.helpers,receipt.helper_closures) || !same(source.calculations,[]) || !same(receipt.interrupted_collection_keys ?? [],[])
        || family.helpers.some(h=>!same(execution.nativeHelpers?.[h.nativeThreadId]?.closedNativeCustodies[h.custodyId],h))) {
      throw new Error('stopped_recovery_unloaded_family_changed')
    }
    return
  }
  const startup = anchor ? request.contained_startup_failure?.command : undefined
  if (startup) verifyStoppedStartupOriginal(startup,baseline,before,obj(source.original_command))
  const guarded = anchor && request.interrupted_output
    ? await interruptedMaterial(request,new ParticipantNativeOutputCustody(owners(request).state,operations,()=>undefined),
      baseline,before,after,obj(source.archive) as unknown as InterruptedArchive) : undefined
  const pause = containedFamilyPause(request,row,[source.family_maintenance,source.family_quota].filter(v=>v),baseline)
  const archivedPauses = list(source.repeated_pauses ?? [])
  const repeated = repeatedHeldPause(request,row,baseline,archivedPauses,archivedPauses,before)
  const pending = request.contained_pending_outputs ? await pendingOutputMaterial(request,
    new ParticipantNativeOutputCustody(owners(request).state,operations,()=>undefined),baseline,before,source.pending_output_tails ?? []) : undefined
  const original = pending ?? guarded
  const physical = verifyStoppedCommandScope(before,after,scope)
  const refused=startupRefusals(request,baseline.executionId)
  await maintenanceRefusalOriginals(refused,baseline,before,list(source.startup_refusal_originals ?? []).map(v=>obj(v)))
  const containedTarget=containedHelperCommandFor(request,baseline.executionId)
  if (Boolean(containedTarget) !== Object.hasOwn(source, 'contained_helper_command_original')) {
    throw new Error('stopped_recovery_contained_helper_original_changed')
  }
  const containedOriginal=containedTarget ? obj(source.contained_helper_command_original) : undefined
  const selectedInitial=request.contained_pending_outputs?.unsubmitted_turns?.find(s=>s.execution_id===baseline.executionId)
  if (Boolean(selectedInitial?.witness)!==Object.hasOwn(source,'initial_turn')) throw new Error('stopped_recovery_initial_turn_original_changed')
  const initial=await initialTurnAtCut(request,baseline,before,{row,pauseId:pause.id,operatorStopId:repeated?.shutdownId ?? request.original_pause.operation_id,
    alternatePauseId:repeated?.alternatePauseId,readThrough:str(after.observed_at)},selectedInitial?.witness ? obj(source.initial_turn) : undefined)
  const family = pending
    ? stoppedPendingOutputFamily(baseline,row,before,after,pause.id,physical,repeated?.shutdownId ?? request.original_pause.operation_id,pending.allowed,
      pendingRegistrationIds(request,baseline.executionId),repeated?.alternatePauseId,refused,initial?.digest,!!source.prior_completed,
      containedTarget && containedOriginal ? {target:containedTarget,original:containedOriginal} : undefined)
    : request.contained_startup_failure
    ? stoppedStartupFamily(baseline,row,before,after,pause.id,physical,request.original_pause.operation_id,startup)
    : stoppedOutputFamily(baseline,row,before,after,pause.id,physical,guarded?.allowed,request.original_pause.operation_id)
  const calculations = list(source.calculations).map(v=>obj(v)), previous = obj(baseline.lastNativeState)
  const reports = previous.calculations === undefined ? [] : list(obj(previous.calculations).calculations).map(v=>obj(v))
  const bareCompletion = request.contained_pending_outputs && retainedCompletedFamily(baseline,row,!!source.prior_completed)
    && previous.calculations === undefined && !selectedUnavailable(request,baseline.executionId).length
  if (bareCompletion) replayCompletedFamilyRegistrations(request.mission_id,baseline,[family.closed,...family.helpers],calculations)
  if (!same(family.closed,source.closed) || !same(family.proof,source.proof) || !same(family.helpers,source.helpers)
      || !same(family.helpers,receipt.helper_closures)
      || family.helpers.some(h=>!same(execution.nativeHelpers?.[h.nativeThreadId]?.closedNativeCustodies[h.custodyId],h))
      || !same(original?.facts ?? [],source.interrupted_originals ?? [])
      || !same(receipt.interrupted_collection_keys ?? [],original?.interruptions.map(c=>c.collectionKey) ?? [])
      || (!bareCompletion && (calculations.length !== reports.length || calculations.some(fact=>
        !reports.some(r=>r.calculation_id === fact.calculation_id && participantDigest(r) === fact.report_sha256))))) {
    throw new Error('stopped_recovery_interrupted_family_receipt_changed')
  }
  for (const report of reports.filter(r=>r.state === 'not_launched')) {
    const archived = calculations.find(f=>f.calculation_id === report.calculation_id)
    const record = obj(archived?.unlaunched_registration) as unknown as CalculationRecord
    if ((!request.contained_startup_failure && !request.contained_pending_outputs) || participantDigest(record) !== archived?.registration_sha256) {
      throw new Error('stopped_recovery_unlaunched_calculation_original_changed')
    }
    verifyUnlaunchedCalculation(record,report,request.mission_id,baseline,[family.closed,...family.helpers])
  }
  for (const selected of failedCalculations(request,baseline.executionId)) {
    const archived=obj(calculations.find(c=>c.calculation_id===selected.calculation_id))
    const report=obj(reports.find(r=>r.calculation_id===selected.calculation_id))
    replayFailedRegistration(request.mission_id,baseline,[family.closed,...family.helpers],archived,report)
  }
  for (const report of reports.filter(r=>r.state === 'failed_without_receipt'
      && !(r.settlement !== null && typeof r.settlement === 'object' && !Array.isArray(r.settlement)
        && (r.settlement as JsonObject).source === 'authenticated_stopped_service_recovery'))) {
    const archived=obj(calculations.find(c=>c.calculation_id===report.calculation_id))
    replayFailedRegistration(request.mission_id,baseline,[family.closed,...family.helpers],archived,report)
  }
  for (const selected of selectedUnavailable(request,baseline.executionId)) {
    const archived = calculations.find(c=>c.calculation_id === selected.calculation_id)
    const record = obj(archived?.unavailable_registration) as unknown as CalculationRecord
    if (participantDigest(record) !== archived?.registration_sha256) throw new Error('stopped_recovery_unavailable_calculation_original_changed')
    const report = obj(reports.find(r=>r.calculation_id === selected.calculation_id))
    verifyUnavailableCalculation(request,baseline,[family.closed,...family.helpers],record,report,selected,archived?.retirement_material,pause.id)
  }
  for (const report of reports.filter(r=>r.state === 'historical_terminal')) {
    const archived = calculations.find(c=>c.calculation_id === report.calculation_id)
    const record = obj(archived?.historical_registration) as unknown as CalculationRecord
    if (participantDigest(record) !== archived?.registration_sha256) throw new Error('stopped_recovery_historical_calculation_original_changed')
    await verifyHistoricalCalculation(baseline,record,report,pause.id,r=>readVerifiedMaterialRetirement(baseline,r,operations,
      owners(request).results,participantInstructionSourceRoot(baseline.request,baseline.role)),[family.closed,...family.helpers])
  }
  for (const cell of original?.interruptions ?? []) {
    const member = execution.nativeThreadId === cell.nativeThreadId ? execution : execution.nativeHelpers?.[cell.nativeThreadId]
    const stored = member?.nativeCodeModeCollections[cell.collectionKey]
    if (!stored || !same(stored,{...cell.expectedHead,resolution:{kind:'interrupted_by_service_closure',recovery:reference,
      originalYieldsSha256:cell.originalYieldsSha256,
      ...(cell.runtimeFailure ? {runtimeFailure:cell.runtimeFailure} : {}),
      ...(cell.interruptedMissingCell ? { interruptedMissingCell: true } : {})}})) throw new Error('stopped_recovery_interrupted_collection_receipt_changed')
  }
}

async function validateEffects(context: Context) {
  const { request, owned, stopped } = context
  const executions = Object.values(stopped.state.executions)
  // A previous apply may already have published a closure or its admission
  // fence. Inspect the retained original for the same operation on retry.
  const originalsById = new Map<string, ParticipantExecutionRecord>()
  if (familyRecovery(request)) for (const execution of executions) {
    const reference = execution.pendingStoppedRecovery ?? (execution.nativeCustodyId
      ? execution.closedNativeCustodyRecovery?.[execution.nativeCustodyId]?.recovery : undefined)
    if (reference?.operationId !== childOperation(request, execution.executionId)) continue
    const child = await owned.operations.read(reference.operationId, binding(execution)), record = obj(child.request)
    if (child.requestDigest !== reference.requestDigest || record.master_request_digest !== context.requestDigest) throw new Error('stopped_recovery_original_execution_changed')
    const stored = obj(record.baseline) as unknown as ParticipantExecutionRecord
    const baseline = { ...stored, request: { ...stored.request,
      ...(execution.request.dynamicTools !== undefined ? { dynamicTools: execution.request.dynamicTools } : {}),
      ...(execution.request.selectedCapabilities !== undefined ? { selectedCapabilities: execution.request.selectedCapabilities } : {}) } }
    if (!same(stored.request, baseline.request)) throw new Error('stopped_recovery_original_request_changed')
    executableBaseline(execution, baseline, reference, record.restore_completed_phase===true)
    originalsById.set(execution.executionId, baseline)
  }
  const baselines = executions.map(value => originalsById.get(value.executionId) ?? value)
  const closedFormer = request.closed_retired_preflights
  if (request.interrupted_output || request.contained_startup_failure || request.contained_pending_outputs) return heldServiceEffects(context, baselines)
  if (request.held_restart) return heldRestartEffects(context, baselines)
  if (request.crashed_service) return crashEffects(context, baselines)
  if (request.rebooted_parked) {
    const boot = await evidence(request.rebooted_parked.kernel), shutdown = await evidence(request.rebooted_parked.shutdown)
    await verifyCurrentReboot(boot)
    const control = await readStoppedParticipantControl(path.join(request.runtime_dir, 'participant-control'),
      { mission_id: request.mission_id, release_sha: request.release_sha, workspace_root: request.workspace_root }, request.original_pause.operation_id)
    const stop = control.operation, when = str(stop.updated_at)
    verifyRebootWitness(boot, shutdown, request, request.original_pause.operation_id, when)
    if (boot.original_stop_sha256 !== control.operationSha256) throw new Error('stopped_recovery_reboot_preserved_operation_changed')
    if (stop.state !== 'pending' || stop.request.input.reason !== 'operator' || !stop.result || stop.result.status !== 'pending'
        || obj(stop.result.recovery).status !== 'ready' || (await owned.directions.readStoppedPendingIds()).length
        || stopped.state.materialCustodyFailures.length) throw new Error('stopped_recovery_reboot_dependencies_unsettled')
    const held = list(obj(stop.result.participants).participants).map(v=>obj(v))
    const byExecution = new Map(held.map(row => [str(row.execution_id),row]))
    if (byExecution.size !== held.length) throw new Error('stopped_recovery_reboot_duplicate_family')
    const plans: Plan[] = []
    for (const execution of baselines) {
      const row = byExecution.get(execution.executionId)
      if (row) byExecution.delete(execution.executionId)
      // Completed/retired/failed peers retain their original closure witnesses.
      if (execution.phase === 'failed' || execution.phase === 'completed' || execution.phase === 'retired') {
        if ((row && row.status !== 'closed_completed') || !execution.nativeCustodyId
            || ![execution,...Object.values(execution.nativeHelpers ?? {})].every(m => m.nativeCustodyId && m.closedNativeCustodies[m.nativeCustodyId]
              && Object.values(m.nativeCodeModeCollections).every(isCollectionSettled))) throw new Error('stopped_recovery_reboot_former_family_unsettled')
        continue
      }
      if (!row) throw new Error('stopped_recovery_reboot_parked_execution_missing')
      const family = heldFamilyAtReboot(execution,row,request.original_pause.operation_id,shutdown,boot)
      const checked = []
      for (const item of family.pending) {
        const target = obj(item.target), member = [family.closed,...family.helpers].find(m=>m.nativeThreadId===target.nativeThreadId)
        if (!member) throw new Error('stopped_recovery_reboot_calculation_owner_missing')
        const value = await ParticipantCalculations.inspectClosedCompletion({ directory:path.join(request.runtime_dir,'participant-calculations'),
          missionId:request.mission_id, executionId:execution.executionId, participantId:execution.participantId,
          workspaceRoot:execution.workspaceRoot, calculationId:str(item.calculation_id), closed:member })
        if (value.state !== 'stopped' || value.disposition !== 'completed' || !same(value.target,target)
            || value.settlement?.descendantStatus !== 'settled') throw new Error('stopped_recovery_reboot_calculation_unverified')
        checked.push({calculation_id:item.calculation_id,value})
      }
      plans.push({execution,closed:family.closed,helperClosures:family.helpers,inputs:[],collections:[],originals:[{
        kind:'held_native_family_after_guest_reboot', closed:family.closed, helpers:family.helpers, calculation_checks:checked,
        parked:row, shutdown, boot, stop_updated_at:when, stop_sha256:control.operationSha256 }]})
    }
    if (byExecution.size || plans.length !== shutdown.parked_worker_families || !plans.some(p=>p.execution.executionId===request.anchor_execution_id)
        || plans.reduce((sum,p)=>sum+list(p.originals[0]!.calculation_checks).length,0)!==shutdown.pending_calculations_verified_exited)
      throw new Error('stopped_recovery_reboot_family_inventory_changed')
    const attempts = await owned.communications.readStoppedPreparationsFor(new Set(plans.map(v=>v.execution.executionId)))
    if (attempts.some(a=>a.attempt.outcome.state==='uncertain'&&!a.attempt.reconciliation)) throw new Error('stopped_recovery_reboot_presentation_uncertain')
    return {plans,heldRebind:null,directionNoncommits:[]}
  }
  const status = await evidence(request.evidence.status), observed = obj(status.result), host = obj(observed.host)
  const participants = obj(host.participants), rows = list(participants.executions).map(value => obj(value))
  if (!same(observed.binding, { mission_id: request.mission_id, release_sha: request.release_sha, workspace_root: request.workspace_root })
      || !same(obj(observed.state).pauses, (await readStoppedParticipantControl(path.join(request.runtime_dir, 'participant-control'),
        { mission_id: request.mission_id, release_sha: request.release_sha, workspace_root: request.workspace_root }, request.original_pause.operation_id)).state.pauses)
      || obj(observed.state).revision !== request.original_pause.revision || participants.restriction_active !== true || (participants.stopping !== true && !request.closed_retired_preflights?.failed_scheduler)
      || !same(participants.unresolved_material_custody, stopped.state.materialCustodyFailures)) throw new Error('stopped_recovery_status_binding_changed')
  if (rows.length !== executions.length || new Set(rows.map(row => row.executionId)).size !== rows.length) throw new Error('stopped_recovery_participant_membership_changed')
  const physical = await containmentProof(request, baselines, host), observations = await evidence(request.evidence.observations)
  if (observations.source_binding !== request.release_sha) throw new Error('stopped_recovery_observation_release_changed')
  const plans: Plan[] = []
  let heldRebind: Awaited<ReturnType<typeof heldRebindProof>> | null = null
  const failureRef = closedFormer?.failed_scheduler
  const directionNoncommits = failureRef ? await checkFailedScheduler({missionId:request.mission_id,release:request.release_sha,
    pauseId:request.original_pause.operation_id,operationId:request.operation_id,receiptDigest:failureRef.sha256,
    host,pauses:obj(observed.state).pauses,before:physical.before,after:physical.after,record:await evidence(failureRef),directions:owned.directions}) : []
  const formerAuthorities = new Map<string, JsonObject>()
  if (closedFormer) {
    const authority = await evidence(closedFormer.organization)
    if (authority.schema_version !== 'workstation_control.rh_stopped_retired_participants.v1' || authority.mission_id !== request.mission_id
        || authority.release_sha !== request.release_sha || !same(participants.unresolved_material_custody, [])) {
      throw new Error('stopped_recovery_former_authority_changed')
    }
    for (const item of list(authority.participants).map(value => obj(value))) {
      const id = str(item.execution_id)
      if (formerAuthorities.has(id) || !baselines.some(execution => execution.executionId === id)) throw new Error('stopped_recovery_former_authority_changed')
      formerAuthorities.set(id,item)
    }
    if (!same([...formerAuthorities.keys()].sort(), [...closedFormer.execution_ids].sort())) throw new Error('stopped_recovery_former_authority_changed')
  }
  if (familyRecovery(request)) {
    const recipients = new Set(baselines.filter(execution => closedFormer?.execution_ids.includes(execution.executionId) || !execution.nativeCustodyId
      || !Object.hasOwn(execution.closedNativeCustodies, execution.nativeCustodyId)).map(execution => execution.executionId))
    const attempts = await owned.communications.readStoppedPreparationsFor(recipients)
    if (attempts.some(item => item.attempt.target.executionId === request.unstarted_turn?.execution_id
        || (item.attempt.outcome.state === 'uncertain' && !item.attempt.reconciliation))) {
      throw new Error('stopped_recovery_unsettled_participant_presentation')
    }
  }
  if ((request.held_rebind || familyRecovery(request)) && ((!failureRef && !same(participants.pending_direction_operations, [])) || executions.some(e => e.nativeThreadId === null))) {
    throw new Error('stopped_recovery_held_rebind_work_unresolved')
  }
  const usedInputs = new Set<object>(), usedCollections = new Set<object>()
  for (const execution of baselines) {
    const row = rows.find(value => value.executionId === execution.executionId)
    if (!row) throw new Error('stopped_recovery_participant_missing')
    const former = formerAuthorities.get(execution.executionId)
    if (former) {
      verifyClosedRetiredPreflight(execution, row, former)
      continue
    }
    if (isClosedRecoveryPeer(request, execution)) {
      if (execution.phase === 'failed') {
        await validateParticipantRecoveryReferences(execution, owned.operations, owned.results, participantInstructionSourceRoot(execution.request, execution.role))
      }
      if (row.participantId !== execution.participantId || row.nativeThreadId !== execution.nativeThreadId
          || row.nativeCustodyId !== execution.nativeCustodyId || row.phase !== execution.phase
          || !same(row.requestBindingMetadata, participantRequestBindingMetadata(execution.request))
          || !same(row.lastNativeState, execution.lastNativeState)) throw new Error('stopped_recovery_terminal_original_changed')
      continue
    }
    if (familyRecovery(request)) {
      if (request.unstarted_turn?.execution_id === execution.executionId) {
        const result = unstartedTurnProof(request, execution, row, observations, physical.before, physical.after)
        plans.push({ execution, closed: result.closed, inputs: [], collections: [], originals: [result.original] })
      } else if (request.contained_helper_command?.execution_id === execution.executionId) {
        const target = request.contained_helper_command
        if (!physical.physicalClosure || !physical.scopeEvidence) throw new Error('stopped_recovery_command_scope_missing')
        const original = await readContainedHelperCommandOriginal(target, execution, physical.before)
        const pause = containedFamilyPause(request, row, list(obj(observed.state).pauses),execution)
        const family = containedHelperCommandFamily(execution, row, physical.before, physical.after, pause.id, target, original, physical.physicalClosure)
        await verifyPeerNativeFiles(family.proof)
        plans.push({ execution, closed: family.closed, helperClosures: family.helpers, inputs: [], collections: [],
          originals: [{ kind: 'contained_helper_command', original_command: original, service_scope: physical.scopeEvidence,
            family_quota: pause.quota,
            closed: family.closed, helpers: family.helpers, proof: family.proof, held_status_execution: row,
            before: physical.before, after: physical.after }] })
      } else {
        const target = request.failed_command_family?.execution_id === execution.executionId ? request.failed_command_family : undefined
        const original = target ? await readFailedCommandOriginal(target, execution, physical.before) : undefined
        const pause = containedFamilyPause(request, row, list(obj(observed.state).pauses),execution)
        const family = target && original
          ? failedCommandFamily(execution, row, physical.before, physical.after, request.original_pause.operation_id, target, original)
          : unstartedPeerFamily(execution, row, physical.before, physical.after, pause.id,
              Boolean(closedFormer || request.failed_command_family || request.contained_helper_command), Boolean(failureRef), !!pause.quota)
        await verifyPeerNativeFiles(family.proof)
        plans.push({ execution, closed: family.closed, helperClosures: family.helpers, inputs: [], collections: [],
          originals: [{ kind: target ? 'failed_command_family' : 'bound_peer_family', ...(target ? { original_command: original } : {}),
            ...(request.contained_helper_command ? { family_quota: pause.quota } : {}), closed: family.closed, helpers: family.helpers, proof: family.proof, held_status_execution: row, before: physical.before, after: physical.after }] })
      }
      continue
    }
    const snapshot = nativeSnapshot(execution, row, request)
    if (snapshot === null) continue
    const retainedRead = obj(execution.lastNativeState), retainedNative = obj(retainedRead.participant ?? retainedRead)
    if (time(snapshot.native.observedAt) > time(physical.before.observed_at)
        || time(retainedNative.observedAt) > time(physical.after.observed_at)
        || time(retainedNative.observedAt) < time(snapshot.native.observedAt)) throw new Error('stopped_recovery_snapshot_after_inventory')
    if (request.held_rebind?.execution_id === execution.executionId) {
      heldRebind = await heldRebindProof(context, execution, row, observations, physical, list(obj(observed.state).pauses))
      continue
    }
    if (request.held_rebind && (row.phase !== 'suspended' || execHasUnsettledPeers(execution, snapshot.native))) {
      throw new Error('stopped_recovery_held_rebind_work_unresolved')
    }
    const inputs = request.input_reconciliations.filter(value => value.executionId === execution.executionId)
    const collections = request.collection_reconciliations.filter(value => value.executionId === execution.executionId)
    const uncertainInputs = list(snapshot.native.uncertainInputs)
    if (new Set(inputs.map(input => input.deliveryId)).size !== inputs.length || !same([...uncertainInputs].sort(), inputs.map(input => input.deliveryId).sort())) throw new Error('stopped_recovery_input_coverage_incomplete')
    const allAttempts = await owned.communications.readStoppedExecutionPreparations(execution.executionId)
    const originals: JsonObject[] = []
    for (const input of inputs) {
      usedInputs.add(input)
      const attempt = await owned.communications.readStoppedPreparation(input.messageId, input.deliveryId, input.attemptIndex)
      const clean = { ...attempt } as JsonObject; delete clean.reconciliation
      if (participantDigest(clean) !== input.expectedAttemptSha256 || attempt.native_prepared !== undefined
          || attempt.target.executionId !== execution.executionId || attempt.target.nativeThreadId !== execution.nativeThreadId
          || attempt.outcome.state !== 'uncertain' || typeof attempt.presentation !== 'string'
          || hash(attempt.presentation) !== input.presentationSha256) throw new Error('stopped_recovery_original_input_attempt_changed')
      const negative = await negativeProof(request, execution, input.rejection, observations, 'thread/managed/input',
        'managed input requires held, settled tool and inference admission')
      const sentAt = time(negative.sent.received_at), failedAt = time(negative.failed.received_at), attemptedAt = time(attempt.attempted_at)
      // Source ordering is material: present() persists this attempt before its
      // PREPARE; onPrepared persists the locator before APPEND. Complete owner
      // attempt enumeration excludes another presentation in this RPC interval.
      const preceding = allAttempts.filter(value => time(value.attempt.attempted_at) <= sentAt)
        .sort((a, b) => time(b.attempt.attempted_at) - time(a.attempt.attempted_at))
      const next = allAttempts.filter(value => time(value.attempt.attempted_at) > attemptedAt)
        .sort((a, b) => time(a.attempt.attempted_at) - time(b.attempt.attempted_at))[0]
      if (!preceding[0] || preceding[0].messageId !== input.messageId || preceding[0].deliveryId !== input.deliveryId
          || preceding[0].attemptIndex !== input.attemptIndex || sentAt < attemptedAt || failedAt < sentAt
          || (next && failedAt >= time(next.attempt.attempted_at))
          || preceding.filter(value => time(value.attempt.attempted_at) === attemptedAt).length !== 1) throw new Error('stopped_recovery_input_rpc_join_ambiguous')
      const competing = list(observations.observations).map(value => obj(value)).filter(value =>
        value.source_method === 'thread/managed/input' && value.phase === 'received' && obj(value.identity).epoch_id === execution.executionId
        && time(value.received_at) >= attemptedAt && time(value.received_at) <= failedAt)
      if (competing.length !== 1 || competing[0]!.sequence !== input.rejection.requestSequence) throw new Error('stopped_recovery_input_rpc_join_ambiguous')
      originals.push({ kind: 'prepare_not_admitted', message_id: input.messageId, delivery_id: input.deliveryId,
        attempt_index: input.attemptIndex, attempt: clean, negative })
    }
    const plannedCollections: Plan['collections'] = []
    for (const collection of collections) {
      usedCollections.add(collection)
      const actual = execution.nativeCodeModeCollections[collection.collectionKey]
      const original = actual ? { ...actual } : null
      if (original) delete original.resolution
      if (!actual || !same(original, collection.expectedHead) || actual.custodyId !== execution.nativeCustodyId
          || actual.collected || actual.pendingOperationId === null) throw new Error('stopped_recovery_original_collection_changed')
      const negative = await negativeProof(request, execution, collection.rejection, observations, 'thread/managed/codeMode',
        'original code-mode execution is not in current custody')
      if (obj(negative.sent.identity).turn_id !== actual.turnId) throw new Error('stopped_recovery_collection_rpc_join_changed')
      const originalOperation = await owned.output.validateStoppedCollection(execution, collection.collectionKey, collection.expectedHead)
      const terminal = await terminalProof(collection.terminal, execution, actual, physical.before)
      plannedCollections.push({ ...collection, terminalResultSha256: terminal.terminalResultSha256 })
      originals.push({ kind: 'collection_not_admitted_terminal_preserved', collection_key: collection.collectionKey,
        original_operation: originalOperation, negative, terminal: terminal.value })
    }
    const unresolved = Object.entries(execution.nativeCodeModeCollections).filter(([, head]) => !head.collected)
    if (!same(unresolved.map(([key]) => key).sort(), collections.map(value => value.collectionKey).sort())) throw new Error('stopped_recovery_collection_coverage_incomplete')
    const historicalCommands = new Set(Object.entries(execution.closedNativeCustodies)
      .filter(([custody]) => custody !== execution.nativeCustodyId)
      .flatMap(([, custody]) => custody.commands.map(command => JSON.stringify([command.turnId, command.itemId]))))
    const closed: ParticipantClosedNativeCustody = {
      custodyId: execution.nativeCustodyId!, executionId: execution.executionId, nativeThreadId: execution.nativeThreadId!,
      closedAt: physical.closedAt, finalCommandSequence: snapshot.control.commandSequence as number,
      commands: snapshot.commands.filter(command => !historicalCommands.has(JSON.stringify([command.turnId, command.itemId]))),
    }
    if (closed.commands.filter(command => command.processId !== null).length !== closed.finalCommandSequence) throw new Error('stopped_recovery_command_coverage_incomplete')
    originals.push({ kind: 'external_physical_closure', closed, held_native_snapshot: snapshot.native, held_status_execution: row,
      before: physical.before, after: physical.after })
    plans.push({ execution, closed, inputs, collections: plannedCollections, originals })
  }
  if (usedInputs.size !== request.input_reconciliations.length || usedCollections.size !== request.collection_reconciliations.length) throw new Error('stopped_recovery_unbound_effect')
  if (request.held_rebind && !heldRebind) throw new Error('stopped_recovery_held_rebind_execution_missing')
  if (request.unstarted_turn && !plans.some(plan => plan.execution.executionId === request.unstarted_turn!.execution_id)) throw new Error('stopped_recovery_unstarted_execution_missing')
  if (request.failed_command_family && !plans.some(plan => plan.execution.executionId === request.anchor_execution_id
      && plan.originals.some(item => item.kind === 'failed_command_family'))) throw new Error('stopped_recovery_failed_command_family_missing')
  if (request.contained_helper_command && !plans.some(plan => plan.execution.executionId === request.anchor_execution_id
      && plan.originals.some(item => item.kind === 'contained_helper_command'))) throw new Error('stopped_recovery_contained_helper_missing')
  return { plans, heldRebind, directionNoncommits }
}

function execHasUnsettledPeers(execution: ParticipantExecutionRecord, native: JsonObject): boolean {
  const control = obj(native.control)
  return native.activeTurnId !== null || control.waitingInference !== 0 || control.blockedTools !== 0
    || !same(control.helperMembers, []) || control.helpersCoverage !== 'current_family_incarnation'
    || !same(native.internalHelpers, []) || !same(native.uncertainInputs, [])
    || Object.values(execution.nativeHelpers ?? {}).some(member => !member.closedNativeCustodies[member.nativeCustodyId]
      || Object.values(member.nativeCodeModeCollections).some(head => !isCollectionSettled(head)))
    || obj(obj(execution.lastNativeState).nativeOutputs).status !== 'ready'
}
function responseBase(context: Context) {
  const { request, requestDigest } = context
  return { mission_id: request.mission_id, release_sha: request.release_sha, workspace_root: request.workspace_root,
    runtime_dir: request.runtime_dir, operation_id: request.operation_id, request_digest: requestDigest, participant_quiescence: null }
}

/** A bound UUID precedes its first scientific input. Check the complete lifetime
 * of that very Session before closing it as a failed, empty execution. The
 * caller retains the original request and personal grant on their actual owner. */
function unstartedTurnProof(request: StoppedParticipantRecoveryRequest, execution: ParticipantExecutionRecord, row: JsonObject,
  observations: JsonObject, before: JsonObject, after: JsonObject) {
  const selector = request.unstarted_turn!, last = obj(row.lastNativeState), native = obj(last.participant)
  const control = obj(native.control), calculations = obj(last.calculations), outputs = obj(last.nativeOutputs)
  const failure = obj(execution.failure), coverage = obj(observations.coverage)
  const reject = () => new Error('stopped_recovery_original_turn_not_proved_unstarted')
  const thread = execution.nativeThreadId, custody = execution.nativeCustodyId
  const missing = 'thread ' + thread + ' is not materialized yet; thread/turns/list is unavailable before first user message'
  if (!thread || !custody || !execution.assignmentId || execution.role === 'role1' || execution.request.mode !== 'turn'
      || execution.phase !== 'suspending' || selector.execution_id !== execution.executionId
      || failure.site !== 'start_native_participant' || failure.execution_id !== execution.executionId || failure.outcome !== 'unresolved'
      || execution.pendingStoppedRecovery || Object.keys(execution.closedNativeCustodies).length
      || Object.keys(execution.nativeCodeModeCollections).length || Object.keys(execution.nativeHelpers ?? {}).length
      || row.phase !== execution.phase || row.nativeThreadId !== thread || row.nativeCustodyId !== custody
      || ['executionId', 'participantId', 'launchId', 'dispatchId', 'assignmentId', 'role', 'workspaceRoot',
        'responsibilityId', 'disposition', 'originalOperationId', 'dispatchRequest', 'formalGrant'].some(key =>
        !same(row[key], (execution as unknown as JsonObject)[key]))
      || !same(row.requestBindingMetadata, participantRequestBindingMetadata(execution.request))
      || last.pause_operation_id !== request.original_pause.operation_id || native.executionId !== execution.executionId
      || native.threadId !== thread || native.mode !== 'turn' || native.freshness !== 'partial'
      || native.lifecycle !== 'parking' || obj(native.threadStatus).type !== 'idle'
      || native.goalStatus !== null || native.activeTurnId !== null || native.latestTurn !== null
      || native.pendingOwnerOperations !== 0 || native.commandCoverage !== 'connection_lifetime'
      || !same(native.readErrors, [{ source: 'thread', reason: missing }]) || control.executionId !== execution.executionId
      || control.custodyId !== custody || control.held !== true || control.helpersCoverage !== 'current_family_incarnation'
      || ['commands', 'internalHelpers', 'uncertainInputs'].some(key => !same(native[key], []))
      || ['helperMembers', 'unresolvedCodeModeExecutions', 'admittedToolCalls'].some(key => !same(control[key], []))
      || ['commandSequence', 'admittedTools', 'blockedTools', 'activeInference', 'waitingInference', 'activeOwnerOperations',
        'familyAdmittedTools', 'familyActiveInference', 'familyWaitingInference', 'familyActiveOwnerOperations'].some(key => control[key] !== 0)
      || calculations.status !== 'pending' || calculations.command_coverage !== 'connection_lifetime'
      || ['calculations', 'unregistered_pending_commands', 'unresolved_native_helpers'].some(key => !same(calculations[key], []))
      || outputs.status !== 'pending' || outputs.execution_id !== execution.executionId || !same(outputs.receipts, [])
      || !same(outputs.pending, [{ reason: 'native_execution_read_not_current' }])
      || time(native.observedAt) > time(before.observed_at) || time(before.observed_at) > time(after.observed_at)) throw reject()
  // The final stopped control may contain a later, otherwise identical poll;
  // neither a changed held census nor a different native attempt is equivalent.
  const stripTimes = (value: unknown) => {
    const result = structuredClone(obj(value))
    delete obj(result.participant).observedAt
    delete obj(result.calculations).observed_at
    return result
  }
  if (!same(stripTimes(execution.lastNativeState), stripTimes(last))) throw reject()
  const incarnation = str(coverage.incarnation), lifetime = list(observations.observations).map(item => obj(item))
  if (coverage.scope !== 'complete_execution_lifetime' || coverage.execution_id !== execution.executionId
      || coverage.native_thread_id !== thread || !same(execution.observationIncarnations, [incarnation])
      || !Number.isSafeInteger(coverage.through_sequence) || observations.source_binding !== request.release_sha) throw reject()
  const setupReads = new Set(['initialize', 'config/read', 'core/boundary/lifecycle', 'thread/start', 'core/worker/ownership',
    'thread/started', 'thread/read', 'thread/managed/commands', 'thread/managed/control', 'thread/goal/get', 'thread/turns/list'])
  const originals = new Map<number, JsonObject>()
  for (const event of lifetime) {
    const identity = obj(event.identity)
    if (!Number.isSafeInteger(event.sequence) || Number(event.sequence) > Number(coverage.through_sequence)
        || originals.has(Number(event.sequence)) || event.incarnation !== incarnation || identity.epoch_id !== execution.executionId
        || identity.mission_id !== request.mission_id || (identity.thread_id !== null && identity.thread_id !== thread)
        || !setupReads.has(str(event.source_method)) || identity.turn_id != null || identity.item_id != null) throw reject()
    originals.set(Number(event.sequence), event)
  }
  const sent = originals.get(selector.start_request_sequence), answer = originals.get(selector.start_response_sequence)
  const starts = lifetime.filter(event => event.source_method === 'thread/start')
  const rightThread = (event: JsonObject) => obj(event.identity).thread_id === thread
  const bound = lifetime.filter(event => event.source_method === 'core/worker/ownership' && rightThread(event))
  const denied = lifetime.filter(event => event.source_method === 'thread/turns/list' && event.phase === 'rejected' && rightThread(event))
  if (starts.length !== 2 || !sent || !answer || sent.source_method !== 'thread/start' || answer.source_method !== 'thread/start'
      || sent.phase !== 'received' || answer.phase !== 'processed' || obj(sent.details).stage !== 'request_dispatch'
      || obj(answer.details).stage !== 'request_response' || !same(sent.identity, answer.identity) || obj(sent.identity).thread_id !== null
      || !same(answer.caused_by, { incarnation, sequence: sent.sequence }) || bound.length !== 1
      || Number(bound[0]!.sequence) <= Number(answer.sequence) || !lifetime.some(event => rightThread(event)
        && event.source_method === 'thread/started' && event.phase === 'processed')
      || !denied.length || denied.some(event => obj(event.details).actual !== -32600)
      || lifetime.some(event => event.source_method === 'thread/turns/list' && event.phase === 'processed')) throw reject()
  const closed: ParticipantClosedNativeCustody = { executionId: execution.executionId, nativeThreadId: thread, custodyId: custody,
    closedAt: str(after.observed_at), finalCommandSequence: 0, commands: [] }
  return { closed, original: { kind: 'closed_before_first_turn', closed, held_status_execution: row, before, after,
    observation_coverage: coverage, lifetime_sha256: participantDigest(lifetime), native_start: [sent, answer, bound[0]!],
    observations_ref: request.evidence.observations } }
}
function executableBaseline(current: ParticipantExecutionRecord, baseline: ParticipantExecutionRecord, ref: ParticipantRecoveryReference, restoreCompleted=false): void {
  const expected = protectedExecution(baseline), actual = protectedExecution(current)
  if (restoreCompleted && actual.phase==='completed' && expected.phase==='suspending'
      && current.nativeCustodyId && same(current.closedNativeCustodyRecovery?.[current.nativeCustodyId]?.recovery,ref)) actual.phase=expected.phase
  if (actual.unstartedTurnFailure !== undefined && expected.unstartedTurnFailure === undefined) {
    if (actual.phase !== 'failed' || expected.phase !== 'suspending' || !same(actual.unstartedTurnFailure, ref)) {
      throw new Error('stopped_recovery_unrelated_unstarted_failure')
    }
    actual.phase = expected.phase
    delete actual.unstartedTurnFailure
  }
  const closures = obj(actual.closedNativeCustodies), originalClosures = obj(expected.closedNativeCustodies)
  const recoveryClosures = obj(actual.closedNativeCustodyRecovery ?? {})
  const beforeRecoveryClosures = obj(expected.closedNativeCustodyRecovery ?? {})
  for (const [custody, value] of Object.entries(recoveryClosures)) {
    if (Object.hasOwn(beforeRecoveryClosures, custody)) continue
    if (!same(obj(value).recovery, ref)) throw new Error('stopped_recovery_unrelated_closure_revision')
    delete closures[custody]; delete recoveryClosures[custody]
  }
  actual.closedNativeCustodies = closures; expected.closedNativeCustodies = originalClosures
  if (Object.keys(recoveryClosures).length || Object.hasOwn(expected, 'closedNativeCustodyRecovery')) actual.closedNativeCustodyRecovery = recoveryClosures
  else delete actual.closedNativeCustodyRecovery
  if (actual.nativeHelpers && expected.nativeHelpers && current.nativeCustodyId
      && same(current.closedNativeCustodyRecovery?.[current.nativeCustodyId]?.recovery ?? null, ref)) {
    // The same atomic root closure can have preserved the current native
    // custody for each real helper. All earlier helper history stays exact.
    for (const [id, value] of Object.entries(obj(actual.nativeHelpers))) {
      const before = obj(obj(expected.nativeHelpers)[id]), member = obj(value)
      const custodyId = str(member.nativeCustodyId), closures = obj(member.closedNativeCustodies)
      if (Object.hasOwn(closures, custodyId) && !Object.hasOwn(obj(before.closedNativeCustodies), custodyId)) {
        const closure = obj(closures[custodyId])
        if (closure.nativeThreadId !== id || closure.executionId !== current.executionId || closure.custodyId !== custodyId
            || closure.closedAt !== current.closedNativeCustodies[current.nativeCustodyId]?.closedAt) throw new Error('stopped_recovery_unrelated_helper_closure')
        delete closures[custodyId]
      }
    }
  }
  const members = [[actual, expected], ...Object.entries(obj(actual.nativeHelpers ?? {})).map(([id,h]) =>
    [obj(h), obj(obj(expected.nativeHelpers)[id])])] as [JsonObject,JsonObject][]
  for (const [member, prior] of members) for (const [key, value] of Object.entries(obj(member.nativeCodeModeCollections))) {
    const head = obj(value), old = obj(obj(prior.nativeCodeModeCollections)[key])
    if (head.resolution !== undefined && old.resolution === undefined) {
      if (!same(obj(head.resolution).recovery, ref)) throw new Error('stopped_recovery_unrelated_collection_revision')
      delete head.resolution
    }
  }
  if (!same(actual, expected)) throw new Error('stopped_recovery_original_execution_changed')
}
async function childState(context: Context, plan: Plan, create: boolean) {
  const { request, owned, requestDigest } = context, caller = binding(plan.execution), id = childOperation(request, plan.execution.executionId)
  const existing = await readOperationOrNull(owned.operations, id, caller)
  const childRequest = existing?.request ?? {
    schema_version: 'workstation_control.rh_stopped_participant_execution_request.v1', operation_id: id,
    master_operation_id: request.operation_id, master_request_digest: requestDigest, mission_id: request.mission_id,
    master_binding: binding(context.anchor),
    execution_id: plan.execution.executionId, native_thread_id: plan.execution.nativeThreadId, native_custody_id: plan.execution.nativeCustodyId,
    baseline: plan.execution,...(plan.restoreCompleted ? {restore_completed_phase:true} : {}),
  }
  const original = obj(childRequest)
  if (original.schema_version !== 'workstation_control.rh_stopped_participant_execution_request.v1'
      || original.master_operation_id !== request.operation_id || original.master_request_digest !== requestDigest
      || !same(original.master_binding, binding(context.anchor))
      || original.execution_id !== plan.execution.executionId || original.native_thread_id !== plan.execution.nativeThreadId
      || original.native_custody_id !== plan.execution.nativeCustodyId || (original.restore_completed_phase===true)!==!!plan.restoreCompleted) throw new Error('stopped_recovery_execution_operation_changed')
  const admitted = create ? await owned.operations.begin(id, caller, childRequest) : existing
  return { caller, id, childRequest, admitted }
}
export async function inspectStoppedParticipantRecovery(value: unknown): Promise<JsonObject> {
  const context = await loadContext(value)
  const original = await readOperationOrNull(context.owned.operations, context.request.operation_id, binding(context.anchor))
  if (original && original.requestDigest !== context.requestDigest) throw new Error('stopped_recovery_operation_reused')
  if (original === null && context.stopped.participantIndexSha256 !== context.request.participant_index_sha256) throw new Error('stopped_recovery_initial_index_changed')
  const { plans, heldRebind, directionNoncommits } = await validateEffects(context)
  return { schema_version: 'workstation_control.rh_stopped_participant_recovery_inspect.v1', ...responseBase(context),
    status: 'ready', participant_index_sha256: context.stopped.participantIndexSha256, original_pause: context.originalPause,
    execution_ids: Object.keys(context.stopped.state.executions).sort(), recovered_execution_ids: plans.map(plan => plan.execution.executionId).sort(),
    ...(directionNoncommits.length ? {uncommitted_direction_ids: directionNoncommits.map(original => original.operationId).sort()} : {}),
    ...(heldRebind ? { held_rebind: heldRebind } : {}), blockers: [] }
}

/** The Host and its stopped-recovery reader share the identity of the one
 * native Goal change. The full original dispatch is still historical evidence. */
export function role1GoalCorrection(execution: ParticipantExecutionRecord, original: string, current: string) {
  return { id: hash(execution.executionId + '\0reconcile-generated-role1-goal'),
    request: { operation: 'reconcile_generated_role1_goal', responsibility_id: execution.responsibilityId, original, current } }
}

/** No process control or native RPC occurs here. The invoking root owner holds
 * stopped-process, runtime, source and backup exclusion for the entire call. */
export async function applyStoppedParticipantRecovery(value: unknown): Promise<JsonObject> {
  const context = await loadContext(value), { request, owned, requestDigest } = context
  const original = await readOperationOrNull(owned.operations, request.operation_id, binding(context.anchor))
  if (original && original.requestDigest !== requestDigest) throw new Error('stopped_recovery_operation_reused')
  if (original?.state === 'completed') return readStoppedParticipantRecovery(value)
  if (original === null && context.stopped.participantIndexSha256 !== request.participant_index_sha256) throw new Error('stopped_recovery_initial_index_changed')
  const { plans, heldRebind, directionNoncommits } = await validateEffects(context)
  await owned.operations.begin(request.operation_id, binding(context.anchor), request)
  await owned.state.load()
  const prepared: Array<{ plan: Plan; child: Awaited<ReturnType<typeof childState>>; recovery: ParticipantRecoveryReference }> = []
  for (const plan of plans) {
    const child = await childState(context, plan, true)
    const actualEvidence = { schema_version: 'workstation_control.rh_stopped_participant_recovery_evidence.v1',
      master_operation_id: request.operation_id, master_request_digest: requestDigest, execution_id: plan.execution.executionId,
      original_pause: context.originalPause, originals: plan.originals }
    const evidenceId = child.id + ':evidence', childDigest = participantDigest(child.childRequest)
    const current = context.stopped.state.executions[plan.execution.executionId]!
    const previous = current.pendingStoppedRecovery ?? current.closedNativeCustodyRecovery?.[plan.closed.custodyId]?.recovery
    let payload: JsonObject = actualEvidence
    if (previous?.operationId === child.id) {
      if (previous.requestDigest !== childDigest || previous.evidence.operationId !== evidenceId) {
        throw new Error('stopped_recovery_evidence_binding_changed')
      }
      // The operation owner canonicalizes object keys in an admitted request. Its
      // reconstructed proof may therefore serialize differently on retry. Read
      // the exact first result under its original caller, check the entire proof,
      // and keep the bytes and provenance that its published fence authenticated.
      payload = await owned.results.readComplete(previous.evidence.handle, child.caller, previous.evidence.payloadSha256)
      if (!same(payload, actualEvidence)) throw new Error('stopped_recovery_evidence_binding_changed')
    }
    const retained = await owned.results.retain(payload, child.caller, evidenceId)
    if (previous?.operationId === child.id && !same(previous.evidence, retained)) throw new Error('stopped_recovery_evidence_binding_changed')
    const recovery: ParticipantRecoveryReference = { operationId: child.id, requestDigest: childDigest, evidence: retained }
    executableBaseline(owned.state.snapshot().executions[plan.execution.executionId]!, obj(child.childRequest).baseline as ParticipantExecutionRecord, recovery,plan.restoreCompleted)
    prepared.push({ plan, child, recovery })
  }
  // Publish every fence before changing another owner. An interrupted apply can
  // never leave a partially reconciled execution apparently eligible to start.
  for (const { plan, child, recovery } of prepared) {
    // A completed child already has its complete durable effect/receipt. Do not
    // re-fence and rewrite its index on master-result publication recovery.
    if (child.admitted?.state !== 'completed') await owned.state.markStoppedRecoveryPending(plan.execution.executionId, recovery)
  }
  for (const { plan, child, recovery } of prepared) {
    if (plan.lostPresentation) await owned.communications.preserveLostPresentation(plan.lostPresentation,'apply',recovery)
    for (const input of plan.inputs) await owned.communications.reconcileStoppedPreparation({ ...input,
      nativeThreadId: plan.execution.nativeThreadId!, recovery })
    for (const collection of plan.collections) await owned.output.reconcileStoppedCollection({
      executionId: plan.execution.executionId, collectionKey: collection.collectionKey, expectedHead: collection.expectedHead,
      terminalResultSha256: collection.terminalResultSha256, recovery,
    })
    for (const interruption of plan.interruptions ?? []) {
      await owned.output.reconcileInterruptedCollection({ ...interruption, executionId: plan.execution.executionId, recovery })
    }
    await owned.state.reconcileStoppedNativeCustody({ executionId: plan.execution.executionId, nativeThreadId: plan.execution.nativeThreadId!,
      custodyId: plan.execution.nativeCustodyId!, closed: plan.closed, recovery,
      helperClosures: plan.helperClosures, restoreCompleted:plan.restoreCompleted, unstartedTurn: request.unstarted_turn?.execution_id === plan.execution.executionId })
    const unavailable = selectedUnavailable(request,plan.execution.executionId)
    const completed = { schema_version: 'workstation_control.rh_stopped_participant_execution_receipt.v1',
      ...(plan.restoreCompleted ? {restored_completed_phase:true} : {}),
      operation_id: child.id, request_digest: recovery.requestDigest, master_operation_id: request.operation_id, master_request_digest: requestDigest,
      execution_id: plan.execution.executionId, native_thread_id: plan.execution.nativeThreadId, native_custody_id: plan.execution.nativeCustodyId,
      ...(plan.helperClosures ? { helper_closures: plan.helperClosures } : {}),
      ...(unavailable.length ? {unavailable_calculations:unavailable.map(c=>c.calculation_id).sort()} : {}),
      recovery, closed: plan.closed, input_delivery_ids: plan.inputs.map(input => input.deliveryId),
      collection_keys: plan.collections.map(collection => collection.collectionKey),
      ...(plan.interruptions?.length ? { interrupted_collection_keys: plan.interruptions.map(cell=>cell.collectionKey) } : {}), participant_quiescence: null }
    await owned.operations.complete(child.id, child.caller, child.childRequest, completed)
  }
  for (const original of directionNoncommits) {
    await owned.directions.markNotCommitted(original.operationId, original.evidence)
  }
  // Retained per-execution receipts precede clearing the admission fences. The
  // original pause remains installed even after all these fences are cleared.
  for (const { plan, recovery } of prepared) await owned.state.clearStoppedRecoveryPending(plan.execution.executionId, recovery)
  await owned.state.drain()
  const current = await owned.state.readStoppedRecoveryState()
  await pauseProof(request)
  const receipt = { schema_version: 'workstation_control.rh_stopped_participant_recovery_receipt.v1',
    ...responseBase(context), original_pause: context.originalPause, initial_index_sha256: request.participant_index_sha256,
    resulting_index_sha256: current.participantIndexSha256, execution_ids: Object.keys(current.state.executions).sort(),
    recovered_execution_ids: plans.map(plan => plan.execution.executionId).sort(),
    ...(directionNoncommits.length ? {uncommitted_direction_ids: directionNoncommits.map(original => original.operationId).sort()} : {}),
    ...(heldRebind ? { held_rebind: heldRebind } : {}) }
  await owned.operations.complete(request.operation_id, binding(context.anchor), request, receipt)
  return readStoppedParticipantRecovery(value)
}
export async function readStoppedParticipantRecovery(value: unknown): Promise<JsonObject> {
  const context = await loadContext(value), { request, owned } = context
  const original = await readOperationOrNull(owned.operations, request.operation_id, binding(context.anchor))
  const base = { schema_version: 'workstation_control.rh_stopped_participant_recovery_read.v1', ...responseBase(context),
    participant_index_sha256: context.stopped.participantIndexSha256, original_pause: context.originalPause }
  if (original === null) return { ...base, status: 'not_started' }
  if (original.requestDigest !== context.requestDigest) throw new Error('stopped_recovery_operation_reused')
  if (original.state !== 'completed') return { ...base, status: 'pending' }
  const receipt = obj(original.response)
  if (receipt.schema_version !== 'workstation_control.rh_stopped_participant_recovery_receipt.v1'
      || receipt.operation_id !== request.operation_id || receipt.request_digest !== context.requestDigest
      || receipt.resulting_index_sha256 !== context.stopped.participantIndexSha256 || !same(receipt.original_pause, context.originalPause)
      || !same(receipt.execution_ids, Object.keys(context.stopped.state.executions).sort())) throw new Error('stopped_recovery_completed_receipt_changed')
  for (const execution of Object.values(context.stopped.state.executions)) {
    const selectedRoot = (request.held_rebind || familyRecovery(request)) && execution.request.instructionHierarchy && (Object.keys(execution.closedNativeCustodyRecovery ?? {}).length
      || Object.values(execution.nativeCodeModeCollections).some(head => head.resolution)) ? participantInstructionSourceRoot(execution.request, execution.role) : undefined
    await validateParticipantRecoveryReferences(execution, owned.operations, owned.results, selectedRoot)
  }
  if (request.held_rebind || familyRecovery(request)) {
    const { heldRebind, directionNoncommits } = await validateEffects(context)
    if (request.closed_retired_preflights?.failed_scheduler || request.contained_pending_outputs?.unloaded?.failed_scheduler || request.crashed_service?.pending_directions) {
      if (!same(receipt.uncommitted_direction_ids, directionNoncommits.map(original => original.operationId).sort())
          || (await owned.directions.readStoppedPendingIds()).length) throw new Error('stopped_recovery_original_direction_unsettled')
      for (const original of directionNoncommits) {
        const retained = await owned.directions.read(original.operationId)
        if (retained.state !== 'not_committed' || !same(retained.application,original.evidence)) throw new Error('stopped_recovery_original_direction_unsettled')
      }
    }
    if (request.held_rebind && !same(heldRebind, receipt.held_rebind)) throw new Error('stopped_recovery_held_rebind_receipt_changed')
  } else await containmentProof(request, Object.values(context.stopped.state.executions))
  return { ...base, status: 'completed', receipt_sha256: hash(JSON.stringify(receipt)), receipt }
}

const SAFE_CLOSED_PHASES = new Set(['completed', 'suspended', 'retired', 'failed', 'dispatch_prepared', 'dispatch_authorized'])

/** Strictly read-only verification that every retained participant execution and
 * helper already holds closed native custody, settled collections, zero pending
 * directions, and valid recovery references — used when a pre-admission failure
 * invalidated participant-quiescence.json without starting any native work. */
export async function verifyStoppedClosedCustody(value: unknown): Promise<JsonObject> {
  const request = obj(value, 'closed_custody_request')
  const expectedKeys = ['mission_id', 'participant_index_sha256', 'release_sha', 'runtime_dir', 'schema_version', 'selected_repo_root', 'workspace_root']
  if (request.schema_version !== 'workstation_control.rh_stopped_closed_custody_check.v1'
      || !same(Object.keys(request).sort(), expectedKeys)) {
    throw new Error('stopped_recovery_closed_custody_request_invalid')
  }
  const missionId = str(request.mission_id, 'mission_id')
  const releaseSha = str(request.release_sha, 'release_sha')
  if (!/^[a-f0-9]{40}$/.test(releaseSha)) throw new Error('stopped_recovery_release_sha_invalid')
  const workspaceRoot = str(request.workspace_root, 'workspace_root')
  const runtimeDir = str(request.runtime_dir, 'runtime_dir')
  const selectedRepoRoot = str(request.selected_repo_root, 'selected_repo_root')
  if (!path.isAbsolute(workspaceRoot) || !path.isAbsolute(runtimeDir) || !path.isAbsolute(selectedRepoRoot)) {
    throw new Error('stopped_recovery_path_invalid')
  }
  const expectedIndexSha = sha(request.participant_index_sha256)
  const quiescencePath = path.join(runtimeDir, 'participant-quiescence.json')
  const assertNoQuiescence = async () => {
    try {
      await fs.promises.lstat(quiescencePath)
      throw new Error('stopped_recovery_quiescence_present')
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
    }
  }
  await assertNoQuiescence()
  const owned = owners({ runtime_dir: runtimeDir, mission_id: missionId })
  const stopped = await owned.state.readStoppedRecoveryState()
  if (stopped.state.missionId !== missionId
      || stopped.participantIndexSha256 !== expectedIndexSha
      || stopped.state.materialCustodyFailures.some(item => obj(item).source !== 'retained_legacy_host_custody')) {
    throw new Error('stopped_recovery_mission_or_material_custody_changed')
  }
  const controlStatePath = path.join(runtimeDir, 'participant-control', 'state.json')
  const controlHandle = await fs.promises.open(controlStatePath, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0))
  let pauseCount = 0
  try {
    const stat = await controlHandle.stat()
    if (!stat.isFile() || stat.nlink !== 1 || stat.size <= 0 || stat.size > 16 * 1024 * 1024) {
      throw new Error('stopped_recovery_control_state_invalid')
    }
    const controlRaw = await controlHandle.readFile('utf8')
    const controlState = obj(JSON.parse(controlRaw), 'control_state')
    if (controlState.schema_version !== 1 || controlState.mission_id !== missionId
        || controlState.workspace_root !== workspaceRoot || !Array.isArray(controlState.pauses)) {
      throw new Error('stopped_recovery_control_state_invalid')
    }
    pauseCount = controlState.pauses.length
  } finally {
    await controlHandle.close()
  }
  let pendingDirections: string[] = []
  try {
    await fs.promises.lstat(path.join(runtimeDir, 'participant-directions'))
    pendingDirections = await owned.directions.readStoppedPendingIds()
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  if (pendingDirections.length !== 0) throw new Error('stopped_recovery_original_direction_unsettled')
  const executions = Object.values(stopped.state.executions)
  for (const execution of executions) {
    if (!SAFE_CLOSED_PHASES.has(execution.phase)) throw new Error('stopped_recovery_execution_not_quiescent')
    if (execution.pendingStoppedRecovery !== undefined) throw new Error('stopped_recovery_application_pending')
    for (const member of [execution, ...Object.values(execution.nativeHelpers ?? {})]) {
      if (member.nativeCustodyId !== null) {
        const closed = member.closedNativeCustodies[member.nativeCustodyId]
        if (!closed || closed.executionId !== execution.executionId
            || closed.nativeThreadId !== member.nativeThreadId || closed.custodyId !== member.nativeCustodyId) {
          throw new Error('stopped_recovery_open_native_custody')
        }
      }
      for (const head of Object.values(member.nativeCodeModeCollections)) {
        if (!isCollectionSettled(head)) throw new Error('stopped_recovery_collection_unsettled')
      }
    }
    await validateParticipantRecoveryReferences(execution, owned.operations, owned.results, selectedRepoRoot)
  }
  await assertNoQuiescence()
  const after = await owned.state.readStoppedRecoveryState()
  if (after.participantIndexSha256 !== expectedIndexSha) throw new Error('stopped_recovery_initial_index_changed')
  return {
    schema_version: 'workstation_control.rh_stopped_closed_custody_result.v1',
    status: 'closed_custody_verified',
    mission_id: missionId,
    release_sha: releaseSha,
    workspace_root: workspaceRoot,
    runtime_dir: runtimeDir,
    participant_index_sha256: expectedIndexSha,
    execution_count: executions.length,
    pause_count: pauseCount,
    participant_quiescence: null,
  }
}

/** Called by the Host before native recovery, not merely by the deployment
 * selector. Partial cross-owner publication is an admission barrier. */
export async function validateParticipantRecoveryReferences(execution: ParticipantExecutionRecord, operations: ParticipantOperationCustody,
  results: ParticipantResultCustody, selectedRepoRoot?: string): Promise<void> {
  const references: ParticipantRecoveryReference[] = [
    ...Object.values(execution.closedNativeCustodyRecovery ?? {}).map(value => value.recovery),
    ...[execution,...Object.values(execution.nativeHelpers ?? {})].flatMap(member =>
      Object.values(member.nativeCodeModeCollections).flatMap(head => head.resolution ? [head.resolution.recovery] : [])),
  ]
  await validateRecoveryReferences(execution,operations,results,selectedRepoRoot,references)
}

/** Read one original crash operation through the same verifier used at native admission. */
export async function readVerifiedCrashCalculationChecks(execution: ParticipantExecutionRecord, reference: ParticipantRecoveryReference,
  operations: ParticipantOperationCustody, results: ParticipantResultCustody, selectedRepoRoot?: string):
  Promise<{ missionId: string; checks: JsonObject[] }> {
  const recovered: Array<{ missionId: string; checks: JsonObject[] }> = []
  await validateRecoveryReferences(execution,operations,results,selectedRepoRoot,[reference],
    (missionId,checks)=>recovered.push({missionId,checks}))
  if (recovered.length !== 1) throw new Error('stopped_recovery_calculation_original_crash_missing')
  return recovered[0]!
}

/** Resolve an unavailable historical result against the completed, read-back child whose
 * certified custody included its registration. A later Session can share this thread. */
export async function readVerifiedMaterialRetirement(execution: ParticipantExecutionRecord, record: CalculationRecord,
  operations: ParticipantOperationCustody, results: ParticipantResultCustody, selectedRepoRoot?: string): Promise<CalculationDisposition|null> {
  const member = record.registeredBy.nativeThreadId === execution.nativeThreadId ? execution : execution.nativeHelpers?.[record.registeredBy.nativeThreadId]
  if (execution.executionId !== record.registeredBy.executionId || execution.participantId !== record.registeredBy.participantId
      || execution.workspaceRoot !== record.workspaceRoot || !member?.closedNativeCustodies[record.launchScope.custodyId]) return null
  const {observation: _currentObservation,...identity} = record
  const refs = Object.values(execution.closedNativeCustodyRecovery ?? {})
  for (const provenance of refs) {
    const ref = provenance.recovery, operation = await operations.read(ref.operationId,binding(execution))
    if (operation.requestDigest !== ref.requestDigest) throw new Error('stopped_recovery_execution_receipt_incomplete')
    // The prior child may have covered a registration from an older incarnation.
    // Its receipt indexes the exact calculations so ordinary closures need no evidence reload.
    const receipt = obj(operation.response)
    if (!Array.isArray(receipt.unavailable_calculations) || !receipt.unavailable_calculations.includes(record.plan.calculationId)) continue
    const matched: CalculationDisposition[] = []
    await validateRecoveryReferences(execution,operations,results,selectedRepoRoot,[ref],undefined,(verified,reported) => {
      if (verified.plan.calculationId !== record.plan.calculationId) return
      const {observation: _historicalObservation,...original} = verified
      if (!same(identity,original)) throw new Error('stopped_recovery_calculation_registration_changed')
      matched.push({...reported,state:'historical_terminal',reason:'historical_terminal_material_unavailable',materialIssue:reported.reason})
    })
    if (matched.length !== 1) throw new Error('stopped_recovery_unavailable_calculation_original_changed')
    return matched[0]!
  }
  return null
}

async function validateRecoveryReferences(execution: ParticipantExecutionRecord, operations: ParticipantOperationCustody,
  results: ParticipantResultCustody, selectedRepoRoot: string|undefined, references: ParticipantRecoveryReference[],
  onVerifiedCrash?: (missionId: string, checks: JsonObject[])=>void,
  onVerifiedUnavailable?: (record: CalculationRecord, outcome: CalculationDisposition)=>void): Promise<void> {
  if (execution.pendingStoppedRecovery !== undefined) throw new Error('stopped_recovery_application_pending')
  const visited = new Set<string>()
  for (const reference of references) {
    const key = participantDigest(reference)
    if (visited.has(key)) continue
    visited.add(key)
    const original = await operations.read(reference.operationId, binding(execution))
    if (original.state !== 'completed' || original.success !== true || original.requestDigest !== reference.requestDigest) throw new Error('stopped_recovery_execution_receipt_incomplete')
    const receipt = obj(original.response)
    if (receipt.schema_version !== 'workstation_control.rh_stopped_participant_execution_receipt.v1'
        || receipt.operation_id !== reference.operationId || receipt.request_digest !== reference.requestDigest
        || receipt.execution_id !== execution.executionId || receipt.native_thread_id !== execution.nativeThreadId
        || !same(receipt.recovery, reference) || receipt.participant_quiescence !== null) throw new Error('stopped_recovery_execution_receipt_incomplete')
    const request = obj(original.request), baseline = obj(request.baseline)
    const saved = baseline.request as ParticipantExecutionRecord['request']
    let comparable = execution.request
    if (saved.objective !== comparable.objective) {
      if (saved.mode !== 'goal' || comparable.mode !== 'goal' || baseline.role !== 'role1' || execution.role !== 'role1'
          || baseline.assignmentId !== null || execution.assignmentId !== null || baseline.responsibilityId !== execution.responsibilityId
          || execution.responsibilityId !== role1ResponsibilityId(str(request.mission_id))) throw new Error('stopped_recovery_original_request_changed')
      const correction = role1GoalCorrection(execution, saved.objective, comparable.objective)
      const originalGoal = await readOperationOrNull(operations, correction.id, binding(execution))
      if (originalGoal?.state !== 'completed' || originalGoal.success !== true || !same(originalGoal.request, correction.request)
          || originalGoal.response?.thread_id !== execution.nativeThreadId || originalGoal.response.status !== 'paused'
          || originalGoal.response.objective !== comparable.objective) throw new Error('stopped_recovery_original_request_changed')
      comparable = { ...comparable, objective: saved.objective }
    }
    let sameRequest = same(saved, comparable)
    if (!sameRequest && selectedRepoRoot !== undefined) {
      // Validate the historical A-to-B path-only change against saved B, not
      // newly selected release C whose current instructions may have changed.
      sameRequest = same(rebindParticipantInstructions(saved,
        baseline.role as ParticipantExecutionRecord['role'],
        participantInstructionSourceRoot(execution.request, execution.role)), comparable)
    }
    if (baseline.participantId !== execution.participantId || baseline.executionId !== execution.executionId
        || baseline.nativeThreadId !== execution.nativeThreadId || baseline.role !== execution.role || !sameRequest) throw new Error('stopped_recovery_original_request_changed')
    const retainedBinding = obj(request.master_binding)
    if (!same(Object.keys(retainedBinding).sort(), ['executionId', 'nativeThreadId', 'participantId'])) throw new Error('stopped_recovery_master_binding_invalid')
    const masterBinding: ParticipantBinding = { participantId: str(retainedBinding.participantId),
      executionId: str(retainedBinding.executionId), nativeThreadId: str(retainedBinding.nativeThreadId) }
    const master = await operations.read(str(request.master_operation_id), masterBinding)
    if (request.schema_version !== 'workstation_control.rh_stopped_participant_execution_request.v1'
        || master.state !== 'completed' || master.success !== true || master.requestDigest !== request.master_request_digest) {
      throw new Error('stopped_recovery_master_receipt_incomplete')
    }
    const masterReceipt = obj(master.response), masterRequest = parseRequest(master.request)
    if (masterReceipt.schema_version !== 'workstation_control.rh_stopped_participant_recovery_receipt.v1'
        || masterReceipt.operation_id !== masterRequest.operation_id || masterReceipt.request_digest !== master.requestDigest
        || masterReceipt.participant_quiescence !== null || !list(masterReceipt.recovered_execution_ids).includes(execution.executionId)
        || receipt.master_operation_id !== masterRequest.operation_id || receipt.master_request_digest !== master.requestDigest
        || request.mission_id !== masterRequest.mission_id) throw new Error('stopped_recovery_master_receipt_incomplete')
    if (reference.evidence.operationId !== reference.operationId + ':evidence') throw new Error('stopped_recovery_evidence_binding_changed')
    const proof = await results.readComplete(reference.evidence.handle, binding(execution), reference.evidence.payloadSha256)
    if (Buffer.byteLength(JSON.stringify(proof)) !== reference.evidence.totalBytes
        || proof.schema_version !== 'workstation_control.rh_stopped_participant_recovery_evidence.v1'
        || proof.master_operation_id !== masterRequest.operation_id || proof.master_request_digest !== master.requestDigest
        || proof.execution_id !== execution.executionId || !same(proof.original_pause, masterReceipt.original_pause)) throw new Error('stopped_recovery_evidence_binding_changed')
    const originals = list(proof.originals).map(value => obj(value))
    const closureProof = originals.filter(value => value.kind === (masterRequest.contained_pending_outputs ? 'held_family_after_pending_outputs' : masterRequest.contained_startup_failure ? 'held_family_after_startup_failure' : masterRequest.interrupted_output ? 'held_family_after_output_interruption' : masterRequest.held_restart ? 'held_restart_after_lost_session'
      : masterRequest.crashed_service ? 'lost_native_family_after_host_crash'
      : masterRequest.rebooted_parked ? 'held_native_family_after_guest_reboot' : familyRecovery(masterRequest)
      ? (masterRequest.unstarted_turn?.execution_id === execution.executionId ? 'closed_before_first_turn'
        : masterRequest.failed_command_family?.execution_id === execution.executionId ? 'failed_command_family'
        : masterRequest.contained_helper_command?.execution_id === execution.executionId ? 'contained_helper_command' : 'bound_peer_family')
      : 'external_physical_closure'))
    if (closureProof.length !== 1 || !same(closureProof[0]!.closed, receipt.closed)) throw new Error('stopped_recovery_closure_receipt_changed')
    // Original-operation custody canonicalizes object keys when it persists
    // the baseline. The held status predates that serialization and hashes the
    // exact JSON representations of tools and capabilities. The split-store
    // request retains those representations; reuse only these two components
    // after checking their full semantic equality. Keep the baseline's original
    // instruction text and release paths even after an allowed instruction
    // rebind. Neither an original receipt nor the current request is rewritten.
    const interruptedKeys = [execution,...Object.values(execution.nativeHelpers ?? {})].flatMap(member =>
      Object.entries(member.nativeCodeModeCollections).filter(([,head]) => head.resolution?.kind === 'interrupted_by_service_closure'
        && same(head.resolution.recovery,reference)).map(([key]) => key)).sort()
    if (!same(interruptedKeys,[...list(receipt.interrupted_collection_keys ?? [])].sort())
        || (interruptedKeys.length && !masterRequest.interrupted_output && !masterRequest.contained_pending_outputs)) throw new Error('stopped_recovery_interrupted_collection_receipt_changed')
    const retainedBaseline = baseline as unknown as ParticipantExecutionRecord
    if (!same(retainedBaseline.request.dynamicTools ?? [], execution.request.dynamicTools ?? [])
        || !same(retainedBaseline.request.selectedCapabilities ?? null, execution.request.selectedCapabilities ?? null)) {
      throw new Error('stopped_recovery_original_request_changed')
    }
    const snapshotBaseline: ParticipantExecutionRecord = { ...retainedBaseline,
      request: { ...retainedBaseline.request, dynamicTools: execution.request.dynamicTools,
        selectedCapabilities: execution.request.selectedCapabilities } }
    if (familyRecovery(masterRequest)) {
      const source = closureProof[0]!, custodyId = str(receipt.native_custody_id)
      if (!same(execution.closedNativeCustodies[custodyId], receipt.closed)
          || !same(execution.closedNativeCustodyRecovery?.[custodyId]?.recovery, reference)
          || originals.length !== 1 || !same(receipt.collection_keys, []) || !same(receipt.input_delivery_ids, [])) {
        throw new Error('stopped_recovery_bound_family_receipt_changed')
      }
      if (masterRequest.interrupted_output || masterRequest.contained_startup_failure || masterRequest.contained_pending_outputs) {
        await replayHeldServiceSource(masterRequest,snapshotBaseline,execution,source,receipt,reference,operations)
        const unavailable = selectedUnavailable(masterRequest,execution.executionId)
        if (!same(receipt.unavailable_calculations ?? [],unavailable.map(c=>c.calculation_id).sort())) throw new Error('stopped_recovery_unavailable_calculation_inventory_changed')
        if (onVerifiedUnavailable) for (const selected of unavailable) {
          const archived = list(source.calculations).map(v=>obj(v)).find(c=>c.calculation_id === selected.calculation_id)!
          const record = obj(archived.unavailable_registration) as unknown as CalculationRecord
          onVerifiedUnavailable(record,record.observation!)
        }
      } else if (masterRequest.held_restart) {
        const before = obj(source.before), after = obj(source.after), scope = obj(source.scope)
        const physical = verifyStoppedCommandScope(before,after,scope), family = heldRestartFamily(snapshotBaseline,before,after,physical)
        const work = obj(source.work), latest = latestLostSessionCustody(snapshotBaseline)
        const previous = snapshotBaseline.closedNativeCustodyRecovery?.[latest.custodyId]?.recovery
        if (!previous || !same(previous,work.prior) || !same(family.closed,source.closed) || !same(family.proof,source.proof)
            || !same(family.helpers,source.helpers) || !same(family.helpers,receipt.helper_closures)
            || family.helpers.some(h=>!same(execution.nativeHelpers?.[h.nativeThreadId]?.closedNativeCustodies[h.custodyId],h))) {
          throw new Error('stopped_recovery_held_restart_receipt_changed')
        }
        // Scientific registrations can advance after restart. Validate the
        // archived disposition against its immutable original crash receipt.
        const prior = await operations.read(previous.operationId,binding(execution)), saved = obj(prior.request)
        const priorBaseline = obj(saved.baseline), reported = priorCalculationReports(priorBaseline)
        const checked = list(work.calculations).map(v=>obj(v))
        if (prior.state !== 'completed' || prior.requestDigest !== previous.requestDigest || work.prior_master_operation_id !== saved.master_operation_id) {
          throw new Error('stopped_recovery_held_restart_calculation_inventory_changed')
        }
        const verifiedCache = new Map<string, { missionId: string; checks: JsonObject[] }>()
        if (reported !== null) {
          if (work.calculation_inventory_mode !== undefined
              || !same(reported.map(r=>r.calculation_id).sort(),checked.map(r=>r.calculation_id).sort())) {
            throw new Error('stopped_recovery_held_restart_calculation_inventory_changed')
          }
          const latestVerified = await readVerifiedCrashCalculationChecks(snapshotBaseline,previous,operations,results,selectedRepoRoot)
          verifiedCache.set(participantDigest(previous), latestVerified)
          for (const fact of checked) {
            sha(fact.registration_digest)
            const report = reported.find(r=>r.calculation_id === fact.calculation_id)!
            if (report.state === 'stopped' && fact.basis === 'prior_settled_calculation' && report.disposition === fact.prior_disposition) continue
            if (['historical_terminal', 'physically_closed', 'failed_without_receipt'].includes(String(report.state))
                && fact.basis === 'prior_settled_calculation' && fact.prior_state === report.state && report.disposition === fact.prior_disposition) continue
            await verifyHeldRestartLostCalculationFact(snapshotBaseline,fact,operations,results,selectedRepoRoot,verifiedCache)
          }
        } else {
          if (work.calculation_inventory_mode !== 'direct_stopped_records') {
            throw new Error('stopped_recovery_held_restart_calculation_inventory_changed')
          }
          await validateRecoveryReferences(snapshotBaseline,operations,results,selectedRepoRoot,[previous])
          const seenIds = new Set<string>()
          const custodyOwners = [snapshotBaseline, ...Object.values(snapshotBaseline.nativeHelpers ?? {})]
          for (const fact of checked) {
            const calcId = str(fact.calculation_id)
            if (seenIds.has(calcId)) throw new Error('stopped_recovery_held_restart_calculation_inventory_changed')
            seenIds.add(calcId)
            sha(fact.registration_digest)
            if (fact.basis === 'prior_settled_calculation') {
              if (!['stopped', 'historical_terminal', 'physically_closed', 'failed_without_receipt'].includes(String(fact.prior_state))
                  || !['completed', 'saved', 'unresolved'].includes(String(fact.prior_disposition))) {
                throw new Error('stopped_recovery_held_restart_calculation_material_changed')
              }
            } else if (fact.basis === 'verified_material_retirement') {
              if (fact.prior_state !== 'historical_terminal' || fact.prior_disposition !== 'unresolved') {
                throw new Error('stopped_recovery_held_restart_calculation_material_changed')
              }
            } else if (fact.basis === 'prior_closed_failed_without_receipt') {
              const cid = typeof fact.custody_id === 'string' && fact.custody_id.length > 0 ? fact.custody_id : null
              const hasNonLost = cid !== null && custodyOwners.some(member => {
                const closed = member.closedNativeCustodies[cid]
                return Boolean(closed && !closed.lostSession)
              })
              if (fact.prior_state !== 'failed_without_receipt' || fact.prior_disposition !== 'unresolved' || !hasNonLost) {
                throw new Error('stopped_recovery_held_restart_calculation_material_changed')
              }
            } else if (fact.basis === 'original_lost_session') {
              await verifyHeldRestartLostCalculationFact(snapshotBaseline,fact,operations,results,selectedRepoRoot,verifiedCache)
            } else {
              throw new Error('stopped_recovery_held_restart_calculation_material_changed')
            }
          }
        }
      } else if (masterRequest.crashed_service) {
        const physical = verifyStoppedCrashScope(obj(source.scope)), resume = obj(source.maintenance_resume)
        const calculationChecks = list(source.calculation_checks).map(v=>obj(v))
        const family = lostSessionFamily(snapshotBaseline,physical,list(source.quota_ids).map(v=>str(v)),calculationChecks,resume,
          { missionId: masterRequest.mission_id, retained: execution })
        const ids = list(obj(family.proof).uncertain_prior_presentations ?? [])
        if (ids.length || source.uncertain_presentation !== undefined) {
          const claim = obj(source.uncertain_presentation) as unknown as LostPresentation
          if (!same(ids,[claim.deliveryId]) || claim.executionId !== execution.executionId ||
              claim.participantId !== execution.participantId || claim.nativeThreadId !== execution.nativeThreadId) {
            throw new Error('stopped_recovery_crash_uncertain_presentation')
          }
          await owners(masterRequest).communications.preserveLostPresentation(claim,'read',reference)
        }
        if (physical.release_sha !== masterRequest.release_sha || resume.epoch_id !== execution.executionId || resume.thread_id !== execution.nativeThreadId
            || resume.maintenance_incarnation !== masterRequest.crashed_service.maintenance_incarnation
            || resume.maintenance_manifest_sha256 !== masterRequest.crashed_service.maintenance_manifest_sha256
            || resume.maintenance_invocation !== physical.maintenance_invocation || resume.original_invocation !== physical.original_invocation
            || !same(family.closed,source.closed) || !same(family.proof,source.proof) || !same(family.helpers,source.helpers)
            || !same(family.helpers,receipt.helper_closures)
            || family.helpers.some(closed=>!same(execution.nativeHelpers?.[closed.nativeThreadId]?.closedNativeCustodies[closed.custodyId],closed))) {
          throw new Error('stopped_recovery_crash_receipt_changed')
        }
        onVerifiedCrash?.(masterRequest.mission_id,calculationChecks)
      } else if (masterRequest.rebooted_parked) {
        const boot = obj(source.boot), shutdown = obj(source.shutdown)
        verifyRebootWitness(boot,shutdown,masterRequest,masterRequest.original_pause.operation_id,str(source.stop_updated_at))
        const family = heldFamilyAtReboot(snapshotBaseline,obj(source.parked),masterRequest.original_pause.operation_id,shutdown,boot)
        const checked = list(source.calculation_checks).map(x=>obj(x))
        if (source.stop_sha256 !== masterRequest.original_pause.operation_sha256 || boot.original_stop_sha256 !== source.stop_sha256 || !same(family.closed,source.closed)
            || !same(family.helpers,receipt.helper_closures) || !same(family.helpers,source.helpers)
            || !same(family.pending.map(r=>r.calculation_id),checked.map(r=>r.calculation_id))
            || checked.some((r,i)=>obj(r.value).state !== 'stopped' || obj(r.value).disposition !== 'completed'
              || !same(obj(r.value).target,family.pending[i]!.target))
            || family.helpers.some(h=>!same(execution.nativeHelpers?.[h.nativeThreadId]?.closedNativeCustodies[h.custodyId],h)))
          throw new Error('stopped_recovery_reboot_receipt_changed')
      } else if (masterRequest.unstarted_turn?.execution_id === execution.executionId) {
        const archived = obj(source.observation_coverage)
        sha(source.lifetime_sha256)
        if (!same(source.observations_ref, masterRequest.evidence.observations)
            || !same(execution.unstartedTurnFailure, reference) || execution.phase !== 'failed'
            || archived.scope !== 'complete_execution_lifetime' || archived.execution_id !== execution.executionId
            || archived.native_thread_id !== execution.nativeThreadId || list(source.native_start).length !== 3
            || !same(execution.formalGrant, baseline.formalGrant) || !same(execution.dispatchRequest, baseline.dispatchRequest)
            || execution.assignmentId !== baseline.assignmentId) throw new Error('stopped_recovery_unstarted_turn_receipt_changed')
      } else {
        const target = masterRequest.failed_command_family?.execution_id === execution.executionId ? masterRequest.failed_command_family : undefined
        const row = obj(source.held_status_execution), before = obj(source.before), after = obj(source.after)
        const contained = masterRequest.contained_helper_command?.execution_id === execution.executionId ? masterRequest.contained_helper_command : undefined
        const pause = containedFamilyPause(masterRequest, row, source.family_quota ? [source.family_quota] : [],snapshotBaseline)
        const family = contained
          ? containedHelperCommandFamily(snapshotBaseline, row, before, after, pause.id, contained,
              obj(source.original_command), verifyStoppedCommandScope(before, after, obj(source.service_scope)))
          : target ? failedCommandFamily(snapshotBaseline, row, before, after, masterRequest.original_pause.operation_id, target, obj(source.original_command))
          : unstartedPeerFamily(snapshotBaseline, row, before, after, pause.id,
              Boolean(masterRequest.closed_retired_preflights || masterRequest.failed_command_family || masterRequest.contained_helper_command),
              Boolean(masterRequest.closed_retired_preflights?.failed_scheduler), !!pause.quota)
        if (!same(family.closed, source.closed) || !same(family.proof, source.proof) || !same(family.helpers, source.helpers)
            || !same(receipt.helper_closures, family.helpers) || family.helpers.some(closed =>
              !same(execution.nativeHelpers?.[closed.nativeThreadId]?.closedNativeCustodies[closed.custodyId], closed))) {
          throw new Error('stopped_recovery_bound_family_receipt_changed')
        }
      }
      continue
    }
    const held = nativeSnapshot(snapshotBaseline, obj(closureProof[0]!.held_status_execution), masterRequest)
    if (held === null || !same(closureProof[0]!.held_native_snapshot, held.native)) throw new Error('stopped_recovery_closure_receipt_changed')
    const neededCollections = Object.entries(obj(baseline.nativeCodeModeCollections)).filter(([, head]) => obj(head).collected !== true).map(([key]) => key).sort()
    if (!same(neededCollections, [...list(receipt.collection_keys)].sort())
        || !same(neededCollections, originals.filter(value => value.kind === 'collection_not_admitted_terminal_preserved').map(value => value.collection_key).sort())) {
      throw new Error('stopped_recovery_collection_receipt_changed')
    }
    for (const [custody, closed] of Object.entries(execution.closedNativeCustodies)) {
      if (same(execution.closedNativeCustodyRecovery?.[custody]?.recovery ?? null, reference) && !same(receipt.closed, closed)) throw new Error('stopped_recovery_closure_receipt_changed')
    }
    for (const [key, head] of Object.entries(execution.nativeCodeModeCollections)) {
      if (head.resolution && same(head.resolution.recovery, reference)
          && (!isCollectionSettled(head) || !list(receipt.collection_keys).includes(key))) throw new Error('stopped_recovery_collection_receipt_changed')
      if (head.resolution && same(head.resolution.recovery, reference)) {
        const before = obj(obj(baseline.nativeCodeModeCollections)[key]), preserved = { ...head }
        delete preserved.resolution
        const terminal = originals.filter(value => value.kind === 'collection_not_admitted_terminal_preserved' && value.collection_key === key)
        if (head.resolution.kind !== 'not_admitted_terminal_preserved' || !same(before, preserved) || terminal.length !== 1
            || obj(obj(terminal[0]!.terminal).terminal_output).sha256 !== head.resolution.terminalResultSha256) throw new Error('stopped_recovery_collection_receipt_changed')
        const pending = await operations.read(head.resolution.originalOperationId, binding(execution))
        if (pending.state !== 'pending' || !same(pending, terminal[0]!.original_operation)) throw new Error('stopped_recovery_original_collection_changed')
      }
    }
    const communications = owners(masterRequest).communications
    const inputs = originals.filter(value => value.kind === 'prepare_not_admitted')
    if (!same(inputs.map(value => value.delivery_id).sort(), [...list(receipt.input_delivery_ids)].sort())
        || !same(inputs.map(value => value.delivery_id).sort(), [...list(held.native.uncertainInputs)].sort())) throw new Error('stopped_recovery_input_receipt_changed')
    for (const input of inputs) {
      const attempt = await communications.readStoppedPreparation(str(input.message_id), str(input.delivery_id), input.attempt_index as number)
      const originalAttempt = { ...attempt }; delete originalAttempt.reconciliation
      if (!same(originalAttempt, input.attempt) || !attempt.reconciliation || !same(attempt.reconciliation.recovery, reference)
          || attempt.reconciliation.reason !== 'native_prepare_not_admitted') throw new Error('stopped_recovery_input_receipt_changed')
    }
  }
}


