import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { TextDecoder } from 'node:util'

import type { ManagedParticipantCommandOperation, ManagedParticipantCommandOutcome } from '../../../packages/codex-thread-core/dist/index.js'
import { MissionBridgeError, type JsonObject, type ParticipantBinding } from './mission-bridge.js'
import { CalculationDeployment } from './participant-calculation-deployment.js'
import { memberRegistrations, ownedFollowup, ownedRefusal, trialSelector, type OwnedInterrupt } from './participant-owned-command.js'
import { calculationCount, calculationDesignAssessment, calculationDesignUsage, parseCalculationDesign,
  scaleUp, type CalculationDesign } from './participant-calculation-design.js'
import { ParticipantOperationCustody, type ParticipantOperationState } from './participant-results.js'
import type { LostCalculationProof } from './participant-stopped-calculation.js'
import type { ParticipantClosedNativeCustody } from './participant-state.js'
import { timeParticipantStage, type ParticipantTimings } from './participant-timing.js'

/** References preserve the actual owner and identity; registration does not
 * certify their scientific content or create copies of the referenced work. */
export interface CalculationMaterial { reference: string; identity: string }
export interface CalculationSavedBasis {
  executionId: string
  calculationId: string
  runToken: string
  sourceIdentity: string
  receiptDigest: string
  files: Array<{ path: string; size: number; identity: string }>
  progress: JsonObject
}
export interface CalculationTarget extends ParticipantBinding { turnId: string; itemId: string; processId: string }
export interface CalculationLaunchScope {
  custodyId: string
  afterCommandSequence: number
}
export interface CalculationLaunchInterval extends CalculationLaunchScope { throughCommandSequence: number }
export interface CalculationResumeMaterials {
  deliveryId: string
  recipientExecutionId: string
  files: Array<{ sourcePath: string; size: number; identity: string; path: string }>
}
export interface CalculationPlan {
  calculationId: string
  runToken: string
  purpose: string
  design?: CalculationDesign
  /** Finish an already launched finite local command during a provider-only hold. */
  quotaPolicy?: 'checkpoint' | 'finish_local'
  command: string
  cwd: string
  source: CalculationMaterial
  parameters: JsonObject
  inputs: CalculationMaterial[]
  resumeFrom?: CalculationSavedBasis | null
  resumeMaterials?: CalculationResumeMaterials | null
  progress: CalculationMaterial
  stop: { action: 'write' | 'interrupt'; chars?: string }
  qualification: {
    sourceIdentity: string
    evidence: CalculationMaterial[]
    stoppingMechanism: string
    resumptionMechanism: string
    repeatedWorkBound: string
    compatibility: string
  }
  stateReceiptPath: string
  resume: { owner: string; instructions: string; needed: CalculationMaterial[] }
}
export interface CalculationOriginal {
  target: CalculationTarget
  /** Exact supplied source, authenticated by the native original-command comparison.
   * Rendered/redacted ThreadItem.command is not this source. */
  command: string
  sourceCommandMatches: boolean | null
  cwd: string
}
export interface CalculationOwners {
  /** Existing stopped-recovery evidence for this exact registration, when present. */
  readLostCalculationProof?(record: CalculationRecord): Promise<LostCalculationProof | null>
  readHistoricalMaterial?(record: CalculationRecord): Promise<CalculationDisposition | null>
  /** Core checks current attributed control authority; Host closes admission
   * around registration. Supplied authority is never copied to a successor. */
  authorizeRegistration(caller: ParticipantBinding, action: CalculationPlan['stop']['action']): Promise<void>
  /** Actual existing source/qualification owner, not a projection of the
   * descriptor's assertions. It binds the admitted immutable launch material
   * and demonstrated stop/resume evidence to this complete exact plan. */
  readPlanSupport(caller: ParticipantBinding, plan: CalculationPlan): Promise<{
    state: 'supported' | 'unverified'; planDigest: string; evidence: JsonObject
  }>
  workspaceRoot(caller: ParticipantBinding): string
  captureLaunchScope(caller: ParticipantBinding): Promise<CalculationLaunchScope>
  /** Sole admitted launch call in the original family; the previous call has
   * drained and the original native command sequence has never advanced. */
  canRetryUnlaunched?(caller: ParticipantBinding, operationId: string, issued: CalculationLaunchScope): Promise<boolean>
  /** Complete means complete for this exact retained execution/run token,
   * not merely that an arbitrary page ended. Never use stdout as identity. */
  findOriginal(caller: ParticipantBinding, plan: CalculationPlan, scope: CalculationLaunchScope): Promise<{
    fresh: boolean; complete: boolean; matches: CalculationOriginal[]
    scopeUpdate?: { scope: CalculationLaunchScope; evidence: JsonObject }
    heldInterval?: CalculationLaunchInterval
  }>
  admissionHeld(caller: ParticipantBinding): Promise<boolean>
  /** Brief Host admission turn: refresh current control authority and the
   * original native hold, then publish this exact already-examined record. */
  publishRegistration(caller: ParticipantBinding, action: 'write' | 'interrupt', publish: () => Promise<void>,
    timings?: ParticipantTimings): Promise<void>
  authorizeDelivery(caller: ParticipantBinding, sourceExecutionId: string): Promise<void>
  publishDelivery(caller: ParticipantBinding, sourceExecutionId: string, publish: () => Promise<void>): Promise<void>
  control(target: CalculationTarget, operation: ManagedParticipantCommandOperation): Promise<ManagedParticipantCommandOutcome>
}
export interface CalculationStateReceipt {
  schemaVersion: 'workstation_control.rh_calculation_state.v1'
  calculationId: string
  runToken: string
  sourceIdentity: string
  parameters: JsonObject
  inputs: CalculationMaterial[]
  revision: number
  disposition: 'saved' | 'completed'
  exitCode: number
  progress: JsonObject
  /** The workload publishes these bytes durably before the terminal receipt.
   * Host verifies availability/identity metadata, not mathematical meaning. */
  files: Array<{ path: string; size: number; identity: string }>
  continuation: string | null
  /** Workload-authored actual resumption readback, not merely a new run of
   * the same program. Its mathematical suitability remains a judgment. */
  resumedFrom: CalculationSavedBasis | null
  resumedMaterials: CalculationResumeMaterials | null
}
export type CalculationNativeObservation = Omit<ManagedParticipantCommandOutcome, 'result'> & {
  result: (Omit<NonNullable<ManagedParticipantCommandOutcome['result']>, 'output'> & { outputOwner: 'original_native_operation' }) | null
}
function compactOutcome(outcome: ManagedParticipantCommandOutcome): CalculationNativeObservation {
  if (!outcome.result) return { ...outcome, result: null }
  const { output: _output, ...facts } = outcome.result
  return { ...outcome, result: { ...facts, outputOwner: 'original_native_operation' } }
}
export interface CalculationDisposition {
  state: 'pending' | 'continuing' | 'stopping' | 'stopped' | 'historical_terminal' | 'not_launched' | 'physically_closed' | 'failed_without_receipt'
  reason: string
  heldInterval?: CalculationLaunchInterval
  materialIssue?: string
  disposition: 'unresolved' | 'saved' | 'completed'
  target: CalculationTarget | null
  receipt: CalculationStateReceipt | null
  files: CalculationFilePin[]
  settlement: JsonObject | null
  nativeOutcome: CalculationNativeObservation | null
}
export interface CalculationFilePin { path: string; size: number; dev: number; ino: number; mtimeMs: number; ctimeMs: number; identity: string }
interface CalculationDelivery {
  schemaVersion: 'workstation_control.rh_calculation_delivery.v1'
  deliveryId: string
  originalOperationId: string
  recipient: ParticipantBinding
  workspaceRoot: string
  workspaceIdentity: { dev: number; ino: number }
  source: { executionId: string; calculationId: string; basis: CalculationSavedBasis }
  files: Array<{ source: CalculationFilePin; leaf: string; committedBytes: number; createOperationId: string | null;
    partial: CalculationFilePin | null; published: CalculationFilePin | null; partialReleased: boolean }>
  revision: number
  state: 'prepared' | 'receiving' | 'publishing' | 'completed'
  lastOperationId: string | null
  pending: null | { operationId: string; fileIndex: number; kind: 'copy'; offset: number; length: number; sha256: string }
    | { operationId: string; fileIndex: number; kind: 'publish' | 'release' }
  lastError: string | null
  activeMilliseconds: number
}
const DELIVERY_CHUNK_BYTES = 8 * 1024 * 1024
const DELIVERY_ADVANCE_BYTES = 64 * 1024 * 1024
export interface CalculationRecord {
  schemaVersion: 'workstation_control.rh_calculation_custody.v1'
  missionId: string
  registrationOperationId: string
  /** Last grant is recorded before returning its private instruction to native. */
  automaticLaunch?: { operationId: string; scope: CalculationLaunchScope }
  registeredBy: ParticipantBinding
  workspaceRoot: string
  plan: CalculationPlan
  launchScope: CalculationLaunchScope
  scopeTransitions: Array<{ previous: CalculationLaunchScope; current: CalculationLaunchScope; evidence: JsonObject }>
  target: CalculationTarget | null
  createdAt: string
  admission: { state: 'supported' | 'unverified'; planDigest: string; evidence: JsonObject }
  stop: null | {
    operation: ManagedParticipantCommandOperation
    pauseOperationIds: string[]
    attempted: boolean
    outcome: CalculationNativeObservation | null
    replacesUnappliedOwnedOperation?: string
  }
  observation: CalculationDisposition | null
  /** Latest readback can fail without destroying established material custody. */
  retainedTerminal: { receipt: CalculationStateReceipt; files: CalculationDisposition['files'] } | null
}
const RECORD_LIMIT = 1024 * 1024
const DESCRIPTOR_LIMIT = 64 * 1024
const RECEIPT_LIMIT = RECORD_LIMIT
const SCHEMA = 'workstation_control.rh_calculation_custody.v1' as const
const PROGRESS_SCHEMA = 'workstation_control.rh_calculation_progress.v1'
const FAILURE_CODES = ['input_invalid', 'dependency_mismatch', 'check_failed', 'arithmetic_overflow',
  'out_of_memory', 'memory_estimate_exceeds_available', 'storage_full', 'device_unavailable', 'interrupted', 'internal_error']
const CALCULATION_READ_FIELDS = ['action', 'execution_id', 'calculation_id'] as const
const LIST_FIELDS = ['action', 'execution_id'] as const
const COMMAND_LIST_FIELDS = [...LIST_FIELDS, 'native_thread_id'] as const
const COMMAND_FILTERS = ['process_id', 'custody_id'] as const
const LIST_GUIDANCE = 'Use list with an execution_id for registrations. To inspect active commands, supply the native_thread_id as well and optionally process_id or custody_id. For pages of retained code-mode output, use code_mode_list with execution_id and optional after/page_size.'

export class CalculationReadFieldError extends Error {
  constructor(readonly field: string, readonly code: string, message: string,
    private readonly required: readonly string[], private readonly listSelectors: JsonObject | null = {}) { super(message) }

  correction(executionId: string): JsonObject {
    const call = this.listSelectors === null
      ? { usage_call: { tool: 'rh_mission_calculation', arguments: { action: 'usage' } } }
      : { list_call: { tool: 'rh_mission_calculation', arguments: { action: 'list', execution_id: executionId, ...this.listSelectors } } }
    return { message: this.message, required: this.required, ...call }
  }
}

function selectedText(value: unknown): boolean {
  return typeof value === 'string' && value.trim() !== '' && !value.includes('\0')
}

/** Reject malformed inspections before looking up or authorizing a target. */
export function calculationReadFieldError(input: unknown): CalculationReadFieldError | null {
  if (input === null || typeof input !== 'object' || Array.isArray(input)) return null
  const request = input as JsonObject
  if (request.action === 'list') {
    const memberList = request.native_thread_id !== undefined || COMMAND_FILTERS.some(key => request[key] !== undefined)
    const required = memberList ? COMMAND_LIST_FIELDS : LIST_FIELDS
    const allowed: readonly string[] = memberList ? [...required, ...COMMAND_FILTERS] : required
    const invalid = allowed.find(key => key !== 'action' && (request[key] !== undefined || required.some(r => r === key)) && !selectedText(request[key]))
    const unexpected = Object.keys(request).find(key => !allowed.includes(key))
    if (!invalid && !unexpected) return null
    const field = invalid ?? unexpected!
    const selectors: JsonObject = {}
    for (const key of allowed) if (key !== 'action' && selectedText(request[key])) selectors[key] = request[key]
    // Show the caller's own registrations for an unscoped list. Never replace
    // a malformed supplied selector or discard a member/filter to offer a broader read.
    const canCorrect = !invalid || (invalid === 'execution_id' && request.execution_id === undefined && !memberList)
    const code = invalid ? `participant_calculation_${field}_required` : 'participant_calculation_fields_invalid'
    return new CalculationReadFieldError(field, code, LIST_GUIDANCE, required, canCorrect ? selectors : null)
  }
  if (request.action !== 'read') return null
  for (const field of ['execution_id', 'calculation_id'] as const) {
    if (!selectedText(request[field])) return new CalculationReadFieldError(field, `participant_calculation_${field}_required`,
      `Supply ${field} as a nonempty string. Use list with the registration's execution_id to find its plan.calculationId.`, CALCULATION_READ_FIELDS)
  }
  return null
}

function object(value: unknown): JsonObject {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error('calculation_object_required')
  return value as JsonObject
}
function string(value: unknown): string {
  if (typeof value !== 'string' || value.length === 0 || value.trim() !== value) throw new Error('calculation_string_required')
  return value
}
function keys(value: JsonObject, allowed: string[], required = allowed): void {
  if (Object.keys(value).some(key => !allowed.includes(key)) || required.some(key => !Object.hasOwn(value, key))) throw new Error('calculation_fields_invalid')
}
function canonical(value: unknown): string {
  if (value === null || typeof value === 'boolean' || typeof value === 'string') return JSON.stringify(value)
  if (typeof value === 'number' && Number.isFinite(value)) return JSON.stringify(value)
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']'
  const item = object(value)
  return '{' + Object.keys(item).sort().map(key => JSON.stringify(key) + ':' + canonical(item[key])).join(',') + '}'
}
function digest(value: unknown): string { return createHash('sha256').update(canonical(value)).digest('hex') }
export function calculationPlanDigest(plan: CalculationPlan): string { return digest(plan) }
/** One supported launch binding, not a required shell convention for ordinary
 * commands. The existing native tool executes this string in its own sandbox;
 * the Host neither runs it as root nor guesses a restart invocation. Binding
 * inline bytes does not prove undeclared/transitive files immutable or certify
 * the investigator's interpretation of their stop/resume demonstration. */
