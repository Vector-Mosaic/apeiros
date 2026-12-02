import path from 'node:path'
import { isDeepStrictEqual } from 'node:util'
import { calculationPlanDigest, type CalculationRecord } from './participant-calculations.js'
import type { JsonObject } from './mission-bridge.js'
import type { ParticipantOperationCustody, ParticipantResultCustody } from './participant-results.js'
import type { ParticipantClosedNativeCustody, ParticipantExecutionRecord, ParticipantRecoveryReference } from './participant-state.js'
import { readVerifiedCrashCalculationChecks } from './participant-stopped-recovery.js'

export interface LostCalculationFile { path: string; bytes: number; sha256: string }
interface OriginalCalculation {
  calculationId: string
  custodyId: string
  registrationSha256: string
  recoveryEvidenceSha256: string
  operationId: string
  files: LostCalculationFile[]
  completedUnits: number
  totalUnits: number
}
export type LostCalculationProof = OriginalCalculation & (
  {outcome:'completed_by_receipt'; receipt:LostCalculationFile} |
  {outcome:'completed_by_verified_receipt_before_crash'; receipt:LostCalculationFile} |
  {outcome:'interrupted_with_partial_files'; progress:LostCalculationFile} |
  {outcome:'failed_without_receipt_before_crash'; receiptAbsent:true} |
  {outcome:'not_launched_before_crash'; receiptAbsent:true}
)

function check(value: unknown): asserts value {
  if (!value) throw new Error('stopped_recovery_calculation_registration_changed')
}
function object(value: unknown): JsonObject {
  check(value && typeof value==='object' && !Array.isArray(value)); return value as JsonObject
}
function sha(value: unknown): string {
  check(typeof value==='string' && /^[a-f0-9]{64}$/.test(value)); return value
}

function pin(value: unknown, workspace: string): LostCalculationFile {
  const file = object(value)
  check(typeof file.path==='string' && path.isAbsolute(file.path) && path.normalize(file.path)===file.path)
  const relative = path.relative(workspace,file.path)
  check(relative.length>0 && relative!=='..' && !relative.startsWith('..'+path.sep) && !path.isAbsolute(relative)
    && typeof file.bytes==='number' && Number.isSafeInteger(file.bytes) && file.bytes>=0)
  return {path:file.path,bytes:file.bytes,sha256:sha(file.sha256)}
}

