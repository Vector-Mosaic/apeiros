import { createHash, randomBytes, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual } from 'node:util'

import { hasQualifiedCanonicalStartupFailure, isManagedParticipantLostSession, type ManagedParticipantLostSession, type ManagedParticipantCommand, type ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject } from './mission-bridge.js'
import { validDecision, validateContinuation, type ContinuationBinding, type TurnDecision, type TurnProgress } from './participant-continuation.js'
import { ParticipantStateFiles, type ParticipantPublication } from './participant-state-files.js'

export type ParticipantRole = 'role1' | 'executive' | 'researcher' | 'helper' | 'advisory' | 'candidate_a1_reviewer' | 'admission_reviewer' | 'admitter' | 'closeout'
/** Core's continuing responsibility identity, independent of its current holder. */
export function role1ResponsibilityId(missionId: string): string { return `${missionId}.role1` }

export type ParticipantExecutionPhase =
  | 'dispatch_prepared' | 'dispatch_authorized' | 'starting' | 'materialized' | 'running' | 'suspending'
  | 'suspended' | 'retiring' | 'execution_custody' | 'retired' | 'completed' | 'failed' | 'unknown'

/** Immutable evidence retained by a new recovery operation, never an old RPC's response. */
export interface ParticipantRecoveryReference {
  operationId: string
  requestDigest: string
  evidence: { handle: string; operationId: string; payloadSha256: string; totalBytes: number }
}

export type ParticipantCodeModeRuntimeFailure = 'start_rejected' | 'interrupted_before_assignment'
  | 'stream_closed' | 'session_closed' | 'replaced_after_yield'

/** Both leave an unassigned collection with no admitted poll. Only a
 * pre-dispatch refusal establishes that the runtime rejected the start. */
export function unassignedRuntimeFailure(failure: unknown): failure is 'start_rejected' | 'interrupted_before_assignment' {
  return failure === 'start_rejected' || failure === 'interrupted_before_assignment'
}

export type ParticipantCodeModeResolution = {
  kind: 'not_admitted_terminal_preserved'
  recovery: ParticipantRecoveryReference
  originalOperationId: string
  terminalResultSha256: string
} | {
  kind: 'interrupted_by_service_closure'
  recovery: ParticipantRecoveryReference
  originalYieldsSha256: string
  interruptedMissingCell?: true
  runtimeFailure?: ParticipantCodeModeRuntimeFailure
}

export interface ParticipantClosedCustodyRecovery {
  kind: 'external_containment_reconciled'
  recovery: ParticipantRecoveryReference
}

/** Compact collection head; exact original responses have separate operation custody. */
export interface ParticipantCodeModeCollection {
  custodyId: string
  turnId: string
  callId: string
  cellId: string | null
  ordinal: number
  pendingOperationId: string | null
  pendingAction?: 'poll' | 'terminate'
  lastRetainedOperationId: string | null
  collected: boolean
  /** Stopped recovery disposition. Original collection and acknowledgement history stays in this head. */
  resolution?: ParticipantCodeModeResolution
}

/** Actual commands retained when the Host closes their original native session. */
export interface ParticipantClosedNativeCustody {
  lostSession?: ManagedParticipantLostSession
  unsubmittedInitialTurnSha256?: string
  custodyId: string
  executionId: string
  nativeThreadId: string
  closedAt: string
  /** Actual native registration counter; absent legacy knowledge stays null. */
  finalCommandSequence: number | null
  commands: ManagedParticipantCommand[]
}

/** Native execution within its parent's responsibility, never another scientific participant. */
export interface ParticipantNativeHelperCustody {
  nativeThreadId: string
  parentThreadId: string
  nativeCustodyId: string
  nativeCodeModeCollections: Record<string, ParticipantCodeModeCollection>
  closedNativeCustodies: Record<string, ParticipantClosedNativeCustody>
}

export interface ParticipantNativeHelperMember {
  threadId: string
  parentThreadId: string
  custodyId: string
}

/** Held turns to compare with the next native census. None is a launch request. */
export interface ParticipantParkedHelpers {
  rootCustodyId: string
  /** Omitted for a direct child. Only a Role1 grandchild has an intermediate
   * native parent, whose exact original custody must survive another park. */
  turns: Array<{ threadId: string; custodyId: string; turnId: string; via?: { threadId: string; custodyId: string } }>
}

/** Physical custody, not the scientific authority or current responsibility. */
export interface ParticipantExecutionRecord {
  participantId: string
  executionId: string
  nativeThreadId: string | null
  /** Exact native execution-session custody, supplied by materialization only. */
  nativeCustodyId: string | null
  nativeCodeModeCollections: Record<string, ParticipantCodeModeCollection>
  closedNativeCustodies: Record<string, ParticipantClosedNativeCustody>
  /** Omission is historical absence of this inventory, not proof of tree closure. */
  nativeHelpers?: Record<string, ParticipantNativeHelperCustody>
  /** Each closed parent Session survives another park until its own delivery is settled. */
  parkedHelperTurns?: ParticipantParkedHelpers[]
  /** External containment provenance; ordinary Host-close originals have no such entry. */
  closedNativeCustodyRecovery?: Record<string, ParticipantClosedCustodyRecovery>
  /** The bound native Session closed before receiving its first scientific turn. */
  unstartedTurnFailure?: ParticipantRecoveryReference
  /** Cross-owner recovery admission fences native startup until its exact operation is reconciled. */
  pendingStoppedRecovery?: ParticipantRecoveryReference
  launchId: string
  dispatchId: string
  /** Original physical dispatch identity. Core's current assignment authority
   * can change without replacing this participant, request or native family. */
  responsibilityId: string
  assignmentId: string | null
  role: ParticipantRole
  workspaceRoot: string
  phase: ParticipantExecutionPhase
  continuation?: ContinuationBinding
  turnProgress?: TurnProgress
  /** Historical controls only. Never replay these as mail or admission policy. */
  pendingHandbacks?: TurnDecision[]
  reportedHandback?: string
  retainedWait?: { decision: TurnDecision; state: TurnProgress['state']; reason?: string; reportedHandback?: string }
  /** Immutable locator of the predecessor's transfer. Only the original owners can prove it applied. */
  transferOperationId?: string
  /** If supervision had moved, preserve the actual responsibility at that
   * holder change as well as the original custody identity. */
  transferResponsibilityId?: string
  request: ManagedParticipantRequest
  originalOperationId: string
  dispatchRequest: JsonObject
  formalGrant: JsonObject | null
  observationIncarnations: string[]
  openingPortions: Array<{ handle: string; text: string }>
  disposition: 'prepare' | 'continue' | 'suspend' | 'stop'
  failure: JsonObject | null
  lastNativeState: JsonObject | null
  createdAt: string
  updatedAt: string
}

export interface ParticipantHostState {
  schemaVersion: 'workstation_control.rh_participant_host_state.v1'
  missionId: string
  queryCursorKey: string
  bootstrapOperationId: string
  executions: Record<string, ParticipantExecutionRecord>
  materialCustodyFailures: JsonObject[]
  updatedAt: string
}

/** Stopped metadata from this storage owner, never a claim that runtime,
 * calculation, direction, input or Core owners are ready for selection/resume. */
export interface StoppedParticipantCustodySnapshot {
  schema_version: 'workstation_control.rh_stopped_participant_custody.v1'
  mission_id: string
  participant_index_sha256: string
  material_custody_failures_count: number
  material_custody_failures_sha256: string
  executions: Array<{
    executionId: string
    participantId: string
    nativeThreadId: string | null
    nativeCustodyId: string | null
    workspaceRoot: string
    phase: ParticipantExecutionPhase
    failure: JsonObject | null
    observationIncarnations: string[]
    lastNativeState: JsonObject | null
    requestMode: ManagedParticipantRequest['mode']
    requestObjectiveSha256: string
    requestBindingMetadata: ReturnType<typeof participantRequestBindingMetadata>
    closedNativeCustody: ParticipantClosedNativeCustody | null
    closedNativeCustodyRecovery: ParticipantClosedCustodyRecovery | null
    pendingStoppedRecovery: ParticipantRecoveryReference | null
    pendingNativeOutputCollections: number
    nativeHelpers: Array<{ nativeThreadId: string; parentThreadId: string; nativeCustodyId: string;
      closedNativeCustody: ParticipantClosedNativeCustody | null; pendingNativeOutputCollections: number }>
  }>
}

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function required(value: unknown, label: string): asserts value is string {
  if (typeof value !== 'string' || value.length === 0 || value.trim() !== value) throw new Error(`Invalid ${label}`)
}

function exact(value: Record<string, unknown>, fields: readonly string[]): boolean {
  return Object.keys(value).length === fields.length && fields.every(field => Object.hasOwn(value, field))
}

export function validateParticipantRecoveryReference(value: unknown): asserts value is ParticipantRecoveryReference {
  if (!record(value) || !exact(value, ['operationId', 'requestDigest', 'evidence']) || !record(value.evidence)
      || !exact(value.evidence, ['handle', 'operationId', 'payloadSha256', 'totalBytes'])) throw new Error('Invalid participant recovery reference')
  required(value.operationId, 'recovery operation')
  required(value.evidence.handle, 'recovery evidence handle')
  required(value.evidence.operationId, 'recovery evidence operation')
  if (typeof value.requestDigest !== 'string' || !/^[a-f0-9]{64}$/.test(value.requestDigest)
      || typeof value.evidence.payloadSha256 !== 'string' || !/^[a-f0-9]{64}$/.test(value.evidence.payloadSha256)
      || !Number.isSafeInteger(value.evidence.totalBytes) || (value.evidence.totalBytes as number) <= 0
      || value.evidence.operationId === value.operationId) throw new Error('Invalid participant recovery evidence')
}