export function calculationInlineCommand(programText: string, plan: Pick<CalculationPlan,
  'calculationId' | 'runToken' | 'source' | 'parameters' | 'inputs' | 'progress' | 'stateReceiptPath' | 'resumeFrom' | 'resumeMaterials'>): string {
  if (typeof programText !== 'string' || programText.length === 0 || programText.includes('\u0000')) throw new Error('calculation_inline_source_invalid')
  const quote = (value: string): string => "'" + value.replaceAll("'", "'\"'\"'") + "'"
  const metadata = {
    calculationId: plan.calculationId, runToken: plan.runToken, sourceIdentity: plan.source.identity,
    parameters: plan.parameters, inputs: plan.inputs, progress: plan.progress,
    stateReceiptPath: plan.stateReceiptPath, resumeFrom: plan.resumeFrom ?? null, resumeMaterials: plan.resumeMaterials ?? null,
  }
  // Replace the caller's shell so its SIGINT disposition cannot mask the
  // workload's saved-state exit status. The retained program owns its children.
  return 'exec env RH_CALCULATION_STATE=' + quote(canonical(metadata)) + ' /bin/sh -c ' + quote(programText)
}
export interface CalculationDemonstrationReference {
  executionId: string
  operationId: string
  requestDigest: string
}
export interface CalculationDemonstrationWitness {
  reference: CalculationMaterial
  original: ParticipantOperationState
  command: CalculationOriginal | null
  terminal: { receipt: CalculationStateReceipt; files: CalculationDisposition['files'] } | null
}
export function parseCalculationDemonstrationReference(value: CalculationMaterial): CalculationDemonstrationReference {
  const match = /^participant-operation:([^#]+)#([^#]+)$/.exec(value.reference)
  const hash = /^sha256:([0-9a-f]{64})$/.exec(value.identity)
  if (!match || !hash) throw new Error('calculation_demonstration_reference_invalid')
  return { executionId: string(decodeURIComponent(match[1]!)), operationId: string(decodeURIComponent(match[2]!)), requestDigest: hash[1]! }
}
const INLINE_FIELDS = ['calculationId', 'runToken', 'sourceIdentity', 'parameters', 'inputs', 'progress', 'stateReceiptPath', 'resumeFrom', 'resumeMaterials']
const RECEIPT_FIELDS = ['schemaVersion', 'calculationId', 'runToken', 'sourceIdentity', 'parameters', 'inputs', 'revision',
  'disposition', 'exitCode', 'progress', 'files', 'continuation', 'resumedFrom', 'resumedMaterials']

function inlineMetadata(program: string, command: string): JsonObject | null {
  const quote = (value: string): string => "'" + value.replaceAll("'", "'\"'\"'") + "'"
  const prefix = 'exec env RH_CALCULATION_STATE='
  const suffix = ' /bin/sh -c ' + quote(program)
  if (!command.startsWith(prefix) || !command.endsWith(suffix)) return null
  const quoted = command.slice(prefix.length, command.length - suffix.length)
  if (!quoted.startsWith("'") || !quoted.endsWith("'")) return null
  const decoded = quoted.slice(1, -1).replaceAll("'\"'\"'", "'")
  if (quote(decoded) !== quoted) return null
  try {
    const metadata = object(JSON.parse(decoded))
    keys(metadata, INLINE_FIELDS)
    string(metadata.calculationId); string(metadata.runToken); string(metadata.sourceIdentity); string(metadata.stateReceiptPath)
    object(metadata.parameters); materials(metadata.inputs); material(metadata.progress)
    savedBasis(metadata.resumeFrom); resumeMaterials(metadata.resumeMaterials)
    return canonical(metadata) === decoded ? metadata : null
  } catch { return null }
}
// Find only the outer shell boundary. Both canonical arguments can contain
// literal apostrophes and /bin/sh text. This check never executes the source.
function inlineTrial(command: string): boolean {
  const prefix = "exec env RH_CALCULATION_STATE='"
  if (!command.startsWith(prefix) || !command.endsWith("'")) return false
  const escape = "'\"'\"'"
  const split = "' /bin/sh -c '"
  let end = command.indexOf("'", prefix.length)
  while (end >= 0 && command.startsWith(escape, end)) end = command.indexOf("'", end + escape.length)
  if (end < 0 || !command.startsWith(split, end)) return false
  const program = command.slice(end + split.length, -1).replaceAll(escape, "'")
  const metadata = inlineMetadata(program, command)
  return !!program && metadata?.sourceIdentity === 'sha256:' + createHash('sha256').update(program).digest('hex')
}
/** Pure join of actual Core artifact readback and exact Host original-operation
 * custody. It establishes those facts, never a general proof of checkpoint
 * semantics or completeness of a workload's declared dependencies. */
export function verifyCalculationPlanSupport(
  missionId: string, plan: CalculationPlan, materialReadback: JsonObject, witnesses: CalculationDemonstrationWitness[],
): Awaited<ReturnType<CalculationOwners['readPlanSupport']>> {
  const evidence: JsonObject = { materialReadback, investigatorAssessment: plan.qualification,
    claimScope: 'Exact retained inline bytes and declared immutable material availability, actual requested control and native terminal outcomes. Applicability, dependency completeness and semantic resumption remain investigator judgments.' }
  const unverified = (reason: string) => ({ state: 'unverified' as const, planDigest: digest(plan), evidence: { ...evidence, reason } })
  if (materialReadback.mission_id !== missionId || !Array.isArray(materialReadback.materials)) return unverified('material_owner_binding_unavailable')
  const rows = materialReadback.materials.map(object)
  const matchMaterial = (reference: CalculationMaterial): JsonObject | undefined => rows.find(row =>
    row.reference === reference.reference && row.requested_identity === reference.identity && row.state === 'bound' && row.actual_identity === reference.identity)
  const source = matchMaterial(plan.source)
  if (!source || typeof source.text !== 'string' || source.content_rehashed !== true) return unverified('inline_source_bytes_not_bound')
  if (plan.inputs.some(input => !matchMaterial(input)) || plan.resume.needed.some(input => !matchMaterial(input))) return unverified('needed_material_unavailable_or_unbound')
  if (calculationInlineCommand(source.text, plan) !== plan.command) return unverified('launch_does_not_bind_inline_program')
  const outcomes: Array<{ target: CalculationTarget; action: string; chars?: string; result: NonNullable<ManagedParticipantCommandOutcome['result']>; runToken: string;
    resumedFrom: CalculationSavedBasis | null; terminal: CalculationDemonstrationWitness['terminal'] }> = []
  for (const declared of plan.qualification.evidence) {
    let selected: CalculationDemonstrationReference
    try { selected = parseCalculationDemonstrationReference(declared) } catch { return unverified('demonstration_reference_unresolved') }
    const witness = witnesses.find(item => canonical(item.reference) === canonical(declared))
    if (!witness || !witness.command) return unverified('demonstration_original_unavailable')
    const original = witness.original
    if (original.state !== 'completed' || original.success === false || original.operationId !== selected.operationId ||
        original.binding.executionId !== selected.executionId || original.requestDigest !== selected.requestDigest) return unverified('demonstration_original_binding_changed')
    const request = object(original.request)
    const arguments_ = object(request.arguments)
    const selfTrial = trialSelector(arguments_)
    if (request.tool !== 'rh_mission_calculation' || (arguments_.plan !== undefined && !selfTrial) ||
        !['poll', 'write', 'interrupt'].includes(String(arguments_.action))) return unverified('demonstration_not_actual_command_control')
    const response = object(original.response)
    const actual = response as unknown as ManagedParticipantCommandOutcome
    const command = witness.command
    if (selfTrial && (response.trial_owned !== true || selfTrial.custody_id !== actual.custodyId ||
        selfTrial.execution_id !== original.binding.executionId || selfTrial.native_thread_id !== original.binding.nativeThreadId ||
        command.target.participantId !== original.binding.participantId || command.target.nativeThreadId !== original.binding.nativeThreadId ||
        actual.result?.controlApplied !== true)) return unverified('demonstration_trial_requester_changed')
    if (actual.state !== 'completed' || actual.operationId !== selected.operationId || !actual.result || actual.reason !== null ||
        ('error' in actual.result && actual.result.error !== null) ||
        actual.executionId !== arguments_.execution_id || actual.executionId !== command.target.executionId ||
        actual.result.itemId !== arguments_.item_id || actual.result.processId !== arguments_.process_id ||
        actual.result.itemId !== command.target.itemId || actual.result.processId !== command.target.processId ||
        actual.result.turnId !== command.target.turnId || arguments_.source_command !== command.command || command.sourceCommandMatches !== true ||
        actual.result.sourceCommandMatches !== true) return unverified('demonstration_command_binding_changed')
    const metadata = inlineMetadata(source.text, command.command)
    if (!metadata || metadata.sourceIdentity !== plan.source.identity) return unverified('demonstration_program_not_same_retained_source')
    if (canonical(object(metadata.parameters).calculationPackage ?? null) !== canonical(plan.parameters.calculationPackage ?? null)) {
      return unverified('demonstration_calculation_package_changed')
    }
    outcomes.push({ target: command.target, action: String(arguments_.action), chars: typeof arguments_.chars === 'string' ? arguments_.chars : undefined,
      result: actual.result, runToken: string(metadata.runToken), resumedFrom: savedBasis(metadata.resumeFrom), terminal: witness.terminal })
  }
  const stopped = outcomes.find(item => item.action === plan.stop.action && item.result.controlApplied &&
    (item.action !== 'write' || item.chars === plan.stop.chars) && outcomes.some(terminal =>
      canonical(terminal.target) === canonical(item.target) && terminal.result.exited && terminal.result.descendantStatus === 'settled' &&
      terminal.terminal?.receipt.disposition === 'saved'))
  const saved = stopped && outcomes.find(item => canonical(item.target) === canonical(stopped.target) && item.terminal?.receipt.disposition === 'saved')?.terminal
  const savedBasisValue = saved && stopped && calculationSavedBasis(saved.receipt, stopped.target.executionId)
  const resumed = stopped && outcomes.find(item => canonical(item.target) !== canonical(stopped.target) && item.runToken !== stopped.runToken &&
    item.result.exited && item.result.exitCode === 0 && item.result.descendantStatus === 'settled' && item.terminal?.receipt.disposition === 'completed' &&
    canonical(item.resumedFrom) === canonical(savedBasisValue) && canonical(item.terminal.receipt.resumedFrom) === canonical(savedBasisValue))
  if (!stopped || !resumed) return unverified('actual_stop_and_resumed_terminal_outcomes_not_available')
  evidence.demonstrations = witnesses.map(witness => ({ reference: witness.reference, originalOperationId: witness.original.operationId,
    originalBinding: witness.original.binding, requestDigest: witness.original.requestDigest,
    actualCommand: witness.command?.target ?? null, response: compactOutcome(witness.original.response as unknown as ManagedParticipantCommandOutcome),
    terminal: witness.terminal }))
  return { state: 'supported', planDigest: digest(plan), evidence }
}
function material(value: unknown): CalculationMaterial {
  const item = object(value)
  keys(item, ['reference', 'identity'])
  return { reference: string(item.reference), identity: string(item.identity) }
}
function materials(value: unknown): CalculationMaterial[] {
  if (!Array.isArray(value)) throw new Error('calculation_materials_required')
  return value.map(material)
}
function savedBasis(value: unknown): CalculationSavedBasis | null {
  if (value === null || value === undefined) return null
  const item = object(value)
  keys(item, ['executionId', 'calculationId', 'runToken', 'sourceIdentity', 'receiptDigest', 'files', 'progress'])
  if (!/^sha256:[0-9a-f]{64}$/.test(string(item.receiptDigest)) || !Array.isArray(item.files) || item.files.length === 0) throw new Error('calculation_saved_basis_invalid')
  const files = item.files.map(raw => {
    const file = object(raw); keys(file, ['path', 'size', 'identity'])
    if (!path.isAbsolute(string(file.path)) || !Number.isSafeInteger(file.size) || Number(file.size) < 0) throw new Error('calculation_saved_basis_file_invalid')
    return { path: file.path as string, size: file.size as number, identity: string(file.identity) }
  })
  return { executionId: string(item.executionId), calculationId: string(item.calculationId), runToken: string(item.runToken), sourceIdentity: string(item.sourceIdentity), receiptDigest: item.receiptDigest as string,
    files, progress: structuredClone(object(item.progress)) }
}
function resumeMaterials(value: unknown): CalculationResumeMaterials | null {
  if (value === null || value === undefined) return null
  const item = object(value)
  keys(item, ['deliveryId', 'recipientExecutionId', 'files'])
  if (!Array.isArray(item.files) || !item.files.length) throw new Error('calculation_resume_materials_invalid')
  const files = item.files.map(raw => {
    const file = object(raw); keys(file, ['sourcePath', 'size', 'identity', 'path'])
    if (!path.isAbsolute(string(file.sourcePath)) || !path.isAbsolute(string(file.path)) || !Number.isSafeInteger(file.size) || Number(file.size) < 0) throw new Error('calculation_resume_materials_invalid')
    return { sourcePath: file.sourcePath as string, size: file.size as number, identity: string(file.identity), path: file.path as string }
  })
  return { deliveryId: string(item.deliveryId), recipientExecutionId: string(item.recipientExecutionId), files }
}
function launchScope(value: unknown): CalculationLaunchScope {
  const item = object(value); keys(item, ['custodyId', 'afterCommandSequence'])
  if (!Number.isSafeInteger(item.afterCommandSequence) || Number(item.afterCommandSequence) < 0) throw new Error('calculation_launch_scope_invalid')
  return { custodyId: string(item.custodyId), afterCommandSequence: item.afterCommandSequence as number }
}
export function calculationSavedBasis(receipt: CalculationStateReceipt, executionId: string): CalculationSavedBasis {
  if (receipt.disposition !== 'saved') throw new Error('completed_calculation_has_no_resume_basis')
  return { executionId: string(executionId), calculationId: receipt.calculationId, runToken: receipt.runToken, sourceIdentity: receipt.sourceIdentity, receiptDigest: 'sha256:' + digest(receipt),
    files: structuredClone(receipt.files), progress: structuredClone(receipt.progress) }
}

/** Integer scaling of a measured layer, rounded up. Additional bytes
 * count simultaneous live layers and scratch, never a prediction of which
 * pages the OS will reclaim or a guarantee that a computation will fit. */
export function memoryProjection(plan: unknown, observed: JsonObject) {
  try {
    const request = object(plan)
    keys(request, ['memoryProjection'])
    const m = object(request.memoryProjection)
    keys(m, ['measuredEntries', 'measuredBytes', 'nextEntries', 'overlapBytes', 'residentBytes'])
    const count = (field: string) => calculationCount(m[field])
    const n = count('measuredEntries'), bytes = count('measuredBytes'), next = count('nextEntries')
    const overlap = count('overlapBytes'), resident = count('residentBytes')
    if (!n || !bytes || resident > overlap) throw new Error()
    const layer = scaleUp(bytes, next, n)
    const peak = layer + overlap
    const additional = peak - resident
    const available = observed.state === 'observed' ? observed.availableBytes : null
    return { projectedLayerBytes: String(layer), projectedPeakBytes: String(peak), additionalBytes: String(additional),
      exceedsObservedAvailable: typeof available === 'number' && Number.isSafeInteger(available) && available >= 0
        ? additional > BigInt(available) : null,
      basis: 'Your measured bytes scaled linearly by entries, rounded up, plus overlap. Subtract only overlapping pages already resident when estimating new demand. Reclaimable caches and competing work can make less available. No allocation or fit guarantee.' }
  } catch {
    throw new CalculationReadFieldError('plan', 'calculation_trial_invalid',
      'Provide only memoryProjection with positive measuredEntries and measuredBytes plus nextEntries, overlapBytes and residentBytes. Use nonnegative safe integers or decimal strings up to 256 digits. residentBytes is the part of overlapBytes already resident.',
      ['action', 'plan'], null)
  }
}

/** Format the two exact values a researcher needs *before* qualification.
 * No filesystem, command, registration, or evidence owner is available here.
 * The Host retains this inspection like other calculation usage calls. */
function formatCalculationTrial(value: unknown): JsonObject {
  const invalid = (message: string): never => {
    throw new CalculationReadFieldError('plan', 'calculation_trial_invalid', message, ['action', 'plan'], null)
  }
  try {
    const plan = object(value)
    if (Object.hasOwn(plan, 'trialResume')) {
      keys(plan, ['trialResume'])
      const trial = object(plan.trialResume)
      keys(trial, ['executionId', 'receipt'])
      const receipt = object(trial.receipt)
      keys(receipt, RECEIPT_FIELDS)
      if (receipt.schemaVersion !== 'workstation_control.rh_calculation_state.v1' ||
          receipt.disposition !== 'saved' || !Number.isSafeInteger(receipt.revision) || Number(receipt.revision) < 1 ||
          !Number.isSafeInteger(receipt.exitCode) || !Array.isArray(receipt.files) || !receipt.files.length ||
          Buffer.byteLength(canonical(receipt)) > RECEIPT_LIMIT) {
        return invalid('Supply the complete original saved state receipt and owning execution ID. A progress sample or completion cannot be resumed.')
      }
      string(receipt.continuation); materials(receipt.inputs); object(receipt.progress)
      const parameters = object(receipt.parameters)
      if (!/^sha256:[0-9a-f]{64}$/.test(string(receipt.sourceIdentity)) ||
          string(receipt.runToken).length < 16 || /\s/.test(string(receipt.runToken))) return invalid('Supply the original source digest and token.')
      // Other calculation owners can use opaque checkpoint identities.
      if (Object.hasOwn(parameters, 'calculationPackage') && (receipt.exitCode !== 75 ||
          receipt.files.some(file => !/^sha256:[0-9a-f]{64}$/.test(string(object(file).identity))))) {
        return invalid('The installed program saves with exit 75 and a sha256: identity for each file.')
      }
      const prior = savedBasis(receipt.resumedFrom)
      if (resumeMaterials(receipt.resumedMaterials) && !prior) return invalid('Delivery requires a saved predecessor.')
      const basis = calculationSavedBasis(receipt as unknown as CalculationStateReceipt, string(trial.executionId))
      return { resumeFrom: savedBasis(basis) }
    }
    keys(plan, ['trialCommand'])
    const trial = object(plan.trialCommand)
    keys(trial, ['program', 'metadata'])
    const data = object(trial.metadata)
    keys(data, INLINE_FIELDS)
    const program = trial.program
    if (typeof program !== 'string' || !program.length || program.includes('\0') || Buffer.byteLength(program) > DESCRIPTOR_LIMIT ||
        Buffer.from(program).toString() !== program ||
        'sha256:' + createHash('sha256').update(program).digest('hex') !== data.sourceIdentity) {
      return invalid('Match sourceIdentity to the exact UTF-8 inline program including whitespace. Use sha256: plus its lowercase digest.')
    }
    const runToken = string(data.runToken), progress = material(data.progress), stateReceiptPath = string(data.stateReceiptPath)
    if (runToken.length < 16 || /\s/.test(runToken) || !path.isAbsolute(stateReceiptPath) || stateReceiptPath.includes('\0') ||
        !path.isAbsolute(progress.reference) || progress.reference.includes('\0') || path.resolve(progress.reference) === path.resolve(stateReceiptPath)) {
      return invalid('Use a new token of at least 16 non-space characters and distinct fresh absolute progress and state receipt paths in the workspace.')
    }
    const prior = savedBasis(data.resumeFrom), delivery = resumeMaterials(data.resumeMaterials)
    if ((delivery && !prior) || (prior && (prior.runToken === runToken || prior.sourceIdentity !== data.sourceIdentity))) {
      return invalid('Resume from the same program under a fresh token. Delivery requires the saved basis.')
    }
    if (Buffer.byteLength(canonical(data)) + Buffer.byteLength(program) > DESCRIPTOR_LIMIT) {
      return invalid('Keep the program and metadata together within 64 KiB. Use retained material references for large inputs.')
    }
    const command = calculationInlineCommand(program, {
      calculationId: string(data.calculationId), runToken, source: { reference: 'trial', identity: string(data.sourceIdentity) },
      parameters: object(data.parameters), inputs: materials(data.inputs), progress, stateReceiptPath,
      resumeFrom: prior, resumeMaterials: delivery,
    })
    return { source_command: command }
  } catch (error) {
    if (error instanceof CalculationReadFieldError) throw error
    return invalid('Use exactly one trialCommand or trialResume as described by custody.inline_source_route.trial. No calculation was registered or launched.')
  }
}
function binding(value: unknown): ParticipantBinding {
  const item = object(value)
  keys(item, ['participantId', 'executionId', 'nativeThreadId'])
  return { participantId: string(item.participantId), executionId: string(item.executionId), nativeThreadId: string(item.nativeThreadId) }
}
function target(value: unknown): CalculationTarget {
  const item = object(value)
  keys(item, ['participantId', 'executionId', 'nativeThreadId', 'turnId', 'itemId', 'processId'])
  return {
    participantId: string(item.participantId), executionId: string(item.executionId), nativeThreadId: string(item.nativeThreadId),
    turnId: string(item.turnId), itemId: string(item.itemId), processId: string(item.processId),
  }
}
function sameBinding(left: ParticipantBinding, right: ParticipantBinding): boolean {
  return left.participantId === right.participantId && left.executionId === right.executionId && left.nativeThreadId === right.nativeThreadId
}
function inside(root: string, filename: string): boolean {
  const relative = path.relative(root, filename)
  return relative !== '' && relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative)
}
export function parseCalculationPlan(value: unknown): CalculationPlan {
  const item = object(value)
  const planFields = ['calculationId', 'runToken', 'purpose', 'command', 'cwd', 'source', 'parameters', 'inputs', 'progress', 'stop', 'qualification', 'stateReceiptPath', 'resume']
  keys(item, [...planFields, 'resumeFrom', 'resumeMaterials', 'quotaPolicy', 'design'], planFields)
  if (item.quotaPolicy !== undefined && item.quotaPolicy !== 'checkpoint' && item.quotaPolicy !== 'finish_local') {
    throw new Error('calculation_quota_policy_invalid')
  }
  const stop = object(item.stop)
  if (!['write', 'interrupt'].includes(String(stop.action))) throw new Error('calculation_stop_action_invalid')
  keys(stop, stop.action === 'write' ? ['action', 'chars'] : ['action'])
  if (stop.action === 'write' && (typeof stop.chars !== 'string' || stop.chars.length === 0)) throw new Error('calculation_stop_input_required')
  const qualification = object(item.qualification)
  keys(qualification, ['sourceIdentity', 'evidence', 'stoppingMechanism', 'resumptionMechanism', 'repeatedWorkBound', 'compatibility'])
  const resume = object(item.resume)
  keys(resume, ['owner', 'instructions', 'needed'])
  const source = material(item.source)
  const evidence = materials(qualification.evidence)
  if (!evidence.length || qualification.sourceIdentity !== source.identity) throw new Error('calculation_qualification_source_mismatch')
  const command = string(item.command)
  const runToken = string(item.runToken)
  if (runToken.length < 16 || /\s/.test(runToken) || !command.includes(runToken)) throw new Error('calculation_launch_token_required')
  const cwd = string(item.cwd)
  const stateReceiptPath = string(item.stateReceiptPath)
  if (!path.isAbsolute(cwd) || !path.isAbsolute(stateReceiptPath)) throw new Error('calculation_absolute_path_required')
  const plan: CalculationPlan = {
    calculationId: string(item.calculationId), runToken, purpose: string(item.purpose), command, cwd, source,
    ...(item.design !== undefined ? { design: parseCalculationDesign(item.design, DESCRIPTOR_LIMIT) } : {}),
    ...(item.quotaPolicy !== undefined ? { quotaPolicy: item.quotaPolicy } : {}),
    parameters: structuredClone(object(item.parameters)), inputs: materials(item.inputs), resumeFrom: savedBasis(item.resumeFrom), resumeMaterials: resumeMaterials(item.resumeMaterials), progress: material(item.progress),
    stop: stop.action === 'write' ? { action: 'write', chars: stop.chars as string } : { action: 'interrupt' },
    qualification: {
      sourceIdentity: source.identity, evidence, stoppingMechanism: string(qualification.stoppingMechanism),
      resumptionMechanism: string(qualification.resumptionMechanism), repeatedWorkBound: string(qualification.repeatedWorkBound),
      compatibility: string(qualification.compatibility),
    },
    stateReceiptPath, resume: { owner: string(resume.owner), instructions: string(resume.instructions), needed: materials(resume.needed) },
  }
  if (plan.resumeMaterials && !plan.resumeFrom) throw new Error('calculation_resume_materials_without_basis')
  if (Buffer.byteLength(canonical(plan)) > DESCRIPTOR_LIMIT) throw new Error('calculation_descriptor_too_large_use_material_references')
  return plan
}
// Only stable owner codes cross the participant boundary. An exception may otherwise contain
// command text, a private path, provider output or implementation details.
const registrationCodes = new Set([
  'calculation_design_invalid',
  'calculation_package_pin_invalid', 'calculation_package_unavailable', 'calculation_package_changed', 'calculation_resume_package_changed',
  'calculation_launch_support_required', 'calculation_launch_workspace_invalid',
  'participant_calculation_fields_invalid', 'calculation_object_required', 'calculation_string_required',
  'calculation_fields_invalid', 'calculation_materials_required', 'calculation_saved_basis_invalid',
  'calculation_saved_basis_file_invalid', 'calculation_resume_materials_invalid', 'calculation_stop_action_invalid',
  'calculation_stop_input_required', 'calculation_qualification_source_mismatch', 'calculation_launch_token_required', 'calculation_quota_policy_invalid',
  'calculation_absolute_path_required', 'calculation_resume_materials_without_basis', 'calculation_descriptor_too_large_use_material_references',
  'calculation_source_owner_unavailable', 'calculation_exact_inline_source_unavailable', 'calculation_inline_source_invalid',
  'calculation_registration_reused', 'calculation_receipt_outside_workspace', 'calculation_registration_requires_native_hold',
  'calculation_source_support_binding_changed', 'calculation_resume_materials_binding_changed',
  'calculation_resume_materials_required_for_current_workspace', 'calculation_delivery_incomplete', 'calculation_delivered_material_changed',
  'calculation_launch_scope_invalid', 'calculation_prelaunch_coverage_incomplete', 'calculation_registration_must_precede_launch',
  'calculation_launch_binding_reused', 'calculation_registration_original_owner_unavailable', 'calculation_registration_hold_not_current',
  'calculation_custody_not_private', 'calculation_execution_directory_invalid', 'calculation_custody_metadata_too_large',
  'participant_calculation_execution_not_retained', 'participant_calculation_native_member_not_retained',
  'participant_calculation_authorization_binding_changed', 'calculation_scope_native_owner_unavailable',
  'calculation_scope_admission_not_drained', 'calculation_scope_custody_changed',
])

export class CalculationRegistrationAttempt {
  constructor(readonly timings?: ParticipantTimings) {}

  stage: 'request' | 'native_admission' | 'inline_source' | 'plan_validation' | 'existing_registration'
    | 'authorization' | 'plan_support' | 'resume_materials' | 'launch_scope' | 'publication_admission'
    | 'publication' | 'native_hold_release' = 'request'
  effect: 'none' | 'unconfirmed' | 'registered' = 'none'
  supportIssue?: string

  failure(operationId: string, error: unknown): JsonObject {
    let code = 'calculation_registration_check_failed'
    if (error instanceof MissionBridgeError && error.ownerErrors.some(row => row !== null && typeof row === 'object'
        && (row as JsonObject).code === 'mission_organization_permission_denied')) code = 'mission_organization_permission_denied'
    else if (error instanceof Error && registrationCodes.has(error.message)) code = error.message
    return {
      status: { none: 'rejected', registered: 'registered_with_error', unconfirmed: 'not_confirmed' }[this.effect], operation_id: operationId,
      stage: this.stage, registration_effect: this.effect, error: { code },
      ...(code === 'calculation_design_invalid' ? {
        guidance: 'Check custody.design under action=usage and preview only plan={design:{...}} before submitting.',
      } : {}),
      ...(code === 'calculation_launch_support_required' ? { support_issue: this.supportIssue,
        guidance: 'Supply the exact source, inputs and applicable stop/resume demonstration for this workload, then retry.' } : {}),
      ...(code === 'calculation_launch_token_required' ? {
        guidance: 'Use a runToken of at least 16 characters without whitespace. An explicit command must contain that exact token. Omit command to have the Host derive it from bound inline source.',
      } : {}),
      owner_read: { tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: operationId } } },
      meaning: this.effect === 'none' ? 'This call did not publish a calculation registration.'
        : this.effect === 'registered' ? 'The registration exists. Subsequent handling failed. Read the original operation and registration before acting.'
        : 'Publication may have occurred. Read the original operation and exact calculation record; match registrationOperationId before relying on it. Do not repeat the effect.',
    }
  }
}