/** Extract a calculation from its already authenticated child receipt by its complete immutable registration. */
export function matchLostCalculationProof(record: CalculationRecord, ref: ParticipantRecoveryReference,
  verified: {missionId:string;checks:JsonObject[]}): LostCalculationProof|null {
  const { plan,registeredBy,launchScope } = record
  check(verified.missionId===record.missionId)
  const matches = verified.checks.filter(row=>row.calculation_id===plan.calculationId)
  if (!matches.length) return null
  check(matches.length===1)
  const row = matches[0]!, scope = object(row.launch_scope)
  check(row.execution_id===registeredBy.executionId && row.participant_id===registeredBy.participantId
    && row.native_thread_id===registeredBy.nativeThreadId && row.workspace_root===record.workspaceRoot
    && row.registration_operation_id===record.registrationOperationId && row.registered_at===record.createdAt
    && row.source_identity===plan.source.identity && row.source_reference===plan.source.reference
    && row.receipt_path===plan.stateReceiptPath && ['supported','unverified'].includes(record.admission.state)
    && row.plan_sha256===record.admission.planDigest && calculationPlanDigest(plan)===record.admission.planDigest
    && scope.custodyId===launchScope.custodyId && scope.afterCommandSequence===launchScope.afterCommandSequence
    && record.retainedTerminal==null && row.original_managed_terminal===null
    && row.registration_sha256===object(row.registration).sha256)
  const base = {calculationId:plan.calculationId,custodyId:launchScope.custodyId,registrationSha256:sha(row.registration_sha256),
    recoveryEvidenceSha256:sha(ref.evidence.payloadSha256),operationId:ref.operationId}
  if (row.outcome==='failed_without_receipt_before_crash') {
    const obs = record.observation, native = obs?.nativeOutcome, res = native?.result
    check(record.stop===null && record.retainedTerminal===null && record.target!==null && obs!==null
      && isDeepStrictEqual(row.original_native_target,record.target)
      && isDeepStrictEqual(row.original_native_observation,obs)
      && row.receipt_absent===true && row.receipt_sha256==null
      && obs.state==='pending' && obs.reason==='calculation_workload_receipt_or_material_missing'
      && obs.disposition==='unresolved' && obs.receipt===null && obs.settlement?.descendantStatus==='settled'
      && native?.state==='completed' && native.custodyId===launchScope.custodyId
      && res?.exited===true && Number.isSafeInteger(res.exitCode) && Number(res.exitCode)>0
      && res.sourceCommandMatches===true && res.controlApplied===false
      && res.itemId===record.target.itemId && res.turnId===record.target.turnId && res.processId===record.target.processId)
    return {...base,files:[],completedUnits:0,totalUnits:0,outcome:'failed_without_receipt_before_crash',receiptAbsent:true}
  }
  if (row.outcome==='completed_by_verified_receipt_before_crash') {
    const obs = record.observation, native = obs?.nativeOutcome, res = native?.result
    check(record.stop===null && record.retainedTerminal===null && record.target!==null && obs!==null
      && isDeepStrictEqual(row.original_native_target,record.target)
      && isDeepStrictEqual(row.original_native_observation,obs)
      && obs.state==='pending' && obs.reason==='calculation_metadata_file_invalid'
      && obs.disposition==='unresolved' && obs.receipt===null && obs.settlement?.descendantStatus==='settled'
      && native?.state==='completed' && native.custodyId===launchScope.custodyId
      && res?.exited===true && res.exitCode===0
      && res.sourceCommandMatches===true && res.controlApplied===false
      && res.itemId===record.target.itemId && res.turnId===record.target.turnId && res.processId===record.target.processId
      && Array.isArray(row.files) && row.files.length>0
      && Number.isSafeInteger(row.completed_units) && Number.isSafeInteger(row.total_units)
      && Number(row.total_units)>0 && row.completed_units===row.total_units)
    const files = row.files.map(value=>pin(value,record.workspaceRoot))
    check(new Set(files.map(file=>file.path)).size===files.length)
    const receipt = pin(row.receipt,record.workspaceRoot)
    check(receipt.path===plan.stateReceiptPath && receipt.sha256===row.receipt_sha256 && row.receipt_exit_code===0)
    return {...base,files,completedUnits:Number(row.completed_units),totalUnits:Number(row.total_units),
      outcome:'completed_by_verified_receipt_before_crash',receipt}
  }
  if (row.outcome==='not_launched_before_crash') {
    check(record.stop===null && record.retainedTerminal===null && record.target===null && record.observation!==null
      && row.original_native_target===null && isDeepStrictEqual(row.original_native_observation,record.observation)
      && row.receipt_absent===true && row.receipt_sha256==null
      && record.observation.state==='not_launched' && record.observation.reason==='complete_held_interval_without_launch')
    return {...base,files:[],completedUnits:0,totalUnits:0,outcome:'not_launched_before_crash',receiptAbsent:true}
  }
  check(record.admission.state==='supported' && row.original_native_target===null && row.original_native_observation===null
    && Array.isArray(row.files) && row.files.length>0
    && Number.isSafeInteger(row.completed_units) && Number.isSafeInteger(row.total_units)
    && Number(row.completed_units)>=0 && Number(row.total_units)>=Number(row.completed_units) && Number(row.total_units)>0)
  const files = row.files.map(value=>pin(value,record.workspaceRoot))
  check(new Set(files.map(file=>file.path)).size===files.length)
  const result = {...base,files,completedUnits:Number(row.completed_units),totalUnits:Number(row.total_units)}
  if (row.outcome==='completed_by_receipt') {
    const receipt = pin(row.receipt,record.workspaceRoot)
    check(receipt.path===plan.stateReceiptPath && receipt.sha256===row.receipt_sha256 && row.receipt_exit_code===0
      && row.completed_units===row.total_units)
    return {...result,outcome:row.outcome,receipt}
  }
  check(row.outcome==='interrupted_with_partial_files' && row.receipt_sha256==null && Number(row.completed_units)<Number(row.total_units))
  const progress = pin(row.progress,record.workspaceRoot)
  check(progress.path===plan.progress.reference && progress.sha256===row.progress_sha256)
  return {...result,outcome:row.outcome,progress}
}