/** Runtime loss before any successful owner collection. An assigned cell
 * needs its original unopened or unanswered poll, verified by the output owner. */
export function matchesRuntimeFailureHead(head: ParticipantCodeModeCollection, failure: unknown): boolean {
  if (head.ordinal !== 0 || head.collected !== false || head.lastRetainedOperationId !== null
      || Object.hasOwn(head, 'pendingAction')) return false
  if (unassignedRuntimeFailure(failure)) return head.cellId === null && head.pendingOperationId === null
  return (failure === 'stream_closed' || failure === 'session_closed' || failure === 'replaced_after_yield')
    && typeof head.cellId === 'string' && /^(?:g\d+:)?\d+$/.test(head.cellId)
    && typeof head.pendingOperationId === 'string' && /^[a-f0-9]{64}$/.test(head.pendingOperationId)
}

function validateCollectionResolution(head: ParticipantCodeModeCollection): void {
  const value: unknown = head.resolution
  if (record(value) && value.kind === 'interrupted_by_service_closure') {
    if (Object.hasOwn(value, 'runtimeFailure')) {
      if (!exact(value, ['kind', 'recovery', 'originalYieldsSha256', 'runtimeFailure'])
          || !matchesRuntimeFailureHead(head, value.runtimeFailure)
          || typeof value.originalYieldsSha256 !== 'string' || !/^[a-f0-9]{64}$/.test(value.originalYieldsSha256)
          || unassignedRuntimeFailure(value.runtimeFailure) !== (value.originalYieldsSha256 === emptyPollInventorySha256)) {
        throw new Error('Invalid interrupted native collection')
      }
      validateParticipantRecoveryReference(value.recovery)
      return
    }
    if (value.interruptedMissingCell === true) {
      if (!exact(value, ['kind', 'recovery', 'originalYieldsSha256', 'interruptedMissingCell']) || head.collected || head.cellId === null
          || head.ordinal !== 0 || head.lastRetainedOperationId !== null
          || typeof head.pendingOperationId !== 'string' || head.pendingOperationId.length === 0
          || head.pendingOperationId.trim() !== head.pendingOperationId
          || head.pendingAction !== undefined || typeof value.originalYieldsSha256 !== 'string'
          || !/^[a-f0-9]{64}$/.test(value.originalYieldsSha256)) throw new Error('Invalid interrupted native collection')
      validateParticipantRecoveryReference(value.recovery)
      return
    }
    if (!exact(value, ['kind','recovery','originalYieldsSha256']) || head.collected || head.cellId === null
        || head.ordinal < 1 || !head.lastRetainedOperationId || typeof value.originalYieldsSha256 !== 'string'
        || !/^[a-f0-9]{64}$/.test(value.originalYieldsSha256)) throw new Error('Invalid interrupted native collection')
    validateParticipantRecoveryReference(value.recovery)
    return
  }
  if (!record(value) || !exact(value, ['kind', 'recovery', 'originalOperationId', 'terminalResultSha256'])
      || value.kind !== 'not_admitted_terminal_preserved' || head.collected || head.cellId === null
      || typeof value.originalOperationId !== 'string' || value.originalOperationId !== head.pendingOperationId
      || typeof value.terminalResultSha256 !== 'string' || !/^[a-f0-9]{64}$/.test(value.terminalResultSha256)) {
    throw new Error('Invalid native code-mode terminal preservation')
  }
  validateParticipantRecoveryReference(value.recovery)
  required(value.originalOperationId, 'original rejected collection operation')
}

/** Operational closure can preserve an interrupted program whose original has no terminal result. */
export function isCollectionSettled(head: ParticipantCodeModeCollection): boolean {
  if (head.resolution !== undefined) { validateCollectionResolution(head); return true }
  return head.collected
}

type ExecutionPayload = Pick<ParticipantExecutionRecord, 'request' | 'openingPortions' | 'dispatchRequest' | 'formalGrant' | 'closedNativeCustodies'> & {
  nativeHelperClosedCustodies?: Record<string, Record<string, ParticipantClosedNativeCustody>>
}
type ExecutionControl = Omit<ParticipantExecutionRecord, keyof ExecutionPayload | 'nativeHelpers'> & {
  nativeHelpers?: Record<string, Omit<ParticipantNativeHelperCustody, 'closedNativeCustodies'>>
}
interface DiskIndex extends Omit<ParticipantHostState, 'schemaVersion' | 'executions'> {
  schemaVersion: 'workstation_control.rh_participant_host_index.v2'
  executions: Record<string, { controlSha256: string }>
}
interface PayloadReference { payload: ExecutionPayload; sha256: string }
interface ControlReference { sha256: string; text: string }

const payloadKeys = ['request', 'openingPortions', 'dispatchRequest', 'formalGrant', 'closedNativeCustodies'] as const
const digest = (value: string): string => createHash('sha256').update(value).digest('hex')
const emptyPollInventorySha256 = digest('[]')
const json = (value: unknown): string => `${JSON.stringify(value)}\n`

/** Operational path bindings and digests, never scientific inputs or tool bodies. */
export function participantRequestBindingMetadata(request: ManagedParticipantRequest) {
  return {
    mode: request.mode,
    instructionHierarchy: request.instructionHierarchy ? {
      authorityRoot: request.instructionHierarchy.authorityRoot,
      targetPath: request.instructionHierarchy.targetPath,
      instructionFileName: request.instructionHierarchy.instructionFileName ?? 'AGENTS.md',
    } : null,
    environments: (request.environments ?? []).map(environment => ({
      environmentId: environment.environmentId, cwd: environment.cwd,
    })),
    capabilityRoots: (request.selectedCapabilities?.localRoots ?? []).map(root => ({
      kind: root.kind, id: root.id,
      location: { type: root.location.type, environmentId: root.location.environmentId, path: root.location.path },
    })),
    developerInstructionsSha256: digest(request.developerInstructions),
    initialContextTextSha256: digest(request.initialContextText ?? ''),
    dynamicToolsSha256: digest(JSON.stringify(request.dynamicTools ?? [])),
    selectedCapabilitiesSha256: digest(JSON.stringify(request.selectedCapabilities ?? null)),
  }
}

function freeze<T>(value: T): T {
  if (value !== null && typeof value === 'object' && !Object.isFrozen(value)) {
    for (const child of Object.values(value)) freeze(child)
    Object.freeze(value)
  }
  return value
}

function payloadOf(value: ParticipantExecutionRecord): ExecutionPayload {
  return { request: value.request, openingPortions: value.openingPortions, dispatchRequest: value.dispatchRequest, formalGrant: value.formalGrant,
    closedNativeCustodies: value.closedNativeCustodies,
    ...(value.nativeHelpers === undefined ? {} : { nativeHelperClosedCustodies: Object.fromEntries(
      Object.entries(value.nativeHelpers).map(([id, helper]) => [id, helper.closedNativeCustodies])) }) }
}

function controlOf(value: ParticipantExecutionRecord): ExecutionControl {
  const { request: _request, openingPortions: _portions, dispatchRequest: _dispatch, formalGrant: _grant,
    closedNativeCustodies: _closed, nativeHelpers, ...control } = value
  return { ...control, ...(nativeHelpers === undefined ? {} : { nativeHelpers: Object.fromEntries(
    Object.entries(nativeHelpers).map(([id, helper]) => {
      const { closedNativeCustodies: _helperClosed, ...mutable } = helper
      return [id, mutable]
    })) }) }
}

function serializeControl(missionId: string, executionId: string, immutablePayloadSha256: string, execution: ParticipantExecutionRecord): string {
  return json({ schemaVersion: 'workstation_control.rh_participant_control.v1', missionId, executionId,
    immutablePayloadSha256, control: controlOf(execution) })
}

function composeExecution(control: ExecutionControl, payload: ExecutionPayload): ParticipantExecutionRecord {
  const { nativeHelperClosedCustodies, ...originalPayload } = payload
  const { nativeHelpers, ...mutable } = control
  if (nativeHelpers === undefined && nativeHelperClosedCustodies !== undefined) {
    throw new Error('Native helper immutable custody has no control inventory')
  }
  if (nativeHelpers !== undefined && (!record(nativeHelperClosedCustodies)
      || Object.keys(nativeHelpers).length !== Object.keys(nativeHelperClosedCustodies).length
      || Object.keys(nativeHelpers).some(id => !Object.hasOwn(nativeHelperClosedCustodies, id)))) {
    throw new Error('Native helper control and immutable custody payload differ')
  }
  return { ...mutable, ...originalPayload, ...(nativeHelpers === undefined ? {} : {
    nativeHelpers: Object.fromEntries(Object.entries(nativeHelpers).map(([id, helper]) => [id,
      { ...helper, closedNativeCustodies: nativeHelperClosedCustodies?.[id] ?? {} }])) }) }
}