function pending(reason: string, actual: CalculationTarget | null = null): CalculationDisposition {
  return { state: 'pending', reason, disposition: 'unresolved', target: actual, receipt: null, files: [], settlement: null, nativeOutcome: null }
}

function materialIssue(error: unknown): string {
  if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') return 'calculation_workload_receipt_or_material_missing'
  return error instanceof Error ? error.message : 'calculation_state_readback_failed'
}

function isUnavailableMaterial(issue: string): boolean {
  return typeof issue === 'string' && (issue.startsWith('ENOENT:') || ['calculation_workload_receipt_or_material_missing',
    'calculation_saved_file_unavailable', 'calculation_saved_material_changed'].includes(issue))
}

function hasSettledOriginal(record: CalculationRecord, outcome: CalculationDisposition): boolean {
  const target = outcome.target, native = outcome.nativeOutcome, result = native?.result
  return outcome.settlement?.source === 'original_native_command_owner' && outcome.settlement.descendantStatus === 'settled'
    && target !== null && record.target !== null && sameBinding(target, record.registeredBy)
    && canonical(target) === canonical(record.target)
    && native?.state === 'completed' && native.executionId === target.executionId && native.custodyId === record.launchScope.custodyId
    && result?.snapshotMode === 'current' && result.error === null && result.sourceCommandMatches === true
    && result.turnId === target.turnId && result.itemId === target.itemId && result.processId === target.processId
    && result.exited === true && Number.isSafeInteger(result.exitCode) && result.descendantStatus === 'settled'
}

function closedTerminalCommand(record: CalculationRecord, closed: Required<CalculationCommandCensus>) {
  const target = record.target
  if (!target || closed.custodyId !== record.launchScope.custodyId || closed.executionId !== target.executionId
      || closed.nativeThreadId !== target.nativeThreadId || closed.finalCommandSequence === null
      || closed.finalCommandSequence <= record.launchScope.afterCommandSequence) return null
  const matches = closed.commands.filter(command => command.itemId === target.itemId)
  const command = matches[0]
  if (matches.length !== 1 || !command || command.turnId !== target.turnId || command.processId !== target.processId
      || !['completed', 'failed'].includes(command.status) || command.descendantStatus !== 'settled'
      || !Number.isSafeInteger(command.exitCode)) return null
  return command
}

/** Bind an original workload completion to its independently closed native command.
 * The stopped owner retains this registration and can replay it after the workspace changes. */
export function verifyRetainedCompletedCalculation(record: CalculationRecord, closed: Required<CalculationCommandCensus>): void {
  const { observation, retainedTerminal, plan } = record
  if (record.schemaVersion !== SCHEMA || record.stop !== null || record.admission.planDigest !== calculationPlanDigest(plan)
      || !['supported', 'unverified'].includes(record.admission.state) || !retainedTerminal || !record.target
      || !observation || observation.state !== 'stopped' || observation.disposition !== 'completed'
      || observation.reason !== 'terminal_workload_state_retained' || !hasSettledOriginal(record, observation)) {
    throw new Error('stopped_calculation_original_completion_unconfirmed')
  }
  const native = observation.nativeOutcome!, result = native.result!, command = closedTerminalCommand(record, closed)
  if (!command || !Number.isSafeInteger(closed.finalCommandSequence)
      || !Number.isSafeInteger(record.launchScope.afterCommandSequence) || record.launchScope.afterCommandSequence < 0
      || typeof native.operationId !== 'string' || !native.operationId.length || native.reason !== null
      || result.controlApplied !== false || result.outputOwner !== 'original_native_operation' || result.exitCode !== command.exitCode) {
    throw new Error('stopped_calculation_original_command_unconfirmed')
  }
  const { receipt, files } = retainedTerminal
  if (canonical(observation.receipt) !== canonical(receipt) || canonical(observation.files) !== canonical(files)
      || receipt.schemaVersion !== 'workstation_control.rh_calculation_state.v1' || receipt.disposition !== 'completed'
      || receipt.continuation !== null || receipt.exitCode !== command.exitCode || (plan.quotaPolicy === 'finish_local' && command.exitCode !== 0)
      || receipt.calculationId !== plan.calculationId || receipt.runToken !== plan.runToken || receipt.sourceIdentity !== plan.source.identity
      || canonical(receipt.parameters) !== canonical(plan.parameters) || canonical(receipt.inputs) !== canonical(plan.inputs)
      || canonical(receipt.resumedFrom) !== canonical(plan.resumeFrom ?? null) || canonical(receipt.resumedMaterials) !== canonical(plan.resumeMaterials ?? null)
      || !Number.isSafeInteger(receipt.revision) || receipt.revision < 1 || !files.length || receipt.files.length !== files.length
      || new Set(files.map(file => file.path)).size !== files.length || !files.every((pin, index) => {
        const file = receipt.files[index]!
        return file.path === pin.path && path.isAbsolute(pin.path) && path.normalize(pin.path) === pin.path && inside(record.workspaceRoot, pin.path)
          && file.identity === pin.identity && /^sha256:[0-9a-f]{64}$/.test(pin.identity) && file.size === pin.size
          && Number.isSafeInteger(pin.size) && pin.size >= 0 && Number.isSafeInteger(pin.dev) && Number.isSafeInteger(pin.ino) && pin.ino > 0
          && Number.isFinite(pin.mtimeMs) && Number.isFinite(pin.ctimeMs)
      })) throw new Error('stopped_calculation_original_material_unconfirmed')
}

/** The original computation has ended, although its result still cannot be relied on. */
export function hasUnverifiedLocalExit(record: CalculationRecord, outcome: CalculationDisposition): boolean {
  return record.plan.quotaPolicy === 'finish_local' && record.admission.state === 'supported' && record.stop === null
    && outcome.state === 'pending' && outcome.disposition === 'unresolved' && outcome.receipt === null
    && hasSettledOriginal(record, outcome)
}

type CalculationCommandCensus = Pick<ParticipantClosedNativeCustody, 'executionId' | 'nativeThreadId' | 'custodyId'> & {
  commands: Readonly<ParticipantClosedNativeCustody['commands']>
  finalCommandSequence?: number | null
}

/** Match the durable failure independently of later file availability. */
export function matchesFailedCalculationExit(record: CalculationRecord, outcome: CalculationDisposition,
  original: CalculationCommandCensus): boolean {
  const target = record.target, native = outcome.nativeOutcome, result = native?.result
  if (record.schemaVersion !== SCHEMA || !target || !hasUnverifiedLocalExit(record, outcome) || record.retainedTerminal !== null || outcome.files.length
      || outcome.reason !== 'calculation_workload_receipt_or_material_missing' || native?.reason !== null || !native.operationId
      || !result || result.exitCode === null || result.exitCode <= 0 || result.controlApplied !== false
      || result.outputOwner !== 'original_native_operation' || record.admission.planDigest !== calculationPlanDigest(record.plan)
      || original.executionId !== target.executionId || original.nativeThreadId !== target.nativeThreadId
      || original.custodyId !== record.launchScope.custodyId) return false
  if ('finalCommandSequence' in original && (original.finalCommandSequence == null || !Number.isSafeInteger(original.finalCommandSequence)
      || original.finalCommandSequence <= record.launchScope.afterCommandSequence)) return false
  const matched = original.commands.filter(command => command.itemId === target.itemId)
  const command = matched[0]
  return matched.length === 1 && command !== undefined && command.turnId === target.turnId && command.processId === target.processId
    && command.status === 'failed' && command.exitCode === result.exitCode && command.descendantStatus === 'settled'
}

async function isReceiptAbsentOnDisk(record: CalculationRecord): Promise<boolean> {
  // An existing receipt naming missing material is a different outcome. A missing
  // workspace, a symlink, a non-directory ancestor or a failed directory read
  // cannot prove the leaf was absent. Missing subdirectories inside an existing
  // canonical workspace prove the receipt leaf was never written.
  const workspace = record.workspaceRoot, receipt = record.plan.stateReceiptPath, parent = path.dirname(receipt)
  if (!path.isAbsolute(workspace) || path.resolve(workspace) !== workspace
      || path.resolve(receipt) !== receipt || !inside(workspace, receipt)) return false
  let cur = parent
  let missingChild: string | null = null
  while (cur === workspace || inside(workspace, cur)) {
    let stat: fs.Stats
    try { stat = await fs.promises.lstat(cur) }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT' || cur === workspace) return false
      missingChild = cur
      cur = path.dirname(cur)
      continue
    }
    if (stat.isSymbolicLink() || !stat.isDirectory()) return false
    try { if (await fs.promises.realpath(cur) !== cur) return false } catch { return false }
    try { await fs.promises.lstat(missingChild ?? receipt); return false }
    catch (error) { return (error as NodeJS.ErrnoException).code === 'ENOENT' }
  }
  return false
}

/** Physical park evidence for a naturally failed registration. Its scientific disposition remains unresolved. */
export async function isFailedCalculationWithoutReceipt(record: CalculationRecord, outcome: CalculationDisposition,
  original: CalculationCommandCensus): Promise<boolean> {
  if (!matchesFailedCalculationExit(record, outcome, original)) return false
  return isReceiptAbsentOnDisk(record)
}

/** Describe what was observed. A nonzero exit alone cannot establish a
 * timeout, a resource limit or a negative mathematical result. */
async function executionFacts(record: CalculationRecord): Promise<JsonObject> {
  const observation = record.observation
  if (!observation) return { state: 'unobserved', result: 'unresolved' }
  const facts = { state: observation.state, result: observation.disposition }
  if (!hasSettledOriginal(record, observation)) {
    return { ...facts, nativeExit: 'unconfirmed', ...(observation.reason === 'calculation_tree_unestablished'
      ? { descendants: 'unestablished' } : {}) }
  }
  const native = observation.nativeOutcome!
  const result = native.result!
  const exit = { ...facts, nativeExit: 'settled', exitCode: result.exitCode, operationId: native.operationId,
    outputBytes: result.totalOutputBytes, omittedOutputBytes: result.omittedOutputBytes }
  if (observation.receipt || record.retainedTerminal) return exit
  const missing = observation.reason === 'calculation_workload_receipt_or_material_missing'
  const issue = missing && await isReceiptAbsentOnDisk(record) ? 'receipt_absent'
    : missing ? 'receipt_or_material_unavailable'
    : observation.reason === 'calculation_workload_receipt_invalid_json' ? 'invalid_receipt_json'
    : observation.reason === 'calculation_receipt_exit_mismatch' || observation.reason === 'calculation_nonzero_completion_exit'
      ? 'receipt_exit_mismatch' : 'result_unverified'
  return { ...exit, issue, nativeExit: result.exitCode === 0 ? 'zero_without_verified_result' : 'nonzero_without_verified_result' }
}

function progressFacts(raw: unknown, plan: CalculationPlan, sharedMemory: JsonObject): JsonObject {
  const value = object(raw)
  const required = ['schemaVersion', 'calculationId', 'runToken', 'sourceIdentity', 'unit', 'completed', 'total', 'elapsedSeconds']
  keys(value, [...required, 'initialCompleted', 'failureCode', 'layer'], required)
  if (value.schemaVersion !== PROGRESS_SCHEMA || value.calculationId !== plan.calculationId
      || value.runToken !== plan.runToken || value.sourceIdentity !== plan.source.identity) return { state: 'binding_mismatch' }
  const { unit, completed, total, elapsedSeconds, failureCode } = value
  const initialCompleted = value.initialCompleted ?? (plan.resumeFrom ? null : 0)
  if (typeof unit !== 'string' || !/^[a-zA-Z][a-zA-Z0-9._-]{0,63}$/.test(unit)
      || typeof completed !== 'number' || !Number.isSafeInteger(completed) || completed < 0
      || typeof total !== 'number' || !Number.isSafeInteger(total) || total < completed || total <= 0
      || typeof elapsedSeconds !== 'number' || !Number.isFinite(elapsedSeconds) || elapsedSeconds < 0
      || (initialCompleted !== null && (typeof initialCompleted !== 'number' || !Number.isSafeInteger(initialCompleted)
        || initialCompleted < 0 || initialCompleted > completed))
      || (failureCode !== undefined && (typeof failureCode !== 'string' || !FAILURE_CODES.includes(failureCode)))) {
    return { state: 'invalid' }
  }
  // Use only work done in the timed invocation. A predecessor's saved units
  // cannot inflate a successor's throughput.
  const rate = initialCompleted !== null && elapsedSeconds > 0 ? (completed - initialCompleted) / elapsedSeconds : 0
  const ratePerSecond = Number.isFinite(rate) && rate > 0 ? rate : null
  const eta = ratePerSecond === null ? NaN : (total - completed) / ratePerSecond
  let layer: JsonObject | undefined
  if (value.layer !== undefined) {
    const { bytesTouched, outputBytes, ...measured } = object(value.layer)
    const next = memoryProjection({ memoryProjection: measured }, failureCode || completed === total ? {} : sharedMemory)
    layer = { ...measured, next,
      ...(bytesTouched !== undefined ? { bytesTouched: String(calculationCount(bytesTouched)) } : {}),
      ...(outputBytes !== undefined ? { outputBytes: String(calculationCount(outputBytes)) } : {}) }
  }
  return { state: 'reported', unit, completed, total, initialCompleted, elapsedSeconds, ratePerSecond,
    estimatedRemainingSecondsAtSample: Number.isFinite(eta) && !failureCode ? eta : null,
    ...(layer ? { layer } : {}),
    ...(failureCode ? { failureCode } : {}) }
}

/** Current material availability is separate from a previously verified terminal.
 * A checkpoint requested by this pause still has to deliver its own usable state. */
export function isPriorTerminalMaterialUnavailable(record: CalculationRecord, outcome: CalculationDisposition, currentPauseId: string): boolean {
  const retained = record.retainedTerminal, issue = outcome.materialIssue ?? outcome.reason
  if (!retained || !currentPauseId || record.stop?.pauseOperationIds.includes(currentPauseId)
      || (outcome.state !== 'pending' && outcome.state !== 'historical_terminal') || outcome.disposition !== 'unresolved'
      || outcome.receipt !== null || outcome.files.length !== 0 || !hasSettledOriginal(record, outcome)) return false
  const receipt = retained.receipt
  return isUnavailableMaterial(issue)
    && receipt.calculationId === record.plan.calculationId && receipt.runToken === record.plan.runToken
    && receipt.sourceIdentity === record.plan.source.identity && receipt.exitCode === outcome.nativeOutcome!.result!.exitCode
    && retained.files.length > 0 && receipt.files.length === retained.files.length
    && receipt.files.every((file,i) => file.path === retained.files[i]!.path && file.size === retained.files[i]!.size
      && file.identity === retained.files[i]!.identity)
}

function unavailableTerminal(record: CalculationRecord, prior: CalculationDisposition, error: unknown, pauseId?: string): CalculationDisposition {
  const issue = materialIssue(error)
  const outcome = { ...pending(issue, record.target), nativeOutcome: prior.nativeOutcome, settlement: prior.settlement }
  return pauseId && isPriorTerminalMaterialUnavailable(record, outcome, pauseId)
    ? { ...outcome, state: 'historical_terminal', reason: 'historical_terminal_material_unavailable', materialIssue: issue }
    : outcome
}

function availableTerminal(prior: CalculationDisposition, actual: NonNullable<CalculationRecord['retainedTerminal']>,
  reason = 'terminal_workload_state_retained'): CalculationDisposition {
  const { materialIssue: _previousIssue, ...original } = prior
  return { ...original, state: 'stopped', reason, disposition: actual.receipt.disposition, receipt: actual.receipt, files: actual.files }
}
/** Compact per-calculation custody under the existing exclusive Host lock.
 * No scientific Store copies, background service, arbitrary scripts or hidden
 * cancellation fallback. A plan is single-use and never mutates into a retry. */