/** A later live Session may own the same thread. Resolve against the registered historical custody. */
export async function readLostCalculationProof(execution: ParticipantExecutionRecord, record: CalculationRecord,
  operations: ParticipantOperationCustody, results: ParticipantResultCustody, selectedRepoRoot?:string): Promise<LostCalculationProof|null> {
  const { registeredBy,launchScope } = record
  if (execution.executionId!==registeredBy.executionId || execution.participantId!==registeredBy.participantId
    || execution.workspaceRoot!==record.workspaceRoot) return null
  const member = registeredBy.nativeThreadId===execution.nativeThreadId ? execution : execution.nativeHelpers?.[registeredBy.nativeThreadId]
  const closed = member?.closedNativeCustodies[launchScope.custodyId]
  if (!closed?.lostSession) return null
  check(closed.lostSession.basis==='physical_process_exit' && closed.finalCommandSequence===null
    && closed.nativeThreadId===registeredBy.nativeThreadId && closed.executionId===execution.executionId && closed.custodyId===launchScope.custodyId)
  const effects = Object.values(execution.closedNativeCustodies).filter(root=>root.lostSession?.evidenceSha256===closed.lostSession!.evidenceSha256)
  check(effects.length===1)
  const provenance = execution.closedNativeCustodyRecovery?.[effects[0]!.custodyId]
  check(provenance?.kind==='external_containment_reconciled')
  const verified = await readVerifiedCrashCalculationChecks(execution,provenance.recovery,operations,results,selectedRepoRoot)
  return matchLostCalculationProof(record,provenance.recovery,verified)
}

/** An unbound registration is outside the process frontier only when the
 * original held counter equals its launch frontier in the same native Session. */
export function verifyUnlaunchedCalculation(record: CalculationRecord, report: JsonObject, missionId: string,
  execution: Pick<ParticipantExecutionRecord,'executionId'|'participantId'|'workspaceRoot'>,
  closures: readonly Omit<ParticipantClosedNativeCustody,'closedAt'>[]): void {
  const {launchScope, observation} = record
  const originals = closures.filter(c=>c.custodyId === launchScope.custodyId && c.nativeThreadId === record.registeredBy.nativeThreadId)
  const closed = originals[0], interval = observation?.heldInterval
  const last = record.scopeTransitions.at(-1)
  if (record.schemaVersion !== 'workstation_control.rh_calculation_custody.v1' || record.missionId !== missionId
      || record.admission.planDigest !== calculationPlanDigest(record.plan) || record.registeredBy.executionId !== execution.executionId
      || record.registeredBy.participantId !== execution.participantId || record.workspaceRoot !== execution.workspaceRoot
      || record.target !== null || record.stop !== null || record.retainedTerminal !== null
      || originals.length !== 1 || !closed || closed.executionId !== execution.executionId
      || !Number.isSafeInteger(launchScope.afterCommandSequence) || launchScope.afterCommandSequence < 0
      || closed.finalCommandSequence !== launchScope.afterCommandSequence
      || (last && !isDeepStrictEqual(last.current,launchScope))
      || (interval !== undefined && (interval.custodyId !== launchScope.custodyId
        || interval.throughCommandSequence !== closed.finalCommandSequence || !Number.isSafeInteger(interval.afterCommandSequence)
        || interval.afterCommandSequence < 0 || interval.afterCommandSequence > interval.throughCommandSequence))
      || report.state !== 'not_launched' || report.reason !== 'complete_held_interval_without_launch' || report.disposition !== 'unresolved'
      || report.target !== null || report.nativeOutcome !== null || report.receipt !== null || report.settlement !== null
      || !isDeepStrictEqual(report.files,[]) || !isDeepStrictEqual(report,{calculation_id:record.plan.calculationId,...observation})) {
    throw new Error('stopped_recovery_unlaunched_calculation_original_changed')
  }
}