function samePayloadIdentity(execution: ParticipantExecutionRecord, payload: ExecutionPayload): boolean {
  if (payloadKeys.some(key => execution[key] !== payload[key])) return false
  if ((execution.nativeHelpers === undefined) !== (payload.nativeHelperClosedCustodies === undefined)) return false
  const helpers = execution.nativeHelpers ?? {}, retained = payload.nativeHelperClosedCustodies ?? {}
  return Object.keys(helpers).length === Object.keys(retained).length
    && Object.entries(helpers).every(([id, helper]) => helper.closedNativeCustodies === retained[id])
}

function hydrateClosedNativeCustodies(value: unknown): unknown {
  if (!record(value)) return value
  let normalized: JsonObject | null = null
  for (const [key, closed] of Object.entries(value)) {
    if (record(closed) && !Object.hasOwn(closed, 'finalCommandSequence')) {
      normalized ??= { ...value }
      Object.defineProperty(normalized, key, { value: { ...closed, finalCommandSequence: null }, enumerable: true, configurable: true, writable: true })
    }
  }
  return normalized ?? value
}

function hydrateRetainedCustody(value: unknown): void {
  if (!record(value) || !record(value.executions)) return
  for (const execution of Object.values(value.executions)) {
    // Earlier records did not carry physical Session custody. A retained
    // thread/execution identity cannot supply that missing fact.
    if (record(execution)) {
      if (!Object.hasOwn(execution, 'nativeCustodyId')) execution.nativeCustodyId = null
      if (!Object.hasOwn(execution, 'nativeCodeModeCollections')) execution.nativeCodeModeCollections = {}
      if (!Object.hasOwn(execution, 'closedNativeCustodies')) execution.closedNativeCustodies = {}
      execution.closedNativeCustodies = hydrateClosedNativeCustodies(execution.closedNativeCustodies)
      // Old control-owned and missing values have not yet acquired an immutable
      // payload revision. Keep them safe to share without claiming that the old
      // payload digest already covers them; the first update publishes that fact.
      freeze(execution.closedNativeCustodies)
      if (record(execution.nativeHelpers)) for (const helper of Object.values(execution.nativeHelpers)) {
        if (record(helper)) {
          helper.closedNativeCustodies = hydrateClosedNativeCustodies(helper.closedNativeCustodies)
          freeze(helper.closedNativeCustodies)
        }
      }
    }
  }
}

function validateCodeModeCollections(value: unknown): void {
  if (!record(value)) throw new Error('Invalid native code-mode collections')
  const fields = ['custodyId', 'turnId', 'callId', 'cellId', 'ordinal', 'pendingOperationId', 'lastRetainedOperationId', 'collected']
  for (const [key, head] of Object.entries(value)) {
    // The Host owns the key derivation and collection transitions. This owner
    // validates the stored shape without inventing a cell or an acknowledgement.
    if (!/^[0-9a-f]{64}$/.test(key) || !record(head) || Object.keys(head).some(field => !fields.includes(field) && field !== 'resolution' && field !== 'pendingAction') ||
        fields.some(field => !Object.hasOwn(head, field))) throw new Error('Invalid native code-mode collection head')
    for (const field of ['custodyId', 'turnId', 'callId']) required(head[field], `native code-mode ${field}`)
    for (const field of ['cellId', 'pendingOperationId', 'lastRetainedOperationId']) {
      if (head[field] !== null) required(head[field], `native code-mode ${field}`)
    }
    if (Object.hasOwn(head, 'pendingAction') && (head.pendingOperationId === null || (head.pendingAction !== 'poll' && head.pendingAction !== 'terminate'))) {
      throw new Error('Invalid native code-mode pending action')
    }
    if (!Number.isSafeInteger(head.ordinal) || (head.ordinal as number) < 0 || typeof head.collected !== 'boolean') {
      throw new Error('Invalid native code-mode collection ordinal or acknowledgement')
    }
    if (Object.hasOwn(head, 'resolution')) validateCollectionResolution(head as unknown as ParticipantCodeModeCollection)
  }
}

const closedNativeCommandFields = ['itemId', 'turnId', 'processId', 'status', 'exitCode', 'descendantStatus'] as const
const comparableClosedCommandFields = [...closedNativeCommandFields, 'canonicalStartupFailureSha256'] as const

function sameClosedNativeCustody(left: ParticipantClosedNativeCustody, right: ParticipantClosedNativeCustody): boolean {
  if (left === right) return true
  return left.custodyId === right.custodyId && left.executionId === right.executionId && left.nativeThreadId === right.nativeThreadId
    && left.unsubmittedInitialTurnSha256 === right.unsubmittedInitialTurnSha256
    && left.lostSession?.evidenceSha256 === right.lostSession?.evidenceSha256 && left.lostSession?.basis === right.lostSession?.basis
    && left.closedAt === right.closedAt && left.finalCommandSequence === right.finalCommandSequence && left.commands.length === right.commands.length
    && left.commands.every((command, index) => comparableClosedCommandFields.every(field => command[field] === right.commands[index]![field]))
}

function validateClosedNativeCustodies(value: unknown, executionId: string, nativeThreadId: unknown): void {
  if (!record(value)) throw new Error('Invalid closed native custodies')
  const originalCommands = new Map<string, ManagedParticipantCommand>()
  const fields = ['custodyId', 'executionId', 'nativeThreadId', 'closedAt', 'finalCommandSequence', 'commands']
  for (const [key, closed] of Object.entries(value)) {
    if (!record(closed) || fields.some(field => !Object.hasOwn(closed, field)) ||
        Object.keys(closed).some(field => !fields.includes(field) && field !== 'unsubmittedInitialTurnSha256' && field !== 'lostSession')) {
      throw new Error('Invalid closed native custody record')
    }
    if (Object.hasOwn(closed, 'lostSession') && !isManagedParticipantLostSession(closed)) throw new Error('Invalid physical Session loss receipt')
    for (const field of ['custodyId', 'executionId', 'nativeThreadId', 'closedAt']) required(closed[field], `closed native custody ${field}`)
    if (key !== closed.custodyId || closed.executionId !== executionId || closed.nativeThreadId !== nativeThreadId || !Array.isArray(closed.commands)) {
      throw new Error('Invalid closed native custody binding')
    }
    if (Object.hasOwn(closed, 'unsubmittedInitialTurnSha256') && (typeof closed.unsubmittedInitialTurnSha256 !== 'string' ||
        !/^[a-f0-9]{64}$/.test(closed.unsubmittedInitialTurnSha256) || closed.finalCommandSequence !== 0 || closed.commands.length !== 0)) {
      throw new Error('Invalid never-submitted initial turn in closed custody')
    }
    if (closed.finalCommandSequence !== null && (!Number.isSafeInteger(closed.finalCommandSequence) || (closed.finalCommandSequence as number) < 0)) {
      throw new Error('Invalid closed native custody command sequence')
    }
    const inEntry = new Set<string>()
    for (const command of closed.commands) {
      if (!record(command) || closedNativeCommandFields.some(field => !Object.hasOwn(command, field))
          || Object.keys(command).some(field => !(comparableClosedCommandFields as readonly string[]).includes(field))
          || (Object.hasOwn(command, 'canonicalStartupFailureSha256') && !hasQualifiedCanonicalStartupFailure(command))) {
        throw new Error('Invalid closed native custody command')
      }
      for (const field of ['itemId', 'turnId', 'status']) required(command[field], `closed native custody command ${field}`)
      if (command.processId !== null) required(command.processId, 'closed native custody command processId')
      const noLaunchedProcess = command.status === 'declined' && command.processId === null
      if ((command.exitCode !== null && !Number.isSafeInteger(command.exitCode)) ||
          !(noLaunchedProcess || (['completed', 'failed'].includes(command.status as string) && command.descendantStatus === 'settled'))) {
        throw new Error('Invalid closed native custody command settlement')
      }
      const identity = JSON.stringify([command.turnId, command.itemId])
      if (inEntry.has(identity)) throw new Error('Duplicate closed native custody command')
      inEntry.add(identity)
      const original = originalCommands.get(identity)
      if (original && comparableClosedCommandFields.some(field => original[field] !== command[field])) {
        throw new Error('Contradictory closed native custody command originals')
      }
      originalCommands.set(identity, command as unknown as ManagedParticipantCommand)
    }
  }
}

function validateNativeHelpers(value: unknown, executionId: string, rootThreadId: unknown, rootCustodyId: unknown,
  previous?: ParticipantExecutionRecord['nativeHelpers']): void {
  if (value === undefined) return
  if (!record(value) || typeof rootThreadId !== 'string') throw new Error('Invalid native helper inventory')
  const custodies = new Set<unknown>([rootCustodyId])
  for (const [id, helper] of Object.entries(value)) {
    if (!record(helper) || !exact(helper, ['nativeThreadId', 'parentThreadId', 'nativeCustodyId',
      'nativeCodeModeCollections', 'closedNativeCustodies'])) throw new Error('Invalid native helper custody')
    for (const field of ['nativeThreadId', 'parentThreadId', 'nativeCustodyId']) required(helper[field], `native helper ${field}`)
    if (id !== helper.nativeThreadId || id === rootThreadId || id === helper.parentThreadId || custodies.has(helper.nativeCustodyId)) {
      throw new Error('Invalid native helper identity or duplicate custody')
    }
    custodies.add(helper.nativeCustodyId)
    validateCodeModeCollections(helper.nativeCodeModeCollections)
    // A published closure map is deeply frozen and was checked against this
    // exact execution and helper. A replacement must pass the full check.
    if (!previous || !Object.hasOwn(previous, id) || helper.closedNativeCustodies !== previous[id]!.closedNativeCustodies) {
      validateClosedNativeCustodies(helper.closedNativeCustodies, executionId, id)
    }
    const seen = new Set<string>([id])
    let parent = helper.parentThreadId as string
    while (parent !== rootThreadId) {
      const ancestor = value[parent]
      if (seen.has(parent) || !record(ancestor)) throw new Error('Invalid native helper lineage')
      seen.add(parent)
      parent = ancestor.parentThreadId as string
      required(parent, 'native helper ancestor')
    }
  }
}

