import { observeTeamBalance, type TeamBalanceRequest } from './participant-team-balance.js'
import { ParticipantResearchHealth, type ResearchHealthOwners } from './participant-research-health.js'
import { ParticipantScientificReading } from './participant-scientific-reading.js'
import type { ParticipantCalculations } from './participant-calculations.js'
import { COLLATZ_PROJECT_ID, RH_PROJECT_ID, scientificProject } from './scientific-project.js'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { isDeepStrictEqual } from 'node:util'
import { boundaryErrorLogFields, GoalEpochMissionConsistencyError, managedRegistrationAdmissionReady, ManagedParticipantRecoveryPreflightError, resolveGoalEpochInstructions, undeliveredManagedHelperTool } from '../../../packages/codex-thread-core/dist/index.js'

import type {
  CodexAppServerBoundaryOptions, CodexExecutionObservation, DynamicToolCall, DynamicToolCallResult, DynamicToolSpec, PendingManagedToolCheck,
  GoalEpochDiagnosticEvent, GoalEpochMaterializedIdentity, GoalEpochNativeMaterialObservation,
  GoalEpochNativeMaterialCustodyOutcome, GoalEpochOperationContext, GoalEpochStopContext, ManagedToolParkEvent,
  ManagedParticipantControl, ManagedParticipantContinuingCommand,
  ManagedHelperTurn, ManagedParticipantRequest, ManagedParticipantState, ManagedParticipantIdentity, ManagedParticipantMaterializedIdentity, ManagedParticipantActivationContent, CodexManagedParticipantBoundary,
} from '../../../packages/codex-thread-core/dist/index.js'
import type { RhObservationPosition } from '../../../packages/codex-remote-core/dist/rh-observation.js'
import { scrubObservationValue } from '../../../packages/codex-remote-core/dist/observation-content.js'
import { createLogger } from '../../../packages/codex-thread-core/dist/logger.js'
import type { MissionHostConfig, Role1CollaborationPolicy } from './config.js'
import type { MissionExecutionObserver } from './execution-observer.js'
import type { JsonObject, ParticipantBinding, ParticipantMissionOwnerBridge, ParticipantPackAdmission } from './mission-bridge.js'
import { MissionBridgeError } from './mission-bridge.js'
import {
  FORMAL_REVIEW_PEER_DISCUSS_ORGANIZATION_GUIDE,
  FORMAL_REVIEW_PEER_DISCUSS_TOOL_SPEC,
  PEER_DISCUSS_ORGANIZATION_GUIDE,
  PEER_DISCUSS_ORGANIZATION_OPERATION,
  PEER_DISCUSS_TOOL_NAME,
  PEER_DISCUSS_TOOL_SPEC,
  PEER_FORMAL_REVIEW_ROLES,
  formalReviewScopeKey,
  isFormalReviewPeerEligible,
  isFormalReviewPeerGated,
  isRole1StrategicWriteLocked,
  strategicPeerOrientation,
  type FormalReviewPeerMetadata,
  type FormalReviewPeerRole,
  type FormalReviewSubmissionDecision,
  type PeerAutoSplitTriggerKind,
  type Role1PeerDeliberationOwner,
} from './participant-peer-discuss.js'
import { commissionReviewGuide, commissionReviewOperation, ParticipantReviewCommission } from './participant-review-commission.js'
import { exactOwnerRetrievalHandle, intermediateCaseKindRefusal, intermediateRequestRefusal, intermediateSecondJudgmentUnneeded, missionLaunchContract, modelMissionCall, modelMissionUsage, ownerTimingObserver, participantFormalGrantRefusal, participantRequestCorrection, participantResearchReadCorrection, participantShapeRejectedBeforeDispatch, requireMissionHostSnapshot } from './mission-host.js'
import { openingMissionHandle } from './opening-delivery.js'
import { PREVIEW_EXECUTION, prospectiveOpening, renderParticipantOpening, type OpeningRecord, type ProspectiveOpening } from './participant-opening.js'
import { ParticipantSendRequestError, participantDigest, participantMessageId, type ParticipantCommunications, type ParticipantDeliveryTarget, type ParticipantInputOpportunity } from './participant-communications.js'
import { ParticipantAdmissionDeniedError } from './participant-control.js'
import { ToolActivity, ParticipantTimings, timedParticipantTool, timeParticipantStage, type WriterTimings } from './participant-timing.js'
import { CalculationReadFieldError, calculationReadFieldError, type CalculationRecord } from './participant-calculations.js'
import { CommandFeedback, type CommandObservation } from './participant-command-feedback.js'
import { ownedFollowup, ownedSelector, trialSelector } from './participant-owned-command.js'
import { readLostCalculationProof } from './participant-stopped-calculation.js'
import { ParticipantA1Archive, a1ArchiveIntent, type A1ArchiveInputs, type A1ScientificSource } from './participant-a1-archive.js'
import { formalCorrections, formalCorrection, role1ProofNotices, type Role1ProofNotice } from './participant-proof-attention.js'
import { ParticipantInstructionBindingError, effectiveParticipantInstructions, resolveParticipantInstructions } from './participant-instructions.js'
import { RepeatedReply, repeatedReplyHint } from './repeated-reply.js'
import { ExecutiveCoverage } from './participant-executive-coverage.js'
import { effectiveParticipantModelRequest, type ParticipantModelPolicy } from './participant-model-policy.js'
import { requireApeirosResearch, requireApeirosTurn } from './apeiros-research.js'
import {
  continuationRequest, continuedTurnTerminal, continuesResearch, continuingRole, controlAction, matchesRecordedChoice, operationalProgress,
  researchControlGuide, samplingDelay, turnScope, turnSubmission, type TurnEvent, type TurnProgress, type TurnSubmission,
} from './participant-continuation.js'
import { deliverCurrentMissionPurpose, deliverParticipantRuntimePolicy, deliverHeldCalculationUpdate, deliverHeldHelperRecovery } from './participant-runtime-policy.js'
import type { ParticipantNotifications } from './participant-notifications.js'
import { ParticipantDirectionCustody, type ParticipantDirectionRecord } from './participant-directions.js'
import { readVerifiedHelperRecovery, readVerifiedWorkerTransfer } from './participant-worker-transfer.js'
import { ParticipantOperationCustody, ParticipantPageRequestError, ParticipantResultCustody, type ParticipantOperationState } from './participant-results.js'
import { closedCompletedCustody, closedTerminalResearchGoal, familyClosed, nativeOutputCollections, retainedHelperCustodyClosed } from './participant-closed-completion.js'
import { ParticipantNativeOutputCustody } from './participant-native-output.js'
import { ParticipantHelperRetirement } from './participant-helper-retirement.js'
import { HelperHandoffActivity, helperRecoveryTexts, interruptedFamilyHelpers, parkedFamilyHelpers } from './participant-helper-recovery.js'
import { readVerifiedMaterialRetirement, role1GoalCorrection, validateParticipantRecoveryReferences } from './participant-stopped-recovery.js'
import { researchPageImages } from './research-page-images.js'
import { discoveryGuidance } from './research-reader-guidance.js'
import { DiscoveryContinuations } from './discovery-continuations.js'
import {
  ParticipantStateStore, participantRequestBindingMetadata, isCollectionSettled, role1ResponsibilityId, type ParticipantExecutionRecord, type ParticipantRole, type ParticipantClosedNativeCustody,
  type ParticipantParkedHelpers,
} from './participant-state.js'

type RecordRead = { record_kind: string; record_id: string; revision: number; payload_digest: string; document: JsonObject }
type SupervisionMember = Pick<ParticipantExecutionRecord, 'executionId' | 'participantId' | 'nativeThreadId'
  | 'role' | 'assignmentId' | 'responsibilityId' | 'launchId'>
type ParticipantPreflightRefusal = { execution: ParticipantExecutionRecord; error: MissionBridgeError | CalculationReadFieldError; retained: boolean }

/** One actual App Server and original native root per independent participant. */
export interface ParticipantNativeExecution extends CodexManagedParticipantBoundary {
  researchFamilyPid?(): number | null
  readManagedHelperMembership?(rootThreadId: string, signal: AbortSignal): Promise<ManagedParticipantControl | null>
  start(signal?: AbortSignal): Promise<void>
  stop(): Promise<void>
  waitForFatalBoundaryFence(): Promise<void>
}

export interface ParticipantBoundaryCallbacks {
  readonly participantRole?: ParticipantRole
  prepareManagedHelperTool?: CodexAppServerBoundaryOptions['prepareManagedHelperTool']
  onGoalEpochDiagnostic(event: GoalEpochDiagnosticEvent): void
  onExecutionObservation(event: CodexExecutionObservation): RhObservationPosition | void
  isIndependentDynamicToolRead: NonNullable<CodexAppServerBoundaryOptions['isIndependentDynamicToolRead']>
  preflightDynamicToolCall?(call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult | null>
  onDynamicToolCall(call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult>
  onManagedToolParkedBeforeDispatch?(call: DynamicToolCall, context: GoalEpochOperationContext, event: ManagedToolParkEvent): Promise<DynamicToolCallResult | null>
  onNativeMaterialObserved(observation: GoalEpochNativeMaterialObservation, context: GoalEpochOperationContext): Promise<GoalEpochNativeMaterialCustodyOutcome | void>
  onGoalTermination(context: GoalEpochStopContext): Promise<void>
  onMissionFence(context: GoalEpochStopContext, originalError?: unknown): Promise<void>
  onManagedParticipantIdentityMaterialized(identity: ManagedParticipantMaterializedIdentity): Promise<ManagedParticipantActivationContent | void>
  onManagedParticipantBeforeRelease(identity: ManagedParticipantIdentity & { custodyId: string }): Promise<void>
  mayReleaseManagedParticipant?(): boolean
  onParticipantInputOpportunity(identity: ManagedParticipantIdentity): void
  onManagedHelperInputOpportunity?(opportunity: ManagedHelperTurn): void
}

export interface ParticipantBoundaryFactory {
  create(workspaceRoot: string, callbacks: ParticipantBoundaryCallbacks,
    exclusions?: CodexAppServerBoundaryOptions['managedDynamicToolExclusions']): ParticipantNativeExecution
}

/** Operational restrictions are independent of scientific authority and proof state. */
export interface ParticipantOperationalControl {
  admitTurn?(reserve: () => Promise<boolean>): Promise<boolean>
  admit<T>(admission: () => Promise<T>, order?: 'ordered' | 'scientific_material', timings?: WriterTimings,
    waiting?: AbortSignal): Promise<T>
  settle<T>(settlement: () => Promise<T>, order?: 'ordered' | 'scientific_material' | 'materialization', timings?: WriterTimings): Promise<T>
  blocked(): boolean
  isShuttingDown?(): boolean
  quotaOnlyBlocked?(): boolean
  quotaSuspended(evidence: JsonObject): Promise<void>
  refreshCapacity?(): Promise<void>
  pauseOperationIdentity(): Promise<string | null>
  isPlannedPause(id: string): boolean
  changed(): void
}

export interface ParticipantToolOwners {
  a1ArchiveHistory?: Pick<A1ArchiveInputs, 'items' | 'turnStatus'>
  inspect(request: unknown, caller: ParticipantBinding, timings?: ParticipantTimings): Promise<JsonObject>
  communicate(request: unknown, caller: ParticipantBinding, timings?: ParticipantTimings, internalHelper?: boolean): Promise<JsonObject>
  handbacks?: ParticipantCommunications['handbacks']
  inputOpportunity(opportunity: ParticipantInputOpportunity): Promise<void>
  queueStoppedScientificCall: ParticipantCommunications['queueStoppedScientificCall']
  hasPendingStoppedScientificCalls: ParticipantCommunications['hasPendingStoppedScientificCalls']
  deliverStoppedScientificCalls: ParticipantCommunications['deliverStoppedScientificCalls']
  reconcileInput(executionId: string): Promise<void>
  responsibilityChanged(responsibilityId: string): Promise<void>
  scientificOverview?(): JsonObject | undefined
  serviceOverview?(): JsonObject | undefined
  memberCommands?: ParticipantCalculations['memberCommands']
  organizationChanged(event: { binding?: ParticipantBinding | null; operationId: string; operation: string; changes: unknown[]; request: unknown; result: unknown }): Promise<JsonObject[]>
  proofAttention(notices: Role1ProofNotice[]): Promise<void>
  researchBlock: ParticipantCommunications['reportResearchBlock']
  ordinaryCommand?(observation: CommandObservation): Promise<boolean | null>
  commandFeedback?: ParticipantCommunications['reportCommandFeedback']
  calculation(request: unknown, caller: ParticipantBinding, operationId: string, timings?: ParticipantTimings): Promise<JsonObject>
  /** Closed custody is supplied only after failed recovery is proved unbound and
   * physically closed; an absent boundary is not itself that authorization. */
  stopCalculations(executionId: string, pauseOperationId: string, closedCustodyId?: string, quotaOnly?: boolean,
    options?: { stopUnregisteredCommands?: boolean }): Promise<JsonObject>
  calculationMaterials(executionId: string): Promise<JsonObject[]>
  /** Existing exact independent-review and formal owners, with participant authority. */
  formal(tool: string, request: unknown, caller: ParticipantBinding, signal: AbortSignal, operationId: string, nativeCallerThreadId?: string): Promise<JsonObject>
  formalTools(role: ParticipantRole): readonly DynamicToolSpec[]
  excludedFormalToolNames(role: ParticipantRole): readonly string[]
  /** Optional toggleable Phase 2 Role1 paired strategic peer deliberation owner. */
  peerDiscuss?: Role1PeerDeliberationOwner
}

function object(value: unknown, label: string): JsonObject {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Invalid ${label}`)
  return value as JsonObject
}
function text(value: unknown, label: string): string {
  if (typeof value !== 'string' || value.trim() !== value || value.length === 0) throw new Error(`Invalid ${label}`)
  return value
}
/** All moved roots participate in conflict detection, including the roots after
 * the first in either of two concurrent moves. Core validates the full request. */
function supervisionMove(operation: string) {
  return operation === 'transfer_supervision' || operation === 'balance_supervision'
}
function supervisionRoots(input: JsonObject): string[] {
  const rest = input.additional_assignments ?? []
  if (!Array.isArray(rest)) throw new Error('Invalid additional assignments')
  return [input, ...rest.map(a => object(a, 'additional assignment'))]
    .map(a => text(a.assignment_id, 'supervision assignment'))
}
function records(value: JsonObject): RecordRead[] {
  if (!Array.isArray(value.records)) throw new Error('Organization owner omitted its records')
  return value.records.map(item => {
    const row = object(item, 'organization record')
    if (!Number.isSafeInteger(row.revision) || Number(row.revision) < 1) throw new Error('Invalid organization revision')
    return {
      record_kind: text(row.record_kind, 'organization kind'), record_id: text(row.record_id, 'organization identity'),
      revision: Number(row.revision), payload_digest: text(row.payload_digest, 'organization digest'),
      document: object(row.document, 'organization document'),
    }
  })
}
function result(value: JsonObject): JsonObject { return object(value.result, 'original owner result') }
function operationId(executionId: string, callId: string): string {
  return createHash('sha256').update(`${executionId}\0${callId}`).digest('hex')
}
function participantToolId(executionId: string, rootThreadId: string, threadId: string, callId: string): string {
  return operationId(executionId, threadId === rootThreadId ? callId : `${threadId}\0${callId}`)
}
// Native GoalService limits an objective to 4000 Unicode characters. The full
// scientific purpose remains owner data in initial context and the Core record;
// it must never be truncated merely to fit the execution carrier.
export function participantGoalObjective(purpose: string, missionId: string, responsibilityId: string, assignmentId: string | null, projectId: string = RH_PROJECT_ID): string {
  if (Array.from(purpose).length <= 4000) return purpose
  const carrier = [
    `Carry out the complete assigned mathematical purpose supplied verbatim in your initial scientific context, toward the Mission's ${scientificProject(projectId).shortName} objective.`,
    'Preserve every scope condition and qualification in that full purpose. This native Goal is an execution carrier, not a shortened scientific assignment.',
    `Canonical Mission: ${missionId}`,
    `Canonical responsibility: ${responsibilityId}`,
    ...(assignmentId === null ? [] : [`Canonical assignment: ${assignmentId}`]),
    `Complete assigned purpose SHA-256: ${createHash('sha256').update(purpose).digest('hex')}`,
  ].join('\n')
  if (Array.from(carrier).length > 4000) throw new Error('Canonical purpose references exceed the native Goal carrier bound')
  return carrier
}
const SAFE_OWNER_FAILURE_CODES = new Set([
  ...Object.keys(formalCorrections),
  'mission_operation_not_allowed', 'mission_operation_request_invalid',
  'mission_host_bridge_request_invalid', 'mission_organization_invalid',
  'mission_organization_permission_denied', 'invalid_invocation', 'workspace_error',
])
const OPERATOR_OWNER_FAILURE_CODES = new Set([...SAFE_OWNER_FAILURE_CODES, 'mission_operation_unavailable'])

function bridgeFailureLogFields(error: MissionBridgeError): JsonObject {
  const codes = new Set<string>()
  for (const issue of error.ownerErrors) {
    if (!issue || typeof issue !== 'object' || Array.isArray(issue)) continue
    const code = (issue as JsonObject).code
    if (typeof code === 'string' && OPERATOR_OWNER_FAILURE_CODES.has(code)) codes.add(code)
  }
  const { exitCode, responseError } = error.processDiagnostic
  return {
    ...(error.commandDiagnostic ? { owner_command: error.commandDiagnostic } : {}),
    owner_codes: [...codes],
    exit_code: typeof exitCode === 'number' && Number.isInteger(exitCode) && exitCode >= 0 && exitCode <= 255 ? exitCode : null,
    signal_reported: error.terminationSignal !== null,
    ...(responseError === null ? {} : { response_error:
      ['ENOENT', 'SyntaxError', 'invalid_owner_envelope'].includes(responseError) ? responseError : 'other' }),
  }
}
// Native and Host failures can embed provider text in their message and frame names.
// Only emit stable installed module identities plus numeric coordinates from real frames.
const diagnosticModules = new Map([
  ...['participant-host', 'participant-runtime', 'participant-control', 'participant-state',
    'participant-native-output', 'participant-communications', 'participant-instructions', 'mission-bridge', 'main']
    .map(name => [new URL(`./${name}.js`, import.meta.url).href, name] as const),
  ...['boundary', 'managed-participant'].map(name =>
    [new URL(`../../../packages/codex-thread-core/dist/${name}.js`, import.meta.url).href, `codex-thread-core/${name}`] as const),
])

function participantFailureLocations(error: unknown): JsonObject[] {
  if (!(error instanceof Error)) return []
  try {
    const stack = error.stack
    const message = Object.getOwnPropertyDescriptor(error, 'message')?.value
    if (typeof stack !== 'string' || (message !== undefined && typeof message !== 'string')) return []
    // The message may itself contain newlines and text resembling owned stack frames.
    const messageAt = message ? stack.indexOf(message) : 0
    if (messageAt < 0) return []
    const start = stack.indexOf('\n', messageAt + (message?.length ?? 0))
    if (start < 0) return []
    const locations: JsonObject[] = []
    for (const frame of stack.slice(start + 1, start + 16385).split('\n', 32)) {
      const match = /^\s+at (?:[^\n]*[ (])?(file:\/\/[^()\s]+):(\d{1,6}):(\d{1,5})\)?$/.exec(frame)
      const module = match && diagnosticModules.get(match[1]!)
      if (module) locations.push({ module, line: Number(match![2]), column: Number(match![3]) })
      if (locations.length === 3) break
    }
    return locations
  } catch { return [] }
}

export function originalOperationRead(originalId: string): JsonObject {
  return { tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: originalId } } }
}

function unnecessaryAdmitterReceipt(operationId: string, outcome: 'not_executed' | 'grant_not_issued', reviewHandle: string | null): JsonObject {
  return { status: 'rejected', operation_id: operationId, error: { code: 'participant_formal_second_judgment_unneeded', outcome },
    ...(reviewHandle ? { review_read: { tool: 'rh_mission_research_read', arguments: { mode: 'retrieve', selection: {
      mode: 'read', purpose: 'Read the independent Review on this exact intermediate Case.', ids: [reviewHandle] } } } } : {}),
    meaning: 'This intermediate Case has no pending second judgment. Its independent reviewer handles ordinary publication.' }
}

function ownUnconfirmedScientificSubmission(original: ParticipantOperationState | null, recipient: ParticipantBinding): JsonObject | null {
  if (!original || original.state !== 'completed' || original.success !== false || original.response?.status !== 'not_confirmed'
    || original.response.operation_id !== original.operationId || (original.request as JsonObject | null)?.tool !== 'rh_mission') return null
  const source = original.nativeSource
  if (!source || original.binding.participantId !== recipient.participantId || original.binding.executionId !== recipient.executionId
    || source.threadId !== recipient.nativeThreadId) return null
  // Helpers share their parent's Core binding. The source and the Host-assigned
  // operation ID identify the exact native author of this private submission.
  if (participantToolId(recipient.executionId, original.binding.nativeThreadId, source.threadId, source.callId) !== original.operationId) return null
  return { status: 'host_retained_submission_outcome_unconfirmed', request: original.request,
    custody_reference: { reference: `participant-operation:${original.binding.executionId}#${original.operationId}`, identity: `sha256:${original.requestDigest}` } }
}

function researcherDirectionRefusal(request: { operation?: unknown, input?: unknown }, issue: JsonObject): boolean {
  if (issue.code !== 'mission_organization_permission_denied' || issue.outcome !== 'not_executed') return false
  const input = request.input as JsonObject | undefined
  if (input?.target_kind !== 'assignment' || typeof input.target_id !== 'string' || !input.target_id.trim()) return false
  if (issue.reason === 'supervisor_required') return request.operation === 'set_work_state'
    && (input.state === 'active' || input.state === 'suspended')
  return issue.reason === 'role1_required' && (request.operation === 'set_work_state' ||
    request.operation === 'prepare_successor' || request.operation === 'transfer_responsibility')
}

function retainedAdmissionDenial(original: ParticipantOperationState): boolean {
  const error = original.response?.error as JsonObject | undefined
  if (original.success !== false || original.response?.status !== 'rejected') return false
  const request = original.request as JsonObject | null
  const tool = request?.tool
  const retainedReview = tool === 'rh_mission_organization'
    && (request?.arguments as JsonObject | null)?.operation === 'submit_intermediate_review'
  if ((error?.code === 'intermediate_admission_candidate_kind_ineligible' && error.outcome === 'case_not_opened')
      || ((error?.code === 'intermediate_judgment_invalid_case' || error?.code === 'intermediate_judgment_closed_case')
        && error.outcome === 'request_not_recorded')) {
    return tool === 'rh_mission_admission_open' || (tool === 'rh_mission_organization'
      && (request?.arguments as JsonObject | null)?.operation === 'open_intermediate_admission_case')
  }
  if (tool === 'rh_mission_formal_grant' && (error?.code === 'participant_formal_case_decided' || error?.code === 'participant_formal_second_judgment_unneeded'
    || error?.code === 'participant_formal_grant_launch_pending' || formalCorrection(error?.code))) return error?.outcome === 'grant_not_issued'
  if (error?.outcome !== 'not_executed') return false
  if (tool === 'rh_mission_organization' && request?.arguments
      && researcherDirectionRefusal(request.arguments as JsonObject, error)) return true
  if (tool === 'rh_mission_a1_review' && error.code === 'candidate_a1_review_request_invalid') {
    return (request?.arguments as JsonObject | null)?.mode === 'submit'
  }
  if (tool === 'rh_mission_admission' && error.code === 'participant_admission_empty_request') {
    return isDeepStrictEqual(request?.arguments, {})
  }
  if (tool === 'rh_mission_organization' && (error.code === 'participant_organization_input_invalid' || error.code === 'participant_formal_second_judgment_unneeded' || formalCorrection(error.code))) return true
  if ((tool === 'rh_mission_admission' || retainedReview) && error.code === 'intermediate_admission_terminal_field') return true
  if (tool === 'rh_mission' && error.code === 'mission_operation_request_invalid') return true
  if (tool === 'rh_mission_message' && error.code === 'participant_message_send_invalid') return true
  if (tool === 'rh_mission_a1_review' || tool === 'rh_mission_admission' || retainedReview) return error.code === 'participant_runtime_formal_grant_required'
  const args = request?.arguments as JsonObject | null
  const filePack = tool === 'rh_mission_message' && (args?.operation ?? args?.mode) === 'pack_files'
  return (tool === 'rh_mission' || tool === 'rh_mission_formal_grant' || filePack)
    && (error.code === 'participant_execution_paused' || error.code === 'participant_control_admission_closed')
}

function originalEffectRecovery(tool: string, request: JsonObject, binding: ParticipantBinding, originalId: string): JsonObject {
  if (tool === 'rh_mission_calculation') {
    const ids = ownedSelector(request) ?? trialSelector(request)
    if (ids && ids.execution_id === binding.executionId) {
      const followup = ownedFollowup(ids, originalId)
      return { owner_read: { tool, arguments: followup.original }, followup,
        meaning: 'Read the original native operation and check this exact command. An interrupted reply does not establish whether the command received a signal.' }
    }
  }
  if (tool === 'rh_mission_message' && request.operation === 'unpack_files') {
    return { owner_read: originalOperationRead(originalId),
      meaning: 'Read the original receipt. If it is unavailable, repeat unpack_files with the same Capture and destination. The tool verifies an existing directory against the Capture and preserves conflicting files.' }
  }
  if (tool === 'rh_mission_message' && request.operation === 'send' && typeof request.operation_id === 'string') {
    const personal = (request.target as JsonObject | null)?.kind === 'participant'
    return { owner_read: { tool: 'rh_mission_message', arguments: { operation: 'read', message_id: participantMessageId(binding, request.operation_id),
      ...(personal ? { receipt_only: true } : {}) } },
      meaning: 'Read the original message receipt to establish storage and delivery. An exact retry uses the same message operation_id, target and content. Sending to a different addressee is a separate decision and requires a new operation_id.' }
  }
  return { owner_read: originalOperationRead(originalId),
    meaning: 'Recover the exact original owner operation before repeating an effect. This response is not proof of noncommit.' }
}

function wireError(error: unknown): JsonObject {
  // Raw messages/stderr can contain provider responses or private paths. These
  // exact owner codes preserve a useful rejection distinction without copying
  // arbitrary strings or implying that an interrupted effect did not commit.
  const ownerCodes = error instanceof MissionBridgeError ? [...new Set(error.ownerErrors.flatMap(value => {
    if (value === null || typeof value !== 'object' || Array.isArray(value)) return []
    const code = (value as JsonObject).code
    return typeof code === 'string' && SAFE_OWNER_FAILURE_CODES.has(code) ? [code] : []
  }))] : []
  const errorClass = error instanceof ParticipantInstructionBindingError ? 'ParticipantInstructionBindingError'
    : error instanceof ManagedParticipantRecoveryPreflightError ? 'ManagedParticipantRecoveryPreflightError'
    : error instanceof MissionBridgeError ? 'MissionBridgeError' : boundaryErrorLogFields(error).error_class
  return { error_class: errorClass, outcome: 'unresolved',
    ...(ownerCodes.length ? { owner_codes: ownerCodes } : {}),
    ...(error instanceof ParticipantInstructionBindingError ? { recovery_code: error.code } : {}),
    ...(error instanceof ManagedParticipantRecoveryPreflightError ? { recovery_code: error.code,
      recovery_stage: error.stage, native_submission_started: error.nativeSubmissionStarted } : {}) }
}

function organizationReadBusy(error: unknown, mode: 'mission_execution' | 'original_operation'): boolean {
  if (!(error instanceof MissionBridgeError) || error.exitCode !== 1 || error.terminationSignal !== null) return false
  const command = error.commandDiagnostic
  const [owner] = error.ownerErrors
  return command?.action === 'read_organization' && command.mode === mode &&
    command.owner_failure_diagnostic !== undefined && error.ownerErrors.length === 1 &&
    owner !== null && typeof owner === 'object' && !Array.isArray(owner) &&
    (owner as JsonObject).code === 'mission_operation_unavailable'
}

function formalPacketOpening(tool: string) {
  return { tool, arguments: { mode: 'retrieve', page_size: 1 } }
}

function formalCursorFailure(error: unknown, tool: string, request: JsonObject): JsonObject | null {
  if (request.mode !== 'retrieve' || typeof request.cursor !== 'string' ||
      !(error instanceof MissionBridgeError) || error.exitCode !== 1 || error.terminationSignal !== null ||
      error.processDiagnostic.responseError !== null || error.commandDiagnostic?.action !== 'execute_participant_formal' ||
      error.ownerErrors.length !== 1) return null
  const code = tool === 'rh_mission_admission' ? 'admission_cursor_invalid'
    : tool === 'rh_mission_a1_review' ? 'candidate_a1_review_cursor_invalid' : null
  const [issue] = error.ownerErrors
  if (!code || !issue || typeof issue !== 'object' || Array.isArray(issue) || (issue as JsonObject).code !== code) return null
  return { error: { code }, correction: {
    message: 'Use the previous page’s continue_packet request unchanged. Each cursor is bound to its grant and page_size. If the request is unavailable or stale, reopen this assigned packet.',
    reopen_call: formalPacketOpening(tool),
  }, meaning: 'No page was returned.' }
}

function intermediateSubmissionCorrection(error: unknown, request: JsonObject): string | null {
  if (!(error instanceof MissionBridgeError) || error.exitCode !== 1 || error.terminationSignal !== null ||
      error.processDiagnostic.responseError !== null || error.commandDiagnostic?.action !== 'execute_participant_formal' ||
      error.ownerErrors.length !== 1 || request.mode !== 'submit') return null
  const [issue] = error.ownerErrors
  if (issue === null || typeof issue !== 'object' || Array.isArray(issue) ||
      (issue as JsonObject).code !== 'intermediate_admission_terminal_field') return null
  if ('reconstruction' in request)
    return 'Core declined this intermediate Review before recording it. Move the mathematical derivation into review_finding, keep its sources in cited_basis, omit reconstruction, and submit the corrected Review.'
  if ('verified_reconstruction' in request)
    return 'Core declined this intermediate Decision before recording it. Explain the decisive inference in decision_basis, omit verified_reconstruction, and submit the corrected Decision.'
  return null
}

function nativeCompletionHasWork(actual: ManagedParticipantState): boolean {
  const control = actual.control
  if (actual.freshness !== 'fresh' || actual.activeTurnId !== null || actual.pendingOwnerOperations !== 0
      || control?.helperRetirementEligible === false
      || (actual.internalHelperParentThreadId !== undefined && ['active', 'blocked'].includes(actual.goal?.status ?? ''))
      || actual.uncertainInputs.length !== 0 || actual.commandCoverage === 'recovered_partial'
      || control === null || control.unsupportedReason || control.admittedTools !== 0 || control.activeInference !== 0
      || control.waitingInference !== 0 || control.activeOwnerOperations !== 0 || control.unresolvedCodeModeExecutions.length !== 0
      || (control.familyAdmittedTools ?? 0) !== 0 || (control.familyActiveInference ?? 0) !== 0
      || (control.familyWaitingInference ?? 0) !== 0 || (control.familyActiveOwnerOperations ?? 0) !== 0
      || actual.commands.some(command => !(command.status === 'declined' && command.processId === null)
        && (!['completed', 'failed'].includes(command.status) || command.descendantStatus !== 'settled'))) return true
  const helpers = actual.internalHelpers ?? []
  if (!actual.internalHelperParentThreadId && control.helpersCoverage !== undefined) {
    if (control.helpersCoverage !== 'current_family_incarnation' || !control.helperMembers || !actual.internalHelpers
        || control.helperMembers.length !== helpers.length || control.helperMembers.some(member => !helpers.some(helper =>
          helper.threadId === member.threadId && helper.internalHelperParentThreadId === member.parentThreadId
          && helper.executionId === actual.executionId && helper.control?.custodyId === member.custodyId))) return true
  }
  return helpers.some(nativeCompletionHasWork)
}

function currentResearchBinding(e: ParticipantExecutionRecord, actual: ManagedParticipantState): boolean {
  return continuesResearch(e) && actual.mode === 'turn' && actual.freshness === 'fresh'
    && actual.threadId === e.nativeThreadId && actual.executionId === e.executionId && !actual.internalHelperParentThreadId
    && actual.control?.custodyId === e.nativeCustodyId && actual.control.executionId === e.executionId
    && actual.control.managedContinuation === 'compare_and_start_v1' && !actual.control.unsupportedReason
    && Number.isSafeInteger(actual.control.blockedTools) && actual.control.blockedTools >= 0
    && (e.continuation.retainedGoal ? actual.goal?.objective === e.request.objective
      && ['paused', 'usageLimited'].includes(actual.goal.status) : actual.goal === null)
}

function drainedNativeCompletion(execution: ParticipantExecutionRecord, actual: ManagedParticipantState): boolean {
  const terminal = continuesResearch(execution) ? currentResearchBinding(execution, actual) && continuedTurnTerminal(execution, actual)
    : actual.mode === 'turn' ? actual.latestTurn?.status === 'completed' : actual.goal?.status === 'complete'
  return terminal && drainedResearchWork(execution, actual)
}

function drainedResearchWork(execution: ParticipantExecutionRecord, actual: ManagedParticipantState): boolean {
  const currentHelpers = new Set(actual.internalHelpers?.map(helper => helper.threadId) ?? [])
  return !nativeCompletionHasWork(actual)
    && nativeOutputCollections(execution).every(isCollectionSettled)
    && Object.values(execution.nativeHelpers ?? {}).every(helper => currentHelpers.has(helper.nativeThreadId)
      || helper.closedNativeCustodies[helper.nativeCustodyId] !== undefined)
}

function retainedClosedParkedCustody(execution: ParticipantExecutionRecord): boolean {
  if (!retainedHelperCustodyClosed(execution) || nativeOutputCollections(execution).some(collection => !isCollectionSettled(collection))) return false
  const record = (value: unknown): JsonObject | null => value !== null && typeof value === 'object' && !Array.isArray(value) ? value as JsonObject : null
  const closed = execution.nativeCustodyId === null ? undefined : execution.closedNativeCustodies[execution.nativeCustodyId]
  const stopped = execution.lastNativeState
  const participant = record(stopped?.participant)
  const control = record(participant?.control)
  const empty = (value: unknown) => Array.isArray(value) && value.length === 0
  // initialize() has validated the completed recovery operation before native
  // admission. This basis is an actual externally closed, preserved Session,
  // not a rewritten historical parked readback. A new preflight failure must
  // not erase that closed custody merely because the old pause was unfinished.
  const recovered = execution.nativeCustodyId === null ? undefined
    : execution.closedNativeCustodyRecovery?.[execution.nativeCustodyId]
  if (recovered?.kind === 'external_containment_reconciled'
      && execution.nativeThreadId !== null && closed?.executionId === execution.executionId
      && closed.nativeThreadId === execution.nativeThreadId && closed.custodyId === execution.nativeCustodyId
      && !execution.pendingStoppedRecovery && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled)) return true
  // A failed hold can leave phase=suspending without changing the already
  // parked original. Conversely, a phase label alone is not native custody.
  return execution.nativeThreadId !== null && closed?.executionId === execution.executionId
    && closed.nativeThreadId === execution.nativeThreadId && closed.custodyId === execution.nativeCustodyId
    && stopped?.state === 'parked' && participant?.threadId === execution.nativeThreadId
    && participant.executionId === execution.executionId && participant.freshness === 'fresh'
    && participant.lifecycle === 'suspended' && participant.commandCoverage !== 'recovered_partial'
    && !['active', 'blocked'].includes(String(participant.goalStatus))
    && participant.pendingOwnerOperations === 0 && empty(participant.uncertainInputs)
    && control?.executionId === execution.executionId && control.custodyId === closed.custodyId
    && control.held === true && !control.unsupportedReason && control.admittedTools === 0
    && control.activeInference === 0 && control.activeOwnerOperations === 0 && empty(control.unresolvedCodeModeExecutions)
    && (closed.finalCommandSequence === null || control.commandSequence === closed.finalCommandSequence)
    && record(stopped.calculations)?.status === 'ready' && record(stopped.nativeOutputs)?.status === 'ready'
    && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled)
}

function settledClosedParkedExecution(execution: ParticipantExecutionRecord): boolean {
  if (execution.phase !== 'suspended' || execution.pendingStoppedRecovery || !retainedClosedParkedCustody(execution)) {
    return false
  }
  const stopped = execution.lastNativeState
  const participant = stopped?.participant !== null && typeof stopped?.participant === 'object'
    && !Array.isArray(stopped?.participant) ? stopped.participant as JsonObject : null
  if (participant === null || participant.goalStatus === 'complete') return false
  const latestTurn = participant.latestTurn !== null && typeof participant.latestTurn === 'object'
    && !Array.isArray(participant.latestTurn) ? participant.latestTurn as JsonObject : null
  if (!continuesResearch(execution) && execution.request.mode === 'turn' && latestTurn?.status === 'completed') return false
  return true
}

function operationalNativeReadback(value: ManagedParticipantState): JsonObject {
  return { threadId: value.threadId, executionId: value.executionId, mode: value.mode,
    freshness: value.freshness, observedAt: value.observedAt, readErrors: value.readErrors,
    lifecycle: value.lifecycle, threadStatus: value.threadStatus, activeTurnId: value.activeTurnId,
    latestTurn: value.latestTurn, goalStatus: value.goal?.status ?? null,
    pendingOwnerOperations: value.pendingOwnerOperations, uncertainInputs: value.uncertainInputs,
    commands: value.commands, commandCoverage: value.commandCoverage, control: value.control,
    ...(value.mode === 'turn' && value.freshness === 'fresh' && value.control?.held &&
      value.latestTurn === null && value.activeTurnId === null && value.unsubmittedInitialTurnSha256
      ? { unsubmittedInitialTurnSha256: value.unsubmittedInitialTurnSha256 } : {}),
    ...(value.internalHelperParentThreadId ? { internalHelperParentThreadId: value.internalHelperParentThreadId } : {}),
    ...(value.internalHelperClosed !== undefined ? { internalHelperClosed: value.internalHelperClosed } : {}),
    ...(value.internalHelpers ? { internalHelpers: value.internalHelpers.map(operationalNativeReadback) } : {}) }
}

function withoutNativeReadTime(snapshot: JsonObject): JsonObject {
  const { observedAt, internalHelpers, ...fields } = snapshot
  return internalHelpers === undefined ? fields : { ...fields, internalHelpers:
    (internalHelpers as JsonObject[]).map(withoutNativeReadTime) }
}

type QuotaParkReceipt = {
  revision: string
  boundary: ParticipantNativeExecution | null
  operationId: string
  outcome: JsonObject
}

function noCalculationWork(result: JsonObject): boolean {
  return result.status === 'ready' && Array.isArray(result.calculations) && result.calculations.length === 0
    && Array.isArray(result.unregistered_pending_commands) && result.unregistered_pending_commands.length === 0
}

function settledCalculationsForOperatorReuse(result: JsonObject): boolean {
  return result.status === 'ready'
    && (!Array.isArray(result.unregistered_pending_commands) || result.unregistered_pending_commands.length === 0)
    && (!Array.isArray(result.unresolved_native_helpers) || result.unresolved_native_helpers.length === 0)
}

function hasPartialActiveRead(execution: ParticipantExecutionRecord): boolean {
  const prior = execution.lastNativeState
  return execution.phase === 'unknown' && execution.failure === null && !execution.pendingStoppedRecovery
    && execution.nativeThreadId !== null && execution.nativeCustodyId !== null
    && prior?.freshness === 'partial' && prior.lifecycle === 'active' && prior.threadId === execution.nativeThreadId
    && prior.executionId === execution.executionId && ((prior.control as JsonObject | null)?.custodyId === execution.nativeCustodyId
      || (prior.mode === 'turn' && prior.control === null && prior.releasedTurnCustodyId === execution.nativeCustodyId))
}

const ORGANIZATION_TOOL: DynamicToolSpec = {
  type: 'function', name: 'rh_mission_organization',
  description: 'Shared Mission organization owner. Use operation=usage with input={} for the index or input={"for_operation":"assign_work"} for one operation. Read current responsibilities, assignments and actual participants; establish or revise work and transfer responsibility through exact revision-bound operations. Native parentage does not confer authority. Recover an uncertain effect with operation=original_operation,input={"operation_id":"<original operation_id>"}; this reads its exact outcome without repeating the effect. Creating an assignment requests bounded Host launch; dispatch and actual materialization are separately observable.',
  inputSchema: { type: 'object', properties: { operation: { type: 'string' }, input: { type: 'object', additionalProperties: true } }, required: ['operation', 'input'], additionalProperties: false },
}
const PAGE_TOOL: DynamicToolSpec = {
  type: 'function', name: 'rh_mission_page',
  description: 'Read this execution’s private result or opening at offset 0. For host_private_json_pages with complete=false, copy handle and pass next_offset as offset. Stop on complete=true or read_failed. Code Mode rh_mission_research_read already joins pages. A successor needs its own authorized view.',
  inputSchema: { type: 'object', properties: { handle: { type: 'string' }, offset: { type: 'integer', minimum: 0 } }, required: ['handle', 'offset'], additionalProperties: false },
}

type GuideField = { properties?: Record<string, GuideField>; oneOf?: GuideField[]; items?: GuideField; description?: string }

function projectParticipantEvidenceGuide(guide: JsonObject): void {
  const input = guide.input_schema as GuideField
  for (const variant of input?.oneOf ?? []) {
    const scopes = variant.properties?.capture_scopes
    for (const scope of scopes?.items?.oneOf ?? []) {
      const adopted = scope.properties?.adopted_root_material
      if (!adopted?.properties) continue
      delete adopted.properties.native_lineage
      adopted.description = 'For your own derivation or a calculation you personally observed, give the exact text and its actual channel. The Host records who submitted it.'
      guide.source_selection = {
        authored_or_observed_material: adopted.description,
        returned_helper_output: {
          tool: 'rh_mission_research_read', arguments: { mode: 'retrieve', selection: {
            mode: 'search', query: '<exact helper thread ID>', kinds: ['capture'], purpose: 'Find the returned helper output used in this Evidence.',
          } },
          next: 'A thread can return several outputs. Use the same tool with selection mode=read, a purpose and a returned artifact handle in ids. Check the text and cite the matching Capture id as captured_material_id and its artifact ordinal as artifact_ordinal.',
        },
      }
      if (Array.isArray(guide.examples)) guide.examples.push({
        label: 'Preserve an exact calculation you observed in your shell',
        call: { operation: 'interpret_material', input: {
          evidence_id: 'evidence:determinant-example', capture_scopes: [{
            adopted_root_material: { channel: 'shell', content: 'det([[1, 2], [2, 4]]) = 0' },
            exact_scope: 'The displayed matrix and its determinant.', coverage: 'complete_artifact',
          }], interpretation: 'The two rows are dependent.', scope: 'This integer matrix.',
          strength: 'exact_finite_identity', limitations: ['The other matrices in the family remain unchecked.'],
          significance: 'A strict positive determinant bound needs a narrower hypothesis.',
        } },
      })
    }
  }
}

function participantMissionProjection(source: MissionHostConfig['missionModelProjection']): MissionHostConfig['missionModelProjection'] {
  // Adapt the executive catalog to the managed participant's actual writing authority.
  const projection = structuredClone(source)
  const { checkpoint: _checkpoint, ...operationGuides } = projection.operationGuides
  projection.operationGuides = operationGuides
  if (operationGuides.interpret_material) projectParticipantEvidenceGuide(operationGuides.interpret_material)
  // Refresh live guidance without changing retained threads' registered tool definitions.
  if (operationGuides.record_candidate) {
    operationGuides.record_candidate.complete_target_claim = 'Declare a complete proof or disproof asserted by this revision. Omit the declaration on a correction that only withdraws, refutes or reports failure of the earlier claim. The earlier A1 remains for independent triage. Renewed complete assertions require the declaration and a fresh A1.'
  }
  projection.usageIndex.operations = (projection.usageIndex.operations as JsonObject[]).filter(item => item.operation !== 'checkpoint')
  projection.usageIndex.semantic_operation_count = Object.keys(operationGuides).length
  const operation = object(object(projection.inputSchema.properties, 'Mission tool properties').operation, 'Mission operation schema')
  operation.enum = (operation.enum as string[]).filter(value => value !== 'checkpoint')
  return projection
}

function helperRequiresParent(call: DynamicToolCall): boolean {
  const input = call.arguments !== null && typeof call.arguments === 'object' && !Array.isArray(call.arguments)
    ? call.arguments as JsonObject : {}
  return ['rh_mission_formal_grant', 'rh_mission_admission_open', PEER_DISCUSS_TOOL_NAME].includes(call.tool)
    || (['rh_mission_a1_review', 'rh_mission_admission'].includes(call.tool) && !['usage', 'retrieve'].includes(String(input.mode)))
    || (call.tool === 'rh_mission_organization' && !['usage', 'read', 'list', 'original_operation'].includes(String(input.operation)))
}

/** Retained descriptions also use mode. Scheduling and execution must agree
 * about the selector before allowing a request to pass the effect queue. */
function participantMessageRequest(args: JsonObject): JsonObject | null {
  if (args.mode === undefined) return args
  const { mode, ...fields } = args
  return fields.operation !== undefined && fields.operation !== mode ? null : { ...fields, operation: mode }
}

function isIndependentParticipantRead(call: DynamicToolCall, context: GoalEpochOperationContext,
  hasPending?: PendingManagedToolCheck): boolean {
  if (['rh_mission_research_read', 'rh_mission_page', 'rh_mission_research_read_page', 'rh_mission_inspect'].includes(call.tool)) return true
  if (call.tool === 'rh_mission_calculation') {
    const args = call.arguments
    return args !== null && typeof args === 'object' && !Array.isArray(args)
      && Object.keys(args).length === 1 && (args as JsonObject).action === 'usage'
  }
  if (call.tool === 'rh_mission_message') {
    const args = call.arguments
    if (!args || typeof args !== 'object' || Array.isArray(args)) return false
    const request = participantMessageRequest(args as JsonObject)
    if (!request) return false
    if (request.operation === 'usage') return Object.keys(request).length === 1
    // Listing can initialize the index and repair a missing quota handoff.
    // A delivery receipt must not overtake this family's sends or attention notes.
    return request.operation === 'read' && typeof request.message_id === 'string' && /^[0-9a-f]{64}$/.test(request.message_id)
      && Object.keys(request).every(key => ['operation', 'message_id', 'receipt_only'].includes(key))
      && (request.receipt_only === undefined || typeof request.receipt_only === 'boolean')
      && hasPending?.(pending => pending.tool === 'rh_mission_message' && !pending.independentRead) === false
  }
  if (call.tool !== 'rh_mission' && call.tool !== 'rh_mission_organization') return false
  let request: ReturnType<typeof modelMissionCall>
  try { request = modelMissionCall(call.arguments) } catch { return false }
  const keys = Object.keys(request.input)
  if (request.operation === 'usage') return keys.length === 0 || (keys.length === 1 && typeof request.input.for_operation === 'string')
  // Each owner checks the current authority and selection in its read scope.
  // A concurrent read may precede an unfinished save. A new call after its
  // acknowledgement sees a fresh cut, subject to any selected revision/cursor.
  if (call.tool === 'rh_mission') return (request.operation === 'orient' && keys.length === 0)
    || (request.operation === 'retrieve' && typeof request.input.mode === 'string' && request.input.mode.length > 0)
  if (request.operation === 'read' || request.operation === 'list' || request.operation === 'preview_opening') return true
  if (request.operation !== 'original_operation' || keys.length !== 1) return false
  const id = request.input.operation_id
  const execution = context.executionId
  if (!execution || !hasPending || typeof id !== 'string' || !/^[0-9a-f]{64}$/.test(id)) return false
  // A recovery of the *same* queued or running request keeps its place. A
  // commission or command collection can also create separately named receipts.
  // Leave those and explicit source-execution lookups on the ordered path.
  return hasPending(pending =>
    (!pending.independentRead && ['rh_mission_organization', 'rh_mission_calculation'].includes(pending.tool))
    || participantToolId(execution, context.rootThreadId, pending.threadId, pending.callId) === id) === false
}

const participantOrganizationWrites = new Set(['establish_investigation', 'revise_investigation',
  'assign_work', 'commission_a1_review', 'revise_assignment', 'set_work_state', 'prepare_successor', 'transfer_responsibility',
  'transfer_supervision', 'grant_maintenance', 'revoke_maintenance'])

/** Select public submissions that carry scientific work or organization decisions. */
function stoppedSubmission(call: DynamicToolCall, execution: ParticipantExecutionRecord,
  guides: MissionHostConfig['missionModelProjection']['operationGuides']): string | null {
  if (call.tool === 'rh_mission' || call.tool === 'rh_mission_organization') {
    let operation: string
    try { ({ operation } = modelMissionCall(call.arguments)) } catch { return null }
    if (call.tool === 'rh_mission') {
      return Object.hasOwn(guides, operation) && !['orient', 'retrieve', 'checkpoint'].includes(operation) ? operation : null
    }
    if (call.threadId !== execution.nativeThreadId || execution.role === 'closeout') return null
    return participantOrganizationWrites.has(operation) || (['open_intermediate_admission_case', commissionReviewOperation].includes(operation) && execution.role === 'role1')
      || (operation === 'submit_intermediate_review' && execution.role === 'admission_reviewer')
      ? operation : null
  }
  if (call.threadId !== execution.nativeThreadId || !call.arguments || typeof call.arguments !== 'object') return null
  const fields = call.arguments as JsonObject
  const mode = fields.mode
  if (call.tool === 'rh_mission_message' && execution.role !== 'closeout' && (fields.operation ?? mode) === 'send'
      && (mode === undefined || mode === 'send') && typeof fields.operation_id === 'string' && fields.operation_id.trim()) return 'send'
  if (call.tool === 'rh_mission_formal_grant' && typeof fields.participant_id === 'string' && fields.participant_id.trim()
      && Number.isSafeInteger(fields.assignment_revision) && Number(fields.assignment_revision) >= 1
      && (execution.role === 'role1' || (['candidate_a1_reviewer', 'admission_reviewer', 'admitter'].includes(execution.role)
        && fields.participant_id === execution.participantId))) return 'resolve_grant'
  if (call.tool === 'rh_mission_a1_review' && mode === 'submit' && execution.role === 'candidate_a1_reviewer') return 'submit'
  if (call.tool === 'rh_mission_admission' && mode === 'submit' && ['admission_reviewer', 'admitter'].includes(execution.role)) return 'submit'
  if (call.tool === 'rh_mission_admission_open' && execution.role === 'role1') return 'open'
  if (call.tool === 'rh_formal_attempt' && ['role1', 'executive'].includes(execution.role)) return 'prepare'
  return null
}

function participantCheckpointUnavailable(): JsonObject {
  return { status: 'error', error: { code: 'mission_operation_not_allowed',
    message: 'Legacy terminal Executive Epoch checkpoint is unavailable to independently managed participants.' },
    correction: { usage_call: { tool: 'rh_mission_organization', arguments: { operation: 'usage', input: {} } },
      meaning: 'Scientific contributions, responsibility transitions and operational stopping have separate owners. Use the current organization contract for responsibility changes; checkpoint is not a participant pause, completion or handoff operation.' } }
}

// Only the held, already-bound resume callback can issue this refusal. A
// failure to retain the native hold wraps it and remains a real failure.
class RestrictedParticipantResume extends Error {}

/**
 * The single physical Host owns independently lived participants. Core alone owns
 * current responsibility and admission. No Mission-wide epoch or terminal
 * scientific checkpoint is used to schedule these lifetimes.
 */
export class ParticipantMissionHost {
  private participantProjection: MissionHostConfig['missionModelProjection'] | null = null
  private closeoutProjection: MissionHostConfig['missionModelProjection'] | null = null
  private closeoutAssignmentId: string | null = null
  private role1MandateTransition: { original: string; current: string } | null = null
  private currentRole1Collaboration: Role1CollaborationPolicy = { mode: 'solo' }
  private currentStrategyRef: JsonObject | null = null
  private readonly lastRole1AutoSplitSignal = new Map<string, {
    cutFingerprint: string
    resumeBoundary: string
    proofProgressKey: string
    strategicLineTransitions: readonly string[]
  }>()
  private readonly state: ParticipantStateStore
  private readonly pages: ParticipantResultCustody
  readonly toolActivity = new ToolActivity()
  private readonly discoveryContinuations: DiscoveryContinuations
  private readonly operations: ParticipantOperationCustody
  private readonly directions: ParticipantDirectionCustody
  private readonly reviewCommissions = new ParticipantReviewCommission()
  private readonly a1Archive: ParticipantA1Archive
  private readonly nativeOutputs: ParticipantNativeOutputCustody
  private readonly helperToolSessions = new WeakMap<GoalEpochOperationContext, { root: string; helper: string }>()
  // Core retains the same call for validation and dispatch. Abandoned calls
  // require no timer cleanup and never leave a retained request in this map.
  private readonly preflightTimings = new WeakMap<DynamicToolCall, ParticipantTimings>()
  private readonly helperRetirement: ParticipantHelperRetirement
  private readonly pendingDirections = new Map<string, ParticipantDirectionRecord>()
  private readonly activeDirections = new Set<string>()
  private readonly preparingDirections = new Map<string, ParticipantDirectionRecord['request']>()
  private readonly directionsNotDispatchedHere = new Set<string>()
  private missionTerminal: JsonObject | null = null
  private readonly boundaries = new Map<string, ParticipantNativeExecution>()
  // The native binding includes the assignment text used to configure this physical
  // boundary. Held runtime-policy delivery carries later authorized revisions.
  private readonly boundAssignmentInstructions = new Map<string, string>()
  private readonly work = new Map<string, Promise<void>>()
  private readonly organization = new Map<string, RecordRead>()
  private readonly executiveCoverage = new ExecutiveCoverage(this.organization, id => this.state.executionForPoll(id),
    (participant, assignment) => this.toolOwners?.handbacks?.(participant, assignment))
  private readonly inertRecoveries = new Set<string>()
  private readonly starts = new Map<string, Promise<void>>()
  // Completion and retirement both physically close the same App Server.
  // Reserve one owner before awaiting a park, native read or stop operation.
  private readonly nativeReleases = new Map<string, Promise<void>>()
  private pauseTail:Promise<void>=Promise.resolve()
  private readonly parks=new Map<string,Promise<JsonObject>>()
  private quotaParkReceipts: Map<string, QuotaParkReceipt> | null = null
  private readonly operatorParkReceipts = new Map<string, QuotaParkReceipt>()
  // Current native binding, not a historical thread/custody ID. A pause may
  // park a bound startup before its first turn, but must not address an unbound
  // fresh recovery. Reserve this signal before the first startup await.
  private readonly materializations = new Map<string, Promise<void>>()
  // One failed recovery preparation is not a recurring native launch. This
  // Host retains its actual closure result until a repaired owner is restarted.
  private readonly recoveryPreflightFailures = new Map<string, {
    nativeThreadId: string | null; nativeCustodyId: string | null;
    boundaryClosed: boolean; originalCustodyParked: boolean;
  }>()
  private readonly nativeChanged = new Set<string>()
  private readonly researchReadDue = new Map<string, number>()
  private readonly commandFeedback = new CommandFeedback()
  private readonly researchHealth = new ParticipantResearchHealth()
  private readonly scientificReading: ParticipantScientificReading
  // Covers the interval before the interrupted reservation is durable. The
  // durable pending record takes over until its exact acknowledgement.
  private readonly interruptedStarts = new Map<string, TurnSubmission>()
  // Durable communications establish delivery. Only a fresh observation in
  // this Session can establish that a researcher remains blocked.
  private readonly researchBlocks = new Map<string, { operationId: string; custodyId: string; responsibilityId: string }>()
  private readonly liveIncompleteOutputContinued = new Map<string, Set<string>>()
  private readonly suspendRecheckBackoff = new Map<string, { dueAt: number; delayMs: number; key: string }>()
  private readonly recentReplies = new Map<string, RepeatedReply>()
  private readonly helperActivity = new WeakMap<ParticipantNativeExecution, HelperHandoffActivity>()

  private familyActivity(boundary: ParticipantNativeExecution, custodyId: string): HelperHandoffActivity {
    let activity = this.helperActivity.get(boundary)
    if (activity?.custodyId !== custodyId) {
      activity = new HelperHandoffActivity(custodyId)
      this.helperActivity.set(boundary, activity)
    }
    return activity
  }
  private readonly deferredRunningReports = new Set<string>()
  private readonly checkingHelperNotices = new Set<string>()
  /** Pending retirement survives an ordinary poll without a native notification.
   * Only an admission hold introduced here may be released here. */
  private readonly helperRetirementsPending = new Map<string, 'owned' | 'preexisting'>()
  private readonly nativeCloseProofs = new Map<string, { basis: Omit<ParticipantClosedNativeCustody, 'closedAt'>;
    helpers: Array<Omit<ParticipantClosedNativeCustody, 'closedAt'>>; completed: ParticipantClosedNativeCustody | null }>()
  private readonly calculationRegistrationHolds = new Map<string, Set<string>>()
  private readonly activeToolCalls = new Map<string, { executionId: string; nativeThreadId: string; turnId: string; callId: string; signal: AbortSignal }>()
  private wakeResolve: (() => void) | null = null
  private stopping = false
  private closing = false
  private initialized = false
  private failure: unknown = null
  private proofAttentionFailure: JsonObject | null = null
  private readonly executionFailures = new WeakMap<Error, JsonObject>()
  private toolOwners: ParticipantToolOwners | null = null
  private control: ParticipantOperationalControl | null = null

  constructor(
    readonly config: MissionHostConfig,
    readonly bridge: ParticipantMissionOwnerBridge,
    private readonly boundaryFactory: ParticipantBoundaryFactory,
    private readonly observer: MissionExecutionObserver | null = null,
    stateStore?: ParticipantStateStore,
    private readonly notifications: ParticipantNotifications | null = null,
  ) {
    this.state = stateStore ?? new ParticipantStateStore(path.join(config.runtimeDir, 'participants.json'), config.missionId)
    this.scientificReading = new ParticipantScientificReading({
      runtime: config.runtimeDir, mission: config.missionId, workspace: config.missionWorkspaceRoot,
    })
    this.pages = new ParticipantResultCustody(path.join(config.runtimeDir, 'participant-results'))
    this.discoveryContinuations = new DiscoveryContinuations(undefined,
      new ParticipantResultCustody(path.join(config.runtimeDir, 'participant-discovery')))
    this.operations = new ParticipantOperationCustody(path.join(config.runtimeDir, 'participant-operations'), this.pages)
    const archiveHistory = () => {
      const owner = this.requireTools().a1ArchiveHistory
      if (!owner) throw new Error('private_a1_native_history_unavailable')
      return owner
    }
    this.a1Archive = new ParticipantA1Archive(path.join(config.runtimeDir, 'private-a1-history'), config.missionId, {
      scientific: async id => {
        const response = await this.bridge.readOrganization({ mode: 'a1_visible_source', id })
        if (response.mission_id !== config.missionId || response.operation_id !== id || !Array.isArray(response.sources)) throw new Error('a1_scientific_receipt_mismatch')
        return response.sources as A1ScientificSource[]
      },
      original: (binding, id) => this.operations.read(id, binding),
      items: (actor, options) => archiveHistory().items(actor, options),
      turnStatus: actor => archiveHistory().turnStatus(actor),
    })
    this.nativeOutputs = new ParticipantNativeOutputCustody(this.state, this.operations, id => this.boundaries.get(id))
    this.helperRetirement = new ParticipantHelperRetirement(this.state, this.operations, this.nativeOutputs,
      id => this.boundaries.get(id), family => this.deliverHeldHelperNotices(family))
    this.directions = new ParticipantDirectionCustody(path.join(config.runtimeDir, 'participant-directions'), config.missionId)
  }

  installOwners(owners: ParticipantToolOwners, control: ParticipantOperationalControl): void {
    if (this.initialized || this.toolOwners !== null) throw new Error('Participant owners are already installed')
    this.toolOwners = owners
    this.control = control
  }

  wake(): void { this.wakeResolve?.(); this.wakeResolve = null }

  /** Only the same uninterrupted, exclusively quota-held Host may share these observations. */
  setQuotaParkingActive(active: boolean): void {
    if (!active) this.quotaParkReceipts = null
    else this.quotaParkReceipts ??= new Map()
  }

  private waitForNextPoll(): Promise<void> {
    return new Promise(resolve => {
      const timer = setTimeout(() => { this.wakeResolve = null; resolve() }, this.config.pollIntervalMs)
      this.wakeResolve = () => { clearTimeout(timer); resolve() }
    })
  }

  // A resumed native thread retains the dynamic tool schema it was created with.
  // Its organization envelope can carry missing arguments to the same formal owner.
  private retainedAdmissionGuide(execution: ParticipantExecutionRecord): JsonObject | null {
    const { reviewPublishesIntermediate } = scientificProject(this.config.projectId)
    if (execution.role === 'role1') {
      const opener = execution.request.dynamicTools.find(tool => tool.name === 'rh_mission_admission_open')
      const current = this.config.participantAdmissionCaseInputSchema
      if (!opener || isDeepStrictEqual(opener.inputSchema, current)) return null
      if (!reviewPublishesIntermediate && !isDeepStrictEqual(opener.inputSchema, this.config.admissionCaseInputSchema)) return null
      const branches = current.oneOf as JsonObject[]
      const candidate = { ...branches[0], required: ['candidate_ref', 'intermediate'] }
      return { tool: 'rh_mission_organization', operation: 'open_intermediate_admission_case',
        input_schema: reviewPublishesIntermediate ? { oneOf: [candidate, branches[1]] } : candidate,
        meaning: 'Open intermediate review of an exact lemma or mathematical_statement Candidate with its predecessor claim, dependencies and reason. If a construction yields a proposition worth reviewing, first preserve it as a linked Candidate with its proof, scope, sources and qualifications.'
          + (reviewPublishesIntermediate ? ' To request a second independent judgment before publication, supply second_judgment_reason at opening, or send the exact open case_ref and second_judgment_reason. If already requested, check research_decisions with focus.view="reviews" and use formal_target for any independent admitter assignment.' : '') }
    }
    if (reviewPublishesIntermediate && execution.role === 'admission_reviewer') {
      const tool = execution.request.dynamicTools.find(tool => tool.name === 'rh_mission_admission')
      if (!tool) return null
      const reviewBranch = (schema: unknown) => {
        const alternatives = (schema as { oneOf?: JsonObject[] } | null)?.oneOf
        return alternatives?.find(branch => branch.properties && Object.hasOwn(branch.properties, 'review_finding'))
      }
      const retained = reviewBranch(tool.inputSchema)
      if (!retained || Object.hasOwn(retained.properties as JsonObject, 'second_judgment_reason')) return null
      const current = reviewBranch(this.config.admissionRequestSchema)!
      return { tool: 'rh_mission_organization', operation: 'submit_intermediate_review',
        input_schema: { ...current, required: [...(current.required as string[]), 'second_judgment_reason'] },
        meaning: 'Submit your intermediate Review with a specific mathematical issue for a separate admitter. This uses your existing formal grant and holds publication for that judgment.' }
    }
    return null
  }

  private extractFormalScopeFields(doc: unknown): {
    targetIdentity: string | null
    targetHandle: string | null
    contextHandle: string | null
  } {
    let targetIdentity: string | null = null
    let targetHandle: string | null = null
    let contextHandle: string | null = null
    if (!doc || typeof doc !== 'object' || Array.isArray(doc)) {
      return { targetIdentity, targetHandle, contextHandle }
    }
    const rawScope = (doc as JsonObject).formal_scope
    if (!rawScope || typeof rawScope !== 'object' || Array.isArray(rawScope)) {
      return { targetIdentity, targetHandle, contextHandle }
    }
    const scope = rawScope as JsonObject
    if (scope.target && typeof scope.target === 'object' && !Array.isArray(scope.target)) {
      const target = scope.target as JsonObject
      if (typeof target.identity === 'string' && target.identity.trim().length > 0) {
        targetIdentity = target.identity
        if (typeof target.kind === 'string' && Number.isSafeInteger(target.revision)) {
          targetHandle = `${target.kind}:${target.identity}@${String(target.revision)}`
        }
      }
    }
    if (scope.context && typeof scope.context === 'object' && !Array.isArray(scope.context)) {
      const ctx = scope.context as JsonObject
      if (typeof ctx.id === 'string' && ctx.id.trim().length > 0 && Number.isSafeInteger(ctx.revision)) {
        contextHandle = `${ctx.id}@${String(ctx.revision)}`
      }
    }
    return { targetIdentity, targetHandle, contextHandle }
  }

  private resolveFormalReviewMetadataSync(execution: ParticipantExecutionRecord): FormalReviewPeerMetadata | null {
    if (!PEER_FORMAL_REVIEW_ROLES.has(execution.role)) return null
    let targetIdentity: string | null = null
    let targetHandle: string | null = null
    let contextHandle: string | null = null

    if (execution.assignmentId !== null) {
      const orgDoc = this.organization.get(`assignment:${execution.assignmentId}`)?.document
      const extracted = this.extractFormalScopeFields(orgDoc)
      targetIdentity ??= extracted.targetIdentity
      targetHandle ??= extracted.targetHandle
      contextHandle ??= extracted.contextHandle
    }

    if (execution.formalGrant && typeof execution.formalGrant === 'object' && !Array.isArray(execution.formalGrant)) {
      const grant = execution.formalGrant
      const caseRef = grant.case_ref
      if (caseRef && typeof caseRef === 'object' && !Array.isArray(caseRef)) {
        const evidenceId = (caseRef as JsonObject).evidence_id
        const rev = (caseRef as JsonObject).revision
        if (typeof evidenceId === 'string' && evidenceId.trim().length > 0) {
          targetIdentity ??= evidenceId
          if (Number.isSafeInteger(rev)) targetHandle ??= `evidence:${evidenceId}@${String(rev)}`
        }
      }
      const candRef = grant.candidate_ref
      if (candRef && typeof candRef === 'object' && !Array.isArray(candRef)) {
        const candidateId = (candRef as JsonObject).candidate_id
        const rev = (candRef as JsonObject).revision
        if (typeof candidateId === 'string' && candidateId.trim().length > 0) {
          targetIdentity ??= candidateId
          if (Number.isSafeInteger(rev)) targetHandle ??= `candidate:${candidateId}@${String(rev)}`
        }
      }
    }

    if ((targetIdentity === null || targetHandle === null || contextHandle === null) && typeof execution.request.initialContextText === 'string') {
      try {
        const opening = JSON.parse(execution.request.initialContextText) as unknown
        if (opening && typeof opening === 'object' && !Array.isArray(opening)) {
          const openingObj = opening as JsonObject
          const extracted = this.extractFormalScopeFields(openingObj.assignment)
          targetIdentity ??= extracted.targetIdentity
          targetHandle ??= extracted.targetHandle
          contextHandle ??= extracted.contextHandle
          if (typeof openingObj.target_retrieval_handle === 'string' && openingObj.target_retrieval_handle.trim().length > 0) {
            const handle = openingObj.target_retrieval_handle.trim()
            targetHandle ??= handle
            if (targetIdentity === null) {
              const withoutRev = handle.replace(/@\d+$/, '')
              if (withoutRev.startsWith('evidence:evidence:')) {
                targetIdentity = withoutRev.slice('evidence:'.length)
              } else if (withoutRev.startsWith('candidate:')) {
                targetIdentity = withoutRev.slice('candidate:'.length)
              } else {
                targetIdentity = withoutRev
              }
            }
          }
        }
      } catch {
        // Non-JSON synthetic opening text simply falls through.
      }
    }

    return {
      role: execution.role as FormalReviewPeerRole,
      executionId: execution.executionId,
      assignmentId: execution.assignmentId,
      targetHandle,
      targetIdentity,
      contextHandle,
    }
  }

  private async resolveFormalReviewMetadata(
    execution: ParticipantExecutionRecord,
    binding: ParticipantBinding,
    signal: AbortSignal,
  ): Promise<FormalReviewPeerMetadata | null> {
    const meta = this.resolveFormalReviewMetadataSync(execution)
    if (!meta) return null
    if (meta.targetIdentity !== null || execution.assignmentId === null) return meta
    try {
      const response = await this.bridge.readOrganization({ mode: 'read', kind: 'assignment', id: execution.assignmentId }, binding, signal)
      const records = Array.isArray(response.records) ? response.records : []
      const row = records.find((item) => item && typeof item === 'object' && (item as JsonObject).record_id === execution.assignmentId) as JsonObject | undefined
      const extracted = this.extractFormalScopeFields(row?.document)
      return {
        ...meta,
        targetIdentity: meta.targetIdentity ?? extracted.targetIdentity,
        targetHandle: meta.targetHandle ?? extracted.targetHandle,
        contextHandle: meta.contextHandle ?? extracted.contextHandle,
      }
    } catch {
      return meta
    }
  }

  private isFormalReviewExecutionPeerGated(execution: ParticipantExecutionRecord): boolean {
    const meta = this.resolveFormalReviewMetadataSync(execution)
    return meta !== null && isFormalReviewPeerGated(meta.role, meta.targetIdentity, this.currentRole1Collaboration)
  }

  /** This is a property of the role, independent of profiles and persisted requests. */
  protected managesResearch(role: ParticipantRole): boolean {
    return continuingRole(role)
  }

  private modelPolicyFor(role: ParticipantRole, formalTargetIdentity?: string | null): ParticipantModelPolicy {
    if (this.currentRole1Collaboration.mode === 'paired') {
      if (role === 'role1') {
        return { ...this.config, role, role1Collaboration: this.currentRole1Collaboration }
      }
      if (isFormalReviewPeerGated(role, formalTargetIdentity, this.currentRole1Collaboration)) {
        return {
          ...this.config,
          role,
          role1Collaboration: this.currentRole1Collaboration,
          formalReviewPeerGated: true,
        }
      }
    }
    return { ...this.config, role, role1Collaboration: this.currentRole1Collaboration }
  }

  private async organizationUsage(input: JsonObject, binding: ParticipantBinding, signal: AbortSignal, guide: JsonObject | null,
    mayCommission: boolean, peerDiscussGuide: JsonObject | null = null, continuation?: JsonObject): Promise<JsonObject> {
    const target = input.for_operation
    const full = Object.keys(input).length === 0
    const targeted = Object.keys(input).length === 1 && typeof target === 'string'
    const original = target === 'original_operation'
    const selected = guide !== null && target === guide.operation
    const commission = mayCommission && target === commissionReviewOperation
    const peerDiscuss = peerDiscussGuide !== null && target === PEER_DISCUSS_ORGANIZATION_OPERATION
    if (targeted && !original && !selected && !commission && !peerDiscuss && !(continuation && target === 'continuation')) {
      return this.bridge.readOrganization({ mode: 'usage', for_operation: target }, binding, signal)
    }
    // The Host-only entries and syntax corrections require the same current
    // participant authority as Core's catalog. Do not describe a stale binding.
    const index = await this.bridge.readOrganization({ mode: 'usage' }, binding, signal)
    if (index.error) return index
    if (!full && !targeted) return { status: 'error', error: { code: 'mission_usage_request_invalid',
      message: 'Use an empty input or select one organization operation by name with for_operation.' },
      correction: { operation: 'usage', input: {} } }

    const originalGuide = { tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: '<exact original operation_id>' } },
      meaning: 'Recover the original scientific, organization or Host tool outcome without reissuing it. This is not the calculation readOperation action, which addresses an exact native command operation.' }
    if (original) return originalGuide
    if (commission) return commissionReviewGuide
    if (peerDiscuss) return peerDiscussGuide!
    const guides: JsonObject = { ...index, original_operation_read: originalGuide }
    if (continuation && target === 'continuation') return continuation
    if (continuation) guides.continuation = continuation
    if (mayCommission) guides[commissionReviewOperation] = commissionReviewGuide
    if (peerDiscussGuide !== null) guides[PEER_DISCUSS_ORGANIZATION_OPERATION] = peerDiscussGuide
    if (guide) {
      if (selected) return guide
      guides[guide.operation === 'open_intermediate_admission_case' ? 'intermediate_admission_case' : 'intermediate_review_submission'] = guide
    }
    return guides
  }

  private async decideContinuation(e: ParticipantExecutionRecord, call: DynamicToolCall, input: JsonObject, originalId: string,
    signal: AbortSignal): Promise<JsonObject> {
    const refuse = (message: string): JsonObject => ({ status: 'error', error: { code: 'continuation_request_invalid', message } })
    if (!continuesResearch(e) || call.threadId !== e.nativeThreadId || !call.turnId) return refuse('Only a continuing root can decide its own turn.')
    const action = controlAction(e.role, input)
    if (!action) return { ...refuse(e.role === 'researcher'
      ? 'Only Role1 can end your service or replace you. Your supervisor or Role1 can suspend it. Ask for any needed decision and continue useful work. Only status and continue are available, without a reason.'
      : 'Leadership remains on continuous mathematical duty. Only status and continue are available. A blocked approach can be set aside while you pursue other work and deploy available people.'),
      usage: researchControlGuide(e.role) }
    if (action === 'status') return { status: 'ok', state: e.turnProgress?.state, decision: e.turnProgress?.decision?.action ?? null,
      ...this.localSupervision(e) }
    const boundary = this.boundaries.get(e.executionId)
    const live = await boundary?.readManagedParticipantState(call.threadId)
    if (!boundary || !live || !currentResearchBinding(e, live) || live.activeTurnId !== call.turnId
        || live.control?.held !== false || live.lifecycle !== 'active') {
      return refuse('This turn is no longer the current active root.')
    }
    const scope = turnScope(this.currentAssignmentInstructions(e))
    // Continue is already the default. Acknowledging it must not consume a
    // pending revision, manufacture a new turn or clear a protection.
    const current = this.lookupExecution(e.executionId)
    if (!current || !continuesResearch(current) || signal.aborted || !this.authorNoticeAllowed(current)
        || this.boundaries.get(e.executionId) !== boundary || current.nativeThreadId !== call.threadId
        || current.nativeCustodyId !== e.nativeCustodyId || turnScope(this.currentAssignmentInstructions(current)) !== scope
        || current.phase === 'completed' || this.requireControl().blocked()) {
      return refuse('Turn, assignment or admission changed. Check current authority.')
    }
    return { status: 'ok', operation_id: originalId, decision: null,
      effect: 'Ordinary replies continue automatically while on duty. No new turn was requested and no message sent.' }
  }

  /** Correspondence admission, unlike a polling opportunity or injected
   * developer policy, can invalidate a choice even within the same turn. */
  async confirmParticipantInput(executionId: string, nativeTurnId: string | null): Promise<void> {
    const before = this.lookupExecution(executionId)
    if (!before || !continuesResearch(before) || before.phase === 'completed') return
    const decision = before.turnProgress?.decision
    if (decision) {
      await this.state.updateExecution(executionId, current => {
        const p = current.turnProgress
        if (!p || current.phase === 'completed' || p.decision?.operationId !== decision.operationId) return
        // A late receipt for another turn cannot cancel this decision. The
        // fresh read below supersedes it if a new turn actually started.
        if (nativeTurnId !== null && nativeTurnId !== decision.turnId) return
        delete p.decision
        if (p.state === 'draining') p.state = 'starting'
        current.updatedAt = new Date().toISOString()
      })
    }
    this.nativeChanged.add(executionId)
    this.wake()
  }

  private missionProjection(role?: ParticipantRole): MissionHostConfig['missionModelProjection'] {
    if (role === 'closeout') return this.closeoutProjection ??= participantMissionProjection(this.config.closeoutMissionModelProjection)
    return this.participantProjection ??= participantMissionProjection(this.config.missionModelProjection)
  }

  lookupExecution(executionId: string): ParticipantExecutionRecord | null {
    return this.state.readExecution(executionId)
  }

  async lostCalculationProof(record: CalculationRecord) {
    const execution = this.lookupExecution(record.registeredBy.executionId)
    return execution ? readLostCalculationProof(execution, record, this.operations, this.pages, this.config.repoRoot) : null
  }

  async historicalCalculationMaterial(record: CalculationRecord) {
    const execution = this.lookupExecution(record.registeredBy.executionId)
    return execution ? readVerifiedMaterialRetirement(execution, record, this.operations, this.pages, this.config.repoRoot) : null
  }

  executions(): ParticipantExecutionRecord[] { return Object.values(this.state.snapshot().executions) }
  boundaryForExecution(executionId: string): ParticipantNativeExecution | null { return this.boundaries.get(executionId) ?? null }

  attachedAccountBoundary(): ParticipantNativeExecution | null {
    if (!this.initialized || this.stopping || this.closing || this.boundaries.size === 0) return null
    for (const [id, boundary] of this.boundaries) {
      const execution = this.lookupExecution(id)
      if (!this.starts.has(id) && execution?.nativeThreadId
          && (['materialized', 'running', 'suspended'].includes(execution.phase) || this.heldForQuota(execution))) return boundary
    }
    return null
  }

  collectNativeCodeMode(executionId: string): Promise<JsonObject> { return this.nativeOutputs.collect(executionId) }

  nativeCodeModeCollections(executionId: string, after: string | null = null, pageSize = 64): JsonObject {
    const execution = this.lookupExecution(executionId)
    if (!execution || !Number.isInteger(pageSize) || pageSize < 1 || pageSize > 200) throw new Error('Invalid native output collection selection')
    const all = Object.fromEntries([execution, ...Object.values(execution.nativeHelpers ?? {})].flatMap(member =>
      Object.entries(member.nativeCodeModeCollections).map(([key, collection]) => [key, { ...collection, native_thread_id: member.nativeThreadId }])))
    const keys = Object.keys(all).sort().filter(key => after === null || key > after)
    const selected = keys.slice(0, pageSize)
    return { execution_id: executionId, collections: selected.map(key => ({ collection_key: key, ...all[key] })),
      next_after: keys.length > selected.length ? selected.at(-1) : null, coverage: 'current retained collection heads',
      original_receipt_identity: 'sha256(execution_id + NUL + host-code-mode:collection_key:ordinal)',
      read_original: { tool: 'rh_mission_organization', operation: 'original_operation', source_execution_id: executionId } }
  }

  async readNativeCodeModeReceipt(executionId: string, collectionKey: string, ordinal: number, caller: ParticipantBinding): Promise<JsonObject> {
    const execution = this.lookupExecution(executionId)
    const collection = execution && [execution, ...Object.values(execution.nativeHelpers ?? {})]
      .map(member => member.nativeCodeModeCollections[collectionKey]).find(Boolean)
    if (!collection || !Number.isSafeInteger(ordinal) || ordinal < 0 || ordinal > collection.ordinal) throw new Error('Unknown original native output selection')
    const id = operationId(executionId, `host-code-mode:${collectionKey}:${ordinal}`)
    const original = await this.readCalculationDemonstration(executionId, id, caller)
    return { operation_id: id, source_execution_id: executionId, collection_key: collectionKey, ordinal,
      original, custody_reference: { reference: `participant-operation:${executionId}#${id}`, identity: `sha256:${original.requestDigest}` } }
  }

  async readCalculationDemonstration(executionId: string, originalId: string, caller: ParticipantBinding): Promise<ParticipantOperationState> {
    const original = this.lookupExecution(executionId)
    if (!original?.nativeThreadId) throw new Error('Calculation demonstration has no retained original execution')
    await this.bridge.readOrganization({ mode: 'inspect', kind: 'participant', id: original.participantId }, caller)
    const sources = [this.binding(original), ...Object.values(original.nativeHelpers ?? {}).map(helper => ({
      participantId: original.participantId, executionId, nativeThreadId: helper.nativeThreadId }))]
    for (const source of sources) {
      try { return await this.operations.readAuthorized(originalId, source, caller) }
      catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    }
    const absent = new Error('Original participant operation is not retained in this execution') as NodeJS.ErrnoException
    absent.code = 'ENOENT'
    throw absent
  }

  async withCalculationRegistration(caller: ParticipantBinding, originalId: string, register: () => Promise<JsonObject>,
    timings?: ParticipantTimings): Promise<JsonObject> {
    const execution = this.lookupExecution(caller.executionId)
    const call = this.activeToolCalls.get(originalId)
    if (!execution?.nativeThreadId || execution.participantId !== caller.participantId
        || (execution.nativeThreadId !== caller.nativeThreadId && !execution.nativeHelpers?.[caller.nativeThreadId])
        || !call || call.executionId !== caller.executionId || call.nativeThreadId !== caller.nativeThreadId) throw new Error('Calculation registration has no actual current native call')
    const boundary = this.boundaries.get(execution.executionId)
    if (!boundary) throw new Error('Calculation registration native owner is unavailable')
    const holds = this.calculationRegistrationHolds.get(execution.executionId) ?? new Set<string>()
    let acquired = false
    let previouslyHeld = true
    try {
      const ready = await this.requireControl().admit(() => timeParticipantStage(timings, 'calculation_hold', async () => {
        holds.add(originalId)
        this.calculationRegistrationHolds.set(execution.executionId, holds)
        const before = await boundary.readManagedParticipantState(execution.nativeThreadId!)
        if (before.freshness !== 'fresh' || before.control === null) throw new Error('Calculation admission state is unavailable')
        previouslyHeld = before.control.held
        const held = await boundary.holdManagedParticipant(execution.nativeThreadId!)
        acquired = true
        const member = caller.nativeThreadId === execution.nativeThreadId ? held
          : (await boundary.readManagedParticipantState(caller.nativeThreadId)).control
        return member !== null && managedRegistrationAdmissionReady(member, call)
          && (held.familyAdmittedTools ?? member.admittedTools) === member.admittedTools
          && (held.familyActiveInference ?? member.activeInference) === member.activeInference
          && (held.familyActiveOwnerOperations ?? member.activeOwnerOperations) === member.activeOwnerOperations
      }), 'ordered', timings?.calculationWriter('calculation_hold_queue'))
      if (!ready) return { state: 'pending', operation_id: originalId,
        reason: 'another_admitted_native_action_prevents_registration', registration_effect: 'none' }
      // Source and retained-history examination keeps only this execution held.
      // The calculation owner rechecks admission at its short final publication.
      return await register()
    } finally {
      holds.delete(originalId)
      if (holds.size === 0) this.calculationRegistrationHolds.delete(execution.executionId)
      if (acquired && !previouslyHeld) {
        await this.refreshExecutionAuthority(execution)
        const native = await boundary.readManagedParticipantState(execution.nativeThreadId!)
        if (native.freshness === 'fresh' && native.lifecycle === 'active'
            && !this.requireControl().blocked() && !this.stopping && ['continue', 'prepare'].includes(this.disposition(execution))
            && this.helperRetirementsPending.get(execution.executionId) !== 'owned'
            && !this.directionBlocks(execution) && !this.calculationRegistrationHolds.has(execution.executionId)) {
          await boundary.releaseManagedParticipant(execution.nativeThreadId!)
        }
      }
    }
  }

  calculationRegistrationCurrent(caller: ParticipantBinding): boolean {
    const execution = this.lookupExecution(caller.executionId)
    return execution !== null && execution.participantId === caller.participantId
      && (execution.nativeThreadId === caller.nativeThreadId || execution.nativeHelpers?.[caller.nativeThreadId] !== undefined)
      && this.calculationRegistrationHolds.has(caller.executionId)
      && !this.stopping && !this.closing && !this.requireControl().blocked()
      && !this.directionBlocks(execution) && ['continue', 'prepare'].includes(this.disposition(execution))
  }

  calculationLaunchCallHeld(caller: ParticipantBinding, operationId: string): boolean {
    const call = this.activeToolCalls.get(operationId)
    return call?.nativeThreadId === caller.nativeThreadId && call.executionId === caller.executionId
      && this.calculationRegistrationHolds.get(caller.executionId)?.has(operationId) === true
      && this.calculationRegistrationCurrent(caller)
  }

  /** Only a real live tool invocation supplies this proof. It cannot come
   * from request arguments, a retired caller or a different helper. */
  ownedCommandRequester(caller: ParticipantBinding, operationId: string, threadId: string, custodyId: string) {
    const call = this.activeToolCalls.get(operationId)
    const execution = this.lookupExecution(caller.executionId)
    if (!call || call.signal.aborted || call.executionId !== caller.executionId || call.nativeThreadId !== caller.nativeThreadId
        || !execution?.nativeThreadId || !execution.nativeCustodyId || execution.phase !== 'running'
        || execution.closedNativeCustodies[execution.nativeCustodyId] || !this.calculationDeliveryMayProceed(caller)
        || this.helperRetirementsPending.has(execution.executionId) || this.calculationRegistrationHolds.has(execution.executionId)
        || (caller.nativeThreadId !== execution.nativeThreadId && caller.nativeThreadId !== threadId)) return null
    const member = (id: string) => id === execution.nativeThreadId ? execution : execution.nativeHelpers?.[id]
    const source = member(caller.nativeThreadId)
    const target = member(threadId)
    if (!source?.nativeCustodyId || source.nativeThreadId !== caller.nativeThreadId || source.closedNativeCustodies[source.nativeCustodyId]
        || !target || target.nativeThreadId !== threadId || target.nativeCustodyId !== custodyId || target.closedNativeCustodies[custodyId]) return null
    return { threadId: call.nativeThreadId, custodyId: source.nativeCustodyId, turnId: call.turnId, callId: call.callId }
  }

  /** A delivery is ordinary bounded I/O inside its already admitted tool call.
   * It must observe restriction intent without waiting for that call to drain. */
  calculationDeliveryMayProceed(caller: ParticipantBinding): boolean {
    const execution = this.lookupExecution(caller.executionId)
    return execution !== null && execution.participantId === caller.participantId
      && (execution.nativeThreadId === caller.nativeThreadId || execution.nativeHelpers?.[caller.nativeThreadId] !== undefined)
      && !this.stopping && !this.closing && !this.requireControl().blocked()
      && !this.directionBlocks(execution) && ['continue', 'prepare'].includes(this.disposition(execution))
  }

  async retainFirstFormalGrant(grant: JsonObject): Promise<JsonObject> {
    const target = object(grant.participant_binding, 'formal grant target')
    const executionId = text(target.execution_id, 'formal grant execution')
    const bound = (execution?: ParticipantExecutionRecord | null) => {
      if (!execution || execution.participantId !== target.participant_id || execution.nativeThreadId !== target.native_thread_id) {
        throw new Error('participant_runtime_formal_binding_not_retained')
      }
      return execution
    }
    const retained = bound(this.lookupExecution(executionId)).formalGrant
    if (retained !== null) return retained
    return this.state.updateExecution(executionId, current => {
      const execution = bound(current)
      if (execution.formalGrant === null) {
        execution.formalGrant = grant
        execution.updatedAt = new Date().toISOString()
        return grant
      }
      return execution.formalGrant
    })
  }

  async freshOrganization(request: Parameters<ParticipantMissionOwnerBridge['readOrganization']>[0], binding?: ParticipantBinding): Promise<JsonObject> {
    const output = await this.bridge.readOrganization(request, binding)
    if (Array.isArray(output.records)) this.applyChanges({ changes: output.records })
    return output
  }

  async initialize(onBeforeAdmission?: () => Promise<void>): Promise<void> {
    if (this.initialized) return
    if (this.toolOwners === null || this.control === null) throw new Error('Participant owners must be installed before execution')
    await this.state.load()
    // A cold publication can be interrupted between competent owners. It does
    // not authorize native recovery until its actual new reconciliation result
    // is complete; the old pause and original operation replies stay intact.
    for (const execution of this.executions()) await validateParticipantRecoveryReferences(execution, this.operations, this.pages, this.config.repoRoot)
    // Retained organization also needs current Core/Host policy agreement before
    // acquiring the semantic writer or opening any participant's native state.
    const snapshot = requireMissionHostSnapshot(await this.bridge.hostSnapshot(), this.config)
    this.updateRole1CollaborationFromSnapshot(snapshot)
    const mission = await this.bridge.readOrganization({ mode: 'mission_execution' })
    if (mission.mission_id !== this.config.missionId) throw new Error('Runtime admission read belongs to another Mission')
    const closeout = mission.admitted_result !== null && mission.admitted_result !== undefined
    let admittedDigest: string | null = null
    if (closeout) {
      admittedDigest = text(mission.admitted_result_digest, 'admitted result digest')
      if (!/^[0-9a-f]{64}$/.test(admittedDigest)) throw new Error('Invalid admitted result digest')
      this.closeoutAssignmentId = `${this.config.missionId}.closeout.${admittedDigest}`
      // Rebind's stopped-source owner already established whole-Host closure.
      // A later explicit start retains those roots without resuming their work.
    }
    // Invalidate any prior achieved quiescence receipt only immediately before
    // runtime admission mutates Core or activates any native participant, so
    // read-only pre-admission validation failures preserve valid stop proofs.
    await onBeforeAdmission?.()
    // Restore the semantic writer through its lifecycle owner, including on a
    // restart with existing organization. This does not resume research or
    // release maintenance, usage or participant admission fences.
    const admission = await this.bridge.admitParticipantRuntime(undefined,
      admittedDigest === null ? undefined : { closeout: true, admitted_result_digest: admittedDigest })
    if (admission.status !== 'admitted' || admission.mission_id !== this.config.missionId) {
      throw new Error('Participant runtime admission did not acknowledge the selected Mission')
    }
    if (closeout && (!['closeout', 'terminal_custody'].includes(String(admission.runtime_kind)) || admission.admitted_result_digest !== admittedDigest)) {
      throw new Error('Runtime admission did not bind the selected end-stage result')
    }
    if (admission.runtime_kind === 'terminal_custody') {
      // Final Strategy is already effective. Only original native custody may
      // be recovered inertly and drained; no participant or new turn is issued.
      this.missionTerminal = await this.bridge.readOrganization({ mode: 'mission_execution' })
      if (this.missionTerminal.closeout_terminal !== true || this.missionTerminal.admitted_result_digest !== admittedDigest) {
        throw new Error('Terminal custody admission differs from the current final Strategy')
      }
      this.stopping = true
    }
    // Retire superseded voluntary choices before any native activation.
    // The stopped read and control proofs above see the unmodified originals.
    await this.state.retireHistoricalWaits()
    await this.reloadOrganization()
    if (!closeout && admission.role1_mandate_transition !== undefined) {
      const transition = object(admission.role1_mandate_transition, 'Role1 mandate transition')
      const id = role1ResponsibilityId(this.config.missionId)
      if (transition.responsibility_id !== id) throw new Error('Role1 mandate transition identifies another responsibility')
      const original = text(transition.original, 'original Role1 mandate')
      const current = text(transition.current, 'current Role1 mandate')
      if (transition.expected !== null) {
        const input = object(transition.expected, 'Role1 mandate revision')
        const prior = this.row('responsibility', id)
        if (prior.document.mandate !== original || prior.revision !== input.expected_revision || prior.payload_digest !== input.expected_payload_digest) {
          throw new Error('Role1 mandate transition differs from the current predecessor')
        }
        this.applyChanges(await this.bridge.executeOrganizationOperation({
          operation_id: operationId(id, `reconcile-role1-mandate:${prior.payload_digest}`),
          operation: 'reconcile_role1_mandate', input,
        }, undefined, true))
      }
      if (this.row('responsibility', id).document.mandate !== current) throw new Error('Role1 mandate successor is not current')
      this.role1MandateTransition = { original, current }
    }
    for (const record of await this.directions.pending()) this.pendingDirections.set(record.operation_id, record)
    if (closeout && this.missionTerminal === null) {
      if (this.pendingDirections.size !== 0) throw new Error('End-stage startup cannot revive unresolved ordinary direction')
      if (!this.organization.has(`assignment:${this.closeoutAssignmentId}`)) {
        const identity = operationId(this.config.missionId, `closeout:${admittedDigest}`)
        const value = await this.bridge.executeOrganizationOperation({
          operation_id: identity, operation: 'establish_closeout', input: {
            participant_id: `participant-${identity}`, launch_id: `launch-${identity}`, admitted_result_digest: admittedDigest,
          },
        }, undefined, true)
        this.applyChanges(value)
      }
    } else if (!closeout && !this.organization.has(`responsibility:${role1ResponsibilityId(this.config.missionId)}`)) {
      if (this.executions().length > 0) throw new Error('Retained executions have lost their shared Mission organization')
      await this.retainLegacyCustody()
      this.notifications?.observeScientificState(snapshot.current_state as unknown as JsonObject)
      const bootstrap = this.state.readBootstrapOperationId()
      const value = await this.bridge.executeOrganizationOperation({
        operation_id: bootstrap, operation: 'bootstrap', input: {
          participant_id: `participant-${bootstrap}`, launch_id: `launch-${bootstrap}`,
          maintenance_scopes: [],
        },
      }, undefined, true)
      this.applyChanges(value)
    }
    this.initialized = true
  }

  private async retainLegacyCustody(): Promise<void> {
    let legacy: JsonObject
    try {
      const stat = await fs.promises.lstat(this.config.statePath)
      if (!stat.isFile() || stat.isSymbolicLink()) throw new Error('Legacy Host custody is not a regular owner file')
      legacy = object(JSON.parse(await fs.promises.readFile(this.config.statePath, 'utf8')), 'legacy Host custody')
    } catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return; throw error }
    if (legacy.missionId !== this.config.missionId) throw new Error('Legacy Host custody belongs to another Mission')
    const active = legacy.activeGoal === null ? null : object(legacy.activeGoal, 'legacy active Goal')
    if (active && !['suspended', 'checkpointed'].includes(String(active.phase))) {
      throw new Error('Legacy singleton execution requires its actual stopped-state reconciliation before organization activation')
    }
    const notices = Array.isArray(legacy.captureRecoveryRequired) ? legacy.captureRecoveryRequired : []
    await this.state.update(state => {
      for (const value of notices) {
        const notice = object(value, 'legacy material custody notice')
        const retained = { source: 'retained_legacy_host_custody', original: notice }
        if (!state.materialCustodyFailures.some(item => JSON.stringify(item) === JSON.stringify(retained))) state.materialCustodyFailures.push(retained)
      }
    })
  }

  private async reloadOrganization(): Promise<void> {
    const collected: RecordRead[] = []
    let after: [string, string] | undefined
    const seen = new Set<string>()
    do {
      const page = await this.bridge.readOrganization({ mode: 'list', ...(after ? { after } : {}) })
      if (page.mission_id !== this.config.missionId) throw new Error('Organization page belongs to another Mission')
      collected.push(...records(page))
      if (page.next_after === null || page.next_after === undefined) break
      if (!Array.isArray(page.next_after) || page.next_after.length !== 2 || page.next_after.some(v => typeof v !== 'string')) throw new Error('Organization page cursor is invalid')
      const key = JSON.stringify(page.next_after)
      if (seen.has(key)) throw new Error('Organization page cursor did not advance')
      seen.add(key)
      after = page.next_after as [string, string]
    } while (true)
    // Core retains organization identities across completion, withdrawal and succession.
    // A cold Host observes each head once; a later list can overlap newer point reads.
    this.applyOrganizationRows(collected)
  }

  private applyChanges(value: JsonObject): void {
    if (Array.isArray(value.changes)) this.applyOrganizationRows(records({ records: value.changes }))
  }

  private applyOrganizationRows(rows: RecordRead[]): void {
    let changed = false
    for (const row of rows) {
      const key = `${row.record_kind}:${row.record_id}`
      const prior = this.organization.get(key)
      if (prior && prior.revision > row.revision) continue
      if (prior && prior.revision === row.revision) {
        if (prior.payload_digest !== row.payload_digest) throw new Error('Organization revision changed content')
        continue
      }
      this.organization.set(key, row)
      this.executiveCoverage.changed(row, prior)
      if (!this.teamFailures) this.teamNextCheck = 0
      changed = true
      if (row.record_kind === 'responsibility') void this.toolOwners?.responsibilityChanged(row.record_id).catch(error => this.fail(error))
    }
    if (changed) this.wake()
  }

  /** Only committed Core rows advance this revision, including during held recovery. */
  workRevision(kind: 'assignment' | 'responsibility', id: string): number | undefined {
    return this.organization.get(`${kind}:${id}`)?.revision
  }

  private row(kind: string, id: string): RecordRead {
    const row = this.organization.get(`${kind}:${id}`)
    if (!row) throw new Error(`Organization omitted required ${kind}`)
    return row
  }

  private binding(execution: ParticipantExecutionRecord): ParticipantBinding {
    return { participantId: execution.participantId, executionId: execution.executionId, nativeThreadId: text(execution.nativeThreadId, 'native participant identity') }
  }

  /** Use the current Core responsibility for control and addressing. Never
   * rewrite a dispatch, retired execution, original objective or held receipt.
   * A moved assignment must still bind the exact same materialized family. */
  private currentResponsibility(execution: SupervisionMember,
    participant = this.organization.get('participant:' + execution.participantId)?.document): string {
    const original = execution.responsibilityId
    if (!execution.assignmentId || !participant || participant.responsibility_id === original || participant.responsibility_id === undefined) return original
    if (!['researcher', 'helper', 'advisory'].includes(execution.role)
        || participant.assignment_id !== execution.assignmentId || participant.role !== execution.role
        || participant.launch_id !== execution.launchId || participant.execution_id !== execution.executionId
        || !execution.nativeThreadId || participant.native_thread_id !== execution.nativeThreadId) {
      throw new Error('Changed supervision does not bind the original ordinary assignment family')
    }
    return text(participant.responsibility_id, 'current assignment responsibility')
  }

  // The retained execution names the original supervisor. Use one current
  // view for a new message. Never redirect mail or guess a recipient.
  private localSupervision(e: SupervisionMember): JsonObject {
    if (e.role !== 'researcher' || !e.assignmentId) return {}
    const assignment = this.organization.get('assignment:' + e.assignmentId)
    const person = this.organization.get('participant:' + e.participantId)?.document
    const id = assignment?.document.responsibility_id
    const office = typeof id === 'string' && this.organization.get('responsibility:' + id)?.document
    if (!assignment || assignment.document.lifecycle !== 'active' || assignment.document.role !== 'researcher'
        || assignment.document.current_holder_participant_id !== e.participantId
        || !person || person.role !== e.role || person.status !== 'active' || person.assignment_id !== e.assignmentId
        || !e.nativeThreadId || person.native_thread_id !== e.nativeThreadId || person.execution_id !== e.executionId
        || person.launch_id !== e.launchId || person.responsibility_id !== id || !office || office.lifecycle !== 'active') {
      return { local_supervision: { state: 'unconfirmed',
        meaning: 'Check the effective assignment before addressing a local decision. A transfer may have changed supervision.' } }
    }
    return { local_supervision: { state: 'current', assignment_id: e.assignmentId, assignment_revision: assignment.revision,
      target: { kind: 'responsibility', id },
      meaning: 'Address ordinary decisions here. Leave routine progress in the record. Direct collaboration, dissent and wider alerts remain open.' } }
  }

  scientificOffice(participantId: string): string | null {
    return this.executiveCoverage.scientificOffice(participantId)
  }

  private resourceOwners() {
    const memberCommands = this.toolOwners?.memberCommands
    if (memberCommands) return {
      familyPid: (id: string) => this.boundaries.get(id)?.researchFamilyPid?.() ?? null,
      execution: (id: string) => this.state.executionForPoll(id), memberCommands,
    }
  }

  /** No private command text, account controls or helper inheritance. The
   * scientific and operational cuts are independent and may be incomplete. */
  private missionObservation(actor: ParticipantExecutionRecord, detailed?: JsonObject): JsonObject | undefined {
    if (!this.executiveCoverage.observesMission(actor)) return
    try {
      const owners = this.resourceOwners()
      const science = this.toolOwners?.scientificOverview?.()
      const services = this.toolOwners?.serviceOverview?.()
      const operations = detailed ?? (owners && this.researchHealth.summary(owners))
      const unavailable = { state: 'unavailable', stale: true }
      const roster = this.teamSnapshot
      // Begin with the earliest available scan boundary, not the newest
      // observation. A busy journal can move by more than one page at once.
      const scientific_queries = this.scientificReading.overview(actor, !!detailed,
        science?.preview_since ?? science?.through ?? science?.observed) ?? unavailable
      if (detailed) return { science: science ?? unavailable, scientific_queries, operations, services: services ?? unavailable,
        ...(this.config.projectId === COLLATZ_PROJECT_ID ? { placement: { roster, latest: this.teamObservation } } : {}) }
      // An ordinary turn preview is never a substitute for reading the source.
      const sample = Array.isArray(science?.recent) ? science.recent : []
      return { scientific_queries, science: !science ? unavailable : { through: science.through, observed: science.observed, lag: science.lag,
        preview_since: science.preview_since, sources_by_kind: science.sources_by_kind, teams: science.teams,
        outside_sample: typeof science.outside_sample === 'number'
          ? science.outside_sample + Math.max(0, sample.length - 2) : null,
        omissions: science.omissions, preview_gaps: science.preview_gaps, failure: science.failure,
        recent: sample.slice(0, 2) },
        operations: operations ?? unavailable, services: services ?? unavailable,
        ...(this.config.projectId === COLLATZ_PROJECT_ID ? { placement: { distribution: roster.distribution ?? 'unknown',
          teams: roster.staffed_teams, target: roster.target_investigations, observed_at: roster.observed_at } } : {}),
        detail: 'Use rh_mission orient for source access, omitted activity, operations and coverage. Samples cannot establish progress.' }
    } catch { return { state: 'unavailable', stale: true } }
  }

  private async orientExecutive(output: JsonObject, actor: ParticipantExecutionRecord) {
    this.executiveCoverage.orient(output, actor)
    if (!this.executiveCoverage.observesMission(actor)) return
    const response = output.result as JsonObject | undefined
    const view = response?.orientation
    if (!view || typeof view !== 'object' || Array.isArray(view)) return
    const owners = this.resourceOwners()
    const detail = owners ? await this.researchHealth.read(owners) : { state: 'unavailable', stale: true }
    const observation = this.missionObservation(actor, detail)
    if (observation) (view as JsonObject).mission_observation = observation
  }

  /** Only called after Core authorizes this organization member for inspection. */
  async settledContinuationReason(e: ParticipantExecutionRecord): Promise<string | undefined> {
    const p = e.turnProgress
    if (!p?.decision || p.pending || p.revisionPending || !continuesResearch(e)
        || p.state !== 'completed' || p.decision.action !== 'finish') return
    const currentScope = () => {
      const purpose = e.assignmentId === null
        ? this.organization.get(`responsibility:${e.responsibilityId}`)?.document.mandate
        : this.organization.get(`assignment:${e.assignmentId}`)?.document.instructions
      return typeof purpose === 'string' ? turnScope(purpose) : undefined
    }
    const decision = p.decision
    if (currentScope() !== decision.scope) return
    if (decision.authoredReason) return decision.authoredReason
    const reason = await this.originalContinuationReason(e, decision)
    const latest = this.lookupExecution(e.executionId)
    if (!latest || latest.nativeThreadId !== e.nativeThreadId || latest.participantId !== e.participantId
        || latest.assignmentId !== e.assignmentId || latest.responsibilityId !== e.responsibilityId
        || latest.turnProgress?.state !== p.state || latest.turnProgress.pending || latest.turnProgress.revisionPending
        || latest.turnProgress.decision?.operationId !== decision.operationId
        || latest.turnProgress.decision.turnId !== decision.turnId || latest.turnProgress.decision.action !== decision.action
        || latest.turnProgress.decision.scope !== decision.scope || currentScope() !== decision.scope) return
    return reason
  }

  private async originalContinuationReason(e: ParticipantExecutionRecord, decision: NonNullable<TurnProgress['decision']>) {
    if (!continuesResearch(e)) return
    // Existing choices predate the inline field. Read only the exact committed
    // continuation. A pending or unrelated receipt cannot supply this answer.
    const receipt = await this.operations.readIfAdmitted(decision.operationId, this.binding(e))
    if (receipt?.state !== 'completed' || !receipt.success || receipt.response?.status !== 'ok'
        || receipt.response.operation_id !== decision.operationId || receipt.response.decision !== decision.action) return
    const submitted = object(receipt.request, 'continuation request')
    if (submitted.tool !== 'rh_mission_organization' || submitted.native_actor !== undefined) return
    const args = object(submitted.arguments, 'continuation arguments')
    if (args.operation !== 'continuation') return
    const input = object(args.input, 'continuation input')
    if (!matchesRecordedChoice(e.role, input, decision.action) || typeof input.reason !== 'string') return
    return input.reason
  }

  private currentAssignmentInstructions(execution: Pick<ParticipantExecutionRecord, 'responsibilityId' | 'assignmentId'>): string {
    const source = this.row(execution.assignmentId === null ? 'responsibility' : 'assignment', execution.assignmentId ?? execution.responsibilityId)
    return text(execution.assignmentId === null ? source.document.mandate : source.document.instructions, 'current assigned purpose')
  }

  private async updateExecution(id: string, update: Partial<ParticipantExecutionRecord>,
    applies?: (current: ParticipantExecutionRecord) => boolean): Promise<void> {
    await this.state.updateExecution(id, existing => {
      if (applies && !applies(existing)) return
      Object.assign(existing, update, { updatedAt: new Date().toISOString() })
    })
  }

  private async reconcileStoppedRole1Goal(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<ParticipantExecutionRecord> {
    const transition = this.role1MandateTransition
    if (!transition || execution.role !== 'role1' || execution.assignmentId !== null || execution.request.objective !== transition.original) return execution
    const responsibility = this.row('responsibility', role1ResponsibilityId(this.config.missionId))
    if (responsibility.record_id !== execution.responsibilityId || responsibility.document.mandate !== transition.current) {
      throw new Error('Role1 Goal correction lacks the current responsibility')
    }
    // Former holders keep their original stopped Goal and dispatch history.
    if (responsibility.document.current_holder_participant_id !== execution.participantId) return execution
    if (!execution.nativeThreadId || !retainedClosedParkedCustody(execution) || !boundary.reconcileStoppedParticipantGoalObjective) {
      throw new Error('Role1 Goal correction requires the positively closed original participant family and its native owner')
    }
    const binding = this.binding(execution)
    const { id, request } = role1GoalCorrection(execution, transition.original, transition.current)
    await this.operations.begin(id, binding, request)
    // Verify the stopped original Goal even if an earlier attempt committed
    // before the Host could record its result or refresh the dispatch request.
    const goal = await boundary.reconcileStoppedParticipantGoalObjective(execution.nativeThreadId, this.nativeRequest(execution), transition.current)
    await this.operations.complete(id, binding, request, { thread_id: goal.threadId, objective: goal.objective, status: goal.status,
      created_at: goal.createdAt, tokens_used: goal.tokensUsed, time_used_seconds: goal.timeUsedSeconds, token_budget: goal.tokenBudget ?? null }, true)
    const corrected = { ...execution, request: { ...execution.request, objective: transition.current } }
    // Settle historical recovery compatibility while the original is still
    // physically closed. A failed read cannot strand a newly opened Session.
    await validateParticipantRecoveryReferences(corrected, this.operations, this.pages, this.config.repoRoot)
    await this.updateExecution(execution.executionId, { request: corrected.request })
    return this.lookupExecution(execution.executionId)!
  }

  private recordFailureSite(error: unknown, execution: ParticipantExecutionRecord, site: string): void {
    if (error instanceof Error && !this.executionFailures.has(error)) {
      this.executionFailures.set(error, { execution_id: execution.executionId, phase: execution.phase, site })
    }
  }

  describeFailure(error: unknown): JsonObject {
    const locations = participantFailureLocations(error)
    return { ...wireError(error), ...(error instanceof Error ? this.executionFailures.get(error) : {}),
      ...(error instanceof MissionBridgeError && error.commandDiagnostic ? { owner_command: error.commandDiagnostic } : {}),
      ...(locations.length ? { source_locations: locations } : {}) }
  }

  private fail(error: unknown): void { this.failure ??= error; this.wake() }

  private queue(key: string, action: () => Promise<void>): void {
    if (this.work.has(key)) return
    const promise = action().catch(error => {
      if (error instanceof Error && error.message === 'participant_execution_paused') return
      if (error instanceof ParticipantAdmissionDeniedError
          && error.code === 'participant_control_admission_closed'
          && (this.stopping || this.closing || this.control?.isShuttingDown?.())) return
      if (key.startsWith('execution:')) {
        const execution = this.lookupExecution(key.slice('execution:'.length))
        if (execution) this.recordFailureSite(error, execution, 'reconcile_execution')
      }
      this.fail(error)
    }).finally(() => { this.work.delete(key) })
    this.work.set(key, promise)
  }

  private async previewOpening(input: JsonObject, binding: ParticipantBinding, operationId: string, signal: AbortSignal,
    timings?: ParticipantTimings): Promise<JsonObject> {
    const operation = input.operation
    const fields = input.input as JsonObject
    if (Object.keys(input).length !== 2 || (operation !== 'assign_work' && operation !== 'establish_investigation')
        || !fields || typeof fields !== 'object' || Array.isArray(fields) || Object.hasOwn(fields, 'opening_preview_sha256')
        || (operation === 'assign_work' && (fields.role !== 'researcher' || fields.parent_assignment_id !== null))) {
      return { status: 'read_failed', error: { code: 'opening_preview_request_invalid',
        message: 'Put the proposed operation and its complete input inside preview_opening input. Preview only a new investigation or top-level researcher. Omit opening_preview_sha256 until actual creation.' },
        correction: { usage_call: { tool: 'rh_mission_organization', arguments: { operation: 'usage', input: { for_operation: 'preview_opening' } } } } }
    }
    const request = { operation_id: operationId, operation, input: fields }
    const proposed = await timeParticipantStage(timings, 'bridge_call', () =>
      this.bridge.readOrganization({ mode: 'prepare_operation', request }, binding, signal))
    const proposal = prospectiveOpening(proposed, this.config.missionId, operationId, operation, fields)
    const built = await this.constructRequest(proposal.launch, PREVIEW_EXECUTION,
      path.join(this.config.goalsRoot, `participant-${PREVIEW_EXECUTION}`), undefined, proposal)
    return { status: 'proposed_only', permission_effect: 'none', preview: built.preview }
  }

  private async constructRequest(launch: OpeningRecord, executionId: string, workspaceRoot: string,
    authorizedContext?: unknown, proposal?: ProspectiveOpening) {
    const participant = proposal?.participant ?? this.row('participant', text(launch.document.participant_id, 'launch participant')).document
    const role = text(participant.role, 'participant role') as ParticipantRole
    if (!['role1', 'executive', 'researcher', 'helper', 'advisory', 'candidate_a1_reviewer', 'admission_reviewer', 'admitter', 'closeout'].includes(role)) throw new Error('Unrecognized participant role')
    const responsibilityId = text(participant.responsibility_id, 'participant responsibility')
    const assignmentId = participant.assignment_id === null ? null : text(participant.assignment_id, 'participant assignment')
    const closeout = role === 'closeout'
    if (closeout !== (this.closeoutAssignmentId !== null) || (closeout && assignmentId !== this.closeoutAssignmentId)) {
      throw new Error('Participant launch differs from the admitted research or end-stage runtime')
    }
    const targetRecord = proposal?.target ?? this.row(text(launch.document.target_kind, 'launch target kind'), text(launch.document.target_id, 'launch target'))
    const target = targetRecord.document
    const instruction = text(assignmentId === null ? target.mandate : target.instructions, 'assigned scientific purpose')
    const snapshot = requireMissionHostSnapshot(await this.bridge.hostSnapshot(), this.config)
    const contract = missionLaunchContract(snapshot.current_state as unknown as JsonObject, this.config)
    if (!proposal) this.updateRole1CollaborationFromSnapshot(snapshot)
    const continuity = {
      schema_version: 'workstation_control.rh_participant_continuity.v1',
      participant_id: participant.record_id, execution_id: executionId, role,
      responsibility_id: responsibilityId, assignment_id: assignmentId, launch_id: launch.record_id,
      launch_purpose: launch.document.purpose, authority_state: launch.document.purpose === 'succession' ? 'preparing' : 'pending_materialization',
      operational_effect_on_mathematics: 'none',
      authority_meaning: 'Actual authority is checked by the shared owner on every operation. Preparation does not appoint a successor; native root status does not confer Mission-wide permission.',
      material_custody_failures: this.state.readMaterialCustodyFailures(),
    }
    // Executive inheritance is the selected scientific account. A subordinate
    // receives its actual assignment and exact source handles, not an automatic
    // copy of its supervisor's entire conversation or a reviewer's conclusion.
    const specialist = ['candidate_a1_reviewer', 'admission_reviewer', 'admitter'].includes(role)
    const formalScope = specialist && target.formal_scope != null ? object(target.formal_scope, 'formal assignment scope') : null
    const formalTargetIdentity = this.extractFormalScopeFields(target).targetIdentity
    const formalPeerGated = isFormalReviewPeerGated(role, formalTargetIdentity, this.currentRole1Collaboration)
    const assignment = { assignment: target,
      ...(formalScope ? { target_retrieval_handle: exactOwnerRetrievalHandle(object(formalScope.target, 'formal assignment target')) } : {}),
      ...(specialist ? { first_formal_call: formalPacketOpening(
        role === 'candidate_a1_reviewer' ? 'rh_mission_a1_review' : 'rh_mission_admission') } : {}),
      scientific_read: { tool: 'rh_mission_research_read', arguments: { mode: 'usage' } },
      meaning: 'The assignment is an attributed request, not mathematical authority. Shared scientific records remain available through deliberate exact reads.' }
    const { instructionHierarchy, roleInstructions } = resolveParticipantInstructions(this.config.repoRoot, role, this.config.projectId)
    const research = this.managesResearch(role)
    if (research) requireApeirosResearch(this.config)
    const mode = research || role === 'helper' || role === 'advisory' || specialist ? 'turn' : 'goal'
    let tools: DynamicToolSpec[] = [
      ORGANIZATION_TOOL,
      { type: 'function', name: 'rh_mission', description: closeout
        ? 'Exact admitted-result final Strategy. Begin with operation=usage,input={}. Only record_strategy with closeout is permitted; no ordinary research or historical Epoch checkpoint.'
        : 'Role-authorized scientific Mission owner. Begin with operation=usage,input={}. Direct contribution is distinct from revision of maintained shared understanding. The shared owner resolves your current responsibility; original native lineage is not permission. Legacy terminal Executive Epoch checkpoint is unavailable; participant lifecycle uses its own organization and operational owners.', inputSchema: this.missionProjection(role).inputSchema },
      { type: 'function', name: 'rh_mission_research_read', description: [
        'Shared scientific discovery and exact-source reading.',
        discoveryGuidance(this.config.researchReadRequestSchema, true),
        scientificProject(this.config.projectId).proofGuidance,
        'Code Mode assembles one result before you select fields. Use tools.rh_mission_research_read.firstPage(request) for explicit byte paging.',
        "When showing a hit's title, keep hit.complete_record_read ?? hit.read and pass that selection to mode=retrieve for its source. Read full source context before reliance. Reads do not confer scientific writing or directing authority.",
      ].join(' '), inputSchema: this.config.researchReadRequestSchema },
      PAGE_TOOL, { ...PAGE_TOOL, name: 'rh_mission_research_read_page' },
      { type: 'function', name: 'rh_mission_inspect', description: 'Inspect authorized responsibilities, participants, expressed activity and exact retained content. Begin with mode=usage. Projections and messages are evidence with stated coverage; absence is not a conclusion about hidden reasoning or unseen work.', inputSchema: { type: 'object', additionalProperties: true } },
      { type: 'function', name: 'rh_mission_message', description: 'Communicate directly with an exact participant or a continuing responsibility. Begin with operation=usage. Mode also works. Send requests input by default. Use attention=next_input for timely matters. Use attention=report only for filing without input. List view=recent or reports to inspect by target and optional exact reference. For a personal send, display delivery_receipt (state and any alternative.target). A message ID alone confirms storage. Only the sender chooses a new addressee. Delivery does not establish comprehension or resolution. Use pack_files and unpack_files to share exact research files.', inputSchema: { type: 'object', additionalProperties: true } },
      ...(this.toolOwners?.formalTools(role) ?? []),
      ...(role === 'role1' && this.currentRole1Collaboration.mode === 'paired'
        ? [PEER_DISCUSS_TOOL_SPEC]
        : formalPeerGated
          ? [FORMAL_REVIEW_PEER_DISCUSS_TOOL_SPEC]
          : []),
    ]
    if (closeout) tools = tools.filter(tool => ['rh_mission', 'rh_mission_page', 'rh_mission_research_read', 'rh_mission_research_read_page'].includes(tool.name)).concat({
      ...ORGANIZATION_TOOL, description: 'Read one exact original operation outcome after an uncertain reply. End-stage assignment has no organization-writing authority.',
      inputSchema: { type: 'object', properties: { operation: { const: 'original_operation' }, input: { type: 'object',
        properties: { operation_id: { type: 'string' } }, required: ['operation_id'], additionalProperties: false } },
        required: ['operation', 'input'], additionalProperties: false },
    })
    const base: ManagedParticipantRequest = {
        executionId, mode, allowInternalHelpers: true, objective: mode === 'goal'
          ? participantGoalObjective(instruction, this.config.missionId, responsibilityId, assignmentId, this.config.projectId) : instruction,
        developerInstructions: [
          ...roleInstructions,
          `Apply the release-bound ${scientificProject(this.config.projectId).shortName} scientific hierarchy to your authenticated continuing responsibility. Do not substitute repository engineering procedures for mathematical research.`,
          'The initial scientific account and assignment arrive as owner data, not developer instructions. Their availability is not evidence that you have read or understood them.',
          closeout ? 'This is only the exact admitted-result end-stage assignment. Native helpers remain available within that assignment to read, check and draft toward its finalization under your existing permissions, with actual child provenance. Retain responsibility for the integrated final Strategy and let the Host settle the entire family. No independently assigned work, continuing research, Epoch checkpoint, successor or public disclosure is authorized.'
            : specialist ? 'You are independently appointed to the exact formal assignment in your opening. Use the first formal read in your opening from your root thread. It obtains your personal grant and returns guidance and the first item for the exact assignment. You retain personal responsibility for the formal submission. Native helpers may check or draft within your authority.'
            : 'Use rh_mission_organization to appoint research workers and transfer responsibility. Native organic helpers assist within the scope of your own role. Their work retains its actual native authorship. Use the organization for work that needs its own assignment, lifetime or authority.',
          'Your current account, model and actual available resources are unchanged. There is no newly imposed arbitrary worker count. Work within current authority, actual capacity and the accepted scientific compute rule.',
          'A retiring or preparing participant cannot direct work merely because its context still exists. Contributions, maintained understanding and current commitments have their distinct owner permissions. Preserve exact original operation identities after uncertain replies.',
          'Use exact private pages for selected opening portions and large results. A descriptor, unread portion or partial page is not examined mathematics. Shared scientific reads can deliberately expand beyond inherited selection.',
        ].join('\n'),
        instructionHierarchy,
        ...(mode === 'turn' ? { initialInput: { deliveryId: `initial-${executionId}`, text: instruction } } : {}),
        dynamicTools: tools, environments: [{ environmentId: 'local', cwd: workspaceRoot }], selectedCapabilities: contract.selectedCapabilities,
      }
    const request = effectiveParticipantModelRequest(research ? continuationRequest(base, role) : base,
      this.modelPolicyFor(role, formalTargetIdentity), instruction)
    if (research) requireApeirosTurn(request)
    const opening = renderParticipantOpening({ role, launch, target: targetRecord, authorizedContext, proposal,
      snapshot, continuity, assignment, instruction, request, workspaceRoot, repoRoot: this.config.repoRoot })
    return { role, responsibilityId, assignmentId, ...opening }
  }

  private async launch(launch: RecordRead): Promise<void> {
    if (!this.control) throw new Error('Operational owner unavailable')
    const existing = this.executions().find(execution => execution.launchId === launch.record_id)
    if (existing) return
    const executionId = randomUUID()
    const dispatchId = randomUUID()
    const workspaceRoot = path.join(this.config.goalsRoot, `participant-${executionId}`)
    // Stage the elected account without copying an unsolicited full Strategy
    // into a fresh investigator's dispatch. Core revalidates it before delivery.
    const built = await this.constructRequest(launch, executionId, workspaceRoot, launch.document.initial_context)
    const dispatchOperationId = operationId(executionId, 'authorize-dispatch')
    const dispatchRequest = { operation_id: dispatchOperationId, operation: 'authorize_dispatch', input: {
      launch_id: launch.record_id, expected_revision: launch.revision, expected_payload_digest: launch.payload_digest, dispatch_id: dispatchId,
    } }
    let execution: ParticipantExecutionRecord | null = null
    await this.control.admit(async () => {
      if (this.executions().some(item => item.launchId === launch.record_id)) return
      const now = new Date().toISOString()
      execution = {
        participantId: text(launch.document.participant_id, 'launch participant'), executionId, nativeThreadId: null, nativeCustodyId: null, nativeCodeModeCollections: {}, closedNativeCustodies: {},
        launchId: launch.record_id, dispatchId, responsibilityId: built.responsibilityId, assignmentId: built.assignmentId,
        role: built.role, workspaceRoot, phase: 'dispatch_prepared', request: built.request,
        ...(built.request.continuation ? { continuation: built.request.continuation, turnProgress: { state: 'starting' as const } } : {}),
        originalOperationId: dispatchOperationId, dispatchRequest, formalGrant: null, observationIncarnations: [], openingPortions: built.portions, disposition: 'prepare',
        failure: null, lastNativeState: null, createdAt: now, updatedAt: now,
      }
      // Save the exact owner request before dispatch admission. A crash after
      // Core commit but before its reply recovers that same original operation.
      await this.state.update(state => { state.executions[executionId] = execution! })
      await this.reconcileDispatch(execution)
    })
    const admitted = this.lookupExecution(executionId)
    if (admitted?.phase !== 'dispatch_authorized') return
    await this.startExecution(admitted, false)
  }

  private async reconcileDispatch(execution: ParticipantExecutionRecord): Promise<void> {
    // Launch and recovery can queue this action from the same prepared snapshot.
    // Admission is serialized, but native materialization proceeds after that
    // admission releases. Re-read custody inside admission before replaying the
    // original request so an older queued action cannot regress a later phase.
    const current = this.lookupExecution(execution.executionId)
    if (current?.phase !== 'dispatch_prepared') return
    execution = current
    const request = execution.dispatchRequest as unknown as Parameters<ParticipantMissionOwnerBridge['executeOrganizationOperation']>[0]
    const admitted = await this.retainedOrganizationOperation(request)
    this.applyChanges(admitted)
    if (result(admitted).disposition !== 'dispatch') {
      await this.updateExecution(execution.executionId, { phase: 'retired' })
      return
    }
    await this.refreshExecutionAuthority(execution)
    const built = await this.constructRequest(this.row('launch', execution.launchId), execution.executionId, execution.workspaceRoot,
      result(admitted).initial_context)
    await this.updateExecution(execution.executionId, { phase: 'dispatch_authorized', request: built.request, openingPortions: built.portions })
  }

  private async retainedOrganizationOperation(request: Parameters<ParticipantMissionOwnerBridge['executeOrganizationOperation']>[0]): Promise<JsonObject> {
    const original = await this.bridge.readOrganization({ mode: 'original_operation', id: request.operation_id })
    if (original.state === 'organization_operation_recorded') {
      const command = object(original.original_command_result, 'original organization command')
      const envelope = object(command.result, 'original organization result')
      const receipt = object(envelope.organization, 'original organization receipt')
      return { status: 'completed', operation_id: request.operation_id, operation: request.operation,
        result: receipt.result, changes: receipt.changes ?? envelope.changes ?? [], replayed: true }
    }
    return this.bridge.executeOrganizationOperation(request, undefined, true)
  }

  private async materialized(executionId: string, identity: ManagedParticipantMaterializedIdentity | { threadId: string }): Promise<ManagedParticipantActivationContent | void> {
    const execution = this.lookupExecution(executionId)
    if (!execution) throw new Error('Materialized participant has no durable dispatch')
    const threadId = text(identity.threadId, 'materialized native identity')
    if (execution.nativeThreadId !== null && execution.nativeThreadId !== threadId) throw new Error('One dispatch materialized twice')
    await validateParticipantRecoveryReferences(execution, this.operations, this.pages, this.config.repoRoot)
    if ('custodyId' in identity) this.boundaries.get(executionId)?.restoreClosedManagedCustody(threadId,
      Object.values(execution.closedNativeCustodies), execution.nativeCustodyId === identity.custodyId ? null : execution.nativeCustodyId)
    // A second park during inert recovery can replace lastNativeState before
    // the root is allowed to continue. Carry the original cut with the bind.
    const parkedHelperTurns = 'activation' in identity && identity.activation === 'recover'
      && identity.custodyId !== execution.nativeCustodyId && retainedClosedParkedCustody(execution)
      ? parkedFamilyHelpers(execution, identity.custodyId) : null
    const custodyId = 'custodyId' in identity ? text(identity.custodyId, 'physical native custody') : execution.nativeCustodyId
    const retained = 'custodyId' in identity && (identity.activation === 'recover' || identity.activation === 'resume') && custodyId !== null
    if (retained && !parkedHelperTurns) {
      await this.state.recordMaterialization(executionId, threadId, custodyId)
    } else {
      await this.updateExecution(executionId, { nativeThreadId: threadId, phase: 'materialized', nativeCustodyId: custodyId,
        ...(parkedHelperTurns ? { parkedHelperTurns: [...(execution.parkedHelperTurns ?? []), parkedHelperTurns] } : {}) })
    }
    if ('custodyId' in identity) {
      const boundary = this.boundaries.get(executionId)
      if (!boundary) throw new Error('Materialized execution has no native owner')
      let actual = await boundary.readManagedParticipantState(threadId)
      for (const helper of actual.internalHelpers ?? []) {
        const previous = execution.nativeHelpers?.[helper.threadId]
        if (previous) boundary.restoreClosedManagedCustody(helper.threadId, Object.values(previous.closedNativeCustodies),
          previous.nativeCustodyId === helper.control?.custodyId ? null : previous.nativeCustodyId)
      }
      if (actual.control?.helpersCoverage === 'current_family_incarnation' && boundary.retireManagedHelper
          && !this.helperRetirement.heldCensusSettled(executionId, boundary, actual)) {
        await this.helperRetirement.reconcile(executionId)
        actual = await boundary.readManagedParticipantState(threadId)
      }
      await this.reconcileHelperCustody(executionId, actual)
    }
    const boundContext = await this.requireControl().settle(async () => {
      const committed = await this.retainedOrganizationOperation({ operation_id: operationId(executionId, 'bind-materialization'), operation: 'bind_materialization', input: {
        launch_id: execution.launchId, dispatch_id: execution.dispatchId, execution_id: executionId, native_thread_id: threadId,
      } })
      this.applyChanges(committed)
      return result(committed).initial_context
    }, execution.nativeThreadId === null && !this.activeDirections.size && !this.pendingDirections.size ? 'materialization' : 'ordered')
    // An idempotent bind returns the ORIGINAL outcome. Refresh current target
    // authority before activation; a later withdrawal must still reach it.
    await this.refreshExecutionAuthority(execution)
    const disposition = this.disposition({ ...execution, nativeThreadId: threadId })
    if (!['prepare', 'continue', 'suspend', 'stop'].includes(String(disposition))) throw new Error('Unknown actual materialization disposition')
    if (retained) await this.state.recordMaterialization(executionId, threadId, custodyId, disposition)
    else await this.updateExecution(executionId, { disposition })
    let activation: ManagedParticipantActivationContent | undefined
    if ('activation' in identity && identity.activation === 'initial') {
      const launch = this.row('launch', execution.launchId)
      const target = this.row(execution.assignmentId === null ? 'responsibility' : 'assignment', execution.assignmentId ?? execution.responsibilityId).document
      const currentPurpose = text(execution.assignmentId === null ? target.mandate : target.instructions, 'current activation purpose')
      const currentObjective = execution.request.mode === 'goal'
        ? participantGoalObjective(currentPurpose, this.config.missionId, execution.responsibilityId, execution.assignmentId, this.config.projectId) : currentPurpose
      // A new maintenance obligation can change the effective opening even
      // with unchanged Goal text. Only a genuine first activation may re-render.
      if (currentObjective !== execution.request.objective || launch.document.initial_context !== undefined
          || launch.document.opening_preview_sha256 !== undefined) {
        const built = await this.constructRequest(launch, executionId, execution.workspaceRoot, boundContext)
        await this.updateExecution(executionId, { request: built.request, openingPortions: built.portions })
        activation = { objective: built.request.objective, initialContextText: built.request.initialContextText, initialInput: built.request.initialInput }
      }
      if (launch.document.purpose === 'succession' && typeof launch.document.opening_note === 'string') {
        // A cold resume can re-present the saved opening. Add the handoff only
        // to the native thread's first activation, keeping that saved opening intact.
        const opening = activation?.initialContextText ?? execution.request.initialContextText
        activation = { ...activation, initialContextText: `${text(opening, 'participant opening')}\nOne-time succession note:\n${launch.document.opening_note}` }
      }
    } else if ('activation' in identity && identity.activation === 'recover' && identity.nativeGoalState === 'absent'
        && !continuesResearch(execution) && execution.request.mode === 'goal' && Array.from(execution.request.objective).length > 4000) {
      const originalPurpose = execution.request.objective
      const retainedPurpose = `\nActual assigned purpose:\n${JSON.stringify({ instructions: originalPurpose })}`
      if (!execution.request.initialContextText?.endsWith(retainedPurpose)) {
        throw new Error('Absent Goal repair requires the complete original assigned purpose in retained context')
      }
      const objective = participantGoalObjective(originalPurpose, this.config.missionId, execution.responsibilityId, execution.assignmentId, this.config.projectId)
      await this.updateExecution(executionId, { request: { ...execution.request, objective } })
      activation = { objective }
    }
    const refreshed = this.lookupExecution(executionId)!
    await this.pages.registerOpening(refreshed.openingPortions, { participantId: execution.participantId, executionId, nativeThreadId: threadId }, operationId(executionId, 'opening'))
    if (!this.inertRecoveries.has(executionId) && !('activation' in identity && identity.activation === 'recover')
        && (disposition === 'stop' || disposition === 'suspend' || this.control?.blocked() || this.stopping)) {
      // A newly bound native root has no rollout until its genuine opening is
      // flushed. Complete that held write so the same thread survives shutdown.
      if ('activation' in identity && identity.activation === 'initial') return { ...activation, deferInitialActivation: true }
      const message = 'Participant materialized under a later execution restriction'
      if ('activation' in identity && identity.activation === 'resume' && identity.executionId === executionId
          && execution.nativeThreadId === threadId && execution.nativeCustodyId === identity.custodyId) {
        throw new RestrictedParticipantResume(message)
      }
      throw new Error(message)
    }
    return activation
  }

  private callbacks({ executionId, participantId, responsibilityId, assignmentId, role }: ParticipantExecutionRecord): ParticipantBoundaryCallbacks {
    const opportunity = { executionId, participantId, responsibilityId: assignmentId === null ? responsibilityId : null }
    return {
      participantRole: role,
      onGoalEpochDiagnostic: event => { void this.diagnostic(executionId, event).catch(error => this.fail(error)) },
      onExecutionObservation: event => {
        if (continuingRole(role) && event.identity.root_thread_id && event.identity.thread_id === event.identity.root_thread_id) {
          let latest = this.recentReplies.get(executionId)
          if (!latest) this.recentReplies.set(executionId, latest = new RepeatedReply())
          latest.observe(event)
          if (event.kind === 'lifecycle' && (event.details.stage === 'compaction_completed' || event.source_method === 'thread/compacted')) {
            this.executiveCoverage.invalidate(executionId)
          }
        }
        return event.kind === 'tool' && event.source_method === 'item/tool/call'
          ? this.observer?.observe(event, executionId, true) : this.observer?.observe(event, executionId)
      },
      isIndependentDynamicToolRead: isIndependentParticipantRead,
      prepareManagedHelperTool: (call, context) => this.prepareHelperTool(executionId, call, context),
      preflightDynamicToolCall: (call, context) => this.preflightSubmission(executionId, role, call, context),
      onDynamicToolCall: (call, context) => this.tool(executionId, call, context),
      onManagedToolParkedBeforeDispatch: (call, context, event) => this.parkedSubmission(executionId, call, context, event),
      onNativeMaterialObserved: (observation, context) => this.capture(executionId, observation, context),
      onGoalTermination: context => this.terminated(executionId, context),
      onMissionFence: async (context, originalError) => {
        const origin = originalError === undefined ? {} : { original_failure: this.describeFailure(originalError) }
        await this.updateExecution(executionId, { phase: 'unknown', failure: { reason: context.reason, ...origin } })
        this.fail(originalError instanceof Error ? originalError : new Error('Participant boundary reported a shared Mission fence'))
      },
      onManagedParticipantIdentityMaterialized: identity => this.materialized(executionId, identity),
      onManagedParticipantBeforeRelease: identity => this.deliverCurrentRuntimePolicy(executionId, identity),
      mayReleaseManagedParticipant: () => !this.stopping && !this.closing && !this.requireControl().blocked(),
      onParticipantInputOpportunity: () => { this.nativeChanged.add(executionId); void this.toolOwners?.inputOpportunity(opportunity).catch(error => this.fail(error)); this.wake() },
      onManagedHelperInputOpportunity: event => { if (event.executionId === executionId) this.helperInputOpportunity(event, participantId) },
    }
  }

  private authorNoticeAllowed(execution: ParticipantExecutionRecord): boolean {
    return !this.stopping && !this.closing && !this.requireControl().blocked()
      && !this.directionBlocks(execution) && !this.calculationRegistrationHolds.has(execution.executionId)
      && this.disposition(execution) === 'continue'
  }

  deferOrdinaryInput(target: ParticipantDeliveryTarget): boolean {
    const id = target.executionId
    const current = this.state.executionForPoll(id)
    const claim = this.interruptedStarts.get(id) ?? current?.turnProgress?.pending
    return claim?.event === 'interrupted' && !!current && current.participantId === target.participantId
      && current.nativeThreadId === target.nativeThreadId && current.nativeCustodyId === claim.custodyId
      && this.boundaries.has(id) && !this.parks.has(id) && !this.nativeReleases.has(id)
      && this.authorNoticeAllowed(current)
  }

  activeHelperNoticeAllowed(author: ParticipantBinding, custodyId: string): boolean {
    const execution = this.lookupExecution(author.executionId)
    if (!execution || execution.participantId !== author.participantId) return false
    const helper = execution.nativeHelpers?.[author.nativeThreadId]
    return helper?.nativeCustodyId === custodyId && !helper.closedNativeCustodies[custodyId] && this.authorNoticeAllowed(execution)
  }

  /** A helper may open a new Session on the same native thread after its parent resumed.
   * The authentic turn event, or a subsequent actual tool call on it, is the opportunity. */
  private helperInputOpportunity(event: ManagedHelperTurn, participantId: string): void {
    const key = JSON.stringify([event.executionId, event.threadId, event.turnId])
    if (this.checkingHelperNotices.has(key)) return
    this.checkingHelperNotices.add(key)
    void this.deliverActiveHelperNotices(event, participantId).catch(() => this.unconfirmedAuthorNotice(event.executionId, event.threadId))
      .finally(() => this.checkingHelperNotices.delete(key))
  }

  private unconfirmedAuthorNotice(executionId: string, nativeThreadId: string): void {
    createLogger('rh_mission_host').error('rh_mission.stopped_submission_delivery_unconfirmed', {
      mission_id: this.config.missionId, execution_id: executionId, native_thread_id: nativeThreadId,
    })
  }

  private async deliverActiveHelperNotices(event: ManagedHelperTurn, participantId: string): Promise<void> {
    const author = { participantId, executionId: event.executionId, nativeThreadId: event.threadId }
    // The ordinary research hot path terminates at the communication owner's index.
    if (!await this.requireTools().hasPendingStoppedScientificCalls(author)) return
    const execution = this.lookupExecution(event.executionId), boundary = this.boundaries.get(event.executionId)
    if (!execution || execution.participantId !== participantId || !boundary || !execution.nativeCustodyId
        || execution.nativeThreadId !== event.rootThreadId || event.threadId === event.rootThreadId || !this.authorNoticeAllowed(execution)) return
    const family = await boundary.readManagedParticipantState(event.rootThreadId)
    if (family.freshness !== 'fresh' || family.executionId !== event.executionId || family.threadId !== event.rootThreadId
        || family.control?.custodyId !== execution.nativeCustodyId || family.control.held
        || family.control.helpersCoverage !== 'current_family_incarnation') return
    const helper = family.internalHelpers?.find(item => item.threadId === event.threadId)
    if (!helper || helper.internalHelperClosed || helper.internalHelperParentThreadId !== event.parentThreadId
        || helper.activeTurnId !== event.turnId || helper.freshness !== 'fresh' || !helper.control || helper.control.held) return
    await this.reconcileHelperCustody(event.executionId, family)
    const current = this.lookupExecution(event.executionId)
    if (!current || this.boundaries.get(event.executionId) !== boundary || current.nativeCustodyId !== family.control.custodyId
        || !this.activeHelperNoticeAllowed(author, helper.control.custodyId)) return
    await this.requireTools().deliverStoppedScientificCalls(author, { turnId: event.turnId, custodyId: helper.control.custodyId })
  }

  /** Retirement already holds and drains this family. Include surviving in-progress siblings
   * at this existing safe input boundary, before the owner closes its finished members. */
  private async deliverHeldHelperNotices(family: ManagedParticipantState): Promise<void> {
    const execution = this.lookupExecution(family.executionId)
    if (!execution || execution.nativeThreadId !== family.threadId || execution.nativeCustodyId !== family.control?.custodyId
        || !this.authorNoticeAllowed(execution)) return
    for (const helper of family.internalHelpers ?? []) {
      if (helper.internalHelperClosed || helper.lifecycle === 'retired' || helper.freshness !== 'fresh' || !helper.control?.held
          || execution.nativeHelpers?.[helper.threadId]?.nativeCustodyId !== helper.control.custodyId) continue
      const author = { ...this.binding(execution), nativeThreadId: helper.threadId }
      try {
        if (await this.requireTools().hasPendingStoppedScientificCalls(author)) await this.requireTools().deliverStoppedScientificCalls(author)
      } catch { this.unconfirmedAuthorNotice(execution.executionId, helper.threadId) }
    }
  }

  private async deliverCurrentRuntimePolicy(executionId: string, identity: ManagedParticipantIdentity & { custodyId: string }): Promise<void> {
    const execution = this.lookupExecution(executionId)
    const boundary = this.boundaries.get(executionId)
    if (!execution || !boundary || execution.nativeThreadId !== identity.threadId || execution.nativeCustodyId !== identity.custodyId
        || identity.executionId !== executionId) throw new Error('Runtime policy delivery has no exact held parent custody')
    const snapshot = requireMissionHostSnapshot(await this.bridge.hostSnapshot(), this.config)
    const mission = object(snapshot.current_state.mission, 'current runtime policy Mission')
    this.updateRole1CollaborationFromSnapshot(snapshot)
    const reference = object(mission.reference, 'current runtime policy reference')
    const assignmentInstructions = this.currentAssignmentInstructions(execution)
    const modelPolicy = this.modelPolicyFor(execution.role, this.resolveFormalReviewMetadataSync(execution)?.targetIdentity ?? null)
    // Derive current role and assignment instructions even when the native
    // request was already retained in this process. Explicit held input reaches
    // context deltas that can omit an ordinary developer-configuration change.
    const current = effectiveParticipantModelRequest(this.derivedRequest(execution), modelPolicy, assignmentInstructions)
    const { developerInstructions } = resolveGoalEpochInstructions(current, [this.config.repoRoot])
    const target = this.row(execution.assignmentId === null ? 'responsibility' : 'assignment', execution.assignmentId ?? execution.responsibilityId)
    const policy = { ...modelPolicy, policyRevision: `${text(reference.identity, 'Mission identity')}@${String(reference.revision)}:${text(reference.payload_sha256, 'Mission payload digest')}`,
      ...(continuesResearch(execution) ? { assignmentRevision: target.record_id + '@' + target.revision + ':' + target.payload_digest } : {}),
      allowInternalHelpers: true, assignmentInstructions, developerInstructions }
    const actual = await boundary.readManagedParticipantState(identity.threadId)
    if (actual.freshness !== 'fresh' || actual.control?.custodyId !== identity.custodyId || !actual.control.held) {
      throw new Error('Runtime policy delivery requires the current held native family')
    }
    await this.reconcileHelperCustody(executionId, actual)
    for (const parked of execution.parkedHelperTurns ?? []) {
      const log = { mission_id: this.config.missionId, execution_id: executionId, native_thread_id: identity.threadId,
        parked_helper_turns: parked.turns.length }
      try {
        const restored = this.lookupExecution(executionId)!
        const turns = interruptedFamilyHelpers(restored, actual, parked)
        if (turns.length) {
          await deliverHeldHelperRecovery({ boundary, operations: this.operations, binding: this.binding(execution) },
            parked.rootCustodyId, ...helperRecoveryTexts(identity.threadId, turns, execution.role))
          this.familyActivity(boundary, identity.custodyId).presentedAtHold(actual, turnScope(assignmentInstructions), turns, restored.nativeHelpers)
        }
        await this.state.updateExecution(executionId, current => {
          if (current.nativeThreadId !== identity.threadId || current.nativeCustodyId !== identity.custodyId) {
            throw new Error('Parent changed during helper recovery')
          }
          const remaining = current.parkedHelperTurns?.filter(item => !isDeepStrictEqual(item, parked))
          if (remaining?.length) current.parkedHelperTurns = remaining
          else delete current.parkedHelperTurns
        })
        createLogger('rh_mission_host').info('rh_mission.helper_recovery_checked', { ...log, presented_turns: turns.length })
      } catch {
        // Keep the original basis and locator for the next held opportunity.
        // An advisory cannot impose a new Mission pause or start another turn.
        createLogger('rh_mission_host').error('rh_mission.helper_recovery_unconfirmed', log)
      }
    }
    const currentMission = snapshot.executive_orientation.mission
    if ((execution.role === 'role1' || execution.role === 'executive') &&
        openingMissionHandle(execution.request.initialContextText) !== currentMission.handle) {
      await deliverCurrentMissionPurpose({ boundary, operations: this.operations, binding: this.binding(execution) }, currentMission)
    }
    for (const recipient of [actual, ...(actual.internalHelpers ?? [])]) {
      if (recipient.lifecycle === 'retired') continue
      if (recipient.freshness !== 'fresh' || !recipient.control?.held) throw new Error('Runtime policy helper admission is not held')
      await deliverParticipantRuntimePolicy({ boundary, operations: this.operations,
        binding: { ...this.binding(execution), nativeThreadId: recipient.threadId }, policy })
      await this.deliverQuotaCalculationUpdates(execution, recipient.threadId, boundary)
      try { await this.requireTools().deliverStoppedScientificCalls({ ...this.binding(execution), nativeThreadId: recipient.threadId }) }
      catch {
        // A notice remains in its owner's custody for another held opportunity. Research may resume.
        createLogger('rh_mission_host').error('rh_mission.stopped_submission_delivery_unconfirmed', {
          mission_id: this.config.missionId, execution_id: executionId, native_thread_id: recipient.threadId,
        })
      }
    }
  }

  private startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert = false): Promise<void> {
    this.operatorParkReceipts.delete(execution.executionId)
    if (this.recoveryPreflightFailures.has(execution.executionId)) return Promise.resolve()
    const existing = this.starts.get(execution.executionId) ?? this.nativeReleases.get(execution.executionId)
    if (existing) return existing
    // The poll or pause may have selected this row before physical retirement.
    // A closed completion can still require a fresh, inert retirement binding.
    const current = this.lookupExecution(execution.executionId)
    if (!current || current.phase === 'retired' || current.phase === 'failed'
        || current.nativeThreadId !== execution.nativeThreadId || current.nativeCustodyId !== execution.nativeCustodyId) return Promise.resolve()
    // Reserve synchronously before the first filesystem/native await. Launch and
    // recovery are separate triggers for the same one materialization operation.
    let signalMaterialized!: () => void
    const materialized = new Promise<void>(resolve => { signalMaterialized = resolve })
    this.materializations.set(execution.executionId, materialized)
    const starting = Promise.resolve().then(() => this.startExecutionOnce(current, recovery, inert, signalMaterialized))
    this.starts.set(execution.executionId, starting)
    void starting.finally(() => {
      if (this.starts.get(execution.executionId) === starting) {
        this.starts.delete(execution.executionId)
        this.materializations.delete(execution.executionId)
      }
    }).catch(() => undefined)
    return starting
  }

  private async startExecutionOnce(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean,
    signalMaterialized: () => void): Promise<void> {
    if (this.boundaries.has(execution.executionId)) return
    if (!inert && (this.directionBlocks(execution) || this.stopping || this.requireControl().blocked())) return
    // The index can be republished after initialize. Check the actual retained
    // recovery basis before even starting a new native process, as well as at
    // materialization. A partial or changed reconciliation never starts work.
    await validateParticipantRecoveryReferences(this.lookupExecution(execution.executionId)!, this.operations, this.pages, this.config.repoRoot)
    if (execution.phase === 'dispatch_authorized') {
      await fs.promises.mkdir(execution.workspaceRoot, { recursive: true, mode: 0o700 })
      const stat = await fs.promises.lstat(execution.workspaceRoot)
      if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('Participant workspace custody changed')
    }
    if (this.observer && !execution.observationIncarnations.includes(this.observer.incarnation)) {
      await this.updateExecution(execution.executionId, { observationIncarnations: [...execution.observationIncarnations, this.observer.incarnation] })
    }
    const callbacks = this.callbacks(execution)
    let openingOverride: string | null | undefined
    const exclusions = this.requireTools().excludedFormalToolNames(execution.role)
    const boundary = this.boundaryFactory.create(execution.workspaceRoot, { ...callbacks,
      onManagedParticipantIdentityMaterialized: async identity => {
        const content = await callbacks.onManagedParticipantIdentityMaterialized(identity)
        if (identity.activation === 'initial') openingOverride = content?.initialContextText
        if (this.boundaries.get(execution.executionId) !== boundary) throw new Error('Participant materialized under a different current boundary')
        signalMaterialized()
        return content
      },
    }, { executionId: execution.executionId, tools: exclusions })
    this.recentReplies.delete(execution.executionId)
    this.boundaries.set(execution.executionId, boundary)
    this.helperRetirementsPending.delete(execution.executionId)
    this.boundAssignmentInstructions.delete(execution.executionId)
    let boundaryStarted = false
    let resumedExisting = false
    let preparationStage = 'request_binding'
    try {
      if (recovery) {
        // Validate before native startup, then derive current configuration at
        // use. Historical requests and their original recovery receipts stay intact.
        effectiveParticipantInstructions(execution.request, execution.role, this.config.repoRoot, this.config.projectId)
      }
      preparationStage = 'native_boundary_start'
      await boundary.start()
      boundaryStarted = true
      if (inert) this.inertRecoveries.add(execution.executionId)
      if (recovery) {
        // An uncertain thread/start is reconciled by its dedicated workspace and
        // exact request before any further start. Absence is reported by the native owner.
        if (execution.nativeThreadId === null) {
          preparationStage = 'find_materialized_participant'
          const actual = await boundary.findMaterializedManagedParticipant(
            effectiveParticipantInstructions(execution.request, execution.role, this.config.repoRoot, this.config.projectId))
          if (actual !== null) await this.materialized(execution.executionId, actual)
        }
        let current = this.lookupExecution(execution.executionId)!
        // Retained dispatches need current inherited developer configuration
        // even when the original native creation is confirmed absent.
        this.boundAssignmentInstructions.set(execution.executionId, this.currentAssignmentInstructions(current))
        if (current.nativeThreadId !== null) {
          preparationStage = 'reconcile_stopped_role1_goal'
          if (!continuesResearch(current) && this.managesResearch(current.role)
              && current.request.mode === 'goal' && current.phase !== 'completed') {
            requireApeirosResearch(this.config)
            // A marker changes the next native binding, never the old dispatch
            // or scientific authority. The boundary verifies the exact inactive
            // Goal again before admitting the retained thread.
            const parked = current.lastNativeState?.participant as JsonObject | undefined
            if (!retainedClosedParkedCustody(current) || current.pendingStoppedRecovery
                || !['paused', 'usageLimited'].includes(String(parked?.goalStatus))) {
              throw new Error('Transition to Apeiros requires a closed original family and an inert Goal')
            }
            await this.updateExecution(current.executionId, { continuation: { owner: 'apeiros', retainedGoal: true },
              turnProgress: { state: 'starting' } })
            current = this.lookupExecution(current.executionId)!
          }
          if (!this.managesResearch(current.role)) current = await this.reconcileStoppedRole1Goal(current, boundary)
          // Derivation can refuse a retained request before native recovery.
          // Its empty boundary has no loaded thread to park.
          preparationStage = 'derive_recovery_request'
          const request = this.nativeRequest(current)
          preparationStage = 'recover_native_participant'
          const recovered = await boundary.recoverManagedParticipant(text(current.nativeThreadId, 'original recovery thread'), request)
          if (await this.recordNativeCompletion(this.lookupExecution(execution.executionId)!, recovered)) return
          if (inert || this.control?.blocked() || this.stopping || ['stop', 'suspend'].includes(this.disposition(this.lookupExecution(execution.executionId)!))) {
            await this.updateExecution(execution.executionId, { phase: 'suspending', lastNativeState: operationalNativeReadback(recovered) })
            return
          }
          const ready = this.lookupExecution(execution.executionId)!
          preparationStage = 'resume_native_participant'
          await boundary.resumeManagedParticipant(text(ready.nativeThreadId, 'recovered native identity'), this.nativeRequest(ready))
          resumedExisting = true
        } else {
          if (inert) {
            await boundary.stop()
            this.recentReplies.delete(execution.executionId)
            this.boundaries.delete(execution.executionId)
            this.boundAssignmentInstructions.delete(execution.executionId)
            await this.updateExecution(execution.executionId, { phase: 'dispatch_authorized' })
            return
          }
          // The native owner established that this dispatch never acquired a
          // thread. Rebuild its first request under the selected release before
          // starting it. A crash from here must look for this exact request.
          if (!continuesResearch(current) && this.managesResearch(current.role) && current.request.mode === 'goal') {
            const launch = this.row('launch', current.launchId)
            const built = await this.constructRequest(launch, current.executionId, current.workspaceRoot, launch.document.initial_context)
            if (!built.request.continuation || built.role !== current.role || built.responsibilityId !== current.responsibilityId
                || built.assignmentId !== current.assignmentId || launch.document.participant_id !== current.participantId
                || current.nativeCustodyId !== null || Object.keys(current.closedNativeCustodies).length) {
              throw new Error('First continuation requires the same authorized dispatch and no previous native custody')
            }
            await this.updateExecution(current.executionId, { request: built.request, openingPortions: built.portions,
              continuation: built.request.continuation, turnProgress: { state: 'starting' } })
            current = this.lookupExecution(current.executionId)!
          }
          await this.updateExecution(execution.executionId, { phase: 'starting' })
          preparationStage = 'start_native_participant'
          await boundary.startManagedParticipant(this.nativeRequest(current))
        }
      } else {
        await this.updateExecution(execution.executionId, { phase: 'starting' })
        preparationStage = 'start_native_participant'
        await boundary.startManagedParticipant(this.nativeRequest(execution))
      }
      const current = this.lookupExecution(execution.executionId)!
      this.observer?.observeOpening?.(current, resumedExisting, openingOverride)
      preparationStage = 'read_started_participant'
      const actual = await boundary.readManagedParticipantState(text(current.nativeThreadId, 'started execution'))
      if (await this.recordNativeCompletion(current, actual)) return
      if (actual.freshness !== 'fresh') {
        if ((current.request.mode === 'turn' || continuesResearch(current)) && actual.lifecycle === 'active') {
          await this.recordTurnActivation(current, boundary, actual, resumedExisting)
          return
        }
        await this.updateExecution(execution.executionId, { phase: 'unknown', lastNativeState: operationalNativeReadback(actual) })
        return
      }
      if (actual.lifecycle === 'parking' || actual.lifecycle === 'suspended' || this.requireControl().blocked()) {
        const reason = this.automaticParkReason(current)
        const pauseId = await this.executionStopIdentity(current)
        const deliberateStop = reason === 'operator_stop' && (this.stopping || this.closing
          || ['stop', 'suspend'].includes(this.disposition(current)) || this.requireControl().isPlannedPause(pauseId))
        await this.parkExecution(current, boundary, reason, pauseId, false, deliberateStop)
        return
      }
      if (current.request.mode === 'turn' || continuesResearch(current)) {
        await this.recordTurnActivation(current, boundary, actual, resumedExisting)
        return
      }
      if (actual.goal?.status !== 'active' && actual.goal?.status !== 'blocked') {
        await this.updateExecution(execution.executionId, { phase: 'unknown', lastNativeState: operationalNativeReadback(actual),
          failure: { reason: 'native_goal_not_active_after_materialization', actual_goal_status: actual.goal?.status ?? null } })
        return
      }
      await this.updateExecution(execution.executionId, { phase: 'running', lastNativeState: operationalNativeReadback(actual), failure: null })
      await this.reportExecution(current, 'running')
    } catch (error) {
      const current = this.lookupExecution(execution.executionId)!
      this.recordFailureSite(error, current, preparationStage)
      if (recovery && (!boundaryStarted || preparationStage === 'reconcile_stopped_role1_goal' || preparationStage === 'derive_recovery_request'
          || error instanceof ManagedParticipantRecoveryPreflightError)
          && current.nativeThreadId === execution.nativeThreadId && current.nativeCustodyId === execution.nativeCustodyId) {
        // Neither this failed startup nor the typed pre-resume failure acquired
        // native participant custody. Close this exact fresh boundary, never the
        // historical thread. The old custody still needs its original proof.
        const marker = { nativeThreadId: current.nativeThreadId, nativeCustodyId: current.nativeCustodyId,
          boundaryClosed: false, originalCustodyParked: retainedClosedParkedCustody(execution) }
        this.recoveryPreflightFailures.set(execution.executionId, marker)
        const failure = { ...this.describeFailure(error),
          stage: boundaryStarted ? 'native_recovery_preflight' : preparationStage,
          native_submission_started: false, recovery_required: true }
        await this.updateExecution(execution.executionId, { phase: 'unknown', failure: { ...failure, native_boundary_closed: false } })
        try {
          await boundary.stop()
          if (this.boundaries.get(execution.executionId) !== boundary) throw new Error('Failed recovery boundary binding changed during close')
          this.recentReplies.delete(execution.executionId)
          this.boundaries.delete(execution.executionId)
          this.boundAssignmentInstructions.delete(execution.executionId)
          marker.boundaryClosed = true
        } catch (closeError) {
          await this.updateExecution(execution.executionId, { failure: { ...failure, native_boundary_closed: false,
            close_error_class: closeError instanceof Error ? closeError.name : 'UnknownError' } })
          throw new AggregateError([error, closeError], 'Failed participant recovery retains unresolved native closure')
        }
        const retained = this.lookupExecution(execution.executionId)!
        const closed = retained.nativeCustodyId === null ? undefined : retained.closedNativeCustodies[retained.nativeCustodyId]
        const previouslyClosed = marker.originalCustodyParked && closed?.executionId === retained.executionId
          && closed.nativeThreadId === retained.nativeThreadId
          && retained.nativeThreadId === marker.nativeThreadId && retained.nativeCustodyId === marker.nativeCustodyId
          && retainedHelperCustodyClosed(retained) && nativeOutputCollections(retained).every(isCollectionSettled)
        await this.updateExecution(execution.executionId, { phase: previouslyClosed ? 'suspended' : 'unknown',
          failure: { ...failure, native_boundary_closed: true } })
        if (this.control?.blocked() || this.stopping || inert || ['stop', 'suspend'].includes(current.disposition)) return
        throw error
      }
      await this.updateExecution(execution.executionId, { phase: 'unknown', failure: this.describeFailure(error) })
      // Do not cancel or retry an unknown launch. Existing exact materialization
      // and a current suspend/stop disposition are reconciled by the next cycle.
      if (current.nativeThreadId !== null && (current.disposition === 'stop' || current.disposition === 'suspend' || this.control?.blocked() || this.stopping)) return
      throw error
    } finally { this.inertRecoveries.delete(execution.executionId) }
  }

  private derivedRequest(execution: ParticipantExecutionRecord): ManagedParticipantRequest {
    const base = { ...effectiveParticipantInstructions(execution.request, execution.role, this.config.repoRoot, this.config.projectId),
      allowInternalHelpers: true }
    return continuesResearch(execution) && execution.continuation.retainedGoal
      ? continuationRequest(base, execution.role, true) : base
  }

  private nativeRequest(execution: ParticipantExecutionRecord): ManagedParticipantRequest {
    const research = this.managesResearch(execution.role)
    if (research) {
      requireApeirosResearch(this.config)
      if (!continuesResearch(execution)) throw new Error('Apeiros research binding is missing or invalid. Native Goal continuation is retired.')
    }
    const boundAssignment = this.boundAssignmentInstructions.get(execution.executionId)
    if (boundAssignment === undefined && execution.request.allowInternalHelpers !== false && !execution.continuation?.retainedGoal) {
      if (research) requireApeirosTurn(execution.request)
      return execution.request
    }
    const assignment = boundAssignment ?? this.currentAssignmentInstructions(execution)
    if (boundAssignment === undefined) this.boundAssignmentInstructions.set(execution.executionId, assignment)
    const request = effectiveParticipantModelRequest(this.derivedRequest(execution), this.modelPolicyFor(execution.role,
      this.resolveFormalReviewMetadataSync(execution)?.targetIdentity ?? null), assignment)
    if (research) requireApeirosTurn(request)
    return request
  }

  private resumeExistingExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<void> {
    this.operatorParkReceipts.delete(execution.executionId)
    const existing = this.starts.get(execution.executionId) ?? this.nativeReleases.get(execution.executionId)
    if (existing) return existing
    if (this.boundaries.get(execution.executionId) !== boundary) return Promise.resolve()
    const resuming = Promise.resolve().then(async () => {
      if (this.directionBlocks(execution) || this.stopping || this.requireControl().blocked()) return
      const before = await boundary.readManagedParticipantState(text(execution.nativeThreadId, 'resume identity'))
      if (await this.recordNativeCompletion(execution, before)) return
      await boundary.resumeManagedParticipant(text(execution.nativeThreadId, 'resume identity'), this.nativeRequest(execution))
      this.observer?.observeOpening?.(execution, true)
      const actual = await boundary.readManagedParticipantState(execution.nativeThreadId!)
      if (await this.recordNativeCompletion(execution, actual)) return
      if (actual.mode === 'turn') return this.recordTurnActivation(execution, boundary, actual, true)
      if (actual.freshness === 'fresh' && actual.lifecycle === 'active' && ['active', 'blocked'].includes(actual.goal?.status ?? '')) {
        await this.updateExecution(execution.executionId, { phase: 'running', lastNativeState: operationalNativeReadback(actual) })
        await this.reportExecution(execution, 'running')
      } else await this.updateExecution(execution.executionId, { phase: 'unknown', lastNativeState: operationalNativeReadback(actual) })
    })
    this.starts.set(execution.executionId, resuming)
    void resuming.finally(() => { if (this.starts.get(execution.executionId) === resuming) this.starts.delete(execution.executionId) }).catch(() => undefined)
    return resuming
  }

  private async acknowledgeResearchTurn(id: string, pending: TurnSubmission, turnId: string): Promise<void> {
    const { text: _prompt, ...edge } = pending
    const opportunity = await this.state.updateExecution(id, stored => {
      const p = stored.turnProgress
      if (!p || !isDeepStrictEqual(p.pending, pending)) return
      p.last = { ...edge, turnId }
      delete p.pending
      delete p.reason
      delete p.authorizedResume
      p.state = 'starting'
      stored.updatedAt = new Date().toISOString()
      if (pending.event === 'interrupted') return {
        executionId: id, participantId: stored.participantId,
        responsibilityId: stored.assignmentId === null ? stored.responsibilityId : null,
      }
    })
    // Native turn/started can precede durable acknowledgement and see the
    // outstanding claim. Offer retained mail again after clearing it, through
    // normal address resolution, authority and original receipt checks.
    if (opportunity) void this.toolOwners?.inputOpportunity(opportunity).catch(error => this.fail(error))
  }

  private async withdrawUnsentTurn(id: string, pending: TurnSubmission, interrupted?: ManagedParticipantState): Promise<void> {
    await this.state.updateExecution(id, stored => {
      const p = stored.turnProgress
      if (!p || !isDeepStrictEqual(p.pending, pending) || stored.nativeCustodyId !== pending.custodyId) return
      delete p.pending
      if (pending.event === 'revision') p.revisionPending = true
      // A refused continuation of the last acknowledged, interrupted turn can
      // recur indefinitely after a crash. Preserve both the acknowledgement and
      // the actual read. Recheck on a native change or the quiet-thread probe,
      // without repeatedly publishing an identical intent every scheduler pass.
      if (interrupted && pending.event === 'interrupted' && p.last?.turnId === pending.predecessor
          && interrupted.latestTurn?.id === pending.predecessor && interrupted.latestTurn?.status === 'interrupted'
          && currentResearchBinding(stored, interrupted) && interrupted.lifecycle === 'active'
          && interrupted.activeTurnId === null && !interrupted.control?.held) {
        p.state = 'blocked'
        stored.phase = 'materialized'
        stored.lastNativeState = operationalNativeReadback(interrupted)
      } else p.state = 'draining'
      p.reason = 'predecessor_changed_before_submission'
      stored.updatedAt = new Date().toISOString()
    })
  }

  // A lost RPC response is not permission to repeat a turn. Require the
  // exact stored message ID and text on the original thread, even cold.
  private async reconcileResearchTurn(id: string, thread: string, boundary: ParticipantNativeExecution, pending: TurnSubmission): Promise<boolean> {
    let cursor: string | null = null
    const seen = new Set<string>()
    do {
      const page = await boundary.reconcileParticipantInput(thread, pending.deliveryId, cursor, undefined,
        { deliveryId: pending.deliveryId, text: pending.text })
      const result = page.result
      if (result.notSubmitted === true && result.state === 'unavailable' && result.deliveryId === pending.deliveryId
          && this.lookupExecution(id)?.nativeCustodyId === pending.custodyId) {
        await this.withdrawUnsentTurn(id, pending)
        return true
      }
      if (result.state === 'accepted' && result.deliveryId === pending.deliveryId && result.nativeTurnId
          && result.nativeTurnId !== pending.predecessor) {
        await this.acknowledgeResearchTurn(id, pending, result.nativeTurnId)
        return true
      }
      cursor = page.nextCursor
      if (cursor && seen.has(cursor)) break
      if (cursor) seen.add(cursor)
    } while (cursor && this.boundaries.get(id) === boundary
      && this.lookupExecution(id)?.turnProgress?.pending?.deliveryId === pending.deliveryId)
    return false
  }

  private boundResearchSuccession(e: ParticipantExecutionRecord): boolean {
    if (e.role !== 'researcher' || !e.assignmentId || !continuesResearch(e) || e.continuation.retainedGoal
        || e.request.initialInput?.deliveryId !== 'initial-' + e.executionId) return false
    const participant = this.row('participant', e.participantId).document
    const launch = this.row('launch', e.launchId).document
    return participant.launch_id === e.launchId && participant.execution_id === e.executionId
      && participant.native_thread_id === e.nativeThreadId && participant.assignment_id === e.assignmentId
      && participant.responsibility_id === this.currentResponsibility(e, participant) && launch.purpose === 'succession'
      && launch.state === 'materialized' && launch.target_kind === 'assignment'
      && launch.target_id === e.assignmentId && launch.participant_id === e.participantId
      && launch.execution_id === e.executionId && launch.dispatch_id === e.dispatchId && launch.native_thread_id === e.nativeThreadId
  }

  private commandRecipient(o: CommandObservation, boundary: ParticipantNativeExecution): boolean {
    const { executionId: id, participantId, nativeThreadId } = o.command
    const e = this.state.executionForPoll(id)
    if (!e || e.role !== 'researcher' || !continuesResearch(e) || e.participantId !== participantId || e.assignmentId !== o.assignmentId
        || e.nativeThreadId !== o.rootThreadId || e.nativeCustodyId !== o.rootCustodyId || e.closedNativeCustodies[o.rootCustodyId]
        || e.phase !== 'running' || e.pendingStoppedRecovery || this.closeoutAssignmentId !== null || !this.authorNoticeAllowed(e)
        || this.boundaries.get(id) !== boundary || this.parks.has(id) || this.nativeReleases.has(id)
        || this.helperRetirementsPending.has(id) || this.starts.has(id) || e.turnProgress?.state !== 'active'
        || e.turnProgress.pending || e.turnProgress.decision || e.turnProgress.delay || e.turnProgress.revisionPending) return false
    const member = nativeThreadId === o.rootThreadId ? e : e.nativeHelpers?.[nativeThreadId]
    if (!member || member.nativeCustodyId !== o.custodyId || member.closedNativeCustodies[o.custodyId]
        || ('parentThreadId' in member && member.parentThreadId !== o.rootThreadId)) return false
    const assignment = this.row('assignment', o.assignmentId).document
    const participant = this.row('participant', participantId).document
    return assignment.lifecycle === 'active' && assignment.current_holder_participant_id === participantId
      && participant.status === 'active' && participant.assignment_id === o.assignmentId
      && participant.execution_id === id && participant.native_thread_id === o.rootThreadId
  }

  private observeCommands(e: ParticipantExecutionRecord, boundary: ParticipantNativeExecution, state: ManagedParticipantState): void {
    if (e.role !== 'researcher' || !this.toolOwners) return
    const { ordinaryCommand, commandFeedback } = this.toolOwners
    if (!ordinaryCommand || !commandFeedback) return
    const id = e.executionId
    const due = this.commandFeedback.observe(e, state)
    if (!due.length || !currentResearchBinding(e, state)) return
    this.queue('ordinary-command:' + id, async () => {
      for (const watch of due) {
        const o = watch.observation
        try {
          if (o.rootThreadId !== o.command.nativeThreadId && e.nativeHelpers?.[o.command.nativeThreadId]?.nativeCustodyId !== o.custodyId
              && this.boundaries.get(id) === boundary && this.commandFeedback.current(watch) && this.authorNoticeAllowed(e)) {
            // A shell-only child may have no dynamic-tool registration or a
            // previous closed Session. Bind only by fresh native membership.
            await this.reconcileHelperCustody(id)
          }
          await this.commandFeedback.check(watch, () => this.commandRecipient(o, boundary),
            () => ordinaryCommand(o), async () => {
              const fresh = await boundary.readManagedParticipantState(o.rootThreadId)
              const current = this.state.executionForPoll(id)
              return current && currentResearchBinding(current, fresh) ? { execution: current, state: fresh } : null
            }, (turnId, current, observedMs) => commandFeedback(o, turnId, current, observedMs))
        } catch (error) {
          createLogger('rh_mission_host').error('rh_mission.command_feedback_unconfirmed', {
            execution_id: id, item_id: o.command.itemId, ...this.describeFailure(error) })
        }
      }
    })
  }

  private blockedResearcher(id: string) {
    const e = this.lookupExecution(id)
    const p = e?.turnProgress
    if (!e || e.role !== 'researcher' || !continuesResearch(e) || !e.assignmentId || !e.nativeThreadId || !e.nativeCustodyId
        || e.phase !== 'materialized' || e.disposition !== 'continue' || e.pendingStoppedRecovery || this.closeoutAssignmentId !== null
        || !this.authorNoticeAllowed(e) || !this.boundaries.has(id) || this.parks.has(id) || this.nativeReleases.has(id)
        || this.helperRetirementsPending.has(id) || this.recoveryPreflightFailures.has(id) || this.inertRecoveries.has(id)
        || p?.state !== 'blocked' || p.pending || p.decision || p.delay
        || nativeOutputCollections(e).some(collection => !isCollectionSettled(collection))) return null
    const assignment = this.row('assignment', e.assignmentId).document
    const participant = this.row('participant', e.participantId).document
    const responsibilityId = this.currentResponsibility(e, participant)
    if (assignment.lifecycle !== 'active' || assignment.current_holder_participant_id !== e.participantId
        || assignment.responsibility_id !== responsibilityId || participant.status !== 'active'
        || participant.assignment_id !== e.assignmentId || participant.responsibility_id !== responsibilityId
        || participant.execution_id !== id || participant.native_thread_id !== e.nativeThreadId) return null
    if (p.last) {
      if (p.revisionPending || !p.last.turnId || !p.last.deliveryId
          || p.last.scope !== turnScope(this.currentAssignmentInstructions(e))) return null
    } else {
      // An opening is part of native dispatch, not a Host continuation. Only
      // the effective holder of this exact materialized succession can be
      // stranded here after accepting the new direction. This is no grant
      // to resubmit the opening or resume an interrupted turn.
      if (!p.revisionPending || p.authorizedResume || p.reason !== 'no_qualified_predecessor'
          || !this.boundResearchSuccession(e)) return null
    }
    return { e, p, last: p.last, thread: e.nativeThreadId, custody: e.nativeCustodyId, assignmentId: e.assignmentId, responsibilityId }
  }

  /** The communication owner checks both ends again after resolving the
   * responsibility and before presenting a new or carried notice. */
  researchBlockCurrent(id: string, operationId: string, recipient?: ParticipantDeliveryTarget): boolean {
    const confirmed = this.researchBlocks.get(id)
    if (!confirmed || confirmed.operationId !== operationId || this.nativeChanged.has(id)) return false
    const source = this.blockedResearcher(id)
    if (!source || source.custody !== confirmed.custodyId || source.responsibilityId !== confirmed.responsibilityId) return false
    if (!recipient) return true
    const owner = this.lookupExecution(recipient.executionId)
    return !!owner && owner.assignmentId === null && (owner.role === 'role1' || owner.role === 'executive')
      && owner.responsibilityId === source.responsibilityId && owner.participantId === recipient.participantId
      && owner.nativeThreadId === recipient.nativeThreadId && this.boundaries.has(owner.executionId)
      && this.row('responsibility', owner.responsibilityId).document.current_holder_participant_id === owner.participantId
      && this.authorNoticeAllowed(owner) && !owner.pendingStoppedRecovery && !owner.turnProgress?.pending
      && (owner.phase === 'running' || owner.phase === 'materialized')
      && !['blocked', 'uncertain', 'cooldown'].includes(owner.turnProgress?.state ?? '')
  }

  private checkResearchBlock(id: string, boundary: ParticipantNativeExecution, observed: ManagedParticipantState): void {
    const source = this.blockedResearcher(id)
    if (!source || !observed.latestTurn) return
    const { last, p } = source
    const { status, id: turnId } = observed.latestTurn
    if (!turnId) return
    if (status === 'failed') {
      if (!last || p.reason !== 'no_qualified_predecessor' || turnId !== last.turnId) return
    } else if (status === 'interrupted') {
      if (last && !(p.reason === 'previously_continued_predecessor' && turnId === last.predecessor)
          && !(p.reason === 'predecessor_changed_before_submission' && turnId === last.turnId)) return
    } else return
    const settled = (current: ParticipantExecutionRecord, state: ManagedParticipantState) =>
      currentResearchBinding(current, state) && state.lifecycle === 'active' && state.control?.held === false
      && !state.unsubmittedInitialTurnSha256 && state.readErrors.length === 0 && state.latestTurn?.id === turnId && state.latestTurn.status === status
      && !state.latestTurn.quotaFailure && !state.latestTurn.incompleteOutputFailure && !state.control.samplingFailure
      && state.control.familyAdmittedTools === 0 && state.control.familyActiveOwnerOperations === 0
      && state.control.familyActiveInference === 0 && state.control.familyWaitingInference === 0
      && drainedResearchWork(current, state)
    if (!settled(source.e, observed)) return
    // A racing start may have invalidated the pre-admission read, especially
    // when the continuation was refused. Check again without starting a turn.
    this.queue('research-block:' + id, async () => {
      try {
        const actual = await boundary.readManagedParticipantState(source.thread)
        const current = this.blockedResearcher(id)
        if (!current || this.boundaries.get(id) !== boundary || this.nativeChanged.has(id)
            || current.custody !== source.custody || !isDeepStrictEqual(current.p, p) || !settled(current.e, actual)) return
        // Custody changes on restart and responsibility succession do not
        // change the original failed turn or its communication identity.
        const origin = last ? { deliveryId: last.deliveryId } : { launchId: current.e.launchId }
        // Moving the assignment to a different responsibility changes the
        // recipient. Reuse the old identity for an unchanged address only.
        const { responsibilityId } = current
        const operationId = participantDigest({ mission: this.config.missionId, execution: id, thread: current.thread,
          assignment: current.assignmentId, ...origin, turn: turnId,
          ...(responsibilityId === current.e.responsibilityId ? {} : { responsibilityId }) })
        this.researchBlocks.set(id, { operationId, custodyId: current.custody, responsibilityId })
        await this.requireTools().researchBlock({ operationId, executionId: id, participantId: current.e.participantId,
          assignmentId: current.assignmentId, responsibilityId, turnId, ...origin, status })
      } catch (error) {
        createLogger('rh_mission_host').error('rh_mission.research_block_notice_unconfirmed', {
          execution_id: id, ...this.describeFailure(error) })
      }
    })
  }

  /** An ordinary final ends a turn. Only a researcher can park for input.
   * Leaders direct research continuously while their appointment is active. */
  private async researchTurn(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution,
    actual: ManagedParticipantState, resumed: boolean): Promise<void> {
    const { executionId: id, nativeThreadId: thread, nativeCustodyId: custodyId } = execution
    if (!thread || !custodyId) throw new Error('Continuing root lacks physical identity')
    this.researchBlocks.delete(id)
    const current = () => this.lookupExecution(id)!
    const eligible = (e: ParticipantExecutionRecord) => continuesResearch(e) && this.authorNoticeAllowed(e)
      && this.boundaries.get(id) === boundary && e.nativeThreadId === thread && e.nativeCustodyId === custodyId
      && !e.pendingStoppedRecovery && !this.nativeReleases.has(id) && !this.parks.has(id)
      && !this.inertRecoveries.has(id) && !this.helperRetirementsPending.has(id)
      && !['completed', 'retiring', 'execution_custody', 'retired', 'failed'].includes(e.phase)
    let e = current()
    // A cold park may interrupt the preparatory opening. It has no `last`
    // continuation receipt. Save the exact native resume edge while we have
    // positive evidence of it. Preparation itself never starts a new turn.
    const resumeEdge = actual.latestTurn
    if (resumed && this.disposition(e) === 'prepare' && resumeEdge?.id
        && (resumeEdge.status === 'interrupted' || (resumeEdge.status === 'failed' && resumeEdge.quotaFailure))) {
      const canRetain = (v: ParticipantExecutionRecord) => this.boundaries.get(id) === boundary
        && !this.stopping && !this.closing && !this.requireControl().blocked() && !this.directionBlocks(v)
        && !this.parks.has(id) && !this.nativeReleases.has(id) && !this.inertRecoveries.has(id)
        && !v.pendingStoppedRecovery && this.disposition(v) === 'prepare' && this.boundResearchSuccession(v)
        && v.nativeThreadId === thread && v.nativeCustodyId === custodyId && currentResearchBinding(v, actual)
        && actual.lifecycle === 'active' && actual.control?.held === false && actual.activeTurnId === null
        && !actual.unsubmittedInitialTurnSha256 && !actual.uncertainInputs.length && !actual.readErrors.length
        && v.turnProgress?.state === 'starting' && !v.turnProgress.last && !v.turnProgress.pending
        && !v.turnProgress.decision && !v.turnProgress.revisionPending && !v.turnProgress.delay
        && (!v.turnProgress.authorizedResume || v.turnProgress.authorizedResume === resumeEdge.id)
      if (canRetain(e)) await this.updateExecution(id, { turnProgress: { ...e.turnProgress!, authorizedResume: resumeEdge.id } }, canRetain)
      return
    }
    if (!eligible(e)) return
    const scope = () => turnScope(this.currentAssignmentInstructions(e))
    const bindingMatches = (state: ManagedParticipantState) => currentResearchBinding(e, state)
      && state.lifecycle === 'active' && !state.control?.held

    // Compare again at publication. A decision, direction or pause can
    // arrive during every await here.
    const mark = async (progress: TurnProgress) => {
      const phase = progress.state === 'active' ? 'running' : 'materialized'
      // A live turn can emit many helper or tool notifications. Its changing
      // counters belong to observation, not a new durable scheduler decision.
      // Parking, drain and closure still obtain their own complete readbacks.
      if (progress.state === 'active' && actual.activeTurnId && e.lastNativeState?.activeTurnId === actual.activeTurnId
          && e.phase === phase && e.failure === null && e.lastNativeState?.freshness === 'fresh'
          && (e.lastNativeState.control as JsonObject | undefined)?.custodyId === custodyId
          && !this.deferredRunningReports.has(id) && isDeepStrictEqual(e.turnProgress, progress)) return
      const read = operationalNativeReadback(actual)
      if (e.phase !== phase || !isDeepStrictEqual(e.turnProgress, progress)
          || !e.lastNativeState || !isDeepStrictEqual(withoutNativeReadTime(e.lastNativeState), withoutNativeReadTime(read))) {
        await this.updateExecution(id, { phase, turnProgress: progress, lastNativeState: read, failure: null },
          stored => eligible(stored) && isDeepStrictEqual(stored.turnProgress, e.turnProgress))
      }
      if (phase === 'running' && (e.phase !== 'running' || this.deferredRunningReports.has(id))) await this.reportExecution(current(), 'running')
      if (progress.state === 'blocked' && e.role === 'researcher') this.checkResearchBlock(id, boundary, actual)
    }
    if (!bindingMatches(actual)) {
      if (actual.freshness !== 'fresh') await mark({ ...e.turnProgress, state: 'draining', reason: 'awaiting_current_native_read' })
      else if (!actual.control?.held) await mark({ ...e.turnProgress, state: 'blocked', reason: 'native_binding_not_qualified' })
      return
    }

    if (e.turnProgress?.pending) {
      if (!await this.reconcileResearchTurn(id, thread, boundary, e.turnProgress.pending)) {
        await mark({ ...e.turnProgress, state: 'uncertain', reason: 'native_turn_unconfirmed' })
        return
      }
      actual = await boundary.readManagedParticipantState(thread)
      e = current()
      if (!eligible(e) || !bindingMatches(actual)) return
    }
    const family = this.familyActivity(boundary, custodyId)
    const sample = family.observe(actual)
    if (sample?.changed) createLogger('rh_mission_host').info('rh_mission.helper_activity', {
      mission_id: this.config.missionId, execution_id: id, native_thread_id: thread,
      native_custody_id: custodyId, ...sample.report,
    })
    const progress: TurnProgress = { ...e.turnProgress, state: 'starting' }
    delete progress.reason
    const previous = actual.latestTurn
    const turnId = actual.activeTurnId ?? previous?.id
    // Only a pre-upgrade researcher finish can still be attached. It has no
    // force on another turn, a revised assignment or an active appointment.
    if (progress.decision && (e.role !== 'researcher' || progress.decision.turnId !== turnId
        || progress.decision.scope !== scope() || progress.revisionPending)) delete progress.decision
    if (actual.uncertainInputs.length) return mark({ ...progress, state: 'uncertain', reason: 'unresolved_owner_input' })
    if (progress.authorizedResume !== turnId || actual.activeTurnId) delete progress.authorizedResume
    if (resumed && !actual.activeTurnId && (previous?.status === 'interrupted' || previous?.quotaFailure)) progress.authorizedResume = previous.id
    if (actual.activeTurnId) return mark({ ...progress, state: 'active' })
    // A refused tool never ran. Its counter persists after release and cannot drain.
    // An opening without a native predecessor still needs a pristine session.
    // A helper capture has an immutable observation ID and no root turn binding.
    // Keep the full pending count for recovery, retirement and shutdown.
    const capturesOnly = previous?.status === 'completed' && !progress.decision && !progress.revisionPending
      && actual.pendingOwnerOperations === actual.pendingHelperCaptures
    if ((actual.pendingOwnerOperations && !capturesOnly) || actual.control!.activeOwnerOperations || actual.control!.admittedTools
        || actual.control!.activeInference || actual.control!.waitingInference || (!previous && actual.control!.blockedTools)
        || previous?.status === 'inProgress') return mark({ ...progress, state: 'draining', reason: 'awaiting_idle_root' })

    let event: TurnEvent
    if (previous?.status === 'completed') {
      delete progress.delay
      if (progress.decision) {
        if (!drainedResearchWork(e, actual)) return mark({ ...progress, state: 'draining', reason: 'decision_awaits_settled_work' })
        // A pre-upgrade finish that never settled cannot retire the worker.
        // Preserve the original operation receipt and proceed on this thread.
        delete progress.decision
      }
      event = progress.revisionPending ? 'revision' : e.continuation?.retainedGoal && !progress.last ? 'transition' : 'next'
    } else if (!previous && e.continuation?.retainedGoal && !progress.last && !actual.unsubmittedInitialTurnSha256) {
      event = 'transition'
    } else if (previous?.status === 'interrupted' && (resumed || progress.authorizedResume === previous.id)) {
      event = 'interrupted'
    } else if (previous?.status === 'failed' && previous.quotaFailure) {
      if (!resumed && progress.authorizedResume !== previous.id) return mark({ ...progress, state: 'blocked', reason: 'awaiting_quota_resume' })
      event = 'quota'
    } else if (previous?.status === 'failed' && previous.incompleteOutputFailure) {
      event = 'incomplete'
    } else {
      const delay = samplingDelay(e, actual, Date.now())
      if (!delay) return mark({ ...progress, state: 'blocked', reason: 'no_qualified_predecessor' })
      progress.delay = delay
      if (Date.now() < delay.retryAt) return mark({ ...progress, state: 'cooldown' })
      event = 'retry'
    }
    const pending = turnSubmission(e, previous?.id ?? null, event, scope())
    const reminder = event === 'next' && sample ? family.reminder(pending.scope, pending.predecessor, sample.pending) : undefined
    // Only a fresh, not-yet-admitted ordinary successor can carry the
    // reminder. The original delivery ID and saved text remain authoritative.
    if (event === 'next' && previous && progress.last?.event === 'next'
        && progress.last.turnId === previous.id && progress.last.scope === pending.scope) {
      const recent = this.recentReplies.get(id)
      if (continuingRole(e.role) && recent?.repliesOnly(previous.id, pending.text)) {
        pending.text += repeatedReplyHint(e.role)
      } else if (recent?.matches(previous.id, pending.text)) {
        pending.text += ' Your last two observed replies were identical. Recheck the current assignment and any outstanding work before responding. If blocked, communicate the specific need to its owner.'
      }
    }
    if (reminder) pending.text += reminder
    // Only the changing observations below are equivalent for repetition.
    // A corrective hint or reminder changes the request and breaks the streak.
    const ordinaryText = pending.text
    const attention = event === 'next' ? this.executiveCoverage.attention(e) : undefined
    if (attention) pending.text += attention.text
    if (event === 'next' && e.role === 'role1') {
      const view = this.missionObservation(e)
      if (view) pending.text += ' Mission observation. ' + JSON.stringify(view)
    }
    if (pending.deliveryId === progress.last?.deliveryId) {
      return mark({ ...progress, state: 'blocked', reason: 'previously_continued_predecessor' })
    }
    let admitted = false
    const admit = async () => {
      if (!eligible(current()) || scope() !== pending.scope) return false
      try {
        const control = this.requireControl()
        const reserve = () => this.state.updateExecution(id, stored => {
          if (!eligible(stored) || scope() !== pending.scope || stored.turnProgress?.pending
              || !isDeepStrictEqual(stored.turnProgress, e.turnProgress)) return false
          const next: TurnProgress = { ...progress, state: 'starting', pending }
          delete next.decision
          delete next.revisionPending
          stored.turnProgress = next
          stored.updatedAt = new Date().toISOString()
          return true
        })
        admitted = await (control.admitTurn ? control.admitTurn(reserve) : control.admit(reserve))
        if (admitted && reminder) family.reminderAdmitted()
        if (admitted && event === 'next' && e.role !== 'researcher') {
          this.recentReplies.get(id)?.admittedObservation(pending.text, ordinaryText, pending.scope)
        }
        return admitted
      } catch (error) {
        if (error instanceof ParticipantAdmissionDeniedError) return false
        throw error
      }
    }
    const delay = progress.delay
    const prior = delay && delay.custodyId !== custodyId && event === 'retry'
      ? { priorSamplingCustodyId: delay.custodyId, priorSamplingFailure: { kind: delay.kind, httpStatus: delay.httpStatus } } : {}
    const present = () => boundary.presentParticipantInput(thread, { deliveryId: pending.deliveryId, text: pending.text },
      !previous || previous.status === 'completed'
        ? { afterCompletedTurn: { turnId: pending.predecessor, custodyId, admit } }
        : { afterInterruptedTurn: { turnId: previous.id, custodyId, admit, ...prior,
          ...(event === 'quota' ? { quotaFailure: true as const } : event === 'incomplete' ? { incompleteOutputFailure: true as const }
            : event === 'retry' ? { samplingFailure: true as const } : {}) } })
    if (event === 'interrupted') this.interruptedStarts.set(id, pending)
    let outcome: Awaited<ReturnType<typeof present>>
    try { outcome = await present() }
    finally { if (this.interruptedStarts.get(id) === pending) this.interruptedStarts.delete(id) }
    if (!admitted) {
      // A message, hold or native wake may have won the race before admission.
      if (eligible(current())) await mark({ ...progress, state: 'draining', reason: 'rechecking_native_predecessor' })
      return
    }
    if (outcome.notSubmitted === true && outcome.state === 'unavailable' && outcome.deliveryId === pending.deliveryId) {
      await this.withdrawUnsentTurn(id, pending, actual)
      if (e.role === 'researcher' && pending.event === 'interrupted') this.checkResearchBlock(id, boundary, actual)
      return
    }
    if (outcome.state === 'accepted' && outcome.deliveryId === pending.deliveryId
        && outcome.nativeTurnId && outcome.nativeTurnId !== previous?.id) {
      await this.acknowledgeResearchTurn(id, pending, outcome.nativeTurnId)
    } else if (!await this.reconcileResearchTurn(id, thread, boundary, pending)) {
      e = current()
      if (e.turnProgress?.pending) await mark({ ...e.turnProgress, state: 'uncertain', reason: 'native_turn_unconfirmed' })
      return
    }
    attention?.presented()
    // One edge per scheduler pass. Even a turn that completed before the
    // native acknowledgement will be reconsidered on its own observation.
    e = current()
    if (!eligible(e)) return
    actual = await boundary.readManagedParticipantState(thread)
    if (bindingMatches(actual) && actual.activeTurnId) {
      await mark({ ...e.turnProgress, state: 'active' })
    } else {
      this.nativeChanged.add(id)
      this.wake()
    }
  }

  /** A released bounded assignment has no native scheduler to continue a turn
   * interrupted by its owner, terminated by an exhausted account, or ended
   * with an incomplete max_output_tokens response. */
  private async recordTurnActivation(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution,
    actual: ManagedParticipantState, resumed: boolean): Promise<void> {
    if (continuesResearch(execution)) return this.researchTurn(execution, boundary, actual, resumed)
    const binding = this.binding(execution)
    const custodyId = execution.nativeCustodyId
    const current = () => this.lookupExecution(execution.executionId)!
    const eligible = () => {
      const now = current()
      return this.boundaries.get(now.executionId) === boundary && now.nativeThreadId === binding.nativeThreadId
        && now.nativeCustodyId === custodyId && !this.stopping && !this.closing && !this.requireControl().blocked()
        && !this.directionBlocks(now) && !this.calculationRegistrationHolds.has(now.executionId)
        && this.disposition(now) === 'continue'
    }
    const previous = actual.latestTurn
    const quotaFailure = previous?.status === 'failed' && previous.quotaFailure === true
      && execution.assignmentId !== null && actual.pendingOwnerOperations === 0 && actual.control?.activeOwnerOperations === 0
    const incompleteOutputFailure = !quotaFailure && previous?.status === 'failed' && previous.incompleteOutputFailure === true
      && execution.assignmentId !== null && actual.pendingOwnerOperations === 0 && actual.control?.activeOwnerOperations === 0
    if (resumed && custodyId && actual.mode === 'turn' && actual.threadId === binding.nativeThreadId
        && actual.executionId === binding.executionId && actual.freshness === 'fresh' && actual.lifecycle === 'active'
        && actual.control?.custodyId === custodyId && !actual.control.held && !actual.control.unsupportedReason && !actual.uncertainInputs.length
        && actual.activeTurnId === null && previous && (previous.status === 'interrupted' || quotaFailure || incompleteOutputFailure) && eligible()) {
      const kind = quotaFailure ? 'continue_quota_failed_turn'
        : incompleteOutputFailure ? 'continue_incomplete_output_turn'
          : 'continue_interrupted_turn'
      const id = operationId(execution.executionId, kind + ':' + previous.id)
      const request = (quotaFailure || incompleteOutputFailure)
        ? { kind, failed_turn_id: previous.id, assignment_id: execution.assignmentId }
        : { kind, interrupted_turn_id: previous.id, assignment_id: execution.assignmentId }
      let pending = false
      const continuation = quotaFailure
        ? 'The account reached its usage limit during your previous turn. Continue your existing assignment on this thread. For any previous submission, look up the outcome by its original operation ID and reconcile any uncertain outcome before submitting further work. If the work is complete, report its existing result and finish.'
        : incompleteOutputFailure
          ? 'Your previous turn ended with an incomplete response (max_output_tokens). Continue your existing assignment on this thread. For any previous submission, look up the outcome by its original operation ID and reconcile any uncertain outcome before submitting further work. If the work is already complete, report its existing result concisely and finish.'
          : 'Your previous turn was interrupted. Continue the unfinished work of your current assignment from this thread. Check the original outcome of any pending submission. If the work is already complete, report its existing result and finish.'
      let outcome = await boundary.presentParticipantInput(binding.nativeThreadId, { deliveryId: id, text: continuation }, {
        afterInterruptedTurn: {
          turnId: previous.id, custodyId,
          ...(quotaFailure ? { quotaFailure: true } : incompleteOutputFailure ? { incompleteOutputFailure: true } : {}),
          admit: async () => {
            if (!eligible()) return false
            try {
              const admission = await this.requireControl().admit(() => eligible() ? this.operations.begin(id, binding, request) : Promise.resolve(null))
              pending = admission?.state === 'pending'
              return admission?.state === 'new'
            } catch (error) {
              if (error instanceof ParticipantAdmissionDeniedError) return false
              throw error
            }
          },
        },
      })
      if (pending || outcome.state === 'uncertain') {
        let cursor: string | null = null
        do {
          const page = await boundary.reconcileParticipantInput(binding.nativeThreadId, id, cursor)
          outcome = page.result
          cursor = page.nextCursor
        } while (cursor && outcome.state !== 'accepted')
      }
      if (outcome.state === 'accepted' && outcome.nativeTurnId && outcome.nativeTurnId !== previous.id) {
        await this.operations.complete(id, binding, request, { continued_turn_id: outcome.nativeTurnId })
        if (incompleteOutputFailure) {
          let continued = this.liveIncompleteOutputContinued.get(execution.executionId)
          if (!continued) {
            continued = new Set()
            this.liveIncompleteOutputContinued.set(execution.executionId, continued)
          }
          continued.add(previous.id)
        }
      }
      actual = await boundary.readManagedParticipantState(binding.nativeThreadId)
      if (await this.recordNativeCompletion(current(), actual)) return
    }
    if (!eligible()) return
    const running = actual.freshness === 'fresh' && actual.lifecycle === 'active' && actual.control?.held === false
      && actual.threadId === binding.nativeThreadId && actual.executionId === binding.executionId && actual.control.custodyId === custodyId
      && actual.activeTurnId !== null
    const readback = operationalNativeReadback(actual)
    if (actual.freshness === 'partial' && actual.control === null) readback.releasedTurnCustodyId = custodyId
    await this.updateExecution(execution.executionId, { phase: running ? 'running' : 'unknown',
      lastNativeState: readback, failure: running || actual.freshness !== 'fresh' ? null
        : { reason: 'native_turn_not_active_after_release' } })
    if (running) await this.reportExecution(current(), 'running')
  }

  private authenticated(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): ParticipantExecutionRecord {
    const execution = this.lookupExecution(executionId)
    const internalHelper = context.internalHelper === true && context.depth > 0
      && context.parentThreadId !== null && context.callerThreadId !== context.rootThreadId
    if (!execution || execution.nativeThreadId === null || (!internalHelper && call.threadId !== execution.nativeThreadId) ||
        context.rootThreadId !== execution.nativeThreadId || context.callerThreadId !== call.threadId ||
        context.turnId !== call.turnId || (!internalHelper && (context.parentThreadId !== null || context.depth !== 0)) ||
        (context as GoalEpochOperationContext & { executionId?: string }).executionId !== executionId) {
      throw new Error('Dynamic caller is not the exact Host-authenticated participant execution')
    }
    return execution
  }

  /** Preserve an original submission whose ordered handler never started. */
  private async parkedSubmission(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext,
    event: ManagedToolParkEvent): Promise<DynamicToolCallResult | null> {
    const execution = this.authenticated(executionId, call, context)
    const selection = stoppedSubmission(call, execution, this.missionProjection(execution.role).operationGuides)
    if (selection === null || call.threadId !== execution.nativeThreadId) return null
    const completedRootTurn = event.pauseId === null
    if (completedRootTurn && (!this.authorNoticeAllowed(execution) || call.tool !== 'rh_mission' ||
        !['interpret_material', 'record_candidate', 'record_context', 'record_strategy'].includes(selection))) return null
    const recipient = this.binding(execution)
    const id = operationId(executionId, call.callId)
    const position = event.argumentsPosition
    let read: JsonObject
    if (!completedRootTurn && execution.role !== 'closeout' && position) {
      read = { tool: 'rh_mission_inspect', arguments: { operation: 'content', target: { kind: 'participant', id: recipient.participantId },
        execution_id: executionId, incarnation: position.incarnation, revision: position.sequence,
        content_id: createHash('sha256').update(position.contentKey).digest('hex') } }
    } else {
      // A completed turn can outlive observer retention. Keep its private original on the same terms as closeout and missing observer coverage.
      const page = await this.pages.retain({ tool: call.tool, arguments: scrubObservationValue(call.arguments).value },
        recipient, (completedRootTurn ? 'completed-turn-input:' : 'planned-park-input:') + id)
      read = { tool: 'rh_mission_page', arguments: { handle: page.handle, offset: 0 } }
    }
    const followup = selection === 'send'
      ? 'If the message still applies, keep the same message operation_id, target and content. Its communication owner deduplicates an earlier matching send.'
      : selection === 'resolve_grant' ? 'Check the current assignment and personal grant before deciding whether this request is still needed.'
        : 'Compare with current work before deciding whether to submit again.'
    const body = `Your ${call.tool} ${selection} submission from turn ${call.turnId}, call ${call.callId}, stopped before its handler ran. Read your original arguments. ${followup}`
    await this.requireTools().queueStoppedScientificCall({ recipient, operationId: id, body, references: [read],
      ...(completedRootTurn ? { completedRootTurn: true } : {}) })
    // The next turn can already be working by the time the old filing reaches the queue head.
    if (completedRootTurn) void this.requireTools().inputOpportunity({ executionId, participantId: recipient.participantId, responsibilityId: null })
      .catch(() => this.unconfirmedAuthorNotice(executionId, recipient.nativeThreadId))
    return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({
      status: 'not_executed', dispatch_state: 'not_started',
      reason: completedRootTurn ? 'root_turn_completed_before_dispatch' : 'planned_pause_before_dispatch',
      ...(completedRootTurn ? {} : { pause_operation_id: event.pauseId }), thread_id: call.threadId, turn_id: call.turnId, call_id: call.callId,
      notice_delivery: 'queued_for_original_author', original_arguments_read: read,
    }) }] }
  }

  private async preflightSubmission(executionId: string, role: ParticipantRole, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult | null> {
    if (role === 'closeout' || (call.tool !== 'rh_mission' && call.tool !== 'rh_mission_calculation')) return null
    const held = () => context.signal.aborted || this.stopping || this.closing || this.requireControl().blocked()
    if (held()) return null
    if (call.tool === 'rh_mission_calculation') {
      const issue = calculationReadFieldError(call.arguments)
      return issue ? this.retainPreflightRefusal(executionId, call, context, issue) : null
    }
    let request: ReturnType<typeof modelMissionCall>
    try { request = modelMissionCall(call.arguments) } catch { return null }
    if (request.operation !== 'record_candidate' && request.operation !== 'interpret_material') return null
    const timings = this.observer ? new ParticipantTimings() : undefined
    if (timings) this.preflightTimings.set(call, timings)
    try {
      await timeParticipantStage(timings, 'preflight_validation', () => this.bridge.validateSemanticRequest({
        schema_version: this.missionProjection(role).semanticRequestSchemaVersion, ...request }, context.signal, true))
    } catch (error) {
      if (held() || !(error instanceof MissionBridgeError) || error.commandDiagnostic?.action !== 'validate_semantic_request' ||
          error.exitCode !== 1 || error.terminationSignal !== null || error.processDiagnostic.responseError !== null ||
          error.ownerErrors.length !== 1) return null
      const [issue] = error.ownerErrors
      if (!issue || typeof issue !== 'object' || Array.isArray(issue)) return null
      const { code, location } = issue as JsonObject
      if (code !== 'mission_operation_request_invalid' || typeof location !== 'string' || !location.length) return null
      return this.retainPreflightRefusal(executionId, call, context, error)
    }
    return null
  }

  private async retainPreflightRefusal(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext,
    error: MissionBridgeError | CalculationReadFieldError): Promise<DynamicToolCallResult | null> {
    const execution = this.authenticated(executionId, call, context)
    if (this.directionBlocks(execution) || (context.internalHelper && execution.nativeHelpers?.[call.threadId]?.parentThreadId !== context.parentThreadId)) return null
    // Normal tool custody retains the exact caller, request and rejection.
    // Pending and successful originals must still resolve on the ordered lane.
    const refusal = { execution, error, retained: false }
    const result = await this.tool(executionId, call, context, refusal)
    return refusal.retained ? result : null
  }

  private prepareHelperTool(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult | null> | null {
    const execution = this.authenticated(executionId, call, context)
    const member = execution.nativeHelpers?.[call.threadId]
    if (!context.internalHelper || helperRequiresParent(call)) return null
    const original = this.helperToolSessions.get(context)
    if (member && execution.nativeCustodyId && member.parentThreadId === context.parentThreadId &&
        !member.closedNativeCustodies[member.nativeCustodyId] &&
        (context.rootCustodyId ?? original?.root) === execution.nativeCustodyId &&
        (context.helperCustodyId ?? original?.helper) === member.nativeCustodyId) {
      this.helperToolSessions.set(context, { root: execution.nativeCustodyId, helper: member.nativeCustodyId })
      return null
    }
    return this.confirmHelperTool(execution, call, context)
  }

  private async confirmHelperTool(execution: ParticipantExecutionRecord, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult | null> {
    const root = execution.nativeThreadId, custody = execution.nativeCustodyId
    const boundary = this.boundaryForExecution(execution.executionId)
    const unavailable = (reason: string) => undeliveredManagedHelperTool(call, reason)
    if (!root || !custody || !boundary?.readManagedHelperMembership) return unavailable('helper_membership_unavailable')
    if (context.rootCustodyId && context.rootCustodyId !== custody) throw new GoalEpochMissionConsistencyError('Native helper root custody changed')
    const attempts = 3
    const signal = AbortSignal.any([context.signal, AbortSignal.timeout(attempts * this.config.pollIntervalMs)])
    for (let attempt = 0; attempt < attempts; attempt++) {
      if (attempt > 0) {
        try { await delay(this.config.pollIntervalMs, undefined, { signal }) }
        catch (error) { if (!signal.aborted) throw error }
      }
      if (context.signal.aborted) return unavailable('helper_no_longer_active')
      if (this.stopping || this.closing || this.control?.blocked()) return unavailable('participant_held_before_dispatch')
      if (signal.aborted) break
      const current = this.lookupExecution(execution.executionId)
      if (this.boundaryForExecution(execution.executionId) !== boundary || !current || current.nativeThreadId !== root || current.nativeCustodyId !== custody) {
        throw new GoalEpochMissionConsistencyError('Native helper root custody changed')
      }
      const family = await boundary.readManagedHelperMembership(root, signal)
      if (!family) continue
      if (family.executionId !== execution.executionId || family.custodyId !== custody) {
        throw new GoalEpochMissionConsistencyError('Native helper membership belongs to a different family')
      }
      if (family.helpersCoverage !== 'current_family_incarnation' || !family.helperMembers) continue
      const member = family.helperMembers.find(item => item.threadId === call.threadId)
      if (!member) continue
      if (member.parentThreadId !== context.parentThreadId) throw new GoalEpochMissionConsistencyError('Native helper has no retained exact parent custody')
      if (member.closed) return unavailable('helper_session_ended')
      if (family.held) return unavailable('participant_held_before_dispatch')
      if (context.signal.aborted) return unavailable('helper_no_longer_active')
      if (context.helperCustodyId && context.helperCustodyId !== member.custodyId) {
        if (current.nativeHelpers?.[call.threadId]?.closedNativeCustodies[context.helperCustodyId]) return unavailable('helper_session_ended')
        throw new GoalEpochMissionConsistencyError('Native helper Session custody changed')
      }
      this.requireRetainedHelperCoverage(current, family.helperMembers)
      await this.state.reconcileNativeHelpers({ executionId: execution.executionId, rootNativeThreadId: root,
        rootCustodyId: custody, members: family.helperMembers })
      this.helperToolSessions.set(context, { root: custody, helper: member.custodyId })
      return null
    }
    return unavailable(context.signal.aborted ? 'helper_no_longer_active' : 'helper_membership_unavailable')
  }

  private async tool(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext,
    preflight?: ParticipantPreflightRefusal): Promise<DynamicToolCallResult> {
    const execution = preflight?.execution ?? this.authenticated(executionId, call, context)
    if (!timedParticipantTool(call.tool)) return this.dispatchTool(execution, call, context, preflight)
    const complete = this.toolActivity.begin(call)
    const timings = this.observer ? this.preflightTimings.get(call) ?? new ParticipantTimings() : undefined
    this.preflightTimings.delete(call)
    let success = false
    try {
      const result = await timeParticipantStage(timings, 'host_total', () => this.dispatchTool(execution, call, context, preflight, timings))
      success = result.success
      return result
    } finally {
      complete(success)
      if (this.observer) timings?.publish(this.observer, executionId, call, context)
    }
  }

  private async dispatchTool(execution: ParticipantExecutionRecord, call: DynamicToolCall, context: GoalEpochOperationContext,
    preflight?: ParticipantPreflightRefusal, timings?: ParticipantTimings): Promise<DynamicToolCallResult> {
    const executionId = execution.executionId
    const binding = this.binding(execution)
    const helper = context.internalHelper === true
    const recipient = helper ? { ...binding, nativeThreadId: call.threadId } : binding
    const originalId = participantToolId(executionId, context.rootThreadId, call.threadId, call.callId)
    const originalRequest = { tool: call.tool, arguments: call.arguments,
      ...(helper ? { native_actor: { root_thread_id: context.rootThreadId, parent_thread_id: context.parentThreadId,
        thread_id: call.threadId, turn_id: call.turnId, call_id: call.callId } } : {}) }
    const argumentsObject = call.arguments !== null && typeof call.arguments === 'object' && !Array.isArray(call.arguments)
      ? call.arguments as JsonObject : {}
    if (helper) {
      if (helperRequiresParent(call)) return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'error',
        error: { code: 'parent_participant_action_required', message: 'Continuing organization changes and independent formal review or Admission remain with the authenticated parent participant. Native helpers can contribute ordinary work within its current permissions.' } }) }] }
      const member = this.lookupExecution(executionId)?.nativeHelpers?.[call.threadId]
      if (!member) return undeliveredManagedHelperTool(call, 'helper_membership_unavailable')
      if (member.parentThreadId !== context.parentThreadId) throw new GoalEpochMissionConsistencyError('Native helper has no retained exact parent custody')
      const admitted = this.helperToolSessions.get(context)
      if (admitted && admitted.root !== execution.nativeCustodyId) throw new GoalEpochMissionConsistencyError('Native helper root custody changed')
      if (member.closedNativeCustodies[admitted?.helper ?? member.nativeCustodyId]) return undeliveredManagedHelperTool(call, 'helper_session_ended')
      if (admitted && admitted.helper !== member.nativeCustodyId) throw new GoalEpochMissionConsistencyError('Native helper Session custody changed')
      this.helperInputOpportunity({ executionId, rootThreadId: context.rootThreadId, parentThreadId: member.parentThreadId,
        threadId: call.threadId, turnId: call.turnId }, execution.participantId)
    }
    const messageRequest = call.tool === 'rh_mission_message' ? participantMessageRequest(argumentsObject) : argumentsObject
    if (!messageRequest) {
      return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'rejected',
        error: { code: 'participant_message_selector_conflict', message: 'Use one message operation. When both mode and operation are supplied they must agree.' } }) }] }
    }
    const isPeerDiscussCall = call.tool === PEER_DISCUSS_TOOL_NAME
      || (call.tool === 'rh_mission_organization' && String(argumentsObject.operation) === PEER_DISCUSS_ORGANIZATION_OPERATION)
    const pageRead = call.tool === 'rh_mission_page' || call.tool === 'rh_mission_research_read_page'
    const readOnly = pageRead || call.tool === 'rh_mission_research_read' || call.tool === 'rh_mission_inspect'
      || isPeerDiscussCall
      || (call.tool === 'rh_mission' && ['usage', 'orient', 'retrieve'].includes(String(argumentsObject.operation)))
      || (call.tool === 'rh_mission_organization' && ['usage', 'read', 'list', 'preview_opening', 'original_operation'].includes(String(argumentsObject.operation)))
      || (call.tool === 'rh_mission_message' && ['usage', 'read', 'list'].includes(String(messageRequest.operation)))
      || (['rh_mission_a1_review', 'rh_mission_admission'].includes(call.tool) && ['usage', 'retrieve'].includes(String(argumentsObject.mode)))
    // Even an observational calculation reply is a citable snapshot with its
    // own original receipt. Keep these reads on the retained replay path.
    const calculationInspection = call.tool === 'rh_mission_calculation'
      && ['usage', 'read', 'list', 'continuation', 'delivery_read', 'code_mode_list', 'code_mode_receipt', 'poll', 'readOperation'].includes(String(argumentsObject.action))
    let calculationReadReturned = false
    let output: JsonObject
    let authorizedRunId: string | null = null
    let gateTargetAssignmentRole: string | null = null
    let authorizedFormalRunId: string | null = null
    let formalSubmitMeta: FormalReviewPeerMetadata | null = null
    let launchDirective: DynamicToolCallResult['nativeCalculationLaunch']
    let admittedRequestDigest: string | null = null
    // Creation and revision use the same named-Evidence operation. The private
    // arguments and native authorship stay in the original participant receipt.
    const evidenceId = call.tool === 'rh_mission' && argumentsObject.operation === 'interpret_material'
      && argumentsObject.input && typeof argumentsObject.input === 'object' && !Array.isArray(argumentsObject.input)
      ? (argumentsObject.input as JsonObject).evidence_id : null
    const queueQuotaEvidence = async (): Promise<string> => {
      if (typeof evidenceId !== 'string' || !evidenceId.startsWith('evidence:') || !evidenceId.slice(9).trim()) {
        throw new Error('participant_quota_evidence_identity_unavailable')
      }
      try {
        await this.requireTools().queueStoppedScientificCall({ recipient, operationId: originalId,
          body: 'Your Evidence filing was refused before dispatch during a usage pause. Read your original request and compare it with the current record before deciding whether to submit again.',
          references: [originalOperationRead(originalId)], ...(helper ? {
            quotaHelperEvidence: { evidenceId, submissionDigest: participantDigest(argumentsObject), rootThreadId: binding.nativeThreadId },
          } : {}) })
        return 'queued'
      } catch {
        createLogger('rh_mission_host').error('rh_mission.stopped_submission_notice_unconfirmed', {
          mission_id: this.config.missionId, execution_id: executionId, operation_id: originalId,
        })
        return 'unconfirmed'
      }
    }
    let responseRecorded = false
    let ownerDispatchStarted = false
    let finishResearchRead: ((failed?: boolean) => void) | undefined
    let discoveryRequest: unknown
    try {
      if (execution.role === 'closeout') {
        const allowed = ['rh_mission_page', 'rh_mission_research_read_page', 'rh_mission_research_read'].includes(call.tool)
          || (call.tool === 'rh_mission' && ['usage', 'record_strategy'].includes(String(argumentsObject.operation)))
          || (call.tool === 'rh_mission_organization' && argumentsObject.operation === 'original_operation')
        if (!allowed) return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'error',
          error: { code: 'mission_operation_not_allowed', message: 'End-stage assignment permits exact reads, original-outcome recovery and final Strategy closeout only.' } }) }] }
      }
      if (!readOnly) {
        const nativeSource = { threadId: call.threadId, turnId: call.turnId, callId: call.callId }
        const archiveIntent = a1ArchiveIntent(call.tool, argumentsObject, execution.formalGrant)
        const scientificSubmission = call.tool === 'rh_mission' && ['record_candidate', 'interpret_material', 'synthesize'].includes(String(argumentsObject.operation))
        const original = await timeParticipantStage(timings, 'request_custody', () =>
          this.operations.begin(originalId, binding, originalRequest, (archiveIntent || scientificSubmission) ? nativeSource : undefined))
        if (timings && (original.state === 'completed' || original.state === 'pending')) timings.replayed = true
        if (archiveIntent && original.nativeSource) {
          try { await this.a1Archive.track({ ...original.nativeSource, principal: binding, operationId: originalId }) }
          catch { this.a1Archive.issue(originalId, 'private_archive_registration_failed') }
        }
        if (original.state === 'completed') {
          if (original.success === false && original.response?.quota_evidence_notice === 'unconfirmed') {
            const declined = original.response.error as JsonObject | undefined
            if (declined?.code === 'participant_execution_paused' && declined.outcome === 'not_executed') await queueQuotaEvidence()
          }
          if (preflight) preflight.retained = preflight.error instanceof CalculationReadFieldError
            ? original.success === false && original.response?.status === 'read_failed' && (original.response.error as JsonObject | undefined)?.code === preflight.error.code
            : retainedAdmissionDenial(original)
          return await this.pages.project(object(original.response, 'original participant response'), original.success ?? true, recipient, originalId)
        }
        if (original.state === 'pending') {
          return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'outcome_unresolved', operation_id: originalId,
            ...originalEffectRecovery(call.tool, messageRequest, binding, originalId) }) }] }
        }
        admittedRequestDigest = original.requestDigest
        if (preflight) throw preflight.error
      }
      if (pageRead) {
        // The content is already one verified page of the original result.
        const page = await this.pages.read(call.arguments, recipient)
        return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify(page) }] }
      }
      if (call.tool === 'rh_mission_research_read') {
        // Include projection and private paging until this caller's reply is ready.
        finishResearchRead = timings?.start('research_read')
        const stages = this.observer ? ownerTimingObserver(this.observer, binding, context, call.callId, call.tool) : undefined
        const request = await this.discoveryContinuations.expand(call.arguments, recipient)
        if (request === undefined && call.arguments !== undefined) {
          finishResearchRead?.(true)
          return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({
            status: 'read_failed', error: { code: 'research_read_cursor_invalid' },
            correction: 'Use coverage.continue_request unchanged in the issuing thread. If it has expired, use the original coverage.resume as selection under mode="retrieve". No fresh search ran.',
          }) }] }
        }
        const answer = await timeParticipantStage(timings, 'bridge_call', () =>
          this.bridge.executeParticipantResearchRead(request, binding, context.signal,
            { cursor_mac_key: this.state.readQueryCursorKey() }, undefined, stages))
        this.toolActivity.discovery(answer)
        discoveryRequest = request
        output = await this.discoveryContinuations.project(answer, recipient, request)
      } else if (call.tool === 'rh_mission_inspect') {
        output = await timeParticipantStage(timings, 'inspection', () => this.requireTools().inspect(call.arguments, binding, timings))
      } else if (call.tool === 'rh_mission_message') {
        if (messageRequest.operation === 'pack_files' || messageRequest.operation === 'unpack_files') {
          const control = this.requireControl()
          const stages = this.observer ? ownerTimingObserver(this.observer, binding, context, call.callId, call.tool) : undefined
          const transfer = (admitPack?: ParticipantPackAdmission) => timeParticipantStage(timings, 'bridge_call', () =>
            this.bridge.shareParticipantFiles(messageRequest, binding, execution.workspaceRoot, originalId,
              context.signal, stages, admitPack))
          if (control.blocked()) {
            // Even private workspace access must wait for current admission.
            output = await control.admit(() => {
              ownerDispatchStarted = true
              return transfer()
            }, 'scientific_material', timings)
          } else if (messageRequest.operation === 'unpack_files') {
            ownerDispatchStarted = true
            output = await transfer()
          } else {
            // The authenticated fork seals the caller's bytes privately. It
            // cannot publish until this callback grants the writer, and the
            // slot stays its own through collection of the original terminal.
            let prepared = timings?.start('pack_prepare')
            try {
              output = await transfer((commit, waiting) => {
                prepared?.()
                prepared = undefined
                return control.admit(() => {
                  ownerDispatchStarted = true
                  return timeParticipantStage(timings, 'pack_commit', commit)
                }, 'scientific_material', timings, waiting)
              })
              prepared?.()
            } catch (error) {
              prepared?.(true)
              throw error
            }
          }
        } else {
          output = await timeParticipantStage(timings, 'communication', () => this.requireTools().communicate(messageRequest, binding, timings, helper))
          if (!helper && messageRequest.operation === 'usage' && !output.error && execution.role === 'researcher') {
            output = { ...output, ...this.localSupervision(execution) }
          }
        }
      } else if (call.tool === 'rh_mission_calculation') {
        const invalidRead = calculationReadFieldError(argumentsObject)
        if (invalidRead) throw invalidRead
        const action = object(call.arguments, 'calculation request').action
        const dispatch = () => timeParticipantStage(timings, 'calculation', () =>
          this.requireTools().calculation(call.arguments, recipient, originalId, timings))
        this.activeToolCalls.set(originalId, { executionId, nativeThreadId: call.threadId, turnId: text(call.turnId, 'native registration turn'), callId: call.callId, signal: context.signal })
        try {
          // A live family interrupt checks its exact current caller and target
          // again at native dispatch. Separate directors retain ordered admission.
          const needsWriter = ['write', 'interrupt', 'terminate'].includes(String(action))
            && (argumentsObject.execution_id !== executionId || this.requireControl().blocked())
          output = needsWriter ? await this.requireControl().admit(dispatch, 'ordered', timings) : await dispatch()
          if (output.managed_calculation_launch !== undefined) {
            if (output.status !== 'launch_requested' || (action !== 'launch' &&
                !(action === 'register' && object(argumentsObject.plan, 'calculation plan').launch === true))) {
              throw new Error('unexpected_calculation_launch_directive')
            }
            const { managed_calculation_launch, ...publicResult } = output
            const directive = object(managed_calculation_launch, 'native calculation launch')
            launchDirective = { command: text(directive.command, 'command'), cwd: text(directive.cwd, 'cwd'),
              calculation_id: text(directive.calculation_id, 'calculation_id'), run_token: text(directive.run_token, 'run_token') }
            output = publicResult
          }
          calculationReadReturned = true
        } finally { this.activeToolCalls.delete(originalId) }
      } else if (call.tool === PEER_DISCUSS_TOOL_NAME) {
        output = await this.executePeerDiscuss(execution, binding, call, call.arguments, helper, context.signal, timings)
      } else if (call.tool === 'rh_mission_organization') {
        const request = object(call.arguments, 'organization request')
        const operation = text(request.operation, 'organization operation')
        const input = object(request.input, 'organization operation input')
        if (operation === 'usage') {
          const peerGuide = !helper && this.currentRole1Collaboration.mode === 'paired'
            ? (execution.role === 'role1'
                ? PEER_DISCUSS_ORGANIZATION_GUIDE
                : this.isFormalReviewExecutionPeerGated(execution)
                  ? FORMAL_REVIEW_PEER_DISCUSS_ORGANIZATION_GUIDE
                  : null)
            : null
          output = await this.organizationUsage(input, binding, context.signal, helper ? null : this.retainedAdmissionGuide(execution),
            !helper && execution.role === 'role1', peerGuide, !helper && continuesResearch(execution) ? researchControlGuide(execution.role) : undefined)
        } else if (operation === 'continuation') {
          output = await this.decideContinuation(execution, call, input, originalId, context.signal)
        } else if (operation === PEER_DISCUSS_ORGANIZATION_OPERATION) {
          output = await this.executePeerDiscuss(execution, binding, call, input, helper, context.signal, timings)
        } else if (operation === 'read' || operation === 'list') {
          output = await this.bridge.readOrganization({ ...input, mode: operation }, binding, context.signal)
          // Native helpers read under the parent binding. Keep Case navigation
          // available, but return the opening selector only to Role1 itself.
          if (helper && operation === 'list' && input.kind === 'research_decisions' && output.candidate_ref !== undefined) {
            output = { ...output }
            delete output.candidate_ref
          }
          if (operation === 'list' && input.kind === 'research_coverage' && Array.isArray(output.records)
              && (execution.role === 'role1' || execution.role === 'executive')) {
            // Keep the Store's snapshot and ordering intact. In particular,
            // "running" alone cannot tell the executive which roots need input.
            if (!helper) await this.executiveCoverage.details(output.records, execution)
            else this.executiveCoverage.helperDetails(output.records, execution)
          }
        } else if (operation === 'preview_opening') {
          output = await this.previewOpening(input, binding, originalId, context.signal, timings)
        } else if (operation === commissionReviewOperation) {
          if (helper || execution.role !== 'role1') throw new Error('Only Role1 commissions an independent intermediate reviewer')
          output = await this.reviewCommissions.run(input, binding, { missionId: this.config.missionId,
            operationId, operations: this.operations, directions: this.directions,
            describeError: error => intermediateCaseKindRefusal(error) ?? wireError(error),
            open: (proposal, id) => this.requireControl().admit(() => this.requireTools().formal('rh_mission_admission_open', proposal, binding, context.signal, id)),
            readOriginal: id => this.bridge.originalParticipantOperation(id, binding, context.signal),
            assign: async request => {
              this.activeDirections.add(request.operation_id)
              try { return await this.changeOrganization(request, binding, context.signal, timings) }
              finally { this.activeDirections.delete(request.operation_id) }
            } })
        } else if (operation === 'open_intermediate_admission_case' || operation === 'submit_intermediate_review') {
          const open = operation === 'open_intermediate_admission_case'
          const eligibleInput = open
            ? input.intermediate != null || (scientificProject(this.config.projectId).reviewPublishesIntermediate && input.case_ref != null && typeof input.second_judgment_reason === 'string')
            : input.mode === 'submit' && typeof input.second_judgment_reason === 'string'
          if (eligibleInput && this.retainedAdmissionGuide(execution)?.operation === operation) {
            if (!open) {
              const formalGate = await this.checkFormalReviewPeerGate(execution, binding, call, originalId, 'rh_mission_organization', operation, helper, context.signal)
              formalSubmitMeta = formalGate.formalMeta
              if (formalGate.rejection) {
                output = formalGate.rejection
              } else {
                authorizedFormalRunId = formalGate.authorizedRunId
                output = await this.requireControl().admit(() => {
                  ownerDispatchStarted = true
                  return this.requireTools().formal('rh_mission_admission', input, binding, context.signal, originalId)
                })
              }
            } else {
              output = await this.requireControl().admit(() => {
                ownerDispatchStarted = true
                return this.requireTools().formal('rh_mission_admission_open', input, binding, context.signal, originalId)
              })
            }
          } else {
            output = { status: 'error', error: { code: 'mission_operation_not_allowed',
              message: 'Use the formal tool delivered to your role. A retained participant whose schema lacks the needed intermediate fields can use the corresponding operation in its organization usage index.' } }
          }
        } else if (operation === 'original_operation') {
          const requestedId = text(input.operation_id, 'original operation identity')
          let own: Awaited<ReturnType<ParticipantOperationCustody['read']>> | null = null
          try {
            if (input.source_execution_id !== undefined) {
              own = await this.readCalculationDemonstration(text(input.source_execution_id, 'original source execution'), requestedId, binding)
            } else own = await this.operations.read(requestedId, binding)
          }
          catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
          const originalDenied = own !== null && retainedAdmissionDenial(own)
          if (own?.state === 'completed' && (own.success !== false || originalDenied)) output = { operation_id: requestedId, status: 'completed', original_response: own.response, original_success: own.success,
            ...(originalDenied ? { original_request: own.request } : {}),
            custody_reference: { reference: `participant-operation:${own.binding.executionId}#${requestedId}`, identity: `sha256:${own.requestDigest}` } }
          else if (own && (own.request as JsonObject | null)?.tool === 'rh_mission_organization'
              && ((own.request as JsonObject).arguments as JsonObject | null)?.operation === commissionReviewOperation) {
            output = { status: own.state === 'completed' ? 'completed' : 'commission_outcome_unconfirmed', operation_id: requestedId,
              ...(own.response ? { original_response: own.response, original_success: own.success } : {}),
              original_request: own.request,
              recovery: 'Open and assign have separate owner receipts. Repeat the identical commission in a fresh call to reconcile each step.' }
          } else {
            const original = await this.bridge.originalParticipantOperation(requestedId, binding, context.signal)
            // Only the caller's own receipt may supply the private original input.
            // The authorized read below can instead select a predecessor's response.
            const submission = input.source_execution_id === undefined && original.operation_id === requestedId
              && (original.state === 'no_committed_effects' || original.state === 'effects_recorded')
              ? ownUnconfirmedScientificSubmission(own, recipient) : null
            // Core authenticates current inspection of the original author before
            // returning this binding. Preserve that author and issue fresh pages
            // for this recipient; never reuse the predecessor's private handle.
            if (original.original_binding !== null && original.original_binding !== undefined) {
              const origin = object(original.original_binding, 'original participant binding')
              const originalBinding = { participantId: text(origin.participant_id, 'original participant'), executionId: text(origin.execution_id, 'original execution'), nativeThreadId: text(origin.native_thread_id, 'original native thread') }
              try { own = await this.operations.readAuthorized(requestedId, originalBinding, binding) }
              catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
            }
            output = own?.state === 'completed'
              ? { ...original, status: 'completed', original_response: own.response, original_success: own.success, response_custody: 'exact_host_retained_response',
                custody_reference: { reference: `participant-operation:${own.binding.executionId}#${requestedId}`, identity: `sha256:${own.requestDigest}` } }
              : original
            if (submission) output.original_submission = submission
          }
          // The recovered receipt is immutable, even when an assignment or
          // office it describes now has different instructions or a new holder.
          if (output.state === 'organization_operation_recorded'
              || (own?.request as JsonObject | undefined)?.tool === 'rh_mission_organization') {
            output.direction_context = { meaning: 'This is the original operation outcome. For current direction, read the affected assignment or responsibility without a revision. Follow the current holder and applicable holds.' }
          }
        } else if ((operation === 'assign_work' || operation === 'establish_investigation')
            && Object.hasOwn(input, 'routine_succession') && typeof input.routine_succession !== 'boolean') {
          output = { status: 'rejected', operation_id: originalId,
            error: { code: 'participant_organization_input_invalid', outcome: 'not_executed' },
            correction: { location: '$.input.routine_succession', field_constraints: [{ type: 'boolean' }],
              message: 'Choose JSON true or false for routine_succession and submit the corrected request.',
              usage_call: { tool: 'rh_mission_organization', arguments: { operation: 'usage', input: { for_operation: operation } } } },
            owner_read: originalOperationRead(originalId),
            meaning: 'The Host rejected this request before preparing or dispatching the organization change.' }
        } else {
          const gate = await this.checkRole1StrategicWriteGate(execution, call, originalId, 'rh_mission_organization', operation, input, helper)
          gateTargetAssignmentRole = gate.targetAssignmentRole
          if (gate.rejection) {
            output = gate.rejection
          } else {
            authorizedRunId = gate.authorizedRunId
            this.activeDirections.add(originalId)
            try { output = await this.changeOrganization({ operation_id: originalId, operation, input }, binding, context.signal, timings) }
            finally { this.activeDirections.delete(originalId) }
          }
        }
      } else if (call.tool === 'rh_mission') {
        const raw = modelMissionCall(call.arguments)
        if (raw.operation === 'checkpoint') output = participantCheckpointUnavailable()
        else if (raw.operation === 'usage') {
          // Check the current participant through the real authority owner,
          // then use the same immutable model projection as the existing Host.
          // A guide describes requests; it does not grant scientific authority.
          await this.bridge.readOrganization({ mode: 'usage' }, binding, context.signal)
          output = Object.keys(raw.input).length === 1 && raw.input.for_operation === 'checkpoint'
            ? participantCheckpointUnavailable() : modelMissionUsage(raw.input, this.missionProjection(execution.role)).payload
        } else {
          const request = { schema_version: 'mathematical_research.mission_semantic_request.v1', ...raw }
          const read = raw.operation === 'orient' || raw.operation === 'retrieve'
          const action = () => {
            ownerDispatchStarted = true
            // The observation joins the native call. Only the original receipt ID identifies the scientific operation.
            const stages = this.observer ? ownerTimingObserver(this.observer, binding, context, call.callId, call.tool) : undefined
            return timeParticipantStage(timings, 'bridge_call', () => this.bridge.executeParticipantSemanticOperation(request, binding,
              context.signal, { cursor_mac_key: this.state.readQueryCursorKey() }, stages, undefined, originalId))
          }
          const material = (raw.operation === 'record_candidate' && !Object.hasOwn(raw.input, 'complete_target_claim'))
            || (raw.operation === 'interpret_material' && !['judgment', 'scientific_continuation', 'answers_closed_finding']
              .some(field => Object.hasOwn(raw.input, field)))
          if (raw.operation === 'record_strategy') {
            const gate = await this.checkRole1StrategicWriteGate(execution, call, originalId, 'rh_mission', 'record_strategy', raw.input, helper)
            if (gate.rejection) {
              output = gate.rejection
            } else {
              authorizedRunId = gate.authorizedRunId
              output = await this.requireControl().admit(action, 'ordered', timings)
              if (!helper && !output.error) {
                const observation = this.missionObservation(execution)
                if (observation) output = { ...output, mission_observation: observation }
                // Include leadership attention with the original response below.
              }
            }
          } else {
            output = read ? await action() : await this.requireControl().admit(action, material ? 'scientific_material' : 'ordered', timings)
            if (raw.operation === 'orient' && !helper && !output.error) await this.orientExecutive(output, execution)
            if (
              raw.operation === 'orient' &&
              !helper &&
              execution.role === 'role1' &&
              this.currentRole1Collaboration.mode === 'paired' &&
              this.toolOwners?.peerDiscuss &&
              (output.error === null || output.error === undefined)
            ) {
              output = {
                ...output,
                role1_paired_collaboration: this.toolOwners.peerDiscuss.describeCollaborationStatus(
                  execution.participantId,
                  call.turnId,
                  this.currentRole1Collaboration,
                  this.currentStrategyRef,
                ),
              }
            }
          }
        }
      } else if (call.tool === 'rh_mission_admission' && (execution.role === 'admission_reviewer' || execution.role === 'admitter')
          && isDeepStrictEqual(call.arguments, {})) {
        // Only a new authenticated call reaches here. A retained receipt or a
        // pending dispatch takes precedence over the shape of the old input.
        output = { status: 'rejected', operation_id: originalId,
          error: { code: 'participant_admission_empty_request', outcome: 'not_executed' },
          owner_read: originalOperationRead(originalId),
          correction: { message: 'Admission requires a mode. To open your assigned Case, use this call from your root thread.',
            reopen_call: formalPacketOpening(call.tool) } }
      } else {
        const isFormalSubmit =
          (call.tool === 'rh_mission_a1_review' && String(argumentsObject.mode) === 'submit' && execution.role === 'candidate_a1_reviewer') ||
          (call.tool === 'rh_mission_admission' && String(argumentsObject.mode) === 'submit' && ['admission_reviewer', 'admitter'].includes(execution.role))
        if (isFormalSubmit) {
          const formalGate = await this.checkFormalReviewPeerGate(execution, binding, call, originalId, call.tool as 'rh_mission_a1_review' | 'rh_mission_admission', 'submit', helper, context.signal)
          formalSubmitMeta = formalGate.formalMeta
          if (formalGate.rejection) {
            output = formalGate.rejection
          } else {
            authorizedFormalRunId = formalGate.authorizedRunId
            output = await this.requireControl().admit(() => {
              ownerDispatchStarted = true
              return this.requireTools().formal(call.tool, call.arguments, binding, context.signal, originalId, call.threadId)
            })
          }
        } else {
          output = await this.requireControl().admit(() => {
            ownerDispatchStarted = true
            return this.requireTools().formal(call.tool, call.arguments, binding, context.signal, originalId, call.threadId)
          })
        }
      }
      if (call.tool === 'rh_mission_calculation' && admittedRequestDigest !== null) output = { ...output,
        custody_reference: { reference: `participant-operation:${executionId}#${originalId}`, identity: `sha256:${admittedRequestDigest}` } }
      const success = output.error === null || output.error === undefined
      // A long-running leader can receive a new assignment update during one turn.
      // Preserve all tool metadata and the original response on replay. Never
      // append text to JSON or to a signed scientific or transport page.
      let attention: ReturnType<ExecutiveCoverage['attention']>
      if (success && !helper && (execution.role === 'role1' || execution.role === 'executive')) {
        const op = argumentsObject.operation ?? argumentsObject.mode
        const strategy = call.tool === 'rh_mission' && op === 'record_strategy'
        if ((call.tool === 'rh_mission_organization' && op !== 'original_operation')
            || (call.tool === 'rh_mission_message' && ['list', 'read', 'send', 'attention_note'].includes(String(op)))
            || (call.tool === 'rh_mission_inspect' && op === 'organization')
            || strategy || (call.tool === 'rh_mission' && op === 'orient')) {
          attention = this.executiveCoverage.attention(execution, strategy ? 'strategy' : 'during')
          if (attention) output = { host_supervision_attention: attention.text.trim(), ...output }
        }
      }
      if (!readOnly) {
        await timeParticipantStage(timings, 'response_custody', () => this.operations.complete(originalId, binding, originalRequest, output, success))
        responseRecorded = true
      }
      if (success && !helper && execution.role === 'role1' && this.toolOwners?.peerDiscuss) {
        const opName = String(argumentsObject.operation ?? '')
        const isRole1ConsequentialWrite =
          (call.tool === 'rh_mission' && opName === 'record_strategy') ||
          (call.tool === 'rh_mission_organization' && participantOrganizationWrites.has(opName))
        if (isRole1ConsequentialWrite) {
          const writeInput = argumentsObject.input !== null && typeof argumentsObject.input === 'object' && !Array.isArray(argumentsObject.input)
            ? (argumentsObject.input as Record<string, unknown>) : undefined
          await this.toolOwners.peerDiscuss.recordConsequentialWrite({
            executionId,
            holderGeneration: execution.participantId,
            turnId: call.turnId,
            tool: call.tool,
            operation: opName,
            operationId: originalId,
            policy: this.currentRole1Collaboration,
            ...(authorizedRunId ? { authorizedRunId } : {}),
            ...(writeInput ? { inputArgs: writeInput } : {}),
            ...(gateTargetAssignmentRole ? { targetAssignmentRole: gateTargetAssignmentRole } : {}),
          })
        }
      }
      if (
        success &&
        !helper &&
        formalSubmitMeta !== null &&
        this.toolOwners?.peerDiscuss &&
        isFormalReviewPeerEligible(formalSubmitMeta.role, formalSubmitMeta.targetIdentity)
      ) {
        const opName = call.tool === 'rh_mission_organization' ? String(argumentsObject.operation ?? 'submit_intermediate_review') : 'submit'
        await this.toolOwners.peerDiscuss.recordConsequentialWrite({
          executionId,
          holderGeneration: formalReviewScopeKey(executionId),
          turnId: call.turnId,
          tool: call.tool,
          operation: opName,
          operationId: originalId,
          policy: this.currentRole1Collaboration,
          peerKind: 'formal_review',
          formalReviewRole: formalSubmitMeta.role,
          formalTargetIdentity: formalSubmitMeta.targetIdentity,
          ...(authorizedFormalRunId ? { authorizedRunId: authorizedFormalRunId } : {}),
        })
      }
      if (a1ArchiveIntent(call.tool, argumentsObject, execution.formalGrant)) { void this.a1Archive.refresh(); this.wake() }
      if (call.tool === 'rh_mission') this.notifications?.observeSemanticResult(output)
      const result = await timeParticipantStage<DynamicToolCallResult>(timings, 'response_delivery', async () => {
        const delivery = call.tool === 'rh_mission_research_read' || (call.tool === 'rh_mission' && argumentsObject.operation === 'retrieve')
          ? researchPageImages(output) : { metadata: output, images: [] }
        const reply = await this.pages.project(delivery.metadata, success, recipient, originalId, delivery.images)
        if (success && launchDirective) reply.nativeCalculationLaunch = launchDirective
        return reply
      })
      attention?.presented()
      if (success && execution.role === 'role1' && call.tool === 'rh_mission_organization'
          && argumentsObject.operation === 'list') {
        // Successful projection establishes that a page was prepared. No
        // inference about what the reader received or understood follows.
        const current = this.state.executionForPoll(executionId)
        if (current && current.nativeCustodyId === execution.nativeCustodyId &&
            this.executiveCoverage.observesMission(current)) {
          this.scientificReading.observe(current, call.threadId, argumentsObject.input, output)
        }
      }
      if (discoveryRequest && success) await this.discoveryContinuations.delivered(discoveryRequest, output, recipient)
      finishResearchRead?.()
      return result
    } catch (error) {
      finishResearchRead?.(true)
      let response: JsonObject
      const openingPacket = readOnly && ['rh_mission_a1_review', 'rh_mission_admission'].includes(call.tool)
        && argumentsObject.mode === 'retrieve' && argumentsObject.cursor === undefined
      const grantRefusal = ((call.tool === 'rh_mission_formal_grant' && admittedRequestDigest !== null) || openingPacket)
        && ownerDispatchStarted && !responseRecorded
        ? participantFormalGrantRefusal(error) : null
      const intermediateRequest = call.tool === 'rh_mission_admission_open' ? argumentsObject
        : call.tool === 'rh_mission_organization' && argumentsObject.operation === 'open_intermediate_admission_case'
          ? argumentsObject.input as JsonObject | null : null
      const requestRefusal = intermediateRequest?.case_ref != null && admittedRequestDigest !== null && ownerDispatchStarted && !responseRecorded
        ? intermediateRequestRefusal(error) : null
      const kindRefusal = intermediateRequest?.intermediate != null && admittedRequestDigest !== null && ownerDispatchStarted && !responseRecorded
        ? intermediateCaseKindRefusal(error) : null
      const reviewRequest = call.tool === 'rh_mission_admission' ? argumentsObject
        : call.tool === 'rh_mission_organization' && argumentsObject.operation === 'submit_intermediate_review'
          ? argumentsObject.input as JsonObject | null : null
      const submissionCorrection = reviewRequest && admittedRequestDigest !== null && ownerDispatchStarted && !responseRecorded
        ? intermediateSubmissionCorrection(error, reviewRequest) : null
      if (grantRefusal?.code === 'reference_rejected') {
        response = { status: readOnly ? 'read_failed' : 'rejected', operation_id: originalId,
          error: { code: grantRefusal.ownerCode, outcome: 'grant_not_issued' },
          ...(readOnly ? {} : { owner_read: originalOperationRead(originalId) }),
          meaning: grantRefusal.correction }
      } else if (pageRead && error instanceof ParticipantPageRequestError) {
        // A Code Mode cell can distinguish a bad continuation from an owner
        // outage without seeing private paths, error details or retained bytes.
        response = { status: 'read_failed', operation_id: originalId,
          error: { code: error.code, outcome: 'not_executed' }, correction: { message: error.message } }
      } else if (readOnly) {
        response = { status: 'read_failed', operation_id: originalId,
          ...(formalCursorFailure(error, call.tool, argumentsObject) ?? { error: wireError(error),
            meaning: 'This read returned no usable result. Its operation_id identifies this call; it is not a mutating operation receipt. Use the tool usage contract to correct an invalid request; unresolved owner failures require diagnosis.' }) }
      } else if (call.tool === 'rh_mission_message' && messageRequest.operation === 'send' && admittedRequestDigest !== null
          && !responseRecorded && error instanceof ParticipantSendRequestError) {
        response = { status: 'rejected', operation_id: originalId, error: { code: 'participant_message_send_invalid', outcome: 'not_executed' },
          correction: { message: error.message, usage_call: { tool: 'rh_mission_message', arguments: { operation: 'usage' } } },
          owner_read: originalOperationRead(originalId),
          meaning: 'The Host rejected this call before authorizing or saving its message. Correct the fields and submit the intended message with its original caller-selected operation_id.' }
      } else if (call.tool === 'rh_mission_message' && messageRequest.operation === 'pack_files' &&
          admittedRequestDigest !== null && !responseRecorded && !ownerDispatchStarted &&
          error instanceof ParticipantAdmissionDeniedError) {
        response = { status: 'rejected', operation_id: originalId, error: { code: error.code, outcome: 'not_executed' },
          owner_read: originalOperationRead(originalId),
          meaning: 'The Host closed admission before publishing any files. After resume, check the original request and current workspace files before deciding whether to pack again.' }
      } else if (calculationInspection && admittedRequestDigest !== null && !calculationReadReturned) {
        response = { status: 'read_failed', operation_id: originalId,
          ...(error instanceof CalculationReadFieldError
            ? { error: { code: error.code, field: error.field }, correction: error.correction(executionId) }
            : { error: wireError(error) }),
          owner_read: originalOperationRead(originalId),
          meaning: 'This calculation inspection returned no usable result. Its original receipt identifies this read. A fresh call requests a new observation; any earlier action being inspected keeps its own outcome.' }
      } else if ((call.tool === 'rh_mission' || call.tool === 'rh_mission_formal_grant')
          && admittedRequestDigest !== null && !responseRecorded && !ownerDispatchStarted
          && error instanceof ParticipantAdmissionDeniedError) {
        response = { status: 'rejected', operation_id: originalId, error: { code: error.code, outcome: 'not_executed' },
          owner_read: originalOperationRead(originalId),
          meaning: call.tool === 'rh_mission_formal_grant'
            ? 'The Host closed admission before requesting this formal grant. Read the original request with owner_read. Check the current assignment and personal grant after resume.'
            : 'The Host closed admission before dispatching this write. Read the original submission with owner_read. Once research resumes, submit it as a new call if it still applies.' }
      } else if (submissionCorrection !== null) {
        response = { status: 'rejected', operation_id: originalId, error: { code: 'intermediate_admission_terminal_field', outcome: 'not_executed' },
          owner_read: originalOperationRead(originalId), meaning: submissionCorrection }
      } else if (requestRefusal !== null) {
        response = { status: 'rejected', operation_id: originalId, error: requestRefusal, owner_read: originalOperationRead(originalId),
          correction: { tool: 'rh_mission_organization', arguments: { operation: 'list', input: {
            kind: 'research_decisions', focus: { view: 'reviews' } } } },
          meaning: requestRefusal.code === 'intermediate_judgment_closed_case'
            ? 'This Case already reached a decision or completed single review. Check the exact disposition. No new request was recorded.'
            : 'No request was recorded. Copy the exact case_ref with its revision and digest from the review list. A formal assignment separately takes formal_target.' }
      } else if (kindRefusal !== null) {
        response = { status: 'rejected', operation_id: originalId, error: kindRefusal,
          owner_read: originalOperationRead(originalId),
          meaning: 'This request did not open a Case. Intermediate Admission accepts an exact lemma or mathematical_statement Candidate. If the source establishes a proposition worth reviewing, file that proposition under a new linked Candidate ID. Preserve the exact statement, argument, scope, qualifications, attributed sources and dependencies, then open the new revision.',
          correction: { usage_call: { tool: 'rh_mission', arguments: { operation: 'usage', input: { for_operation: 'record_candidate' } } } } }
      } else if (grantRefusal?.code === 'participant_formal_grant_launch_pending' && execution.role === 'role1'
          && typeof argumentsObject.participant_id === 'string' && argumentsObject.participant_id !== binding.participantId) {
        response = { status: 'rejected', operation_id: originalId, error: { code: grantRefusal.code, outcome: 'grant_not_issued' },
          meaning: 'When Core checked this assignment, the formal worker was awaiting its native launch. The worker can resolve its own personal grant at startup. Role1 can continue directing the Mission without retrying or recovering this call.' }
      } else if (grantRefusal?.code === 'participant_formal_second_judgment_unneeded') {
        response = unnecessaryAdmitterReceipt(originalId, 'grant_not_issued', grantRefusal.reviewHandle)
      } else if (grantRefusal?.code === 'participant_formal_case_decided') {
        response = { status: 'rejected', operation_id: originalId, error: { code: grantRefusal.code, outcome: 'grant_not_issued' },
          decision_read: { tool: 'rh_mission_research_read', arguments: { mode: 'retrieve', selection: {
            mode: 'read', purpose: 'Read the signed Decision on this exact Case.', ids: [grantRefusal.decisionHandle] } } },
          meaning: 'Core declined this new grant because the Case already has a signed Decision. Read it for the disposition and its scope.' }
      } else if (call.tool === 'rh_mission' && admittedRequestDigest !== null && !responseRecorded &&
          ((preflight !== undefined && error === preflight.error) || participantShapeRejectedBeforeDispatch(error))) {
        response = { status: 'rejected', operation_id: originalId, error: { code: 'mission_operation_request_invalid', outcome: 'not_executed' },
          meaning: 'Core rejected the input before running the scientific operation. Correct the request and submit it again.' }
      } else {
        response = { status: 'not_confirmed', operation_id: originalId, error: wireError(error),
          ...originalEffectRecovery(call.tool, messageRequest, binding, originalId) }
        try {
          const operation = argumentsObject.operation
          createLogger('rh_mission_host').error('rh_mission.participant_write_unconfirmed', {
            mission_id: this.config.missionId, execution_id: executionId, operation_id: originalId,
            ...(call.tool === 'rh_mission' || execution.request.dynamicTools.some(spec => spec.name === call.tool) ? { tool: call.tool } : {}),
            ...(call.tool === 'rh_mission' && typeof operation === 'string' &&
              Object.hasOwn(this.config.missionModelProjection.operationGuides, operation) ? { semantic_operation: operation } : {}),
            outcome: 'unresolved', host_response_saved: responseRecorded,
            error_class: (response.error as JsonObject).error_class,
            ...(error instanceof MissionBridgeError ? bridgeFailureLogFields(error) : {}),
          })
        } catch { /* Diagnostic delivery cannot change the original response or its custody. */ }
      }
      const correction = call.tool === 'rh_mission' ? participantRequestCorrection(error, argumentsObject, this.missionProjection(execution.role)) : null
      if (correction) response.correction = correction
      if (call.tool === 'rh_mission_research_read') {
        const readCorrection = participantResearchReadCorrection(error, argumentsObject, this.config.researchReadRequestSchema)
        if (readCorrection) {
          response.error = { code: 'research_read_request_invalid' }
          response.correction = readCorrection
          response.meaning = 'Core rejected the request shape. Use the correction to revise this read.'
        }
      }
      if (response.status === 'rejected' && admittedRequestDigest !== null && !responseRecorded && !ownerDispatchStarted
          && error instanceof ParticipantAdmissionDeniedError && error.code === 'participant_execution_paused' && error.quotaOnly
          && typeof evidenceId === 'string' && evidenceId.startsWith('evidence:') && evidenceId.slice(9).trim()) {
        // Store the deferred notification before publishing the completed refusal.
        // The original arguments are already durable even if the final receipt write fails.
        response.quota_evidence_notice = await queueQuotaEvidence()
      }
      if (admittedRequestDigest !== null && !responseRecorded) {
        try {
          await timeParticipantStage(timings, 'response_custody', () => this.operations.complete(originalId, binding, originalRequest, response, false))
          responseRecorded = true
        }
        catch { response.response_custody = 'unconfirmed' }
      }
      if (preflight && error === preflight.error) preflight.retained = responseRecorded
      if (responseRecorded && response.status === 'rejected' && !ownerDispatchStarted && error instanceof ParticipantAdmissionDeniedError
          && error.plannedPauseId && (call.tool === 'rh_mission' || call.tool === 'rh_mission_formal_grant')) {
        const selection = stoppedSubmission(call, execution, this.missionProjection(execution.role).operationGuides)
        if (selection) {
          try {
            await this.requireTools().queueStoppedScientificCall({ recipient, operationId: originalId,
              body: `Your ${selection} submission reached the Host, which closed admission before dispatching it. Read the original request and refusal. Check the current work before deciding whether to submit again.`,
              references: [originalOperationRead(originalId)] })
          } catch {
            createLogger('rh_mission_host').error('rh_mission.stopped_submission_notice_unconfirmed', {
              mission_id: this.config.missionId, execution_id: executionId, operation_id: originalId,
            })
          }
        }
      }
      return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify(response) }] }
    }
  }

  async reconcileHelperCustody(executionId: string, observed?: ManagedParticipantState): Promise<void> {
    const execution = this.state.executionForPoll(executionId)
    const boundary = this.boundaryForExecution(executionId)
    if (!execution?.nativeThreadId || !execution.nativeCustodyId || !boundary) throw new Error('Native helper family has no retained parent custody')
    const actual = observed ?? await boundary.readManagedParticipantState(execution.nativeThreadId)
    if (actual.control?.helpersCoverage === undefined) return // Historical roots make no new family-completeness claim.
    if (actual.freshness !== 'fresh' || actual.threadId !== execution.nativeThreadId || actual.executionId !== executionId
        || actual.control.custodyId !== execution.nativeCustodyId || !actual.control.helperMembers || !actual.internalHelpers) {
      throw new Error('Native helper family has no current exact member census')
    }
    this.requireRetainedHelperCoverage(execution, actual.control.helperMembers)
    await this.state.reconcileNativeHelpers({ executionId, rootNativeThreadId: execution.nativeThreadId,
      rootCustodyId: execution.nativeCustodyId, members: actual.control.helperMembers })
    // No await in this loop. Read the published execution once, even for a large family.
    const reconciled = actual.internalHelpers.length ? this.state.executionForPoll(executionId) : null
    for (const helper of actual.internalHelpers) {
      const retained = reconciled?.nativeHelpers?.[helper.threadId]
      if (!retained || retained.parentThreadId !== helper.internalHelperParentThreadId || retained.nativeCustodyId !== helper.control?.custodyId) {
        throw new Error('Native helper readback differs from retained member custody')
      }
      if (helper.internalHelperClosed && (!retained.closedNativeCustodies[retained.nativeCustodyId]
          || Object.values(retained.nativeCodeModeCollections).some(collection => !isCollectionSettled(collection)))) {
        throw new Error('Retired native helper has unresolved original custody')
      }
    }
  }

  private requireRetainedHelperCoverage(execution: ParticipantExecutionRecord, members: NonNullable<ManagedParticipantControl['helperMembers']>): void {
    const currentMembers = new Set(members.map(member => member.threadId))
    if (Object.values(execution.nativeHelpers ?? {}).some(helper => !currentMembers.has(helper.nativeThreadId)
        && !helper.closedNativeCustodies[helper.nativeCustodyId])) {
      throw new Error('An original native helper has unresolved custody outside the current family')
    }
  }

  private scopeIncludes(execution: ParticipantExecutionRecord, kind: string, id: string): boolean {
    if (kind === 'participant') return execution.participantId === id
    let next: string | null = kind === 'assignment' ? execution.assignmentId : this.currentResponsibility(execution)
    const seen = new Set<string>()
    while (next !== null) {
      if (next === id) return true
      if (seen.has(next)) throw new Error('Continuing work ancestry is cyclic')
      seen.add(next)
      const record = this.organization.get(`${kind}:${next}`)
      if (!record) return false
      const parent = record.document[kind === 'assignment' ? 'parent_assignment_id' : 'parent_responsibility_id']
      next = parent === null ? null : text(parent, 'continuing work parent')
    }
    return false
  }

  private directionBlocks(execution: ParticipantExecutionRecord, exceptOperation?: string): boolean {
    for (const pending of this.pendingDirections.values()) {
      if (pending.operation_id === exceptOperation) continue
      const plan = pending.plan
      if (!plan) continue
      if (plan.execution_ids.includes(execution.executionId)) return true
      const targets = object(plan.preflight, 'direction plan').affected_targets
      if (Array.isArray(targets) && targets.some(value => {
        const target = object(value, 'direction affected target')
        return this.scopeIncludes(execution, String(target.kind), String(target.id))
      })) return true
    }
    return false
  }

  private directionExecutions(record: ParticipantDirectionRecord): string[] {
    const ids = new Set(record.plan?.execution_ids ?? [])
    const targets = record.plan?.preflight.affected_targets
    if (Array.isArray(targets)) for (const execution of this.executions()) {
      if (targets.some(value => {
        const target = object(value, 'direction affected target')
        return this.scopeIncludes(execution, String(target.kind), String(target.id))
      })) ids.add(execution.executionId)
    }
    return [...ids]
  }

  // Place existing work without waiting on an executive or making
  // scientific calls part of the staffing loop.
  private teamNextCheck = 0
  private teamFailures = 0
  private teamObservation: JsonObject = { state: 'not_observed' }

  /** Core validates authority inside its transaction. The Host separately
   * confines the scheduler to placements which change no work or lifecycle. */
  private teamProposalMatches(request: ParticipantDirectionRecord['request'], proposal: JsonObject): boolean {
    if (proposal.mission_id !== this.config.missionId || proposal.operation_id !== request.operation_id
        || proposal.operation !== request.operation || proposal.state !== 'proposed_only'
        || !Array.isArray(proposal.proposed_changes) || !proposal.proposed_changes.length) throw new Error('Unbound automatic supervision proposal')
    const establishing = request.operation === 'provision_supervisor'
    const ids = new Set<string>()
    for (const item of proposal.proposed_changes) {
      const row = object(item, 'supervision row')
      const kind = text(row.record_kind, 'supervision kind'), id = text(row.record_id, 'supervision id')
      const doc = object(row.document, 'supervision body')
      const key = kind + ':' + id, current = this.organization.get(key)
      if (ids.has(key) || doc.record_id !== id || doc.record_kind !== kind || doc.mission_id !== this.config.missionId) throw new Error('Foreign or repeated supervision change')
      ids.add(key)
      if (establishing) {
        if (!['responsibility', 'participant', 'launch'].includes(kind) || request.input[kind + '_id'] !== id
            || row.expected_revision !== null || row.expected_payload_digest !== null) throw new Error('Unexpected automatic office creation')
        if (current) return false
      } else {
        if (!current || row.expected_revision !== current.revision || row.expected_payload_digest !== current.payload_digest) return false
        if ((kind !== 'participant' && kind !== 'assignment') || current.document.responsibility_id !== request.input.source_responsibility_id
            || doc.responsibility_id !== request.input.destination_responsibility_id) throw new Error('Automatic placement escaped its family')
        const allowed = kind === 'participant' ? ['responsibility_id'] : ['responsibility_id', 'supervision', 'last_direction_by', 'reason']
        for (const field of new Set([...Object.keys(current.document), ...Object.keys(doc)])) {
          if (!allowed.includes(field) && !isDeepStrictEqual(current.document[field], doc[field])) throw new Error('Automatic placement changed work or identity')
        }
      }
    }
    if (establishing ? ids.size !== 3 : supervisionRoots(request.input).some(id => !ids.has('assignment:' + id))) throw new Error('Incomplete automatic supervision proposal')
    return isDeepStrictEqual(this.automaticTeamPlan(), { operation: request.operation, input: request.input })
  }

  private confirmTeamOutcome(record: ParticipantDirectionRecord, committed: JsonObject): void {
    if (record.binding !== null) return
    const proposal = object(record.plan?.preflight.owner_result, 'private placement proposal')
    if (!Array.isArray(committed.changes) || !Array.isArray(proposal.proposed_changes)
        || committed.changes.length !== proposal.proposed_changes.length
        || !isDeepStrictEqual(committed.result, proposal.proposed_result)) throw new Error('Mismatched automatic supervision outcome')
    for (const [i, change] of committed.changes.entries()) {
      const expected = object(proposal.proposed_changes[i], 'planned team change')
      const now = object(change, 'committed team change')
      if (now.record_kind !== expected.record_kind || now.record_id !== expected.record_id
          || now.revision !== (expected.expected_revision === null ? 1 : Number(expected.expected_revision) + 1)
          || !isDeepStrictEqual(now.document, expected.document)) throw new Error('Mismatched automatic supervision member')
    }
  }

  private teamSnapshot: JsonObject = { distribution: 'not_observed' }
  private automaticTeamPlan(): TeamBalanceRequest | undefined {
    if (this.config.projectId !== COLLATZ_PROJECT_ID || this.closing || this.stopping
        || this.closeoutAssignmentId !== null || this.missionTerminal !== null || this.requireControl().blocked()) return
    const { request, observation } = observeTeamBalance(this.config.missionId, this.organization, id => this.state.executionForPoll(id),
      e => this.starts.has(e.executionId) || this.parks.has(e.executionId)
        || this.directionBlocks(e) || this.calculationRegistrationHolds.has(e.executionId)
        || this.nativeReleases.has(e.executionId) || this.helperRetirementsPending.has(e.executionId))
    this.teamSnapshot = { ...observation, observed_at: new Date().toISOString() }
    return request
  }

  private scheduleTeams() {
    if (this.config.projectId !== COLLATZ_PROJECT_ID || this.missionTerminal || this.closeoutAssignmentId !== null
        || this.teamNextCheck > Date.now() || this.work.has('team-structure')
        || this.pendingDirections.size || this.preparingDirections.size || this.activeDirections.size) return
    this.queue('team-structure', async () => {
      let request: ParticipantDirectionRecord['request'] | undefined
      try {
        // A temporarily unavailable family may return without a head change.
        this.teamNextCheck = Date.now() + 15_000
        const next = this.automaticTeamPlan()
        if (!next) {
          this.teamObservation = { state: 'no_eligible_change', checked_at: new Date().toISOString() }
          this.teamFailures = 0
          return
        }
        request = { operation_id: operationId(this.config.missionId, randomUUID()), ...next }
        this.activeDirections.add(request.operation_id)
        const result = await this.changeOrganization(request, null, new AbortController().signal)
        this.teamObservation = { state: result.status, operation: request.operation, operation_id: request.operation_id,
          checked_at: new Date().toISOString(), ...(result.error ? { error: result.error } : {}) }
        this.teamFailures = 0
        this.teamNextCheck = result.status === 'completed' ? 0 : Date.now() + 1500
      } catch (error) {
        // A missing reply leaves the original in direction custody. Its
        // outcome must be resolved before any new team plan is admitted.
        this.teamFailures++
        const pending = !!request && this.pendingDirections.has(request.operation_id)
        this.teamObservation = { state: pending ? 'settling_original' : 'check_failed', operation: request?.operation,
          operation_id: request?.operation_id, checked_at: new Date().toISOString(), consecutive_failures: this.teamFailures }
        this.teamNextCheck = Date.now() + Math.min(60_000, 1000 * 2 ** Math.min(this.teamFailures, 6))
        process.stderr.write(JSON.stringify({ subsystem: 'participant_team_check', ...this.describeFailure(error) }) + '\n')
      } finally {
        if (request) {
          this.activeDirections.delete(request.operation_id)
          process.stderr.write(JSON.stringify({ subsystem: 'participant_team_change', ...this.teamObservation }) + '\n')
          this.wake()
        }
      }
    })
  }

  private async changeOrganization(request: Parameters<ParticipantMissionOwnerBridge['executeOrganizationOperation']>[0], binding: ParticipantBinding | null,
    signal: AbortSignal, timings?: ParticipantTimings): Promise<JsonObject> {
    try {
      return await timeParticipantStage(timings, 'organization_change', () => this.commitOrganization(request, binding, signal, timings))
    } finally {
      this.preparingDirections.delete(request.operation_id)
    }
  }

  /** A scope hold is planned against the current assignment ancestry. Moving
   * that family between planning and delivery could leave a held member with
   * no current addressee, or add an unheld member to a suspension. Only the
   * two affected paths conflict. Ordinary work and other transfers continue. */
  private overlapsSupervision(request: ParticipantDirectionRecord['request']): boolean {
    const intersects = (prior: ParticipantDirectionRecord['request']) => {
      if (prior.operation_id === request.operation_id) return false
      const [move, other] = supervisionMove(request.operation) ? [request, prior] : [prior, request]
      if (!supervisionMove(move.operation)) return false
      const input = other.input
      const scope = input.target_kind === 'responsibility' ? input.target_id : input.investigation_id
      if (scope !== undefined && [move.input.source_responsibility_id, move.input.destination_responsibility_id,
        role1ResponsibilityId(this.config.missionId)].includes(scope)) return true
      const moving = new Set(supervisionRoots(move.input))
      const paths = supervisionMove(other.operation) ? supervisionRoots(input)
        : [input.target_kind === 'assignment' ? input.target_id
          : other.operation === 'assign_work' ? input.parent_assignment_id : input.assignment_id]
      for (let assignment of paths) {
        const seen = new Set<string>()
        while (typeof assignment === 'string') {
          if (moving.has(assignment)) return true
          if (seen.has(assignment)) throw new Error('Assignment ancestry is cyclic')
          seen.add(assignment)
          assignment = this.organization.get('assignment:' + assignment)?.document.parent_assignment_id
        }
      }
      return false
    }
    for (const original of this.preparingDirections.values()) if (intersects(original)) return true
    for (const original of this.pendingDirections.values()) if (intersects(original.request)) return true
    return false
  }

  private async commitOrganization(request: Parameters<ParticipantMissionOwnerBridge['executeOrganizationOperation']>[0], binding: ParticipantBinding | null,
    signal: AbortSignal, timings?: ParticipantTimings): Promise<JsonObject> {
    // This is a no-effect owner derivation with current authority and exact
    // revisions. Inspection permission alone never licenses a native hold.
    const placement = binding === null
    if (placement !== (request.operation === 'provision_supervisor' || request.operation === 'balance_supervision')
        || (placement && this.config.projectId !== COLLATZ_PROJECT_ID)) throw new Error('Organization direction has no matching authority')
    const proposed = await timeParticipantStage(timings, 'bridge_call', () => this.bridge.readOrganization({
      mode: placement ? 'prepare_host_operation' : 'prepare_operation', request }, binding ?? undefined, signal))
    if (proposed.state === 'not_prepared') {
      if (proposed.operation_id !== request.operation_id || proposed.operation !== request.operation
          || proposed.mission_id !== this.config.missionId) {
        throw new Error('Organization owner returned a mismatched refusal')
      }
      const issue = object(proposed.error, 'organization refusal')
      if (placement) {
        const reasons = request.operation === 'balance_supervision' ? ['stale_target', 'succession_pending'] : ['identity_in_use', 'succession_pending']
        if (issue.code !== 'mission_organization_conflict' || issue.outcome !== 'not_executed'
            || !reasons.includes(String(issue.reason))) throw new Error('Unknown placement refusal')
        return { status: 'rejected', operation_id: request.operation_id, error: issue }
      }
      if (researcherDirectionRefusal(request, issue)) {
        return { status: 'rejected', operation_id: request.operation_id,
          error: { code: issue.code, reason: issue.reason, outcome: 'not_executed' },
          owner_read: originalOperationRead(request.operation_id),
          meaning: issue.reason === 'role1_required'
            ? 'No change was made. Only Role1 can end or restore a researcher’s service or replace the holder. Bring Role1 the current assignment, evidence and reason for the recommendation. Continue useful work under existing directions.'
            : 'No change was made. Ask the current executive or Role1 to decide the temporary suspension or resumption. Respect existing holds.' }
      }
      if (request.operation === 'transfer_supervision') {
        if (issue.code !== 'mission_organization_conflict' || issue.outcome !== 'not_executed'
            || issue.reason !== 'stale_target') throw new Error('Organization owner returned an unknown supervision refusal')
        const read = (kind: string, value: unknown) => ({ tool: 'rh_mission_organization',
          arguments: { operation: 'read', input: { kind, id: text(value, 'supervision ' + kind) } } })
        return { status: 'rejected', operation_id: request.operation_id,
          error: { code: issue.code, reason: issue.reason, outcome: 'not_executed' },
          owner_read: originalOperationRead(request.operation_id),
          meaning: 'An assignment or an executive responsibility has changed. No family moved. Read the current records, reconsider the obligations and shared work, and use the new revision and payload_digest of each if still warranted.',
          correction: { read_calls: [...supervisionRoots(request.input).map(id => read('assignment', id)),
            read('responsibility', request.input.source_responsibility_id), read('responsibility', request.input.destination_responsibility_id)] } }
      }
      if (request.operation === 'set_work_state' || request.operation === 'prepare_successor' ||
          (request.operation === 'revise_assignment' && issue.code === 'mission_organization_conflict')) {
        const { target_kind: kind, target_id: id } = request.operation === 'revise_assignment'
          ? { target_kind: 'assignment', target_id: request.input.assignment_id } : request.input
        if (issue.code !== 'mission_organization_conflict' || issue.outcome !== 'not_executed'
            || !(issue.reason === 'stale_target' || (request.operation === 'prepare_successor' && issue.reason === 'identity_in_use'))
            || (kind !== 'assignment' && kind !== 'responsibility') || typeof id !== 'string' || !id.trim()) {
          throw new Error('Organization owner returned an unknown direction refusal')
        }
        return { status: 'rejected', operation_id: request.operation_id,
          error: { code: issue.code, reason: issue.reason, outcome: 'not_executed' },
          owner_read: originalOperationRead(request.operation_id),
          meaning: issue.reason === 'stale_target'
            ? 'The expected revision or digest is stale. Read the target and reconsider the current holder and lifecycle. If still warranted, use revision and payload_digest from the same row as expected_revision and expected_payload_digest in a new call.'
            : 'A successor identity is already in use. Check the target and any earlier preparation via original_operation before deciding whether another successor is needed. A new preparation requires both a fresh participant_id and a fresh launch_id.',
          correction: { read_call: { tool: 'rh_mission_organization', arguments: { operation: 'read', input: { kind, id } } } } }
      }
      if (!['assign_work', 'revise_assignment', 'commission_a1_review'].includes(request.operation)) {
        throw new Error('Organization owner returned an unexpected assignment refusal')
      }
      const correction = formalCorrection(issue.code)
      if (correction && issue.outcome === 'not_executed') {
        const revision = typeof issue.revision === 'number' && Number.isSafeInteger(issue.revision) && issue.revision > 0
          ? { revision: issue.revision } : {}
        return { status: 'rejected', operation_id: request.operation_id,
          error: { code: issue.code, outcome: 'not_executed', ...revision },
          owner_read: originalOperationRead(request.operation_id), meaning: correction,
          correction: { usage_call: { tool: 'rh_mission_organization', arguments: { operation: 'usage', input: { for_operation: request.operation } } } } }
      }
      const refusal = intermediateSecondJudgmentUnneeded(issue, 'not_executed')
      if (!refusal || request.operation === 'commission_a1_review') throw new Error('Organization owner returned an unknown refusal')
      return unnecessaryAdmitterReceipt(request.operation_id, 'not_executed', refusal.reviewHandle)
    }
    if (this.overlapsSupervision(request)) return {
      status: 'rejected', operation_id: request.operation_id,
      error: { code: 'mission_organization_conflict', reason: 'overlapping_supervision', outcome: 'not_executed' },
      owner_read: originalOperationRead(request.operation_id),
      meaning: 'Another direction is settling on this supervision path. No hold or change was requested for this call. Recheck the current assignment and executive responsibilities before deciding whether to submit a new direction.' }
    if (placement && !this.teamProposalMatches(request, proposed)) return { status: 'rejected', operation_id: request.operation_id,
      error: { code: 'mission_organization_conflict', reason: 'placement_changed', outcome: 'not_executed' } }
    this.preparingDirections.set(request.operation_id, request)
    const targets: JsonObject[] = []
    // A pure supervision change moves the Core authorization path atomically.
    // It reissues no instruction, changes no execution permission or lifecycle,
    // and must never acquire a native hold or reset a parked decision. Other
    // changes already racing this one still use their own actual scope.
    for (const value of (Array.isArray(proposed.proposed_changes) ? proposed.proposed_changes : [])) {
      const change = object(value, 'proposed organization change')
      const kind = text(change.record_kind, 'proposed kind'), id = text(change.record_id, 'proposed identity')
      const before = this.organization.get(`${kind}:${id}`)?.document
      const after = object(change.document, 'proposed document')
      if (supervisionMove(request.operation) && kind === 'participant' && after.status === 'active') {
        const execution = this.state.executionForPoll(text(after.execution_id, 'materialized supervision member'))
        // A blocked participant awaiting handoff must retain the exact
        // supervising authority observed at the two held cuts. This refusal
        // belongs only to the proposed move, never to continuing research or
        // to the responsible executive's existing succession controls.
        if (execution?.pendingStoppedRecovery || ['uncertain', 'blocked'].includes(execution?.turnProgress?.state ?? '')) {
          return { status: 'rejected', operation_id: request.operation_id,
            error: { code: 'mission_organization_conflict', reason: 'recovery_unsettled', outcome: 'not_executed' },
            owner_read: originalOperationRead(request.operation_id),
            meaning: 'The current family has unresolved execution recovery. Reconcile it under the current executive first, then inspect the assignment and authorities again. No hold or supervision change was made.' }
        }
      }
      if (!before) continue
      const fields = kind === 'participant' ? ['status'] : kind === 'assignment' ? ['instructions', 'lifecycle', 'formal_scope'] : kind === 'responsibility' ? ['mandate', 'lifecycle'] : []
      if (!supervisionMove(request.operation)
          && fields.some(field => JSON.stringify(before[field]) !== JSON.stringify(after[field]))) targets.push({ kind, id })
    }
    const affected = this.executions().filter(execution => targets.some(target => this.scopeIncludes(execution, String(target.kind), String(target.id))))
    await this.directions.admit(request, binding)
    const planned = await this.directions.planned(request.operation_id, { preflight: { owner_result: proposed, affected_targets: targets }, execution_ids: affected.map(execution => execution.executionId) })
    // A startup already admitted under the unchanged Core authority finishes
    // before this direction acquires its native hold. Otherwise its final
    // activation could release the hold being established for this direction.
    // New starts see pendingDirections synchronously after this loop ends.
    while (true) {
      const starting = this.directionExecutions(planned).flatMap(id => this.starts.get(id) ?? [])
      if (starting.length === 0) break
      await Promise.allSettled(starting)
    }
    this.pendingDirections.set(request.operation_id, planned)
    this.directionsNotDispatchedHere.add(request.operation_id)
    try {
      await this.holdDirection(planned)
      const committed = await this.requireControl().admit(() => {
        // A changed family, appointment, control restriction or succession
        // while queued settles as never dispatched under the original id.
        if (placement && !this.teamProposalMatches(request, proposed)) throw new Error('Placement changed before dispatch')
        this.directionsNotDispatchedHere.delete(request.operation_id)
        return timeParticipantStage(timings, 'bridge_call', () => this.bridge.executeOrganizationOperation(request, binding ?? undefined, placement, signal))
      }, 'ordered', timings)
      this.confirmTeamOutcome(planned, committed)
      const original = await this.directions.committed(request.operation_id, committed)
      this.pendingDirections.set(request.operation_id, original)
      this.applyChanges(committed)
      await this.applyDirection(original)
      return committed
    } catch (error) {
      // The durable pending record keeps all holds and the original ID. Recovery
      // reads that owner outcome; it never resubmits the scientific direction.
      this.wake()
      throw error
    }
  }

  private async holdDirection(record: ParticipantDirectionRecord): Promise<void> {
    if (!record.plan) throw new Error('Direction has no retained authorized preflight')
    for (const id of this.directionExecutions(record)) {
      let execution = this.lookupExecution(id)
      if (!execution || ['retired', 'failed', 'completed', 'dispatch_prepared', 'dispatch_authorized'].includes(execution.phase)) continue
      if (this.starts.has(id)) await this.starts.get(id)
      execution = this.lookupExecution(id)!
      if (!this.boundaries.has(id) && execution.nativeThreadId !== null) await this.startExecution(execution, true, true)
      const boundary = this.boundaries.get(id)
      if (!boundary || execution.nativeThreadId === null) throw new Error('Affected native execution admission is unresolved')
      const control = await boundary.holdManagedParticipant(execution.nativeThreadId)
      if (!control.held || control.executionId !== id) throw new Error('Affected native admission hold was not established')
    }
  }

  private async applyDirection(record: ParticipantDirectionRecord): Promise<void> {
    const original = record.original_result
    if (!original || !Array.isArray(original.changes)) return
    this.applyChanges(original)
    const deliveries = await this.requireTools().organizationChanged({ operationId: record.operation_id, operation: record.request.operation,
      ...(record.binding === null ? { binding: null } : {}), changes: original.changes, request: record.request, result: original.result })
    const dispositions: JsonObject[] = []
    for (const id of this.directionExecutions(record)) {
      let execution = this.lookupExecution(id)
      if (!execution) continue
      await this.refreshExecutionAuthority(execution)
      execution = this.lookupExecution(id)
      if (!execution) continue
      const disposition = this.disposition(execution)
      const boundary = this.boundaries.get(id)
      if (disposition === 'stop' || disposition === 'suspend' || this.requireControl().blocked() || this.stopping) {
        const transfer = disposition === 'stop' && execution.role === 'researcher'
          && record.request.operation === 'transfer_responsibility'
          && record.request.input.target_kind === 'assignment' && record.request.input.target_id === execution.assignmentId
          && record.request.input.expected_holder_participant_id === execution.participantId
        const effective = this.currentResponsibility(execution)
        await this.updateExecution(id, { disposition, ...(transfer ? { transferOperationId: record.operation_id,
          ...(effective !== execution.responsibilityId ? { transferResponsibilityId: effective } : {}) } : {}) })
        dispositions.push({ execution_id: id, disposition, admission: 'held_until_owner_disposition' })
        continue
      }
      const delivery = deliveries.find(value => value.execution_id === id)
      if (execution.phase === 'completed') {
        // recordNativeCompletion established drained terminal cognition, not a
        // completed assignment. Keep the notice's actual delivery state without
        // requiring this old execution to receive input or releasing it again.
        // Other affected executions still reconcile below; a new execution uses
        // the effective assignment at its ordinary materialization boundary.
        dispositions.push({ execution_id: id, disposition, admission: 'completed_execution', arrival: delivery ?? null })
        continue
      }
      if (boundary && execution.nativeThreadId !== null) {
        if (!delivery || delivery.state !== 'accepted') return
        // Presentation is established, not comprehension. The arriving owner
        // direction is in the native input before any new affected action.
        const native = await boundary.readManagedParticipantState(execution.nativeThreadId)
        if (native.freshness !== 'fresh') return
        if (continuesResearch(execution) && native.control?.held && native.control.custodyId === execution.nativeCustodyId) {
          // Rebind the current assignment at the existing held boundary. The
          // original dispatch is part of the historical record and stays put.
          await this.deliverCurrentRuntimePolicy(id, { executionId: id, threadId: execution.nativeThreadId, mode: 'turn',
            custodyId: native.control.custodyId })
          await this.state.updateExecution(id, stored => {
            const p = stored.turnProgress!
            delete p.decision
            p.revisionPending = true
            stored.updatedAt = new Date().toISOString()
          })
          this.nativeChanged.add(id)
        }
        if (!this.requireControl().blocked() && !this.stopping
            && !this.directionBlocks(execution, record.operation_id) && !this.calculationRegistrationHolds.has(id)
            && this.helperRetirementsPending.get(id) !== 'owned'
            && native.lifecycle === 'active') await boundary.releaseManagedParticipant(execution.nativeThreadId)
        // A scope-suspended participant receives the noncognitive owner notice
        // while held. Its ordinary resume follows after this direction settles;
        // a direction-only release must not pretend that it activated the Goal.
      }
      dispositions.push({ execution_id: id, disposition, arrival: delivery ?? null })
    }
    await this.directions.markApplied(record.operation_id, { dispositions, deliveries, atomic_core_native_effect: false })
    this.pendingDirections.delete(record.operation_id)
    this.wake()
  }

  private async reconcileDirection(record: ParticipantDirectionRecord): Promise<void> {
    if (record.original_result !== null) { await this.applyDirection(record); return }
    const invocation = this.directionsNotDispatchedHere.has(record.operation_id)
      ? { state: 'never_dispatched' as const, evidence: { source: 'this_host_has_not_called_the_original_owner', operation_id: record.operation_id } }
      : await this.bridge.originalOrganizationInvocation(record.operation_id)
    // Read after positive invocation settlement. An earlier empty snapshot could
    // precede a late commit by a child that was still running at that earlier cut.
    const recovered = await this.bridge.readOrganization({ mode: 'original_operation', id: record.operation_id })
    if (recovered.state === 'organization_operation_recorded') {
      const command = object(recovered.original_command_result, 'original organization command')
      const envelope = object(command.result, 'original organization result')
      const organization = object(envelope.organization, 'original organization receipt')
      const original: JsonObject = { status: 'completed', operation_id: record.operation_id, operation: record.request.operation,
        result: organization.result, changes: organization.changes ?? envelope.changes ?? [] }
      if (record.binding === null && (recovered.original_binding !== null || recovered.operation_id !== record.operation_id
          || recovered.mission_id !== this.config.missionId || organization.binding !== null || organization.mission_id !== this.config.missionId)) {
        throw new Error('Unbound automatic placement receipt')
      }
      this.confirmTeamOutcome(record, original)
      const committed = await this.directions.committed(record.operation_id, original)
      this.pendingDirections.set(record.operation_id, committed)
      await this.applyDirection(committed)
    } else if (recovered.state === 'no_committed_effects' && ['never_dispatched', 'reaped'].includes(invocation.state)) {
      for (const id of this.directionExecutions(record)) {
        const execution = this.lookupExecution(id)
        if (!execution) continue
        await this.refreshExecutionAuthority(execution)
        const boundary = this.boundaries.get(id)
        if (boundary && execution.nativeThreadId !== null && !this.requireControl().blocked() && !this.stopping
            && ['continue', 'prepare'].includes(this.disposition(execution))
            && !this.directionBlocks(execution, record.operation_id) && !this.calculationRegistrationHolds.has(id)) {
          const native = await boundary.readManagedParticipantState(execution.nativeThreadId)
          if (native.freshness !== 'fresh') return
          if (native.lifecycle === 'active' && !this.requireControl().blocked() && !this.stopping
              && this.helperRetirementsPending.get(id) !== 'owned'
              && !this.directionBlocks(execution, record.operation_id) && !this.calculationRegistrationHolds.has(id)) {
            await boundary.releaseManagedParticipant(execution.nativeThreadId)
          }
        }
      }
      await this.directions.markNotCommitted(record.operation_id, { operation_id: record.operation_id,
        noncommit_established: true, invocation, owner_readback: recovered, request_replayed: false })
      this.pendingDirections.delete(record.operation_id)
      this.directionsNotDispatchedHere.delete(record.operation_id)
      this.wake()
    }
    // An absent record while an original owner could still be completing is not
    // promoted into noncommit and never licenses an automatic repeat.
  }

  private requireTools(): ParticipantToolOwners {
    if (!this.toolOwners) throw new Error('Participant tool owners unavailable')
    return this.toolOwners
  }
  private requireControl(): ParticipantOperationalControl {
    if (!this.control) throw new Error('Participant operational owner unavailable')
    return this.control
  }

  private async capture(executionId: string, observation: GoalEpochNativeMaterialObservation, context: GoalEpochOperationContext): Promise<GoalEpochNativeMaterialCustodyOutcome | void> {
    const execution = this.lookupExecution(executionId)
    const rootObservation = observation.childThreadId === observation.rootThreadId
    if (!execution || execution.nativeThreadId === null || execution.nativeThreadId !== context.rootThreadId
        || observation.rootThreadId !== execution.nativeThreadId || context.callerThreadId !== observation.childThreadId
        || (context as GoalEpochOperationContext & { executionId?: string }).executionId !== executionId
        || (rootObservation ? context.depth !== 0 || context.parentThreadId !== null || observation.parentThreadId !== observation.rootThreadId
          : context.depth < 1 || context.parentThreadId !== observation.parentThreadId || observation.parentThreadId === observation.childThreadId)) {
      throw new Error('Material observation has no exact execution custody or native lineage')
    }
    // Core keys custody to the native observation, independent of the active
    // turn when its settlement eventually reaches the front of the queue.
    const timings = this.observer ? new ParticipantTimings() : undefined
    const finish = timings?.start('host_total')
    const custodyContext = { ...context, turnId: null }
    let failed = true
    try {
      // Core authenticates custody through the independently managed parent.
      // Native authorship remains distinct; neither a child thread nor its text
      // acquires the parent's scientific mutation authority.
      const output = await this.requireControl().settle(() => timeParticipantStage(timings, 'bridge_call', () => {
        const binding = this.binding(execution)
        const material = {
          observation_id: observation.observationId, material_kind: observation.materialKind, content: observation.content,
          native_lineage: { root_thread_id: observation.rootThreadId, parent_thread_id: observation.parentThreadId,
            child_thread_id: observation.childThreadId },
        }
        if (!this.observer) return this.bridge.captureParticipantMaterialObservation(material, binding)
        const stages = ownerTimingObserver(this.observer, binding, custodyContext, observation.observationId, 'rh_native_material_capture')
        return this.bridge.captureParticipantMaterialObservation(material, binding, undefined, stages)
      }), 'scientific_material', timings)
      if (typeof output.material_id !== 'string' || !output.material_id.startsWith('capture:') || output.material_id.length === 8
          || !Number.isSafeInteger(output.revision) || Number(output.revision) < 1
          || output.custody_status !== 'store_cas_verified' || output.canonical_effect !== 'none') {
        throw new Error('Participant native material capture returned no verified custody receipt')
      }
      failed = false
      return { status: 'captured', observationId: observation.observationId,
        captureRef: { materialId: output.material_id, revision: Number(output.revision) } }
    } catch (error) {
      await this.state.update(state => { state.materialCustodyFailures.push({ execution_id: executionId, participant_id: execution.participantId, observation_id: observation.observationId, material_kind: observation.materialKind, error: wireError(error) }) })
      throw error
    } finally {
      finish?.(failed)
      if (this.observer) timings?.publishMaterial(this.observer, executionId, custodyContext, observation.observationId)
    }
  }

  private async diagnostic(executionId: string, event: GoalEpochDiagnosticEvent): Promise<void> {
    this.nativeChanged.add(executionId)
    this.observer?.observeGoalDiagnostic(event, executionId)
    if (event.newGoalStatus === 'usageLimited' || event.errorSubtype === 'usageLimitExceeded') {
      await this.requireControl().quotaSuspended({ execution_id: executionId, native_thread_id: event.rootThreadId, observed_at: new Date().toISOString(), diagnostic: event as unknown as JsonObject })
    }
    this.wake()
  }

  private async terminated(executionId: string, context: GoalEpochStopContext): Promise<void> {
    const execution = this.lookupExecution(executionId)
    if (!execution) throw new Error('Unknown terminated participant')
    this.nativeChanged.add(executionId)
    if (context.reason === 'usage_limited') {
      await this.requireControl().quotaSuspended({ execution_id: executionId, native_thread_id: execution.nativeThreadId, reason: context.reason, observed_at: new Date().toISOString() })
    }
    this.wake()
  }

  private async reportExecution(execution: ParticipantExecutionRecord, state: 'running' | 'suspended' | 'stopped' | 'failed'): Promise<void> {
    await this.requireControl().settle(async () => {
      const current = this.lookupExecution(execution.executionId)
      if (!current || current.participantId !== execution.participantId || current.nativeThreadId !== execution.nativeThreadId
          || current.nativeCustodyId !== execution.nativeCustodyId) return
      const phases: ParticipantExecutionRecord['phase'][] = state === 'stopped' ? ['completed', 'retiring', 'execution_custody', 'retired'] : [state]
      if (!phases.includes(current.phase)) return
      const participant = this.row('participant', current.participantId)
      if (participant.document.execution_state === state) {
        this.deferredRunningReports.delete(current.executionId)
        return
      }
      // Parallel stop callers recheck the current custody and state inside the
      // same lane as admitted scientific writes. An uncertain reply retains
      // this exact report identity; it does not become a fresh random effect.
      const id = operationId(current.executionId, JSON.stringify({ kind: 'report_execution', state,
        native_custody_id: current.nativeCustodyId, participant_revision: participant.revision, participant_digest: participant.payload_digest }))
      let value: JsonObject
      try {
        value = await this.retainedOrganizationOperation({ operation_id: id, operation: 'report_execution', input: {
          participant_id: current.participantId, execution_id: current.executionId, native_thread_id: text(current.nativeThreadId, 'reported execution'), execution_state: state,
        } })
      } catch (error) {
        if (state !== 'running' || !organizationReadBusy(error, 'original_operation')) throw error
        // The native activation was confirmed. Only the report's read of its
        // original outcome was busy. Release the lane; the scheduler will
        // reconcile this report against the then-current custody and revision.
        if (!this.deferredRunningReports.has(current.executionId)) process.stderr.write(`${JSON.stringify({
          subsystem: 'participant_running_report', status: 'waiting_for_store', execution_id: current.executionId,
          operation_id: id, ...this.describeFailure(error),
        })}\n`)
        this.deferredRunningReports.add(current.executionId)
        return
      }
      this.applyChanges(value)
      this.deferredRunningReports.delete(current.executionId)
    })
  }

  /** A final typed failure can arrive while the barrier drains the family.
   * Check both sides of the park and retain the original retry time. */
  private async retainHeldSamplingAdvice(id: string, observed: ManagedParticipantState): Promise<void> {
    if (!observed.control?.held || observed.latestTurn?.status !== 'failed') return
    const current = this.lookupExecution(id)
    if (!current || !currentResearchBinding(current, observed)) return
    const delay = samplingDelay(current, observed, Date.now())
    if (!delay || isDeepStrictEqual(current.turnProgress?.delay, delay)) return
    await this.state.updateExecution(id, row => {
      if (!row.turnProgress || !currentResearchBinding(row, observed)
          || !isDeepStrictEqual(row.turnProgress, current.turnProgress)) return false
      row.turnProgress.delay = delay
      if (!row.turnProgress.pending) row.turnProgress.state = 'cooldown'
      row.updatedAt = new Date().toISOString()
      return true
    })
  }

  private async recordNativeCompletion(execution: ParticipantExecutionRecord, actual: ManagedParticipantState): Promise<boolean> {
    if (!drainedNativeCompletion(execution, actual)) return false
    const terminal = operationalNativeReadback(actual)
    if (execution.phase !== 'completed') {
      if (continuesResearch(execution)) return false
      await this.updateExecution(execution.executionId, { phase: 'completed', lastNativeState: terminal })
      await this.closeFormalReviewPeerSession(execution.executionId)
      await this.reportExecution(execution, 'stopped')
    } else if (!execution.lastNativeState || !isDeepStrictEqual(withoutNativeReadTime(execution.lastNativeState), withoutNativeReadTime(terminal))) {
      // A held terminal family may have physically parked since the first observation.
      await this.updateExecution(execution.executionId, { lastNativeState: terminal }, current => current.phase === 'completed'
        && current.nativeThreadId === actual.threadId && current.nativeCustodyId === actual.control?.custodyId)
    }
    // Native completion closes this execution's cognitive work. It neither
    // completes an assignment nor establishes an RH claim in the shared owner.
    return true
  }

  private async closeNativeExecution(executionId: string, boundary: ParticipantNativeExecution): Promise<void> {
    this.operatorParkReceipts.delete(executionId)
    await this.closeFormalReviewPeerSession(executionId)
    const execution = this.state.executionForPoll(executionId)
    if (!execution) throw new Error('Native close has no retained execution')
    if (execution.nativeThreadId === null) { await boundary.stop(); return }
    if (execution.nativeCustodyId !== null && execution.closedNativeCustodies[execution.nativeCustodyId]) {
      if (!retainedHelperCustodyClosed(execution) || nativeOutputCollections(execution).some(collection => !isCollectionSettled(collection))) {
        throw new Error('Closed parent custody does not establish closure of its native helpers')
      }
      await boundary.stop()
      return
    }
    let retained = this.nativeCloseProofs.get(executionId)
    if (!retained) {
      await boundary.holdManagedParticipant(execution.nativeThreadId)
      const actual = await boundary.readManagedParticipantState(execution.nativeThreadId)
      const control = actual.control
      await this.reconcileHelperCustody(executionId, actual)
      const helpers = actual.internalHelpers ?? []
      // No await between these reads. Use the post-reconciliation family
      // once for both the closure check and each helper's command history.
      const reconciled = this.state.executionForPoll(executionId)!
      if (actual.freshness !== 'fresh' || actual.threadId !== execution.nativeThreadId || actual.executionId !== executionId
          || control === null || control.custodyId !== execution.nativeCustodyId || !control.held
          || actual.commandCoverage === 'recovered_partial' || control.unsupportedReason
          || actual.pendingOwnerOperations !== 0 || actual.uncertainInputs.length !== 0
          || control.admittedTools !== 0 || control.activeInference !== 0 || control.activeOwnerOperations !== 0
          || control.unresolvedCodeModeExecutions.length !== 0
          || actual.commands.some(command => !(command.status === 'declined' && command.processId === null)
            && (!['completed', 'failed'].includes(command.status) || command.descendantStatus !== 'settled'))
          || (control.familyAdmittedTools ?? 0) !== 0 || (control.familyActiveInference ?? 0) !== 0 || (control.familyActiveOwnerOperations ?? 0) !== 0
          || helpers.some(helper => helper.freshness !== 'fresh' || helper.control === null || !helper.control.held
            || helper.commandCoverage === 'recovered_partial' || helper.control.unsupportedReason
            || helper.pendingOwnerOperations !== 0 || helper.uncertainInputs.length !== 0
            || helper.control.admittedTools !== 0 || helper.control.activeInference !== 0 || helper.control.activeOwnerOperations !== 0
            || helper.control.unresolvedCodeModeExecutions.length !== 0
            || helper.commands.some(command => !(command.status === 'declined' && command.processId === null)
              && (!['completed', 'failed'].includes(command.status) || command.descendantStatus !== 'settled')))
          || nativeOutputCollections(reconciled).some(collection => !isCollectionSettled(collection))) {
        throw new Error('Native close has no current quiescent custody readback')
      }
      // A held RegularTask can retain its unfinished turn while waiting at the
      // admission boundary. Drained actual work permits physical closure; this
      // does not assert that the turn finished or discard its retained history.
      const prior = new Set(Object.values(execution.closedNativeCustodies).flatMap(custody => custody.commands.map(command => JSON.stringify([command.turnId, command.itemId]))))
      if (actual.unsubmittedInitialTurnSha256 && (actual.mode !== 'turn' || actual.latestTurn !== null || actual.activeTurnId !== null ||
          control.commandSequence !== 0 || control.blockedTools !== 0 || control.waitingInference !== 0 || actual.commands.length || helpers.length)) {
        throw new Error('Never-submitted turn conflicts with native close state')
      }
      const history = reconciled.nativeHelpers
      retained = { basis: { custodyId: control.custodyId, executionId, nativeThreadId: execution.nativeThreadId, finalCommandSequence: control.commandSequence,
        ...(actual.unsubmittedInitialTurnSha256 ? { unsubmittedInitialTurnSha256: actual.unsubmittedInitialTurnSha256 } : {}),
        commands: actual.commands.filter(command => !prior.has(JSON.stringify([command.turnId, command.itemId]))).map(command => structuredClone(command)) },
        helpers: helpers.filter(helper => !history?.[helper.threadId]?.closedNativeCustodies[helper.control!.custodyId])
          .map(helper => {
            const old = new Set(Object.values(history?.[helper.threadId]?.closedNativeCustodies ?? {})
              .flatMap(custody => custody.commands.map(command => JSON.stringify([command.turnId, command.itemId]))))
            return { custodyId: helper.control!.custodyId, executionId, nativeThreadId: helper.threadId,
              finalCommandSequence: helper.control!.commandSequence,
              commands: helper.commands.filter(command => !old.has(JSON.stringify([command.turnId, command.itemId]))).map(command => structuredClone(command)) }
          }), completed: null }
      this.nativeCloseProofs.set(executionId, retained)
    }
    // The held readback is retained before close. Only successful physical close
    // publishes closed custody; a lost/rejected close never becomes that proof.
    await boundary.stop()
    retained.completed ??= { ...retained.basis, closedAt: new Date().toISOString() }
    const completed = retained.completed
    if (retained.helpers.length > 0) await this.state.recordClosedNativeHelpers({ executionId,
      rootNativeThreadId: completed.nativeThreadId, rootCustodyId: completed.custodyId,
      closed: retained.helpers.map(helper => ({ ...helper, closedAt: completed.closedAt })) })
    await this.state.updateExecution(executionId, current => {
      if (!current || current.nativeThreadId !== completed.nativeThreadId || current.nativeCustodyId !== completed.custodyId) {
        throw new Error('Native close binding changed before publication')
      }
      const previous = current.closedNativeCustodies[completed.custodyId]
      if (previous && JSON.stringify(previous) !== JSON.stringify(completed)) throw new Error('Original native close proof changed')
      current.closedNativeCustodies = { ...current.closedNativeCustodies, [completed.custodyId]: completed }
    })
    this.nativeCloseProofs.delete(executionId)
  }

  private async executionStopIdentity(execution: ParticipantExecutionRecord): Promise<string> {
    const pause = await this.requireControl().pauseOperationIdentity()
    if (pause !== null) return pause
    const target = this.row(execution.assignmentId === null ? 'responsibility' : 'assignment', execution.assignmentId ?? execution.responsibilityId)
    const participant = this.row('participant', execution.participantId)
    // This identifies the Host's response to exact current owner revisions. It
    // is not represented as the original scientific command that created them.
    return operationId(execution.executionId, JSON.stringify({ kind: 'operational_stop_for_current_disposition',
      target: [target.record_kind, target.record_id, target.revision, target.payload_digest],
      participant: [participant.record_id, participant.revision, participant.payload_digest] }))
  }

  private automaticParkReason(execution: ParticipantExecutionRecord): 'usage_limited' | 'operator_stop' {
    return !this.stopping && !this.closing && this.requireControl().quotaOnlyBlocked?.()
      && !['stop', 'suspend'].includes(this.disposition(execution)) ? 'usage_limited' : 'operator_stop'
  }

  /** At release, refresh only the original author’s calculations retained through this
   * quota hold. A receipt issue belongs to that author and cannot delay another worker. */
  private async deliverQuotaCalculationUpdates(execution: ParticipantExecutionRecord, nativeThreadId: string, boundary: ParticipantNativeExecution): Promise<void> {
    const held = execution.lastNativeState
    if (!held || !['inference_held_with_local_compute', 'inference_held_with_unverified_result'].includes(String(held.state))) return
    const calculations = object(held.calculations, 'held calculations')
    const unverified = new Set((Array.isArray(calculations.unverified_terminals) ? calculations.unverified_terminals : [])
      .map(entry => object(entry, 'terminal calculation').calculationId))
    const binding = { ...this.binding(execution), nativeThreadId }
    for (const entry of Array.isArray(calculations.calculations) ? calculations.calculations : []) {
      const row = object(entry, 'quota calculation')
      if (!row.target || object(row.target, 'original calculation target').nativeThreadId !== nativeThreadId
          || (row.state !== 'continuing' && !unverified.has(row.calculation_id))) continue
      const id = text(row.calculation_id, 'calculation ID')
      const read = { action: 'continuation', execution_id: execution.executionId, calculation_id: id }
      let status = unverified.has(id) ? 'The original command exited without a verified result.' : 'Current result requires an exact read.'
      try {
        const result = await this.requireTools().calculation(read, binding, operationId(execution.executionId, 'quota_calculation_read:' + id))
        if (result.state === 'completed' || result.state === 'saved') status = 'Verified workload receipt: ' + result.state + '.'
        else if (result.state === 'exited_without_verified_result') status = 'The original command exited without a verified result.'
        else if (result.state === 'pending' && (result.reason === 'registered_local_calculation_running'
          || result.reason === 'registered_local_calculation_continues_during_quota')) status = 'The original command was still running at the latest read.'
      } catch { /* The exact original read remains available to its author. */ }
      try {
        await deliverHeldCalculationUpdate({ boundary, operations: this.operations, binding },
          'Provider quota hold update for your registered calculation. ' + status + ' Read its current outcome and available files with rh_mission_calculation ' + JSON.stringify(read))
      } catch { this.unconfirmedAuthorNotice(execution.executionId, nativeThreadId) }
    }
  }

  private heldForQuota(execution: ParticipantExecutionRecord): boolean {
    const outcome = execution.lastNativeState
    if (!outcome || execution.phase !== 'suspending' || !this.boundaries.has(execution.executionId)
        || !['inference_held_with_local_compute', 'inference_held_with_unverified_result'].includes(String(outcome.state))) return false
    const participant = object(outcome.participant, 'held participant')
    const control = object(participant.control, 'held native control')
    return participant.threadId === execution.nativeThreadId && participant.executionId === execution.executionId
      && participant.freshness === 'fresh' && control.custodyId === execution.nativeCustodyId && control.held === true
  }

  private async parkExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution,
    reason: 'usage_limited' | 'operator_stop', pauseId: string, schedulerRecheck = false,
    deliberateStop = reason === 'operator_stop'): Promise<JsonObject> {
    const release = this.nativeReleases.get(execution.executionId)
    if (release) {
      await release
      // A retained execution needs another stop pass. Never use the old
      // boundary after its release or apply this park to a replacement.
      const current = this.state.executionForPoll(execution.executionId)
      return { status: current?.phase === 'retired' ? 'retired' : 'pending' }
    }
    const id=execution.executionId, prior=this.parks.get(id)
    const park=async()=>{
      const current=this.state.executionForPoll(id)
      if (!current || current.nativeThreadId!==execution.nativeThreadId || current.nativeCustodyId!==execution.nativeCustodyId
          || this.boundaries.get(id)!==boundary) throw new Error('Participant native binding changed before parking')
      // A scheduler may have seen an active worker just before an explicit
      // pause parked it. Repeat the scheduler's own ordinary eligibility test
      // inside the worker lane before issuing another native park.
      if (schedulerRecheck && current.lastNativeState && (current.phase === 'suspended' ||
          (current.phase === 'completed' && current.lastNativeState.lifecycle === 'suspended'))) return structuredClone(current.lastNativeState)
      return this.parkCurrentExecution(current,boundary,reason,pauseId,deliberateStop)
    }
    const active=prior ? prior.then(park,park) : park()
    this.parks.set(id,active)
    try { return await active }
    finally { if (this.parks.get(id)===active) this.parks.delete(id) }
  }

  private async parkCurrentExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution,
    reason:'usage_limited'|'operator_stop',pauseId:string,deliberateStop:boolean):Promise<JsonObject> {
    let site = 'start_parking'
    try {
      const threadId = text(execution.nativeThreadId, 'park identity')
      // Recheck independent owners even for finished work. Starting the check
      // cannot overturn a completion that another pause or cold start may read.
      if (execution.phase !== 'completed') {
        await this.state.recordSuspending(execution.executionId, threadId, execution.nativeCustodyId, pauseId)
      }
      site = 'hold_native'
      await this.closeFormalReviewPeerSession(execution.executionId)
      await boundary.holdManagedParticipant(threadId)
      site = 'reconcile_input'
      await this.requireTools().reconcileInput(execution.executionId)
      const pending = this.state.executionForPoll(execution.executionId)?.turnProgress?.pending
      if (pending) await this.reconcileResearchTurn(execution.executionId, threadId, boundary, pending)
      site = 'stop_calculations'
      const quotaOnly = reason === 'usage_limited' && this.automaticParkReason(execution) === 'usage_limited'
      const stopDeliberately = !quotaOnly && deliberateStop
      const calculations = await this.requireTools().stopCalculations(execution.executionId, pauseId, undefined, quotaOnly,
        stopDeliberately ? { stopUnregisteredCommands: true } : undefined)
      site = 'collect_native_outputs'
      const nativeOutputs = await this.nativeOutputs.collect(execution.executionId,
        stopDeliberately ? { terminateContinuing: true } : undefined)
      site = 'read_held_participant'
      const held = await boundary.readManagedParticipantState(threadId)
      const heldExecution = this.state.executionForPoll(execution.executionId)!
      await this.retainHeldSamplingAdvice(execution.executionId, held)
      const completedBeforePark = held.control?.held === true && drainedNativeCompletion(heldExecution, held)
      site = 'park_native'
      const planned = reason === 'operator_stop' && this.requireControl().isPlannedPause(pauseId)
      const continuing: ManagedParticipantContinuingCommand[] = []
      if (quotaOnly && calculations.status === 'continuing_local' && Array.isArray(calculations.continuing_targets)) {
        for (const item of calculations.continuing_targets) {
          const target = object(item, 'continuing calculation target')
          continuing.push({ executionId: text(target.executionId, 'execution'), nativeThreadId: text(target.nativeThreadId, 'thread'),
            custodyId: text(target.custodyId, 'custody'), turnId: text(target.turnId, 'turn'),
            itemId: text(target.itemId, 'command'), processId: text(target.processId, 'process') })
        }
      }
      const parked = await boundary.parkManagedParticipant(threadId, reason, planned ? pauseId : undefined, continuing)
      await this.retainHeldSamplingAdvice(execution.executionId, parked.participant)
      const outcome: JsonObject = { state: parked.state, participant: operationalNativeReadback(parked.participant), calculations, nativeOutputs, pause_operation_id: pauseId }
      const settled = parked.state === 'parked' && calculations.status === 'ready' && nativeOutputs.status === 'ready'
      const liveQuota = quotaOnly && nativeOutputs.status === 'ready' && this.automaticParkReason(execution) === 'usage_limited'
      const inferenceHeld = liveQuota && ((parked.state === 'inference_held_with_local_compute' && continuing.length > 0)
        || (parked.state === 'parked' && calculations.status === 'local_terminal_unverified'))
      if (inferenceHeld && parked.state === 'parked') outcome.state = 'inference_held_with_unverified_result'
      if (!inferenceHeld && parked.state === 'inference_held_with_local_compute') outcome.state = 'retained_execution'
      // The pause still settles every independent owner. A verified terminal
      // family has no cognitive work to suspend or later resume.
      site = 'confirm_parked_completion'
      if (settled && completedBeforePark && await this.recordNativeCompletion(this.state.executionForPoll(execution.executionId)!, parked.participant)) {
        this.suspendRecheckBackoff.delete(execution.executionId)
        return outcome
      }
      const phase = settled ? 'suspended' : 'suspending'
      if (settled || inferenceHeld) this.suspendRecheckBackoff.delete(execution.executionId)
      await this.updateExecution(execution.executionId, { phase, lastNativeState: outcome })
      site = 'report_suspended'
      if (settled || inferenceHeld) await this.reportExecution(execution, 'suspended')
      return outcome
    } catch (error) {
      this.recordFailureSite(error, this.lookupExecution(execution.executionId) ?? execution, site)
      throw error
    }
  }

  private static readonly TERMINAL_OR_STALLED_LINE_STATES = new Set([
    'completed',
    'suspended',
    'withdrawn',
    'closed',
    'stopped',
    'failed',
  ])

  private updateRole1CollaborationFromSnapshot(
    snapshot: ReturnType<typeof requireMissionHostSnapshot>,
  ): JsonObject {
    const currentState = snapshot.current_state as unknown as JsonObject
    const contract = missionLaunchContract(currentState, this.config)
    this.currentRole1Collaboration = contract.role1Collaboration ?? { mode: 'solo' }
    const missionRec =
      currentState.mission && typeof currentState.mission === 'object' ? (currentState.mission as JsonObject) : null
    const strategyRec =
      currentState.strategy && typeof currentState.strategy === 'object' ? (currentState.strategy as JsonObject) : null
    const strategyRef =
      strategyRec?.reference && typeof strategyRec.reference === 'object'
        ? (strategyRec.reference as JsonObject)
        : null
    this.currentStrategyRef = strategyRef
    return {
      authorization_cut: snapshot.authorization_cut as unknown as JsonObject,
      mission_reference: (missionRec?.reference ?? null) as JsonObject | null,
      strategy_reference: strategyRef,
    }
  }

  private resolveTargetAssignmentRole(operation: string, input: Record<string, unknown>): string | null {
    let assignmentId: string | null = null
    if (operation === 'revise_assignment' && typeof input.assignment_id === 'string') {
      assignmentId = input.assignment_id
    } else if (
      operation === 'set_work_state' &&
      input.target_kind === 'assignment' &&
      typeof input.target_id === 'string'
    ) {
      assignmentId = input.target_id
    }
    if (!assignmentId) return null
    const assignment = this.organization.get(`assignment:${assignmentId}`)?.document
    if (!assignment) return null
    if (typeof assignment.role === 'string' && assignment.role.length > 0) {
      return assignment.role
    }
    const holderId =
      typeof assignment.current_holder_participant_id === 'string'
        ? assignment.current_holder_participant_id
        : null
    if (holderId) {
      const holder = this.organization.get(`participant:${holderId}`)?.document
      if (holder && typeof holder.role === 'string' && holder.role.length > 0) {
        return holder.role
      }
    }
    return null
  }

  private async checkRole1StrategicWriteGate(
    execution: ParticipantExecutionRecord,
    call: DynamicToolCall,
    originalId: string,
    tool: 'rh_mission' | 'rh_mission_organization',
    operation: string,
    input: Record<string, unknown>,
    helper: boolean,
  ): Promise<{ rejection: JsonObject | null; authorizedRunId: string | null; targetAssignmentRole: string | null }> {
    if (
      helper ||
      execution.role !== 'role1' ||
      this.currentRole1Collaboration.mode !== 'paired' ||
      !this.toolOwners?.peerDiscuss
    ) {
      return { rejection: null, authorizedRunId: null, targetAssignmentRole: null }
    }
    const targetAssignmentRole = this.resolveTargetAssignmentRole(operation, input)
    if (!isRole1StrategicWriteLocked({ tool, operation, input, targetAssignmentRole })) {
      return { rejection: null, authorizedRunId: null, targetAssignmentRole }
    }
    const snapshot = requireMissionHostSnapshot(await this.bridge.hostSnapshot(), this.config)
    this.updateRole1CollaborationFromSnapshot(snapshot)
    const decision = this.toolOwners.peerDiscuss.authorizeStrategicWrite({
      holderGeneration: execution.participantId,
      turnId: call.turnId,
      tool,
      operation,
      inputArgs: input,
      targetAssignmentRole,
      policy: this.currentRole1Collaboration,
      currentStrategyRef: this.currentStrategyRef,
    })
    if (decision.allowed) {
      return {
        rejection: null,
        authorizedRunId: decision.reason === 'closed_deliberation' ? (decision.runId ?? null) : null,
        targetAssignmentRole,
      }
    }
    const openRun = decision.openRun
    const activeSplit = decision.activeSplit
    const nextActionInput = openRun
      ? (openRun.can_close === true
          ? {
              operation: 'close',
              run_id: openRun.run_id,
              expected_revision: openRun.revision,
              summary: '<concise summary of deliberation outcome>',
              ...(openRun.peer_verdict !== 'concur'
                ? { unresolved_disagreements: ['<acknowledge unresolved peer dissent>'] }
                : {}),
            }
          : {
              operation: 'exchange',
              run_id: openRun.run_id,
              expected_revision: openRun.revision,
              message: '<address peer independent assessment or objections>',
            })
      : {
          operation: 'begin',
          question: '<strategic or mathematical decision question>',
          draft: '<Role1 independent draft position (withheld until first exchange)>',
        }
    const message = openRun
      ? `Strategic write (${tool}:${operation}) is locked while peer deliberation run ${String(openRun.run_id)} is still open. Complete exchange rounds until peer emits PEER_VERDICT: CONCUR (or max_rounds with recorded dissent) and close the run before committing.`
      : activeSplit
        ? `Strategic write (${tool}:${operation}) is locked until paired Split -> Merge deliberation closes. A parallel peer split (${String(activeSplit.split_id)}, status=${String(activeSplit.status)}) is prepared; call begin to attach it, complete exchange, and close before committing.`
        : `Strategic write (${tool}:${operation}) is locked in paired Role1 mode until a Split -> Merge peer deliberation run (begin -> exchange -> close) closes for this commit window.`
    return {
      authorizedRunId: null,
      targetAssignmentRole,
      rejection: {
        status: 'rejected',
        operation_id: originalId,
        error: {
          code: 'peer_deliberation_required',
          outcome: 'not_executed',
          message,
        },
        ...(activeSplit ? { active_split: activeSplit } : {}),
        ...(openRun ? { open_run: openRun } : {}),
        correction: {
          next_call: {
            tool: PEER_DISCUSS_TOOL_NAME,
            arguments: nextActionInput,
          },
          incumbent_fallback_call: {
            tool: 'rh_mission_organization',
            arguments: {
              operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
              input: nextActionInput,
            },
          },
          required_flow:
            'begin (independent split or attach 1A parallel split) -> exchange (reveal draft & converge to PEER_VERDICT: CONCUR, or reach max_rounds with dissent) -> close -> commit strategic writes',
        },
        owner_read: originalOperationRead(originalId),
        meaning:
          'The Host rejected this strategic write before dispatching it because paired Role1 deliberation has not closed for this commit window. Read-only, rote, and formal-review operations remain unlocked.',
      },
    }
  }

  private activeRole1ExecutionForAutoSplit(): ParticipantExecutionRecord | null {
    const role1RespId = role1ResponsibilityId(this.config.missionId)
    const role1Resp = this.organization.get(`responsibility:${role1RespId}`)?.document
    const currentHolderId =
      typeof role1Resp?.current_holder_participant_id === 'string'
        ? role1Resp.current_holder_participant_id
        : null
    for (const execution of this.executions()) {
      if (execution.role !== 'role1' || execution.phase !== 'running' || execution.nativeThreadId === null) {
        continue
      }
      if (currentHolderId !== null && execution.participantId !== currentHolderId) {
        continue
      }
      return execution
    }
    return null
  }

  private computeStrategicLineTransitions(): string[] {
    const role1RespId = role1ResponsibilityId(this.config.missionId)
    const transitions: string[] = []
    for (const row of this.organization.values()) {
      if (row.record_kind !== 'responsibility' && row.record_kind !== 'assignment') continue
      if (row.record_kind === 'responsibility') {
        if (row.record_id === role1RespId || row.document.role === 'role1') continue
      } else {
        const directRole = typeof row.document.role === 'string' ? row.document.role : null
        const holderId =
          typeof row.document.current_holder_participant_id === 'string'
            ? row.document.current_holder_participant_id
            : null
        const holderRole =
          holderId && typeof this.organization.get(`participant:${holderId}`)?.document.role === 'string'
            ? (this.organization.get(`participant:${holderId}`)!.document.role as string)
            : null
        const effectiveRole = directRole ?? holderRole
        if (effectiveRole && PEER_FORMAL_REVIEW_ROLES.has(effectiveRole)) continue
      }
      const lifecycle = typeof row.document.lifecycle === 'string' ? row.document.lifecycle : ''
      const holderId =
        typeof row.document.current_holder_participant_id === 'string'
          ? row.document.current_holder_participant_id
          : null
      const holderDoc = holderId ? this.organization.get(`participant:${holderId}`)?.document : null
      const holderExecutionState =
        typeof holderDoc?.execution_state === 'string' ? holderDoc.execution_state : ''
      if (
        ParticipantMissionHost.TERMINAL_OR_STALLED_LINE_STATES.has(lifecycle) ||
        ParticipantMissionHost.TERMINAL_OR_STALLED_LINE_STATES.has(holderExecutionState)
      ) {
        transitions.push(`${row.record_id}:${lifecycle}:${holderExecutionState}`)
      }
    }
    transitions.sort()
    return transitions
  }

  private maybeTriggerRole1AutoSplit(mission: JsonObject): void {
    if (
      this.stopping ||
      this.closing ||
      this.closeoutAssignmentId !== null ||
      this.requireControl().blocked() ||
      this.currentRole1Collaboration.mode !== 'paired' ||
      !this.toolOwners?.peerDiscuss
    ) {
      return
    }
    const role1Execution = this.activeRole1ExecutionForAutoSplit()
    if (!role1Execution) return

    const resumeBoundary = role1Execution.nativeCustodyId ?? role1Execution.executionId
    const proofProgressKey = typeof mission.proof_progress_key === 'string' ? mission.proof_progress_key : ''
    const strategicLineTransitions = this.computeStrategicLineTransitions()
    const cutFingerprint = createHash('sha256')
      .update(JSON.stringify({ resumeBoundary, proofProgressKey, strategicLineTransitions }), 'utf8')
      .digest('hex')

    const prev = this.lastRole1AutoSplitSignal.get(role1Execution.participantId)
    if (prev && prev.cutFingerprint === cutFingerprint) return

    let triggerKind: PeerAutoSplitTriggerKind
    let triggerSummary: string
    if (!prev || prev.resumeBoundary !== resumeBoundary) {
      triggerKind = 'mission_resumed'
      triggerSummary = `Mission resumed (proof_progress=${proofProgressKey || 'none'}, terminal_or_stalled_lines=${strategicLineTransitions.length})`
    } else if (prev.proofProgressKey !== proofProgressKey) {
      triggerKind = 'proof_progress'
      triggerSummary = `Mission proof progress advanced (${prev.proofProgressKey || 'none'} -> ${proofProgressKey || 'none'})`
    } else {
      triggerKind = 'line_transition'
      const added = strategicLineTransitions.filter((item) => !prev.strategicLineTransitions.includes(item))
      triggerSummary = `Strategic research line transition observed: ${(added.length > 0 ? added : strategicLineTransitions).join(', ')}`
    }

    const peerDiscuss = this.toolOwners.peerDiscuss
    const binding = this.binding(role1Execution)
    const holderGeneration = role1Execution.participantId
    this.queue('role1-auto-split', async () => {
      try {
        if (this.stopping || this.closing || this.requireControl().blocked()) return
        const snapshot = requireMissionHostSnapshot(await this.bridge.hostSnapshot(), this.config)
        const storeCut = this.updateRole1CollaborationFromSnapshot(snapshot)
        if (this.currentRole1Collaboration.mode !== 'paired') return
        const res = await peerDiscuss.startParallelSplit({
          holderGeneration,
          caller: binding,
          policy: this.currentRole1Collaboration,
          storeCut,
          strategicOrientation: strategicPeerOrientation(snapshot.executive_orientation),
          cutFingerprint,
          triggerKind,
          triggerSummary,
        })
        if (
          res.status === 'started' ||
          res.status === 'already_completed' ||
          (res.status === 'already_active' && res.cutFingerprint === cutFingerprint)
        ) {
          this.lastRole1AutoSplitSignal.set(holderGeneration, {
            cutFingerprint,
            resumeBoundary,
            proofProgressKey,
            strategicLineTransitions,
          })
        }
      } catch (error) {
        process.stderr.write(
          `${JSON.stringify({ subsystem: 'role1_peer_auto_split', ...this.describeFailure(error) })}\n`,
        )
      }
    })
  }

  private async closeFormalReviewPeerSession(executionId: string): Promise<void> {
    const execution = this.state.executionForPoll(executionId)
    if (!execution || !PEER_FORMAL_REVIEW_ROLES.has(execution.role)) return
    await this.toolOwners?.peerDiscuss?.closeFormalReviewSession?.(executionId).catch(() => undefined)
  }

  private async checkFormalReviewPeerGate(
    execution: ParticipantExecutionRecord,
    binding: ParticipantBinding,
    call: DynamicToolCall,
    originalId: string,
    tool: 'rh_mission_a1_review' | 'rh_mission_admission' | 'rh_mission_organization',
    operation: string,
    helper: boolean,
    signal: AbortSignal,
  ): Promise<{ rejection: JsonObject | null; authorizedRunId: string | null; formalMeta: FormalReviewPeerMetadata | null }> {
    if (helper || !PEER_FORMAL_REVIEW_ROLES.has(execution.role)) {
      return { rejection: null, authorizedRunId: null, formalMeta: null }
    }
    const formalMeta = await this.resolveFormalReviewMetadata(execution, binding, signal)
    if (this.currentRole1Collaboration.mode !== 'paired') {
      return { rejection: null, authorizedRunId: null, formalMeta }
    }
    if (!formalMeta || !isFormalReviewPeerGated(formalMeta.role, formalMeta.targetIdentity, this.currentRole1Collaboration)) {
      return { rejection: null, authorizedRunId: null, formalMeta }
    }
    const snapshot = requireMissionHostSnapshot(await this.bridge.hostSnapshot(), this.config)
    this.updateRole1CollaborationFromSnapshot(snapshot)
    if (!isFormalReviewPeerGated(formalMeta.role, formalMeta.targetIdentity, this.currentRole1Collaboration)) {
      return { rejection: null, authorizedRunId: null, formalMeta }
    }
    const peerOwner = this.toolOwners?.peerDiscuss
    const decision: FormalReviewSubmissionDecision = peerOwner
      ? peerOwner.authorizeFormalReviewSubmission({
          executionId: execution.executionId,
          role: formalMeta.role,
          formalTargetIdentity: formalMeta.targetIdentity,
          turnId: call.turnId,
          policy: this.currentRole1Collaboration,
        })
      : {
          allowed: false,
          code: 'peer_deliberation_required',
          openRun: null,
          peerUnavailableErrorCode: 'peer_owner_unconfigured',
        }
    if (decision.allowed) {
      return {
        rejection: null,
        authorizedRunId: decision.reason === 'closed_deliberation' ? (decision.runId ?? null) : null,
        formalMeta,
      }
    }
    const openRun = decision.openRun
    const nextActionInput = openRun
      ? (openRun.can_close === true
          ? {
              operation: 'close',
              run_id: openRun.run_id,
              expected_revision: openRun.revision,
              summary: '<concise summary of formal mathematical verification outcome>',
              ...(openRun.peer_verdict !== 'concur'
                ? { unresolved_disagreements: ['<acknowledge unresolved concrete mathematical objections>'] }
                : {}),
            }
          : {
              operation: 'exchange',
              run_id: openRun.run_id,
              expected_revision: openRun.revision,
              message: '<address peer independent mathematical assessment or objections>',
            })
      : {
          operation: 'begin',
          question: '<formal mathematical verification question for the frozen Candidate or Case>',
          draft: '<your independent draft review or decision (withheld from peer until first exchange)>',
          ...(formalMeta.targetHandle ? { store_refs: [formalMeta.targetHandle] } : {}),
        }
    const message = decision.peerUnavailableErrorCode
      ? `Formal submission (${tool}:${operation}) fails closed because the cross-model Gemini peer is unavailable (${decision.peerUnavailableErrorCode}). A1 and pivotal formal reviews cannot bypass cross-model peer deliberation.`
      : openRun
        ? `Formal submission (${tool}:${operation}) is locked while formal-review peer deliberation run ${String(openRun.run_id)} is still open. Complete exchange rounds until peer emits PEER_VERDICT: CONCUR (or max_rounds with recorded dissent) and close the run before submitting.`
        : `Formal submission (${tool}:${operation}) for ${formalMeta.role} is locked in paired mode until an isolated Split -> Merge peer deliberation run (begin -> exchange -> close) closes for this execution.`
    return {
      authorizedRunId: null,
      formalMeta,
      rejection: {
        status: 'rejected',
        operation_id: originalId,
        error: {
          code: 'peer_deliberation_required',
          outcome: 'not_executed',
          message,
          ...(decision.peerUnavailableErrorCode ? { peer_unavailable_error_code: decision.peerUnavailableErrorCode } : {}),
        },
        ...(openRun ? { open_run: openRun } : {}),
        correction: {
          next_call: {
            tool: PEER_DISCUSS_TOOL_NAME,
            arguments: nextActionInput,
          },
          incumbent_fallback_call: {
            tool: 'rh_mission_organization',
            arguments: {
              operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
              input: nextActionInput,
            },
          },
          required_flow:
            'begin (independent blind peer verification; draft withheld) -> exchange (reveal draft & converge to PEER_VERDICT: CONCUR, or reach max_rounds with recorded dissent) -> close -> submit formal review/decision',
        },
        owner_read: originalOperationRead(originalId),
        meaning:
          'The Host rejected this formal submission before dispatching it to Core because paired cross-model formal review deliberation has not closed for this execution. Read-only formal retrieval (usage, retrieve, rh_mission_formal_grant) and shared research reads remain unlocked.',
      },
    }
  }

  private async executePeerDiscuss(
    execution: ParticipantExecutionRecord,
    binding: ParticipantBinding,
    call: DynamicToolCall,
    rawArgs: unknown,
    helper: boolean,
    signal: AbortSignal,
    timings?: ParticipantTimings,
  ): Promise<JsonObject> {
    if (helper) {
      return {
        status: 'error',
        error: {
          code: 'mission_operation_not_allowed',
          message: 'Organic helpers cannot invoke paired peer deliberation; only the root participant may call peer_discuss.',
        },
      }
    }
    if (execution.role === 'role1') {
      const snapshot = requireMissionHostSnapshot(
        await timeParticipantStage(timings, 'peer_snapshot', () => this.bridge.hostSnapshot()), this.config)
      const storeCut = this.updateRole1CollaborationFromSnapshot(snapshot)
      const peerOwner = this.toolOwners?.peerDiscuss
      if (!peerOwner) {
        return {
          status: 'disabled',
          mode: this.currentRole1Collaboration.mode,
          provenance: this.currentRole1Collaboration.mode === 'paired' ? 'peer_unavailable' : 'solo_selected',
          meaning: 'Role1 peer deliberation owner is not configured on this Host.',
        }
      }
      return peerOwner.execute(rawArgs, {
        caller: binding,
        turnId: call.turnId,
        holderGeneration: execution.participantId,
        policy: this.currentRole1Collaboration,
        storeCut,
        strategicOrientation: this.currentRole1Collaboration.mode === 'paired'
          ? strategicPeerOrientation(snapshot.executive_orientation) : undefined,
        peerKind: 'role1_strategic',
        signal,
        timings,
        onPauseRole1Required: async (reason, detail) => {
          if (peerOwner.requestPause) {
            await peerOwner.requestPause(reason, detail)
          }
          const boundary = this.boundaries.get(execution.executionId)
          if (boundary && execution.nativeThreadId) {
            await boundary.holdManagedParticipant(execution.nativeThreadId).catch(() => undefined)
          }
          this.wake()
        },
      })
    }

    if (PEER_FORMAL_REVIEW_ROLES.has(execution.role)) {
      const formalMeta = await timeParticipantStage(timings, 'peer_formal_metadata',
        () => this.resolveFormalReviewMetadata(execution, binding, signal))
      if (!formalMeta || !isFormalReviewPeerEligible(formalMeta.role, formalMeta.targetIdentity)) {
        return {
          status: 'error',
          error: {
            code: 'mission_operation_not_allowed',
            message:
              'Routine intermediate admission reviews do not use cross-model peer deliberation. Only Role1, candidate_a1_reviewer, A1 complete-target admission_reviewer, and admitter may invoke peer_discuss.',
          },
        }
      }
      const snapshot = requireMissionHostSnapshot(
        await timeParticipantStage(timings, 'peer_snapshot', () => this.bridge.hostSnapshot()), this.config)
      const baseCut = this.updateRole1CollaborationFromSnapshot(snapshot)
      const storeCut: JsonObject = {
        ...baseCut,
        formal_review_scope: {
          role: formalMeta.role,
          target_handle: formalMeta.targetHandle,
          target_identity: formalMeta.targetIdentity,
          context_handle: formalMeta.contextHandle,
        },
      }
      const peerOwner = this.toolOwners?.peerDiscuss
      if (!peerOwner) {
        return {
          status: this.currentRole1Collaboration.mode === 'paired' ? 'peer_unavailable' : 'disabled',
          mode: this.currentRole1Collaboration.mode,
          peer_kind: 'formal_review',
          provenance: this.currentRole1Collaboration.mode === 'paired' ? 'peer_unavailable' : 'solo_selected',
          ...(this.currentRole1Collaboration.mode === 'paired' ? { action: 'pause_formal_review', error_code: 'peer_owner_unconfigured' } : {}),
          meaning: 'Peer deliberation owner is not configured on this Host.',
        }
      }
      return peerOwner.execute(rawArgs, {
        caller: binding,
        turnId: call.turnId,
        holderGeneration: formalReviewScopeKey(execution.executionId),
        policy: this.currentRole1Collaboration,
        storeCut,
        peerKind: 'formal_review',
        formalReview: formalMeta,
        signal,
        timings,
        onPauseRole1Required: async (reason, detail) => {
          if (peerOwner.requestPause) {
            try {
              await peerOwner.requestPause(reason, detail)
            } catch (pauseError) {
              process.stderr.write(
                `${JSON.stringify({ subsystem: 'formal_review_peer_pause', ...this.describeFailure(pauseError) })}\n`,
              )
            }
          }
          const boundary = this.boundaries.get(execution.executionId)
          if (boundary && execution.nativeThreadId) {
            await boundary.holdManagedParticipant(execution.nativeThreadId).catch(() => undefined)
          }
          this.wake()
        },
      })
    }

    return {
      status: 'error',
      error: {
        code: 'mission_operation_not_allowed',
        message: 'Only Role1 and eligible A1/pivotal formal reviewers may invoke paired peer deliberation.',
      },
    }
  }

  /** Send a hold to each current root in the same event-loop turn. The
   * boundary serializes it with binding and release for that family only.
   * This signal grants no receipt: pauseFleet still settles late starts,
   * retries the hold, checks every helper and collects outstanding work. */
  async closeNativeAdmission(pauseId: string): Promise<void> {
    if (this.boundaries.size === 0) return
    const start = performance.now()
    const log = createLogger('rh_mission_host')
    const pause = createHash('sha256').update(pauseId).digest('hex')
    try {
      const gates: Promise<boolean>[] = []
      for (const [id, thread] of this.state.liveNativeRoots()) {
        const boundary = this.boundaries.get(id)
        if (!boundary) continue
        // A disappearing binding can throw synchronously. Isolate each root.
        gates.push((async () => (await boundary.holdManagedParticipant(thread)).held === true)())
      }
      const requested = gates.length
      log.info('rh_mission.native_hold_requested', { pause, requested })
      const replies = await Promise.allSettled(gates)
      const held = replies.filter(r => r.status === 'fulfilled' && r.value).length
      log.info('rh_mission.native_hold_observed', { pause, requested, held,
        unconfirmed: requested - held, elapsed_ms: Math.round(performance.now() - start) })
    } catch {
      log.error('rh_mission.native_hold_unavailable', { pause })
    }
  }

  /** Requested pause is distinct from the achieved, read-back stopping point. */
  async pause(reason: 'usage_limited' | 'operator_stop', originalPauseId?: string,
    parkedThisPass?: Map<ParticipantNativeExecution, string>): Promise<JsonObject> {
    this.lastRole1AutoSplitSignal.clear()
    await this.toolOwners?.peerDiscuss?.pause().catch(() => undefined)
    const run=()=>this.pauseFleet(reason,originalPauseId,parkedThisPass)
    const pass=this.pauseTail.then(run)
    this.pauseTail=pass.then(()=>undefined,()=>undefined)
    return pass
  }

  private async pauseFleet(reason:'usage_limited'|'operator_stop',originalPauseId?:string,
    parkedThisPass?: Map<ParticipantNativeExecution,string>):Promise<JsonObject> {
    const pauseId = originalPauseId ?? await this.requireControl().pauseOperationIdentity()
      ?? (this.missionTerminal === null ? null : operationId(this.config.missionId, JSON.stringify({
        kind: 'operational_stop_for_observed_mission_disposition', mission_ref: this.missionTerminal.mission_ref,
        strategy_ref: this.missionTerminal.strategy_ref, lifecycle: this.missionTerminal.lifecycle,
        mission_continuation: this.missionTerminal.mission_continuation,
      })))
    if (pauseId === null) return { status: 'pending', reason: 'original_pause_identity_unavailable' }
    const quotaReceipts = reason === 'usage_limited' && this.requireControl().quotaOnlyBlocked?.()
      ? this.quotaParkReceipts : null
    const receipts = quotaReceipts ?? (reason === 'operator_stop' ? this.operatorParkReceipts : null)
    const canCacheCalculations = (calculations: JsonObject) => quotaReceipts !== null
      ? noCalculationWork(calculations)
      : settledCalculationsForOperatorReuse(calculations)
    const reused = new Map<string, QuotaParkReceipt>()
    const sameReceipt = (id: string, prior: QuotaParkReceipt) => (
      quotaReceipts !== null
        ? receipts === this.quotaParkReceipts && this.requireControl().quotaOnlyBlocked?.() === true
        : receipts === this.operatorParkReceipts && prior.operationId === pauseId
    ) && prior.revision === this.state.executionRevision(id)
      && (this.boundaries.get(id) ?? null) === prior.boundary && !this.starts.has(id)
      && !this.nativeReleases.has(id) && !this.recoveryPreflightFailures.has(id)
    const pauseOne = async (id: string): Promise<JsonObject> => {
      const prior = receipts?.get(id)
      if (prior && sameReceipt(id, prior)) {
        // Input receipts have their own owner and can settle independently.
        await this.requireTools().reconcileInput(id)
        let participant: JsonObject | undefined
        if (prior.boundary && sameReceipt(id, prior)) {
          const previous = object(prior.outcome.participant, 'parked participant')
          const fresh = await prior.boundary.readManagedParticipantState(text(previous.threadId, 'parked participant'))
          participant = operationalNativeReadback(fresh)
        }
        if (sameReceipt(id, prior) && (!prior.boundary || (participant && isDeepStrictEqual(
          withoutNativeReadTime(participant), withoutNativeReadTime(object(prior.outcome.participant, 'parked participant')))))) {
          reused.set(id, prior)
          return { ...prior.outcome, ...(participant ? { participant } : {}), verified_by_pause_operation_id: prior.operationId }
        }
      }
      receipts?.delete(id)
      // A materialization or a previous launch may have changed during readback.
      const starting = this.starts.get(id)
      const materialized = this.materializations.get(id)
      if (starting && materialized) {
        try { await Promise.race([starting, materialized]) }
        catch { /* The exact failure remains in execution custody. */ }
      }
      if (this.recoveryPreflightFailures.has(id)) return this.pauseFailedRecovery(this.lookupExecution(id)!, pauseId)
      await this.nativeReleases.get(id)
      let execution = this.lookupExecution(id)!
      let boundary = this.boundaries.get(id)
      if (!boundary && execution.phase === 'retired') return { execution_id: id, status: 'retired' }
      if (!boundary && execution.phase === 'retiring' && closedTerminalResearchGoal(execution)) {
        await this.retireClosedResearchGoal(execution)
        return { execution_id: id, status: this.lookupExecution(id)?.phase === 'retired' ? 'retired' : 'pending' }
      }
      if (!boundary && closedCompletedCustody(execution)) {
        const revision = this.state.executionRevision(id)
        await this.requireTools().reconcileInput(execution.executionId)
        const calculations = await this.requireTools().stopCalculations(execution.executionId, pauseId, execution.nativeCustodyId!)
        const stillClosed=revision!==null && revision===this.state.executionRevision(id) && !this.boundaries.has(id)
        const outcome = { execution_id:id, status:calculations.status==='ready' && stillClosed ? 'closed_completed':'pending',calculations }
        if (receipts && revision !== null && stillClosed && outcome.status === 'closed_completed' && canCacheCalculations(calculations)) {
          receipts.set(id, { revision, boundary: null, operationId: pauseId, outcome: { ...outcome } })
        }
        return outcome
      }
      if (!boundary && this.closing && execution.phase === 'suspended') {
        return { execution_id: execution.executionId, status: 'already_closed_native_owner' }
      }
      if (!boundary && settledClosedParkedExecution(execution)) {
        const revision = this.state.executionRevision(id)
        await this.requireTools().reconcileInput(execution.executionId)
        const calculations = await this.requireTools().stopCalculations(execution.executionId, pauseId, execution.nativeCustodyId!)
        const stillClosed = revision !== null && revision === this.state.executionRevision(id) && !this.boundaries.has(id)
          && settledClosedParkedExecution(this.lookupExecution(id)!)
        const outcome = { execution_id: id, status: calculations.status === 'ready' && stillClosed ? 'already_closed_native_owner' : 'pending', calculations }
        if (receipts && revision !== null && stillClosed && outcome.status === 'already_closed_native_owner' && canCacheCalculations(calculations)) {
          receipts.set(id, { revision, boundary: null, operationId: pauseId, outcome: { ...outcome } })
        }
        return outcome
      }
      if (!boundary && ['dispatch_prepared', 'dispatch_authorized'].includes(execution.phase)) {
        return { execution_id: execution.executionId, status: 'no_active_execution' }
      }
      if (!boundary && !['retired', 'failed'].includes(execution.phase)) {
        await this.startExecution(execution, true, true)
        boundary = this.boundaries.get(execution.executionId)
      }
      execution = this.lookupExecution(execution.executionId)!
      if (this.recoveryPreflightFailures.has(execution.executionId)) return this.pauseFailedRecovery(execution, pauseId)
      if (!boundary || execution.nativeThreadId === null) return { execution_id: execution.executionId, status: 'unresolved_materialization' }
      if (['retiring', 'execution_custody'].includes(execution.phase)) {
        await this.reconcileExecution(execution)
        return { execution_id: execution.executionId, status: this.lookupExecution(execution.executionId)?.phase }
      }
      let outcome = await this.parkExecution(execution, boundary, reason, pauseId)
      // Parking can release an activation waiting for its first native turn.
      // Collect that operation before publishing the resulting stop decision.
      if (starting) {
        try { await starting } catch { /* Retained failure is evaluated by the final phase check. */ }
        const current = this.lookupExecution(execution.executionId)!
        const startupParkedSeparately = current.phase === 'suspended' && current.lastNativeState?.pause_operation_id !== pauseId
        if ((startupParkedSeparately || ['starting', 'materialized', 'running', 'suspending', 'unknown'].includes(current.phase))
            && !(reason === 'usage_limited' && this.heldForQuota(current))) {
          // A late startup callback/readback may supersede the phase written by
          // park. Reconcile once through the same owner and original pause;
          // never promote the earlier outcome over a changed execution binding.
          if (this.boundaries.get(execution.executionId) !== boundary || current.nativeThreadId !== execution.nativeThreadId
              || current.nativeCustodyId !== execution.nativeCustodyId) throw new Error('Participant startup changed binding during pause settlement')
          outcome = await this.parkExecution(current, boundary, reason, pauseId)
        }
      }
      if (execution.nativeCustodyId !== null) parkedThisPass?.set(boundary, execution.nativeCustodyId)
      const row: JsonObject = { execution_id: id, ...outcome }
      if (receipts && outcome.state === 'parked' && canCacheCalculations(object(outcome.calculations, 'calculations'))
          && object(outcome.nativeOutputs, 'native outputs').status === 'ready') {
        const current = this.state.executionForPoll(id)!
        const revision = this.state.executionRevision(id)
        if (revision && current.phase === 'suspended' && current.nativeCustodyId === execution.nativeCustodyId
            && current.nativeThreadId === execution.nativeThreadId && this.boundaries.get(id) === boundary
            && !current.pendingStoppedRecovery && nativeOutputCollections(current).every(isCollectionSettled)
            && this.stopRowState(row, current.phase, reason) === 'stopped') {
          receipts.set(id, { revision, boundary, operationId: pauseId, outcome: { ...row } })
        }
      }
      return row
    }
    const initial=this.state.executionPhases()
    const active=[...initial].filter(([,phase])=>phase!=='retired' && phase!=='failed')
    const observed=new Map<string,{revision:string|null;boundary:ParticipantNativeExecution|undefined}>()
    const passes=await Promise.allSettled(active.map(async ([id])=>{
      try {
        const row=await pauseOne(id)
        observed.set(id,{revision:this.state.executionRevision(id),boundary:this.boundaries.get(id)})
        return row
      } catch(error) {
        this.recordFailureSite(error,this.lookupExecution(id)!,'pause_execution')
        receipts?.delete(id)
        if (!quotaReceipts) throw error
        return {execution_id:id,status:'pending',failure:this.describeFailure(error)} as JsonObject
      }
    }))
    const outcomes=passes.map(pass=>{ if(pass.status==='rejected') throw pass.reason; return pass.value })
    await this.state.drain()
    const phases=this.state.executionPhases(), unresolved:string[]=[]
    let continuing=false
    for (const row of outcomes) {
      const id=String(row.execution_id), prior=reused.get(id), cut=observed.get(id)
      let why:string|null=null
      if (prior && !sameReceipt(id,prior)) {
        receipts?.delete(id);reused.delete(id)
        row.status='pending';row.reason=quotaReceipts ? 'quota_parking_evidence_changed' : 'operator_parking_evidence_changed'
        delete row.verified_by_pause_operation_id
        why=String(row.reason)
      } else if (!cut || cut.revision!==this.state.executionRevision(id) || cut.boundary!==this.boundaries.get(id)) {
        why='participant_changed_during_stop'
      } else {
        const state=this.stopRowState(row,phases.get(id),reason)
        if (state==='pending') why='participant_stop_not_established'
        if (state==='inference_held') continuing=true
      }
      if (why) { receipts?.delete(id); unresolved.push(id); row.stop_check=why }
    }
    const seen=new Set(outcomes.map(row=>row.execution_id))
    for (const [id,phase] of phases) {
      if (!seen.has(id) && (!initial.has(id) || (phase!=='retired' && phase!=='failed'))) {
        receipts?.delete(id)
        unresolved.push(id)
        outcomes.push({execution_id:id,status:'pending',stop_check:'participant_added_during_stop'})
      }
    }
    return {status:unresolved.length ? 'pending' : continuing ? 'inference_held' : 'stopped',participants:outcomes,
      unresolved_execution_ids:unresolved,...(quotaReceipts ? {reused_quota_parking_results:reused.size} : {})}
  }

  /** Both this operation's original owner outcomes and the current same-custody state must support stopping. */
  private stopRowState(row:JsonObject,phase:ParticipantExecutionRecord['phase']|undefined,reason:'usage_limited'|'operator_stop') {
    const id=String(row.execution_id)
    if (row.status==='no_active_execution') return (phase==='dispatch_prepared' || phase==='dispatch_authorized') && !this.boundaries.has(id) && !this.starts.has(id) ? 'stopped' : 'pending'
    if (row.status==='retired') return phase==='retired' && !this.boundaries.has(id) ? 'stopped' : 'pending'
    if (row.status==='closed_completed') return phase==='completed' && !this.boundaries.has(id) && object(row.calculations,'closed calculations').status==='ready' ? 'stopped' : 'pending'
    if (row.status==='suspended') return phase==='suspended' && row.native_boundary_closed===true && row.original_native_custody_closed===true
      && row.original_native_helper_custody_closed===true && row.native_output_settled===true && object(row.calculations,'closed calculations').status==='ready' ? 'stopped' : 'pending'
    const execution=this.state.executionForPoll(id)
    if (row.status==='already_closed_native_owner') return execution && phase==='suspended' && !this.boundaries.has(id)
      && retainedClosedParkedCustody(execution)
      && (row.calculations === undefined || object(row.calculations, 'closed calculations').status === 'ready') ? 'stopped' : 'pending'
    if (!execution || row.status==='pending' || !['parked','inference_held_with_local_compute','inference_held_with_unverified_result'].includes(String(row.state))
        || !row.participant || !row.calculations || !row.nativeOutputs) return 'pending'
    const participant=object(row.participant,'parked participant')
    if (!participant.control) return 'pending'
    const control=object(participant.control,'parked control')
    if (participant.executionId!==id || participant.threadId!==execution.nativeThreadId || !execution.nativeCustodyId
        || control.custodyId!==execution.nativeCustodyId || control.held!==true || participant.freshness!=='fresh'
        || object(row.nativeOutputs,'native outputs').status!=='ready' || !execution.lastNativeState) return 'pending'
    const current=execution.lastNativeState, held=current.participant ?? current
    if (!isDeepStrictEqual(withoutNativeReadTime(participant),withoutNativeReadTime(object(held,'current participant')))) return 'pending'
    const calculations=object(row.calculations,'calculations')
    if (phase!=='completed' && (current.state!==row.state || current.pause_operation_id!==row.pause_operation_id ||
        !isDeepStrictEqual(current.calculations,row.calculations) || !isDeepStrictEqual(current.nativeOutputs,row.nativeOutputs))) return 'pending'
    if (row.state==='parked' && calculations.status==='ready' && (phase==='suspended' || phase==='completed')) return 'stopped'
    if (reason==='usage_limited' && this.requireControl().quotaOnlyBlocked?.() && this.heldForQuota(execution) &&
        ((row.state==='inference_held_with_local_compute' && calculations.status==='continuing_local') ||
        (row.state==='inference_held_with_unverified_result' && calculations.status==='local_terminal_unverified'))) return 'inference_held'
    return 'pending'
  }

  private async pauseFailedRecovery(execution: ParticipantExecutionRecord, pauseId: string): Promise<JsonObject> {
    const marker = this.recoveryPreflightFailures.get(execution.executionId)!
    const closed = execution.nativeCustodyId === null ? undefined : execution.closedNativeCustodies[execution.nativeCustodyId]
    if (!marker.boundaryClosed || this.boundaries.has(execution.executionId) || !marker.originalCustodyParked
        || execution.nativeThreadId !== marker.nativeThreadId || execution.nativeCustodyId !== marker.nativeCustodyId
        || closed?.executionId !== execution.executionId || closed.nativeThreadId !== execution.nativeThreadId) {
      await this.updateExecution(execution.executionId, { phase: 'unknown' })
      return { execution_id: execution.executionId, status: 'unresolved_recovery_custody' }
    }
    // The original native Session is already closed and this attempt never
    // resumed it. Reconcile independent owners without pretending an absent
    // fresh Session can supply a new native output/readback proof.
    await this.requireTools().reconcileInput(execution.executionId)
    const calculations = await this.requireTools().stopCalculations(execution.executionId, pauseId, closed.custodyId)
    const current = this.lookupExecution(execution.executionId)!
    const outputSettled = nativeOutputCollections(current).every(isCollectionSettled)
    const outputCollected = nativeOutputCollections(current).every(collection => collection.collected)
    const helpersClosed = retainedHelperCustodyClosed(current)
    const settled = calculations.status === 'ready' && outputSettled && helpersClosed
    await this.updateExecution(execution.executionId, { phase: settled ? 'suspended' : 'unknown' })
    return { execution_id: execution.executionId, status: settled ? 'suspended' : 'pending', calculations,
      native_boundary_closed: true, original_native_custody_closed: true,
      original_native_helper_custody_closed: helpersClosed,
      native_output_collected: outputCollected, native_output_settled: outputSettled,
      recovery_required: true, pause_operation_id: pauseId }
  }

  async prepareResume(): Promise<JsonObject> {
    this.operatorParkReceipts.clear()
    // Refresh relevant current authority after pauses; a retained request is not
    // authority to resurrect a withdrawn assignment or former holder.
    await this.reloadOrganization()
    const unresolved = this.executions().filter(e => this.recoveryPreflightFailures.has(e.executionId)
      || (['starting', 'unknown', 'suspending'].includes(e.phase)
        && !(this.heldForQuota(e) && this.automaticParkReason(e) === 'usage_limited')))
    return { status: unresolved.length === 0 ? 'ready' : 'pending', unresolved_execution_ids: unresolved.map(e => e.executionId) }
  }

  private async refreshExecutionAuthority(execution: ParticipantExecutionRecord): Promise<void> {
    // Select both lines of authority at a single Core read cut. Require the
    // complete path for this execution before merging any results. An older
    // snapshot cannot replace a newer record already observed by the Host.
    const response = await this.bridge.readOrganization({ mode: 'execution_authority', id: execution.participantId })
    if (response.mission_id !== this.config.missionId) throw new Error('Execution authority belongs to another Mission')
    const scope = new Map<string, RecordRead>()
    for (const row of records(response)) {
      const key = row.record_kind + ':' + row.record_id
      if (scope.has(key)) throw new Error('Duplicate execution authority record')
      scope.set(key, row)
    }
    const required: RecordRead[] = []
    const take = (kind: string, id: string): JsonObject => {
      const key = kind + ':' + id
      const row = scope.get(key)
      if (!row) throw new Error('Missing or repeated execution authority record')
      required.push(row)
      scope.delete(key)
      return row.document
    }
    const participant = take('participant', execution.participantId)
    const supervisor = this.currentResponsibility(execution, participant)
    let assignment = execution.assignmentId
    while (assignment !== null) {
      const value = take('assignment', assignment)
      if (supervisor !== execution.responsibilityId && value.responsibility_id !== supervisor) {
        throw new Error('Changed supervision does not cover the entire assignment ancestry')
      }
      assignment = value.parent_assignment_id === null ? null : text(value.parent_assignment_id, 'parent assignment')
    }
    let responsibility: string | null = supervisor
    while (responsibility !== null) {
      const value = take('responsibility', responsibility)
      responsibility = value.parent_responsibility_id === null ? null : text(value.parent_responsibility_id, 'parent responsibility')
    }
    this.applyOrganizationRows(required)
  }

  private disposition(execution: ParticipantExecutionRecord): 'prepare' | 'continue' | 'suspend' | 'stop' {
    const participant = this.row('participant', execution.participantId).document
    if (participant.status === 'retired') return 'stop'
    let suspended = false
    let assignmentId = execution.assignmentId
    const seen = new Set<string>()
    while (assignmentId !== null) {
      if (seen.has(assignmentId)) throw new Error('Assignment ancestry is cyclic')
      seen.add(assignmentId)
      const assignment = this.row('assignment', assignmentId).document
      if (['withdrawn', 'completed'].includes(String(assignment.lifecycle))) return 'stop'
      if (assignment.lifecycle === 'suspended') suspended = true
      assignmentId = assignment.parent_assignment_id === null ? null : text(assignment.parent_assignment_id, 'parent assignment')
    }
    let responsibilityId: string | null = this.currentResponsibility(execution, participant)
    while (responsibilityId !== null) {
      const key = `responsibility:${responsibilityId}`
      if (seen.has(key)) throw new Error('Responsibility ancestry is cyclic')
      seen.add(key)
      const responsibility: JsonObject = this.row('responsibility', responsibilityId).document
      if (responsibility.lifecycle === 'closed') return 'stop'
      if (responsibility.lifecycle === 'suspended') suspended = true
      responsibilityId = responsibility.parent_responsibility_id === null ? null : text(responsibility.parent_responsibility_id, 'parent responsibility')
    }
    if (suspended) return 'suspend'
    return participant.status === 'preparing' ? 'prepare' : 'continue'
  }

  private async settleHelperRetirement(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution,
    actual: ManagedParticipantState): Promise<ManagedParticipantState | null> {
    const id = execution.executionId
    const pending = this.helperRetirementsPending.get(id)
    const control = actual.control
    // Don't take a new family hold for elective cleanup that cannot yet finish.
    if (!pending && actual.pendingHelperCaptures) return actual
    if (!boundary.retireManagedHelper || actual.freshness !== 'fresh' || control?.helpersCoverage !== 'current_family_incarnation'
        || control.familyAdmittedTools !== 0 || control.familyActiveInference !== 0 || control.familyActiveOwnerOperations !== 0) {
      return pending ? null : actual
    }
    if (!pending && !actual.internalHelpers?.some(helper => helper.internalHelperClosed || (helper.control?.helperRetirementEligible !== false && helper.activeTurnId === null
        && helper.latestTurn !== null && ['completed', 'failed', 'interrupted'].includes(helper.latestTurn.status)))) return actual

    const ownership = pending ?? (control.held ? 'preexisting' : 'owned')
    this.helperRetirementsPending.set(id, ownership)
    const retirement = await this.helperRetirement.reconcile(id)
    let held = await boundary.readManagedParticipantState(actual.threadId)
    if (retirement.releaseBlocked === true) {
      await this.updateExecution(id, { lastNativeState: { ...operationalNativeReadback(held), helper_retirement: retirement } })
      return null
    }
    if (held.freshness !== 'fresh' || !held.control || held.control.custodyId !== control.custodyId) return null
    if (ownership === 'owned' && held.control.held && held.lifecycle === 'active') {
      const current = this.lookupExecution(id)!
      if (this.stopping || this.closing || this.requireControl().blocked() || this.directionBlocks(current)
          || this.calculationRegistrationHolds.has(id) || this.disposition(current) !== 'continue'
          || this.boundaries.get(id) !== boundary || current.nativeCustodyId !== held.control.custodyId) return null
      await boundary.releaseManagedParticipant(held.threadId)
      held = await boundary.readManagedParticipantState(held.threadId)
    }
    // A parked participant's ordinary resume owns activation. A preexisting
    // native hold remains with its original owner.
    this.helperRetirementsPending.delete(id)
    if (execution.lastNativeState?.helper_retirement) await this.updateExecution(id, { lastNativeState: operationalNativeReadback(held) })
    return held
  }

  private releaseNativeExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution,
    reason: 'completion' | 'retirement'): Promise<void> {
    const id = execution.executionId
    const existing = this.nativeReleases.get(id)
    if (existing) return existing
    // A pause can park a materialized startup before its first turn settles.
    // Let that startup finish before a later poll takes physical custody.
    if (this.starts.has(id)) return Promise.resolve()
    const parking = this.parks.get(id)
    const release = Promise.resolve().then(async () => {
      if (parking) await parking
      const current = this.lookupExecution(id)!
      if (this.boundaries.get(id) !== boundary || current.nativeThreadId === null || current.nativeThreadId !== execution.nativeThreadId
          || current.nativeCustodyId !== execution.nativeCustodyId || current.phase === 'retired' || current.phase === 'failed') return
      let retired: JsonObject | undefined
      if (reason === 'retirement') {
        if (this.disposition(current) !== 'stop') return
        await this.updateExecution(id, { phase: 'retiring' })
        await boundary.holdManagedParticipant(current.nativeThreadId)
        await this.requireTools().reconcileInput(id)
        const calculations = await this.requireTools().stopCalculations(id, await this.executionStopIdentity(current),
          undefined, false, { stopUnregisteredCommands: true })
        const materials = await this.requireTools().calculationMaterials(id)
        const nativeOutputs = await this.nativeOutputs.collect(id, { terminateContinuing: true })
        const retirement = await boundary.retireManagedParticipant(current.nativeThreadId, { interrupt: false })
        const outcome: JsonObject = { state: retirement.state, participant: operationalNativeReadback(retirement.participant), calculations, nativeOutputs, retained_calculation_materials: materials }
        if (retirement.state !== 'retired' || calculations.status !== 'ready' || nativeOutputs.status !== 'ready') {
          await this.updateExecution(id, { phase: retirement.participant.activeTurnId === null ? 'execution_custody' : 'retiring', lastNativeState: outcome })
          return
        }
        await this.reportExecution(current, 'stopped')
        retired = outcome
      } else {
        // Cold recovery already owns this held Session. Leave a live admission
        // or a retained calculation to its owner.
        if (current.phase !== 'completed') return
        const actual = await boundary.readManagedParticipantState(current.nativeThreadId)
        const observed = this.lookupExecution(id)!
        if (this.boundaries.get(id) !== boundary || observed.phase !== 'completed' || !actual.control?.held
            || actual.threadId !== observed.nativeThreadId || actual.executionId !== id || actual.control.custodyId !== observed.nativeCustodyId
            || !drainedNativeCompletion(observed, actual) || (await this.requireTools().calculationMaterials(id)).length) return
        await this.requireTools().reconcileInput(id)
      }
      await boundary.waitForFatalBoundaryFence()
      await this.closeNativeExecution(id, boundary)
      if (this.boundaries.get(id) !== boundary) throw new Error('Participant native binding changed during release')
      this.recentReplies.delete(id)
      this.researchBlocks.delete(id)
      this.commandFeedback.forget(id)
      this.researchHealth.forget(id)
      this.boundaries.delete(id)
      this.boundAssignmentInstructions.delete(id)
      this.suspendRecheckBackoff.delete(id)
      this.liveIncompleteOutputContinued.delete(id)
      if (retired) await this.updateExecution(id, { phase: 'retired', lastNativeState: retired })
    }).finally(() => { if (this.nativeReleases.get(id) === release) this.nativeReleases.delete(id) })
    this.nativeReleases.set(id, release)
    return release
  }

  /** The last Session closed at completion. Retire its organizational
   * responsibility without opening a new Session or requesting another turn. */
  private retireClosedResearchGoal(execution: ParticipantExecutionRecord): Promise<void> {
    const id = execution.executionId
    const existing = this.nativeReleases.get(id)
    if (existing) return existing
    const applicable = (current: ParticipantExecutionRecord) => current.nativeThreadId === execution.nativeThreadId
      && current.nativeCustodyId === execution.nativeCustodyId && !this.boundaries.has(id)
      && !this.starts.has(id) && !this.parks.has(id) && !this.recoveryPreflightFailures.has(id)
      && closedTerminalResearchGoal(current) && this.disposition(current) === 'stop'
    const release = Promise.resolve().then(async () => {
      const current = this.lookupExecution(id)!
      if (!applicable(current)) return
      await this.requireTools().reconcileInput(id)
      const calculations = await this.requireTools().stopCalculations(id, await this.executionStopIdentity(current),
        current.nativeCustodyId!, false, { stopUnregisteredCommands: true })
      if (calculations.status !== 'ready' || !applicable(this.lookupExecution(id)!)) return
      await this.reportExecution(current, 'stopped')
      await this.updateExecution(id, { phase: 'retired', disposition: 'stop' }, applicable)
    }).finally(() => { if (this.nativeReleases.get(id) === release) this.nativeReleases.delete(id) })
    this.nativeReleases.set(id, release)
    return release
  }

  private async reconcileExecution(execution: ParticipantExecutionRecord,
    parkedThisPass?: ReadonlyMap<ParticipantNativeExecution, string>): Promise<void> {
    if (this.state.executionForPoll(execution.executionId)?.phase === 'retired') return
    if (execution.phase !== 'running') this.deferredRunningReports.delete(execution.executionId)
    if (execution.phase === 'dispatch_prepared') {
      if (this.requireControl().blocked()) return
      await this.requireControl().admit(() => this.reconcileDispatch(execution))
      return
    }
    const disposition = this.disposition(execution)
    if (disposition !== execution.disposition) await this.updateExecution(execution.executionId, { disposition })
    if (this.recoveryPreflightFailures.has(execution.executionId)) return
    const release = this.nativeReleases.get(execution.executionId)
    if (release) return release
    const boundary = this.boundaries.get(execution.executionId)
    if (!boundary && disposition === 'stop' && closedTerminalResearchGoal(execution)) {
      return this.retireClosedResearchGoal(execution)
    }
    if (!boundary && disposition !== 'stop' && closedCompletedCustody(execution)) return
    if (!boundary && disposition !== 'stop' && (disposition === 'suspend' || this.requireControl().blocked() || this.stopping)
        && settledClosedParkedExecution(execution)) {
      return
    }
    if (!boundary && execution.nativeThreadId !== null && (disposition === 'stop' || disposition === 'suspend' || this.requireControl().blocked() || this.stopping)) {
      await this.startExecution(execution, true, true)
      return
    }
    if (disposition === 'stop') {
      this.suspendRecheckBackoff.delete(execution.executionId)
      if (!boundary || execution.nativeThreadId === null) return
      return this.releaseNativeExecution(execution, boundary, 'retirement')
    }
    if (disposition === 'suspend' || this.requireControl().blocked() || this.stopping) {
      if (boundary && execution.nativeThreadId !== null && execution.phase !== 'suspended'
          && parkedThisPass?.get(boundary) !== execution.nativeCustodyId
          && !(execution.phase === 'completed' && execution.lastNativeState?.lifecycle === 'suspended')) {
        const reason = this.automaticParkReason(execution)
        // The original workload persists its receipt. A release reads that command,
        // and an independent stronger pause always takes the full physical stop.
        if (this.heldForQuota(execution) && reason === 'usage_limited') {
          this.suspendRecheckBackoff.delete(execution.executionId)
          return
        }
        const pauseId = await this.executionStopIdentity(execution)
        const deliberateStop = reason === 'operator_stop' && (this.stopping || this.closing
          || disposition === 'suspend' || this.requireControl().isPlannedPause(pauseId))
        const recheckKey = JSON.stringify([execution.nativeCustodyId, reason, pauseId, deliberateStop, disposition])
        const priorBackoff = this.suspendRecheckBackoff.get(execution.executionId)
        const nativeChanged = this.nativeChanged.delete(execution.executionId)
        if (execution.phase === 'suspending' && !nativeChanged && priorBackoff && priorBackoff.key === recheckKey
            && Date.now() < priorBackoff.dueAt) {
          return
        }
        await this.parkExecution(execution, boundary, reason, pauseId, true, deliberateStop)
        const after = this.lookupExecution(execution.executionId)
        if (after?.phase === 'suspending' && !(this.heldForQuota(after) && reason === 'usage_limited')
            && !this.nativeChanged.has(execution.executionId)) {
          const base = Math.max(this.config.pollIntervalMs, 1)
          const cap = Math.min(Math.max(base * 30, base), 60_000)
          const nextDelay = priorBackoff && priorBackoff.key === recheckKey && !nativeChanged
            ? Math.min(priorBackoff.delayMs * 2, cap)
            : base
          this.suspendRecheckBackoff.set(execution.executionId, {
            dueAt: Date.now() + nextDelay, delayMs: nextDelay, key: recheckKey,
          })
        } else {
          this.suspendRecheckBackoff.delete(execution.executionId)
        }
      }
      return
    }
    this.suspendRecheckBackoff.delete(execution.executionId)
    if (this.directionBlocks(execution) || this.calculationRegistrationHolds.has(execution.executionId)) return
    const recheckActive = hasPartialActiveRead(execution)
    // A bounded successor can take its first turn during preparation. Once it
    // becomes the holder, the existing turn need not emit another start event.
    const continuing = continuesResearch(execution)
    const recheckMaterializedTurn = !continuing && execution.phase === 'materialized' && execution.request.mode === 'turn'
      && disposition === 'continue' && !this.starts.has(execution.executionId)
    const progress = execution.turnProgress
    // Native edges normally notify us. Probe a quiet thread occasionally
    // if a completion raced the preceding read. A delay has no event.
    const researchDue = continuing && execution.phase !== 'completed' && disposition === 'continue'
      && !this.starts.has(execution.executionId) && (progress?.state === 'starting' || progress?.state === 'draining'
        || (progress?.state === 'cooldown' && Date.now() >= progress.delay!.retryAt)
        || (this.researchReadDue.get(execution.executionId) ?? 0) <= Date.now())
    const checkActivation = recheckActive || recheckMaterializedTurn
    if (!boundary) {
      if (execution.phase === 'completed') return
      await this.startExecution(execution, true)
    } else if ((execution.phase === 'suspended' || execution.phase === 'suspending') && !this.helperRetirementsPending.has(execution.executionId)) {
      try {
        await this.resumeExistingExecution(execution, boundary)
      } catch (error) {
        // A pause can win while the resume is binding. Keep the refusal on
        // the original start promise so pause() still reconciles the late
        // materialization. The scheduler must neither activate nor certify a
        // park here. A different Session or an uncertain hold stays fatal.
        if (!(error instanceof RestrictedParticipantResume)) throw error
        const current = this.lookupExecution(execution.executionId)
        if (!current || this.boundaries.get(execution.executionId) !== boundary
            || current.nativeThreadId !== execution.nativeThreadId || current.nativeCustodyId !== execution.nativeCustodyId
            || !(current.phase === 'suspended' || this.stopping || this.requireControl().blocked()
              || ['suspend', 'stop'].includes(this.disposition(current)))) throw error
      }
    } else if (this.nativeChanged.has(execution.executionId) || this.helperRetirementsPending.has(execution.executionId) || checkActivation || researchDue) {
      // Invalidate carry-forward eligibility before consuming a native wake.
      // The next confirmed read can reactivate the very same receipt.
      this.researchBlocks.delete(execution.executionId)
      const nativeChanged = this.nativeChanged.delete(execution.executionId)
      const before = await boundary.readManagedParticipantState(text(execution.nativeThreadId, 'native state identity'))
      if (checkActivation && (before.threadId !== execution.nativeThreadId || before.executionId !== execution.executionId
          || before.control?.custodyId !== execution.nativeCustodyId)) return
      const transferReadOnly = recheckMaterializedTurn && !nativeChanged && !this.helperRetirementsPending.has(execution.executionId)
      const actual = transferReadOnly ? before : await this.settleHelperRetirement(execution, boundary, before)
      if (!actual) return
      const activationStillCurrent = (current: ParticipantExecutionRecord) =>
        (hasPartialActiveRead(current) || (recheckMaterializedTurn && current.phase === 'materialized'))
        && this.boundaries.get(current.executionId) === boundary && actual.threadId === current.nativeThreadId
        && actual.executionId === current.executionId && actual.mode === (continuesResearch(current) ? 'turn' : current.request.mode)
        && actual.control?.custodyId === current.nativeCustodyId && this.disposition(current) === 'continue'
        && !this.stopping && !this.requireControl().blocked() && !this.directionBlocks(current)
        && !this.calculationRegistrationHolds.has(current.executionId)
      if (checkActivation && !activationStillCurrent(this.lookupExecution(execution.executionId)!)) return
      if (await this.recordNativeCompletion(execution, actual)) return
      if (continuing && execution.phase !== 'completed' && !this.starts.has(execution.executionId)) {
        this.researchReadDue.set(execution.executionId, Date.now() + 60_000)
        this.researchHealth.observe(actual)
        this.observeCommands(execution, boundary, actual)
        await this.researchTurn(execution, boundary, actual, false)
        return
      }
      const liveIncompleteOutput = nativeChanged && execution.phase === 'running'
        && !this.starts.has(execution.executionId) && actual.mode === 'turn'
        && actual.freshness === 'fresh' && actual.lifecycle === 'active' && actual.activeTurnId === null
        && actual.latestTurn?.status === 'failed' && actual.latestTurn.incompleteOutputFailure === true
        && (this.liveIncompleteOutputContinued.get(execution.executionId)?.size ?? 0) < 2
        && !this.liveIncompleteOutputContinued.get(execution.executionId)?.has(actual.latestTurn.id)
      if (actual.mode === 'turn' && (recheckActive || liveIncompleteOutput || (execution.phase === 'unknown'
          && execution.failure?.reason === 'native_turn_not_active_after_release'))) {
        await this.recordTurnActivation(execution, boundary, actual, true)
        return
      }
      const confirmedActive = checkActivation && actual.freshness === 'fresh' && actual.lifecycle === 'active'
        && actual.control?.held === false && !actual.control.unsupportedReason && actual.uncertainInputs.length === 0
        && (actual.mode === 'goal' ? ['active', 'blocked'].includes(actual.goal?.status ?? '') : actual.activeTurnId !== null)
      if (confirmedActive || (actual.freshness === 'fresh' && nativeCompletionHasWork(actual) && execution.phase === 'completed')) {
        await this.updateExecution(execution.executionId, { phase: 'running', lastNativeState: operationalNativeReadback(actual) },
          confirmedActive ? activationStillCurrent : undefined)
        await this.reportExecution(execution, 'running')
      } else if (actual.freshness === 'fresh' && execution.phase === 'completed'
          && nativeOutputCollections(execution).some(collection => !isCollectionSettled(collection))) {
        await this.updateExecution(execution.executionId, { phase: 'execution_custody', lastNativeState: operationalNativeReadback(actual) })
      } else if (actual.freshness !== 'fresh' && execution.phase === 'completed') {
        await this.updateExecution(execution.executionId, { phase: 'unknown', lastNativeState: operationalNativeReadback(actual) })
      }
    } else if (execution.phase === 'completed' && !this.starts.has(execution.executionId)
        && (execution.lastNativeState?.control as JsonObject | undefined)?.held === true) {
      await this.releaseNativeExecution(execution, boundary, 'completion')
    }
    if (this.deferredRunningReports.has(execution.executionId) && execution.phase === 'running'
        && !this.starts.has(execution.executionId)) await this.reportExecution(execution, 'running')
  }

  async readWorkerTransfer(executionId: string, parked?: ParticipantParkedHelpers) {
    // Private administrative observation only. In particular this must never
    // use retainedOrganizationOperation, which can submit a missing request.
    const idle = () => this.initialized && !this.stopping && !this.closing && !this.requireControl().blocked()
      && !this.activeDirections.size && !this.pendingDirections.size
    const retired = () => {
      const e = this.lookupExecution(executionId)
      if (!e || !idle() || !e.transferOperationId || e.phase !== 'retired' || e.disposition !== 'stop'
          || !e.nativeHelpers || !familyClosed(e) || this.boundaries.has(executionId)
          || this.starts.has(executionId) || this.nativeReleases.has(executionId)) return null
      return e
    }
    const old = retired()
    if (!old?.transferOperationId) return null
    const direction = await this.directions.read(old.transferOperationId)
    const proof = await readVerifiedWorkerTransfer(this.config.missionId, this.bridge, direction, old, id => this.directions.read(id))
    if (!proof || !retired()) return null
    const helperRecovery = parked ? await readVerifiedHelperRecovery(old, parked,
      deliveryId => this.operations.readIfAdmitted(deliveryId, this.binding(old))) : null
    if (parked && (!helperRecovery || !retired())) return null
    const current = this.lookupExecution(proof.current_execution_id)
    if (!current || current.participantId !== proof.current_holder_participant_id
        || current.assignmentId !== proof.assignment_id || current.responsibilityId !== proof.responsibility_id
        || current.launchId !== proof.current_launch_id || current.nativeThreadId !== proof.current_native_thread_id
        || current.phase !== 'running' || current.disposition !== 'continue' || current.role !== 'researcher'
        || !continuesResearch(current) || !this.boundaries.has(current.executionId)
        || this.starts.has(current.executionId) || this.nativeReleases.has(current.executionId)
        || current.failure || current.pendingStoppedRecovery || this.disposition(current) !== 'continue') return null
    // A transferred worker may stay in the same turn for a long time.
    // Counters on a persisted active turn are not live. Offer a cursor
    // boundary only from a fresh read of this same, now authorized family.
    const boundary = this.boundaries.get(current.executionId)!
    const actual = await boundary.readManagedParticipantState(proof.current_native_thread_id)
    const after = this.lookupExecution(current.executionId)
    if (!idle() || !after || after.nativeCustodyId !== current.nativeCustodyId
        || this.boundaries.get(current.executionId) !== boundary || after.phase !== 'running'
        || after.disposition !== 'continue' || this.disposition(after) !== 'continue' || after.failure
        || after.pendingStoppedRecovery || !currentResearchBinding(after, actual) || actual.lifecycle !== 'active'
        || actual.readErrors.length || actual.uncertainInputs.length || actual.control?.held !== false
        || after.turnProgress?.pending || after.turnProgress?.delay
        || after.turnProgress?.state !== 'active') return null
    const c = actual.control
    const quiet = actual.activeTurnId && actual.activeTurnId === actual.latestTurn?.id && actual.latestTurn.status === 'inProgress'
      && c.activeInference === 0 && c.waitingInference === 0 && c.familyActiveInference === 0 && c.familyWaitingInference === 0
      && after.turnProgress.state === 'active' && !after.turnProgress.decision && !after.turnProgress.authorizedResume
    return { transfer: proof, ...(helperRecovery ? { helper_recovery: helperRecovery } : {}),
      ...(quiet ? { idle_sample: { turn_id: actual.activeTurnId, custody_id: c.custodyId,
      observed_at: actual.observedAt } } : {}) }
  }

  async readStatus(): Promise<JsonObject> {
    return { schema_version: 'workstation_control.rh_participant_host_status.v1', mission_id: this.config.missionId,
      restriction_active: this.control?.blocked() ?? true, stopping: this.stopping,
      ...(this.config.projectId === COLLATZ_PROJECT_ID ? { team_placement: { roster: this.teamSnapshot, latest: this.teamObservation } } : {}),
      executions: this.executions().map(({ request: _request, openingPortions: _portions,
        closedNativeCustodies, nativeCodeModeCollections, nativeHelpers, pendingHandbacks: _pending, reportedHandback: _reported,
        retainedWait: _retained, ...record }) => ({ ...record,
        ...this.supervisionStatus(record),
        ...(record.turnProgress ? { turnProgress: operationalProgress(record.turnProgress) } : {}),
        requestBindingMetadata: participantRequestBindingMetadata(_request),
        closed_native_sessions: Object.keys(closedNativeCustodies).length,
        historical_closed_commands: Object.values(closedNativeCustodies).reduce((count, custody) => count + custody.commands.length, 0),
        retained_native_output_collections: Object.keys(nativeCodeModeCollections).length,
        pending_native_output_collections: Object.entries(nativeCodeModeCollections).filter(([, collection]) => !isCollectionSettled(collection)).map(([key]) => key),
        native_helpers: nativeHelpers === undefined ? null : Object.values(nativeHelpers).map(helper => ({
          nativeThreadId: helper.nativeThreadId, parentThreadId: helper.parentThreadId, nativeCustodyId: helper.nativeCustodyId,
          closed_native_sessions: Object.keys(helper.closedNativeCustodies).length,
          historical_closed_commands: Object.values(helper.closedNativeCustodies).reduce((count, custody) => count + custody.commands.length, 0),
          retained_native_output_collections: Object.keys(helper.nativeCodeModeCollections).length,
          pending_native_output_collections: Object.entries(helper.nativeCodeModeCollections).filter(([, collection]) => !isCollectionSettled(collection)).map(([key]) => key),
        })),
      })),
      unresolved_material_custody: this.state.readMaterialCustodyFailures(),
      private_a1_history: this.a1Archive.status(),
      proof_attention_delivery_issue: this.proofAttentionFailure,
      pending_direction_operations: [...this.pendingDirections.keys()],
      source: 'host_custody_state', observed_at: new Date().toISOString(),
      meaning: 'Physical custody and retained readbacks; current responsibility and mathematical status remain owned by Core.' }
  }

  private supervisionStatus(execution: SupervisionMember) {
    if (!execution.assignmentId) return {}
    const supervisingResponsibilityId = this.currentResponsibility(execution)
    return supervisingResponsibilityId === execution.responsibilityId ? {} : { supervisingResponsibilityId }
  }

  async run(signal?: AbortSignal): Promise<{ status: 'operator_stopped' | 'mission_stopped'; owner?: JsonObject }> {
    await this.initialize()
    const abort = () => { this.stopping = true; this.wake() }
    signal?.addEventListener('abort', abort, { once: true })
    if (signal?.aborted) abort()
    let busyPolls = 0
    let proofProgressKey: string | null = null
    let notices: Role1ProofNotice[] = []
    let reconcileProof = false
    try {
      while (true) {
        void this.a1Archive.refresh()
        if (this.failure !== null) throw this.failure
        let parkedThisPass: Map<ParticipantNativeExecution, string> | undefined
        if (this.stopping) {
          // A pending full pause already checked these exact native Sessions. A new
          // Session or an independent retirement still needs ordinary reconciliation.
          parkedThisPass = new Map()
          const stopping = await this.pause('operator_stop', undefined, parkedThisPass)
          if (stopping.status === 'stopped') {
            await this.a1Archive.refresh()
            if (this.missionTerminal !== null) {
              // An admitted final Strategy closes mathematical work while the
              // Mission lifecycle remains active, including on a cold custody restart.
              if (this.missionTerminal.closeout_terminal === true || this.missionTerminal.lifecycle !== 'active') {
                await this.a1Archive.finishAvailableHistory()
              }
              this.notifications?.semanticStop(await this.bridge.reconstruct())
              return { status: 'mission_stopped', owner: this.missionTerminal }
            }
            return { status: 'operator_stopped' }
          }
        }
        if (!this.stopping) {
          let mission: JsonObject
          try {
            mission = await this.bridge.readOrganization({ mode: 'mission_execution',
              ...(proofProgressKey === null ? {} : { known_proof_progress: proofProgressKey }) })
          } catch (error) {
            if (!organizationReadBusy(error, 'mission_execution')) throw error
            if (++busyPolls === 1) process.stderr.write(`${JSON.stringify({
              subsystem: 'participant_mission_poll', status: 'waiting_for_store', ...this.describeFailure(error),
            })}\n`)
            // No admission or scheduling against an unknown Mission disposition. Independent
            // stop/failure signals still wake this Host. No scientific operation is replayed.
            if (!this.stopping && this.failure === null) await this.waitForNextPoll()
            continue
          }
          if (busyPolls) {
            process.stderr.write(`${JSON.stringify({ subsystem: 'participant_mission_poll', status: 'read_resumed', busy_polls: busyPolls })}\n`)
            busyPolls = 0
          }
          if (mission.mission_id !== this.config.missionId) throw new Error('Mission execution read belongs to another Mission')
          if (mission.effective !== true || mission.lifecycle !== 'active' || mission.mission_continuation === 'closeout') {
            if (mission.mission_continuation === 'closeout' && mission.admitted_result === null) throw new Error('Mission closeout has no canonical admitted result')
            this.missionTerminal = mission
            this.stopping = true
            continue
          }
          if (this.closeoutAssignmentId === null) {
            if (mission.open_a1 !== null) {
              const hadNotices = notices.length > 0
              notices = role1ProofNotices(this.config.missionId, mission.open_a1, this.config.projectId,
                id => this.lookupExecution(id))
              proofProgressKey = text(mission.proof_progress_key, 'Core proof progress key')
              reconcileProof ||= hadNotices || notices.length > 0
            } else if (proofProgressKey === null || mission.proof_progress_key !== proofProgressKey) {
              throw new Error('participant_proof_attention_cache_mismatch')
            }
            if (reconcileProof) {
              const selected = notices
              // Native presentation can wait on the recipient. The ordinary
              // scheduler and other research keep running while it completes.
              this.queue('proof-attention', async () => {
                try {
                  await this.requireTools().proofAttention(selected)
                  this.proofAttentionFailure = null
                  if (selected === notices && !selected.length) reconcileProof = false
                } catch (error) {
                  const issue = this.describeFailure(error)
                  if (!isDeepStrictEqual(this.proofAttentionFailure, issue)) {
                    process.stderr.write(`${JSON.stringify({ subsystem: 'participant_proof_attention', ...issue })}\n`)
                  }
                  this.proofAttentionFailure = issue
                }
              })
            }
            this.maybeTriggerRole1AutoSplit(mission)
          }
        }
        await this.control?.refreshCapacity?.()
        for (const direction of this.pendingDirections.values()) if (!this.activeDirections.has(direction.operation_id)) this.queue(`direction:${direction.operation_id}`, () => this.reconcileDirection(direction))
        if (!this.stopping && !this.requireControl().blocked()) {
          this.scheduleTeams()
          for (const launch of this.organization.values()) {
            if (launch.record_kind === 'launch' && launch.document.state === 'authorized'
                && (this.closeoutAssignmentId === null || launch.document.target_id === this.closeoutAssignmentId)) this.queue(`launch:${launch.record_id}`, () => this.launch(launch))
          }
        }
        this.queueExecutions(parkedThisPass)
        await this.waitForNextPoll()
      }
    } finally { signal?.removeEventListener('abort', abort) }
  }

  private queueExecutions(parkedThisPass?: ReadonlyMap<ParticipantNativeExecution, string>): void {
    for (const [id, phase] of this.state.executionPhases()) {
      const key = 'execution:' + id
      // Work is already serialized by this key. Leave late native wakes for
      // the next eligible pass, which reads the then-current publication.
      if (phase === 'retired' || (phase !== 'failed' && this.work.has(key))) continue
      const execution = this.state.executionForPoll(id)!
      if (execution.phase === 'failed' && execution.unstartedTurnFailure) {
        // The stopped owner closed this custody before its first turn. Only
        // the ordinary Host can report that fact to Core after restart.
        if (this.row('participant', execution.participantId).document.execution_state !== 'failed') {
          this.queue(key, () => this.reportExecution(execution, 'failed'))
        }
        continue
      }
      if (execution.phase !== 'failed' && (this.closeoutAssignmentId === null || execution.assignmentId === this.closeoutAssignmentId)) {
        this.queue(key, () => this.reconcileExecution(execution, parkedThisPass))
      }
    }
  }

  async close(): Promise<void> {
    this.closing = true
    this.stopping = true
    this.operatorParkReceipts.clear()
    this.wake()
    await Promise.all([...this.work.values()])
    await this.a1Archive.refresh()
    await this.state.drain()
    await this.directions.drain()
    // close is not authority to kill retained calculations. Such custody makes
    // the stop incomplete and must be surfaced to the operator/recovery owner.
    const retained = this.executions().filter(e => !['suspended', 'retired', 'failed', 'completed', 'dispatch_prepared', 'dispatch_authorized'].includes(e.phase))
    if (retained.length > 0) throw new Error('Host still owns unresolved or retained participant execution')
    await Promise.all([...this.boundaries.entries()].map(async ([id, boundary]) => {
      await boundary.waitForFatalBoundaryFence()
      await this.closeNativeExecution(id, boundary)
      if (this.boundaries.get(id) === boundary) {
        this.recentReplies.delete(id)
        this.boundaries.delete(id)
        this.boundAssignmentInstructions.delete(id)
        this.suspendRecheckBackoff.delete(id)
        this.liveIncompleteOutputContinued.delete(id)
      }
    }))
    await this.toolOwners?.peerDiscuss?.close().catch(() => undefined)
    await this.scientificReading.flush()
    await this.bridge.close?.()
  }
}