export class ParticipantCalculations {
  private readonly tails = new Map<string, Promise<void>>()
  private readonly deliveryOperations: ParticipantOperationCustody
  private readonly deployment: CalculationDeployment
  constructor(readonly options: { directory: string; missionId: string; owners: CalculationOwners; deployment?: CalculationDeployment; writerActivity?: () => JsonObject }) {
    if (!path.isAbsolute(options.directory)) throw new Error('calculation_directory_invalid')
    string(options.missionId)
    this.deliveryOperations = new ParticipantOperationCustody(path.join(options.directory, 'delivery-operations'))
    this.deployment = options.deployment ?? new CalculationDeployment()
  }
  private locked<T>(id: string, action: () => Promise<T>): Promise<T> {
    const result = (this.tails.get(id) ?? Promise.resolve()).then(action)
    const tail = result.then(() => undefined, () => undefined)
    this.tails.set(id, tail)
    void tail.then(() => { if (this.tails.get(id) === tail) this.tails.delete(id) })
    return result
  }
  private filename(executionId: string, id: string): string {
    return path.join(this.options.directory, digest(executionId), digest(id) + '.json')
  }
  private async directory(create = true): Promise<void> {
    if (create) await fs.promises.mkdir(this.options.directory, { recursive: true, mode: 0o700 })
    let current = this.options.directory
    while (true) {
      const stat = await fs.promises.lstat(current)
      if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('calculation_custody_directory_invalid')
      if (current === this.options.directory && process.platform !== 'win32' &&
          ((stat.mode & 0o077) !== 0 || (process.geteuid && stat.uid !== process.geteuid()))) throw new Error('calculation_custody_not_private')
      const parent = path.dirname(current)
      if (parent === current) break
      current = parent
    }
  }
  private async syncDirectory(directory: string): Promise<void> {
    if (process.platform === 'win32') return
    const file = await fs.promises.open(directory, fs.constants.O_RDONLY | fs.constants.O_DIRECTORY)
    try { await file.sync() } finally { await file.close() }
  }
  private async writePrivate(executionId: string, filename: string, value: unknown, registration?: CalculationRegistrationAttempt): Promise<void> {
    await this.directory()
    const executionDirectory = path.dirname(filename)
    if (executionDirectory !== path.join(this.options.directory, digest(executionId))) throw new Error('calculation_private_path_invalid')
    let created = true
    await fs.promises.mkdir(executionDirectory, { mode: 0o700 }).catch(error => { if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error; created = false })
    const directoryStat = await fs.promises.lstat(executionDirectory)
    if (!directoryStat.isDirectory() || directoryStat.isSymbolicLink() ||
        (process.platform !== 'win32' && ((directoryStat.mode & 0o077) !== 0 || (process.geteuid && directoryStat.uid !== process.geteuid())))) throw new Error('calculation_execution_directory_invalid')
    if (created) await this.syncDirectory(this.options.directory)
    const temporary = filename + '.' + randomUUID() + '.tmp'
    const bytes = canonical(value) + '\n'
    if (Buffer.byteLength(bytes) > RECORD_LIMIT) throw new Error('calculation_custody_metadata_too_large')
    const file = await fs.promises.open(temporary, 'wx', 0o600)
    try { await file.writeFile(bytes, 'utf8'); await file.sync() } finally { await file.close() }
    if (registration) registration.effect = 'unconfirmed'
    await fs.promises.rename(temporary, filename)
    await this.syncDirectory(executionDirectory)
    if (registration) registration.effect = 'registered'
    // No in-memory publication cache: an uncertain rename is reconciled by
    // reading the actual original record before another action.
  }
  private async write(record: CalculationRecord, registration?: CalculationRegistrationAttempt): Promise<void> {
    await this.writePrivate(record.registeredBy.executionId, this.filename(record.registeredBy.executionId, record.plan.calculationId), record, registration)
  }
  private async readJson(filename: string, limit: number, privateFile: boolean, confinementRoot?: string): Promise<unknown> {
    const file = await fs.promises.open(filename, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0) | (fs.constants.O_NONBLOCK ?? 0))
    try {
      if (confinementRoot) {
        // Linux is the execution platform. Resolve the opened descriptor, not
        // an earlier pathname lookup vulnerable to changed parent components.
        if (process.platform !== 'linux') throw new Error('calculation_confined_read_requires_linux_owner')
        const openedPath = await fs.promises.realpath('/proc/self/fd/' + file.fd)
        if (!inside(confinementRoot, openedPath) || openedPath !== filename) throw new Error('calculation_opened_file_outside_workspace')
      }
      const before = await file.stat()
      if (!before.isFile() || before.nlink !== 1 || before.size > limit ||
          (privateFile && process.platform !== 'win32' && (before.mode & 0o077) !== 0)) throw new Error('calculation_metadata_file_invalid')
      const buffer = Buffer.alloc(Math.min(limit + 1, before.size + 1))
      let received = 0
      while (received < buffer.length) {
        const part = await file.read(buffer, received, buffer.length - received, received)
        if (part.bytesRead === 0) break
        received += part.bytesRead
      }
      if (received > limit) throw new Error('calculation_metadata_too_large')
      const bytes = new TextDecoder('utf-8', { fatal: true }).decode(buffer.subarray(0, received))
      const after = await file.stat()
      if (before.size !== after.size || before.mtimeMs !== after.mtimeMs || before.ctimeMs !== after.ctimeMs ||
          before.size !== Buffer.byteLength(bytes)) throw new Error('calculation_metadata_changed_during_read')
      return JSON.parse(bytes)
    } finally { await file.close() }
  }
  async read(executionId: string, calculationId: string): Promise<CalculationRecord | null> {
    return this.readRegistered(executionId, calculationId, true)
  }
  private async readRegistered(executionId: string, calculationId: string, createDirectory: boolean): Promise<CalculationRecord | null> {
    await this.directory(createDirectory)
    let raw: unknown
    try { raw = await this.readJson(this.filename(executionId, calculationId), RECORD_LIMIT, true, createDirectory ? undefined : this.options.directory) }
    catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null; throw error }
    const record = object(raw) as unknown as CalculationRecord
    if (record.schemaVersion !== SCHEMA || record.missionId !== this.options.missionId ||
        record.plan.calculationId !== calculationId || record.registeredBy.executionId !== executionId) throw new Error('calculation_custody_binding_changed')
    parseCalculationPlan(record.plan)
    launchScope(record.launchScope)
    binding(record.registeredBy)
    if (!path.isAbsolute(record.workspaceRoot)) throw new Error('calculation_workspace_invalid')
    if (record.target !== null && !sameBinding(target(record.target), record.registeredBy)) throw new Error('calculation_original_execution_changed')
    if (record.admission.planDigest !== digest(record.plan)) throw new Error('calculation_admitted_plan_changed')
    if (record.automaticLaunch !== undefined) {
      string(record.automaticLaunch.operationId)
      launchScope(record.automaticLaunch.scope)
    }
    return record
  }
  async register(operationId: string, caller: ParticipantBinding, value: unknown,
    attempt = new CalculationRegistrationAttempt()): Promise<CalculationRecord> {
    return (await this.prepareRegistration(operationId, caller, value, attempt, false)).record
  }

  async requestLaunch(operationId: string, caller: ParticipantBinding, value: unknown,
    attempt = new CalculationRegistrationAttempt()): Promise<JsonObject> {
    const { record, created } = await this.prepareRegistration(operationId, caller, value, attempt, true)
    const { calculationId, runToken, command, cwd } = record.plan
    const identity = { calculation_id: calculationId, run_token: runToken, execution_id: caller.executionId,
      registration_operation_id: record.registrationOperationId }
    const dispatch = { ...identity, status: 'launch_requested',
      managed_calculation_launch: { command, cwd, calculation_id: calculationId, run_token: runToken } }
    if (created) return dispatch
    // A new native call can retry after losing the first reply. Recover the
    // original process even when it completed before either caller saw it.
    return this.locked(caller.executionId, async () => {
      const current = await this.read(caller.executionId, calculationId)
      if (!current?.automaticLaunch) throw new Error('calculation_custody_binding_changed')
      const issue = current.target ? null : (await this.bind(current)).issue
      if (issue === 'original_launch_not_observed' && !current.stop && !current.retainedTerminal
          && current.automaticLaunch.operationId !== operationId
          && await this.options.owners.canRetryUnlaunched?.(caller, operationId, current.automaticLaunch.scope)) {
        // A recovered, already-issued dispatch retains its original custody. Only a
        // new dispatch needs the executable package to still match this plan.
        await this.deployment.checkPackage(current.plan.parameters)
        current.automaticLaunch.operationId = operationId
        await this.options.owners.publishRegistration(caller, current.plan.stop.action, () => this.write(current), attempt.timings)
        return dispatch
      }
      if (issue) return { ...identity, status: 'launch_unconfirmed', reason: issue,
        guidance: 'Read this calculation again to collect its original launch. Repeating this request preserves the same run.' }
      return { ...identity, status: 'existing_launch', target: current.target }
    })
  }

  private async prepareRegistration(operationId: string, caller: ParticipantBinding, value: unknown,
    attempt: CalculationRegistrationAttempt, automatic: boolean): Promise<{ record: CalculationRecord; created: boolean }> {
    attempt.stage = 'plan_validation'
    string(operationId)
    binding(caller)
    const plan = parseCalculationPlan(value)
    return this.locked(caller.executionId, async () => {
      attempt.stage = 'existing_registration'
      const previous = await this.read(caller.executionId, plan.calculationId)
      // Stored plans without this field used checkpoint. Preserve their original
      // admission digest on replay; resolve the new default before qualifying a new plan.
      if (!previous || previous.plan.quotaPolicy !== undefined) plan.quotaPolicy ??= 'finish_local'
      if (previous) {
        if (automatic !== (previous.automaticLaunch !== undefined) || (!automatic && previous.registrationOperationId !== operationId)
            || !sameBinding(previous.registeredBy, caller) ||
            canonical(previous.plan) !== canonical(plan)) throw new Error('calculation_registration_reused')
        attempt.effect = 'registered'
        return { record: previous, created: false }
      }
      attempt.stage = 'authorization'
      const workspaceRoot = this.options.owners.workspaceRoot(caller)
      if (!path.isAbsolute(workspaceRoot) || !inside(workspaceRoot, plan.stateReceiptPath)) throw new Error('calculation_receipt_outside_workspace')
      if (automatic && plan.cwd !== workspaceRoot && !inside(workspaceRoot, plan.cwd)) throw new Error('calculation_launch_workspace_invalid')
      await this.options.owners.authorizeRegistration(caller, plan.stop.action)
      if (!(await this.options.owners.admissionHeld(caller))) throw new Error('calculation_registration_requires_native_hold')
      attempt.stage = 'plan_support'
      await this.deployment.checkPackage(plan.parameters)
      const admission = await timeParticipantStage(attempt.timings, 'calculation_support', () =>
        this.options.owners.readPlanSupport(caller, plan))
      if (!['supported', 'unverified'].includes(admission.state) || admission.planDigest !== digest(plan)) throw new Error('calculation_source_support_binding_changed')
      if (plan.resumeFrom) {
        attempt.stage = 'resume_materials'
        const prior = await this.read(plan.resumeFrom.executionId, plan.resumeFrom.calculationId)
        if (prior && canonical(prior.plan.parameters.calculationPackage ?? null) !== canonical(plan.parameters.calculationPackage ?? null)) {
          throw new Error('calculation_resume_package_changed')
        }
        if (!prior?.retainedTerminal || prior.retainedTerminal.receipt.disposition !== 'saved' ||
            canonical(calculationSavedBasis(prior.retainedTerminal.receipt, prior.registeredBy.executionId)) !== canonical(plan.resumeFrom)) {
          admission.state = 'unverified'
          admission.evidence = { ...admission.evidence, continuationLimit: 'saved_basis_not_owned_or_changed' }
        } else if (plan.resumeMaterials) {
          const delivery = await this.deliveryRecord(caller, plan.resumeMaterials.deliveryId)
          await this.options.owners.authorizeDelivery(caller, delivery.source.executionId)
          if (canonical(delivery.source.basis) !== canonical(plan.resumeFrom) || canonical(this.deliveryMap(delivery)) !== canonical(plan.resumeMaterials)) throw new Error('calculation_resume_materials_binding_changed')
          await this.validateDelivered(delivery)
        } else {
          if (prior.workspaceRoot !== workspaceRoot) throw new Error('calculation_resume_materials_required_for_current_workspace')
          await this.receipt(prior)
        }
      }
      if (automatic && admission.state !== 'supported') {
        attempt.stage = 'plan_support'
        const issue = admission.evidence.continuationLimit ?? admission.evidence.reason
        if (typeof issue === 'string' && /^[a-z][a-z0-9_]{0,100}$/.test(issue)) attempt.supportIssue = issue
        throw new Error('calculation_launch_support_required')
      }
      attempt.stage = 'launch_scope'
      const scope = launchScope(await this.options.owners.captureLaunchScope(caller))
      const launched = await this.options.owners.findOriginal(caller, plan, scope)
      if (!launched.fresh || !launched.complete) throw new Error('calculation_prelaunch_coverage_incomplete')
      if (launched.matches.length !== 0) throw new Error('calculation_registration_must_precede_launch')
      // A token cannot acquire a second meaning in the same execution.
      for (const existing of await this.listForExecution(caller.executionId)) {
        if (existing.plan.runToken === plan.runToken || existing.plan.stateReceiptPath === plan.stateReceiptPath) throw new Error('calculation_launch_binding_reused')
      }
      const record: CalculationRecord = { schemaVersion: SCHEMA, missionId: this.options.missionId,
        registrationOperationId: operationId, ...(automatic ? { automaticLaunch: { operationId, scope } } : {}),
        registeredBy: structuredClone(caller), workspaceRoot, plan, launchScope: scope, scopeTransitions: [],
        target: null, createdAt: new Date().toISOString(), admission: structuredClone(admission),
        stop: null, observation: null, retainedTerminal: null }
      attempt.stage = 'publication_admission'
      await this.options.owners.publishRegistration(caller, plan.stop.action, async () => {
        attempt.stage = 'publication'
        await this.write(record, attempt)
      }, attempt.timings)
      return { record, created: true }
    })
  }
  async listForExecution(executionId: string, createDirectory = true): Promise<CalculationRecord[]> {
    await this.directory(createDirectory)
    const directory = path.join(this.options.directory, digest(string(executionId)))
    const records: CalculationRecord[] = []
    let names: string[]
    try {
      const stat = await fs.promises.lstat(directory)
      if (!stat.isDirectory() || stat.isSymbolicLink() || (process.platform !== 'win32' && ((stat.mode & 0o077) !== 0
          || (process.geteuid && stat.uid !== process.geteuid())))) throw new Error('calculation_execution_directory_invalid')
      names = await fs.promises.readdir(directory)
    }
    catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return []; throw error }
    for (const filename of names) {
      if (!/^[0-9a-f]{64}\.json$/.test(filename)) continue
      const raw = object(await this.readJson(path.join(directory, filename), RECORD_LIMIT, true, createDirectory ? undefined : directory)) as unknown as CalculationRecord
      const record = await this.readRegistered(executionId, string(raw.plan?.calculationId), createDirectory)
      if (!record || this.filename(executionId, record.plan.calculationId) !== path.join(directory, filename)) throw new Error('calculation_index_binding_invalid')
      records.push(record)
    }
    return records
  }
  /** Prepare or inspect an exact live selector only when requested. Do not
   * scan registration history on the ordinary command or writer paths. */
  async memberCommands(member: ParticipantBinding, custodyId: string, commands: CalculationTarget[]) {
    return memberRegistrations(this.options.owners, commands.length ? await this.listForExecution(member.executionId) : [],
      member, custodyId, commands)
  }

  /** The same execution lock protects registration, its eventual binding and
   * this decision. The native owner independently checks the still-live tool
   * and exact Session. A control receipt is not a checkpoint or terminal exit. */
  async interruptOwned(target: CalculationTarget, custodyId: string, calculationId: string | undefined,
    operationId: string, requester: OwnedInterrupt['requester'], stillCurrent: () => boolean, trialSource?: string): Promise<JsonObject> {
    return this.locked(target.executionId, async () => {
      const { nativeThreadId, participantId, executionId, itemId, processId } = target
      const rejected = (reason: string) => ownedRefusal(operationId, reason)
      if (!stillCurrent()) return rejected('calculation_owned_control_no_longer_current')
      if (trialSource !== undefined && (requester.threadId !== nativeThreadId || requester.custodyId !== custodyId ||
          calculationId !== undefined || !inlineTrial(trialSource))) return rejected('calculation_trial_source_or_launcher_invalid')
      const row = (await this.memberCommands({ nativeThreadId, participantId, executionId }, custodyId, [target])).get(itemId)!
      if (row.issue) return rejected(row.issue)
      const record = row.record
      if (record?.plan.calculationId !== calculationId) return rejected('calculation_registration_selector_mismatch')
      const operation: OwnedInterrupt = { action: 'interruptOwned', operationId, requester, custodyId, itemId, processId,
        ...(record ? { expectedSourceCommand: record.plan.command } : trialSource === undefined ? {} : { expectedSourceCommand: trialSource }) }
      if (record) {
        const { issue } = await this.bind(record)
        if (issue || record.launchScope.custodyId !== custodyId || canonical(record.target) !== canonical(target)) {
          return rejected('calculation_owned_target_unconfirmed')
        }
        if (!stillCurrent()) return rejected('calculation_owned_control_no_longer_current')
        // Persist the one exact original before dispatch. An administrative
        // pause can reconcile it, but may never replay a stale live request.
        record.stop = { operation, pauseOperationIds: [], attempted: true, outcome: null }
        await this.write(record)
      }
      if (!stillCurrent()) {
        if (record) { record.stop = null; await this.write(record) }
        return rejected('calculation_owned_control_no_longer_current')
      }
      const followup = ownedFollowup({ execution_id: executionId, custody_id: custodyId, native_thread_id: nativeThreadId,
        item_id: itemId, process_id: processId, calculation_id: calculationId }, operationId)
      try {
        const outcome = await this.options.owners.control(target, operation)
        if (outcome.operationId !== operationId || outcome.executionId !== executionId || outcome.custodyId !== custodyId ||
            (outcome.result && (outcome.result.itemId !== itemId || outcome.result.turnId !== target.turnId ||
              outcome.result.processId !== processId))) throw new Error('calculation_owned_control_outcome_changed')
        if (record) {
          this.exactOutcome(record, operationId, outcome)
          record.stop!.outcome = compactOutcome(outcome)
          await this.write(record)
        }
        if (trialSource !== undefined) {
          const applied = outcome.state === 'completed' && outcome.reason === null &&
            outcome.result?.controlApplied === true && outcome.result.sourceCommandMatches === true
          return { ...outcome, trial_owned: applied, followup: { ...followup,
            poll: { ...object(followup.poll), source_command: trialSource } } }
        }
        return { ...outcome, followup }
      } catch {
        // Report neither nonexecution nor a successful stop after an ambiguous
        // RPC or failed custody write. Preserve the operation ID for recovery.
        return { executionId, custodyId, operationId, state: 'uncertain', reason: 'calculation_owned_control_unconfirmed',
          result: null, followup }
      }
    })
  }

  private async bind(record: CalculationRecord): Promise<{issue: string | null; heldInterval?: CalculationLaunchInterval}> {
    const found = await this.options.owners.findOriginal(record.registeredBy, record.plan, record.launchScope)
    if (!found.fresh || !found.complete) return {issue:'original_command_coverage_incomplete'}
    if (found.scopeUpdate) {
      if (record.target !== null) return {issue:'bound_calculation_scope_cannot_change'}
      const next = launchScope(found.scopeUpdate.scope)
      if (canonical(next) !== canonical(record.launchScope)) {
        record.scopeTransitions.push({ previous: record.launchScope, current: next, evidence: structuredClone(object(found.scopeUpdate.evidence)) })
        record.launchScope = next
        await this.write(record)
      }
    }
    if (!found.matches.length) return {issue:'original_launch_not_observed', heldInterval:found.heldInterval}
    if (found.matches.length !== 1) return {issue:'original_launch_ambiguous'}
    const original = found.matches[0]!
    const exact = target(original.target)
    if (!sameBinding(exact, record.registeredBy) || original.command !== record.plan.command || original.cwd !== record.plan.cwd ||
        original.sourceCommandMatches !== true) return {issue:'original_command_binding_mismatch'}
    if (record.target && canonical(record.target) !== canonical(exact)) return {issue:'single_use_calculation_execution_changed'}
    if (!record.target) { record.target = exact; await this.write(record) }
    return {issue:null}
  }
  private operation(record: CalculationRecord, action: 'poll' | 'readOperation', operationId: string): ManagedParticipantCommandOperation {
    if (!record.target) throw new Error('calculation_not_bound')
    return { action, operationId, itemId: record.target.itemId, processId: record.target.processId, expectedSourceCommand: record.plan.command,
      ...(record.stop?.operation.custodyId ? { custodyId: record.stop.operation.custodyId } : {}) }
  }
  private exactOutcome(record: CalculationRecord, operationId: string, outcome: ManagedParticipantCommandOutcome): void {
    if (outcome.executionId !== record.registeredBy.executionId || outcome.operationId !== operationId ||
        (outcome.state === 'completed' && outcome.custodyId !== record.launchScope.custodyId) ||
        (record.stop?.operation.custodyId && outcome.custodyId !== record.stop.operation.custodyId) ||
        (outcome.result && (outcome.result.itemId !== record.target?.itemId || outcome.result.processId !== record.target?.processId ||
          outcome.result.turnId !== record.target?.turnId || outcome.result.sourceCommandMatches !== true))) throw new Error('calculation_native_outcome_binding_changed')
  }
  private async readConfinedFileBytes(filename: string, limit: number, confinementRoot: string): Promise<Buffer> {
    if (process.platform !== 'linux') throw new Error('calculation_confined_read_requires_linux_owner')
    const root = await fs.promises.realpath(confinementRoot)
    const actual = await fs.promises.realpath(filename)
    if (!inside(root, actual) || actual !== path.resolve(filename)) throw new Error('calculation_receipt_path_changed')
    const file = await fs.promises.open(actual, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0))
    try {
      const openedPath = await fs.promises.realpath('/proc/self/fd/' + file.fd)
      if (!inside(root, openedPath) || openedPath !== actual) throw new Error('calculation_opened_file_outside_workspace')
      const before = await file.stat()
      if (!before.isFile() || before.nlink !== 1 || before.size > limit) throw new Error('calculation_metadata_file_invalid')
      const buffer = Buffer.alloc(Math.min(limit + 1, before.size + 1))
      let received = 0
      while (received < buffer.length) {
        const part = await file.read(buffer, received, buffer.length - received, received)
        if (part.bytesRead === 0) break
        received += part.bytesRead
      }
      if (received > limit) throw new Error('calculation_metadata_too_large')
      const after = await file.stat()
      if (before.size !== after.size || before.mtimeMs !== after.mtimeMs || before.ctimeMs !== after.ctimeMs ||
          before.size !== received) throw new Error('calculation_metadata_changed_during_read')
      return buffer.subarray(0, received)
    } finally { await file.close() }
  }
  private async stoppedByServiceExit(record: CalculationRecord,
    readProof = this.options.owners.readLostCalculationProof): Promise<CalculationDisposition | null> {
    if (record.stop || record.retainedTerminal || !readProof) return null
    const preCrashUnbound = !record.target && !record.observation
    const preCrashFailed = record.target !== null && record.observation?.reason === 'calculation_workload_receipt_or_material_missing'
    const preCrashNotLaunched = record.target === null && record.observation?.state === 'not_launched'
    const preCrashOversizedReceipt = record.target !== null
      && record.observation?.reason === 'calculation_metadata_file_invalid'
      && record.observation.state === 'pending'
      && record.observation.settlement?.descendantStatus === 'settled'
      && record.observation.nativeOutcome?.state === 'completed'
      && record.observation.nativeOutcome.result?.exited === true
      && record.observation.nativeOutcome.result?.exitCode === 0
      && record.observation.nativeOutcome.result?.descendantStatus === 'settled'
      && record.observation.nativeOutcome.result?.sourceCommandMatches === true
    if (!preCrashUnbound && !preCrashFailed && !preCrashNotLaunched && !preCrashOversizedReceipt) return null
    const proof = await readProof(record)
    if (!proof) return null
    // The private calculation writer stores canonical JSON followed by one newline.
    // The externally closed Session and the materials its owner saw at the time
    // are separate facts. Neither one supplies the missing native command handle.
    const registrationSha256 = createHash('sha256').update(canonical(record) + '\n').digest('hex')
    if (proof.calculationId !== record.plan.calculationId || registrationSha256 !== proof.registrationSha256) {
      return pending('physical_closure_registration_changed')
    }
    if (proof.outcome === 'failed_without_receipt_before_crash') {
      if (!preCrashFailed) return pending('physical_closure_registration_changed', record.target)
      if (!(await isReceiptAbsentOnDisk(record))) return pending('physical_closure_receipt_present_or_unverified', record.target)
      return { ...pending('calculation_workload_receipt_or_material_missing'), state: 'failed_without_receipt',
        target: record.target, settlement: { source: 'authenticated_stopped_service_recovery', descendantStatus: 'settled', workload: proof },
        nativeOutcome: record.observation?.nativeOutcome ?? null }
    }
    if (proof.outcome === 'completed_by_verified_receipt_before_crash') {
      if (!preCrashOversizedReceipt) return pending('physical_closure_registration_changed', record.target)
      try {
        const bytes = await this.readConfinedFileBytes(record.plan.stateReceiptPath, RECEIPT_LIMIT, record.workspaceRoot)
        if (proof.receipt.path !== record.plan.stateReceiptPath
            || bytes.length !== proof.receipt.bytes
            || createHash('sha256').update(bytes).digest('hex') !== proof.receipt.sha256) {
          return pending('physical_closure_receipt_unverified', record.target)
        }
        const retained = await this.receipt(record)
        const parsed = object(JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)))
        if (retained.receipt.disposition !== 'completed' || retained.receipt.exitCode !== 0
            || canonical(parsed) !== canonical(retained.receipt)) {
          return pending('physical_closure_receipt_unverified', record.target)
        }
      } catch {
        return pending('physical_closure_receipt_unverified', record.target)
      }
      return { ...pending('original_process_scope_closed_after_host_crash'), state: 'physically_closed',
        target: record.target, disposition: 'completed',
        settlement: { source: 'authenticated_stopped_service_recovery', descendantStatus: 'settled', workload: proof },
        nativeOutcome: record.observation?.nativeOutcome ?? null }
    }
    if (proof.outcome === 'not_launched_before_crash') {
      if (!preCrashNotLaunched) return pending('physical_closure_registration_changed')
      if (!(await isReceiptAbsentOnDisk(record))) return pending('physical_closure_receipt_present_or_unverified')
      return { ...pending('original_process_scope_closed_after_host_crash'), state: 'physically_closed',
        disposition: 'unresolved', settlement: { source: 'authenticated_stopped_service_recovery', workload: proof } }
    }
    if (!preCrashUnbound) return pending('physical_closure_registration_changed', record.target)
    return { ...pending('original_process_scope_closed_after_host_crash'), state: 'physically_closed',
      disposition: proof.outcome === 'completed_by_receipt' ? 'completed' : 'unresolved',
      settlement: { source: 'authenticated_stopped_service_recovery', workload: proof } }
  }
  private async separatelyRetiredMaterial(record: CalculationRecord): Promise<CalculationDisposition | null> {
    const observed = record.observation
    if (record.retainedTerminal || record.stop || !observed || observed.state !== 'pending'
        || !isUnavailableMaterial(observed.reason) || !hasSettledOriginal(record, observed)) return null
    const retired = await this.options.owners.readHistoricalMaterial?.(record)
    if (!retired) return null
    try {
      const actual = await this.completedMaterials(record)
      if (actual.receipt.exitCode !== observed.nativeOutcome!.result!.exitCode) throw new Error('calculation_receipt_exit_mismatch')
      return availableTerminal(observed, actual, 'original_terminal_material_verified')
    } catch (error) {
      const issue = materialIssue(error)
      if (isUnavailableMaterial(issue)) return retired
      return { ...observed, reason: issue }
    }
  }
  private async receipt(record: Pick<CalculationRecord, 'workspaceRoot' | 'retainedTerminal'> & {
    plan: Pick<CalculationPlan, 'calculationId' | 'runToken' | 'quotaPolicy' | 'source' | 'parameters' | 'inputs' | 'resumeFrom' | 'resumeMaterials' | 'stateReceiptPath'>
  }): Promise<{ receipt: CalculationStateReceipt; files: CalculationDisposition['files'] }> {
    // Resolve both roots; neither symlink components nor an external leaf can
    // make a model-selected path an arbitrary privileged Host read.
    const root = await fs.promises.realpath(record.workspaceRoot)
    const actual = await fs.promises.realpath(record.plan.stateReceiptPath)
    if (!inside(root, actual) || actual !== path.resolve(record.plan.stateReceiptPath)) throw new Error('calculation_receipt_path_changed')
    const value = object(await this.readJson(actual, RECEIPT_LIMIT, false, root))
    keys(value, RECEIPT_FIELDS)
    if (value.schemaVersion !== 'workstation_control.rh_calculation_state.v1' ||
        value.calculationId !== record.plan.calculationId || value.runToken !== record.plan.runToken ||
        value.sourceIdentity !== record.plan.source.identity || canonical(value.parameters) !== canonical(record.plan.parameters) ||
        canonical(materials(value.inputs)) !== canonical(record.plan.inputs) ||
        canonical(savedBasis(value.resumedFrom)) !== canonical(record.plan.resumeFrom ?? null) || !Number.isSafeInteger(value.revision) ||
        canonical(resumeMaterials(value.resumedMaterials)) !== canonical(record.plan.resumeMaterials ?? null) ||
        Number(value.revision) < 1 || !['saved', 'completed'].includes(String(value.disposition)) ||
        !Number.isSafeInteger(value.exitCode) || !Array.isArray(value.files) || value.files.length === 0) throw new Error('calculation_state_receipt_binding_invalid')
    object(value.progress)
    if (value.disposition === 'saved') string(value.continuation)
    else if (value.continuation !== null) throw new Error('completed_calculation_cannot_request_resume')
    const previous = record.retainedTerminal?.receipt
    if (previous && canonical(value) !== canonical(previous)) throw new Error('calculation_terminal_receipt_changed')
    if (record.plan.quotaPolicy === 'finish_local' && value.disposition === 'completed' && value.exitCode !== 0) {
      throw new Error('calculation_nonzero_completion_exit')
    }
    const files: CalculationDisposition['files'] = []
    let workspaceInodeCounts: Map<string, number> | null = null
    let workspaceDev: number | null = null
    const countWorkspaceInodeLinks = async (workspaceRoot: string, expectedDev: number): Promise<Map<string, number>> => {
      const counts = new Map<string, number>()
      const stack = [workspaceRoot]
      while (stack.length > 0) {
        const dir = stack.pop()!
        let entries: fs.Dirent[]
        try { entries = await fs.promises.readdir(dir, { withFileTypes: true }) }
        catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') continue; throw error }
        for (const dirent of entries) {
          if (dirent.isSymbolicLink()) continue
          const full = path.join(dir, dirent.name)
          let entryStat: fs.Stats
          try { entryStat = await fs.promises.lstat(full) }
          catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') continue; throw error }
          if (entryStat.isSymbolicLink() || entryStat.dev !== expectedDev) continue
          if (entryStat.isDirectory()) stack.push(full)
          else if (entryStat.isFile()) {
            const key = `${entryStat.dev}:${entryStat.ino}`
            counts.set(key, (counts.get(key) ?? 0) + 1)
          }
        }
      }
      return counts
    }
    for (const raw of value.files) {
      const entry = object(raw)
      keys(entry, ['path', 'size', 'identity'])
      const filename = string(entry.path)
      if (!path.isAbsolute(filename) || !Number.isSafeInteger(entry.size) || Number(entry.size) < 0) throw new Error('calculation_saved_file_invalid')
      const resolved = await fs.promises.realpath(filename)
      if (!inside(root, resolved) || resolved !== path.resolve(filename)) throw new Error('calculation_saved_file_outside_workspace')
      const file = await fs.promises.open(resolved, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0))
      let stat: fs.Stats
      try {
        const openedPath = await fs.promises.realpath('/proc/self/fd/' + file.fd)
        if (!inside(root, openedPath) || openedPath !== resolved) throw new Error('calculation_saved_file_outside_workspace')
        stat = await file.stat()
        if (!stat.isFile() || stat.size !== entry.size) throw new Error('calculation_saved_file_unavailable')
        if (stat.nlink !== 1) {
          if (workspaceInodeCounts === null) {
            const rootStat = await fs.promises.lstat(root)
            workspaceDev = rootStat.dev
            workspaceInodeCounts = await countWorkspaceInodeLinks(root, rootStat.dev)
          }
          if (stat.dev !== workspaceDev || workspaceInodeCounts.get(`${stat.dev}:${stat.ino}`) !== stat.nlink) {
            throw new Error('calculation_saved_file_unavailable')
          }
          const rechecked = await file.stat()
          if (!rechecked.isFile() || rechecked.dev !== stat.dev || rechecked.ino !== stat.ino
              || rechecked.nlink !== stat.nlink || rechecked.size !== stat.size || rechecked.ctimeMs !== stat.ctimeMs) {
            throw new Error('calculation_saved_file_unavailable')
          }
        }
      } finally { await file.close() }
      const identity = string(entry.identity)
      const prior = record.retainedTerminal?.files.find(file => file.path === filename)
      if (previous && value.revision === previous.revision && prior &&
          (prior.dev !== stat.dev || prior.ino !== stat.ino || prior.size !== stat.size || prior.mtimeMs !== stat.mtimeMs || prior.ctimeMs !== stat.ctimeMs || prior.identity !== identity)) throw new Error('calculation_saved_material_changed')
      files.push({ path: filename, size: stat.size, dev: stat.dev, ino: stat.ino, mtimeMs: stat.mtimeMs, ctimeMs: stat.ctimeMs, identity })
    }
    return { receipt: value as unknown as CalculationStateReceipt, files }
  }
  /** A bounded demonstration may precede registration. Read its actual receipt
   * through exact retained execution custody; no qualification-registration
   * circle and no model-selected privileged filesystem root. */
  async readDemonstrationReceipt(programText: string, original: CalculationOriginal, outcome: ManagedParticipantCommandOutcome): Promise<CalculationDemonstrationWitness['terminal']> {
    const metadata = inlineMetadata(programText, original.command)
    if (!metadata || original.sourceCommandMatches !== true || outcome.state !== 'completed' || outcome.executionId !== original.target.executionId ||
        outcome.result?.itemId !== original.target.itemId || outcome.result.processId !== original.target.processId ||
        outcome.result.sourceCommandMatches !== true ||
        outcome.result.turnId !== original.target.turnId || outcome.result.error !== null || outcome.result.snapshotMode !== 'current' ||
        !outcome.result.exited || outcome.result.descendantStatus !== 'settled') return null
    const retained = await this.receipt({ workspaceRoot: this.options.owners.workspaceRoot(original.target), retainedTerminal: null,
      plan: { calculationId: string(metadata.calculationId), runToken: string(metadata.runToken), source: { reference: 'bound-original-inline-source', identity: string(metadata.sourceIdentity) },
        parameters: object(metadata.parameters), inputs: materials(metadata.inputs), resumeFrom: savedBasis(metadata.resumeFrom), resumeMaterials: resumeMaterials(metadata.resumeMaterials), stateReceiptPath: string(metadata.stateReceiptPath) } })
    if (retained.receipt.exitCode !== outcome.result.exitCode) throw new Error('calculation_demonstration_receipt_exit_mismatch')
    return retained
  }
  /** Called only for an effective Host operational pause after native admission
   * is held. It cannot create a scientific withdrawal or resume a calculation. */
  async stop(executionId: string, calculationId: string, pauseOperationId: string,
    closedOriginal?: ParticipantClosedNativeCustody, quotaOnly = false, acceptClosedFailure = false): Promise<CalculationDisposition> {
    string(pauseOperationId)
    return this.locked(executionId, async () => {
      const record = await this.read(executionId, calculationId)
      if (!record) return pending('calculation_not_registered')
      if (!(await this.options.owners.admissionHeld(record.registeredBy))) return pending('native_admission_not_held', record.target)
      if (closedOriginal?.lostSession && closedOriginal.executionId === executionId && closedOriginal.nativeThreadId === record.registeredBy.nativeThreadId
          && closedOriginal.custodyId === record.launchScope.custodyId) {
        const closed = await this.stoppedByServiceExit(record)
        if (closed) return closed
      }
      const retired = await this.separatelyRetiredMaterial(record)
      if (retired) return retired
      if (closedOriginal && this.canReadClosedCompletion(record)) return this.closedCompletion(record, closedOriginal, true, acceptClosedFailure)
      if (record.retainedTerminal && record.observation?.settlement?.descendantStatus === 'settled') {
        const prior = record.observation
        try {
          const actual = await this.receipt(record)
          if (prior.state === 'stopped') return prior
          record.observation = availableTerminal(prior, actual)
        } catch (error) {
          record.observation = unavailableTerminal(record, prior, error, pauseOperationId)
        }
        await this.write(record); return record.observation
      }
      const {issue:problem, heldInterval} = await this.bind(record)
      if (problem === 'original_launch_not_observed') {
        if (!heldInterval || record.target !== null || heldInterval.custodyId !== record.launchScope.custodyId
            || heldInterval.throughCommandSequence !== record.launchScope.afterCommandSequence) {
          return pending('original_command_coverage_incomplete', record.target)
        }
        const observation = { ...pending('complete_held_interval_without_launch'), state: 'not_launched' as const, heldInterval }
        record.observation = observation; await this.write(record); return observation
      }
      if (problem) return pending(problem, record.target)
      const pollId = randomUUID()
      const before = await this.options.owners.control(record.target!, this.operation(record, 'poll', pollId))
      this.exactOutcome(record, pollId, before)
      let current = before
      if (before.state !== 'completed' || before.result === null || before.result.error !== null || before.result.snapshotMode !== 'current') return pending('current_command_state_unknown', record.target)
      if (!before.result.exited) {
        if (record.admission.state !== 'supported') return pending('calculation_source_or_stopping_support_unverified', record.target)
        if (quotaOnly && record.plan.quotaPolicy === 'finish_local' && !record.stop) {
          return this.recordObservation(record, compactOutcome(before), 'registered_local_calculation_continues_during_quota')
        }
        let replacesUnappliedOwnedOperation: string | undefined
        if (record.stop?.operation.action === 'interruptOwned') {
          const ownedId = record.stop.operation.operationId
          const original = await this.options.owners.control(record.target!, this.operation(record, 'readOperation', ownedId))
          this.exactOutcome(record, ownedId, original)
          // The live caller has ended. An unresolved or applied request must
          // never be reissued as an administrative interrupt. If the same
          // native Session proves no effect, use the actual pause owner below.
          if (original.state === 'absent' || (original.state === 'completed' && original.result?.controlApplied === false)) {
            replacesUnappliedOwnedOperation = ownedId
            record.stop = null
          } else {
            if (!record.stop.pauseOperationIds.includes(pauseOperationId)) record.stop.pauseOperationIds.push(pauseOperationId)
            record.stop.outcome = compactOutcome(original)
            return this.recordObservation(record, compactOutcome(before))
          }
        }
        if (!record.stop) {
          const operation: ManagedParticipantCommandOperation = {
            ...this.operation(record, 'poll', 'calculation-stop-' + digest([this.options.missionId, record.registrationOperationId])),
            action: record.plan.stop.action,
            custodyId: string(before.custodyId),
            ...(record.plan.stop.action === 'write' ? { chars: record.plan.stop.chars } : {}),
          }
          record.stop = { operation, pauseOperationIds: [pauseOperationId], attempted: false, outcome: null,
            ...(replacesUnappliedOwnedOperation ? { replacesUnappliedOwnedOperation } : {}) }
          await this.write(record)
        } else if (!record.stop.pauseOperationIds.includes(pauseOperationId)) {
          record.stop.pauseOperationIds.push(pauseOperationId)
          await this.write(record)
        }
        let outcome: ManagedParticipantCommandOutcome
        if (record.stop.attempted) {
          outcome = await this.options.owners.control(record.target!, this.operation(record, 'readOperation', record.stop.operation.operationId))
          this.exactOutcome(record, record.stop.operation.operationId, outcome)
          // The native owner compares this persisted Session token before
          // admission and effects. Exact same-Session absence is positive
          // not-admitted evidence, closing a crash before the original RPC.
          // A lost/different Session never licenses this dispatch.
          if (outcome.state === 'absent' && outcome.custodyId === record.stop.operation.custodyId) {
            outcome = await this.options.owners.control(record.target!, record.stop.operation)
            this.exactOutcome(record, record.stop.operation.operationId, outcome)
          }
        } else {
          record.stop.attempted = true
          await this.write(record) // Intent precedes any potentially effectful RPC.
          outcome = await this.options.owners.control(record.target!, record.stop.operation)
          this.exactOutcome(record, record.stop.operation.operationId, outcome)
        }
        record.stop.outcome = compactOutcome(outcome)
        await this.write(record)
        // Original effect readback is not a fresh process observation. Never
        // issue another write or interrupt because the response was lost.
        const afterId = randomUUID()
        current = await this.options.owners.control(record.target!, this.operation(record, 'poll', afterId))
        this.exactOutcome(record, afterId, current)
      }
      return this.recordObservation(record, compactOutcome(current))
    })
  }
  /** Read only after the ordinary participant authorization. No package or
   * storage observation grants execution, quota or a reservation. */
  private async demand(workspaceRoot: string) {
    const storage = await this.deployment.storage(workspaceRoot)
    const writer = this.options.writerActivity?.()
    return { ...storage, ...(writer ? { writer } : {}) } as JsonObject
  }

  async capabilities(caller: ParticipantBinding): Promise<JsonObject> {
    const [calculationTools, storage] = await Promise.all([
      this.deployment.tools(), this.demand(this.options.owners.workspaceRoot(caller)),
    ])
    return { calculationTools, storage }
  }
  async trial(plan: unknown, caller?: ParticipantBinding): Promise<JsonObject> {
    if (caller && typeof plan === 'object' && plan !== null && Object.hasOwn(plan, 'design')) {
      let design: CalculationDesign
      try {
        const request = object(plan)
        keys(request, ['design'])
        design = parseCalculationDesign(request.design, DESCRIPTOR_LIMIT)
      } catch {
        throw new CalculationReadFieldError('plan', 'calculation_trial_invalid',
          'Provide only design under plan. See custody.design under action=usage for fields, pilot units and exact counts.',
          ['action', 'plan'], null)
      }
      const storage = await this.demand(this.options.owners.workspaceRoot(caller))
      return { storage, design: calculationDesignAssessment(design, storage) }
    }
    if (caller && typeof plan === 'object' && plan !== null && Object.hasOwn(plan, 'memoryProjection')) {
      const storage = await this.demand(this.options.owners.workspaceRoot(caller))
      return { storage, projection: memoryProjection(plan, storage.sharedMemory as JsonObject) }
    }
    const formatted = formatCalculationTrial(plan)
    // Check a command against this release before a director arranges a
    // demonstration. Historical saved receipts remain independently readable.
    if (formatted.source_command !== undefined) {
      const request = object(object(plan).trialCommand)
      try {
        await this.deployment.checkPackage(object(object(request.metadata).parameters))
      } catch (error) {
        const issue = error instanceof Error && ['calculation_package_changed', 'calculation_package_pin_invalid'].includes(error.message)
          ? error.message : 'calculation_package_unavailable'
        throw new CalculationReadFieldError('plan', issue,
          'Refresh calculation usage and check the selected program and pin. Preserve prior receipts. No trial was launched.', ['action', 'plan'], null)
      }
    }
    return formatted
  }
  private async progress(record: CalculationRecord, storage: Promise<JsonObject>): Promise<JsonObject> {
    const { plan, workspaceRoot } = record
    if (plan.progress.identity !== PROGRESS_SCHEMA) return { state: 'not_selected' }
    const filename = plan.progress.reference
    if (path.resolve(filename) !== filename || !inside(workspaceRoot, filename)) return { state: 'invalid' }
    try {
      const raw = await this.readJson(filename, DESCRIPTOR_LIMIT, false, workspaceRoot)
      const memory = record.observation?.state === 'continuing' ? (await storage).sharedMemory as JsonObject : {}
      return progressFacts(raw, plan, memory)
    } catch (error) { return { state: (error as NodeJS.ErrnoException).code === 'ENOENT' ? 'unavailable' : 'invalid' } }
  }
  async inspect(executionId: string, calculationId: string) {
    const calculation = await this.readCurrent(executionId, calculationId)
    if (!calculation) return { calculation: null, diagnostics: null }
    const demand = this.demand(calculation.workspaceRoot)
    const [execution, progress, storage] = await Promise.all([executionFacts(calculation), this.progress(calculation, demand), demand])
    return { calculation, diagnostics: { execution, progress, storage,
      ...(calculation.plan.design ? { design: calculationDesignAssessment(calculation.plan.design, storage, progress) } : {}) } }
  }
  /** Poll the authenticated original without sending it input or requesting a stop.
   * A running command may finish between quota release and the researcher's next read. */
  async readCurrent(executionId: string, calculationId: string): Promise<CalculationRecord | null> {
    return this.locked(executionId, async () => {
      const record = await this.read(executionId, calculationId)
      if (!record) return null
      const retired = await this.separatelyRetiredMaterial(record)
      if (retired) return { ...record, observation: retired }
      if (record.observation?.state === 'historical_terminal' && record.retainedTerminal) {
        try {
          const actual = await this.receipt(record)
          return { ...record, observation: availableTerminal(record.observation, actual) }
        } catch (error) {
          const issue = materialIssue(error)
          if (isUnavailableMaterial(issue)) return { ...record, observation: { ...record.observation, materialIssue: issue } }
          return { ...record, observation: { ...pending(issue, record.target), nativeOutcome: record.observation.nativeOutcome,
            settlement: record.observation.settlement } }
        }
      }
      const owned = record.stop?.operation.action === 'interruptOwned'
      if ((!owned && (record.plan.quotaPolicy !== 'finish_local' || record.stop)) ||
          record.admission.state !== 'supported' || record.retainedTerminal) return record
      if (record.observation?.nativeOutcome && hasUnverifiedLocalExit(record, record.observation)) {
        await this.recordObservation(record, record.observation.nativeOutcome)
        return record
      }
      if (!record.target) {
        if ((await this.bind(record)).issue || !record.target) return record
      }
      const pollId = randomUUID()
      const current = await this.options.owners.control(record.target, this.operation(record, 'poll', pollId))
      this.exactOutcome(record, pollId, current)
      await this.recordObservation(record, compactOutcome(current), owned ? undefined : 'registered_local_calculation_running')
      return record
    })
  }
  private async recordObservation(record: CalculationRecord, current: CalculationNativeObservation,
    continuingReason?: string): Promise<CalculationDisposition> {
    let observation = pending('calculation_still_running', record.target)
    observation.nativeOutcome = current
    if (current.state === 'completed' && current.result?.error === null && current.result.snapshotMode === 'current' && current.result.exited) {
      observation.settlement = { source: 'original_native_command_owner', descendantStatus: current.result.descendantStatus }
      if (current.result.descendantStatus !== 'settled') observation.reason = 'calculation_tree_unestablished'
      else {
        try {
          const retained = record.admission.state === 'supported' ? await this.receipt(record) : await this.completedMaterials(record)
          if (retained.receipt.exitCode !== current.result.exitCode) throw new Error('calculation_receipt_exit_mismatch')
          observation = availableTerminal(observation, retained)
          record.retainedTerminal = retained
        } catch (error) {
          if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') observation.reason = 'calculation_workload_receipt_or_material_missing'
          else if (error instanceof SyntaxError) observation.reason = 'calculation_workload_receipt_invalid_json'
          else observation.reason = error instanceof Error ? error.message : 'calculation_state_readback_failed'
        }
      }
    } else if (current.state === 'completed' && current.result?.error === null && current.result.snapshotMode === 'current') {
      if (continuingReason) {
        observation.state = 'continuing'
        observation.reason = continuingReason
      } else observation.state = 'stopping'
    } else observation.reason = 'current_command_state_unknown'
    record.observation = observation
    await this.write(record)
    return observation
  }
  /** A target is published only after the native owner matched its original
   * command and working directory in its single-use registration interval. */
  private canReadClosedCompletion(record: CalculationRecord): boolean {
    return record.target !== null && record.stop === null && (!record.retainedTerminal
      || record.observation?.settlement?.source === 'original_closed_native_command')
  }
  private async completedMaterials(record: CalculationRecord, recheckDigests = false): Promise<NonNullable<CalculationRecord['retainedTerminal']>> {
    const retained = await this.receipt(record)
    if (retained.receipt.disposition !== 'completed') throw new Error('calculation_completion_receipt_required')
    if (record.retainedTerminal && !recheckDigests) return retained // receipt() rechecked the original file pins
    for (const pin of retained.files) {
      if (!/^sha256:[0-9a-f]{64}$/.test(pin.identity)) throw new Error('calculation_completion_file_digest_required')
      const file = await fs.promises.open(pin.path, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
      try {
        if (await fs.promises.realpath('/proc/self/fd/' + file.fd) !== pin.path || !this.matchesPin(await file.stat(), pin)) throw new Error('calculation_saved_material_changed')
        const hash = createHash('sha256')
        for await (const chunk of file.createReadStream({ autoClose: false })) hash.update(chunk)
        if ('sha256:' + hash.digest('hex') !== pin.identity || !this.matchesPin(await file.stat(), pin)) throw new Error('calculation_saved_material_changed')
      } finally { await file.close() }
    }
    return retained
  }
  /** Re-read all workload files at the stopped inspection boundary. No observation is published. */
  static async inspectRetainedCompletedMaterials(record: CalculationRecord, directory: string): Promise<void> {
    const reader = new ParticipantCalculations({ directory, missionId: record.missionId,
      get owners(): CalculationOwners { throw new Error('stopped_calculation_native_owner_unavailable') } })
    const actual = await reader.completedMaterials(record, true)
    if (canonical(actual) !== canonical(record.retainedTerminal)) throw new Error('stopped_calculation_original_material_unconfirmed')
  }
  /** The stopped recovery owner supplies its own authenticated closure under the
   * actual runtime lease. Inspection has no native or publication capability. */
  static async inspectClosedCompletion(input: {
    directory: string; missionId: string; executionId: string; participantId: string; workspaceRoot: string;
    calculationId: string; closed: ParticipantClosedNativeCustody
  }): Promise<CalculationDisposition> {
    const reader = new ParticipantCalculations({ directory: input.directory, missionId: input.missionId,
      get owners(): CalculationOwners { throw new Error('stopped_calculation_native_owner_unavailable') } })
    const record = await reader.readRegistered(input.executionId, input.calculationId, false)
    if (!record || record.registeredBy.participantId !== input.participantId || record.workspaceRoot !== input.workspaceRoot
        || !reader.canReadClosedCompletion(record)) return pending('closed_calculation_registration_not_confirmed')
    return reader.closedCompletion(record, input.closed, false)
  }
  /** Inventory registrations without creating custody directories or obtaining native controls. */
  static async listStoppedForExecution(directory: string, missionId: string, executionId: string): Promise<CalculationRecord[]> {
    const reader = new ParticipantCalculations({ directory, missionId,
      get owners(): CalculationOwners { throw new Error('stopped_calculation_native_owner_unavailable') } })
    return reader.listForExecution(executionId, false)
  }

  /** Check a single sealed registration against its authenticated historical evidence. */
  static async inspectLostServiceCalculation(input: {
    directory: string; missionId: string; executionId: string; participantId: string; workspaceRoot: string;
    calculationId: string; readLostCalculationProof: NonNullable<CalculationOwners['readLostCalculationProof']>
  }): Promise<CalculationDisposition | null> {
    const reader = new ParticipantCalculations({ directory: input.directory, missionId: input.missionId,
      get owners(): CalculationOwners { throw new Error('stopped_calculation_native_owner_unavailable') } })
    const record = await reader.readRegistered(input.executionId, input.calculationId, false)
    if (!record || record.registeredBy.participantId !== input.participantId || record.workspaceRoot !== input.workspaceRoot) return null
    return reader.stoppedByServiceExit(record, input.readLostCalculationProof)
  }
  private async closedCompletion(record: CalculationRecord, closed: ParticipantClosedNativeCustody, publish = true,
    acceptClosedFailure = false): Promise<CalculationDisposition> {
    const target = record.target!
    const command = closedTerminalCommand(record, closed)
    if (!command) return pending('closed_calculation_command_not_confirmed', target)
    if (acceptClosedFailure && record.observation && await isFailedCalculationWithoutReceipt(record, record.observation, closed)) {
      return { ...record.observation, state: 'failed_without_receipt' }
    }
    try {
      const retained = await this.completedMaterials(record, !publish)
      if (retained.receipt.exitCode !== command.exitCode) throw new Error('calculation_receipt_exit_mismatch')
      const observation: CalculationDisposition = { state: 'stopped', reason: 'closed_native_terminal_workload_state_retained',
        target, disposition: 'completed', receipt: retained.receipt, files: retained.files, nativeOutcome: null,
        settlement: { source: 'original_closed_native_command', custodyId: closed.custodyId, descendantStatus: 'settled' } }
      if (publish && !record.retainedTerminal) {
        record.retainedTerminal = retained; record.observation = observation
        await this.write(record)
      }
      return observation
    } catch (error) {
      return pending(error instanceof Error ? error.message : 'calculation_state_readback_failed', target)
    }
  }
  /** Reconcile retained work only after Host has established that recovery never
   * bound a new Session and the exact original Session is physically closed.
   * No native hold/control, new command binding or resumed computation follows. */
  async reconcileClosedCustody(caller: ParticipantBinding, current: ParticipantClosedNativeCustody,
    closedCustodies: readonly ParticipantClosedNativeCustody[], pauseOperationId?: string, acceptClosedFailure = false): Promise<JsonObject> {
    return this.locked(caller.executionId, async () => {
      if (current.executionId !== caller.executionId || current.nativeThreadId !== caller.nativeThreadId
          || !closedCustodies.includes(current)
          || closedCustodies.some(closed => closed.executionId !== caller.executionId || closed.nativeThreadId !== caller.nativeThreadId)) {
        return { status: 'pending', reason: 'closed_calculation_custody_binding_changed' }
      }
      const unknown = closedCustodies.flatMap(closed => closed.commands).filter(command =>
        !(command.status === 'declined' && command.processId === null)
        && (!['completed', 'failed'].includes(command.status) || command.descendantStatus !== 'settled'))
      const outcomes: JsonObject[] = []
      for (const record of await this.listForExecution(caller.executionId)) {
        // A parent-owned family retains distinct original native Sessions.
        // Its stop adapter checks every member; one member cannot attest another.
        if (!sameBinding(record.registeredBy, caller)) continue
        const retired = await this.separatelyRetiredMaterial(record)
        if (retired) { outcomes.push({ calculation_id: record.plan.calculationId, ...retired }); continue }
        if (closedCustodies.some(closed => closed.custodyId === record.launchScope.custodyId && closed.lostSession)) {
          const physical = await this.stoppedByServiceExit(record)
          if (physical) { outcomes.push({ calculation_id: record.plan.calculationId, ...physical }); continue }
        }
        let outcome = pending('closed_calculation_material_not_reconciled', record.target)
        if (record.target === null && record.stop === null && record.launchScope.custodyId === current.custodyId
            && current.finalCommandSequence !== null && current.finalCommandSequence === record.launchScope.afterCommandSequence) {
          // This is a complete held prelaunch interval, not an inference from
          // target absence or from a later Session's empty command inventory.
          outcome = { ...pending('closed_native_interval_without_launch'), state: 'not_launched' }
        } else if (this.canReadClosedCompletion(record)) {
          const original = closedCustodies.find(closed => closed.custodyId === record.launchScope.custodyId)
          if (original) outcome = await this.closedCompletion(record, original, true, acceptClosedFailure)
        } else if (record.target && record.retainedTerminal && record.observation
            && record.observation.settlement?.descendantStatus === 'settled') {
          const native = record.observation.nativeOutcome
          const original = closedCustodies.find(closed => closed.custodyId === native?.custodyId)
          const command = original?.commands.find(command => command.itemId === record.target!.itemId
            && command.turnId === record.target!.turnId && command.processId === record.target!.processId)
          const settledClosedCommand = Boolean(command?.descendantStatus === 'settled'
            && ['completed', 'failed'].includes(command.status) && command.exitCode === native?.result?.exitCode
            && command.exitCode === record.retainedTerminal.receipt.exitCode)
          const settledLostSession = Boolean(original?.lostSession?.basis === 'physical_process_exit'
            && original.finalCommandSequence === null && original.commands.length === 0
            && original.custodyId === record.launchScope.custodyId
            && record.observation.settlement?.source === 'original_native_command_owner'
            && Number.isSafeInteger(native?.result?.exitCode)
            && native?.result?.exitCode === record.retainedTerminal.receipt.exitCode)
          if (native?.state === 'completed' && native.executionId === caller.executionId
              && native.result?.error === null && native.result.snapshotMode === 'current'
              && native.result.exited && native.result.descendantStatus === 'settled' && native.result.sourceCommandMatches === true
              && native.result.itemId === record.target.itemId && native.result.turnId === record.target.turnId
              && native.result.processId === record.target.processId && (settledClosedCommand || settledLostSession)) {
            try {
              const retained = await this.receipt(record)
              outcome = availableTerminal(record.observation, retained, 'closed_native_terminal_workload_state_retained')
            } catch (error) {
              outcome = unavailableTerminal(record, record.observation, error, pauseOperationId)
            }
          }
        }
        outcomes.push({ calculation_id: record.plan.calculationId, ...outcome })
      }
      return { status: unknown.length === 0 && outcomes.every(outcome => ['stopped', 'physically_closed', 'historical_terminal', 'not_launched', 'failed_without_receipt'].includes(String(outcome.state))) ? 'ready' : 'pending',
        calculations: outcomes, unregistered_pending_commands: unknown, command_coverage: 'closed_native_custody',
        custody_id: current.custodyId, observed_at: current.closedAt }
    })
  }
  /** The current holder obtains actual retained work. This is never a launch,
   * authorization to override withdrawal, or mathematical interpretation. */
  async continuation(executionId: string, calculationId: string): Promise<JsonObject> {
    const record = await this.readCurrent(executionId, calculationId)
    if (!record) return { state: 'unavailable', reason: 'calculation_not_registered' }
    if (record.observation?.state === 'historical_terminal') {
      return { state: 'historical_material_unavailable', reason: record.observation.materialIssue, executionId, calculationId,
        archivedDisposition: record.retainedTerminal?.receipt.disposition ?? null, exitCode: record.observation.nativeOutcome?.result?.exitCode,
        originalTarget: record.target, nativeOutcome: record.observation.nativeOutcome, resume: null }
    }
    if (record.observation && hasUnverifiedLocalExit(record, record.observation)) {
      const observed = record.observation
      return { state: 'exited_without_verified_result', reason: observed.reason, disposition: observed.disposition,
        executionId, calculationId, originalTarget: record.target, exitCode: observed.nativeOutcome!.result!.exitCode,
        nativeOutcome: observed.nativeOutcome, settlement: observed.settlement, resume: null }
    }
    if (record.observation === null) {
      const physical = await this.stoppedByServiceExit(record)
      if (physical?.state === 'physically_closed') return { state: physical.disposition === 'completed' ? 'completed' : 'interrupted',
        executionId, calculationId, originalTarget: null, nativeOutcome: null, resume: null,
        historical_evidence: physical.settlement, interpretation: 'Workload evidence observed at service recovery. Current file availability and resumption require a separate check.' }
    }
    if (record.observation?.state !== 'stopped') return { state: 'pending', reason: record.observation?.reason ?? 'stopping_not_reconciled' }
    // Re-read stable metadata, without hashing/copying bulk checkpoint payloads.
    const actual = await this.receipt(record)
    return { state: actual.receipt.disposition, executionId, calculationId, originalTarget: record.target,
      source: record.plan.source, parameters: record.plan.parameters, inputs: record.plan.inputs,
      files: actual.files, progress: actual.receipt.progress, originalStop: record.stop,
      resume: actual.receipt.disposition === 'saved' ? {
        resumeFrom: calculationSavedBasis(actual.receipt, record.registeredBy.executionId),
        owner: record.plan.resume.owner, instructions: record.plan.resume.instructions,
        continuation: actual.receipt.continuation, needed: record.plan.resume.needed,
        qualification: record.plan.qualification,
        authorization: 'current responsibility and assignment must be checked before any new launch',
      } : null, interpretation: 'workload-owned operational state; scientific validity is not certified' }
  }
  private deliveryFilename(executionId: string, deliveryId: string): string {
    return path.join(this.options.directory, digest(executionId), digest(deliveryId) + '.delivery.json')
  }
  private deliveryPartial(record: CalculationDelivery, index: number): string {
    return path.join(this.options.directory, digest(record.recipient.executionId), digest(record.deliveryId) + '-' + index + '.partial')
  }
  private writeDelivery(record: CalculationDelivery): Promise<void> {
    return this.writePrivate(record.recipient.executionId, this.deliveryFilename(record.recipient.executionId, record.deliveryId), record)
  }
  private async deliveryRecord(caller: ParticipantBinding, deliveryId: string): Promise<CalculationDelivery> {
    const raw = object(await this.readJson(this.deliveryFilename(caller.executionId, string(deliveryId)), RECORD_LIMIT, true)) as unknown as CalculationDelivery
    if (raw.schemaVersion !== 'workstation_control.rh_calculation_delivery.v1' || raw.deliveryId !== deliveryId ||
        !sameBinding(raw.recipient, caller) || raw.workspaceRoot !== this.options.owners.workspaceRoot(caller) ||
        !Number.isSafeInteger(raw.revision) || raw.revision < 0 || !Array.isArray(raw.files) || !raw.files.length) throw new Error('calculation_delivery_binding_changed')
    savedBasis(raw.source.basis)
    if (raw.files.some((file, index) => file.leaf !== '.rh-saved-' + digest(deliveryId) + '-' + index ||
        !Number.isSafeInteger(file.committedBytes) || file.committedBytes < 0 || file.committedBytes > file.source.size)) throw new Error('calculation_delivery_file_binding_changed')
    return raw
  }
  private pin(stat: fs.Stats, filename: string, identity: string): CalculationFilePin {
    if (!stat.isFile()) throw new Error('calculation_delivery_regular_file_required')
    return { path: filename, identity, dev: stat.dev, ino: stat.ino, size: stat.size, mtimeMs: stat.mtimeMs, ctimeMs: stat.ctimeMs }
  }
  private matchesPin(stat: fs.Stats, expected: CalculationFilePin): boolean {
    return stat.isFile() && stat.dev === expected.dev && stat.ino === expected.ino && stat.size === expected.size &&
      stat.mtimeMs === expected.mtimeMs && stat.ctimeMs === expected.ctimeMs
  }
  private async deliveryWorkspace(record: CalculationDelivery): Promise<fs.promises.FileHandle> {
    const directory = await fs.promises.open(record.workspaceRoot, fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW)
    try {
      const stat = await directory.stat()
      const actual = await fs.promises.realpath('/proc/self/fd/' + directory.fd)
      if (actual !== record.workspaceRoot || !stat.isDirectory() || stat.dev !== record.workspaceIdentity.dev ||
          stat.ino !== record.workspaceIdentity.ino) throw new Error('calculation_delivery_workspace_changed')
      return directory
    } catch (error) { await directory.close(); throw error }
  }
  private async sourceForDelivery(record: CalculationDelivery): Promise<CalculationRecord> {
    const source = await this.read(record.source.executionId, record.source.calculationId)
    if (!source?.retainedTerminal || source.retainedTerminal.receipt.disposition !== 'saved' ||
        canonical(calculationSavedBasis(source.retainedTerminal.receipt, record.source.executionId)) !== canonical(record.source.basis)) throw new Error('calculation_delivery_source_changed')
    const actual = await this.receipt(source)
    if (canonical(actual.files) !== canonical(record.files.map(file => file.source))) throw new Error('calculation_delivery_source_changed')
    return source
  }
  private deliveryMap(record: CalculationDelivery): CalculationResumeMaterials {
    if (record.state !== 'completed' || record.files.some(file => !file.published || !file.partialReleased)) throw new Error('calculation_delivery_incomplete')
    return { deliveryId: record.deliveryId, recipientExecutionId: record.recipient.executionId,
      files: record.files.map(file => ({ sourcePath: file.source.path, size: file.source.size, identity: file.source.identity,
        path: path.join(record.workspaceRoot, file.leaf) })) }
  }
  private async validateDelivered(record: CalculationDelivery): Promise<void> {
    const root = await this.deliveryWorkspace(record)
    try {
      for (const entry of record.files) {
        if (!entry.published || !entry.partialReleased) throw new Error('calculation_delivery_incomplete')
        const file = await fs.promises.open('/proc/self/fd/' + root.fd + '/' + entry.leaf, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
        try {
          const actual = await fs.promises.realpath('/proc/self/fd/' + file.fd)
          if (actual !== path.join(record.workspaceRoot, entry.leaf) || !this.matchesPin(await file.stat(), entry.published)) throw new Error('calculation_delivered_material_changed')
        } finally { await file.close() }
      }
    } finally { await root.close() }
  }
  private deliveryView(record: CalculationDelivery): JsonObject {
    const total = record.files.reduce((sum, file) => sum + file.source.size, 0)
    const committed = record.files.reduce((sum, file) => sum + file.committedBytes, 0)
    const rate = record.activeMilliseconds > 0 ? committed * 1000 / record.activeMilliseconds : null
    return { deliveryId: record.deliveryId, originalOperationId: record.originalOperationId, recipient: record.recipient,
      source: record.source, state: record.state, revision: record.revision, bytesCommitted: committed, totalBytes: total,
      remainingBytes: total - committed, activeMilliseconds: record.activeMilliseconds, measuredBytesPerSecond: rate,
      estimatedRemainingSeconds: rate ? (total - committed) / rate : null,
      estimateScope: 'Observed active copy/readback rate; publication remains separate and future throughput is uncertain.',
      maximumRepeatedChunkBytes: DELIVERY_CHUNK_BYTES, advanceByteBudget: DELIVERY_ADVANCE_BYTES,
      pendingOriginalStep: record.pending, lastError: record.lastError,
      resumeMaterials: record.state === 'completed' ? this.deliveryMap(record) : null,
      verificationScope: 'Copied ranges were read back byte-for-byte. Original workload identities and scientific interpretation are preserved, not newly certified.' }
  }
  /** Preparation exposes the exact selected size before any bulk copy. */
  async prepareDelivery(operationId: string, caller: ParticipantBinding, sourceExecutionId: string, calculationId: string): Promise<JsonObject> {
    string(operationId); binding(caller)
    await this.options.owners.authorizeDelivery(caller, sourceExecutionId)
    const source = await this.read(sourceExecutionId, calculationId)
    if (!source?.retainedTerminal || source.retainedTerminal.receipt.disposition !== 'saved') throw new Error('calculation_saved_delivery_source_unavailable')
    const retained = await this.receipt(source)
    const basis = calculationSavedBasis(retained.receipt, sourceExecutionId)
    const deliveryId = 'saved-' + digest([this.options.missionId, caller, sourceExecutionId, calculationId, basis.receiptDigest])
    return this.locked('delivery:' + caller.executionId + ':' + deliveryId, async () => {
      let existing: CalculationDelivery | null = null
      try { existing = await this.deliveryRecord(caller, deliveryId) }
      catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
      if (existing) {
        if (canonical(existing.source.basis) !== canonical(basis)) throw new Error('calculation_delivery_source_changed')
        if (existing.state === 'completed') await this.validateDelivered(existing)
        return this.deliveryView(existing)
      }
      const workspaceRoot = this.options.owners.workspaceRoot(caller)
      if (process.platform !== 'linux' || await fs.promises.realpath(workspaceRoot) !== workspaceRoot) throw new Error('calculation_delivery_workspace_invalid')
      const directory = await fs.promises.open(workspaceRoot, fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW)
      let workspaceIdentity: { dev: number; ino: number }
      try {
        const stat = await directory.stat()
        if (!stat.isDirectory() || await fs.promises.realpath('/proc/self/fd/' + directory.fd) !== workspaceRoot) throw new Error('calculation_delivery_workspace_invalid')
        workspaceIdentity = { dev: stat.dev, ino: stat.ino }
      } finally { await directory.close() }
      await this.directory()
      const privateStat = await fs.promises.stat(this.options.directory)
      if (privateStat.dev !== workspaceIdentity.dev) throw new Error('calculation_delivery_atomic_publication_requires_same_filesystem')
      const total = retained.files.reduce((sum, file) => sum + file.size, 0)
      const space = await fs.promises.statfs(this.options.directory)
      if (!Number.isSafeInteger(total) || total > space.bavail * space.bsize) throw new Error('calculation_delivery_insufficient_space')
      const record: CalculationDelivery = {
        schemaVersion: 'workstation_control.rh_calculation_delivery.v1', deliveryId, originalOperationId: operationId,
        recipient: structuredClone(caller), workspaceRoot, workspaceIdentity, source: { executionId: sourceExecutionId, calculationId, basis },
        files: retained.files.map((file, index) => ({ source: file, leaf: '.rh-saved-' + digest(deliveryId) + '-' + index,
          committedBytes: 0, createOperationId: null, partial: null, published: null, partialReleased: false })),
        revision: 0, state: 'prepared', lastOperationId: null, pending: null, lastError: null, activeMilliseconds: 0,
      }
      await this.options.owners.publishDelivery(caller, sourceExecutionId, async () => {
        const root = await this.deliveryWorkspace(record); await root.close(); await this.writeDelivery(record)
      })
      return this.deliveryView(record)
    })
  }
  async readDelivery(caller: ParticipantBinding, deliveryId: string): Promise<JsonObject> {
    const record = await this.deliveryRecord(caller, deliveryId)
    await this.options.owners.authorizeDelivery(caller, record.source.executionId)
    if (record.state === 'completed') await this.validateDelivered(record)
    return this.deliveryView(record)
  }
  private async readExactly(file: fs.promises.FileHandle, buffer: Buffer, offset: number): Promise<void> {
    let read = 0
    while (read < buffer.length) {
      const chunk = await file.read(buffer, read, buffer.length - read, offset + read)
      if (!chunk.bytesRead) throw new Error('calculation_delivery_unexpected_eof')
      read += chunk.bytesRead
    }
  }
  private async ensureDeliveryPartial(record: CalculationDelivery, index: number, operationId: string): Promise<void> {
    const entry = record.files[index]!
    if (entry.partial) return
    if (!entry.createOperationId) { entry.createOperationId = operationId; await this.writeDelivery(record) }
    const filename = this.deliveryPartial(record, index)
    let file: fs.promises.FileHandle
    try { file = await fs.promises.open(filename, 'wx+', 0o600) }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
      file = await fs.promises.open(filename, fs.constants.O_RDWR | fs.constants.O_NOFOLLOW)
    }
    try {
      const stat = await file.stat()
      if (!stat.isFile() || stat.size !== 0 || stat.nlink !== 1 || (stat.mode & 0o077) !== 0) throw new Error('calculation_delivery_partial_creation_unresolved')
      await file.sync()
      entry.partial = this.pin(await file.stat(), filename, entry.source.identity)
      await this.syncDirectory(path.dirname(filename))
      await this.writeDelivery(record)
    } finally { await file.close() }
  }
  private async copyDeliveryChunk(record: CalculationDelivery, index: number, operationId: string, sourceRoot: string): Promise<number> {
    const entry = record.files[index]!
    await this.ensureDeliveryPartial(record, index, operationId)
    const source = await fs.promises.open(entry.source.path, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
    let partial: fs.promises.FileHandle
    try { partial = await fs.promises.open(this.deliveryPartial(record, index), fs.constants.O_RDWR | fs.constants.O_NOFOLLOW) }
    catch (error) { await source.close(); throw error }
    const started = Date.now()
    try {
      if (await fs.promises.realpath('/proc/self/fd/' + source.fd) !== entry.source.path || !inside(sourceRoot, entry.source.path) ||
          !this.matchesPin(await source.stat(), entry.source)) throw new Error('calculation_delivery_source_changed')
      const pending = record.pending
      if (pending && (pending.kind !== 'copy' || pending.fileIndex !== index)) throw new Error('calculation_delivery_pending_step_mismatch')
      const step = pending?.kind === 'copy' ? pending : { kind: 'copy' as const, fileIndex: index, operationId,
        offset: entry.committedBytes, length: Math.min(DELIVERY_CHUNK_BYTES, entry.source.size - entry.committedBytes), sha256: '' }
      if (step.length <= 0) return 0
      if (!Number.isSafeInteger(step.offset) || step.offset !== entry.committedBytes || !Number.isSafeInteger(step.length) ||
          step.length > DELIVERY_CHUNK_BYTES || step.offset + step.length > entry.source.size) throw new Error('calculation_delivery_pending_range_invalid')
      const stat = await partial.stat()
      if (!stat.isFile() || stat.nlink !== 1 || stat.dev !== entry.partial!.dev || stat.ino !== entry.partial!.ino ||
          stat.size < step.offset || stat.size > step.offset + step.length || (!pending && !this.matchesPin(stat, entry.partial!))) throw new Error('calculation_delivery_partial_changed')
      const buffer = Buffer.alloc(step.length)
      await this.readExactly(source, buffer, step.offset)
      const expected = createHash('sha256').update(buffer).digest('hex')
      if (pending && step.sha256 !== expected) throw new Error('calculation_delivery_pending_source_changed')
      if (!pending) { step.sha256 = expected; record.pending = step; await this.writeDelivery(record) }
      let alreadyWritten = false
      if (pending && stat.size === step.offset + step.length) {
        await this.readExactly(partial, buffer, step.offset)
        alreadyWritten = createHash('sha256').update(buffer).digest('hex') === expected
        if (!alreadyWritten) await this.readExactly(source, buffer, step.offset)
      }
      if (!alreadyWritten) {
        let written = 0
        while (written < buffer.length) {
          const result = await partial.write(buffer, written, buffer.length - written, step.offset + written)
          if (!result.bytesWritten) throw new Error('calculation_delivery_zero_write')
          written += result.bytesWritten
        }
      }
      await partial.sync()
      await this.readExactly(partial, buffer, step.offset)
      if (createHash('sha256').update(buffer).digest('hex') !== expected || !this.matchesPin(await source.stat(), entry.source)) throw new Error('calculation_delivery_chunk_verification_failed')
      entry.committedBytes = step.offset + step.length
      entry.partial = this.pin(await partial.stat(), this.deliveryPartial(record, index), entry.source.identity)
      record.activeMilliseconds += Math.max(0, Date.now() - started)
      record.pending = null; record.revision++; record.lastError = null
      await this.writeDelivery(record)
      return step.length
    } finally { await source.close(); await partial.close() }
  }
  private async publishDeliveryFiles(record: CalculationDelivery, operationId: string): Promise<void> {
    await this.sourceForDelivery(record)
    const root = await this.deliveryWorkspace(record)
    try {
      for (let index = 0; index < record.files.length; index++) {
        const entry = record.files[index]!
        if (entry.partialReleased) continue
        await this.ensureDeliveryPartial(record, index, operationId)
        const destination = '/proc/self/fd/' + root.fd + '/' + entry.leaf
        const localPath = path.join(record.workspaceRoot, entry.leaf)
        const temporary = this.deliveryPartial(record, index)
        if (!entry.published) {
          record.pending ??= { kind: 'publish', operationId, fileIndex: index }
          if (record.pending.kind !== 'publish' || record.pending.fileIndex !== index) throw new Error('calculation_delivery_pending_publication_mismatch')
          await this.writeDelivery(record)
          await this.options.owners.publishDelivery(record.recipient, record.source.executionId, async () => {
            const currentRoot = await this.deliveryWorkspace(record); await currentRoot.close()
            const stat = await fs.promises.lstat(temporary)
            if (!stat.isFile() || stat.dev !== entry.partial!.dev || stat.ino !== entry.partial!.ino ||
                stat.size !== entry.source.size || stat.mtimeMs !== entry.partial!.mtimeMs) throw new Error('calculation_delivery_partial_changed')
            try {
              const existing = await fs.promises.lstat(destination)
              if (!existing.isFile() || existing.dev !== stat.dev || existing.ino !== stat.ino) throw new Error('calculation_delivery_destination_exists')
            } catch (error) {
              if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
              if (!this.matchesPin(stat, entry.partial!)) throw new Error('calculation_delivery_partial_changed')
              await fs.promises.link(temporary, destination)
            }
            await root.sync()
            entry.published = this.pin(await fs.promises.lstat(destination), localPath, entry.source.identity)
            record.pending = { kind: 'release', operationId: record.pending!.operationId, fileIndex: index }
            await this.writeDelivery(record)
          })
        }
        if (record.pending?.kind !== 'release' || record.pending.fileIndex !== index) throw new Error('calculation_delivery_pending_release_mismatch')
        const destinationFile = await fs.promises.open(destination, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
        try {
          const current = await destinationFile.stat()
          if (!current.isFile() || current.dev !== entry.published!.dev || current.ino !== entry.published!.ino ||
              current.size !== entry.published!.size || current.mtimeMs !== entry.published!.mtimeMs) throw new Error('calculation_delivered_material_changed')
          try {
            const original = await fs.promises.lstat(temporary)
            if (!original.isFile() || original.dev !== current.dev || original.ino !== current.ino) throw new Error('calculation_delivery_partial_changed')
            await fs.promises.unlink(temporary)
            await this.syncDirectory(path.dirname(temporary))
          } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
          entry.published = this.pin(await destinationFile.stat(), localPath, entry.source.identity)
          entry.partialReleased = true; record.pending = null; record.revision++
          await this.writeDelivery(record)
        } finally { await destinationFile.close() }
      }
      await this.sourceForDelivery(record)
      record.state = 'completed'
      await this.validateDelivered(record)
      await this.writeDelivery(record)
    } finally { await root.close() }
  }
  private async settleDeliveryStep(record: CalculationDelivery, operationId: string): Promise<JsonObject> {
    if (record.pending) throw new Error('calculation_delivery_original_step_unresolved')
    const admitted = await this.deliveryOperations.read(operationId, record.recipient)
    const request = object(admitted.request)
    if (request.deliveryId !== record.deliveryId || request.action !== 'advance_saved_calculation_delivery') throw new Error('calculation_delivery_operation_binding_changed')
    if (admitted.state === 'completed') return object(admitted.response)
    const result = { ...this.deliveryView(record), originalStepOperationId: operationId }
    await this.deliveryOperations.complete(operationId, record.recipient, admitted.request, result)
    return result
  }
  /** Each admitted advance is bounded and retains its original outcome. The
   * run driver uses the same path, with Host restriction checks between chunks. */
  async advanceDelivery(operationId: string, caller: ParticipantBinding, deliveryId: string, expectedRevision: number,
    shouldPause: () => Promise<boolean> = async () => false): Promise<JsonObject> {
    string(operationId)
    if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 0) throw new Error('calculation_delivery_revision_required')
    return this.locked('delivery:' + caller.executionId + ':' + deliveryId, async () => {
      const record = await this.deliveryRecord(caller, deliveryId)
      await this.options.owners.authorizeDelivery(caller, record.source.executionId)
      const admitted = await this.deliveryOperations.begin(operationId, caller, { action: 'advance_saved_calculation_delivery', deliveryId, expectedRevision })
      if (admitted.state === 'completed') return object(admitted.response)
      try {
        const recipientRoot = await this.deliveryWorkspace(record); await recipientRoot.close()
        if (record.lastOperationId && record.lastOperationId !== operationId) {
          const original = await this.deliveryOperations.read(record.lastOperationId, caller)
          if (original.state !== 'completed') {
            const source = await this.sourceForDelivery(record)
            if (record.pending?.kind === 'copy') await this.copyDeliveryChunk(record, record.pending.fileIndex, record.pending.operationId, source.workspaceRoot)
            else if (record.pending || record.state === 'publishing') await this.publishDeliveryFiles(record, record.lastOperationId)
            await this.settleDeliveryStep(record, record.lastOperationId)
          }
        }
        if (record.state === 'completed') { await this.validateDelivered(record); return this.settleDeliveryStep(record, operationId) }
        if (record.lastOperationId === operationId && record.pending) {
          const source = await this.sourceForDelivery(record)
          if (record.pending.kind === 'copy') await this.copyDeliveryChunk(record, record.pending.fileIndex, record.pending.operationId, source.workspaceRoot)
          else await this.publishDeliveryFiles(record, operationId)
          return this.settleDeliveryStep(record, operationId)
        }
        if (record.revision !== expectedRevision || (record.lastOperationId === operationId && !record.pending)) return this.settleDeliveryStep(record, operationId)
        if (await shouldPause()) return this.settleDeliveryStep(record, operationId)
        const originalPending = record.pending
        record.lastOperationId = operationId
        const source = await this.sourceForDelivery(record)
        const root = await this.deliveryWorkspace(record); await root.close()
        record.state = record.state === 'prepared' ? 'receiving' : record.state
        await this.writeDelivery(record)
        if (originalPending?.kind === 'copy') {
          await this.copyDeliveryChunk(record, originalPending.fileIndex, originalPending.operationId, source.workspaceRoot)
          return this.settleDeliveryStep(record, operationId)
        }
        if (originalPending || record.state === 'publishing') {
          await this.publishDeliveryFiles(record, operationId)
          return this.settleDeliveryStep(record, operationId)
        }
        let bytes = 0
        for (let index = 0; index < record.files.length && bytes < DELIVERY_ADVANCE_BYTES; index++) {
          const entry = record.files[index]!
          await this.ensureDeliveryPartial(record, index, operationId)
          while (entry.committedBytes < entry.source.size && bytes < DELIVERY_ADVANCE_BYTES) {
            if (await shouldPause()) return this.settleDeliveryStep(record, operationId)
            bytes += await this.copyDeliveryChunk(record, index, operationId, source.workspaceRoot)
          }
        }
        if (record.files.every(file => file.committedBytes === file.source.size) && !(await shouldPause())) {
          record.state = 'publishing'; await this.writeDelivery(record)
          await this.publishDeliveryFiles(record, operationId)
        }
        return this.settleDeliveryStep(record, operationId)
      } catch (error) {
        record.lastError = error instanceof Error ? error.message : 'calculation_delivery_unresolved'
        await this.writeDelivery(record)
        throw error
      }
    })
  }
  /** One normal I/O request drives the useful transfer; it never needs a model
   * turn per chunk. The Host supplies a restriction predicate independent of
   * draining this admitted operation. A stopped run has an exact final response;
   * later authorized continuation uses a new run, preserving the original one. */
  async runDelivery(operationId: string, caller: ParticipantBinding, deliveryId: string, expectedRevision: number,
    shouldPause: () => Promise<boolean>): Promise<JsonObject> {
    string(operationId); binding(caller); string(deliveryId)
    if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 0) throw new Error('calculation_delivery_revision_required')
    return this.locked('delivery-run:' + caller.executionId + ':' + deliveryId, async () => {
      const request = { action: 'run_saved_calculation_delivery', deliveryId, expectedRevision }
      const admitted = await this.deliveryOperations.begin(operationId, caller, request)
      if (admitted.state === 'completed') return object(admitted.response)
      let view = await this.readDelivery(caller, deliveryId)
      if (admitted.state === 'new' && Number(view.revision) !== expectedRevision) {
        const result = { ...view, runOperationId: operationId, runState: 'not_started', reason: 'delivery_revision_changed' }
        await this.deliveryOperations.complete(operationId, caller, request, result)
        return result
      }
      while (view.state !== 'completed' && !(await shouldPause())) {
        const revision = Number(view.revision)
        const stepOperationId = 'delivery-step-' + digest([operationId, deliveryId, revision])
        view = await this.advanceDelivery(stepOperationId, caller, deliveryId, revision, shouldPause)
        if (view.state !== 'completed' && Number(view.revision) === revision) {
          if (await shouldPause()) break
          // A different caller may have settled this original no-progress step.
          // Read the durable position once; never spin or invent another effect.
          const current = await this.readDelivery(caller, deliveryId)
          if (Number(current.revision) === revision && current.state !== 'completed') throw new Error('calculation_delivery_no_progress')
          view = current
        }
      }
      const result = { ...view, runOperationId: operationId,
        runState: view.state === 'completed' ? 'completed' : 'suspended',
        reason: view.state === 'completed' ? null : 'host_execution_restricted' }
      await this.deliveryOperations.complete(operationId, caller, request, result)
      return result
    })
  }
  async protectedMaterials(executionId: string): Promise<JsonObject[]> {
    const materials: JsonObject[] = (await this.listForExecution(executionId)).map(record => ({
      calculationId: record.plan.calculationId, originalExecution: record.registeredBy, source: record.plan.source,
      inputs: record.plan.inputs, progress: record.plan.progress, qualification: record.plan.qualification.evidence, resumeInputs: record.plan.resume.needed,
      resumptionBasis: record.plan.resumeFrom ?? null,
      localResumeMaterials: record.plan.resumeMaterials ?? null,
      stateReceiptPath: record.plan.stateReceiptPath, savedOrFinalFiles: record.retainedTerminal?.files ?? [],
      disposition: record.observation?.disposition ?? 'unresolved',
    }))
    const directory = path.join(this.options.directory, digest(executionId))
    let names: string[]
    try { names = await fs.promises.readdir(directory) }
    catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return materials; throw error }
    for (const name of names.filter(name => /^[a-f0-9]{64}\.delivery\.json$/.test(name))) {
      const raw = object(await this.readJson(path.join(directory, name), RECORD_LIMIT, true)) as unknown as CalculationDelivery
      if (raw.recipient.executionId !== executionId) throw new Error('calculation_delivery_binding_changed')
      const delivery = await this.deliveryRecord(raw.recipient, raw.deliveryId)
      materials.push({ deliveryId: delivery.deliveryId, recipient: delivery.recipient, source: delivery.source,
        state: delivery.state, originalOperationId: delivery.originalOperationId, lastAdvanceOperationId: delivery.lastOperationId,
        pendingOriginalStep: delivery.pending,
        deliveredFiles: delivery.files.map(file => file.published).filter(file => file !== null),
        neededPrivateLeaves: delivery.files.flatMap((file, index) => file.partialReleased || !file.createOperationId ? [] : [{
          path: this.deliveryPartial(delivery, index), originalCreationOperationId: file.createOperationId,
          observedIdentity: file.partial, committedBytes: file.committedBytes }]) })
    }
    return materials
  }
}
export function participantCalculationCustodyUsage(): JsonObject {
  return {
    actions: ['launch', 'register', 'read', 'list', 'continuation', 'delivery_prepare', 'delivery_read', 'delivery_advance', 'delivery_run'],
    calculationTools: 'When present, calculationTools.engineering.guide leads to custom programs, checks, recovery and helper assistance. A non-null nativeSdk there pins the C++ and Rust tools. Follow expressionCpu when available for compiled recurrences. For supplied operations, run /usr/bin/python3 -I -B "$entry" usage with an entrypoint from calculationTools.operations and follow managed.guides.start. Use check to get the exact program and pin for the supplied managed calculations. If unavailable, keep using suitable workspace programs. Copy calculationTools.calculationPackage into plan.parameters.calculationPackage to pin the same package ID and manifest SHA-256 through qualification, launch and resume. For a supplied method retain its exact program. For a custom calculation retain your own program and dependencies. Check mathematical validity and measure useful performance independently.',
    design: calculationDesignUsage,
    trial_owned: 'For your own bounded unregistered trial, use the exact interrupt_owned selector with plan={interruptOwned:true,trialOwned:true} and the formatted source_command. The launcher and target must be the same member under original custody. Require trial_owned=true and actual control, saved and resumed terminal receipts before relying on recovery. See engineering/recovery.md.',
    interrupt_owned: 'Check dependencies and other consumers first. Use list with execution_id and native_thread_id for an offered interrupt_owned selector. Use action=interrupt and plan={interruptOwned:true}, with execution_id, native_thread_id, custody_id, item_id, process_id and calculation_id for a registration. A root may target itself or its own helper. Helpers may target only themselves. Use existing shared direction for a shared run. Never use this for qualification. Reconcile uncertain effects by readOperation, poll for actual exit, collect outputs and use read or continuation for registered material.',
    memoryProjection: 'Even for a plain command, action=usage plan={memoryProjection:{measuredEntries,measuredBytes,nextEntries,overlapBytes,residentBytes}} scales your pilot. Include every simultaneous copy and scratch allocation outside the next layer in overlapBytes. residentBytes counts only its already resident part. Use decimal strings for large integers. No launch.',
    storage: 'workspaceAvailableBytes is free space on the guest filesystem. physical.physicalAvailableBytes is shared backing space only when physical.state is observed. sharedMemory observes the shared guest. availableBytes includes reclaimable pages. Using them can evict scientific data and stall others. fullStallPercent10s measures recent memory stalls. contention gives CPU, I/O and memory some-stall percentages over 10s, not utilization. writer.waiting and oldest_ms indicate delayed shared writes. Observe your own peak and growth during the run and project the next expansion alongside other active work. No reading reserves resources.',
    launch: { required: ['action', 'plan'], fields: 'Use the registration plan below. Supply a stable calculationId and the applicable evidence for stopping and resuming. For bound inline source, the Host can fill command, runToken and cwd.',
      meaning: 'Launch the supported calculation in your current workspace with one call. The Host records the plan before the native command starts. finish_local is the default. If a reply is lost, repeat the same launch with the same calculationId and inputs.',
      result: 'Use execution_id and calculation_id to read the original run and its result. A confirmed existing launch returns its native target. An uncertain original stays unresolved until its state can be established.',
      retained_schema: 'If your action enum predates launch, use action=register with launch:true inside plan. That is the same single launch action.' },
    register: { required: ['action', 'plan'], plan_fields: ['calculationId', 'runToken', 'purpose', 'cwd',
      'source', 'parameters', 'inputs', 'progress', 'stop', 'qualification', 'stateReceiptPath', 'resume'],
      optional_plan_fields: ['command', 'resumeFrom', 'resumeMaterials', 'quotaPolicy', 'design'],
      quotaPolicy: 'New registrations default to finish_local. A supported finite local command already running can finish during a quota-only hold. Put steps with known inputs and a predetermined endpoint in the same invocation. Set quotaPolicy to checkpoint if the job should save and stop when inference pauses. Operator and maintenance stops, including account switches, still checkpoint running jobs. Read the original calculation or use continuation to recover the result. Older registrations with no stored policy use checkpoint.',
      failure: 'A rejected registration reports its stage and safe owner code. registration_effect=none means this call did not publish a registration. With an unconfirmed publication, recover the original operation and read the exact record before acting.',
      source_and_input: { reference: 'exact source/owner reference', identity: 'immutable source/input identity' },
      stop: { action: 'write with explicit chars, or interrupt; no automatic terminate fallback' },
      qualification: { required: ['sourceIdentity', 'evidence', 'stoppingMechanism', 'resumptionMechanism', 'repeatedWorkBound', 'compatibility'],
        evidence: 'Actual custody_reference returned by rh_mission_calculation: participant-operation:<original execution>#<original operation>, identity sha256:<original request digest>. Include the exact known source_command in those original controls/polls; native sourceCommandMatches must be true. Join supported control, settled saved terminal and actual resumption using that saved basis.',
        meaning: 'retained actual demonstrated stopping/resumption evidence, not certification created by registration' },
      resume: { owner: 'actual continuation owner', instructions: 'exact supported use of saved computation', needed: 'retained material references' },
      meaning: 'Prepare one single-use plan before native launch. Exact command includes a unique runToken. Native history binds actual item/process separately; ambiguous or unavailable binding remains unresolved.' },
    inline_source_route: {
      trial: {
        effect: 'Format a bounded qualification trial. The Host retains the request and reply. A supplied package pin is checked for trialCommand. No trial file reads, launch, registration or qualification. Keep credentials out.',
        command: { call: { action: 'usage', plan: { trialCommand: { program: 'exact inline text', metadata: 'object with metadata_fields' } } },
          metadata_fields: INLINE_FIELDS,
          fields: 'Supply exactly those keys. Limit program plus metadata to 64 KiB. Use the sha256: identity of the exact UTF-8 program, a fresh runToken of at least 16 non-space characters, ordered input materials and distinct absolute progress.reference and stateReceiptPath. For a fresh trial use null for both resume fields.',
          result: 'Use the decoded source_command unchanged for the authorized private trial and for the original source comparison in the trial control and polls. Inspect the program yourself before running it. A Mission stop can also pause the director. On SIGTERM settle children and exit the wrapper without waiting for another signal. A saved checkpoint alone cannot demonstrate an actual interrupt.' },
        resume: { call: { action: 'usage', plan: { trialResume: { executionId: 'original execution ID', receipt: 'full saved receipt object up to 1 MiB' } } },
          result: 'After a settled saved trial, use the returned resumeFrom in trialCommand with fresh token and paths. Formatting a saved basis does not check availability. Keep the original source, parameters and pin. Use actual delivery when needed. Match a successful resumed terminal poll. For already registered work use continuation instead.' },
      },
      source: 'capture-artifact:<capture id>#<artifact ordinal>, identity sha256:<actual blob digest>; reusable inline program, distinct from its invocation',
      command: 'The Host can derive the exact command from retained program bytes. With action=launch the researcher’s native session runs it. Plain register prepares the plan for a separate native launch.',
      metadata: 'The inline program receives RH_CALCULATION_STATE JSON with calculationId, runToken, sourceIdentity, parameters, inputs, progress, stateReceiptPath, resumeFrom and resumeMaterials (both null for fresh work). Store program bytes unchanged, including whitespace. Use rh_mission_message pack_files for the program, inputs and resume.needed materials. For each, reference is files[].artifact_handle and identity is sha256: followed by files[].sha256. Local filenames are separate from retained references.',
      scope: 'Exact inline bytes and invocation metadata are bound. Transitive mutable dependencies and semantic safety are not certified. Other calculation owners require their actual supported bindings.',
    },
    read: { required: CALCULATION_READ_FIELDS, meaning: 'Read a registered calculation using its owning execution_id and plan.calculationId. Use list with that execution_id to discover its registrations.',
      diagnostics: 'execution reports the observed command and receipt state. Inspect the original command for unverified results. progress is workload-reported, with estimates at the sample, never proof of liveness, saved work or mathematical correctness.',
      progress: { identity: PROGRESS_SCHEMA, reference: 'Absolute workspace path. Atomically replace one JSON object at this path, with schemaVersion equal to the progress identity.',
        fields: ['schemaVersion', 'calculationId', 'runToken', 'sourceIdentity', 'unit', 'completed', 'total', 'elapsedSeconds'],
        rate: 'Use cumulative integer counts for one unit, elapsedSeconds for this invocation and initialCompleted for recovered units on resume.',
        optional_layer: 'For a growing layer report the five memoryProjection fields inside layer and optionally cumulative bytesTouched and outputBytes in this invocation. diagnostics.progress.layer.next scales that sample for nextEntries. Storage and progress are independent samples. Verify freshness before relying on overlap and resident bytes.',
        optional_failureCode: FAILURE_CODES } },
    list: { required: LIST_FIELDS, optional: ['native_thread_id', ...COMMAND_FILTERS], meaning: LIST_GUIDANCE },
    continuation: { required: ['action', 'execution_id', 'calculation_id'], meaning: 'Read verified saved or completed material. historical_material_unavailable preserves a prior terminal outcome whose files are no longer available. For a finish_local command that exited with settled descendants and an unverifiable workload result, exited_without_verified_result gives the original target, exit code and diagnostic. Resume instructions are returned only for a verified saved checkpoint. Check that any original package pin is still available. A successor needs a new calculationId, run token and paths. Preserve the original calculationId inside resumeFrom.' },
    delivery_prepare: { required: ['action', 'source_execution_id', 'calculation_id'], meaning: 'Selects the exact retained saved outcome and reports size before copying all its needed files into the authorized current execution workspace. Same-filesystem publication only.' },
    delivery_read: { required: ['action', 'delivery_id'], meaning: 'Fresh progress and completed local mapping; unfinished mappings are never offered as resume inputs.' },
    delivery_advance: { required: ['action', 'delivery_id', 'expected_revision'], meaning: 'Original tool operation owns a bounded advance. At most 64 MiB per call with durable 8 MiB copy/readback chunks. Code-mode may continue from returned revisions; uncertain steps reconcile original IDs before new work.' },
    delivery_run: { required: ['action', 'delivery_id', 'expected_revision'], meaning: 'One normal request drives the bounded advances until completion or the Host restriction boundary. Progress remains readable concurrently. A suspended run preserves its original outcome; a later authorized run continues the same delivery without repeated model turns for I/O.' },
    resumeMaterials: 'Use the exact completed {deliveryId,recipientExecutionId,files:[{sourcePath,size,identity,path}]} separately from unchanged resumeFrom. The program must consume these actual local paths and report resumedMaterials. Copied bytes do not certify an opaque scientific identity.',
    state_receipt: { schemaVersion: 'workstation_control.rh_calculation_state.v1',
      required: ['schemaVersion', 'calculationId', 'runToken', 'sourceIdentity', 'parameters', 'inputs', 'revision', 'disposition',
        'exitCode', 'progress', 'files', 'continuation', 'resumedFrom', 'resumedMaterials'],
      resumedFrom: 'null for fresh work, otherwise actual consumed saved basis {executionId,calculationId,runToken,sourceIdentity,receiptDigest,files,progress}; must match invocation resumeFrom and the exact retained saved outcome. A separate fresh run is not resumption.',
      resumedMaterials: 'null when no delivery is used; otherwise exactly the consumed invocation resumeMaterials mapping. Original saved basis paths and receiptDigest remain unchanged.',
      disposition: 'saved or completed, written atomically after referenced bytes are durable; completed continuation is null',
      files: 'nonempty array of {path,size,identity}; actual required state/result, within original workspace',
      limits: 'bounded metadata; no bulk payload in the receipt; mathematical meaning and resume compatibility belong to the qualified workload' },
    stopping: 'A pause holds new work and checks the exact original command. During a quota-only hold, a supported running finish_local command can finish. Other pauses use its registered checkpoint action. An explicit operator or maintenance pause can park a naturally failed finish_local command when its original nonzero exit and settled descendants are confirmed and its receipt is absent. Its calculation result stays unresolved. Completion requires a matching workload receipt. Unknown commands remain pending.',
  }
}