/** Remove only the superseded scheduling choice on a validated original.
 * Preserve all receipts, authority, holds, active turns and recovery evidence.
 * Admission belongs to the normal scheduler. */
export function retireHistoricalWait(e: ParticipantExecutionRecord): boolean {
  const p = e.turnProgress
  if (p?.decision?.action !== 'wait') return false
  if (e.retainedWait !== undefined) throw new Error('Cannot replace a retained continuation original')
  e.retainedWait = { decision: p.decision, state: p.state,
    ...(p.reason === undefined ? {} : { reason: p.reason }),
    ...(e.reportedHandback === undefined ? {} : { reportedHandback: e.reportedHandback }) }
  delete p.decision
  delete e.reportedHandback
  if (p.state === 'waiting' || (p.state === 'draining' && p.reason === 'decision_awaits_settled_work')) {
    p.state = 'starting'
    delete p.reason
  }
  return true
}

function validateRetainedWait(e: ParticipantExecutionRecord) {
  const w = e.retainedWait
  if (w === undefined) return
  if (!record(w) || !e.turnProgress || e.turnProgress.decision !== undefined
      || !validDecision(w.decision) || w.decision.action !== 'wait'
      || !['starting','active','waiting','cooldown','uncertain','blocked','draining'].includes(w.state)
      || (w.reason !== undefined && typeof w.reason !== 'string')
      || (w.reportedHandback !== undefined && (e.role !== 'researcher' || w.reportedHandback !== w.decision.operationId))
      || Object.keys(w).some(key => !['state','reason','decision','reportedHandback'].includes(key))) {
    throw new Error('Invalid retained continuation original')
  }
}

function validateState(value: unknown, missionId: string, previous?: ParticipantHostState): asserts value is ParticipantHostState {
  if (!record(value) || value.schemaVersion !== 'workstation_control.rh_participant_host_state.v1' ||
      value.missionId !== missionId || typeof value.queryCursorKey !== 'string' ||
      !/^[0-9a-f]{64}$/.test(value.queryCursorKey) || !record(value.executions) ||
      !Array.isArray(value.materialCustodyFailures)) throw new Error('Participant Host state binding is invalid')
  required(value.bootstrapOperationId, 'bootstrap operation identity')
  for (const [id, execution] of Object.entries(value.executions)) {
    if (!record(execution) || execution.executionId !== id || !record(execution.request) ||
        execution.request.executionId !== id || !Array.isArray(execution.openingPortions) ||
        !record(execution.dispatchRequest) || !(execution.formalGrant === null || record(execution.formalGrant))) {
      throw new Error('Participant execution identity is invalid')
    }
    for (const key of ['participantId', 'launchId', 'dispatchId', 'workspaceRoot', 'originalOperationId']) {
      required(execution[key], `participant ${key}`)
    }
    if (execution.nativeThreadId !== null) required(execution.nativeThreadId, 'native thread identity')
    if (execution.nativeCustodyId !== null) required(execution.nativeCustodyId, 'native execution custody identity')
    validateCodeModeCollections(execution.nativeCodeModeCollections)
    validateContinuation(execution as unknown as ParticipantExecutionRecord, previous?.executions[id])
    validateRetainedWait(execution as unknown as ParticipantExecutionRecord)
    if (execution.pendingStoppedRecovery !== undefined) validateParticipantRecoveryReference(execution.pendingStoppedRecovery)
    // Closure is supplied by the actual Host boundary. Storage checks retained
    // facts; it does not infer closure from a phase, thread ID or current session.
    const prior = previous && Object.hasOwn(previous.executions, id) ? previous.executions[id] : undefined
    if (execution.transferOperationId !== undefined) {
      required(execution.transferOperationId, 'participant transfer operation')
      if (execution.role !== 'researcher' || execution.disposition !== 'stop' || !execution.assignmentId) {
        throw new Error('Invalid retired researcher transfer reference')
      }
    }
    if (execution.transferResponsibilityId !== undefined) {
      required(execution.transferResponsibilityId, 'researcher transfer responsibility')
      if (!execution.transferOperationId || execution.transferResponsibilityId === execution.responsibilityId) {
        throw new Error('Invalid changed researcher supervision reference')
      }
    }
    if (prior?.transferOperationId !== undefined && (prior.transferOperationId !== execution.transferOperationId
        || prior.transferResponsibilityId !== execution.transferResponsibilityId)) {
      throw new Error('Retained researcher transfer reference changed')
    }
    if (!prior || prior.nativeThreadId !== execution.nativeThreadId || prior.closedNativeCustodies !== execution.closedNativeCustodies) {
      validateClosedNativeCustodies(execution.closedNativeCustodies, id, execution.nativeThreadId)
    }
    validateNativeHelpers(execution.nativeHelpers, id, execution.nativeThreadId, execution.nativeCustodyId, prior?.nativeHelpers)
    if (execution.parkedHelperTurns !== undefined) {
      if (!Array.isArray(execution.parkedHelperTurns) || !execution.parkedHelperTurns.length) throw new Error('Invalid parked helper inventory')
      const closures = new Set<string>()
      for (const basis of execution.parkedHelperTurns) {
        if (!record(basis) || !exact(basis, ['rootCustodyId', 'turns']) || !Array.isArray(basis.turns) || !basis.turns.length
            || typeof basis.rootCustodyId !== 'string' || closures.has(basis.rootCustodyId)
            || !Object.hasOwn(execution.closedNativeCustodies as object, basis.rootCustodyId)) {
          throw new Error('Parked helper turns lack a unique original parent closure')
        }
        closures.add(basis.rootCustodyId)
        const seen = new Set<string>()
        for (const turn of basis.turns) {
          if (!record(turn) || !exact(turn, ['threadId', 'custodyId', 'turnId', ...(turn.via === undefined ? [] : ['via'])])) {
            throw new Error('Invalid parked helper turn')
          }
          required(turn.threadId, 'parked helper thread')
          required(turn.turnId, 'parked helper turn')
          required(turn.custodyId, 'parked helper custody')
          const inventory = execution.nativeHelpers as ParticipantExecutionRecord['nativeHelpers']
          const helper = inventory?.[turn.threadId]
          let parentId = execution.nativeThreadId
          if (turn.via !== undefined) {
            const via = turn.via
            if (execution.role !== 'role1' || !record(via) || !exact(via, ['threadId', 'custodyId'])) {
              throw new Error('Invalid parked helper ancestry')
            }
            required(via.threadId, 'parked helper parent thread')
            required(via.custodyId, 'parked helper parent custody')
            const parent = inventory?.[via.threadId]
            if (!parent || parent.parentThreadId !== execution.nativeThreadId || !Object.hasOwn(parent.closedNativeCustodies, via.custodyId)) {
              throw new Error('Invalid parked helper parent binding')
            }
            parentId = via.threadId
          }
          if (!helper || helper.parentThreadId !== parentId || seen.has(turn.threadId)
              || !Object.hasOwn(helper.closedNativeCustodies, turn.custodyId)) throw new Error('Invalid parked helper binding')
          seen.add(turn.threadId)
        }
      }
    }
    if (execution.unstartedTurnFailure !== undefined) {
      validateParticipantRecoveryReference(execution.unstartedTurnFailure)
      const closures = execution.closedNativeCustodyRecovery
      const current = record(closures) && typeof execution.nativeCustodyId === 'string'
        ? closures[execution.nativeCustodyId] : null
      if (execution.phase !== 'failed' || !execution.assignmentId || !record(current)
          || !isDeepStrictEqual(execution.unstartedTurnFailure, current.recovery)) {
        throw new Error('Unstarted turn failure has no matching closed original native custody')
      }
    }
    if (execution.closedNativeCustodyRecovery !== undefined) {
      if (!record(execution.closedNativeCustodyRecovery)) throw new Error('Invalid closed native custody recovery')
      for (const [custodyId, provenance] of Object.entries(execution.closedNativeCustodyRecovery)) {
        if (!record(provenance) || !exact(provenance, ['kind', 'recovery']) || provenance.kind !== 'external_containment_reconciled'
            || !Object.hasOwn(execution.closedNativeCustodies as object, custodyId)) throw new Error('Invalid closed native custody recovery binding')
        validateParticipantRecoveryReference(provenance.recovery)
      }
    }
  }
}

/** A single Host holds the runtime lock. Index replacement commits a complete
 * state change only after all referenced private records are durable. Large
 * inputs are immutable, content-addressed revisions; a status update never
 * copies, hashes or rewrites unchanged requests and scientific openings. */
export class ParticipantStateStore extends ParticipantStateFiles {
  private state: ParticipantHostState | null = null
  private tail: Promise<void> = Promise.resolve()
  private loading: Promise<ParticipantHostState> | null = null
  private needsReconciliation = false
  // Older v2 records hydrate fields that must reach disk at the first real
  // publication. A read alone must never rewrite their original bytes.
  private normalizeOnUpdate: string[] = []
  private payloads = new Map<string, PayloadReference>()
  private controls = new Map<string, ControlReference>()

  constructor(filename: string, readonly missionId: string) { super(filename) }

  async load(): Promise<ParticipantHostState> {
    if (this.loading !== null) { await this.loading; return this.snapshot() }
    if (this.state !== null && !this.needsReconciliation) return this.snapshot()
    // An uncertain index replacement must be recovered from its actual bytes,
    // never overwritten by the previous in-memory projection on a later write.
    this.loading = this.loadState()
    try { return await this.loading } finally { this.loading = null }
  }

  /** Caller holds native stopped-process exclusion and the actual runtime lease.
   * Decode the existing v2 index through the same storage owner, without creating,
   * migrating, pruning, syncing, publishing, or acquiring a writable snapshot. */
  async readStoppedRecoveryState(): Promise<{ state: ParticipantHostState; participantIndexSha256: string }> {
    const before = await this.readPrivate(this.filename, null)
    const indexText = before.toString('utf8')
    if (!Buffer.from(indexText, 'utf8').equals(before)) throw new Error('Participant index is not valid UTF-8')
    const state = await this.loadState(indexText)
    const after = await this.readPrivate(this.filename, null)
    if (!before.equals(after)) throw new Error('Participant index changed during stopped recovery read')
    // Internal owner-to-owner access only. Public diagnostics use the bounded projection below.
    return { state, participantIndexSha256: createHash('sha256').update(before).digest('hex') }
  }

  /** Read one published live revision without taking the writer lease. Control files may be
   * pruned immediately after a new index is published. Read their exact content addresses
   * before spending time decoding immutable payloads. This synchronous collection runs only
   * in the separate observer process and uses one file descriptor at a time. */
  async readHeldRecoveryState() {
    for (let attempt = 0; attempt < 4; attempt++) {
      const raw = await this.readPrivate(this.filename, null)
      const indexText = raw.toString('utf8'), observedAt = new Date().toISOString()
      if (!Buffer.from(indexText).equals(raw)) throw new Error('participant_live_index_encoding_invalid')
      const index: unknown = JSON.parse(indexText)
      if (!record(index) || index.schemaVersion !== 'workstation_control.rh_participant_host_index.v2'
          || index.missionId !== this.missionId || !record(index.executions)) throw new Error('participant_live_index_binding_invalid')
      const controls = new Map<string,string>(), revisions = new Map<string,string>()
      try {
        for (const [id, ref] of Object.entries(index.executions)) {
          if (!record(ref) || typeof ref.controlSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(ref.controlSha256)) {
            throw new Error('participant_live_control_reference_invalid')
          }
          const filename = this.contentPath(id,'control',ref.controlSha256)
          const fd = fs.openSync(filename,fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
          try {
            const stat = fs.fstatSync(fd)
            if (!stat.isFile() || stat.nlink > 1 || (stat.mode & 0o077) !== 0) throw new Error('participant_live_control_not_private')
            const bytes = fs.readFileSync(fd), text = bytes.toString('utf8')
            if (!Buffer.from(text).equals(bytes) || digest(text) !== ref.controlSha256) throw new Error('participant_live_control_changed')
            controls.set(id,text)
            revisions.set(id,ref.controlSha256)
          } finally { fs.closeSync(fd) }
        }
      } catch (err) {
        if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
        if (raw.equals(await this.readPrivate(this.filename,null))) throw new Error('participant_live_control_original_missing')
        continue
      }
      const state = await this.loadState(indexText,controls)
      return { state, participantIndexSha256:digest(indexText), revisions, observedAt }
    }
    throw new Error('participant_live_control_cut_unstable')
  }

  async readStoppedRecoverySnapshot(): Promise<StoppedParticipantCustodySnapshot> {
    const { state, participantIndexSha256 } = await this.readStoppedRecoveryState()
    const executions = Object.values(state.executions).map(execution => {
      if (!['goal', 'turn'].includes(execution.request.mode) || typeof execution.request.objective !== 'string'
          || !Array.isArray(execution.observationIncarnations)
          || execution.observationIncarnations.some(value => typeof value !== 'string')) {
        throw new Error('Participant stopped recovery metadata is invalid')
      }
      return {
        executionId: execution.executionId, participantId: execution.participantId,
        nativeThreadId: execution.nativeThreadId, nativeCustodyId: execution.nativeCustodyId,
        workspaceRoot: execution.workspaceRoot, phase: execution.phase,
        failure: structuredClone(execution.failure), observationIncarnations: [...execution.observationIncarnations],
        lastNativeState: structuredClone(execution.lastNativeState), requestMode: execution.request.mode,
        requestObjectiveSha256: digest(execution.request.objective),
        requestBindingMetadata: participantRequestBindingMetadata(execution.request),
        closedNativeCustody: execution.nativeCustodyId === null ? null
          : structuredClone(execution.closedNativeCustodies[execution.nativeCustodyId] ?? null),
        closedNativeCustodyRecovery: execution.nativeCustodyId === null ? null
          : structuredClone(execution.closedNativeCustodyRecovery?.[execution.nativeCustodyId] ?? null),
        pendingStoppedRecovery: structuredClone(execution.pendingStoppedRecovery ?? null),
        pendingNativeOutputCollections: Object.values(execution.nativeCodeModeCollections).filter(value => !isCollectionSettled(value)).length
          + Object.values(execution.nativeHelpers ?? {}).reduce((total, helper) => total
            + Object.values(helper.nativeCodeModeCollections).filter(value => !isCollectionSettled(value)).length, 0),
        nativeHelpers: Object.values(execution.nativeHelpers ?? {}).map(helper => ({
          nativeThreadId: helper.nativeThreadId, parentThreadId: helper.parentThreadId, nativeCustodyId: helper.nativeCustodyId,
          closedNativeCustody: structuredClone(helper.closedNativeCustodies[helper.nativeCustodyId] ?? null),
          pendingNativeOutputCollections: Object.values(helper.nativeCodeModeCollections).filter(value => !isCollectionSettled(value)).length,
        })),
      }
    })
    return {
      schema_version: 'workstation_control.rh_stopped_participant_custody.v1', mission_id: this.missionId,
      participant_index_sha256: participantIndexSha256,
      material_custody_failures_count: state.materialCustodyFailures.length,
      material_custody_failures_sha256: digest(JSON.stringify(state.materialCustodyFailures)), executions,
    }
  }

  private async loadState(stoppedIndexText?: string, pinnedControls?: ReadonlyMap<string,string>): Promise<ParticipantHostState> {
    let value: unknown
    let publish = false
    const normalize: string[] = []
    try {
      value = JSON.parse(stoppedIndexText ?? await this.readPrivate(this.filename))
    } catch (error) {
      if (stoppedIndexText !== undefined) throw error
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
      if (this.state !== null) throw new Error('Participant index disappeared during publication reconciliation')
      try {
        await fs.promises.lstat(`${this.filename}.records`)
        throw new Error('Participant records exist without their index; reconcile original custody before initialization')
      } catch (recordsError) {
        if ((recordsError as NodeJS.ErrnoException).code !== 'ENOENT') throw recordsError
      }
      publish = true
      value = {
        schemaVersion: 'workstation_control.rh_participant_host_state.v1', missionId: this.missionId,
        queryCursorKey: randomBytes(32).toString('hex'), bootstrapOperationId: randomUUID(),
        executions: {}, materialCustodyFailures: [], updatedAt: new Date().toISOString(),
      }
    }
    if (stoppedIndexText !== undefined && (!record(value) || value.schemaVersion !== 'workstation_control.rh_participant_host_index.v2')) {
      throw new Error('Stopped recovery requires an existing participant v2 index')
    }
    if (record(value) && value.schemaVersion === 'workstation_control.rh_participant_host_index.v2') {
      if (value.missionId !== this.missionId || !record(value.executions)) throw new Error('Participant index binding is invalid')
      const executions: Record<string, ParticipantExecutionRecord> = {}
      const payloads = new Map<string, PayloadReference>()
      const controls = new Map<string, ControlReference>()
      for (const [id, reference] of Object.entries(value.executions)) {
        if (!record(reference) || typeof reference.controlSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(reference.controlSha256)) throw new Error('Participant control reference is invalid')
        const controlText = pinnedControls ? pinnedControls.get(id) : await this.readContent(id, 'control', reference.controlSha256)
        if (controlText === undefined) throw new Error('participant_live_control_original_missing')
        const envelope: unknown = JSON.parse(controlText)
        if (!record(envelope) || envelope.schemaVersion !== 'workstation_control.rh_participant_control.v1' ||
            envelope.missionId !== this.missionId || envelope.executionId !== id || !record(envelope.control) ||
            typeof envelope.immutablePayloadSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(envelope.immutablePayloadSha256)) throw new Error('Participant control binding is invalid')
        const payloadText = await this.readContent(id, 'payload', envelope.immutablePayloadSha256)
        const stored: unknown = JSON.parse(payloadText)
        if (!record(stored) || stored.schemaVersion !== 'workstation_control.rh_participant_payload.v1' ||
            stored.missionId !== this.missionId || stored.executionId !== id || !record(stored.payload)) throw new Error('Participant payload binding is invalid')
        if (Object.hasOwn(envelope.control, 'closedNativeCustodies') && Object.hasOwn(stored.payload, 'closedNativeCustodies')) {
          const controlValue = hydrateClosedNativeCustodies(envelope.control.closedNativeCustodies)
          const payloadValue = hydrateClosedNativeCustodies(stored.payload.closedNativeCustodies)
          validateClosedNativeCustodies(controlValue, id, envelope.control.nativeThreadId)
          validateClosedNativeCustodies(payloadValue, id, envelope.control.nativeThreadId)
          const controlClosed = controlValue as Record<string, ParticipantClosedNativeCustody>
          const payloadClosed = payloadValue as Record<string, ParticipantClosedNativeCustody>
          if (Object.keys(controlClosed).length !== Object.keys(payloadClosed).length || Object.entries(controlClosed).some(([key, closed]) =>
            !Object.hasOwn(payloadClosed, key) || !sameClosedNativeCustody(closed, payloadClosed[key]!))) {
            throw new Error('Conflicting closed native custody records in control and payload')
          }
        }
        const payload = freeze(stored.payload as unknown as ExecutionPayload)
        Object.defineProperty(executions, id, { value: composeExecution(envelope.control as unknown as ExecutionControl, payload), enumerable: true, configurable: true, writable: true })
        payloads.set(id, { payload, sha256: envelope.immutablePayloadSha256 })
        controls.set(id, { sha256: reference.controlSha256, text: controlText })
      }
      value = { ...value, schemaVersion: 'workstation_control.rh_participant_host_state.v1', executions }
      hydrateRetainedCustody(value)
      validateState(value, this.missionId)
      // The exclusive Host owns these internal paths. Outside readers use its
      // socket or stopped projection, never the private split-store references.
      if (stoppedIndexText === undefined) {
        // Reconcile leftover compact candidates from an interrupted index write.
        await this.confirmIndexDurability()
        for (const [id, current] of controls) {
          // Compare with the writer's own representation once at startup.
          // Only hydrated or legacy rows need joining to the first edit.
          const execution = executions[id]!, payload = payloads.get(id)!
          if (!samePayloadIdentity(execution, payload.payload)
              || serializeControl(this.missionId, id, payload.sha256, execution) !== current.text) normalize.push(id)
          const directory = path.dirname(this.contentPath(id, 'control', current.sha256))
          const names = await fs.promises.readdir(directory)
          let removed = false
          for (const name of names) {
            const match = /^control-([0-9a-f]{64})\.json$/.exec(name)
            if (match && match[1] !== current.sha256) {
              await this.removeControl(id, match[1]!)
              removed = true
            }
          }
          if (removed) await this.syncDirectory(directory)
        }
        this.payloads = payloads
        this.controls = controls
      }
    } else {
      hydrateRetainedCustody(value)
      validateState(value, this.missionId)
      // The initial draft's single-file state is migrated once. Its complete
      // current records survive in the split files; no execution is discarded.
      publish = true
    }
    if (stoppedIndexText !== undefined) return value
    if (publish) await this.persist(value)
    this.normalizeOnUpdate = normalize
    this.state = value
    this.needsReconciliation = false
    return this.snapshot()
  }

  private currentState(): ParticipantHostState {
    if (this.state === null) throw new Error('Participant state has not been recovered')
    if (this.needsReconciliation) throw new Error('Participant state publication requires reconciliation')
    return this.state
  }

  snapshot(): ParticipantHostState {
    return this.copyState(this.currentState())
  }

  readExecution(executionId: string): ParticipantExecutionRecord | null {
    const executions = this.currentState().executions
    return Object.hasOwn(executions, executionId) ? this.copyExecution(executions[executionId]!) : null
  }

  /** A poll only reads the last publication. Freeze its detached controls once
   * instead of cloning the entire native history on every scheduler wake. A
   * later publication replaces the execution; callers must reread after awaits. */
  executionForPoll(executionId: string): Readonly<ParticipantExecutionRecord> | null {
    const executions = this.currentState().executions
    return Object.hasOwn(executions, executionId) ? freeze(executions[executionId]!) : null
  }

  /** Called once after startup admission and before native activation, never
   * by a stopped-state reader. One atomic index replacement covers all roots. */
  async retireHistoricalWaits(): Promise<void> {
    if (!Object.values(this.currentState().executions).some(e => e.turnProgress?.decision?.action === 'wait')) return
    await this.publishChange<void>(() => {}, undefined, undefined, true)
  }

  /** Identities only. Closing a family gate must not copy the accumulated
   * native snapshots or wait for publication of an unrelated execution. */
  liveNativeRoots(): Map<string, string> {
    const roots = new Map<string, string>()
    for (const [id, row] of Object.entries(this.currentState().executions)) {
      if (row.nativeThreadId !== null && !['completed', 'retired', 'failed'].includes(row.phase)) {
        roots.set(id, row.nativeThreadId)
      }
    }
    return roots
  }

  executionPhases(): Map<string, ParticipantExecutionPhase> {
    return new Map(Object.entries(this.currentState().executions).map(([id, execution]) => [id, execution.phase]))
  }

  /** Published control content, including its referenced immutable execution payload. */
  executionRevision(executionId: string): string | null {
    this.currentState()
    return this.controls.get(executionId)?.sha256 ?? null
  }

  readMaterialCustodyFailures(): JsonObject[] {
    return structuredClone(this.currentState().materialCustodyFailures)
  }

  readBootstrapOperationId(): string {
    return this.currentState().bootstrapOperationId
  }

  readQueryCursorKey(): string {
    return this.currentState().queryCursorKey
  }

  update<T>(change: (next: ParticipantHostState) => T): Promise<T> {
    return this.publishChange(change)
  }

  /** The callback receives just the selected mutable copy. It cannot alter
   * another participant. The complete index remains the one commit point. */
  updateExecution<T>(executionId: string, change: (execution: ParticipantExecutionRecord) => T): Promise<T> {
    if (typeof executionId !== 'string') return Promise.reject(new Error('Unknown execution identity'))
    return this.publishChange(state => change(state.executions[executionId]!), executionId)
  }

  /** Retrying a pending park under the same hold does not change the phase.
   * Compare in the publication lane. The caller still checks each owner and
   * writes the actual outcome, including the timestamp of that observation. */
  recordSuspending(executionId: string, nativeThreadId: string, nativeCustodyId: string | null, pauseId: string): Promise<void> {
    if (typeof executionId !== 'string') return Promise.reject(new Error('Unknown execution identity'))
    return this.publishChange<void>(state => {
      const execution = state.executions[executionId]!
      if (execution.phase === 'completed') return
      execution.phase = 'suspending'
      execution.updatedAt = new Date().toISOString()
    }, executionId, {
      matches: current => {
        const prior = current.lastNativeState?.participant
        return current.phase === 'suspending' && current.nativeThreadId === nativeThreadId
          && nativeCustodyId !== null && current.nativeCustodyId === nativeCustodyId
          && current.lastNativeState?.pause_operation_id === pauseId && record(prior)
          && prior.executionId === executionId && prior.threadId === nativeThreadId && record(prior.control)
          && prior.control.executionId === executionId && prior.control.custodyId === nativeCustodyId
      },
      result: undefined,
    })
  }

  /** Recovery and resume both bind the same retained thread. The binding and
   * the subsequent authority decision are separate, ordered observations. */
  recordMaterialization(executionId: string, nativeThreadId: string, nativeCustodyId: string,
    disposition?: ParticipantExecutionRecord['disposition']): Promise<void> {
    if (typeof executionId !== 'string') return Promise.reject(new Error('Unknown execution identity'))
    return this.publishChange<void>(state => {
      const execution = state.executions[executionId]!
      if (disposition === undefined) {
        execution.nativeThreadId = nativeThreadId
        execution.nativeCustodyId = nativeCustodyId
        execution.phase = 'materialized'
      } else execution.disposition = disposition
      execution.updatedAt = new Date().toISOString()
    }, executionId, {
      matches: current => current.phase === 'materialized' && current.nativeThreadId === nativeThreadId
        && current.nativeCustodyId === nativeCustodyId && (disposition === undefined || current.disposition === disposition),
      result: undefined,
    })
  }

  private async publishChange<T>(change: (next: ParticipantHostState) => T, executionId?: string,
    unchanged?: { matches: (current: Readonly<ParticipantExecutionRecord>) => boolean; result: T }, retireWaits = false): Promise<T> {
    let result!: T
    const next = this.tail.then(async () => {
      const base = this.currentState()
      if (executionId !== undefined && !Object.hasOwn(base.executions, executionId)) throw new Error('Unknown execution identity')
      // Compare here, after prior publications (including a racing stop) and
      // the reconciliation check. Never skip a required legacy normalization.
      if (executionId !== undefined && unchanged && !this.normalizeOnUpdate.length && unchanged.matches(base.executions[executionId]!)) {
        result = unchanged.result
        return
      }
      const previous = executionId === undefined ? base : { ...base,
        executions: Object.fromEntries([...this.normalizeOnUpdate, executionId].map(id => [id, base.executions[id]!])) }
      const candidate = this.copyState(previous)
      result = change(candidate)
      // Asynchronous mutation could continue after the publication boundary.
      if (result !== null && typeof result === 'object' && 'then' in result) throw new Error('Participant state change must be synchronous')
      for (const [id, execution] of Object.entries(candidate.executions)) {
        const prior = Object.hasOwn(previous.executions, id) ? previous.executions[id] : undefined
        if (!prior && (execution.turnProgress?.decision !== undefined || execution.turnProgress?.state === 'waiting')) {
          throw new Error('A new execution cannot include a historical continuation decision')
        }
        if (!isDeepStrictEqual(execution.retainedWait, prior?.retainedWait)
            || !isDeepStrictEqual(execution.pendingHandbacks, prior?.pendingHandbacks)
            || execution.reportedHandback !== prior?.reportedHandback
            || (prior?.turnProgress?.decision?.action === 'wait'
              && !isDeepStrictEqual(execution.turnProgress?.decision, prior.turnProgress.decision))
            || (prior && (prior.retainedWait || prior.pendingHandbacks || prior.turnProgress?.decision?.action === 'wait')
              && (prior.participantId !== execution.participantId || prior.assignmentId !== execution.assignmentId
                || prior.role !== execution.role))) {
          throw new Error('Cannot change or rebind a retained continuation original')
        }
        if (retireWaits) retireHistoricalWait(execution)
      }
      candidate.updatedAt = new Date().toISOString()
      validateState(candidate, this.missionId, previous)
      if (candidate.queryCursorKey !== previous.queryCursorKey || candidate.bootstrapOperationId !== previous.bootstrapOperationId) {
        throw new Error('Participant bootstrap and query identities cannot change')
      }
      for (const id of Object.keys(previous.executions)) {
        if (!Object.hasOwn(candidate.executions, id)) throw new Error('Participant state cannot discard retained execution custody')
        if (previous.executions[id]!.unstartedTurnFailure !== undefined
            && !isDeepStrictEqual(previous.executions[id]!.unstartedTurnFailure, candidate.executions[id]!.unstartedTurnFailure)) {
          throw new Error('Participant state cannot discard or replace an unstarted turn failure')
        }
        for (const [custodyId, closed] of Object.entries(previous.executions[id]!.closedNativeCustodies)) {
          const retained = candidate.executions[id]!.closedNativeCustodies[custodyId]
          if (!Object.hasOwn(candidate.executions[id]!.closedNativeCustodies, custodyId) || !retained || !sameClosedNativeCustody(closed, retained)) {
            throw new Error('Participant state cannot discard or change closed native custody originals')
          }
        }
        for (const [custodyId, original] of Object.entries(previous.executions[id]!.closedNativeCustodyRecovery ?? {})) {
          if (!isDeepStrictEqual(original, candidate.executions[id]!.closedNativeCustodyRecovery?.[custodyId])) {
            throw new Error('Participant state cannot discard or change cold custody recovery')
          }
        }
        for (const [key, original] of Object.entries(previous.executions[id]!.nativeCodeModeCollections)) {
          if (original.resolution !== undefined && !isDeepStrictEqual(original, candidate.executions[id]!.nativeCodeModeCollections[key])) {
            throw new Error('Participant state cannot discard or change terminal preservation originals')
          }
        }
        for (const [threadId, helper] of Object.entries(previous.executions[id]!.nativeHelpers ?? {})) {
          const retained = candidate.executions[id]!.nativeHelpers?.[threadId]
          if (!retained || retained.nativeThreadId !== helper.nativeThreadId || retained.parentThreadId !== helper.parentThreadId) {
            throw new Error('Participant state cannot discard or rewrite native helper lineage')
          }
          if (retained.nativeCustodyId !== helper.nativeCustodyId && (!helper.closedNativeCustodies[helper.nativeCustodyId]
              || Object.values(helper.nativeCodeModeCollections).some(head => !isCollectionSettled(head)))) {
            throw new Error('Native helper custody changed before original closure and output settlement')
          }
          for (const [custodyId, closed] of Object.entries(helper.closedNativeCustodies)) {
            if (!retained.closedNativeCustodies[custodyId] || !sameClosedNativeCustody(closed, retained.closedNativeCustodies[custodyId]!)) {
              throw new Error('Participant state cannot discard or change closed helper custody originals')
            }
          }
          for (const [key, original] of Object.entries(helper.nativeCodeModeCollections)) {
            if (original.resolution !== undefined && !isDeepStrictEqual(original, retained.nativeCodeModeCollections[key])) {
              throw new Error('Participant state cannot discard or change helper terminal preservation originals')
            }
          }
        }
      }
      // Detach all mutable callback inputs before the first await. Otherwise
      // a retained reference could change an execution while an unrelated
      // update reuses its published control digest.
      const executions: Record<string, ParticipantExecutionRecord> = {}
      for (const [id, execution] of Object.entries(candidate.executions)) {
        const prior = this.payloads.get(id)
        const payload = prior && samePayloadIdentity(execution, prior.payload) ? prior.payload : freeze(structuredClone(payloadOf(execution)))
        const owned = composeExecution(structuredClone(controlOf(execution)), payload)
        Object.defineProperty(executions, id, { value: owned, enumerable: true, configurable: true, writable: true })
      }
      const publication = { ...candidate, executions, materialCustodyFailures: structuredClone(candidate.materialCustodyFailures) }
      try { await this.persist(publication, previous === base ? undefined : base) } catch (error) {
        this.needsReconciliation = true
        throw error
      }
      this.state = publication
      this.normalizeOnUpdate = []
    })
    this.tail = next.catch(() => undefined)
    await next
    return result
  }

  async drain(): Promise<void> { await this.tail }

  /** A current native family census can add members, never erase old custody or prove it closed. */
  async reconcileNativeHelpers(input: { executionId: string; rootNativeThreadId: string; rootCustodyId: string;
    members: readonly ParticipantNativeHelperMember[] }): Promise<void> {
    input = structuredClone(input)
    const seen = new Set<string>()
    for (const member of input.members) {
      required(member.threadId, 'native helper member thread')
      required(member.parentThreadId, 'native helper member parent')
      required(member.custodyId, 'native helper member custody')
      if (seen.has(member.threadId)) throw new Error('Duplicate native helper census member')
      seen.add(member.threadId)
    }
    await this.drain()
    const current = this.executionForPoll(input.executionId)
    if (current?.nativeThreadId !== input.rootNativeThreadId || current.nativeCustodyId !== input.rootCustodyId) {
      throw new Error('Native helper census root custody changed')
    }
    if (current.nativeHelpers !== undefined && input.members.every(member => {
      const helper = current.nativeHelpers?.[member.threadId]
      return helper?.parentThreadId === member.parentThreadId && helper.nativeCustodyId === member.custodyId
    })) return
    await this.updateExecution(input.executionId, execution => {
      if (!execution || execution.nativeThreadId !== input.rootNativeThreadId || execution.nativeCustodyId !== input.rootCustodyId) {
        throw new Error('Native helper census root custody changed')
      }
      const helpers = execution.nativeHelpers ??= {}
      for (const member of input.members) {
        const retained = helpers[member.threadId]
        if (retained) {
          if (retained.parentThreadId !== member.parentThreadId) throw new Error('Native helper original parent changed')
          if (retained.nativeCustodyId !== member.custodyId) {
            if (!retained.closedNativeCustodies[retained.nativeCustodyId]
                || Object.values(retained.nativeCodeModeCollections).some(head => !isCollectionSettled(head))) {
              throw new Error('Original native helper custody remains unresolved')
            }
            retained.nativeCustodyId = member.custodyId
          }
        } else {
          helpers[member.threadId] = { nativeThreadId: member.threadId, parentThreadId: member.parentThreadId,
            nativeCustodyId: member.custodyId, nativeCodeModeCollections: {}, closedNativeCustodies: {} }
        }
      }
      execution.updatedAt = new Date().toISOString()
    })
  }

  /** The caller retains the exact held proof before stop and calls this only after successful physical close. */
  async recordClosedNativeHelpers(input: { executionId: string; rootNativeThreadId: string; rootCustodyId: string;
    closed: readonly ParticipantClosedNativeCustody[] }): Promise<void> {
    input = structuredClone(input)
    for (const closed of input.closed) validateClosedNativeCustodies({ [closed.custodyId]: closed }, input.executionId, closed.nativeThreadId)
    await this.updateExecution(input.executionId, execution => {
      if (!execution || execution.nativeThreadId !== input.rootNativeThreadId || execution.nativeCustodyId !== input.rootCustodyId) {
        throw new Error('Native helper close root custody changed')
      }
      for (const closed of input.closed) {
        const helper = execution.nativeHelpers?.[closed.nativeThreadId]
        if (!helper || helper.nativeCustodyId !== closed.custodyId
            || Object.values(helper.nativeCodeModeCollections).some(head => !isCollectionSettled(head))) {
          throw new Error('Native helper close has unresolved original custody or output')
        }
        const previous = helper.closedNativeCustodies[closed.custodyId]
        if (previous && !sameClosedNativeCustody(previous, closed)) throw new Error('Native helper close proof changed')
        helper.closedNativeCustodies = { ...helper.closedNativeCustodies, [closed.custodyId]: closed }
      }
      execution.updatedAt = new Date().toISOString()
    })
  }

  async markStoppedRecoveryPending(executionId: string, recovery: ParticipantRecoveryReference): Promise<void> {
    validateParticipantRecoveryReference(recovery)
    const retained = structuredClone(recovery)
    await this.drain()
    const current = this.readExecution(executionId)
    if (current && isDeepStrictEqual(current.pendingStoppedRecovery, retained)) return
    await this.update(state => {
      const execution = state.executions[executionId]
      if (!execution || execution.pendingStoppedRecovery !== undefined) throw new Error('Stopped recovery admission changed')
      execution.pendingStoppedRecovery = retained
      execution.updatedAt = new Date().toISOString()
    })
  }

  /** The cold operation owner verifies completion before releasing this startup fence. */
  async clearStoppedRecoveryPending(executionId: string, recovery: ParticipantRecoveryReference): Promise<void> {
    validateParticipantRecoveryReference(recovery)
    const retained = structuredClone(recovery)
    await this.drain()
    const current = this.readExecution(executionId)
    if (current && current.pendingStoppedRecovery === undefined) return
    await this.update(state => {
      const execution = state.executions[executionId]
      if (!execution || !isDeepStrictEqual(execution.pendingStoppedRecovery, retained)) throw new Error('Stopped recovery admission changed')
      delete execution.pendingStoppedRecovery
      execution.updatedAt = new Date().toISOString()
    })
  }

  /** Persistence half of the cold output owner; evidence validation/retention precedes this call. */
  async reconcileStoppedCollection(input: { executionId: string; nativeThreadId?: string; collectionKey: string;
    expectedHead: ParticipantCodeModeCollection; resolution: ParticipantCodeModeResolution }): Promise<void> {
    input = structuredClone(input)
    const expected = structuredClone(input.expectedHead)
    const resolution = structuredClone(input.resolution)
    const key = digest(JSON.stringify([expected.custodyId, expected.turnId, expected.callId, expected.cellId]))
    if (key !== input.collectionKey || expected.resolution !== undefined) throw new Error('Cold collection expected binding is invalid')
    const settled = { ...expected, resolution }
    validateCodeModeCollections({ [key]: settled })
    await this.drain()
    const current = this.readExecution(input.executionId)
    const member = (execution: ParticipantExecutionRecord | undefined) =>
      input.nativeThreadId === undefined || input.nativeThreadId === execution?.nativeThreadId
        ? execution : execution?.nativeHelpers?.[input.nativeThreadId]
    const actual = member(current ?? undefined)
    if (actual?.nativeCustodyId === expected.custodyId && isDeepStrictEqual(actual.nativeCodeModeCollections[key], settled)) return
    await this.update(state => {
      const execution = state.executions[input.executionId]
      const owner = member(execution)
      if (!execution || owner?.nativeCustodyId !== expected.custodyId || !isDeepStrictEqual(owner.nativeCodeModeCollections[key], expected)) {
        throw new Error('Cold collection original changed')
      }
      owner.nativeCodeModeCollections[key] = settled
      execution.updatedAt = new Date().toISOString()
    })
  }

  /** Records external closure separately from a successful ordinary boundary.stop. */
  async reconcileStoppedNativeCustody(input: { executionId: string; nativeThreadId: string; custodyId: string;
    closed: ParticipantClosedNativeCustody; recovery: ParticipantRecoveryReference; unstartedTurn?: boolean; restoreCompleted?:boolean;
    helperClosures?: ParticipantClosedNativeCustody[] }): Promise<void> {
    input = structuredClone(input)
    const closed = structuredClone(input.closed)
    const provenance: ParticipantClosedCustodyRecovery = { kind: 'external_containment_reconciled', recovery: structuredClone(input.recovery) }
    validateParticipantRecoveryReference(provenance.recovery)
    validateClosedNativeCustodies({ [input.custodyId]: closed }, input.executionId, input.nativeThreadId)
    const helpers = input.helperClosures ?? []
    if (new Set(helpers.map(helper => helper.nativeThreadId)).size !== helpers.length ||
        helpers.some(helper => helper.closedAt !== closed.closedAt || helper.nativeThreadId === input.nativeThreadId)) {
      throw new Error('Stopped native family has conflicting closure originals')
    }
    for (const helper of helpers) validateClosedNativeCustodies({ [helper.custodyId]: helper }, input.executionId, helper.nativeThreadId)
    await this.drain()
    const current = this.readExecution(input.executionId)
    if (current?.nativeThreadId === input.nativeThreadId && current.nativeCustodyId === input.custodyId
        && isDeepStrictEqual(current.closedNativeCustodies[input.custodyId], closed)
        && helpers.every(helper => isDeepStrictEqual(current.nativeHelpers?.[helper.nativeThreadId]?.closedNativeCustodies[helper.custodyId], helper))
        && (!input.unstartedTurn || isDeepStrictEqual(current.unstartedTurnFailure, input.recovery))
        && (!input.restoreCompleted || current.phase==='completed')
        && isDeepStrictEqual(current.closedNativeCustodyRecovery?.[input.custodyId], provenance)) return
    await this.update(state => {
      const execution = state.executions[input.executionId]
      if (!execution || execution.nativeThreadId !== input.nativeThreadId || execution.nativeCustodyId !== input.custodyId
          || execution.closedNativeCustodies[input.custodyId] !== undefined
          || execution.closedNativeCustodyRecovery?.[input.custodyId] !== undefined) throw new Error('Cold native custody original changed')
      execution.closedNativeCustodies = { ...execution.closedNativeCustodies, [input.custodyId]: closed }
      if (input.helperClosures) {
        const byThread = new Map(helpers.map(helper => [helper.nativeThreadId, helper]))
        for (const member of Object.values(execution.nativeHelpers ?? {})) {
          const original = byThread.get(member.nativeThreadId)
          if (Object.values(member.nativeCodeModeCollections).some(head => !isCollectionSettled(head)) ||
              (original ? member.nativeCustodyId !== original.custodyId || member.closedNativeCustodies[original.custodyId] !== undefined
                : !member.closedNativeCustodies[member.nativeCustodyId])) throw new Error('Stopped native helper custody changed')
          if (original) {
            member.closedNativeCustodies = { ...member.closedNativeCustodies, [original.custodyId]: original }
            byThread.delete(member.nativeThreadId)
          }
        }
        if (byThread.size) throw new Error('Stopped native helper has no current original')
      }
      execution.closedNativeCustodyRecovery = { ...execution.closedNativeCustodyRecovery, [input.custodyId]: provenance }
      if (input.restoreCompleted) {
        if (input.unstartedTurn || execution.phase!=='suspending') throw new Error('Stopped terminal execution phase changed')
        execution.phase='completed'
      }
      if (input.unstartedTurn) {
        if (execution.phase !== 'suspending' || execution.role === 'role1' || execution.request.mode !== 'turn'
            || !execution.assignmentId || closed.finalCommandSequence !== 0 || closed.commands.length !== 0) {
          throw new Error('Unstarted turn failure differs from its bound scientific assignment')
        }
        execution.unstartedTurnFailure = provenance.recovery
        execution.phase = 'failed'
      }
      execution.updatedAt = new Date().toISOString()
    })
  }

  private copyExecution(execution: ParticipantExecutionRecord): ParticipantExecutionRecord {
    // Detach mutable controls. Requests and other frozen payloads are shared.
    return composeExecution(structuredClone(controlOf(execution)), payloadOf(execution))
  }

  private copyState(state: ParticipantHostState): ParticipantHostState {
    const executions: Record<string, ParticipantExecutionRecord> = {}
    for (const [id, execution] of Object.entries(state.executions)) {
      Object.defineProperty(executions, id, { value: this.copyExecution(execution), enumerable: true, configurable: true, writable: true })
    }
    return { ...state, executions, materialCustodyFailures: structuredClone(state.materialCustodyFailures) }
  }

  private async persist(value: ParticipantHostState, retained?: ParticipantHostState): Promise<void> {
    const records: ParticipantPublication['records'] = []
    const obsolete: ParticipantPublication['obsolete'] = []
    const payloads = new Map<string, PayloadReference>(retained && this.payloads)
    const controls = new Map<string, ControlReference>(retained && this.controls)
    const references: DiskIndex['executions'] = {}
    for (const [id, execution] of Object.entries(value.executions)) {
      const prior = this.payloads.get(id)
      let payload = prior
      if (!prior || !samePayloadIdentity(execution, prior.payload)) {
        // Rows are detached by publishChange or parsed from the legacy file.
        const immutable = freeze(payloadOf(execution))
        const text = json({ schemaVersion: 'workstation_control.rh_participant_payload.v1', missionId: this.missionId, executionId: id, payload: immutable })
        payload = { payload: immutable, sha256: digest(text) }
        records.push({ id, kind: 'payload', sha256: payload.sha256, text })
      }
      const selected = payload!
      Object.assign(execution, composeExecution(controlOf(execution), selected.payload))
      const controlText = serializeControl(this.missionId, id, selected.sha256, execution)
      const priorControl = this.controls.get(id)
      const control = priorControl?.text === controlText ? priorControl : { sha256: digest(controlText), text: controlText }
      if (control !== priorControl) records.push({ id, kind: 'control', sha256: control.sha256, text: control.text })
      payloads.set(id, selected)
      controls.set(id, control)
    }
    if (retained) value.executions = { ...retained.executions, ...value.executions }
    for (const [id, control] of controls) {
      Object.defineProperty(references, id, { value: { controlSha256: control.sha256 }, enumerable: true })
    }
    const index: DiskIndex = { ...value, schemaVersion: 'workstation_control.rh_participant_host_index.v2', executions: references }
    for (const [id, prior] of this.controls) {
      if (controls.get(id)?.sha256 !== prior.sha256) obsolete.push({ id, sha256: prior.sha256 })
    }
    await this.dispatchPublication({ records, index: json(index), obsolete })
    // Only a confirmed publication advances memory. An uncertain replacement
    // can leave the old or new index on disk; load reconciles its actual bytes.
    // Unreferenced candidates retain the original work for crash recovery.
    this.payloads = payloads
    this.controls = controls
  }
}
