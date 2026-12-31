import { spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import path from 'node:path'
import readline from 'node:readline'

import type {
  CodexRawThreadReadResult,
  CodexRawThreadSummary,
  CreateThreadResponse,
  SubmitPromptResponse,
} from '../../codex-remote-core/dist/index.js'

import { createLogger } from './logger.js'
import {
  hasQualifiedCanonicalStartupFailure,
  managedInitialTurnDigest,
  isManagedParticipantLostSession,
  isNativePreExecStartupRefusal,
  isQualifiedNativeArgumentListStartupRefusal,
  isQualifiedNativeNulStartupRefusal,
  isNativeMissingPathStartupRefusal,
  NATIVE_PRE_EXEC_STARTUP_REFUSAL_EXECUTABLE_SHA256,
  NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256,
  projectManagedCapacity,
  type CodexManagedParticipantBoundary,
  type ManagedCapacityObservation,
  type ManagedParticipantCommand,
  type ManagedParticipantContinuingCommand,
  type ManagedParticipantClosedCustody,
  type ManagedParticipantCommandScope,
  type ManagedParticipantCommandPage,
  type ManagedParticipantCommandPageRequest,
  type ManagedParticipantControl,
  type ManagedParticipantCommandOperation,
  type ManagedParticipantCommandOutcome,
  type ManagedParticipantCodeModeOperation,
  type ManagedParticipantCodeModeOutcome,
  type ManagedParticipantActivationContent,
  type ManagedParticipantMaterializedIdentity,
  type ManagedParticipantIdentity,
  type ManagedParticipantHelperRetirement,
  type ManagedParticipantHelperRetirementRead,
  type ManagedParticipantHelperRetirementRequest,
  type ManagedParticipantInput,
  type ManagedHelperTurn,
  type ManagedParticipantInputLocator,
  type ManagedParticipantInputOptions,
  type ManagedParticipantPreparedInput,
  type ManagedParticipantInputReconciliation,
  type ManagedParticipantInputResult,
  type ManagedParticipantItemPage,
  type ManagedParticipantItemPageRequest,
  type ManagedParticipantParking,
  type ManagedParticipantRequest,
  type ManagedParticipantRetirement,
  type ManagedParticipantState,
  type ManagedParticipantTurnStatus,
  type ManagedSamplingFailure,
} from './managed-participant.js'
import {
  classifyCollaborationPrompt,
  decodeNativeAgentMessage,
  nativeObservationThreadId,
  projectNativeObservation,
  type CoreObservationDraft,
  type CoreObservationScope,
  type DecodedNativeAgentMessage,
} from './native-observation.js'
import type {
  RhObservationDetails,
  RhObservationPosition,
} from '../../codex-remote-core/dist/rh-observation.js'

export type CodexExecutionObservation = CoreObservationDraft & {
  phase: 'received' | 'processed' | 'rejected'
  caused_by: RhObservationPosition | null
  /** Actual handshake evidence for Host source provenance, never an expectation. */
  source_facts?: { codex_version: string }
}

type RuntimeObservationContext = {
  rawAgentMessage: DecodedNativeAgentMessage | null
  scope: CoreObservationScope
  message: unknown
  receipt: RhObservationPosition | null
  argumentsPosition?: ManagedToolParkEvent['argumentsPosition']
  projected: boolean
  rejected: boolean
  identity: CoreObservationDraft['identity'] | null
}

export type GoalFailureDiagnostic = RhObservationDetails['error']

type PendingRequest = {
  method: string
  observation?: { identity: CoreObservationDraft['identity']; receipt: RhObservationPosition | null }
  resolve: (value: any) => void
  reject: (error: Error) => void
  cleanup: () => void
}

/** Native app-server project identity; desktop UI project IDs are a different namespace. */
export type CodexNativeProject = { id: string; name: string; roots: Array<{ path: string }> }

export interface CodexBoundary {
  start(signal?: AbortSignal): Promise<void>
  stop(): Promise<void>
  isReady(): boolean
  getReadyReason(): string | null
  sanityCheck(signal?: AbortSignal): Promise<void>
  listThreads(): Promise<CodexRawThreadSummary[]>
  listProjects?(): Promise<CodexNativeProject[]>
  readThread(threadId: string, includeTurns?: boolean): Promise<CodexRawThreadReadResult>
  resumeThread(threadId: string): Promise<void>
  createThread(prompt: string): Promise<CreateThreadResponse>
  submitPrompt(threadId: string, prompt: string): Promise<SubmitPromptResponse>
  subscribe(listener: (message: any) => void): () => void
}

export type ThreadGoalStatus =
  | 'active'
  | 'paused'
  | 'blocked'
  | 'usageLimited'
  | 'complete'

export type ThreadGoal = {
  threadId: string
  objective: string
  status: ThreadGoalStatus
  tokenBudget?: number | null
  tokensUsed: number
  timeUsedSeconds: number
  createdAt: number
  updatedAt: number
}

export type GoalEpochDiagnosticTransitionSource =
  | 'app_server_notification'
  | 'host_issued_mutation'
  | 'readback'

export type GoalEpochDiagnosticErrorSubtype =
  | 'contextWindowExceeded'
  | 'sessionBudgetExceeded'
  | 'usageLimitExceeded'
  | 'serverOverloaded'
  | 'cyberPolicy'
  | 'misalignmentPolicyViolation'
  | 'httpConnectionFailed'
  | 'responseStreamConnectionFailed'
  | 'internalServerError'
  | 'unauthorized'
  | 'badRequest'
  | 'threadRollbackFailed'
  | 'sandboxError'
  | 'responseStreamDisconnected'
  | 'responseTooManyFailedAttempts'
  | 'activeTurnNotSteerableReview'
  | 'activeTurnNotSteerableCompact'
  | 'other'
  | 'unclassified'

export type GoalEpochDiagnosticEventKind =
  | 'goal_status_transition'
  | 'app_server_error'
  | 'same_turn_activity_after_transition'
  | 'context_management'
  | 'root_turn_terminal'
  | 'host_turn_interrupt_requested'

export type GoalEpochDiagnosticEvent = Readonly<{
  sequence: number
  kind: GoalEpochDiagnosticEventKind
  rootThreadId: string
  activeTurnId: string | null
  turnId: string | null
  priorGoalStatus: ThreadGoalStatus | null
  newGoalStatus: ThreadGoalStatus | null
  transitionSource: GoalEpochDiagnosticTransitionSource | null
  transitionCategory: 'thread/goal/updated' | 'thread/goal/set' | 'thread/goal/get' | null
  appServerEventCategory: string | null
  errorCategory: 'app_server_turn_error' | null
  errorSubtype: GoalEpochDiagnosticErrorSubtype | null
  errorClass: 'TurnError' | null
  errorCode: number | null
  errorWillRetry: boolean | null
  errorAssociatedWithRootTurn: boolean | null
  sameTurnActivityAfterError: boolean | null
  sameTurnActivityAfterBlocked: boolean | null
  compactionEventCategory:
    | 'context_compaction_started'
    | 'context_compaction_completed'
    | 'thread_compacted'
    | null
  blockedRecoveredWithoutHostIntervention: boolean | null
  rootTurnTerminalStatus: 'completed' | 'failed' | 'interrupted' | null
  hostTurnInterruptRequested: boolean
}>

/** Process-wide policy inherited by the root Goal and its native children. */
export type GoalProcessConfig = {
  permissionProfileId: string
  expectedCliVersion: string
  /** From the release owner's verified native executable identity. */
  nativeExecutableSha256?: string
  /** True when the release owner verified the pinned patched Linux Codex runtime. */
  nativeStartupRefusalQualified?: boolean
  expectedModelProvider: 'openai'
  expectedModel: string
  reasoningEffort: string
  /** Request a provider-generated, user-visible summary when the provider supports it. */
  publicReasoningSummary?: 'auto'
  /** Internal native helpers only; independent RH participants use reasoningEffort. */
  organicHelperReasoningEffort?: string
  modelCatalogPath: string
  appServerCwd: string
  protectedRoot: string
  readOnlyRoots?: readonly string[]
  /** Optional immutable tools prepended to the standard command search path. */
  shellBinPath?: string
  /** A release-supplied Python import directory for this Goal's shell commands. */
  pythonModulePath?: string
  /** Keep native proxy certificate artifacts in the private runtime outside the masked credential home. */
  runtimeProxyCertificates?: boolean
  /** Defaults to true. False confines model tools to local material and output. */
  networkAccess?: boolean
}

export type GoalEpochInstructionHierarchy = Readonly<{
  authorityRoot: string
  targetPath: string
  instructionFileName?: string
}>

export type GoalEpochEnvironmentSelection = Readonly<{
  environmentId: string
  cwd: string
}>

export type GoalEpochCapabilityRootSelection = Readonly<{
  kind: 'skill' | 'plugin'
  id: string
  location: Readonly<{
    type: 'environment'
    environmentId: string
    path: string
  }>
}>

export type GoalEpochToolAllowlistSelection = Readonly<{
  id: string
  enabledTools: readonly string[]
}>

export type GoalEpochBrowserSelection = Readonly<{
  mode: 'isolated_ephemeral_unauthenticated'
}>

export type GoalEpochCapabilitySelections = Readonly<{
  localRoots: readonly GoalEpochCapabilityRootSelection[]
  mcpServers: readonly GoalEpochToolAllowlistSelection[]
  apps: readonly GoalEpochToolAllowlistSelection[]
  browser: GoalEpochBrowserSelection | null
}>

export type GoalEpochNativeAgentRole = Readonly<{
  name: string
  description: string
  /** Release-owned, instruction-only generated TOML within an authorized read-only root. */
  configFile: string
}>

export type BoundedGoalEpochRequest = {
  objective: string
  developerInstructions: string
  instructionHierarchy?: GoalEpochInstructionHierarchy
  nativeAgentRoles?: readonly GoalEpochNativeAgentRole[]
  /** Root history data, appended before activation; never developer instructions. */
  initialContextText?: string
  dynamicTools: readonly DynamicToolSpec[]
  environments?: readonly GoalEpochEnvironmentSelection[]
  selectedCapabilities?: GoalEpochCapabilitySelections
}

export type BoundedGoalEpochIdentity = {
  threadId: string
}

export type DynamicToolSpec = {
  type: 'function'
  name: string
  description: string
  inputSchema: unknown
  deferLoading?: boolean
}

export type DynamicToolCall = {
  threadId: string
  turnId: string
  callId: string
  tool: string
  namespace: string | null
  arguments: unknown
}

type PendingManagedTool = Readonly<Pick<DynamicToolCall, 'threadId' | 'callId' | 'tool'> & { independentRead: boolean }>

/** Synchronous admission check across the managed root and its helpers. A
 * native operation without a dynamic call identity counts as a conflict. */
export type PendingManagedToolCheck = (matches: (pending: PendingManagedTool) => boolean) => boolean

export type DynamicToolContentItem =
  | { type: 'inputText'; text: string }
  | { type: 'inputImage'; imageUrl: string }

export type DynamicToolCallResult = {
  success: boolean
  /** Images supplement the existing leading text/metadata; empty responses remain valid. */
  contentItems: readonly [] | readonly [{ type: 'inputText'; text: string }, ...DynamicToolContentItem[]]
  /** Internal lifecycle intent consumed by Core and never sent over App Server JSON-RPC. */
  terminalHandoff?: 'owner_checkpoint'
  /** Sent only on the original calculation tool response; excluded from observed and replayable results. */
  nativeCalculationLaunch?: { command: string; cwd: string; calculation_id: string; run_token: string }
}

export type ManagedToolParkEvent = Readonly<{
  /** Null only for an observed, normally completed root turn with continuing custody. */
  pauseId: string | null
  argumentsPosition: Readonly<{ incarnation: string; sequence: number; contentKey: string }> | null
}>

export function undeliveredManagedHelperTool(call: DynamicToolCall, reason: string): DynamicToolCallResult {
  return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({
    status: 'not_executed', dispatch_state: 'not_started', reason,
    thread_id: call.threadId, turn_id: call.turnId, call_id: call.callId,
  }) }] }
}

export type GoalEpochCallerStatus = 'root' | GoalEpochDescendantStatus

export type GoalEpochOperationContext = Readonly<{
  signal: AbortSignal
  rootThreadId: string
  callerThreadId: string
  parentThreadId: string | null
  depth: number
  turnId: string | null
  status: GoalEpochCallerStatus
  grantId: string | null
  assignmentId: string | null
  /** Host-owned execution identity; native parentage remains unchanged. */
  executionId?: string
  mode?: 'goal' | 'turn'
  /** Authenticated native lineage inside one managed execution, never a model-supplied role. */
  internalHelper?: true
  /** Original native Sessions, when known as this helper's RPC arrives. */
  rootCustodyId?: string
  helperCustodyId?: string
}>

export class GoalEpochCancelledError extends Error {
  constructor(
    readonly phase: string,
    readonly reason: unknown,
  ) {
    super(`bounded Goal operation was explicitly cancelled during ${phase}`)
    this.name = 'GoalEpochCancelledError'
  }
}

export class GoalEpochStartEffectUnknownError extends Error {
  constructor(readonly reason: unknown, options?: ErrorOptions) {
    super('thread/start ended without one reconcilable root thread identity after cancellation', options)
    this.name = 'GoalEpochStartEffectUnknownError'
  }
}

class GoalEpochInitialContextAppendError extends Error {
  constructor(cause: unknown) {
    super(
      cause instanceof Error ? cause.message : 'initial Goal context append was not acknowledged',
      { cause },
    )
    this.name = 'GoalEpochInitialContextAppendError'
  }
}

/** This recovery attempt has not submitted thread/resume or acquired a new
 * native Session. The original thread and any prior custody remain separate;
 * the Host must still prove their closure before treating the execution as parked. */
export class ManagedParticipantRecoveryPreflightError extends Error {
  readonly code: string
  readonly nativeSubmissionStarted = false

  constructor(cause: unknown, readonly stage: 'request_validation' | 'native_identity_preflight' = 'native_identity_preflight') {
    super('Managed participant recovery failed before native resume submission', { cause })
    this.name = 'ManagedParticipantRecoveryPreflightError'
    // Only owner-defined exact messages receive a specific public code. Neither
    // provider responses nor private request/path text belong in diagnostic state.
    this.code = stage === 'request_validation' && cause instanceof Error
      && cause.message === 'instructionHierarchy.authorityRoot must be covered by readOnlyRoots'
      ? 'instruction_authority_outside_readonly_roots'
      : stage === 'request_validation' ? 'managed_request_validation_failed' : 'native_identity_preflight_failed'
  }
}

export class GoalEpochMissionConsistencyError extends Error {
  constructor(message: string, options?: ErrorOptions, readonly diagnostic?: GoalFailureDiagnostic) {
    super(message, options)
    this.name = 'GoalEpochMissionConsistencyError'
  }
}

export class GoalEpochSharedAuthorityLossError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options)
    this.name = 'GoalEpochSharedAuthorityLossError'
  }
}

export type GoalEpochDescendantStatus =
  | 'pending'
  | 'active'
  | 'complete'
  | 'interrupted'
  | 'failed'
  | 'archived'

export type GoalEpochDescendantState = {
  threadId: string
  parentThreadId: string
  activeTurnId: string | null
  status: GoalEpochDescendantStatus
}

export type GoalEpochDescendantToolGrantInput = Readonly<{
  rootThreadId: string
  childThreadId: string
  grantId: string
  assignmentId: string
  allowedToolNames: readonly string[]
}>

export type GoalEpochDirectChildToolGrantTargetInput = Readonly<{
  rootThreadId: string
  childThreadId: string
}>

export type GoalEpochDirectChildToolGrantTarget = Readonly<{
  rootThreadId: string
  childThreadId: string
  parentThreadId: string
  depth: number
  status: 'pending' | 'active'
  activeTurnId: string | null
}>

export type GoalEpochDescendantToolGrantBinding = Readonly<{
  rootThreadId: string
  childThreadId: string
  parentThreadId: string
  depth: number
  status: 'pending' | 'active'
  activeTurnId: string | null
  grantId: string
  assignmentId: string
  allowedToolNames: readonly string[]
}>

export type GoalEpochDescendantToolGrantRevocationReason =
  | 'child_turn_completed'
  | 'child_turn_failed'
  | 'child_turn_interrupted'
  | 'child_archived'
  | 'root_checkpoint'
  | 'goal_suspended'
  | 'goal_stopped'
  | 'goal_finalized'
  | 'boundary_process_exit'
  | 'runtime_removed'

export type GoalEpochDescendantToolGrantRevocation = Readonly<{
  rootThreadId: string
  childThreadId: string
  parentThreadId: string
  depth: number
  grantId: string
  assignmentId: string
  reason: GoalEpochDescendantToolGrantRevocationReason
}>

export type GoalEpochNativeMaterialObservation = Readonly<{
  /** Opaque custody idempotency key; not an attestation or completion witness. */
  observationId: string
  materialKind: 'assignment' | 'output'
  content: string
  rootThreadId: string
  parentThreadId: string
  childThreadId: string
}>

export type GoalEpochNativeMaterialCustodyOutcome =
  | Readonly<{
      status: 'captured'
      observationId: string
      captureRef: Readonly<{
        materialId: string
        revision: number
      }>
    }>
  | Readonly<{
      status: 'capture_recovery_required'
      observationId: string
      ownerCode: string
      executiveEpochId: string
      nativeLineage: Readonly<{
        materialKind: 'assignment' | 'output'
        rootThreadId: string
        parentThreadId: string
        childThreadId: string
      }>
      plaintextReference: Readonly<{
        kind: 'codex_native_material'
        observationId: string
        rootThreadId: string
        parentThreadId: string
        childThreadId: string
      }>
      recovery: Readonly<{
        operation: 'interpret_material'
        inputRoute: 'capture_scopes[].adopted_root_material'
        channel: 'native_assignment' | 'native_output'
      }>
    }>

export type GoalEpochState = {
  goal: ThreadGoal | null
  threadStatus: unknown
  activeTurnId: string | null
  descendants: readonly GoalEpochDescendantState[]
  nativeMaterialObservations: readonly GoalEpochNativeMaterialObservation[]
}

export type GoalEpochStopReason =
  | 'owner_checkpoint'
  | 'usage_limited'
  | 'operator_stop'
  | 'explicit_force_stop'
  | 'boundary_shutdown'
  | 'turn_start_failure'
  | 'model_contract_violation'
  | 'boundary_failure'
  | 'shared_authority_loss'
  | 'unknown_effect'
  | 'mission_consistency_failure'
  | 'dead_runner_recovery'

export type GoalEpochSuspensionReason = 'usage_limited' | 'operator_stop'

export type GoalEpochContainmentScope = 'goal_local' | 'mission_fence'

export type GoalEpochStopContext = {
  threadId: string
  turnId: string | null
  reason: GoalEpochStopReason
  containmentScope: GoalEpochContainmentScope
}

export type GoalEpochStopResult = {
  threadId: string
  goal: ThreadGoal | null
  interruptedTurnId: string | null
  goalCleared: boolean
  descendantsContained: number
  appServerTerminated: boolean
}

export type DeadRunnerRecoveryRequest = Readonly<{
  phase: 'pending' | 'registered'
  expectedObjective: string
}>

export type GoalEpochMaterializedIdentity = Readonly<{
  threadId: string
  workspaceRoot: string
}>

export interface CodexGoalEpochBoundary {
  findMaterializedGoalEpoch(signal?: AbortSignal): Promise<BoundedGoalEpochIdentity | null>
  startBoundedGoalEpoch(
    request: BoundedGoalEpochRequest,
    signal?: AbortSignal,
  ): Promise<BoundedGoalEpochIdentity>
  resumeBoundedGoalEpoch(
    threadId: string,
    request: BoundedGoalEpochRequest,
    signal?: AbortSignal,
  ): Promise<BoundedGoalEpochIdentity>
  getThreadGoal(threadId: string): Promise<ThreadGoal | null>
  readGoalEpochState(threadId: string, signal?: AbortSignal): Promise<GoalEpochState>
  pauseAndInterruptGoalEpoch(threadId: string): Promise<GoalEpochStopResult>
  suspendBoundedGoalEpoch(
    threadId: string,
    recovery?: DeadRunnerRecoveryRequest,
    reason?: GoalEpochSuspensionReason,
  ): Promise<GoalEpochStopResult>
  stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recovery?: DeadRunnerRecoveryRequest,
  ): Promise<GoalEpochStopResult>
  finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState>
  waitForFatalBoundaryFence(): Promise<void>
  clearThreadGoal(threadId: string): Promise<boolean>
  resolveDirectChildToolGrantTarget(
    input: GoalEpochDirectChildToolGrantTargetInput,
  ): GoalEpochDirectChildToolGrantTarget
  installDescendantToolGrant(
    input: GoalEpochDescendantToolGrantInput,
  ): GoalEpochDescendantToolGrantBinding
}

export type CodexAppServerBoundaryOptions = {
  restartOnUnexpectedExit?: boolean
  /** Process/config cwd only; never replaces a thread's selected workspace. */
  appServerCwd?: string
  goalPolicy?: GoalProcessConfig
  /** Active tool advertisement for one managed family, including recovered native threads. */
  managedDynamicToolExclusions?: { executionId: string; tools: readonly string[] }
  /** For an isolated family whose owner delivers the complete instruction hierarchy.
   * Only this App Server's async executor is sized. Its commands inherit no environment. */
  managedFamilyRuntime?: Readonly<{ instructions: 'host'; eventThreads: number }>
  /** Private admission endpoint supplied by the owning Mission Host only. */
  managedInferenceSocket?: string
  dynamicToolHandler?: (
    call: DynamicToolCall,
    context: GoalEpochOperationContext,
  ) => Promise<DynamicToolCallResult>
  /** The semantic owner may identify reads independent of pending owner effects.
   * A read requiring the family check stays ordered when it is unavailable. */
  isIndependentDynamicToolRead?: (call: DynamicToolCall, context: GoalEpochOperationContext,
    hasPending?: PendingManagedToolCheck) => boolean
  /** A missing helper binding can be verified before admitting this original
   * to the effect queue. An already bound caller returns null synchronously. */
  prepareManagedHelperTool?: (call: DynamicToolCall, context: GoalEpochOperationContext) => Promise<DynamicToolCallResult | null> | null
  /** A previously authorized root call never reached its handler because the Host parked it.
   * Return null for operations for which the Host has no recovery notice. */
  onManagedToolParkedBeforeDispatch?: (
    call: DynamicToolCall, context: GoalEpochOperationContext, event: ManagedToolParkEvent,
  ) => Promise<DynamicToolCallResult | null>
  /** Validate input without executing its effect. A managed Host can retain the
   * exact private request and refusal. State-dependent checks run in the effect lane. */
  preflightDynamicToolCall?: (
    call: DynamicToolCall,
    context: GoalEpochOperationContext,
  ) => Promise<DynamicToolCallResult | null>
  onGoalTermination?: (context: GoalEpochStopContext) => Promise<void>
  onMissionFence?: (context: GoalEpochStopContext, originalError?: unknown) => Promise<void>
  onNativeMaterialObserved?: (
    observation: GoalEpochNativeMaterialObservation,
    context: GoalEpochOperationContext,
  ) => Promise<GoalEpochNativeMaterialCustodyOutcome | void>
  onGoalEpochIdentityMaterialized?: (identity: GoalEpochMaterializedIdentity) => Promise<void>
  /** Persist the Core binding before any managed model turn can run. */
  onManagedParticipantIdentityMaterialized?: (
    identity: ManagedParticipantMaterializedIdentity,
  ) => Promise<void | ManagedParticipantActivationContent>
  /** Held canonical history is ready; retain current developer policy before release. */
  onManagedParticipantBeforeRelease?: (identity: ManagedParticipantIdentity & { custodyId: string }) => Promise<void>
  /** Current Host restriction, checked at the native release after asynchronous policy delivery. */
  mayReleaseManagedParticipant?: () => boolean
  /** An opportunity, not an assertion that queued input has been read. */
  onParticipantInputOpportunity?: (identity: ManagedParticipantIdentity) => void | Promise<void>
  onManagedHelperInputOpportunity?: (opportunity: ManagedHelperTurn) => void
  onGoalEpochDiagnostic?: (event: GoalEpochDiagnosticEvent) => void
  /** Observer admission is synchronous and best effort; it never owns research effects. */
  onExecutionObservation?: (event: CodexExecutionObservation) => RhObservationPosition | void
  onDescendantToolGrantRevoked?: (
    event: GoalEpochDescendantToolGrantRevocation,
  ) => Promise<void>
  /** Exhaustive ids of protected App-Server MCP definitions selectable by a Mission. */
  trustedMcpServerIds?: readonly string[]
  /** Exhaustive ids of protected connector definitions selectable by a Mission. */
  trustedAppIds?: readonly string[]
}

type ResolvedInstructionSource = Readonly<{ path: string; content: string }>

type ValidatedBoundedGoalEpochRequest = {
  managed?: ManagedParticipantRequest
  objective: string
  developerInstructions: string
  nativeAgentRoles: readonly GoalEpochNativeAgentRole[]
  initialContextText: string | null
  readOnlyRoots: readonly string[]
  permissionProfileId: string
  expectedModelProvider: 'openai'
  expectedModel: string
  reasoningEffort: string
  publicReasoningSummary?: 'auto'
  organicHelperReasoningEffort: string
  networkAccess: boolean
  dynamicTools: readonly DynamicToolSpec[]
  environments: readonly GoalEpochEnvironmentSelection[]
  selectedCapabilities: GoalEpochCapabilitySelections
  trustedMcpServerIds: readonly string[]
  trustedAppIds: readonly string[]
  workspaceRoot: string
}

type DescendantRuntime = {
  threadId: string
  parentThreadId: string
  admittedForMaterial: boolean
  agentPath: string | null
  depth: number
  activeTurnId: string | null
  status: GoalEpochDescendantStatus
  /** Cancels work when this caller's actual native turn ends; grants do not own reads. */
  dynamicOperationController: AbortController
  toolGrant: DescendantToolGrantRuntime | null
  /** First granted family survives revocation for this registered child's lifetime. */
  toolGrantFamily: DescendantToolGrantFamily | null
  /** Undefined until native thread-start source metadata establishes a role or its absence. */
  nativeAgentRole: string | null | undefined
}

type DescendantToolGrantRuntime = {
  grantId: string
  assignmentId: string
  family: DescendantToolGrantFamily
  allowedToolNames: ReadonlySet<string>
  controller: AbortController
}

type PendingNativeAgentMessage = Readonly<{
  decoded: DecodedNativeAgentMessage
  receiverThreadId: string
  observation: RuntimeObservationContext | null
}>

// Admission/lifecycle stays ordered, while completion can await owner work.
// Keeping the latter explicit also lets shutdown drain responses, not just RPCs.
type RuntimeMessageWork = { completions: Promise<unknown>[] }

type GoalRuntime = {
  managed?: ManagedParticipantRecord
  threadId: string
  workspaceRoot: string
  expectedObjective: string
  expectedModelProvider: 'openai'
  expectedModel: string
  reasoningEffort: string
  organicHelperReasoningEffort: string
  goal: ThreadGoal | null
  threadStatus: unknown
  activeTurnId: string | null
  toolNames: ReadonlySet<string>
  acceptingTools: boolean
  stopping: boolean
  dynamicOperationController: AbortController
  materialOperationController: AbortController
  stopPromise: Promise<GoalEpochStopResult> | null
  transitionKind: 'suspending' | 'stopping' | null
  firstTurn: Promise<string>
  resolveFirstTurn: (turnId: string) => void
  rejectFirstTurn: (error: Error) => void
  descendants: Map<string, DescendantRuntime>
  pendingAgentMessages: PendingNativeAgentMessage[]
  materials: Map<string, GoalEpochNativeMaterialObservation>
  pendingMaterials: Map<string, Promise<GoalEpochNativeMaterialCustodyOutcome | void>>
  diagnostic: {
    sequence: number
    blockedTurnId: string | null
    errorTurnId: string | null
    sameTurnActivityAfterBlockedEmitted: boolean
    sameTurnActivityAfterErrorEmitted: boolean
    hostInterventionAfterBlocked: boolean
    pendingReadbackTransition: {
      priorStatus: ThreadGoalStatus | null
      newStatus: ThreadGoalStatus
    } | null
  }
}

type ManagedParticipantRecord = {
  /** Native execution lineage; no independent scientific assignment. */
  internalHelperParentThreadId?: string
  internalHelperClosed?: boolean
  helperRetirementOperationId?: string
  helperFinalCommandSequence?: number
  retainedClosedState?: ManagedParticipantState
  acknowledgedClosedCustodies?: Set<string>
  policyDigest: string
  continuation?: ManagedParticipantRequest['continuation']
  /** Protect the interval between a successful start reply and its lifecycle events. */
  lastStartedTurnId?: string
  /** A request to hold or present mail can arrive during the Host's durable admission. */
  pendingHolds?: number
  inputRevision?: number
  /** Only a fully closed original Session can supply a transferred retry receipt. */
  closedSamplingCustodies?: Set<string>
  custodyId: string | null
  initialBindingPending: boolean
  unsubmittedInitialTurnSha256?: string
  helperRecoveryPending: boolean
  identity: ManagedParticipantIdentity
  objective: string
  lifecycle: ManagedParticipantState['lifecycle']
  commandCoverage: ManagedParticipantState['commandCoverage']
  commands: Map<string, ManagedParticipantCommand>
  commandSequence: number
  closedCommands: Map<string, { custodyId: string; command: ManagedParticipantCommand }>
  /** Histories of these physically terminated Sessions cannot establish old command registrations. */
  lostSessions?: Map<string, string>
  /** Also fences original helpers rediscovered from the root's graph after the Host's last census. */
  currentSessionHistoryOnly?: boolean
  pendingOwnerCalls: Set<string | PendingManagedTool>
  /** Shared by ordered calls admitted under this root turn before its next park. */
  queuedRootToolTurn?: { turnId: string; plannedPauseId?: string; completed?: true }
  inputQueue: Promise<void>
  inactive: Promise<void>
  signalInactive: () => void
  inputs: Map<string, { text: string | null; inputKind?: 'runtime_policy'; result: ManagedParticipantInputResult;
    preparationNotSubmitted?: true; afterTurnId?: string | null }>
}

type ContinuationClaim = NonNullable<ManagedParticipantInputOptions['afterInterruptedTurn' | 'afterCompletedTurn']>
type ContinuationPredecessor = Pick<ContinuationClaim, 'turnId' | 'custodyId'>

type GoalEpochDiagnosticEventInput = Readonly<
  Pick<GoalEpochDiagnosticEvent, 'kind'> &
    Partial<Omit<GoalEpochDiagnosticEvent, 'sequence' | 'kind' | 'rootThreadId' | 'activeTurnId'>>
>

type CachedDynamicToolCall = {
  fingerprint: string
  result: Promise<DynamicToolCallResult>
  independentRead: boolean
  helperRefusedBeforeDispatch?: boolean
  timings: { owner_queue_wait_ms?: number; owner_execution_ms?: number }
}

type ThreadBinding = {
  rootThreadId: string
  runtime: GoalRuntime
  descendant: DescendantRuntime | null
}

type DirectChildThreadBinding = ThreadBinding & {
  descendant: DescendantRuntime & { status: 'pending' | 'active' }
}

type CodexCliInvocation = {
  executable: string
  prefixArgs: readonly string[]
  shell: boolean
}

const REMOTE_CONTROL_DISABLED_ENV_VAR = 'CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED'
const DYNAMIC_TOOL_NAME = /^[A-Za-z0-9_-]+$/
const DESCENDANT_CANDIDATE_A1_REVIEW_TOOL_NAMES = [
  'rh_mission_a1_review',
  'rh_mission_a1_review_page',
] as const
const SHARED_RESEARCH_READ_TOOL_NAMES = [
  'rh_mission_research_read',
  'rh_mission_research_read_page',
] as const
const SHARED_RESEARCH_READ_TOOL_NAME_SET: ReadonlySet<string> = new Set(SHARED_RESEARCH_READ_TOOL_NAMES)
const DESCENDANT_ADMISSION_TOOL_NAMES = [
  'rh_mission_admission',
  'rh_mission_admission_page',
] as const
const DESCENDANT_TOOL_FAMILIES = [
  {
    family: 'candidate_a1_review',
    toolNames: DESCENDANT_CANDIDATE_A1_REVIEW_TOOL_NAMES,
  },
  {
    family: 'admission',
    toolNames: DESCENDANT_ADMISSION_TOOL_NAMES,
  },
] as const
type DescendantToolGrantFamily = (typeof DESCENDANT_TOOL_FAMILIES)[number]['family']
const DESCENDANT_TOOL_FAMILY_ROLES: Record<DescendantToolGrantFamily, string> = {
  candidate_a1_review: 'rh_restricted_review',
  admission: 'rh_restricted_review',
}
const DESCENDANT_TOOL_FAMILY_BY_NAME = new Map<string, DescendantToolGrantFamily>(
  DESCENDANT_TOOL_FAMILIES.flatMap(({ family, toolNames }) =>
    toolNames.map((name) => [name, family] as const),
  ),
)
const DESCENDANT_TOOL_NAME_SET = new Set<string>([
  ...SHARED_RESEARCH_READ_TOOL_NAMES,
  ...DESCENDANT_TOOL_FAMILY_BY_NAME.keys(),
])

function normalizeDescendantToolGrantSelection(
  input: readonly string[],
): Readonly<{ family: DescendantToolGrantFamily; allowedToolNames: readonly string[] }> {
  const invalidSelection = (): never => {
    throw new Error(
      'descendant tool grant must select a duplicate-free Candidate A1 review-tool subset or Admission tool subset',
    )
  }
  if (input.length === 0 || new Set(input).size !== input.length) {
    return invalidSelection()
  }
  const families = input.map((name) => DESCENDANT_TOOL_FAMILY_BY_NAME.get(name) ?? null)
  const family = families[0]
  if (!family || families.some((candidate) => candidate !== family)) {
    return invalidSelection()
  }
  const definition = DESCENDANT_TOOL_FAMILIES.find((candidate) => candidate.family === family)
  if (!definition) {
    return invalidSelection()
  }
  return {
    family,
    allowedToolNames: definition.toolNames.filter((name) => input.includes(name)),
  }
}

function descendantToolGrantLabel(family: DescendantToolGrantFamily): string {
  const labels: Record<DescendantToolGrantFamily, string> = {
    candidate_a1_review: 'Candidate A1 review',
    admission: 'Admission',
  }
  return labels[family]
}

const PERMISSION_PROFILE_ID = /^[A-Za-z0-9_.-]+$/
const THREAD_SOURCE_KINDS = [
  'cli',
  'vscode',
  'exec',
  'appServer',
  'subAgent',
  'subAgentReview',
  'subAgentCompact',
  'subAgentThreadSpawn',
  'subAgentOther',
  'unknown',
] as const

function cancellationError(signal: AbortSignal, phase: string): GoalEpochCancelledError {
  return new GoalEpochCancelledError(phase, signal.reason)
}

function isExplicitForceStop(signal: AbortSignal | undefined): boolean {
  return signal?.aborted === true && signal.reason === 'explicit_force_stop'
}

function throwIfCancelled(signal: AbortSignal | undefined, phase: string): void {
  if (signal?.aborted) {
    throw cancellationError(signal, phase)
  }
}

function requireNonEmpty(value: unknown, field: string): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error(field + ' must be a non-empty string')
  }
  return value.trim()
}

function requireClosedObject(
  value: unknown,
  keys: readonly string[],
  field: string,
): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(field + ' must be one object')
  }
  const record = value as Record<string, unknown>
  const actual = Object.keys(record).sort()
  const expected = [...keys].sort()
  if (
    actual.length !== expected.length ||
    actual.some((key, index) => key !== expected[index])
  ) {
    throw new Error(field + ' has the wrong closed shape')
  }
  return record
}

function requireExactIdentifier(value: unknown, field: string): string {
  if (
    typeof value !== 'string' ||
    !value ||
    value.trim() !== value ||
    [...value].some((character) => {
      const codePoint = character.codePointAt(0) ?? 0
      return codePoint < 32 || codePoint === 127
    })
  ) {
    throw new Error(field + ' must be one exact trimmed identifier without control characters')
  }
  return value
}

function normalizeRoots(values: readonly string[] | undefined, field: string): string[] {
  if (values === undefined) {
    return []
  }
  if (!Array.isArray(values)) {
    throw new Error(field + ' must be an array')
  }
  const roots = values.map((value) => {
    const candidate = requireNonEmpty(value, field)
    if (!path.isAbsolute(candidate)) {
      throw new Error(field + ' must contain only absolute paths')
    }
    return path.resolve(candidate)
  })
  const keys = roots.map((value) => (process.platform === 'win32' ? value.toLowerCase() : value))
  if (new Set(keys).size !== keys.length) {
    throw new Error(field + ' must not contain duplicate roots')
  }
  return roots.sort()
}

function pathIsWithin(root: string, candidate: string): boolean {
  const relative = path.relative(path.resolve(root), path.resolve(candidate))
  return relative === '' || (!relative.startsWith('..' + path.sep) && relative !== '..' && !path.isAbsolute(relative))
}

function resolveInstructionHierarchy(
  hierarchy: GoalEpochInstructionHierarchy | undefined,
  readOnlyRoots: readonly string[],
): ResolvedInstructionSource[] {
  if (!hierarchy) {
    return []
  }
  const authorityRoot = path.resolve(requireNonEmpty(hierarchy.authorityRoot, 'instructionHierarchy.authorityRoot'))
  const targetPath = path.resolve(requireNonEmpty(hierarchy.targetPath, 'instructionHierarchy.targetPath'))
  const fileName = hierarchy.instructionFileName ?? 'AGENTS.md'
  if (path.basename(fileName) !== fileName || fileName === '.' || fileName === '..') {
    throw new Error('instructionHierarchy.instructionFileName must be one file name')
  }
  if (!pathIsWithin(authorityRoot, targetPath)) {
    throw new Error('instructionHierarchy.targetPath must remain inside authorityRoot')
  }
  if (!readOnlyRoots.some((root) => pathIsWithin(root, authorityRoot))) {
    throw new Error('instructionHierarchy.authorityRoot must be covered by readOnlyRoots')
  }
  const directories: string[] = []
  let current = targetPath
  while (true) {
    directories.push(current)
    if (path.resolve(current) === authorityRoot) {
      break
    }
    current = path.dirname(current)
  }
  directories.reverse()
  const sources: ResolvedInstructionSource[] = []
  for (const directory of directories) {
    const sourcePath = path.join(directory, fileName)
    if (!fs.existsSync(sourcePath)) {
      continue
    }
    const stat = fs.lstatSync(sourcePath)
    if (!stat.isFile() || stat.isSymbolicLink()) {
      throw new Error('instruction source must be one regular non-symlink file: ' + sourcePath)
    }
    sources.push({ path: sourcePath, content: fs.readFileSync(sourcePath, 'utf8') })
  }
  return sources
}

function renderInstructions(
  developerInstructions: string,
  instructionSources: readonly ResolvedInstructionSource[],
): string {
  if (instructionSources.length === 0) {
    return developerInstructions
  }
  const inherited = instructionSources
    .map((source) => 'Instruction source: ' + source.path + '\n\n' + source.content)
    .join('\n\n')
  return developerInstructions + '\n\nInherited repository instructions:\n\n' + inherited
}

/** The same resolved instruction text is used for inspection and native delivery. */
export function resolveGoalEpochInstructions(
  request: Pick<BoundedGoalEpochRequest, 'developerInstructions' | 'instructionHierarchy'>,
  readOnlyRoots: readonly string[],
): Readonly<{ developerInstructions: string; instructionSources: readonly ResolvedInstructionSource[] }> {
  const developerInstructions = requireNonEmpty(request.developerInstructions, 'developerInstructions')
  const instructionSources = resolveInstructionHierarchy(request.instructionHierarchy, readOnlyRoots)
  return {
    developerInstructions: renderInstructions(developerInstructions, instructionSources),
    instructionSources,
  }
}

function normalizeDynamicTools(values: readonly DynamicToolSpec[]): DynamicToolSpec[] {
  if (!Array.isArray(values)) {
    throw new Error('dynamicTools must be an array')
  }
  const normalized = values.map((value) => {
    if (!value || value.type !== 'function' || !DYNAMIC_TOOL_NAME.test(value.name)) {
      throw new Error('dynamicTools contains an invalid function tool')
    }
    if (!value.inputSchema || typeof value.inputSchema !== 'object' || Array.isArray(value.inputSchema)) {
      throw new Error('dynamicTools.' + value.name + '.inputSchema must be an object schema')
    }
    return {
      type: 'function' as const,
      name: value.name,
      description: requireNonEmpty(value.description, 'dynamicTools.' + value.name + '.description'),
      inputSchema: value.inputSchema,
      ...(value.deferLoading === undefined ? {} : { deferLoading: value.deferLoading }),
    }
  })
  if (new Set(normalized.map((value) => value.name)).size !== normalized.length) {
    throw new Error('dynamicTools must not contain duplicate names')
  }
  return normalized
}

function existingNonSymlinkDirectory(value: unknown, field: string): string {
  const candidate = requireNonEmpty(value, field)
  if (!path.isAbsolute(candidate)) {
    throw new Error(field + ' must be an absolute local path')
  }
  let stat: fs.Stats
  try {
    stat = fs.lstatSync(candidate)
  } catch (error) {
    throw new Error(field + ' must be one existing local directory', { cause: error })
  }
  if (!stat.isDirectory() || stat.isSymbolicLink()) {
    throw new Error(field + ' must be one existing non-symlink local directory')
  }
  return fs.realpathSync(candidate)
}

function rejectSymlinksBelow(root: string, field: string): void {
  const pending = [root]
  while (pending.length > 0) {
    const directory = pending.pop()!
    for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
      const child = path.join(directory, entry.name)
      if (entry.isSymbolicLink()) {
        throw new Error(field + ' must not contain symlinks: ' + child)
      }
      if (entry.isDirectory()) {
        pending.push(child)
      }
    }
  }
}

function canonicalExistingRoots(values: readonly string[], field: string): string[] {
  return values.map((value, index) =>
    existingNonSymlinkDirectory(value, `${field}[${index}]`),
  )
}

function canonicalProtectedRoot(value: string): string {
  try {
    return fs.realpathSync(value)
  } catch {
    return path.resolve(value)
  }
}

const LOCAL_ENVIRONMENT_ID = 'local'

function normalizeEnvironmentSelections(
  values: readonly GoalEpochEnvironmentSelection[] | undefined,
  writableRoot: string,
): GoalEpochEnvironmentSelection[] {
  const supplied = values ?? [{ environmentId: LOCAL_ENVIRONMENT_ID, cwd: writableRoot }]
  if (!Array.isArray(supplied)) {
    throw new Error('environments must be an array')
  }
  if (supplied.length !== 1) {
    throw new Error('bounded Goal environments must select exactly one local environment')
  }
  const [value] = supplied
  const environmentId = requireNonEmpty(value?.environmentId, 'environments.environmentId')
  if (environmentId !== LOCAL_ENVIRONMENT_ID) {
    throw new Error('bounded Goal environments must use the local environment')
  }
  const cwdInput = requireNonEmpty(value?.cwd, 'environments[0].cwd')
  if (!path.isAbsolute(cwdInput)) {
    throw new Error('environments[0].cwd must be an absolute local path')
  }
  const cwd = path.resolve(cwdInput)
  const canonicalWritableRoot = path.resolve(writableRoot)
  if (
    !pathIsWithin(canonicalWritableRoot, cwd) ||
    !pathIsWithin(cwd, canonicalWritableRoot)
  ) {
    throw new Error('bounded Goal local environment cwd must equal its writable Goal workspace')
  }
  return [{ environmentId: LOCAL_ENVIRONMENT_ID, cwd: canonicalWritableRoot }]
}

function normalizeCapabilityRootSelections(
  values: readonly GoalEpochCapabilityRootSelection[],
  environments: readonly GoalEpochEnvironmentSelection[],
  readOnlyRoots: readonly string[],
  writableRoot: string,
  protectedRoot: string,
): GoalEpochCapabilityRootSelection[] {
  if (!Array.isArray(values)) {
    throw new Error('selectedCapabilities.localRoots must be an array')
  }
  const environmentById = new Map(
    environments.map((environment) => [environment.environmentId, environment]),
  )
  const canonicalReadOnlyRoots = canonicalExistingRoots(
    readOnlyRoots,
    'goalPolicy.readOnlyRoots',
  )
  const canonicalProtected = canonicalProtectedRoot(protectedRoot)
  const normalized = values.map((value, index) => {
    const root = requireClosedObject(
      value,
      ['kind', 'id', 'location'],
      `selectedCapabilities.localRoots[${index}]`,
    )
    if (root.kind !== 'skill' && root.kind !== 'plugin') {
      throw new Error('selectedCapabilities.localRoots.kind must be skill or plugin')
    }
    const kind: 'skill' | 'plugin' = root.kind
    const location = requireClosedObject(
      root.location,
      ['type', 'environmentId', 'path'],
      `selectedCapabilities.localRoots[${index}].location`,
    )
    if (location.type !== 'environment') {
      throw new Error('selectedCapabilities.localRoots must use an environment location')
    }
    const environmentId = requireNonEmpty(
      location.environmentId,
      'selectedCapabilities.localRoots.location.environmentId',
    )
    const environment = environmentById.get(environmentId)
    if (!environment) {
      throw new Error('selectedCapabilities.localRoots must reference a supplied environment')
    }
    if (environmentId !== LOCAL_ENVIRONMENT_ID) {
      throw new Error('selectedCapabilities.localRoots currently support only the local environment')
    }
    const selectedRootInput = requireNonEmpty(
      location.path,
      `selectedCapabilities.localRoots[${index}].location.path`,
    )
    if (!path.isAbsolute(selectedRootInput)) {
      throw new Error(`selectedCapabilities.localRoots[${index}].location.path must be an absolute local path`)
    }
    const lexicalSelectedRoot = path.resolve(selectedRootInput)
    const lexicalWritableRoot = path.resolve(writableRoot)
    const lexicalProtectedRoot = path.resolve(protectedRoot)
    if (
      pathIsWithin(lexicalWritableRoot, lexicalSelectedRoot) ||
      pathIsWithin(lexicalSelectedRoot, lexicalWritableRoot)
    ) {
      throw new Error('selectedCapabilities.localRoots must not overlap the writable Goal root')
    }
    if (
      pathIsWithin(lexicalProtectedRoot, lexicalSelectedRoot) ||
      pathIsWithin(lexicalSelectedRoot, lexicalProtectedRoot)
    ) {
      throw new Error('selectedCapabilities.localRoots must not overlap the protected Goal root')
    }
    const selectedRoot = existingNonSymlinkDirectory(
      selectedRootInput,
      `selectedCapabilities.localRoots[${index}].location.path`,
    )
    if (!canonicalReadOnlyRoots.some((root) => pathIsWithin(root, selectedRoot))) {
      throw new Error(
        'selectedCapabilities.localRoots must stay inside one authorized read-only Goal root',
      )
    }
    const canonicalWritableRoot = canonicalProtectedRoot(writableRoot)
    if (
      pathIsWithin(canonicalWritableRoot, selectedRoot) ||
      pathIsWithin(selectedRoot, canonicalWritableRoot)
    ) {
      throw new Error('selectedCapabilities.localRoots must not overlap the writable Goal root')
    }
    if (
      pathIsWithin(canonicalProtected, selectedRoot) ||
      pathIsWithin(selectedRoot, canonicalProtected)
    ) {
      throw new Error('selectedCapabilities.localRoots must not overlap the protected Goal root')
    }
    rejectSymlinksBelow(
      selectedRoot,
      `selectedCapabilities.localRoots[${index}].location.path`,
    )
    return {
      kind,
      id: requireExactIdentifier(root.id, 'selectedCapabilities.localRoots.id'),
      location: {
        type: 'environment' as const,
        environmentId,
        path: selectedRoot,
      },
    }
  })
  if (new Set(normalized.map((value) => value.id)).size !== normalized.length) {
    throw new Error('selectedCapabilities.localRoots must not contain duplicate ids')
  }
  const selectedPathKeys = normalized.map((value) =>
    process.platform === 'win32'
      ? value.location.path.toLowerCase()
      : value.location.path,
  )
  if (new Set(selectedPathKeys).size !== normalized.length) {
    throw new Error('selectedCapabilities.localRoots must not contain duplicate paths')
  }
  return normalized
}

function normalizeToolAllowlistSelections(
  values: readonly GoalEpochToolAllowlistSelection[],
  field: string,
): GoalEpochToolAllowlistSelection[] {
  if (!Array.isArray(values)) {
    throw new Error(field + ' must be an array')
  }
  const normalized = values.map((value, index) => {
    const location = `${field}[${index}]`
    const record = requireClosedObject(value, ['id', 'enabledTools'], location)
    const id = requireExactIdentifier(record.id, `${location}.id`)
    if (!Array.isArray(record.enabledTools)) {
      throw new Error(`${location}.enabledTools must be an array`)
    }
    const enabledTools = record.enabledTools.map((tool, toolIndex) =>
      requireExactIdentifier(tool, `${location}.enabledTools[${toolIndex}]`),
    )
    if (enabledTools.length === 0) {
      throw new Error(`${location}.enabledTools must name at least one exact tool`)
    }
    if (new Set(enabledTools).size !== enabledTools.length) {
      throw new Error(`${location}.enabledTools must not contain duplicate tools`)
    }
    return { id, enabledTools }
  })
  if (new Set(normalized.map((value) => value.id)).size !== normalized.length) {
    throw new Error(field + ' must not contain duplicate ids')
  }
  return normalized
}

function normalizeTrustedCapabilityIds(
  values: readonly string[] | undefined,
  field: 'trustedMcpServerIds' | 'trustedAppIds',
): string[] {
  if (values === undefined) {
    return []
  }
  if (!Array.isArray(values)) {
    throw new Error(field + ' must be an array')
  }
  const normalized = values.map((value, index) =>
    requireExactIdentifier(value, `${field}[${index}]`),
  )
  if (new Set(normalized).size !== normalized.length) {
    throw new Error(field + ' must not contain duplicate ids')
  }
  return normalized
}

function normalizeCapabilitySelections(
  value: GoalEpochCapabilitySelections | undefined,
  environments: readonly GoalEpochEnvironmentSelection[],
  readOnlyRoots: readonly string[],
  writableRoot: string,
  protectedRoot: string,
  trustedMcpServerIds: readonly string[],
  trustedAppIds: readonly string[],
): GoalEpochCapabilitySelections {
  const supplied = value ?? {
    localRoots: [],
    mcpServers: [],
    apps: [],
    browser: null,
  }
  const selection = requireClosedObject(
    supplied,
    ['localRoots', 'mcpServers', 'apps', 'browser'],
    'selectedCapabilities',
  )
  const localRoots = normalizeCapabilityRootSelections(
    selection.localRoots as readonly GoalEpochCapabilityRootSelection[],
    environments,
    readOnlyRoots,
    writableRoot,
    protectedRoot,
  )
  const mcpServers = normalizeToolAllowlistSelections(
    selection.mcpServers as readonly GoalEpochToolAllowlistSelection[],
    'selectedCapabilities.mcpServers',
  )
  const trusted = new Set(trustedMcpServerIds)
  const untrusted = mcpServers.find((server) => !trusted.has(server.id))
  if (untrusted) {
    throw new Error(
      `selectedCapabilities.mcpServers contains untrusted preconfigured server id ${untrusted.id}`,
    )
  }
  const apps = normalizeToolAllowlistSelections(
    selection.apps as readonly GoalEpochToolAllowlistSelection[],
    'selectedCapabilities.apps',
  )
  const trustedApps = new Set(trustedAppIds)
  const untrustedApp = apps.find((app) => !trustedApps.has(app.id))
  if (untrustedApp) {
    throw new Error(
      `selectedCapabilities.apps contains untrusted connector id ${untrustedApp.id}`,
    )
  }
  const browserRecord = selection.browser === null
    ? null
    : requireClosedObject(selection.browser, ['mode'], 'selectedCapabilities.browser')
  if (
    browserRecord !== null &&
    browserRecord.mode !== 'isolated_ephemeral_unauthenticated'
  ) {
    throw new Error(
      'selectedCapabilities.browser must select only the isolated ephemeral unauthenticated browser',
    )
  }
  return {
    localRoots,
    mcpServers,
    apps,
    browser: browserRecord === null
      ? null
      : { mode: 'isolated_ephemeral_unauthenticated' },
  }
}

function goalProcessFeatureConfig(networkAccess = true): Record<string, boolean> {
  return {
    browser_use_full_cdp_access: false,
    // Disable direct turn-interrupt cell teardown so explicit Host code-mode collection custody survives interrupted turns.
    code_mode_interrupt: false,
    goals: true,
    in_app_browser: false,
    multi_agent: networkAccess,
    plugin_sharing: false,
    plugins: false,
    remote_plugin: false,
    remote_models: false,
    rollout_budget: false,
    shell_tool: true,
    skill_mcp_dependency_install: false,
    token_budget: false,
    // Provider-hosted tools and ambient hooks are not confined by shell network policy.
    ...(!networkAccess ? {
      apps: false,
      browser_use: false,
      browser_use_external: false,
      computer_use: false,
      enable_mcp_apps: false,
      hooks: false,
      image_generation: false,
      memories: false,
      standalone_web_search: false,
    } : {}),
  }
}

function goalThreadFeatureConfig(
  selected: GoalEpochCapabilitySelections,
  networkAccess: boolean,
): Record<string, boolean> {
  const hasApps = selected.apps.length > 0
  const hasBrowser = selected.browser !== null
  const hasPlugins = selected.localRoots.some((root) => root.kind === 'plugin')
  return {
    ...goalProcessFeatureConfig(networkAccess),
    apps: hasApps,
    browser_use: hasBrowser,
    browser_use_external: hasBrowser,
    computer_use: hasBrowser,
    enable_mcp_apps: hasApps,
    plugins: hasPlugins,
  }
}

function quotedTomlKeySegment(value: string): string {
  return JSON.stringify(value)
}

function goalCapabilityThreadConfig(
  selected: GoalEpochCapabilitySelections,
  trustedMcpServerIds: readonly string[],
  trustedAppIds: readonly string[],
): Record<string, unknown> {
  const config: Record<string, unknown> = {
    'orchestrator.skills.enabled': selected.localRoots.length > 0,
    'orchestrator.mcp.enabled': selected.mcpServers.length > 0,
    'apps._default.enabled': false,
    'apps._default.destructive_enabled': false,
    'apps._default.open_world_enabled': false,
  }
  const selectedMcpById = new Map(
    selected.mcpServers.map((server) => [server.id, server]),
  )
  for (const id of trustedMcpServerIds) {
    const key = `mcp_servers.${quotedTomlKeySegment(id)}`
    const selection = selectedMcpById.get(id)
    config[`${key}.enabled`] = selection !== undefined
    config[`${key}.enabled_tools`] = selection ? [...selection.enabledTools] : []
  }
  const selectedAppById = new Map(selected.apps.map((app) => [app.id, app]))
  for (const id of trustedAppIds) {
    const key = `apps.${quotedTomlKeySegment(id)}`
    const app = selectedAppById.get(id)
    config[`${key}.enabled`] = app !== undefined
    config[`${key}.default_tools_enabled`] = false
    config[`${key}.default_tools_approval_mode`] = 'auto'
    config[`${key}.destructive_enabled`] = false
    config[`${key}.open_world_enabled`] = false
    for (const tool of app?.enabledTools ?? []) {
      const toolKey = `${key}.tools.${quotedTomlKeySegment(tool)}`
      config[`${toolKey}.enabled`] = true
      config[`${toolKey}.approval_mode`] = 'auto'
    }
  }
  return config
}

// Codex 0.144.1 has no null/unbounded representation for its V1 thread capacity.
// The pinned amd64 runtime accepts signed TOML integers, so its representational
// maximum removes the product's default six-thread ceiling without allocating
// workers in advance. Provider and finite host capacity remain the real bounds.
const CODEX_V1_THREAD_CAPACITY_TOML = '9223372036854775807'
const GOAL_DELEGATION_MAX_DEPTH = 2

function normalizeNativeAgentRoles(
  values: readonly GoalEpochNativeAgentRole[] | undefined,
  readOnlyRoots: readonly string[],
): GoalEpochNativeAgentRole[] {
  if (values === undefined) return []
  if (!Array.isArray(values)) throw new Error('nativeAgentRoles must be an array')
  if (values.length === 0) return []
  const roots = canonicalExistingRoots(readOnlyRoots, 'goalPolicy.readOnlyRoots')
  const normalized = values.map((value, index) => {
    const field = `nativeAgentRoles[${index}]`
    const record = requireClosedObject(value, ['name', 'description', 'configFile'], field)
    const name = requireExactIdentifier(record.name, field + '.name')
    if (!/^[a-z][a-z0-9_-]*$/.test(name)) {
      throw new Error(field + '.name must be one lowercase native role identifier')
    }
    const description = requireNonEmpty(record.description, field + '.description')
    const candidate = requireNonEmpty(record.configFile, field + '.configFile')
    if (!path.isAbsolute(candidate)) {
      throw new Error(field + '.configFile must be an absolute local path')
    }
    const stat = fs.lstatSync(candidate)
    if (!stat.isFile() || stat.isSymbolicLink()) {
      throw new Error(field + '.configFile must be one regular non-symlink file')
    }
    const configFile = fs.realpathSync(candidate)
    if (!roots.some((root) => pathIsWithin(root, configFile))) {
      throw new Error(field + '.configFile must remain inside an authorized read-only root')
    }
    // The native loader warns and skips bad roles. Reject an invalid generated
    // file here instead of silently falling back to inherited root instructions.
    // This closed format cannot override model, provider, effort or permissions.
    const content = fs.readFileSync(configFile, 'utf8')
    const assignment = /^developer_instructions = ("[\s\S]*")\n$/.exec(content)
    let instructions: unknown
    try {
      instructions = assignment === null ? null : JSON.parse(assignment[1]!)
    } catch {
      instructions = null
    }
    if (
      typeof instructions !== 'string' ||
      !instructions.trim() ||
      content !== `developer_instructions = ${JSON.stringify(instructions)}\n`
    ) {
      throw new Error(field + '.configFile must contain only the canonical generated developer_instructions assignment')
    }
    return { name, description, configFile }
  })
  if (new Set(normalized.map(({ name }) => name)).size !== normalized.length) {
    throw new Error('nativeAgentRoles must not contain duplicate names')
  }
  return normalized
}

function nativeAgentRoleThreadConfig(
  roles: readonly GoalEpochNativeAgentRole[],
): Record<string, string> {
  return Object.fromEntries(roles.flatMap(({ name, description, configFile }) => {
    // App Server overrides are literal dotted paths, not TOML source keys.
    // Normalization already restricts role names to one unquoted segment.
    const key = 'agents.' + name
    return [[key + '.description', description], [key + '.config_file', configFile]]
  }))
}

// The native default for persistent reasoning is ExplicitRequestOnly. This
// Mission already commissions substantive parallel work at the root. Deliver
// that standing request in the same native mode slot on creation and resume,
// including a change from the default in an existing thread's world state.
// The mode also reaches descendants. Only the Host's current developer
// instructions select the family's depth and scope, including on fork-none.
function managedDelegationThreadConfig(managed: ManagedParticipantRequest, effort: string) {
  const enabled = managed.allowInternalHelpers !== false
  return {
    'agents.enabled': enabled,
    'features.multi_agent': enabled,
    'features.multi_agent_v2.enabled': enabled,
    'features.goals': managed.mode === 'goal',
    ...(enabled && managed.mode === 'turn' && managed.continuation?.owner === 'apeiros' && effort === 'persistent'
      ? { 'features.multi_agent_v2.multi_agent_mode_hint_text': [
        'The Mission explicitly requests proactive parallel work by its appointed root participant. This replaces earlier root guidance to wait for an individual delegation request.',
        'At the root, use direct helpers for distinct substantial work whenever that materially advances your assignment. Keep making progress yourself. Reassess new opportunities as results arrive, including after interruptions. Avoid duplication and busywork.',
        'Check results before repeating any effect. Use followup_task for the remaining work of an idle helper. send_message alone only queues mail. A new independent task can go to a new helper.',
        'If you are a helper, do your own assigned work and return it to your immediate parent. Further delegation requires explicit permission in the current Host instructions for this family at your actual depth. Where permitted, use distinct parallel help within that scope. Otherwise ask your parent for additional help.',
      ].join(' ') } : {}),
  }
}

function goalDelegationThreadConfig(): Record<string, boolean | number> {
  return {
    'features.multi_agent_v2.enabled': false,
    'agents.max_depth': GOAL_DELEGATION_MAX_DEPTH,
  }
}

function normalizeGoalProcessConfig(config: GoalProcessConfig, workspaceRoot: string): GoalProcessConfig & {
  organicHelperReasoningEffort: string
  appServerCwd: string
  modelCatalogPath: string
  protectedRoot: string
  readOnlyRoots: readonly string[]
  networkAccess: boolean
} {
  if (config.networkAccess !== undefined && typeof config.networkAccess !== 'boolean') {
    throw new Error('goalPolicy.networkAccess must be a boolean')
  }
  const networkAccess = config.networkAccess ?? true
  const permissionProfileId = requireNonEmpty(config.permissionProfileId, 'goalPolicy.permissionProfileId')
  if (!PERMISSION_PROFILE_ID.test(permissionProfileId)) {
    throw new Error('goalPolicy.permissionProfileId is invalid')
  }
  const expectedCliVersion = requireNonEmpty(
    config.expectedCliVersion,
    'goalPolicy.expectedCliVersion',
  )
  if (!/^\d+\.\d+\.\d+$/.test(expectedCliVersion)) {
    throw new Error('goalPolicy.expectedCliVersion must be one exact stable Codex version')
  }
  if (config.expectedModelProvider !== 'openai') {
    throw new Error('goalPolicy.expectedModelProvider must be openai')
  }
  const expectedModel = requireNonEmpty(config.expectedModel, 'goalPolicy.expectedModel')
  const reasoningEffort = requireNonEmpty(config.reasoningEffort, 'goalPolicy.reasoningEffort')
  if (config.publicReasoningSummary !== undefined && config.publicReasoningSummary !== 'auto') {
    throw new Error('invalid public reasoning summary selection')
  }
  const organicHelperReasoningEffort = config.organicHelperReasoningEffort === undefined ? reasoningEffort
    : requireNonEmpty(config.organicHelperReasoningEffort, 'goalPolicy.organicHelperReasoningEffort')
  if ([reasoningEffort, organicHelperReasoningEffort].some(effort => !['low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'persistent'].includes(effort))) {
    throw new Error('Goal reasoning policy must select supported concrete root and organic helper efforts')
  }
  const modelCatalogPathInput = requireNonEmpty(
    config.modelCatalogPath,
    'goalPolicy.modelCatalogPath',
  )
  if (!path.isAbsolute(modelCatalogPathInput)) {
    throw new Error('goalPolicy.modelCatalogPath must be an absolute path')
  }
  const modelCatalogPath = path.resolve(modelCatalogPathInput)
  const appServerCwdInput = requireNonEmpty(config.appServerCwd, 'goalPolicy.appServerCwd')
  if (!path.isAbsolute(appServerCwdInput)) {
    throw new Error('goalPolicy.appServerCwd must be an absolute path')
  }
  const appServerCwd = path.resolve(appServerCwdInput)
  const protectedRootInput = requireNonEmpty(config.protectedRoot, 'goalPolicy.protectedRoot')
  if (!path.isAbsolute(protectedRootInput)) {
    throw new Error('goalPolicy.protectedRoot must be an absolute path')
  }
  const protectedRoot = path.resolve(protectedRootInput)
  const readOnlyRoots = normalizeRoots(config.readOnlyRoots, 'goalPolicy.readOnlyRoots')
  for (const field of ['shellBinPath', 'pythonModulePath'] as const) {
    const dir = config[field]
    if (dir !== undefined && (
      path.resolve(dir) !== dir || dir.includes(path.delimiter) ||
      !readOnlyRoots.some(root => pathIsWithin(root, dir))
    )) {
      throw new Error(`goalPolicy.${field} must select one absolute directory within a read-only Goal root`)
    }
  }
  const writableRoot = path.resolve(workspaceRoot)
  if (
    !path.isAbsolute(workspaceRoot) ||
    readOnlyRoots.some(
      (root) => pathIsWithin(writableRoot, root) || pathIsWithin(root, writableRoot),
    )
  ) {
    throw new Error('goalPolicy roots do not preserve one separate writable Goal root')
  }
  if (
    pathIsWithin(protectedRoot, writableRoot) ||
    pathIsWithin(writableRoot, protectedRoot) ||
    readOnlyRoots.some(
      (root) => pathIsWithin(protectedRoot, root) || pathIsWithin(root, protectedRoot),
    )
  ) {
    throw new Error('goalPolicy.protectedRoot must not overlap any readable or writable Goal root')
  }
  if (
    pathIsWithin(appServerCwd, writableRoot) ||
    pathIsWithin(writableRoot, appServerCwd) ||
    pathIsWithin(appServerCwd, protectedRoot) ||
    pathIsWithin(protectedRoot, appServerCwd) ||
    readOnlyRoots.some(
      (root) => pathIsWithin(appServerCwd, root) || pathIsWithin(root, appServerCwd),
    )
  ) {
    throw new Error('goalPolicy.appServerCwd must be separate from Goal readable, writable, and protected roots')
  }
  if (!readOnlyRoots.some((root) => pathIsWithin(root, modelCatalogPath))) {
    throw new Error('goalPolicy.modelCatalogPath must stay inside one read-only Goal root')
  }
  return {
    permissionProfileId,
    expectedCliVersion,
    nativeExecutableSha256: config.nativeExecutableSha256,
    nativeStartupRefusalQualified: config.nativeStartupRefusalQualified,
    expectedModelProvider: 'openai',
    expectedModel,
    reasoningEffort,
    publicReasoningSummary: config.publicReasoningSummary,
    organicHelperReasoningEffort,
    modelCatalogPath,
    appServerCwd,
    protectedRoot,
    readOnlyRoots,
    shellBinPath: config.shellBinPath,
    pythonModulePath: config.pythonModulePath,
    runtimeProxyCertificates: config.runtimeProxyCertificates,
    networkAccess,
  }
}

export function goalConfigArgs(config: GoalProcessConfig | undefined, workspaceRoot: string): string[] {
  if (!config) {
    return []
  }
  const policy = normalizeGoalProcessConfig(config, workspaceRoot)
  const writableRoot = path.resolve(workspaceRoot).replaceAll('\\', '/')
  const protectedRoot = policy.protectedRoot.replaceAll('\\', '/')
  const readOnlyRoots = policy.readOnlyRoots.map((root) => root.replaceAll('\\', '/'))
  const workspaceRoots = JSON.stringify(writableRoot) + ' = true'
  const filesystem = [
    '":root" = "deny"',
    '":minimal" = "read"',
    '":workspace_roots" = { "." = "write" }',
    ...readOnlyRoots.map((root) => JSON.stringify(root) + ' = "read"'),
    JSON.stringify(protectedRoot) + ' = "deny"',
  ].join(', ')
  const profile = [
    '{ description = "Bounded Goal workspace confinement"',
    'extends = ":workspace"',
    'workspace_roots = { ' + workspaceRoots + ' }',
    'filesystem = { ' + filesystem + ' }',
    policy.networkAccess
      ? 'network = { enabled = true, mode = "limited", allow_local_binding = false, allow_upstream_proxy = false, dangerously_allow_non_loopback_proxy = false, dangerously_allow_all_unix_sockets = false, domains = { "*" = "allow" } } }'
      : 'network = { enabled = false } }',
  ].join(', ')
  const overrides = [
    'permissions.' + policy.permissionProfileId + '=' + profile,
    'default_permissions=' + JSON.stringify(policy.permissionProfileId),
    'model=' + JSON.stringify(policy.expectedModel),
    'model_provider="openai"',
    'model_reasoning_effort=' + JSON.stringify(policy.reasoningEffort),
    ...(policy.publicReasoningSummary ? ['model_reasoning_summary=' + JSON.stringify(policy.publicReasoningSummary)] : []),
    'agents.default_subagent_model=' + JSON.stringify(policy.expectedModel),
    'agents.default_subagent_reasoning_effort=' + JSON.stringify(policy.organicHelperReasoningEffort),
    'model_catalog_json=' + JSON.stringify(policy.modelCatalogPath),
    'tool_output_token_limit=' + CODEX_V1_THREAD_CAPACITY_TOML,
    'web_search=' + JSON.stringify(policy.networkAccess ? 'live' : 'disabled'),
    'apps._default.enabled=false',
    'apps._default.destructive_enabled=false',
    'apps._default.open_world_enabled=false',
    'shell_environment_policy.inherit="none"',
    'shell_environment_policy.set.PATH=' + JSON.stringify(policy.shellBinPath ? policy.shellBinPath + ':/usr/bin:/bin' : '/usr/bin:/bin'),
    ...(policy.pythonModulePath ? ['shell_environment_policy.set.PYTHONPATH=' + JSON.stringify(policy.pythonModulePath)] : []),
    'shell_environment_policy.ignore_default_excludes=false',
    'project_root_markers=[]',
    'skills.bundled.enabled=false',
    'orchestrator.skills.enabled=' + policy.networkAccess,
    ...(!policy.networkAccess ? ['orchestrator.mcp.enabled=false'] : []),
    'tools.experimental_request_user_input.enabled=false',
    'features.multi_agent_v2.enabled=false',
    'agents.max_depth=' + GOAL_DELEGATION_MAX_DEPTH,
    'agents.max_threads=' + CODEX_V1_THREAD_CAPACITY_TOML,
    'features.network_proxy.enabled=' + policy.networkAccess,
    ...Object.entries(goalProcessFeatureConfig(policy.networkAccess)).map(([name, enabled]) => 'features.' + name + '=' + enabled),
  ]
  return ['--strict-config', ...overrides.flatMap((value) => ['-c', value])]
}

function assertConfigIsolatedDirectory(root: string, label: string): void {
  let stat: fs.Stats
  try {
    stat = fs.lstatSync(root)
  } catch (error) {
    throw new Error(label + ' must be one existing local directory', { cause: error })
  }
  if (!stat.isDirectory() || stat.isSymbolicLink()) {
    throw new Error(label + ' must be one existing non-symlink directory')
  }
  for (const name of ['.codex', '.agents']) {
    const entry = path.join(root, name)
    const message = label + ' must not contain ambient Codex configuration, plugin, or skill material'
    let metadata: fs.Stats
    try {
      metadata = fs.lstatSync(entry)
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') continue
      throw new Error(message, { cause: error })
    }
    if (!metadata.isDirectory() || metadata.isSymbolicLink()) {
      throw new Error(message)
    }
    // An empty reserved directory contains no ambient configuration. Keep it
    // intact; pinned Codex still owns protection of these metadata paths.
    let entries: string[]
    try {
      entries = fs.readdirSync(entry)
    } catch (error) {
      throw new Error(message, { cause: error })
    }
    if (entries.length !== 0) throw new Error(message)
  }
}

function codexCliInvocation(cliPath: string): CodexCliInvocation {
  if (process.platform === 'win32' && path.extname(cliPath).toLowerCase() === '.cmd') {
    const resolved = path.resolve(cliPath)
    const executable = path.join(
      path.dirname(resolved),
      'node_modules',
      '@openai',
      'codex',
      'node_modules',
      '@openai',
      'codex-win32-x64',
      'vendor',
      'x86_64-pc-windows-msvc',
      'bin',
      'codex.exe',
    )
    if (path.basename(resolved).toLowerCase() !== 'codex.cmd' || !fs.existsSync(executable)) {
      throw new Error('absolute codex.cmd could not be resolved to the native Codex executable')
    }
    return { executable, prefixArgs: [], shell: false }
  }
  return { executable: cliPath, prefixArgs: [], shell: process.platform === 'win32' }
}

function initializedCodexVersion(response: any): string | undefined {
  const userAgent = extractResult(response)?.userAgent
  // Codex 0.144.1 derives this leading originator from the client surface, not the server build.
  return (
    typeof userAgent === 'string'
      ? /^[^/\r\n]+\/(\d+\.\d+\.\d+)(?:\s|$)/.exec(userAgent)?.[1]
      : undefined
  )
}

function assertInitializedCodexVersion(response: any, expectedVersion: string): void {
  const version = initializedCodexVersion(response)
  if (version !== expectedVersion) {
    throw new Error(`Codex App Server must be the pinned ${expectedVersion} runtime`)
  }
}

const RH_ULTRA_EFFORT_POLICY = 'explicit_catalog_mapping_no_fallback_v1'
const RH_NATIVE_HELPER_POLICY = 'parent_owned_family_custody_v1'

class ReasoningPolicyNotSubmittedError extends Error {
  constructor() {
    super('RH inference requires the initialized native fail-closed policy, exact root/helper reasoning policy and native helper family custody; no fallback is allowed')
    this.name = 'ReasoningPolicyNotSubmittedError'
  }
}

class BoundaryTransportNotSubmittedError extends Error {}

function mayStartInference(method: string, params: unknown): boolean {
  const input = params as { status?: unknown; action?: unknown } | null
  return method === 'thread/start' || method === 'turn/start' || method === 'turn/steer'
    || (method === 'thread/goal/set' && (input?.status === 'active' || input?.status === 'blocked'))
    || (method === 'thread/managed/control' && input?.action === 'release')
}

function directValueDrift(value: unknown, expected: string): boolean {
  return value !== undefined && value !== expected
}

function effectiveModelDrift(
  settings: any,
  expectedModelProvider: string,
  expectedModel: string,
  reasoningEffort: string,
): boolean {
  return (
    directValueDrift(settings?.modelProvider, expectedModelProvider) ||
    directValueDrift(settings?.model, expectedModel) ||
    directValueDrift(settings?.reasoningEffort, reasoningEffort) ||
    directValueDrift(settings?.effort, reasoningEffort)
  )
}

function deferred<T>(): {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (error: Error) => void
} {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

function extractResult(message: any): any {
  return message?.result ?? message
}

function extractThreadResult(message: any): any {
  const result = extractResult(message)
  return result?.data ?? result
}

function extractThreadId(value: any): string | null {
  const candidate = value?.thread?.id ?? value?.threadId ?? value?.id
  return typeof candidate === 'string' && candidate.trim() ? candidate : null
}

function extractTurnId(value: any): string | null {
  const candidate = value?.turn?.id ?? value?.turnId
  return typeof candidate === 'string' && candidate.trim() ? candidate : null
}

function latestActiveTurnId(thread: any): string | null {
  const turns = Array.isArray(thread?.turns) ? thread.turns : []
  for (let index = turns.length - 1; index >= 0; index -= 1) {
    const turn = turns[index]
    if (turn?.status === 'inProgress' || turn?.status === 'active') {
      return typeof turn.id === 'string' ? turn.id : null
    }
  }
  return null
}

function coerceThreadGoal(value: unknown): ThreadGoal {
  const candidate = value as Partial<ThreadGoal> | null
  if (
    !candidate ||
    typeof candidate.threadId !== 'string' ||
    typeof candidate.objective !== 'string' ||
    !['active', 'paused', 'blocked', 'usageLimited', 'complete'].includes(
      String(candidate.status),
    ) ||
    !Number.isSafeInteger(candidate.tokensUsed) ||
    !Number.isFinite(candidate.timeUsedSeconds) ||
    !Number.isFinite(candidate.createdAt) ||
    !Number.isFinite(candidate.updatedAt)
  ) {
    throw new Error('thread Goal has the wrong shape')
  }
  return candidate as ThreadGoal
}

function managedGoalFromReply(reply: unknown): ThreadGoal | null {
  const response = extractThreadResult(reply)
  if (!response || !Object.hasOwn(response, 'goal') || response.goal === undefined) {
    throw new Error('managed recovery could not establish native Goal presence')
  }
  return response.goal === null ? null : coerceThreadGoal(response.goal)
}

/** A retained native Goal is evidence of the original execution only. Requiring
 * its inert state on every binding prevents installing a second scheduler. */
function matchesManagedGoal(goal: ThreadGoal | null, threadId: string, objective: string,
  mode: ManagedParticipantRequest['mode'], continuation: ManagedParticipantRequest['continuation']): boolean {
  if (!goal) return !continuation?.retainedGoal
  if (goal.threadId !== threadId || goal.objective !== objective) return false
  return mode === 'goal' || (continuation?.retainedGoal === true && (goal.status === 'paused' || goal.status === 'usageLimited'))
}

function validateContinuation(request: ManagedParticipantRequest): void {
  if (request.continuation === undefined) return
  const policy = requireClosedObject(request.continuation,
    request.continuation?.retainedGoal === true ? ['owner', 'retainedGoal'] : ['owner'], 'managed continuation')
  if (request.mode !== 'turn' || policy.owner !== 'apeiros') throw new Error('managed continuation requires an Apeiros turn root')
}

function validateContinuationClaim(managed: ManagedParticipantRecord, input: ManagedParticipantInput,
  options: ManagedParticipantInputOptions): ContinuationClaim | undefined {
  const interrupted = options.afterInterruptedTurn
  const completed = options.afterCompletedTurn
  if (interrupted === undefined && completed === undefined) return undefined
  const claim = interrupted ?? completed
  const flags = [interrupted?.quotaFailure, interrupted?.incompleteOutputFailure, interrupted?.samplingFailure]
  const prior = interrupted?.priorSamplingFailure
  if (!claim || (interrupted !== undefined && completed !== undefined) ||
      managed.identity.mode !== 'turn' || managed.internalHelperParentThreadId ||
      options.activeHelperTurn || options.requireHeld || options.prepared || options.onPrepared || input.inputKind ||
      typeof claim.admit !== 'function' || flags.some(flag => flag !== undefined && flag !== true) ||
      flags.filter(Boolean).length > 1 || ((completed || interrupted?.samplingFailure) && !managed.continuation) ||
      (claim.turnId === null && (!completed || !managed.continuation?.retainedGoal)) ||
      (interrupted?.priorSamplingCustodyId !== undefined) !== (prior !== undefined) ||
      (prior !== undefined && !interrupted?.samplingFailure)) {
    throw new Error('turn continuation requires its original bounded root and one exact predecessor')
  }
  if (claim.turnId !== null) requireExactIdentifier(claim.turnId, 'continuation predecessor')
  requireExactIdentifier(claim.custodyId, 'continuation custody')
  if (interrupted?.priorSamplingCustodyId !== undefined) requireExactIdentifier(interrupted.priorSamplingCustodyId, 'sampling custody')
  if (prior !== undefined) {
    requireClosedObject(prior, ['kind', 'httpStatus'], 'prior managed sampling failure')
    if (!validSamplingCause(prior.kind, prior.httpStatus)) throw new Error('invalid prior managed sampling failure')
  }
  return claim
}

function asThreadSummary(value: unknown): CodexRawThreadSummary | null {
  const candidate = value as { id?: unknown; name?: unknown } | null
  if (!candidate || typeof candidate.id !== 'string') {
    return null
  }
  return {
    ...(candidate as Record<string, unknown>),
    id: candidate.id,
    name: typeof candidate.name === 'string' ? candidate.name : null,
  } as CodexRawThreadSummary
}

function coerceThreadListPage(message: any): Readonly<{
  data: readonly any[]
  nextCursor: string | null
}> {
  const result = extractResult(message)
  if (!result || typeof result !== 'object' || Array.isArray(result) || !Array.isArray(result.data)) {
    throw new Error('thread/list returned an invalid pagination envelope')
  }
  const nextCursor = result.nextCursor
  if (nextCursor !== null && (typeof nextCursor !== 'string' || nextCursor.length === 0)) {
    throw new Error('thread/list returned an invalid nextCursor')
  }
  return { data: result.data, nextCursor }
}

function coerceThreadReadResult(message: any): CodexRawThreadReadResult {
  const result = extractThreadResult(message)
  const thread = asThreadSummary(result?.thread ?? result)
  if (!thread) {
    throw new Error('thread/read returned no thread')
  }
  return { thread }
}

function stableJson(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value) ?? 'null'
  }
  if (Array.isArray(value)) {
    return '[' + value.map((item) => stableJson(item)).join(',') + ']'
  }
  const record = value as Record<string, unknown>
  return (
    '{' +
    Object.keys(record)
      .sort()
      .map((key) => JSON.stringify(key) + ':' + stableJson(record[key]))
      .join(',') +
    '}'
  )
}

function coerceDynamicToolCall(value: any): DynamicToolCall {
  if (
    !value ||
    typeof value.threadId !== 'string' ||
    typeof value.turnId !== 'string' ||
    typeof value.callId !== 'string' ||
    typeof value.tool !== 'string' ||
    (value.namespace !== null && value.namespace !== undefined && typeof value.namespace !== 'string')
  ) {
    throw new Error('item/tool/call has the wrong shape')
  }
  return {
    threadId: value.threadId,
    turnId: value.turnId,
    callId: value.callId,
    tool: value.tool,
    namespace: value.namespace ?? null,
    arguments: value.arguments,
  }
}

function coerceDynamicToolResult(value: DynamicToolCallResult): DynamicToolCallResult {
  if (
    !value ||
    typeof value.success !== 'boolean' ||
    !Array.isArray(value.contentItems) ||
    (value.contentItems.length > 0 && value.contentItems[0]?.type !== 'inputText') ||
    value.contentItems.some(
      (item) => !item || (item.type === 'inputText' ? typeof item.text !== 'string'
        : item.type === 'inputImage' ? typeof item.imageUrl !== 'string' || item.imageUrl.length === 0 : true),
    ) ||
    (
      value.terminalHandoff !== undefined &&
      value.terminalHandoff !== 'owner_checkpoint'
    ) ||
    (value.terminalHandoff !== undefined && !value.success)
  ) {
    throw new Error('dynamic tool handler returned the wrong shape')
  }
  return {
    success: value.success,
    contentItems: value.contentItems,
    ...(value.nativeCalculationLaunch === undefined ? {} : { nativeCalculationLaunch: value.nativeCalculationLaunch }),
    ...(value.terminalHandoff === undefined
      ? {}
      : { terminalHandoff: value.terminalHandoff }),
  }
}

class JsonRpcResponseError extends Error {
  readonly jsonRpcCode: number | string | null
  readonly jsonRpcMethod: string

  constructor(method: string, error: any) {
    super(typeof error?.message === 'string' ? error.message : 'Codex App Server request failed')
    this.name = 'JsonRpcResponseError'
    this.jsonRpcCode =
      typeof error?.code === 'number' || typeof error?.code === 'string' ? error.code : null
    this.jsonRpcMethod = method
  }
}

class GoalDelegationDepthError extends Error {
  constructor(readonly diagnostic: GoalFailureDiagnostic = { code: 'delegation_depth' }) {
    super('Goal delegation rejected a descendant beyond maximum depth 2')
    this.name = 'GoalDelegationDepthError'
  }
}

class GoalDelegationParentError extends Error {
  constructor(readonly diagnostic: GoalFailureDiagnostic = { code: 'delegation_parent' }) {
    super('Goal delegation rejected an inconsistent communication sender')
    this.name = 'GoalDelegationParentError'
  }
}

function stderrLogFields(value: unknown): Record<string, unknown> {
  const stderr = String(value)
  const byteCount = Buffer.byteLength(stderr, 'utf8')
  return {
    stderr_present: byteCount > 0,
    stderr_character_count: Array.from(stderr).length,
    stderr_byte_count: byteCount,
    stderr_sha256:
      byteCount === 0
        ? null
        : createHash('sha256').update(stderr, 'utf8').digest('hex'),
  }
}

export function boundaryErrorLogFields(error: unknown): Record<string, unknown> {
  if (error instanceof ManagedParticipantRecoveryPreflightError) {
    return { error_class: error.name, recovery_stage: error.stage, recovery_code: error.code,
      native_submission_started: error.nativeSubmissionStarted }
  }
  if (error instanceof GoalDelegationDepthError) {
    return { error_class: 'GoalDelegationDepthError' }
  }
  if (error instanceof GoalDelegationParentError) {
    return { error_class: 'GoalDelegationParentError' }
  }
  if (error instanceof GoalEpochCancelledError) {
    return { error_class: 'GoalEpochCancelledError' }
  }
  if (error instanceof GoalEpochStartEffectUnknownError) {
    return { error_class: 'GoalEpochStartEffectUnknownError' }
  }
  if (error instanceof GoalEpochMissionConsistencyError) {
    return { error_class: 'GoalEpochMissionConsistencyError' }
  }
  if (error instanceof GoalEpochSharedAuthorityLossError) {
    return { error_class: 'GoalEpochSharedAuthorityLossError' }
  }
  if (error instanceof JsonRpcResponseError) {
    return {
      error_class: 'JsonRpcResponseError',
      json_rpc_code:
        typeof error.jsonRpcCode === 'number' && Number.isSafeInteger(error.jsonRpcCode)
          ? error.jsonRpcCode
          : null,
      json_rpc_code_present: error.jsonRpcCode !== null,
    }
  }
  if (error instanceof AggregateError) {
    return { error_class: 'AggregateError' }
  }
  return { error_class: error instanceof Error ? 'Error' : 'UnknownError' }
}

const SAFE_CODEX_ERROR_SUBTYPES = new Set<GoalEpochDiagnosticErrorSubtype>([
  'contextWindowExceeded',
  'sessionBudgetExceeded',
  'usageLimitExceeded',
  'serverOverloaded',
  'cyberPolicy',
  'misalignmentPolicyViolation',
  'httpConnectionFailed',
  'responseStreamConnectionFailed',
  'internalServerError',
  'unauthorized',
  'badRequest',
  'threadRollbackFailed',
  'sandboxError',
  'responseStreamDisconnected',
  'responseTooManyFailedAttempts',
  'other',
])

const NORMAL_ROOT_ACTIVITY_METHODS = new Set([
  'hook/started',
  'hook/completed',
  'turn/diff/updated',
  'turn/plan/updated',
  'rawResponseItem/completed',
  'rawResponse/completed',
  'item/agentMessage/delta',
  'item/plan/delta',
  'item/commandExecution/outputDelta',
  'item/commandExecution/terminalInteraction',
  'item/fileChange/outputDelta',
  'item/fileChange/patchUpdated',
  'item/mcpToolCall/progress',
  'item/reasoning/summaryTextDelta',
  'item/reasoning/summaryPartAdded',
  'item/reasoning/textDelta',
  'thread/tokenUsage/updated',
])

/** Pinned turn/steer uses invalid-request for NotSubmitted, including turn
 * mismatch and non-steerable compaction. For turn/start only the explicit
 * managed refusals prove that native did not submit. */
function managedInputNotSubmitted(error: unknown, method: 'turn/start' | 'turn/steer', conditional: boolean): boolean {
  return error instanceof ReasoningPolicyNotSubmittedError || error instanceof BoundaryTransportNotSubmittedError ||
    (error instanceof JsonRpcResponseError && error.jsonRpcMethod === method && error.jsonRpcCode === -32600 &&
      (method === 'turn/steer' || (conditional && ['managed continuation was not submitted', 'managed participant admission is held',
        'managed continuation requires exact root custody'].includes(error.message))))
}

function nativeTurnFailedForQuota(turn: { status?: unknown; error?: { codexErrorInfo?: unknown } | null } | null | undefined): boolean {
  return turn?.status === 'failed' && turn.error?.codexErrorInfo === 'usageLimitExceeded'
}

function nativeTurnFailedForIncompleteOutput(
  turn: { status?: unknown; error?: { codexErrorInfo?: unknown; message?: unknown } | null } | null | undefined,
  exactNativeFailure = false,
): boolean {
  if (turn?.status !== 'failed' || typeof turn.error?.message !== 'string') return false
  const { codexErrorInfo, message } = turn.error
  if (exactNativeFailure) return codexErrorInfo === 'other' && message === 'Incomplete response returned, reason: max_output_tokens'
  // Legacy bounded assignments can predate the typed native diagnostic.
  return (codexErrorInfo === 'other' || codexErrorInfo == null) && message.includes('max_output_tokens')
}

function validSamplingCause(kind: unknown, status: unknown): boolean {
  return (kind === 'gateway' && (status === 502 || status === 503 || status === 504)) ||
    (kind === 'overload' && status === null) || (kind === 'rateLimited' && status === 429)
}

function validateManagedSamplingFailure(value: unknown): void {
  const failure = requireClosedObject(value, ['turnId', 'kind', 'httpStatus', 'retryAfterMs'], 'managed sampling failure')
  requireExactIdentifier(failure.turnId, 'managed sampling turn')
  const advice = failure.retryAfterMs
  const validAdvice = typeof advice === 'number' && Number.isSafeInteger(advice) && advice >= 0
  if (validSamplingCause(failure.kind, failure.httpStatus) && (validAdvice || (failure.kind === 'gateway' && advice === null))) return
  throw new Error('native managed control returned an invalid sampling failure')
}

/** The public error can contradict a trusted sampling receipt. It can never
 * supply that receipt, distinguish compaction or authorize a retry by itself. */
function matchesSamplingError(turn: { status: string; error?: { codexErrorInfo?: unknown; message?: unknown } | null },
  receipt: Pick<ManagedSamplingFailure, 'kind' | 'httpStatus'>): boolean {
  if (turn.status !== 'failed' || nativeTurnFailedForIncompleteOutput(turn)) return false
  const info = turn.error?.codexErrorInfo
  if (info === 'serverOverloaded') return receipt.kind === 'overload'
  if (info === 'other') return receipt.kind === 'gateway'
  if (!info || typeof info !== 'object' || Array.isArray(info) || Object.keys(info).length !== 1) return false
  const [kind, detail] = Object.entries(info)[0]!
  const status = detail?.httpStatusCode
  if (receipt.httpStatus !== status) return false
  if (status === 429) return kind === 'responseTooManyFailedAttempts'
  return [502, 503, 504].includes(status) &&
    ['httpConnectionFailed', 'responseStreamConnectionFailed', 'responseTooManyFailedAttempts'].includes(kind)
}

function safeCodexErrorInfo(value: unknown): Readonly<{
  subtype: GoalEpochDiagnosticErrorSubtype
  code: number | null
}> {
  if (
    typeof value === 'string' &&
    SAFE_CODEX_ERROR_SUBTYPES.has(value as GoalEpochDiagnosticErrorSubtype)
  ) {
    return { subtype: value as GoalEpochDiagnosticErrorSubtype, code: null }
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return { subtype: 'unclassified', code: null }
  }
  const entries = Object.entries(value)
  if (entries.length !== 1) {
    return { subtype: 'unclassified', code: null }
  }
  const [key, detail] = entries[0]!
  if (key === 'activeTurnNotSteerable') {
    const turnKind = (detail as { turnKind?: unknown } | null)?.turnKind
    return {
      subtype:
        turnKind === 'review'
          ? 'activeTurnNotSteerableReview'
          : turnKind === 'compact'
            ? 'activeTurnNotSteerableCompact'
            : 'unclassified',
      code: null,
    }
  }
  if (!SAFE_CODEX_ERROR_SUBTYPES.has(key as GoalEpochDiagnosticErrorSubtype)) {
    return { subtype: 'unclassified', code: null }
  }
  const statusCode = (detail as { httpStatusCode?: unknown } | null)?.httpStatusCode
  return {
    subtype: key as GoalEpochDiagnosticErrorSubtype,
    code:
      typeof statusCode === 'number' &&
      Number.isSafeInteger(statusCode) &&
      statusCode >= 100 &&
      statusCode <= 599
        ? statusCode
        : null,
  }
}

function rootNotificationIdentity(message: any): Readonly<{
  threadId: string | null
  turnId: string | null
}> {
  return {
    threadId:
      typeof message?.params?.threadId === 'string' && message.params.threadId.length > 0
        ? message.params.threadId
        : null,
    turnId: extractTurnId(message?.params),
  }
}

export class CodexAppServerBoundary
  extends EventEmitter
  implements CodexBoundary, CodexGoalEpochBoundary, CodexManagedParticipantBoundary
{
  private readonly logger = createLogger('codex_boundary')
  private readonly pending = new Map<string, PendingRequest>()
  private readonly resumedThreadIds = new Set<string>()
  private readonly activeGoals = new Map<string, GoalRuntime>()
  private readonly managedParticipants = new Map<string, ManagedParticipantRecord>()
  // An unanswered thread submission can own native work without a local map
  // entry. This lifetime marker is never cleared by stop/reconnect/failed reads.
  private participantThreadSubmitted = false
  private readonly suspendedStates = new Map<string, GoalEpochState>()
  private readonly suspendedObjectives = new Map<string, string>()
  private readonly suspensionErrors = new Map<string, unknown>()
  private readonly terminalStates = new Map<string, GoalEpochState>()
  private readonly dynamicToolCalls = new Map<string, CachedDynamicToolCall>()
  private child: ReturnType<typeof spawn> | null = null
  // Retain the origin of a projected failure if its page arrived before cold custody restoration.
  private readonly projectedStartupFailures = new WeakSet<ManagedParticipantCommand>()
  // A page can be read before cold recovery binds the prior custody. Retain the
  // last actual owner observation, if any, independently of the projected row.
  private readonly beforeHistoryPage = new WeakMap<ManagedParticipantCommand, ManagedParticipantCommand | null>()
  private childClosed = true
  private nativeUltraPolicy: unknown = null
  private nativeReasoningPolicy: unknown = null
  private nativeHelperPolicy: unknown = null
  private processReasoningPolicy: Readonly<{ rootEffort: string; helperEffort: string }> | null = null
  private lineReader: readline.Interface | null = null
  private nextId = 1
  private ready = false
  private readyReason: string | null = 'starting'
  private startPromise: Promise<void> | null = null
  private stopped = false
  private intentionalTerminationReason: string | null = null
  private fatalBoundaryError: string | null = null
  private fatalContainment: { reason: GoalEpochStopReason; error: unknown } | null = null
  // Background containment can settle before its owner starts waiting. Keep the
  // completion barrier fulfilled and deliver retained failures through the API.
  private fatalFencePromise: Promise<void> = Promise.resolve()
  private fatalFenceError: Error | null = null
  private restartTimer: NodeJS.Timeout | null = null
  private messageQueue: Promise<void> = Promise.resolve()
  private ownerEffectQueue: Promise<void> = Promise.resolve()
  private readonly preparingHelperEffects = new WeakMap<DescendantRuntime, Promise<void>>()
  private readonly pendingRuntimeMessages = new Set<Promise<void>>()
  private readonly observationSourceId = randomUUID()
  private observationReceiptSequence = 0
  private observationNativeProcessSequence = 0
  private observationStderrSeen = false

  constructor(
    private readonly cliPath: string,
    private readonly workspaceRoot: string,
    private readonly options: CodexAppServerBoundaryOptions = {},
  ) {
    super()
  }

  /** Host-internal ancestry anchor for a read-only family resource sample.
   * Never an identifier for an individual command or a participant-facing field. */
  researchFamilyPid(): number | null {
    const child = this.child
    return this.ready && !this.stopped && !this.childClosed && child?.exitCode === null && child.signalCode === null
      ? child.pid ?? null : null
  }

  async start(signal?: AbortSignal): Promise<void> {
    throwIfCancelled(signal, 'boundary startup')
    if (this.ready) {
      return
    }
    if (this.startPromise) {
      return this.startPromise
    }
    if (this.fatalBoundaryError) {
      throw new Error(this.fatalBoundaryError)
    }
    this.startPromise = this.doStart(signal).finally(() => {
      this.startPromise = null
    })
    return this.startPromise
  }

  private async doStart(signal?: AbortSignal): Promise<void> {
    this.nativeUltraPolicy = null
    this.nativeReasoningPolicy = null
    this.nativeHelperPolicy = null
    this.observationNativeProcessSequence += 1
    if (this.observationNativeProcessSequence > 1) {
      for (const record of this.managedParticipants.values()) record.commandCoverage = 'recovered_partial'
    }
    this.observationStderrSeen = false
    this.observeBoundaryLifecycle('native_startup', 'starting')
    this.stopped = false
    this.intentionalTerminationReason = null
    this.ready = false
    this.readyReason = 'starting'
    const normalizedGoalPolicy = this.options.goalPolicy
      ? normalizeGoalProcessConfig(this.options.goalPolicy, this.workspaceRoot)
      : null
    this.processReasoningPolicy = normalizedGoalPolicy === null ? null : {
      rootEffort: normalizedGoalPolicy.reasoningEffort,
      helperEffort: normalizedGoalPolicy.organicHelperReasoningEffort,
    }
    if (this.options.appServerCwd !== undefined && (!path.isAbsolute(this.options.appServerCwd) || this.options.goalPolicy)) {
      throw new Error('appServerCwd must be absolute and cannot override the Goal policy owner')
    }
    const appServerCwd = normalizedGoalPolicy?.appServerCwd ?? this.options.appServerCwd ?? this.workspaceRoot
    if (normalizedGoalPolicy) {
      assertConfigIsolatedDirectory(appServerCwd, 'goalPolicy.appServerCwd')
      assertConfigIsolatedDirectory(this.workspaceRoot, 'Goal workspace root')
    }
    const invocation = codexCliInvocation(this.cliPath)
    const args = goalConfigArgs(this.options.goalPolicy, this.workspaceRoot)
    const childEnvironment = { ...process.env }
    const family = this.options.managedFamilyRuntime
    if (family) {
      if (!normalizedGoalPolicy || family.instructions !== 'host' ||
          !Number.isSafeInteger(family.eventThreads) || family.eventThreads < 1) {
        throw new Error('managed family runtime requires an isolated process policy and positive event thread count')
      }
      // Canonical role, assignment, project and inherited instructions arrive
      // through the managed request and runtime policy. Scratch files are data.
      args.push('-c', 'project_doc_max_bytes=0')
      childEnvironment.TOKIO_WORKER_THREADS = String(family.eventThreads)
    }
    // Discovery sockets belong to trusted Core. Participants use the
    // authorized research tools, never the Host's reader bindings.
    delete childEnvironment.RH_RESEARCH_DISCOVERY_SOCKET
    delete childEnvironment.RESEARCH_SHARED_LIBRARY_SOCKET
    delete childEnvironment.RESEARCH_ARCHIVE_SOCKET
    delete childEnvironment.RESEARCH_ARCHIVE_TARGET_PROJECT_ID
    // This policy belongs to this launch, not an unrelated parent process.
    delete childEnvironment.CODEX_RH_ROOT_REASONING_EFFORT
    delete childEnvironment.CODEX_RH_HELPER_REASONING_EFFORT
    delete childEnvironment.CODEX_RH_MANAGED_PROXY_CA_DIR
    delete childEnvironment.CODEX_RH_INFERENCE_SOCKET
    if (normalizedGoalPolicy && this.options.managedInferenceSocket) {
      childEnvironment.CODEX_RH_INFERENCE_SOCKET = this.options.managedInferenceSocket
    }
    delete childEnvironment.VM_RH_MANAGED_DYNAMIC_TOOL_EXCLUSIONS
    const exclusions = this.options.managedDynamicToolExclusions
    if (exclusions?.tools.length) {
      childEnvironment.VM_RH_MANAGED_DYNAMIC_TOOL_EXCLUSIONS = JSON.stringify(exclusions)
    }
    if (normalizedGoalPolicy?.runtimeProxyCertificates && normalizedGoalPolicy.networkAccess) {
      childEnvironment.CODEX_RH_MANAGED_PROXY_CA_DIR = path.join(normalizedGoalPolicy.appServerCwd, 'proxy-certificates')
    }
    if (this.processReasoningPolicy) {
      childEnvironment.CODEX_RH_ROOT_REASONING_EFFORT = this.processReasoningPolicy.rootEffort
      childEnvironment.CODEX_RH_HELPER_REASONING_EFFORT = this.processReasoningPolicy.helperEffort
    }
    const child = spawn(invocation.executable, [...invocation.prefixArgs, 'app-server', ...args], {
      cwd: appServerCwd,
      env: {
        ...childEnvironment,
        ...(this.options.goalPolicy ? { [REMOTE_CONTROL_DISABLED_ENV_VAR]: '1' } : {}),
      },
      shell: invocation.shell,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    this.child = child
    this.childClosed = false
    child.stderr.setEncoding('utf8')
    child.stderr.on('data', (chunk) => {
      this.observeNativeStderr(String(chunk), false)
      this.logger.warn('bridge.boundary.stderr', stderrLogFields(chunk))
    })
    child.once('exit', (code) => {
      this.markProcessExited(code)
    })
    child.once('close', (code, signal) => {
      void this.onProcessClose(code, signal)
    })
    this.lineReader = readline.createInterface({ input: child.stdout, crlfDelay: Infinity })
    this.lineReader.on('line', (line) => {
      const trimmed = line.trim()
      if (!trimmed) {
        return
      }
      try {
        this.dispatchDecodedMessage(JSON.parse(trimmed))
      } catch {
        this.logger.error('bridge.boundary.invalid_json_line', {})
      }
    })
    try {
      const initialized = await this.request(
        'initialize',
        {
          clientInfo: {
            name: 'workstation-control-bridge',
            title: 'Workstation Control Bridge',
            version: '0.0.0',
          },
          capabilities: { experimentalApi: true },
        },
        signal,
        'boundary startup',
      )
      const observedVersion = initializedCodexVersion(initialized)
      const nativeCapabilities = extractResult(initialized)
      this.nativeUltraPolicy = nativeCapabilities?.rhUltraEffortPolicy
      this.nativeReasoningPolicy = nativeCapabilities?.rhReasoningPolicy
      this.nativeHelperPolicy = nativeCapabilities?.rhNativeHelperPolicy
      if (observedVersion) this.emitExecutionObservation({
        identity: { root_thread_id: null, thread_id: null, parent_thread_id: null, turn_id: null, item_id: null, operation_id: null },
        received_at: new Date().toISOString(), source_time: null, source_method: 'initialize', phase: 'processed', caused_by: null,
        kind: 'lifecycle', summary: 'Native source identity observed', details: { stage: 'native_handshake' }, contents: [],
        source_facts: { codex_version: observedVersion },
      })
      if (normalizedGoalPolicy) {
        try {
          assertInitializedCodexVersion(initialized, normalizedGoalPolicy.expectedCliVersion)
        } catch (error) {
          await this.terminateDedicatedAppServer('pinned Codex App Server identity mismatch')
          throw error
        }
      }
      await this.sanityCheck(signal)
      throwIfCancelled(signal, 'boundary startup')
      this.ready = true
      this.readyReason = null
      this.observeBoundaryLifecycle('native_startup', 'ready')
    } catch (error) {
      this.observeBoundaryLifecycle('native_startup_failed', 'failed', null, null, error)
      if (signal?.aborted) {
        this.intentionalTerminationReason = 'boundary startup explicitly cancelled'
        this.ready = false
        this.readyReason = this.intentionalTerminationReason
        await this.stopNativeAppServerProcess()
        this.cancelPendingRequests(this.readyReason)
        throw cancellationError(signal, 'boundary startup')
      }
      throw error
    }
  }

  private markProcessExited(code: number | null): void {
    this.ready = false
    this.readyReason =
      this.intentionalTerminationReason ?? 'boundary exited with code ' + (code ?? 'unknown')
  }

  private cancelPendingRequests(reason: string): void {
    for (const pending of this.pending.values()) {
      pending.cleanup()
      const error = new Error(reason)
      this.observeRequestOutcome(pending, 'rejected', error)
      pending.reject(error)
    }
    this.pending.clear()
  }

  private async onProcessClose(code: number | null, signal: NodeJS.Signals | null = null): Promise<void> {
    this.observeNativeStderr('', true)
    const intentional = this.stopped || this.intentionalTerminationReason !== null
    const identity = { root_thread_id: null, thread_id: null, parent_thread_id: null, turn_id: null, item_id: null, operation_id: null }
    const exitReceipt = this.emitExecutionObservation({
      identity, received_at: new Date().toISOString(), source_time: null, source_method: 'core/native_process/close',
      phase: 'received', caused_by: null, kind: 'lifecycle', summary: 'Native process exit observed',
      details: { stage: 'native_process_exit', state: intentional ? 'terminated' : code === 0 ? 'exited' : 'failed',
        reason: JSON.stringify({ exit_code: code, signal, intentional }) }, contents: [],
    })
    if (!intentional && code !== 0) this.emitExecutionObservation({
      identity, received_at: new Date().toISOString(), source_time: null, source_method: 'core/native_process/close',
      phase: 'rejected', caused_by: exitReceipt, kind: 'error', summary: 'Native process exited unexpectedly',
      details: { code: 'native_process_exit', actual: code ?? signal ?? 'unknown', expected: 0, containment: true }, contents: [],
    })
    this.childClosed = true
    this.markProcessExited(code)
    this.cancelPendingRequests(this.readyReason ?? 'Codex App Server process closed')
    if (this.stopped || this.intentionalTerminationReason !== null) {
      return
    }
    if (this.options.restartOnUnexpectedExit === false || this.activeGoals.size > 0) {
      this.fatalBoundaryError = this.readyReason
      this.observeBoundaryLifecycle('process_exit_containment', 'started', null, exitReceipt)
      this.fatalFencePromise = this.containAfterProcessExit().then(() => {
        this.observeBoundaryLifecycle('process_exit_containment', 'completed', null, exitReceipt)
      }).catch((error) => {
        this.observeBoundaryLifecycle('containment_failed', 'failed', null, exitReceipt, error)
        this.fatalFenceError = error instanceof Error ? error : new Error(String(error))
      })
      return
    }
    this.restartTimer = setTimeout(() => {
      this.restartTimer = null
      void this.start()
    }, 1000)
  }

  private async containAfterProcessExit(): Promise<void> {
    const errors: unknown[] = []
    for (const runtime of [...this.activeGoals.values()]) {
      await this.closeAdmission(runtime, 'boundary_process_exit')
      this.cancelRuntimeOperations(runtime, 'Codex App Server process closed')
      const materials = [...runtime.pendingMaterials.values()]
      await this.drainRuntimeMessages()
      try {
        await Promise.all(materials)
      } catch (error) {
        errors.push(error)
      }
      try {
        await this.invokeScopedStopCallback(
          this.stopContext(runtime.threadId, runtime.activeTurnId, 'boundary_failure'),
        )
      } catch (error) {
        errors.push(error)
      }
      this.saveTerminalState(runtime)
      await this.removeRuntime(runtime.threadId)
    }
    if (errors.length > 0) {
      throw new AggregateError(errors, 'Codex process exit containment completed with errors')
    }
  }

  protected dispatchDecodedMessage(message: any): void {
    const responseId = message?.id
    if (responseId !== undefined && typeof message?.method !== 'string') {
      const requestId = String(responseId)
      const pending = this.pending.get(requestId)
      if (!pending) {
        return
      }
      this.pending.delete(requestId)
      pending.cleanup()
      if (message.error) {
        this.observeRequestOutcome(pending, 'rejected', message.error)
        pending.reject(new JsonRpcResponseError(pending.method, message.error))
      } else {
        this.observeRequestOutcome(pending, 'processed')
        pending.resolve(message)
      }
      return
    }
    void this.enqueueRuntimeMessage(message)
  }

  protected enqueueRuntimeMessage(message: any): Promise<void> {
    // A cancelled child cannot wait behind its own pending read for the normal
    // serialized lifecycle handler. Only native terminal identity ends this
    // operation lifetime here; state/custody handling stays in the queue.
    const terminalThreadId = message?.params?.threadId
    const terminalChild = typeof terminalThreadId === 'string'
      ? this.findBinding(terminalThreadId)?.descendant : null
    if (terminalChild) {
      const status = typeof message?.params?.status === 'string'
        ? message.params.status : message?.params?.status?.type
      const endedTurn = message?.method === 'turn/completed' &&
        extractTurnId(message.params) === terminalChild.activeTurnId
      const endedThread = message?.method === 'thread/archived' ||
        (message?.method === 'thread/status/changed' && ['archived', 'failed', 'interrupted'].includes(status))
      if (endedTurn || endedThread) {
        terminalChild.dynamicOperationController.abort(new Error('native descendant terminated'))
      }
    }
    const observation = this.receiveRuntimeObservation(message)
    const work: RuntimeMessageWork = { completions: [] }
    const admitted = this.messageQueue.then(async () => {
      this.projectRuntimeObservation(observation)
      if (message?.id !== undefined && typeof message?.method === 'string') {
        await this.handleServerRequest(message, observation, work)
      } else {
        await this.handleNotification(message, observation, work)
      }
    })
    // A failed admission must not strand later lifecycle messages. The full
    // completion below remains the single error/containment reporting owner.
    this.messageQueue = admitted.catch(() => undefined)
    const next = admitted.then(async () => {
      const completed = await Promise.allSettled(work.completions)
      const failed = completed.find((result) => result.status === 'rejected')
      if (failed?.status === 'rejected') throw failed.reason
      if (message?.id === undefined) this.emit('notification', message)
      if (observation && !observation.rejected) {
        this.emitRuntimeObservationOutcome(observation, 'processed')
      }
    }).catch((error) => {
      this.rejectRuntimeObservation(observation, error)
      throw error
    })
    this.pendingRuntimeMessages.add(next)
    void next.then(() => this.pendingRuntimeMessages.delete(next), (error) => {
      this.pendingRuntimeMessages.delete(next)
      this.logger.error('bridge.boundary.message_failed', boundaryErrorLogFields(error))
      if (error instanceof GoalEpochSharedAuthorityLossError) {
        this.triggerFatalContainment('shared_authority_loss', error, observation)
      } else if (
        error instanceof GoalDelegationDepthError ||
        error instanceof GoalDelegationParentError ||
        error instanceof GoalEpochMissionConsistencyError
      ) {
        this.triggerFatalContainment('mission_consistency_failure', error, observation)
      }
    })
    return next
  }

  private enqueueOwnerEffect<T>(operation: () => Promise<T>): Promise<T> {
    const pending = this.ownerEffectQueue.then(operation)
    this.ownerEffectQueue = pending.then(() => undefined, () => undefined)
    return pending
  }

  private async drainRuntimeMessages(): Promise<void> {
    for (;;) {
      const admitted = this.messageQueue
      await admitted
      // Each completion already reports its failure through the queue's normal
      // error owner. Containment must still settle every response and clean up.
      await Promise.allSettled([...this.pendingRuntimeMessages])
      if (admitted === this.messageQueue && this.pendingRuntimeMessages.size === 0) return
    }
  }

  private emitExecutionObservation(event: CodexExecutionObservation): RhObservationPosition | null {
    try {
      const admitted = this.options.onExecutionObservation?.(event)
      // A mistakenly async consumer must not leak rejection into the native queue.
      if (admitted && typeof (admitted as unknown as Promise<unknown>).then === 'function') {
        void Promise.resolve(admitted).catch(() => undefined)
        return null
      }
      return admitted && typeof admitted.incarnation === 'string' &&
        Number.isSafeInteger(admitted.sequence) && admitted.sequence >= 1 ? admitted : null
    } catch {
      return null
    }
  }

  private receiveRuntimeObservation(message: unknown): RuntimeObservationContext | null {
    if (!this.options.onExecutionObservation) return null
    const observation: RuntimeObservationContext = {
      rawAgentMessage: (message as any)?.method === 'rawResponseItem/completed'
        ? decodeNativeAgentMessage((message as any)?.params?.item) : null,
      scope: {
        rootThreadId: null,
        parentThreadId: null,
        depth: null,
        receiptId: `${this.observationSourceId}:${++this.observationReceiptSequence}`,
        receivedAt: new Date().toISOString(),
      },
      message,
      receipt: null,
      projected: false,
      rejected: false,
      identity: null,
    }
    this.projectRuntimeObservation(observation)
    return observation
  }

  private projectRuntimeObservation(observation: RuntimeObservationContext | null): void {
    if (!observation || observation.projected) return
    try {
      const threadId = nativeObservationThreadId(observation.message)
      const message = observation.message as any
      const parentId = message?.params?.thread?.parentThreadId ??
        message?.params?.thread?.source?.subAgent?.thread_spawn?.parent_thread_id
      const binding = threadId ? this.findBinding(threadId) : null
      const parent = !binding && typeof parentId === 'string' ? this.findBinding(parentId) : null
      const source = binding ?? parent
      if (!source) return
      observation.scope.rootThreadId = source.rootThreadId
      observation.scope.parentThreadId = binding?.descendant?.parentThreadId ??
        (parent ? parentId : null)
      observation.scope.depth = binding ? binding.descendant?.depth ?? 0 :
        (parent?.descendant?.depth ?? 0) + 1
      const item = message?.params?.item
      if (item?.type === 'collabAgentToolCall') {
        const sender = typeof item.senderThreadId === 'string' ? this.findBinding(item.senderThreadId) : null
        const senderId = sender?.rootThreadId === source.rootThreadId && item.senderThreadId === threadId
          ? item.senderThreadId as string : null
        const parents = Array.isArray(item.receiverThreadIds) ? item.receiverThreadIds.map((id: unknown) => {
          const target = typeof id === 'string' ? this.findBinding(id) : null
          return target?.rootThreadId === source.rootThreadId ? target.descendant?.parentThreadId : null
        }) : []
        observation.scope.collaborationPromptField = classifyCollaborationPrompt(item.tool, senderId, parents)
      }
      if (observation.rawAgentMessage && threadId) {
        observation.scope.nativeAgentMessage = this.resolveNativeAgentMessage(source.runtime, observation.rawAgentMessage, threadId) ?? undefined
      }
      observation.projected = true
      const identity = {
        root_thread_id: source.rootThreadId,
        thread_id: threadId,
        parent_thread_id: observation.scope.parentThreadId,
        turn_id: extractTurnId(message?.params),
        item_id: typeof message?.params?.item?.id === 'string' ? message.params.item.id :
          typeof message?.params?.itemId === 'string' ? message.params.itemId : null,
        operation_id: typeof message?.params?.callId === 'string' ? message.params.callId : null,
      }
      observation.identity = identity
      observation.receipt = this.emitExecutionObservation({
        kind: 'lifecycle',
        phase: 'received',
        source_method: typeof message?.method === 'string' ? message.method : 'unknown',
        received_at: observation.scope.receivedAt,
        source_time: null,
        identity,
        summary: 'Native activity received',
        details: { stage: 'native_receipt' },
        contents: [],
        caused_by: null,
      })
      for (const projected of projectNativeObservation(observation.message, observation.scope)) {
        const position = this.emitExecutionObservation({ ...projected, phase: 'received', caused_by: observation.receipt })
        if (position && this.options.onManagedToolParkedBeforeDispatch && message.method === 'item/tool/call' && projected.kind === 'tool') {
          const args = projected.contents.find(content => content.field === 'arguments' && content.complete)
          if (args) observation.argumentsPosition = {
            incarnation: position.incarnation, sequence: position.sequence, contentKey: args.content_key,
          }
        }
      }
    } catch {
      // Projection is independent of native parsing, authorization and custody.
    }
  }

  private emitRuntimeObservationOutcome(
    observation: RuntimeObservationContext,
    phase: 'processed' | 'rejected',
    error?: unknown,
    diagnostic?: GoalFailureDiagnostic,
  ): void {
    if (!observation.projected) return
    try {
      const message = observation.message as any
      const identity = observation.identity ?? {
        root_thread_id: observation.scope.rootThreadId,
        thread_id: nativeObservationThreadId(observation.message),
        parent_thread_id: observation.scope.parentThreadId,
        turn_id: extractTurnId(message?.params),
        item_id: null,
        operation_id: null,
      }
      const common = {
        phase,
        received_at: new Date().toISOString(),
        source_time: null,
        source_method: typeof message?.method === 'string' ? message.method : 'unknown',
        identity,
        caused_by: observation.receipt,
      }
      if (phase === 'processed') {
        this.emitExecutionObservation({
          ...common, kind: 'lifecycle', summary: 'Native activity processed',
          details: { stage: 'native_processing' }, contents: [],
        })
      } else {
        const details = diagnostic ?? (
          error instanceof GoalDelegationDepthError || error instanceof GoalDelegationParentError ||
          error instanceof GoalEpochMissionConsistencyError ? error.diagnostic : undefined
        ) ?? { code: 'native_processing_failed' }
        this.emitExecutionObservation({
          ...common, kind: 'error', summary: 'Native activity rejected', details,
          contents: error instanceof Error ? [{
            content_key: `${observation.scope.receiptId}:error`, field: 'error',
            text: error.message, update_mode: 'snapshot', complete: true,
          }] : [],
        })
      }
    } catch {
      // A malformed diagnostic may not replace the original research outcome.
    }
  }

  private rejectRuntimeObservation(
    observation: RuntimeObservationContext | null,
    error: unknown,
    diagnostic?: GoalFailureDiagnostic,
  ): void {
    if (!observation || observation.rejected) return
    observation.rejected = true
    this.emitRuntimeObservationOutcome(observation, 'rejected', error, diagnostic)
  }

  private observeWorkerState(binding: ThreadBinding, action: 'registered' | 'status', statusOverride?: string): void {
    if (!this.options.onExecutionObservation) return
    const descendant = binding.descendant
    this.emitExecutionObservation({
      phase: 'processed', kind: 'work', source_method: 'core/worker/ownership',
      received_at: new Date().toISOString(), source_time: null,
      identity: {
        root_thread_id: binding.rootThreadId,
        thread_id: descendant?.threadId ?? binding.rootThreadId,
        parent_thread_id: descendant?.parentThreadId ?? null,
        turn_id: descendant ? descendant.activeTurnId : binding.runtime.activeTurnId,
        item_id: null, operation_id: null,
      },
      summary: action === 'registered' ? 'Native worker registered' : 'Native worker status observed',
      details: {
        action, child_thread_id: descendant?.threadId ?? binding.rootThreadId,
        sender_thread_id: descendant?.parentThreadId ?? null,
        depth: descendant?.depth ?? 0,
        status: statusOverride ?? descendant?.status ?? (binding.runtime.activeTurnId === null ? 'pending' : 'active'),
      },
      contents: [], caused_by: null,
    })
  }

  private observeNativeStderr(text: string, complete: boolean): void {
    if (!this.options.onExecutionObservation) return
    if (!this.observationStderrSeen && text.length === 0) return
    this.observationStderrSeen = true
    this.emitExecutionObservation({
      identity: { root_thread_id: null, thread_id: null, parent_thread_id: null, turn_id: null, item_id: null, operation_id: null },
      received_at: new Date().toISOString(), source_time: null, source_method: 'core/native_process/stderr',
      phase: 'received', caused_by: null, kind: 'error', summary: 'Native process diagnostic output',
      details: { code: 'native_stderr' }, contents: [{ content_key: `${this.observationSourceId}:${this.observationNativeProcessSequence}:stderr`,
        field: 'error', text, update_mode: 'append', complete }],
    })
  }

  private observeRequestOutcome(pending: PendingRequest, phase: 'processed' | 'rejected', error?: unknown): void {
    if (!pending.observation) return
    const common = { identity: pending.observation.identity, caused_by: pending.observation.receipt,
      received_at: new Date().toISOString(), source_time: null, source_method: pending.method, phase }
    if (phase === 'processed') {
      this.emitExecutionObservation({ ...common, kind: 'lifecycle', summary: 'Native request completed',
        details: { stage: 'request_response' }, contents: [] })
    } else {
      const native = error as { code?: unknown; message?: unknown } | null
      this.emitExecutionObservation({ ...common, kind: 'error', summary: 'Native request failed',
        details: { code: 'native_request_failed', ...(typeof native?.code === 'number' ? { actual: native.code } : {}) },
        contents: typeof native?.message === 'string' ? [{ content_key: `${this.observationSourceId}:${common.identity.operation_id}:error`,
          field: 'error', text: native.message, update_mode: 'snapshot', complete: true }] : [] })
    }
  }

  private observeBoundaryLifecycle(
    stage: string,
    state: string,
    rootThreadId: string | null = null,
    causedBy: RhObservationPosition | null = null,
    error?: unknown,
  ): void {
    if (!this.options.onExecutionObservation) return
    const identity = { root_thread_id: rootThreadId, thread_id: rootThreadId,
      parent_thread_id: null, turn_id: null, item_id: null, operation_id: null }
    const common = { identity, received_at: new Date().toISOString(), source_time: null,
      phase: 'processed' as const, source_method: 'core/boundary/lifecycle', caused_by: causedBy }
    if (error === undefined) {
      this.emitExecutionObservation({ ...common, kind: 'lifecycle',
        summary: 'Native boundary lifecycle observed', details: { stage, state }, contents: [] })
    } else {
      this.emitExecutionObservation({ ...common, kind: 'error', phase: 'rejected',
        summary: 'Native boundary operation failed',
        details: { code: stage, containment: stage.startsWith('containment') },
        contents: error instanceof Error ? [{ content_key: `${this.observationSourceId}:${stage}:${++this.observationReceiptSequence}`,
          field: 'error', text: error.message, update_mode: 'snapshot', complete: true }] : [],
      })
    }
  }

  protected async ensureReady(signal?: AbortSignal): Promise<void> {
    throwIfCancelled(signal, 'boundary readiness')
    if (this.fatalBoundaryError) {
      throw new Error(this.fatalBoundaryError)
    }
    if (!this.ready) {
      await this.start(signal)
    }
    throwIfCancelled(signal, 'boundary readiness')
  }

  private assertInferenceAllowed(method: string, params: unknown): void {
    const observed = this.nativeReasoningPolicy as { rootEffort?: unknown; helperEffort?: unknown } | null
    if (this.processReasoningPolicy && mayStartInference(method, params)
        && (this.nativeUltraPolicy !== RH_ULTRA_EFFORT_POLICY
          || observed?.rootEffort !== this.processReasoningPolicy.rootEffort
          || observed?.helperEffort !== this.processReasoningPolicy.helperEffort
          || this.nativeHelperPolicy !== RH_NATIVE_HELPER_POLICY)) {
      throw new ReasoningPolicyNotSubmittedError()
    }
  }

  protected request(
    method: string,
    params: unknown,
    signal?: AbortSignal,
    cancellationPhase = 'App Server request',
  ): Promise<any> {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) {
        reject(cancellationError(signal, cancellationPhase))
        return
      }
      // Check the initialized process, not merely the binary's disk receipt.
      // Historical reads, holding, cancellation and collection remain available;
      // they must not require permission to start new cognition.
      try {
        this.assertInferenceAllowed(method, params)
      } catch (error) {
        reject(error)
        return
      }
      const stdin = this.child?.stdin
      if (!stdin || this.childClosed || this.stopped || this.intentionalTerminationReason !== null) {
        reject(new BoundaryTransportNotSubmittedError('boundary stdin is unavailable'))
        return
      }
      const id = 'req-' + this.nextId++
      let abortListener: (() => void) | null = null
      const cleanup = (): void => {
        if (abortListener) {
          signal?.removeEventListener('abort', abortListener)
          abortListener = null
        }
      }
      const pending: PendingRequest = { method, resolve, reject, cleanup }
      if (this.options.onExecutionObservation) {
        const sourceParams = params as { threadId?: unknown; turnId?: unknown } | null
        const threadId = typeof sourceParams?.threadId === 'string' ? sourceParams.threadId : null
        const binding = threadId ? this.findBinding(threadId) : null
        const identity = { root_thread_id: binding?.rootThreadId ?? null, thread_id: threadId,
          parent_thread_id: binding?.descendant?.parentThreadId ?? null,
          turn_id: typeof sourceParams?.turnId === 'string' ? sourceParams.turnId : null,
          item_id: null, operation_id: id }
        pending.observation = { identity, receipt: this.emitExecutionObservation({
          identity, caused_by: null, received_at: new Date().toISOString(), source_time: null,
          source_method: method, phase: 'received', kind: 'lifecycle', summary: 'Native request sent',
          details: { stage: 'request_dispatch' }, contents: [],
        }) }
      }
      if (signal) {
        abortListener = () => {
          if (this.pending.get(id) !== pending) {
            return
          }
          this.pending.delete(id)
          cleanup()
          const error = cancellationError(signal, cancellationPhase)
          this.observeRequestOutcome(pending, 'rejected', error)
          reject(error)
        }
        signal.addEventListener('abort', abortListener, { once: true })
      }
      this.pending.set(id, pending)
      try {
        stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
      } catch (error) {
        this.pending.delete(id)
        cleanup()
        this.observeRequestOutcome(pending, 'rejected', error)
        reject(error instanceof Error ? error : new Error(String(error)))
      }
    })
  }

  protected respondToServerRequest(
    requestId: string | number,
    result: DynamicToolCallResult,
  ): void {
    if (this.childClosed) {
      return
    }
    const stdin = this.child?.stdin
    if (!stdin) {
      throw new Error('boundary stdin is unavailable for a server response')
    }
    stdin.write(JSON.stringify({ jsonrpc: '2.0', id: requestId, result }) + '\n')
  }

  private findBinding(threadId: string): ThreadBinding | null {
    const root = this.activeGoals.get(threadId)
    if (root) {
      return { rootThreadId: threadId, runtime: root, descendant: null }
    }
    for (const runtime of this.activeGoals.values()) {
      const descendant = runtime.descendants.get(threadId)
      if (descendant) {
        return { rootThreadId: runtime.threadId, runtime, descendant }
      }
    }
    return null
  }

  private registerDescendant(threadId: string, parentThreadId: string): ThreadBinding | null {
    if (!threadId || threadId === parentThreadId) {
      return null
    }
    const existing = this.findBinding(threadId)
    if (existing) {
      if (!existing.descendant || existing.descendant.parentThreadId !== parentThreadId) {
        throw new GoalEpochMissionConsistencyError(
          'native child identity changed its Goal parent',
          undefined,
          { code: 'child_parent_identity', actual: parentThreadId,
            expected: existing.descendant?.parentThreadId ?? null,
            source_location: 'codex-thread-core/registerDescendant', containment: true },
        )
      }
      return existing
    }
    const parent = this.findBinding(parentThreadId)
    if (!parent) {
      return null
    }
    if (parent.runtime.managed && this.nativeHelperPolicy !== RH_NATIVE_HELPER_POLICY) {
      throw new GoalEpochMissionConsistencyError('managed participant spawned an unmanaged native child')
    }
    const depth = (parent.descendant?.depth ?? 0) + 1
    if (depth > GOAL_DELEGATION_MAX_DEPTH) {
      throw new GoalDelegationDepthError({ code: 'child_registration_depth', actual: depth,
        expected: GOAL_DELEGATION_MAX_DEPTH,
        source_location: 'codex-thread-core/registerDescendant', containment: true })
    }
    const descendant: DescendantRuntime = {
      threadId,
      parentThreadId,
      admittedForMaterial: !parent.runtime.stopping,
      agentPath: null,
      depth,
      activeTurnId: null,
      status: 'pending',
      dynamicOperationController: new AbortController(),
      toolGrant: null,
      toolGrantFamily: null,
      nativeAgentRole: undefined,
    }
    parent.runtime.descendants.set(threadId, descendant)
    this.observeWorkerState({ rootThreadId: parent.rootThreadId, runtime: parent.runtime, descendant }, 'registered')
    return { rootThreadId: parent.rootThreadId, runtime: parent.runtime, descendant }
  }

  private registerNativeDescendant(thread: any): ThreadBinding | null {
    const spawnSource = thread?.source?.subAgent?.thread_spawn
    const sourceParent = spawnSource?.parent_thread_id
    const parentThreadId = thread?.parentThreadId ?? sourceParent
    if (typeof thread?.id !== 'string' || typeof parentThreadId !== 'string') return null
    if (typeof sourceParent === 'string' && sourceParent !== parentThreadId) {
      if (this.findBinding(thread.id) || this.findBinding(parentThreadId) || this.findBinding(sourceParent)) {
        throw new GoalEpochMissionConsistencyError('native child source disagrees with its Goal parent')
      }
      return null
    }
    const binding = this.registerDescendant(thread.id, parentThreadId)
    if (binding?.descendant && typeof sourceParent === 'string') {
      const sourceRole = spawnSource.agent_role ?? null
      const projectedRole = thread.agentRole === undefined ? sourceRole : thread.agentRole
      if (
        (sourceRole !== null && (typeof sourceRole !== 'string' || !sourceRole || sourceRole.trim() !== sourceRole)) ||
        projectedRole !== sourceRole
      ) {
        throw new GoalEpochMissionConsistencyError('native child source disagrees with its agent role')
      }
      const priorRole = binding.descendant.nativeAgentRole
      if (priorRole !== undefined && priorRole !== sourceRole) {
        throw new GoalEpochMissionConsistencyError('native child identity changed its agent role')
      }
      binding.descendant.nativeAgentRole = sourceRole
    }
    return binding
  }

  private async reconcileNativeDescendant(
    threadId: string,
    includeActiveTurn = false,
  ): Promise<ThreadBinding | null> {
    // Native child attachment need not emit thread/started, and its first turn
    // can precede the parent's completed-spawn item. Recover lineage from the
    // same App Server, never from the model's tool arguments or role label.
    const threads: any[] = []
    const seen = new Set<string>()
    let cursor = threadId
    let anchor: ThreadBinding | null = null
    for (let depth = 0; depth < GOAL_DELEGATION_MAX_DEPTH; depth += 1) {
      if (seen.has(cursor)) return null
      seen.add(cursor)
      let response: any
      try {
        response = await this.request('thread/read', {
          threadId: cursor,
          includeTurns: includeActiveTurn && cursor === threadId,
        })
      } catch {
        return null
      }
      const thread = extractThreadResult(response)?.thread
      if (thread?.id !== cursor) return null
      const sourceParent = thread?.source?.subAgent?.thread_spawn?.parent_thread_id
      const parentThreadId = thread?.parentThreadId ?? sourceParent
      if (typeof parentThreadId !== 'string' || !parentThreadId || parentThreadId === cursor) return null
      threads.push(thread)
      anchor = this.findBinding(parentThreadId)
      if (anchor) break
      cursor = parentThreadId
    }
    if (!anchor || anchor.runtime.stopping) return null
    for (const thread of [...threads].reverse()) {
      const registered = this.registerNativeDescendant(thread)
      if (!registered || registered.rootThreadId !== anchor.rootThreadId) return null
    }
    const binding = this.findBinding(threadId)
    if (includeActiveTurn && binding?.descendant) {
      const activeTurnId = latestActiveTurnId(threads[0])
      if (activeTurnId && binding.descendant.status === 'pending') {
        binding.descendant.activeTurnId = activeTurnId
        binding.descendant.status = 'active'
        this.observeWorkerState(binding, 'status', 'active')
      }
    }
    return binding
  }

  installDescendantToolGrant(
    input: GoalEpochDescendantToolGrantInput,
  ): GoalEpochDescendantToolGrantBinding {
    const target = this.resolveDirectChildToolGrantTarget(input)
    const grantId = requireNonEmpty(input.grantId, 'grant.grantId')
    const assignmentId = requireNonEmpty(input.assignmentId, 'grant.assignmentId')
    if (
      grantId !== input.grantId ||
      assignmentId !== input.assignmentId
    ) {
      throw new Error('descendant tool grant identities must be exact strings without outer whitespace')
    }
    if (
      !Array.isArray(input.allowedToolNames) ||
      input.allowedToolNames.some((name) => typeof name !== 'string')
    ) {
      throw new Error(
        'descendant tool grant must select a duplicate-free Candidate A1 review-tool subset or Admission tool subset',
      )
    }
    const { family, allowedToolNames } = normalizeDescendantToolGrantSelection(
      input.allowedToolNames,
    )
    const binding = this.requireDirectChildToolGrantBinding(input)
    if (allowedToolNames.some((name) => !binding.runtime.toolNames.has(name))) {
      throw new Error('descendant tool grant selected a tool outside the root Goal catalog')
    }
    const existing = binding.descendant.toolGrant
    if (existing) {
      const existingDefinition = DESCENDANT_TOOL_FAMILIES.find(
        (candidate) => candidate.family === existing.family,
      )
      const existingAllowed = existingDefinition?.toolNames.filter((name) =>
        existing.allowedToolNames.has(name),
      ) ?? []
      if (
        existing.grantId !== grantId ||
        existing.assignmentId !== assignmentId ||
        existing.family !== family ||
        stableJson(existingAllowed) !== stableJson(allowedToolNames)
      ) {
        throw new Error(
          `live descendant already has a different ${descendantToolGrantLabel(existing.family)} grant`,
        )
      }
    }
    const priorFamily = binding.descendant.toolGrantFamily
    if (priorFamily !== null && priorFamily !== family) {
      throw new Error(
        `descendant remains bound to its ${descendantToolGrantLabel(priorFamily)} family after grant revocation`,
      )
    }
    const requiredRole = DESCENDANT_TOOL_FAMILY_ROLES[family]
    if (binding.descendant.nativeAgentRole !== requiredRole) {
      throw new Error(`descendant ${descendantToolGrantLabel(family)} grant requires observed native role ${requiredRole}`)
    }
    if (!existing) {
      binding.descendant.toolGrantFamily = family
      binding.descendant.toolGrant = {
        grantId,
        assignmentId,
        family,
        allowedToolNames: new Set(allowedToolNames),
        controller: new AbortController(),
      }
    }
    return {
      ...target,
      grantId,
      assignmentId,
      allowedToolNames,
    }
  }

  resolveDirectChildToolGrantTarget(
    input: GoalEpochDirectChildToolGrantTargetInput,
  ): GoalEpochDirectChildToolGrantTarget {
    const binding = this.requireDirectChildToolGrantBinding(input)
    return {
      rootThreadId: binding.rootThreadId,
      childThreadId: binding.descendant.threadId,
      parentThreadId: binding.descendant.parentThreadId,
      depth: binding.descendant.depth,
      status: binding.descendant.status,
      activeTurnId: binding.descendant.activeTurnId,
    }
  }

  private requireDirectChildToolGrantBinding(
    input: GoalEpochDirectChildToolGrantTargetInput,
  ): DirectChildThreadBinding {
    const rootThreadId = requireNonEmpty(input.rootThreadId, 'grant.rootThreadId')
    const childThreadId = requireNonEmpty(input.childThreadId, 'grant.childThreadId')
    if (rootThreadId !== input.rootThreadId || childThreadId !== input.childThreadId) {
      throw new Error('descendant tool grant identities must be exact strings without outer whitespace')
    }
    const binding = this.findBinding(childThreadId)
    if (
      !binding?.descendant ||
      binding.rootThreadId !== rootThreadId ||
      binding.descendant.parentThreadId !== rootThreadId ||
      binding.descendant.depth !== 1 ||
      binding.runtime.stopping ||
      (binding.descendant.status !== 'pending' && binding.descendant.status !== 'active')
    ) {
      throw new Error('descendant tool grant target is not one exact live direct child')
    }
    return binding as DirectChildThreadBinding
  }

  private operationContext(
    binding: ThreadBinding,
    turnId: string | null,
    signal: AbortSignal,
    includeToolGrant = true,
  ): GoalEpochOperationContext {
    const descendant = binding.descendant
    const grant = includeToolGrant ? descendant?.toolGrant ?? null : null
    return {
      signal,
      rootThreadId: binding.rootThreadId,
      callerThreadId: descendant?.threadId ?? binding.rootThreadId,
      parentThreadId: descendant?.parentThreadId ?? null,
      depth: descendant?.depth ?? 0,
      turnId,
      status: descendant?.status ?? 'root',
      grantId: grant?.grantId ?? null,
      assignmentId: grant?.assignmentId ?? null,
      ...(binding.runtime.managed ? {
        executionId: binding.runtime.managed.identity.executionId,
        mode: binding.runtime.managed.identity.mode,
        ...(descendant ? { internalHelper: true as const } : {}),
      } : {}),
    }
  }

  private async retireDescendantOperations(
    binding: ThreadBinding,
    reason: GoalEpochDescendantToolGrantRevocationReason,
  ): Promise<void> {
    const descendant = binding.descendant
    const grant = descendant?.toolGrant
    if (descendant && !descendant.dynamicOperationController.signal.aborted) {
      descendant.dynamicOperationController.abort(new Error(`descendant turn ended: ${reason}`))
    }
    if (!descendant || !grant) {
      return
    }
    descendant.toolGrant = null
    if (!grant.controller.signal.aborted) {
      grant.controller.abort(
        new Error(`descendant ${descendantToolGrantLabel(grant.family)} grant revoked: ${reason}`),
      )
    }
    const callback = this.options.onDescendantToolGrantRevoked
    if (!callback) {
      return
    }
    try {
      await callback({
        rootThreadId: binding.rootThreadId,
        childThreadId: descendant.threadId,
        parentThreadId: descendant.parentThreadId,
        depth: descendant.depth,
        grantId: grant.grantId,
        assignmentId: grant.assignmentId,
        reason,
      })
    } catch (error) {
      this.logger.error('bridge.boundary.descendant_grant_revocation_failed', boundaryErrorLogFields(error))
    }
  }

  private async retireAllDescendantOperations(
    runtime: GoalRuntime,
    reason: GoalEpochDescendantToolGrantRevocationReason,
  ): Promise<void> {
    await Promise.all(
      [...runtime.descendants.values()].map((descendant) =>
        this.retireDescendantOperations(
          { rootThreadId: runtime.threadId, runtime, descendant },
          reason,
        ),
      ),
    )
  }

  private materialId(input: Omit<GoalEpochNativeMaterialObservation, 'observationId'>): string {
    return createHash('sha256').update(stableJson(input)).digest('hex')
  }

  private observeMaterial(
    runtime: GoalRuntime,
    input: Omit<GoalEpochNativeMaterialObservation, 'observationId'>,
  ): Promise<GoalEpochNativeMaterialCustodyOutcome | void> {
    const observationId = this.materialId(input)
    const existing = runtime.materials.get(observationId)
    if (existing) {
      if (stableJson(existing) !== stableJson({ observationId, ...input })) {
        return Promise.reject(
          new GoalEpochMissionConsistencyError('native material identity changed on replay', undefined, {
            code: 'native_material_replay_identity', actual: observationId,
            source_location: 'codex-thread-core/observeMaterial', containment: true,
          }),
        )
      }
      return runtime.pendingMaterials.get(observationId) ?? Promise.resolve()
    }
    const observation = { observationId, ...input }
    runtime.materials.set(observationId, observation)
    const queuedAt = performance.now()
    const custodyIdentity = { root_thread_id: input.rootThreadId, thread_id: input.childThreadId,
      parent_thread_id: input.parentThreadId, turn_id: null, item_id: null, operation_id: observationId }
    const custodyReceipt = this.options.onExecutionObservation ? this.emitExecutionObservation({
      identity: custodyIdentity, received_at: new Date().toISOString(), source_time: null,
      source_method: 'core/native_material/custody', phase: 'received', caused_by: null,
      kind: 'lifecycle', summary: 'Native material custody requested',
      details: { stage: 'native_material_custody', state: 'requested' }, contents: [],
    }) : null
    const operationSignal = runtime.materialOperationController.signal
    const materialBinding = this.findBinding(input.childThreadId) ?? this.findBinding(runtime.threadId)
    const context: GoalEpochOperationContext = materialBinding
      ? this.operationContext(materialBinding,
          materialBinding.descendant?.activeTurnId ?? runtime.activeTurnId, operationSignal)
      : { signal: operationSignal, rootThreadId: runtime.threadId, callerThreadId: runtime.threadId,
          parentThreadId: null, depth: 0, turnId: runtime.activeTurnId, status: 'root',
          grantId: null, assignmentId: null }
    const delivery = this.options.onNativeMaterialObserved
      ? this.enqueueOwnerEffect(async () => {
        const ownerTimings: { owner_queue_wait_ms: number; owner_execution_ms?: number } = {
          owner_queue_wait_ms: Math.max(0, performance.now() - queuedAt),
        }
        const publishTimings = (): void => {
          this.emitExecutionObservation({ identity: custodyIdentity, received_at: new Date().toISOString(),
            source_time: null, source_method: 'core/owner_operation_timing', phase: 'processed', caused_by: custodyReceipt,
            kind: 'lifecycle', summary: 'Native material owner timing snapshot',
            details: { stage: 'native_material_custody' }, contents: [{
              content_key: `${this.observationSourceId}:${observationId}:owner-timings`, field: 'result',
              text: JSON.stringify(ownerTimings), update_mode: 'snapshot', complete: true,
            }] })
        }
        let executionStarted: number | undefined
        try {
          if (operationSignal.aborted) throw cancellationError(operationSignal, 'native material custody')
          executionStarted = performance.now()
          const outcome = await this.options.onNativeMaterialObserved!(observation, context)
          ownerTimings.owner_execution_ms = Math.max(0, performance.now() - executionStarted)
          if (outcome && outcome.observationId !== observationId) {
            throw new GoalEpochMissionConsistencyError(
              'native material custody outcome differs from its observation identity',
              undefined,
              { code: 'native_material_custody_identity', actual: outcome.observationId,
                expected: observationId, source_location: 'codex-thread-core/observeMaterial',
                containment: true },
            )
          }
          publishTimings()
          this.emitExecutionObservation({ identity: custodyIdentity, received_at: new Date().toISOString(),
            source_time: null, source_method: 'core/native_material/custody', phase: 'processed', caused_by: custodyReceipt,
            kind: 'lifecycle', summary: 'Native material custody returned',
            details: { stage: 'native_material_custody', state: outcome?.status ?? 'acknowledged',
              ...(outcome?.status === 'capture_recovery_required' ? { reason: outcome.ownerCode } : {}) }, contents: [] })
          if (outcome?.status === 'captured') this.emitExecutionObservation({
            identity: custodyIdentity, received_at: new Date().toISOString(), source_time: null,
            source_method: 'core/native_material/custody', phase: 'processed', caused_by: custodyReceipt,
            kind: 'artifact', summary: 'Owner capture reference received',
            details: { owner_handle: outcome.captureRef.materialId, media_type: 'application/json' },
            contents: [{ content_key: `${this.observationSourceId}:${observationId}:capture`, field: 'artifact',
              text: JSON.stringify(outcome.captureRef), update_mode: 'snapshot', complete: true }],
          })
          return outcome
        } catch (error) {
          if (executionStarted !== undefined) {
            ownerTimings.owner_execution_ms = Math.max(0, performance.now() - executionStarted)
          }
          publishTimings()
          this.emitExecutionObservation({ identity: custodyIdentity, received_at: new Date().toISOString(),
            source_time: null, source_method: 'core/native_material/custody', phase: 'rejected', caused_by: custodyReceipt,
            kind: 'error', summary: 'Native material custody failed', details: { code: 'native_material_custody_failed' },
            contents: error instanceof Error ? [{ content_key: `${this.observationSourceId}:${observationId}:error`, field: 'error',
              text: error.message, update_mode: 'snapshot', complete: true }] : [],
          })
          if (runtime.materials.get(observationId) === observation) {
            runtime.materials.delete(observationId)
          }
          if (!operationSignal.aborted) {
            // Proven loss must close admission before this effect releases the
            // next queued owner operation. The outer message still reports the
            // failure, but may not discover it only after another write starts.
            if (error instanceof GoalEpochSharedAuthorityLossError) {
              this.triggerFatalContainment('shared_authority_loss', error)
            } else if (error instanceof GoalEpochMissionConsistencyError) {
              this.triggerFatalContainment('mission_consistency_failure', error)
            }
            throw error
          }
        }
      })
      : Promise.resolve(undefined)
    runtime.pendingMaterials.set(observationId, delivery)
    void delivery.then(
      () => {
        runtime.pendingMaterials.delete(observationId)
        if (runtime.managed) this.notifyManagedInputOpportunity(runtime)
      },
      () => runtime.pendingMaterials.delete(observationId),
    )
    return delivery
  }

  private descendantByAgentPath(runtime: GoalRuntime, agentPath: string): DescendantRuntime | null {
    for (const descendant of runtime.descendants.values()) {
      if (descendant.agentPath === agentPath) {
        return descendant
      }
    }
    return null
  }

  private threadIdForAgentPath(runtime: GoalRuntime, agentPath: string): string | null {
    if (agentPath === '/root') {
      return runtime.threadId
    }
    return this.descendantByAgentPath(runtime, agentPath)?.threadId ?? null
  }

  private directParentAgentPath(agentPath: string): string | null {
    const separator = agentPath.lastIndexOf('/')
    return separator > 0 ? agentPath.slice(0, separator) : null
  }

  private async preserveNativeAgentMessage(
    runtime: GoalRuntime,
    message: PendingNativeAgentMessage,
    work: RuntimeMessageWork,
  ): Promise<boolean> {
    const authorThreadId = this.threadIdForAgentPath(runtime, message.decoded.author)
    const recipientThreadId = this.threadIdForAgentPath(runtime, message.decoded.recipient)
    if (!authorThreadId || !recipientThreadId) {
      return false
    }
    const resolved = this.resolveNativeAgentMessage(runtime, message.decoded, message.receiverThreadId)
    if (!resolved) return true
    const observation = message.observation
    if (observation && !observation.scope.nativeAgentMessage) {
      observation.scope.nativeAgentMessage = resolved
      // Delayed registration uses the original native receipt, never the activity item's identity.
      try {
        for (const projected of projectNativeObservation(observation.message, observation.scope)) {
          this.emitExecutionObservation({ ...projected, phase: 'received', caused_by: observation.receipt })
        }
      } catch { /* Observation remains independent of final-output custody. */ }
    }
    const author = runtime.descendants.get(authorThreadId)
    if (message.decoded.kind !== 'FINAL_ANSWER' || !author?.admittedForMaterial) {
      return true
    }
    work.completions.push(this.observeMaterial(runtime, {
      materialKind: 'output',
      content: message.decoded.content,
      rootThreadId: runtime.threadId,
      parentThreadId: author.parentThreadId,
      childThreadId: author.threadId,
    }))
    return true
  }

  private resolveNativeAgentMessage(
    runtime: GoalRuntime,
    message: DecodedNativeAgentMessage,
    receiverThreadId: string,
  ): CoreObservationScope['nativeAgentMessage'] | null {
    const senderThreadId = this.threadIdForAgentPath(runtime, message.author)
    const recipientThreadId = this.threadIdForAgentPath(runtime, message.recipient)
    if (!senderThreadId || !recipientThreadId || receiverThreadId !== recipientThreadId) return null
    return { message, senderThreadId, receiverThreadId: recipientThreadId }
  }

  private async drainPendingNativeAgentMessages(runtime: GoalRuntime, work: RuntimeMessageWork): Promise<void> {
    while (runtime.pendingAgentMessages.length > 0) {
      const message = runtime.pendingAgentMessages[0]!
      if (!(await this.preserveNativeAgentMessage(runtime, message, work))) {
        return
      }
      runtime.pendingAgentMessages.shift()
    }
  }

  private async handleSubAgentActivityItem(message: any, binding: ThreadBinding, work: RuntimeMessageWork): Promise<boolean> {
    const item = message?.params?.item
    const parentThreadId = message?.params?.threadId
    if (
      !item ||
      item.type !== 'subAgentActivity' ||
      typeof parentThreadId !== 'string' ||
      typeof item.agentThreadId !== 'string' ||
      typeof item.agentPath !== 'string' ||
      !item.agentPath
    ) {
      return false
    }
    let child: ThreadBinding | null
    if (item.kind === 'started') {
      child = this.registerDescendant(item.agentThreadId, parentThreadId)
    } else {
      child = this.findBinding(item.agentThreadId)
    }
    if (!child?.descendant || child.rootThreadId !== binding.rootThreadId) {
      return true
    }
    if (item.kind === 'started' && child.descendant.nativeAgentRole === undefined) {
      await this.reconcileNativeDescendant(child.descendant.threadId)
    }
    const parent = this.findBinding(child.descendant.parentThreadId)
    const parentAgentPath = parent?.descendant === null
      ? '/root'
      : parent?.descendant?.agentPath ?? null
    const pathOwner = this.descendantByAgentPath(binding.runtime, item.agentPath)
    if (
      !parentAgentPath ||
      this.directParentAgentPath(item.agentPath) !== parentAgentPath ||
      (pathOwner && pathOwner.threadId !== child.descendant.threadId) ||
      (child.descendant.agentPath && child.descendant.agentPath !== item.agentPath)
    ) {
      return true
    }
    child.descendant.agentPath = item.agentPath
    if (item.kind === 'interrupted') {
      child.descendant.status = 'interrupted'
      child.descendant.activeTurnId = null
      await this.retireDescendantOperations(child, 'child_turn_interrupted')
    }
    await this.drainPendingNativeAgentMessages(binding.runtime, work)
    return true
  }

  private async handleRawAgentMessage(message: any, binding: ThreadBinding, observation: RuntimeObservationContext | null, work: RuntimeMessageWork): Promise<void> {
    const item = message?.params?.item
    if (
      binding.descendant &&
      binding.descendant.admittedForMaterial &&
      item?.type === 'message' &&
      item.role === 'assistant' &&
      item.phase !== 'commentary' &&
      Array.isArray(item.content) &&
      item.content.length > 0 &&
      item.content.every(
        (part: any) => part?.type === 'output_text' && typeof part.text === 'string',
      )
    ) {
      const content = item.content.map((part: { text: string }) => part.text).join('\n')
      if (content) {
        work.completions.push(this.observeMaterial(binding.runtime, {
          materialKind: 'output',
          content,
          rootThreadId: binding.rootThreadId,
          parentThreadId: binding.descendant.parentThreadId,
          childThreadId: binding.descendant.threadId,
        }))
      }
      return
    }
    const decoded = observation ? observation.rawAgentMessage : decodeNativeAgentMessage(item)
    if (!decoded) return
    const agentMessage = {
      decoded,
      receiverThreadId: message.params.threadId,
      observation,
    }
    if (!(await this.preserveNativeAgentMessage(binding.runtime, agentMessage, work)) && decoded.kind === 'FINAL_ANSWER') {
      binding.runtime.pendingAgentMessages.push(agentMessage)
    }
  }

  private async handleCollaborationItem(message: any, binding: ThreadBinding, observation: RuntimeObservationContext | null, work: RuntimeMessageWork): Promise<void> {
    const item = message?.params?.item
    if (await this.handleSubAgentActivityItem(message, binding, work)) {
      return
    }
    if (!item || item.type !== 'collabAgentToolCall') {
      return
    }
    const senderThreadId =
      typeof item.senderThreadId === 'string' ? item.senderThreadId : message?.params?.threadId
    const receiverThreadIds = Array.isArray(item.receiverThreadIds)
      ? item.receiverThreadIds.filter((value: unknown): value is string => typeof value === 'string')
      : []
    if (!senderThreadId) {
      return
    }
    if (item.tool === 'spawnAgent') {
      if (binding.runtime.stopping) {
        return
      }
      const sender = this.findBinding(senderThreadId)
      if (
        (binding.descendant?.depth ?? 0) >= GOAL_DELEGATION_MAX_DEPTH ||
        (
          sender?.rootThreadId === binding.rootThreadId &&
          (sender.descendant?.depth ?? 0) >= GOAL_DELEGATION_MAX_DEPTH
        )
      ) {
        const error = new GoalDelegationDepthError({
          code: 'delegation_spawn_depth',
          actual: Math.max(binding.descendant?.depth ?? 0, sender?.descendant?.depth ?? 0),
          expected: GOAL_DELEGATION_MAX_DEPTH - 1,
          source_location: 'codex-thread-core/handleCollaborationItem:spawnAgent',
          containment: true,
        })
        this.rejectRuntimeObservation(observation, error)
        this.triggerFatalContainment(
          'mission_consistency_failure',
          error,
          observation,
        )
        return
      }
      if (
        !sender ||
        sender.rootThreadId !== binding.rootThreadId ||
        senderThreadId !== message?.params?.threadId
      ) {
        return
      }
      if (receiverThreadIds.length !== 1 || typeof item.prompt !== 'string') {
        return
      }
      const child = this.registerDescendant(receiverThreadIds[0], senderThreadId)
      if (!child?.descendant) {
        return
      }
      if (child.descendant.nativeAgentRole === undefined) {
        await this.reconcileNativeDescendant(child.descendant.threadId)
      }
      work.completions.push(this.observeMaterial(binding.runtime, {
        materialKind: 'assignment',
        content: item.prompt,
        rootThreadId: binding.rootThreadId,
        parentThreadId: child.descendant.parentThreadId,
        childThreadId: receiverThreadIds[0],
      }))
      return
    }
    if (item.tool === 'sendInput' && typeof item.prompt === 'string') {
      if (binding.runtime.stopping) {
        return
      }
      for (const childThreadId of receiverThreadIds) {
        const child = this.findBinding(childThreadId)
        if (!child?.descendant || child.rootThreadId !== binding.rootThreadId) {
          continue
        }
        if (
          senderThreadId !== message?.params?.threadId
        ) {
          const error = new GoalDelegationParentError({
            code: 'delegation_send_input_parent',
            actual: [senderThreadId, String(message?.params?.threadId)],
            expected: String(message?.params?.threadId),
            source_location: 'codex-thread-core/handleCollaborationItem:sendInput',
            containment: true,
          })
          this.rejectRuntimeObservation(observation, error)
          this.triggerFatalContainment(
            'mission_consistency_failure',
            error,
            observation,
          )
          return
        }
        if (child.descendant.parentThreadId !== senderThreadId) continue
        work.completions.push(this.observeMaterial(binding.runtime, {
          materialKind: 'assignment',
          content: item.prompt,
          rootThreadId: binding.rootThreadId,
          parentThreadId: child.descendant.parentThreadId,
          childThreadId,
        }))
      }
      return
    }
    if (item.tool === 'wait' && item.agentsStates && typeof item.agentsStates === 'object') {
      for (const childThreadId of receiverThreadIds) {
        const state = item.agentsStates[childThreadId]
        const child = this.findBinding(childThreadId)
        if (!child?.descendant || child.rootThreadId !== binding.rootThreadId) {
          continue
        }
        if (
          senderThreadId !== message?.params?.threadId
        ) {
          const error = new GoalDelegationParentError({
            code: 'delegation_wait_parent',
            actual: [senderThreadId, String(message?.params?.threadId)],
            expected: String(message?.params?.threadId),
            source_location: 'codex-thread-core/handleCollaborationItem:wait',
            containment: true,
          })
          this.rejectRuntimeObservation(observation, error)
          this.triggerFatalContainment(
            'mission_consistency_failure',
            error,
            observation,
          )
          return
        }
        if (!child.descendant.admittedForMaterial) {
          continue
        }
        if (state?.status !== 'completed' || typeof state.message !== 'string' || !state.message) {
          continue
        }
        work.completions.push(this.observeMaterial(binding.runtime, {
          materialKind: 'output',
          content: state.message,
          rootThreadId: binding.rootThreadId,
          parentThreadId: child.descendant.parentThreadId,
          childThreadId,
        }))
      }
    }
  }

  private emitGoalEpochDiagnostic(
    runtime: GoalRuntime,
    input: GoalEpochDiagnosticEventInput,
  ): void {
    if (!this.options.onGoalEpochDiagnostic) {
      return
    }
    const event: GoalEpochDiagnosticEvent = {
      sequence: ++runtime.diagnostic.sequence,
      kind: input.kind,
      rootThreadId: runtime.threadId,
      activeTurnId: runtime.activeTurnId,
      turnId: input.turnId ?? null,
      priorGoalStatus: input.priorGoalStatus ?? null,
      newGoalStatus: input.newGoalStatus ?? null,
      transitionSource: input.transitionSource ?? null,
      transitionCategory: input.transitionCategory ?? null,
      appServerEventCategory: input.appServerEventCategory ?? null,
      errorCategory: input.errorCategory ?? null,
      errorSubtype: input.errorSubtype ?? null,
      errorClass: input.errorClass ?? null,
      errorCode: input.errorCode ?? null,
      errorWillRetry: input.errorWillRetry ?? null,
      errorAssociatedWithRootTurn: input.errorAssociatedWithRootTurn ?? null,
      sameTurnActivityAfterError: input.sameTurnActivityAfterError ?? null,
      sameTurnActivityAfterBlocked: input.sameTurnActivityAfterBlocked ?? null,
      compactionEventCategory: input.compactionEventCategory ?? null,
      blockedRecoveredWithoutHostIntervention:
        input.blockedRecoveredWithoutHostIntervention ?? null,
      rootTurnTerminalStatus: input.rootTurnTerminalStatus ?? null,
      hostTurnInterruptRequested: input.hostTurnInterruptRequested ?? false,
    }
    try {
      this.options.onGoalEpochDiagnostic(event)
    } catch (error) {
      this.logger.error(
        'bridge.boundary.goal_epoch_diagnostic_failed',
        boundaryErrorLogFields(error),
      )
    }
  }

  private observeGoalStatus(
    runtime: GoalRuntime,
    goal: ThreadGoal,
    source: GoalEpochDiagnosticTransitionSource,
    category: GoalEpochDiagnosticEvent['transitionCategory'],
    turnId: string | null,
  ): void {
    const priorStatus = runtime.goal?.status ?? null
    if (source === 'host_issued_mutation' && runtime.diagnostic.blockedTurnId !== null) {
      runtime.diagnostic.hostInterventionAfterBlocked = true
    }
    runtime.goal = goal
    if (priorStatus === goal.status) {
      const pendingReadback = runtime.diagnostic.pendingReadbackTransition
      if (
        source === 'app_server_notification' &&
        pendingReadback?.newStatus === goal.status
      ) {
        if (goal.status === 'blocked' && turnId !== null) {
          runtime.diagnostic.blockedTurnId = turnId
        }
        runtime.diagnostic.pendingReadbackTransition = null
        this.emitGoalEpochDiagnostic(runtime, {
          kind: 'goal_status_transition',
          turnId,
          priorGoalStatus: pendingReadback.priorStatus,
          newGoalStatus: pendingReadback.newStatus,
          transitionSource: source,
          transitionCategory: category,
          appServerEventCategory: 'thread/goal/updated',
        })
      }
      return
    }
    runtime.diagnostic.pendingReadbackTransition =
      source === 'readback'
        ? { priorStatus, newStatus: goal.status }
        : null
    if (goal.status === 'blocked') {
      runtime.diagnostic.blockedTurnId = turnId ?? runtime.activeTurnId
      runtime.diagnostic.sameTurnActivityAfterBlockedEmitted = false
      runtime.diagnostic.hostInterventionAfterBlocked = false
    }
    const recoveredWithoutHostIntervention =
      priorStatus === 'blocked' && goal.status !== 'blocked'
        ? source === 'host_issued_mutation'
          ? false
          : !runtime.diagnostic.hostInterventionAfterBlocked
        : null
    this.emitGoalEpochDiagnostic(runtime, {
      kind: 'goal_status_transition',
      turnId,
      priorGoalStatus: priorStatus,
      newGoalStatus: goal.status,
      transitionSource: source,
      transitionCategory: category,
      appServerEventCategory:
        source === 'app_server_notification' ? 'thread/goal/updated' : null,
      blockedRecoveredWithoutHostIntervention: recoveredWithoutHostIntervention,
    })
  }

  private observeRootDiagnosticNotification(message: any): void {
    const method = typeof message?.method === 'string' ? message.method : null
    if (!method) {
      return
    }
    const { threadId, turnId } = rootNotificationIdentity(message)
    const runtime = threadId ? this.activeGoals.get(threadId) : null
    if (!runtime) {
      return
    }
    if (method === 'error') {
      const errorInfo = safeCodexErrorInfo(message?.params?.error?.codexErrorInfo)
      runtime.diagnostic.errorTurnId = turnId
      runtime.diagnostic.sameTurnActivityAfterErrorEmitted = false
      this.emitGoalEpochDiagnostic(runtime, {
        kind: 'app_server_error',
        turnId,
        appServerEventCategory: method,
        errorCategory: 'app_server_turn_error',
        errorSubtype: errorInfo.subtype,
        errorClass: 'TurnError',
        errorCode: errorInfo.code,
        errorWillRetry:
          typeof message?.params?.willRetry === 'boolean' ? message.params.willRetry : null,
        errorAssociatedWithRootTurn:
          turnId !== null &&
          (turnId === runtime.activeTurnId || turnId === runtime.diagnostic.blockedTurnId),
      })
      return
    }
    const isItemLifecycle = method === 'item/started' || method === 'item/completed'
    if (isItemLifecycle && message?.params?.item?.type === 'contextCompaction') {
      this.emitGoalEpochDiagnostic(runtime, {
        kind: 'context_management',
        turnId,
        appServerEventCategory: method,
        compactionEventCategory:
          method === 'item/started'
            ? 'context_compaction_started'
            : 'context_compaction_completed',
      })
      return
    }
    if (method === 'thread/compacted') {
      this.emitGoalEpochDiagnostic(runtime, {
        kind: 'context_management',
        turnId,
        appServerEventCategory: method,
        compactionEventCategory: 'thread_compacted',
      })
      return
    }
    if (method === 'turn/completed') {
      const status = message?.params?.turn?.status
      this.emitGoalEpochDiagnostic(runtime, {
        kind: 'root_turn_terminal',
        turnId,
        appServerEventCategory: method,
        rootTurnTerminalStatus:
          status === 'failed' ? 'failed' : status === 'interrupted' ? 'interrupted' : 'completed',
      })
      return
    }
    if (!NORMAL_ROOT_ACTIVITY_METHODS.has(method) && !isItemLifecycle) {
      return
    }
    const afterError =
      turnId !== null &&
      turnId === runtime.diagnostic.errorTurnId &&
      !runtime.diagnostic.sameTurnActivityAfterErrorEmitted
    const afterBlocked =
      turnId !== null &&
      turnId === runtime.diagnostic.blockedTurnId &&
      !runtime.diagnostic.sameTurnActivityAfterBlockedEmitted
    if (!afterError && !afterBlocked) {
      return
    }
    runtime.diagnostic.sameTurnActivityAfterErrorEmitted ||= afterError
    runtime.diagnostic.sameTurnActivityAfterBlockedEmitted ||= afterBlocked
    this.emitGoalEpochDiagnostic(runtime, {
      kind: 'same_turn_activity_after_transition',
      turnId,
      appServerEventCategory: method,
      sameTurnActivityAfterError: afterError ? true : null,
      sameTurnActivityAfterBlocked: afterBlocked ? true : null,
    })
  }

  protected async handleNotification(message: any, observation: RuntimeObservationContext | null, work: RuntimeMessageWork): Promise<void> {
    const method = typeof message?.method === 'string' ? message.method : null
    if (!method || this.activeGoals.size === 0) {
      return
    }
    this.observeRootDiagnosticNotification(message)
    if (method === 'thread/compacted') {
      const runtime = this.activeGoals.get(message?.params?.threadId)
      if (runtime) this.notifyManagedInputOpportunity(runtime)
    }
    if (method === 'model/rerouted' || method === 'thread/settings/updated') {
      const threadId = message?.params?.threadId
      const binding = typeof threadId === 'string' ? this.findBinding(threadId) : null
      if (!binding) {
        return
      }
      const runtime = binding.runtime
      const settings = message?.params?.threadSettings
      if (
        method === 'model/rerouted' ||
        effectiveModelDrift(
          settings,
          runtime.expectedModelProvider,
          runtime.expectedModel,
          binding.descendant ? runtime.organicHelperReasoningEffort : runtime.reasoningEffort,
        )
      ) {
        this.scheduleStop(binding.rootThreadId, 'model_contract_violation')
      }
      return
    }
    if (method === 'thread/started') {
      this.registerNativeDescendant(message?.params?.thread)
      return
    }
    if (method === 'turn/started') {
      const threadId = message?.params?.threadId
      const turnId = extractTurnId(message?.params)
      if (typeof threadId !== 'string' || !turnId) {
        return
      }
      let binding = this.findBinding(threadId)
      if (!binding || (binding.descendant && binding.descendant.nativeAgentRole === undefined)) {
        binding = await this.reconcileNativeDescendant(threadId) ?? binding
      }
      if (!binding) {
        return
      }
      if (binding.descendant) {
        if (binding.descendant.activeTurnId !== turnId) {
          binding.descendant.dynamicOperationController.abort(new Error('descendant native turn changed'))
          binding.descendant.dynamicOperationController = new AbortController()
        }
        binding.descendant.activeTurnId = turnId
        binding.descendant.status = 'active'
        this.notifyManagedHelperInputOpportunity(binding, turnId)
      } else {
        binding.runtime.activeTurnId = turnId
        if (binding.runtime.managed?.continuation) binding.runtime.managed.lastStartedTurnId = turnId
        if (!binding.runtime.stopping && (!binding.runtime.managed ||
            (binding.runtime.managed.lifecycle === 'active' &&
              (binding.runtime.managed.identity.mode === 'turn' ||
                !['paused', 'usageLimited', 'complete'].includes(binding.runtime.goal?.status ?? ''))))) {
          binding.runtime.acceptingTools = true
        }
        binding.runtime.resolveFirstTurn(turnId)
        this.notifyManagedInputOpportunity(binding.runtime)
      }
      this.observeWorkerState(binding, 'status', 'active')
      return
    }
    if (method === 'turn/completed') {
      const threadId = message?.params?.threadId
      if (typeof threadId !== 'string') {
        return
      }
      const binding = this.findBinding(threadId)
      if (!binding) {
        return
      }
      const endedTurnId = extractTurnId(message?.params)
      const activeTurnId = binding.descendant ? binding.descendant.activeTurnId : binding.runtime.activeTurnId
      if (endedTurnId !== activeTurnId) return
      const status = message?.params?.turn?.status
      if (binding.descendant) {
        binding.descendant.activeTurnId = null
        binding.descendant.status =
          status === 'failed'
            ? 'failed'
            : status === 'interrupted'
              ? 'interrupted'
              : 'complete'
        await this.retireDescendantOperations(
          binding,
          binding.descendant.status === 'failed'
            ? 'child_turn_failed'
            : binding.descendant.status === 'interrupted'
              ? 'child_turn_interrupted'
              : 'child_turn_completed',
        )
        if (binding.runtime.managed) this.notifyManagedInputOpportunity(binding.runtime)
      } else {
        const queued = binding.runtime.managed?.queuedRootToolTurn
        if (queued && queued.turnId === endedTurnId && status === 'completed') queued.completed = true
        binding.runtime.activeTurnId = null
        binding.runtime.acceptingTools = false
        this.notifyManagedInputOpportunity(binding.runtime)
      }
      this.observeWorkerState(binding, 'status', status === 'failed' ? 'failed' : status === 'interrupted' ? 'interrupted' : 'complete')
      return
    }
    if (method === 'thread/goal/cleared') {
      const runtime = this.activeGoals.get(message?.params?.threadId)
      if (runtime?.managed?.continuation?.retainedGoal) {
        throw new GoalEpochMissionConsistencyError('managed continuation lost its retained native Goal')
      }
      return
    }
    if (method === 'thread/goal/updated') {
      const threadId = message?.params?.threadId
      const runtime = typeof threadId === 'string' ? this.activeGoals.get(threadId) : null
      if (!runtime) {
        return
      }
      const goal = coerceThreadGoal(message?.params?.goal)
      if (runtime.managed?.identity.mode === 'turn') {
        if (matchesManagedGoal(goal, runtime.threadId, runtime.expectedObjective, 'turn', runtime.managed.continuation)) {
          // The historical Goal has no authority to close tools or drive this turn.
          runtime.goal = goal
          return
        }
        throw new GoalEpochMissionConsistencyError('bounded managed turn unexpectedly acquired a native Goal')
      }
      if (goal.threadId !== runtime.threadId || goal.objective !== runtime.expectedObjective) {
        throw new GoalEpochMissionConsistencyError('Goal update changed the bounded objective', undefined, {
          code: goal.threadId !== runtime.threadId ? 'goal_update_thread_binding' : 'goal_update_objective_binding',
          actual: goal.threadId !== runtime.threadId ? goal.threadId : 'changed',
          expected: goal.threadId !== runtime.threadId ? runtime.threadId : 'unchanged',
          source_location: 'codex-thread-core/handleNotification:thread/goal/updated', containment: true,
        })
      }
      this.observeGoalStatus(
        runtime,
        goal,
        'app_server_notification',
        'thread/goal/updated',
        extractTurnId(message?.params),
      )
      runtime.acceptingTools =
        !runtime.stopping &&
        (!runtime.managed || runtime.managed.lifecycle === 'active') &&
        runtime.activeTurnId !== null &&
        (goal.status === 'active' || goal.status === 'blocked')
      if (goal.status === 'usageLimited') {
        if (runtime.managed) {
          // Quota is evidence for the shared Host recovery owner, not permission
          // to kill command children or retire the scientific responsibility.
          work.completions.push(this.invokeScopedStopCallback(
            this.stopContext(runtime.threadId, runtime.activeTurnId, 'usage_limited'),
          ))
        } else this.scheduleSuspension(runtime.threadId)
      }
      return
    }
    if (method === 'item/started' || method === 'item/completed') {
      const threadId = message?.params?.threadId
      const binding = typeof threadId === 'string' ? this.findBinding(threadId) : null
      if (!binding) {
        return
      }
      const item = message?.params?.item
      const member = binding.descendant ? this.managedParticipants.get(threadId) : binding.runtime.managed
      if (member && !member.internalHelperClosed) {
        this.observeManagedCommand(member, message?.params?.turnId, item, method === 'item/completed' ? 'nativeCompletion' : undefined)
      }
      if (binding.runtime.managed && !binding.descendant) {
        if (method === 'item/completed' && item?.type === 'contextCompaction') this.notifyManagedInputOpportunity(binding.runtime)
      } else if (method === 'item/completed' && item?.type === 'contextCompaction' && typeof message.params?.turnId === 'string') {
        this.notifyManagedHelperInputOpportunity(binding, message.params.turnId)
      }
      if (method === 'item/completed' && item?.type === 'agentMessage' &&
          item.phase === 'final_answer' && typeof item.text === 'string' && item.text.length > 0 &&
          binding.descendant?.admittedForMaterial) {
        // Stable completed output is available on both fresh and resumed native
        // sessions. Its custody survives the child's turn end; it is not a read.
        work.completions.push(this.observeMaterial(binding.runtime, {
          materialKind: 'output', content: item.text, rootThreadId: binding.rootThreadId,
          parentThreadId: binding.descendant.parentThreadId,
          childThreadId: binding.descendant.threadId,
        }))
      }
      await this.handleCollaborationItem(message, binding, observation, work)
      return
    }
    if (method === 'rawResponseItem/completed') {
      const threadId = message?.params?.threadId
      const binding = typeof threadId === 'string' ? this.findBinding(threadId) : null
      if (!binding) {
        return
      }
      await this.handleRawAgentMessage(message, binding, observation, work)
      return
    }
    if (method === 'thread/status/changed' || method === 'thread/archived') {
      const threadId = message?.params?.threadId
      const binding = typeof threadId === 'string' ? this.findBinding(threadId) : null
      if (!binding) {
        return
      }
      if (binding.descendant) {
        if (method === 'thread/archived') {
          binding.descendant.status = 'archived'
          binding.descendant.activeTurnId = null
          await this.retireDescendantOperations(binding, 'child_archived')
        } else if (
          message?.params?.status === 'active' ||
          message?.params?.status?.type === 'active'
        ) {
          binding.descendant.status = 'active'
        } else {
          const statusType =
            typeof message?.params?.status === 'string'
              ? message.params.status
              : message?.params?.status?.type
          if (statusType === 'archived') {
            binding.descendant.status = 'archived'
            binding.descendant.activeTurnId = null
            await this.retireDescendantOperations(binding, 'child_archived')
          } else if (statusType === 'failed') {
            binding.descendant.status = 'failed'
            binding.descendant.activeTurnId = null
            await this.retireDescendantOperations(binding, 'child_turn_failed')
          } else if (statusType === 'interrupted') {
            binding.descendant.status = 'interrupted'
            binding.descendant.activeTurnId = null
            await this.retireDescendantOperations(binding, 'child_turn_interrupted')
          }
        }
      } else {
        binding.runtime.threadStatus = message?.params?.status ?? null
      }
      const observedStatus = method === 'thread/archived' ? 'archived' :
        typeof message?.params?.status === 'string' ? message.params.status : message?.params?.status?.type
      this.observeWorkerState(binding, 'status', typeof observedStatus === 'string' ? observedStatus : 'unknown')
      return
    }
  }

  protected async handleServerRequest(message: any, observation: RuntimeObservationContext | null, work: RuntimeMessageWork): Promise<void> {
    if (message?.method !== 'item/tool/call') {
      const error = new Error('unsupported server request')
      this.rejectRuntimeObservation(observation, error, { code: 'unsupported_server_request', containment: true })
      this.triggerFatalContainment('unknown_effect', error, observation)
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'unsupported server request' }],
      })
      return
    }
    let call: DynamicToolCall
    try {
      call = coerceDynamicToolCall(message?.params)
    } catch {
      this.rejectRuntimeObservation(observation, new Error('invalid dynamic tool request'), {
        code: 'dynamic_tool_request_shape', containment: false,
      })
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'invalid dynamic tool request' }],
      })
      return
    }
    let binding = this.findBinding(call.threadId)
    if (!binding || (binding.descendant?.status === 'pending' && binding.descendant.activeTurnId === null)) {
      binding = await this.reconcileNativeDescendant(call.threadId, true) ?? binding
    }
    const dynamicToolHandler = this.options.dynamicToolHandler
    const descendant = binding?.descendant ?? null
    const sharedResearchRead = SHARED_RESEARCH_READ_TOOL_NAME_SET.has(call.tool)
    const internalHelper = Boolean(binding?.runtime.managed && descendant && this.nativeHelperPolicy === RH_NATIVE_HELPER_POLICY)
    // Shared research is a worker capability, not an assignment permission.
    // A specialist's independent submission grant must not bind or revoke reads.
    const delegatedGrant = sharedResearchRead || internalHelper ? null : descendant?.toolGrant ?? null
    const rootAuthorized = Boolean(
      binding &&
      !descendant &&
      binding.runtime.acceptingTools &&
      binding.runtime.activeTurnId === call.turnId &&
      (binding.runtime.managed?.lifecycle === 'active' ||
        (!binding.runtime.managed && !DESCENDANT_TOOL_NAME_SET.has(call.tool))) &&
      binding.runtime.toolNames.has(call.tool) &&
      dynamicToolHandler,
    )
    const descendantAuthorized = Boolean(
      binding &&
      descendant &&
      (!binding.runtime.managed || (internalHelper && binding.runtime.managed.lifecycle === 'active')) &&
      !binding.runtime.stopping &&
      descendant.depth >= 1 &&
      descendant.depth <= GOAL_DELEGATION_MAX_DEPTH &&
      descendant.status === 'active' &&
      descendant.activeTurnId === call.turnId &&
      (
        sharedResearchRead || internalHelper ||
        (
          delegatedGrant &&
          descendant.depth === 1 &&
          descendant.parentThreadId === binding.rootThreadId &&
          delegatedGrant.allowedToolNames.has(call.tool)
        )
      ) &&
      binding.runtime.toolNames.has(call.tool) &&
      dynamicToolHandler,
    )
    if (!binding || (!rootAuthorized && !descendantAuthorized)) {
      this.rejectRuntimeObservation(observation, new Error('dynamic tool call is outside the active Goal authority'), {
        code: 'dynamic_tool_authority', containment: false,
      })
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'dynamic tool call is outside the active Goal authority' }],
      })
      return
    }
    const key = binding.rootThreadId + '\u0000' + call.threadId + '\u0000' + call.callId
    const fingerprint = stableJson({
      threadId: call.threadId,
      ...(internalHelper ? { turnId: call.turnId } : {}),
      tool: call.tool,
      namespace: call.namespace,
      arguments: call.arguments,
      grantId: delegatedGrant?.grantId ?? null,
      assignmentId: delegatedGrant?.assignmentId ?? null,
    })
    const cached = this.dynamicToolCalls.get(key)
    let original = cached
    const admittedAt = performance.now()
    const timings: CachedDynamicToolCall['timings'] = cached?.timings ?? {}
    if (cached && cached.fingerprint !== fingerprint) {
      this.rejectRuntimeObservation(observation, new Error('dynamic tool call id changed on replay'), {
        code: 'dynamic_tool_replay_identity', actual: call.callId, containment: !descendant,
      })
      if (!descendant || internalHelper) {
        this.triggerFatalContainment(
          'unknown_effect',
          new Error('dynamic tool call id changed after an effect may have occurred'),
          observation,
        )
      }
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'dynamic tool call id changed on replay' }],
      })
      return
    }
    const operationSignal = (sharedResearchRead || internalHelper) && descendant
      ? AbortSignal.any([
          descendant.dynamicOperationController.signal,
          binding.runtime.dynamicOperationController.signal,
        ])
      : delegatedGrant?.controller.signal ?? binding.runtime.dynamicOperationController.signal
    const admittedBinding = binding
    const caller = this.operationContext(binding, call.turnId, operationSignal, !sharedResearchRead)
    const helper = internalHelper ? this.managedParticipants.get(call.threadId) : undefined
    let context: GoalEpochOperationContext = internalHelper ? { ...caller, rootCustodyId: binding.runtime.managed?.custodyId ?? undefined,
      helperCustodyId: helper?.custodyId ?? undefined } : caller
    const managed = binding.runtime.managed
    // An exact replay shares the original scheduling and response-lifetime
    // decision even when the operations ahead of it have since completed.
    let independentRead = cached?.independentRead ?? sharedResearchRead
    if (!cached && !independentRead) {
      // Only a receipt lookup needs to walk the pending calls. All dynamic
      // calls, including helpers awaiting binding, reserve on the root. Native
      // controls also occupy a slot on the member they target.
      const hasPending: PendingManagedToolCheck | undefined = managed ? matches => {
        if (this.managedParticipants.get(admittedBinding.rootThreadId) !== managed) return true
        for (const member of this.managedParticipants.values()) {
          if (member.identity.executionId !== managed.identity.executionId) continue
          for (const pending of member.pendingOwnerCalls) {
            if (typeof pending === 'string' || matches(pending)) return true
          }
        }
        return false
      } : undefined
      try { independentRead = this.options.isIndependentDynamicToolRead?.(call, context, hasPending) === true }
      catch { /* Unknown classification keeps the ordinary ordered owner route. */ }
    }
    const callerEnded = (): boolean => operationSignal.aborted || admittedBinding.runtime.stopping ||
      this.activeGoals.get(admittedBinding.rootThreadId) !== admittedBinding.runtime ||
      (descendant !== null
        ? descendant.status !== 'active' || descendant.activeTurnId !== call.turnId ||
          (!sharedResearchRead && !internalHelper && descendant.toolGrant !== delegatedGrant)
        : !admittedBinding.runtime.acceptingTools || admittedBinding.runtime.activeTurnId !== call.turnId)
    const inactiveResult = (): DynamicToolCallResult => ({
      success: false,
      contentItems: [{ type: 'inputText', text: sharedResearchRead
        ? 'descendant shared research read caller is no longer active'
        : internalHelper ? 'parent-owned native helper is no longer active'
        : descendant ? `descendant ${descendantToolGrantLabel(delegatedGrant!.family)} grant is no longer active`
          : 'dynamic tool caller is no longer active' }],
    })
    const activeLifetime = managed?.inactive
    let verifiedHelperSession: string | null = null
    let preparingHelper = false
    let queuedRootTurn: ManagedParticipantRecord['queuedRootToolTurn']
    if (!cached && managed && !descendant && !independentRead && this.options.onManagedToolParkedBeforeDispatch) {
      if (managed.queuedRootToolTurn?.turnId !== call.turnId) managed.queuedRootToolTurn = { turnId: call.turnId }
      queuedRootTurn = managed.queuedRootToolTurn
    }
    const invoke = async (): Promise<DynamicToolCallResult> => {
      if (preparingHelper) {
        if (callerEnded() || managed?.lifecycle !== 'active' || managed.inactive !== activeLifetime ||
            !admittedBinding.runtime.toolNames.has(call.tool) || this.nativeHelperPolicy !== RH_NATIVE_HELPER_POLICY) {
          original!.helperRefusedBeforeDispatch = true
          return undeliveredManagedHelperTool(call, 'helper_no_longer_active')
        }
        const current = this.managedParticipants.get(call.threadId)
        if (current?.internalHelperClosed || (verifiedHelperSession !== null && current?.custodyId !== verifiedHelperSession)) {
          original!.helperRefusedBeforeDispatch = true
          return undeliveredManagedHelperTool(call, 'helper_session_ended')
        }
      }
      // An admitted effect can wait behind earlier effects. Never execute it
      // after its actual caller/Goal lifetime has ended in the meantime.
      if (callerEnded()) {
        const pauseId = queuedRootTurn?.plannedPauseId ?? null
        const completed = queuedRootTurn?.completed && managed?.lifecycle === 'active' && managed.inactive === activeLifetime &&
          !operationSignal.aborted && !admittedBinding.runtime.stopping &&
          this.activeGoals.get(admittedBinding.rootThreadId) === admittedBinding.runtime
        if (!pauseId && !completed) return inactiveResult()
        try {
          const response = await this.options.onManagedToolParkedBeforeDispatch!(call, context, {
            pauseId, argumentsPosition: observation?.argumentsPosition ?? null,
          })
          if (response === null) return inactiveResult()
          const checked = coerceDynamicToolResult(response)
          if (checked.success) throw new Error('parked call cannot report a successful owner operation')
          return checked
        } catch {
          return { success: false, contentItems: [{ type: 'inputText', text: JSON.stringify({
            status: 'not_executed', dispatch_state: 'not_started',
            reason: pauseId ? 'planned_pause_before_dispatch' : 'root_turn_completed_before_dispatch',
            ...(pauseId ? { pause_operation_id: pauseId } : {}), thread_id: call.threadId, turn_id: call.turnId,
            call_id: call.callId, notice_delivery: 'unconfirmed',
          }) }] }
        }
      }
      const executionStarted = performance.now()
      try {
        return coerceDynamicToolResult(await dynamicToolHandler!(call, context))
      } catch (error) {
        if (error instanceof GoalEpochSharedAuthorityLossError || error instanceof GoalEpochMissionConsistencyError) {
          // A read has no unknown write effect, but an owner can still report
          // proven shared loss. Preserve that typed meaning in either lane.
          this.rejectRuntimeObservation(observation, error, { code: 'dynamic_tool_handler_failed', containment: true })
          this.triggerFatalContainment(error instanceof GoalEpochSharedAuthorityLossError
            ? 'shared_authority_loss' : 'mission_consistency_failure', error, observation)
        } else if ((!descendant || internalHelper) && !independentRead && !operationSignal.aborted) {
          this.rejectRuntimeObservation(observation, error, { code: 'dynamic_tool_handler_failed', containment: true })
          this.triggerFatalContainment('unknown_effect', error, observation)
        }
        return {
          success: false,
          contentItems: [{ type: 'inputText', text: error instanceof Error ? error.message : String(error) }],
        }
      } finally {
        timings.owner_execution_ms = Math.max(0, performance.now() - executionStarted)
      }
    }
    const respond = async (ownerResult: DynamicToolCallResult): Promise<void> => {
      let result = ownerResult
      if ((descendant || independentRead) && callerEnded() && !original?.helperRefusedBeforeDispatch) result = inactiveResult()
      const terminalRuntime =
        !descendant &&
        result.terminalHandoff === 'owner_checkpoint' &&
        !admittedBinding.runtime.stopping &&
        this.activeGoals.get(admittedBinding.rootThreadId) === admittedBinding.runtime
          ? admittedBinding.runtime
          : null
      if (terminalRuntime) {
        // This still owns the ordered effect lane. Close later admission before
        // the success response or a later queued effect can start more work.
        await this.closeAdmission(terminalRuntime, 'root_checkpoint')
      }
      try {
        if (!cached && Object.keys(timings).length > 0) {
          this.emitExecutionObservation({ phase: 'processed', kind: 'tool', source_method: 'core/owner_operation_timing',
            received_at: new Date().toISOString(), source_time: null, caused_by: observation?.receipt ?? null,
            identity: { root_thread_id: admittedBinding.rootThreadId, thread_id: call.threadId,
              parent_thread_id: descendant?.parentThreadId ?? null, turn_id: call.turnId,
              item_id: null, operation_id: call.callId },
            summary: 'Owner tool timing snapshot', details: { tool_name: call.tool },
            contents: [{ content_key: `${this.observationSourceId}:${call.threadId}:${call.callId}:owner-timings`,
              field: 'result', text: JSON.stringify(timings), update_mode: 'snapshot', complete: true }],
          })
        }
        this.emitExecutionObservation({ phase: 'processed', kind: 'tool', source_method: 'core/dynamic_tool/response',
          received_at: new Date().toISOString(), source_time: null, caused_by: observation?.receipt ?? null,
          identity: { root_thread_id: admittedBinding.rootThreadId, thread_id: call.threadId,
            parent_thread_id: descendant?.parentThreadId ?? null, turn_id: call.turnId, item_id: null, operation_id: call.callId },
          summary: 'Owner tool response supplied',
          details: { tool_name: call.tool, server: call.namespace ?? null, status: 'returned', success: result.success, output_mode: 'completion_only' },
          contents: result.contentItems.flatMap((content, index) => content.type === 'inputText' ? [{
            content_key: `${this.observationSourceId}:${call.threadId}:${call.callId}:result:${index}`,
            field: 'result' as const, text: content.text, update_mode: 'snapshot' as const, complete: true,
          }] : []),
        })
        const directive = result.nativeCalculationLaunch
        let items = result.contentItems
        const receipt = items[0]
        if (directive && !cached && managed && result.success && call.tool === 'rh_mission_calculation' && receipt) {
          items = [receipt, ...items.slice(1), { type: 'inputText', text: JSON.stringify({ managed_calculation_launch: directive }) }]
        }
        this.respondToServerRequest(message.id, { success: result.success, contentItems: items })
      } finally {
        if (terminalRuntime) {
          // Do not await containment here: stop drains this response completion.
          this.scheduleStop(admittedBinding.rootThreadId, 'owner_checkpoint')
        }
      }
    }
    if (cached) {
      work.completions.push(cached.result.then(respond))
      return
    }
    // Reserve the identity during admission, before either lane starts. Two
    // simultaneous duplicate reads must never invoke the owner twice.
    const result = deferred<DynamicToolCallResult>()
    original = { fingerprint, result: result.promise, timings, independentRead }
    this.dynamicToolCalls.set(key, original)
    if (managed) {
      const pending = Object.freeze({ threadId: call.threadId, callId: call.callId, tool: call.tool, independentRead })
      managed.pendingOwnerCalls.add(pending)
      const settled = () => managed.pendingOwnerCalls.delete(pending)
      void result.promise.then(settled, settled)
    }
    void result.promise.catch(() => undefined)
    const execute = async (refusal?: DynamicToolCallResult): Promise<void> => {
      try {
        if (refusal) original!.helperRefusedBeforeDispatch = true
        timings.owner_queue_wait_ms ??= independentRead ? 0 : Math.max(0, performance.now() - admittedAt)
        const value = refusal ?? await invoke()
        await respond(value)
        const { nativeCalculationLaunch: _issued, ...replay } = value
        result.resolve(replay)
      } catch (error) {
        result.reject(error instanceof Error ? error : new Error(String(error)))
        throw error
      }
    }
    if (internalHelper && descendant && this.options.prepareManagedHelperTool) {
      let admission: Promise<DynamicToolCallResult | null> | null
      try {
        const prepare = this.options.prepareManagedHelperTool
        // Explicit follow-up can reopen the original helper before the next
        // census. The old closed Session is evidence of a past incarnation,
        // never authority for this call. Resolve this one caller off the
        // notification and owner lanes, after reserving its exact replay key.
        if (helper?.internalHelperClosed && managed) {
          admission = this.reopenedHelperCall(call, context, managed, helper).then(session => {
            if (callerEnded() || managed.lifecycle !== 'active' || managed.inactive !== activeLifetime)
              return undeliveredManagedHelperTool(call, 'helper_no_longer_active')
            if (typeof session !== 'string') return session
            if (helper.internalHelperClosed || helper.custodyId !== session || this.managedParticipants.get(call.threadId) !== helper)
              return undeliveredManagedHelperTool(call, 'helper_session_ended')
            context = { ...context, helperCustodyId: session }
            verifiedHelperSession = session
            return prepare(call, context)
          })
        } else admission = prepare(call, context)
      }
      catch (error) { admission = Promise.reject(error) }
      const earlier = independentRead ? undefined : this.preparingHelperEffects.get(descendant)
      if (admission !== null || earlier) {
        // The RPC and its replay key are already reserved. An unbound caller
        // has no admitted effect to order ahead of other active participants.
        preparingHelper = true
        const completion = Promise.resolve(admission).then(async refusal => {
          if (refusal !== null) {
            const checked = coerceDynamicToolResult(refusal)
            if (checked.success || checked.terminalHandoff || checked.nativeCalculationLaunch) {
              throw new Error('helper admission cannot dispatch an owner effect')
            }
            await execute(checked)
            return
          }
          verifiedHelperSession ??= this.managedParticipants.get(call.threadId)?.custodyId ?? null
          if (earlier) await earlier
          if (independentRead) await execute()
          else await this.enqueueOwnerEffect(execute)
        }, async error => {
          if (error instanceof GoalEpochCancelledError && callerEnded()) {
            await execute(undeliveredManagedHelperTool(call, 'helper_no_longer_active'))
            return
          }
          this.rejectRuntimeObservation(observation, error, { code: 'helper_custody_conflict', containment: true })
          this.triggerFatalContainment(error instanceof GoalEpochSharedAuthorityLossError
            ? 'shared_authority_loss' : 'mission_consistency_failure', error, observation)
          await execute(undeliveredManagedHelperTool(call, 'helper_custody_unverified'))
        }).catch(error => { result.reject(error); throw error })
        if (!independentRead) {
          this.preparingHelperEffects.set(descendant, completion)
          const clear = () => { if (this.preparingHelperEffects.get(descendant) === completion) this.preparingHelperEffects.delete(descendant) }
          void completion.then(clear, clear)
        }
        work.completions.push(completion)
        return
      }
    }
    if (independentRead || !this.options.preflightDynamicToolCall) {
      work.completions.push(independentRead ? execute() : this.enqueueOwnerEffect(execute))
      return
    }
    // Reserve the effect's FIFO position now, not when asynchronous pure
    // validation finishes. A later, faster validation must not overtake it.
    // Invalid input may answer immediately while its reserved slot becomes a
    // no-op; it must not wait for unrelated custody merely to report its shape.
    const preflight = (async (): Promise<DynamicToolCallResult | null> => {
      try {
        if (callerEnded()) return managed ? null : inactiveResult()
        const rejection = await this.options.preflightDynamicToolCall!(call, context)
        if (rejection === null) return null
        const checked = coerceDynamicToolResult(rejection)
        if (checked.success || checked.terminalHandoff !== undefined) {
          throw new Error('pure dynamic tool validation may only reject a request')
        }
        return checked
      } catch (error) {
        // The managed Host owns original outcomes and planned-park notices.
        // Let its ordered handler reconcile anything the early check couldn't settle.
        if (managed) return null
        // Pure validation cannot have an unknown write effect. A transport or
        // validator failure rejects this call without executing or replaying it.
        return { success: false, contentItems: [{ type: 'inputText',
          text: error instanceof Error ? error.message : String(error) }] }
      }
    })()
    const completion = deferred<void>()
    const fail = (error: unknown): void => {
      const failure = error instanceof Error ? error : new Error(String(error))
      result.reject(failure)
      completion.reject(failure)
    }
    const queued = this.enqueueOwnerEffect(async () => {
      const dequeuedAt = performance.now()
      if (await preflight !== null) return
      timings.owner_queue_wait_ms = Math.max(0, dequeuedAt - admittedAt)
      await execute()
      completion.resolve()
    })
    void queued.catch(fail)
    void preflight.then(async (rejection) => {
      if (rejection === null) return
      // A managed owner may already have saved a terminal refusal for this
      // original. A park during that write still has that exact outcome.
      const value = !managed && callerEnded() ? inactiveResult() : rejection
      await respond(value)
      result.resolve(value)
      completion.resolve()
    }).catch(fail)
    work.completions.push(completion.promise)
  }

  private triggerFatalContainment(reason: GoalEpochStopReason, error: unknown, observation: RuntimeObservationContext | null = null): void {
    if (this.fatalBoundaryError || this.fatalContainment) {
      return
    }
    this.fatalContainment = { reason, error }
    const message = error instanceof Error ? error.message : String(error)
    const goals = [...this.activeGoals.keys()]
    // Admission closes synchronously for every affected Goal. Remote cleanup
    // below is sequential, but no later queued write may start during it.
    for (const runtime of this.activeGoals.values()) {
      runtime.acceptingTools = false
      runtime.stopping = true
    }
    this.observeBoundaryLifecycle('containment', 'started', observation?.scope.rootThreadId ?? null, observation?.receipt ?? null)
    this.logger.error('bridge.boundary.fatal_condition', {
      reason,
      ...boundaryErrorLogFields(error),
    })
    this.fatalFencePromise = (async () => {
      for (const threadId of goals) {
        await this.stopBoundedGoalEpoch(threadId, reason)
      }
      this.fatalBoundaryError = 'Goal boundary contained a fatal condition: ' + message
      this.readyReason = this.fatalBoundaryError
      this.ready = false
      this.observeBoundaryLifecycle('containment', 'completed', observation?.scope.rootThreadId ?? null, observation?.receipt ?? null)
    })().catch((containmentError) => {
      this.observeBoundaryLifecycle('containment_failed', 'failed', observation?.scope.rootThreadId ?? null, observation?.receipt ?? null, containmentError)
      this.fatalFenceError = new AggregateError(
        [error, containmentError],
        'Goal fatal containment failed after an original boundary failure',
      )
      this.fatalBoundaryError = this.fatalFenceError.message
      this.readyReason = this.fatalBoundaryError
      this.ready = false
    })
  }

  private scheduleStop(threadId: string, reason: GoalEpochStopReason): void {
    const runtime = this.activeGoals.get(threadId)
    if (!runtime || runtime.stopPromise) {
      return
    }
    void this.stopBoundedGoalEpoch(threadId, reason).catch((error) => {
      this.triggerFatalContainment('boundary_failure', error)
    })
  }

  private scheduleSuspension(threadId: string): void {
    const runtime = this.activeGoals.get(threadId)
    if (!runtime || runtime.stopPromise) {
      return
    }
    void this.suspendBoundedGoalEpoch(threadId).catch((error) => {
      this.triggerFatalContainment('boundary_failure', error)
    })
  }

  private containmentScope(reason: GoalEpochStopReason): GoalEpochContainmentScope {
    return ['shared_authority_loss', 'unknown_effect', 'mission_consistency_failure'].includes(reason)
      ? 'mission_fence'
      : 'goal_local'
  }

  private stopContext(
    threadId: string,
    turnId: string | null,
    reason: GoalEpochStopReason,
  ): GoalEpochStopContext {
    return { threadId, turnId, reason, containmentScope: this.containmentScope(reason) }
  }

  private async invokeScopedStopCallback(context: GoalEpochStopContext): Promise<void> {
    const callback =
      context.containmentScope === 'mission_fence'
        ? this.options.onMissionFence
        : this.options.onGoalTermination
    if (!callback) {
      throw new Error('bounded Goal stop callback is unavailable')
    }
    const original = context.containmentScope === 'mission_fence' && this.fatalContainment?.reason === context.reason
      ? this.fatalContainment.error : undefined
    await callback(context, original)
  }

  private validateBoundedGoalEpochRequest(
    request: BoundedGoalEpochRequest,
  ): ValidatedBoundedGoalEpochRequest {
    const policy = this.options.goalPolicy
    if (!policy) {
      throw new Error('bounded Goal requires a process-wide Goal policy')
    }
    const normalizedPolicy = normalizeGoalProcessConfig(policy, this.workspaceRoot)
    if (this.options.restartOnUnexpectedExit !== false) {
      throw new Error('bounded Goal App Server restart must be disabled')
    }
    if (!this.options.onGoalTermination) {
      throw new Error('bounded Goal requires a Goal-local termination callback')
    }
    if (!this.options.onMissionFence) {
      throw new Error('bounded Goal requires a Mission-fence callback')
    }
    const objective = requireNonEmpty(request.objective, 'objective')
    const instructions = resolveGoalEpochInstructions(request, normalizedPolicy.readOnlyRoots)
    const workspaceRoot = path.resolve(this.workspaceRoot)
    const nativeAgentRoles = normalizeNativeAgentRoles(
      request.nativeAgentRoles,
      normalizedPolicy.readOnlyRoots,
    )
    if (request.initialContextText !== undefined) {
      requireNonEmpty(request.initialContextText, 'initialContextText')
    }
    const initialContextText = request.initialContextText ?? null
    const dynamicTools = normalizeDynamicTools(request.dynamicTools)
    const environments = normalizeEnvironmentSelections(
      request.environments,
      workspaceRoot,
    )
    const trustedMcpServerIds = normalizeTrustedCapabilityIds(
      this.options.trustedMcpServerIds,
      'trustedMcpServerIds',
    )
    const trustedAppIds = normalizeTrustedCapabilityIds(
      this.options.trustedAppIds,
      'trustedAppIds',
    )
    const selectedCapabilities = normalizeCapabilitySelections(
      request.selectedCapabilities,
      environments,
      normalizedPolicy.readOnlyRoots,
      workspaceRoot,
      normalizedPolicy.protectedRoot,
      trustedMcpServerIds,
      trustedAppIds,
    )
    if (
      !normalizedPolicy.networkAccess &&
      (selectedCapabilities.localRoots.length > 0 ||
        selectedCapabilities.mcpServers.length > 0 ||
        selectedCapabilities.apps.length > 0 ||
        selectedCapabilities.browser !== null)
    ) {
      throw new Error('offline bounded Goal requires empty selectedCapabilities')
    }
    if (dynamicTools.length > 0 && !this.options.dynamicToolHandler) {
      throw new Error('bounded Goal dynamic tools require one handler')
    }
    return {
      objective,
      developerInstructions: instructions.developerInstructions,
      readOnlyRoots: normalizedPolicy.readOnlyRoots,
      permissionProfileId: normalizedPolicy.permissionProfileId,
      expectedModelProvider: normalizedPolicy.expectedModelProvider,
      expectedModel: normalizedPolicy.expectedModel,
      reasoningEffort: normalizedPolicy.reasoningEffort,
      publicReasoningSummary: normalizedPolicy.publicReasoningSummary,
      organicHelperReasoningEffort: normalizedPolicy.organicHelperReasoningEffort,
      networkAccess: normalizedPolicy.networkAccess,
      nativeAgentRoles,
      initialContextText,
      dynamicTools,
      environments,
      selectedCapabilities,
      trustedMcpServerIds,
      trustedAppIds,
      workspaceRoot,
    }
  }

  private createGoalRuntime(
    threadId: string,
    request: ValidatedBoundedGoalEpochRequest,
    threadStatus: unknown,
    goal: ThreadGoal | null,
  ): GoalRuntime {
    const firstTurn = deferred<string>()
    void firstTurn.promise.catch(() => undefined)
    let managed: ManagedParticipantRecord | undefined
    if (request.managed) {
      const inactive = deferred<void>()
      const retained = this.managedParticipants.get(threadId)
      if (retained && (retained.policyDigest !== this.managedPolicyDigest(request) || retained.identity.executionId !== request.managed.executionId ||
          retained.identity.mode !== request.managed.mode || retained.objective !== request.objective)) {
        throw new Error('managed execution identity changed while resuming its native thread')
      }
      managed = retained ?? {
        policyDigest: this.managedPolicyDigest(request),
        ...(request.managed.continuation ? { continuation: { ...request.managed.continuation } } : {}),
        custodyId: null, initialBindingPending: false, helperRecoveryPending: false,
        identity: { threadId, executionId: request.managed.executionId, mode: request.managed.mode },
        objective: request.objective, lifecycle: 'active', commandCoverage: 'connection_lifetime',
        commands: new Map(), commandSequence: 0, closedCommands: new Map(), pendingOwnerCalls: new Set(), inputQueue: Promise.resolve(), inputs: new Map(),
        inactive: inactive.promise, signalInactive: () => inactive.resolve(undefined),
      }
      managed.lifecycle = 'active'
      managed.inactive = inactive.promise
      managed.signalInactive = () => inactive.resolve(undefined)
      this.managedParticipants.set(threadId, managed)
    }
    return {
      ...(managed ? { managed } : {}),
      threadId,
      workspaceRoot: request.workspaceRoot,
      expectedObjective: request.objective,
      expectedModelProvider: request.expectedModelProvider,
      expectedModel: request.expectedModel,
      reasoningEffort: request.reasoningEffort,
      organicHelperReasoningEffort: request.organicHelperReasoningEffort,
      goal,
      threadStatus,
      activeTurnId: null,
      toolNames: new Set(request.dynamicTools.map((tool) => tool.name)),
      acceptingTools: false,
      stopping: false,
      dynamicOperationController: new AbortController(),
      materialOperationController: new AbortController(),
      stopPromise: null,
      transitionKind: null,
      firstTurn: firstTurn.promise,
      resolveFirstTurn: firstTurn.resolve,
      rejectFirstTurn: firstTurn.reject,
      descendants: new Map(),
      pendingAgentMessages: [],
      materials: new Map(),
      pendingMaterials: new Map(),
      diagnostic: {
        sequence: 0,
        blockedTurnId: null,
        errorTurnId: null,
        sameTurnActivityAfterBlockedEmitted: false,
        sameTurnActivityAfterErrorEmitted: false,
        hostInterventionAfterBlocked: false,
        pendingReadbackTransition: null,
      },
    }
  }

  private async containCancelledResume(
    threadId: string,
    request: ValidatedBoundedGoalEpochRequest,
    threadStatus: unknown,
    goal: ThreadGoal | null,
    signal: AbortSignal,
  ): Promise<never> {
    const cancellation = cancellationError(signal, 'suspended Goal thread/resume reconciliation')
    const runtime = this.createGoalRuntime(threadId, request, threadStatus, goal)
    this.suspendedStates.delete(threadId)
    this.suspendedObjectives.delete(threadId)
    this.suspensionErrors.delete(threadId)
    this.activeGoals.set(threadId, runtime)
    this.observeWorkerState({ rootThreadId: threadId, runtime, descendant: null }, 'registered')
    try {
      await this.containCancelledGoal(threadId, signal)
    } catch (error) {
      throw new AggregateError(
        [cancellation, error],
        'cancelled suspended Goal resume received its durable reply but containment failed',
      )
    }
    throw cancellation
  }

  private async containCancelledGoal(
    threadId: string,
    signal: AbortSignal,
  ): Promise<GoalEpochStopResult> {
    if (!isExplicitForceStop(signal) && this.activeGoals.get(threadId)?.managed) {
      const held = await this.parkManagedParticipant(threadId, 'operator_stop')
      return { threadId, goal: held.participant.goal, interruptedTurnId: null, goalCleared: false,
        descendantsContained: 0, appServerTerminated: false }
    }
    return isExplicitForceStop(signal)
      ? this.stopBoundedGoalEpoch(threadId, 'explicit_force_stop')
      : this.suspendBoundedGoalEpoch(threadId, undefined, 'operator_stop')
  }

  private async injectInitialGoalContext(
    threadId: string,
    text: string | null,
    signal?: AbortSignal,
  ): Promise<void> {
    if (text === null) return
    throwIfCancelled(signal, 'before initial Goal context')
    const managed = this.activeGoals.get(threadId)?.managed
    if (managed && managed.custodyId === null) {
      throw new Error('initial managed context requires bound native custody')
    }
    // Native 0.153.4 records and flushes these history items without starting a
    // turn. Drain the mutation reply; do not retry an uncertain append.
    try {
      await this.request('thread/inject_items', {
        threadId,
        ...(managed ? { managedContext: {
          executionId: managed.identity.executionId, custodyId: managed.custodyId,
        } } : {}),
        items: [{
          type: 'message',
          role: 'assistant',
          content: [{ type: 'output_text', text }],
        }],
      })
    } catch (error) {
      // A native rollout flush can fail after history changed. Preserve this
      // uncertainty separately from cancellation after an acknowledged append.
      throw new GoalEpochInitialContextAppendError(error)
    }
    throwIfCancelled(signal, 'initial Goal context reconciliation')
  }

  private validateManagedRequest(request: ManagedParticipantRequest): void {
    requireNonEmpty(request.executionId, 'executionId')
    if (request.mode !== 'goal' && request.mode !== 'turn') throw new Error('invalid managed participant mode')
    validateContinuation(request)
    if (request.allowInternalHelpers !== undefined && typeof request.allowInternalHelpers !== 'boolean') throw new Error('managed internal helper selection must be boolean')
    if (!this.options.onManagedParticipantIdentityMaterialized && !this.options.onGoalEpochIdentityMaterialized) {
      throw new Error('managed participant requires a Host identity-binding callback before activation')
    }
    if (request.nativeAgentRoles?.length) throw new Error('managed participants delegate through the Host, not native agent roles')
    if (request.mode === 'turn') {
      if (!request.initialInput) throw new Error('bounded managed turn requires an explicit initial input')
      requireNonEmpty(request.initialInput.deliveryId, 'initialInput.deliveryId')
      requireNonEmpty(request.initialInput.text, 'initialInput.text')
    } else if (request.initialInput) {
      throw new Error('managed Goal uses objective and initialContextText, not an extra initial turn')
    }
  }

  private managedParticipant(threadId: string): ManagedParticipantRecord {
    const record = this.managedParticipants.get(threadId)
    if (!record) throw new Error('native thread is not a managed participant owned by this boundary')
    return record
  }

  private managedPolicyDigest(request: ValidatedBoundedGoalEpochRequest): string {
    const { managed: _managed, objective: _objective, initialContextText: _initialContextText, ...policy } = request
    return createHash('sha256').update(JSON.stringify({ ...policy,
      continuation: request.managed?.continuation?.retainedGoal ? 'retained_goal' : request.managed?.continuation?.owner,
      allowInternalHelpers: request.managed?.allowInternalHelpers !== false })).digest('hex')
  }

  async startManagedParticipant(request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantIdentity> {
    this.validateManagedRequest(request)
    if (request.continuation?.retainedGoal) throw new Error('retained Goal conversion requires the exact original thread')
    const { threadId } = await this.startParticipant(request, signal, request)
    return { threadId, executionId: request.executionId, mode: request.mode }
  }

  async resumeManagedParticipant(threadId: string, request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantIdentity> {
    this.validateManagedRequest(request)
    if (await this.resumeRetainedManagedRuntime(threadId, request, true, signal)) return { threadId, executionId: request.executionId, mode: request.mode }
    const { threadId: resumed } = await this.resumeParticipant(threadId, request, signal, request)
    return { threadId: resumed, executionId: request.executionId, mode: request.mode }
  }

  async recoverManagedParticipant(threadId: string, request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantState> {
    const fresh = this.freshManagedRecoveryBoundary()
    try { this.validateManagedRequest(request) }
    catch (error) {
      if (fresh && this.freshManagedRecoveryBoundary()) throw new ManagedParticipantRecoveryPreflightError(error, 'request_validation')
      throw error
    }
    if (await this.resumeRetainedManagedRuntime(threadId, request, false, signal)) return this.readManagedParticipantState(threadId, signal)
    await this.resumeParticipant(threadId, request, signal, request, false)
    return this.readManagedParticipantState(threadId, signal)
  }

  private freshManagedRecoveryBoundary(): boolean {
    return !this.participantThreadSubmitted && this.activeGoals.size === 0 && this.managedParticipants.size === 0
      && this.suspendedStates.size === 0 && this.suspendedObjectives.size === 0
      && this.suspensionErrors.size === 0 && this.terminalStates.size === 0
  }

  private async resumeRetainedManagedRuntime(threadId: string, input: ManagedParticipantRequest, activate: boolean, signal?: AbortSignal): Promise<boolean> {
    const runtime = this.activeGoals.get(threadId)
    if (!runtime) return false
    const managed = runtime.managed
    const request = this.validateBoundedGoalEpochRequest(input)
    request.managed = input
    if (!managed || managed.policyDigest !== this.managedPolicyDigest(request) || managed.identity.executionId !== input.executionId || managed.identity.mode !== input.mode ||
        managed.objective !== request.objective || runtime.workspaceRoot !== request.workspaceRoot ||
        runtime.expectedModel !== request.expectedModel || runtime.expectedModelProvider !== request.expectedModelProvider ||
        runtime.reasoningEffort !== request.reasoningEffort ||
        runtime.organicHelperReasoningEffort !== request.organicHelperReasoningEffort ||
        runtime.toolNames.size !== request.dynamicTools.length || request.dynamicTools.some(tool => !runtime.toolNames.has(tool.name))) {
      throw new Error('retained managed execution differs from its original binding')
    }
    if (managed.lifecycle !== 'parking' && managed.lifecycle !== 'suspended') throw new Error('only a retained parked execution can resume in place')
    throwIfCancelled(signal, 'retained managed continuation')
    const current = managedGoalFromReply(await this.request('thread/goal/get', { threadId }, signal))
    if (!matchesManagedGoal(current, threadId, managed.objective, input.mode, input.continuation)) throw new Error('retained managed Goal identity changed')
    if (activate && current?.status === 'complete') throw new Error('completed managed Goal cannot be implicitly reactivated')
    const inactive = deferred<void>()
    managed.inactive = inactive.promise
    managed.signalInactive = () => inactive.resolve(undefined)
    managed.lifecycle = activate ? 'active' : 'parking'
    try {
      const refreshed = await this.bindManagedParticipant(runtime, request, activate ? 'resume' : 'recover')
      throwIfCancelled(signal, 'retained managed binding')
      if (!activate) return true
      runtime.acceptingTools = true
      if (input.mode === 'goal') await this.activateManagedParticipant(runtime, refreshed, current === null)
      else await this.releaseResumedManagedTurn(runtime, refreshed)
      throwIfCancelled(signal, 'retained managed activation reconciliation')
    } catch (error) { return this.retainFailedManagedActivation(runtime, error) }
    // The original native turn and command manager were never replaced. New
    // scientific instructions use separately attributed input, not initial replay.
    return true
  }

  async findMaterializedManagedParticipant(request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantIdentity | null> {
    this.validateManagedRequest(request)
    this.validateBoundedGoalEpochRequest(request)
    // The Host reserves a unique execution workspace before dispatch. Native
    // thread/start has no atomic arbitrary execution-metadata field. Do not
    // pretend a subsequently written name can resolve an uncertain creation.
    const found = await this.findMaterializedGoalEpoch(signal)
    if (!found) return null
    const goal = managedGoalFromReply(await this.request('thread/goal/get', { threadId: found.threadId }, signal))
    if (!matchesManagedGoal(goal, found.threadId, request.objective, request.mode, request.continuation)) {
      throw new Error('materialized native root differs from the dispatched managed execution')
    }
    return { ...found, executionId: request.executionId, mode: request.mode }
  }

  private async activateManagedTurn(runtime: GoalRuntime, input: ManagedParticipantInput): Promise<void> {
    const record = runtime.managed!
    if (record.inputs.has(input.deliveryId)) throw new Error('initial managed input already has a retained outcome; reconcile rather than replay')
    if (record.continuation && (!record.custodyId || record.continuation.retainedGoal)) throw new Error('initial continuation needs original empty thread custody')
    this.assertInferenceAllowed('turn/start', {})
    const pending: ManagedParticipantInputResult = {
      state: 'uncertain', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: null,
      reason: 'native turn/start acknowledgement pending',
    }
    const original = record.unsubmittedInitialTurnSha256
    delete record.unsubmittedInitialTurnSha256
    record.inputs.set(input.deliveryId, { text: input.text, result: pending })
    let reply: unknown
    try {
      reply = extractThreadResult(await this.request('turn/start', {
        threadId: runtime.threadId, clientUserMessageId: input.deliveryId,
        input: [{ type: 'text', text: input.text, text_elements: [] }],
        ...(record.continuation ? { managedContinuation: {
          executionId: record.identity.executionId, custodyId: record.custodyId, afterTurnId: null,
        } } : {}),
      }))
    } catch (error) {
      if (record.continuation && original && managedInputNotSubmitted(error, 'turn/start', true)) {
        record.unsubmittedInitialTurnSha256 = original
        record.inputs.delete(input.deliveryId)
      }
      throw error
    }
    const turnId = extractTurnId(reply)
    if (!turnId) throw new Error('managed turn/start returned no turn identity')
    if (record.continuation) record.lastStartedTurnId ??= turnId
    record.inputs.set(input.deliveryId, { text: input.text, result: {
      ...pending, state: 'accepted', nativeTurnId: turnId, reason: null,
    } })
  }

  private serializeManagedControl<T>(record: ManagedParticipantRecord, operation: () => Promise<T>): Promise<T> {
    const result = record.inputQueue.then(operation, operation)
    record.inputQueue = result.then(() => undefined, () => undefined)
    return result
  }

  private async bindManagedParticipant(runtime: GoalRuntime, request: ValidatedBoundedGoalEpochRequest, activation: 'initial' | 'resume' | 'recover'): Promise<ManagedParticipantRequest> {
    const original = request.managed!
    await this.serializeManagedControl(runtime.managed!, async () => {
      // A bound record retains its exact Session: nativeManagedControl rejects
      // a different non-null custody. Remember cold restoration before binding
      // so a failed bind or restoration cannot make a retry look already complete.
      if (activation !== 'initial' && runtime.managed!.custodyId === null) runtime.managed!.helperRecoveryPending = true
      await this.nativeManagedControl(runtime.managed!, 'bind')
      await this.nativeManagedControl(runtime.managed!, 'hold')
      if (runtime.managed!.helperRecoveryPending && this.nativeHelperPolicy === RH_NATIVE_HELPER_POLICY) {
        // Restore original helper histories under the already-held family gate.
        // In-place resumption keeps its existing family, including admitted work.
        // New Session custody never proves that prior custody closed.
        await this.nativeManagedControl(runtime.managed!, 'recover_helpers')
        runtime.managed!.helperRecoveryPending = false
      }
    })
    // A materialized thread can have no Goal when its original goal/set was
    // rejected. Only this fresh native read under held admission permits the
    // Host to repair that not-yet-created Goal's execution carrier. An existing
    // Goal keeps its exact objective, even during release recovery.
    let nativeGoalState: 'absent' | 'present' | undefined
    if ((activation === 'recover' && original.mode === 'goal') || original.continuation) {
      const goal = managedGoalFromReply(await this.request('thread/goal/get', { threadId: runtime.threadId }))
      if (!matchesManagedGoal(goal, runtime.threadId, request.objective, original.mode, original.continuation)) {
        throw new Error('managed recovery found a different existing Goal')
      }
      runtime.goal = goal
      if (activation === 'recover') nativeGoalState = goal === null ? 'absent' : 'present'
    }
    // Only this freshly created, held Session has never admitted initial input.
    // Resume/recovery cannot infer an empty history from an unavailable page.
    let content: void | ManagedParticipantActivationContent
    runtime.managed!.initialBindingPending = activation === 'initial'
    try {
      content = await this.options.onManagedParticipantIdentityMaterialized?.({
        ...runtime.managed!.identity, workspaceRoot: request.workspaceRoot, activation, objective: request.objective,
        custodyId: runtime.managed!.custodyId!,
        ...(nativeGoalState === undefined ? {} : { nativeGoalState }),
      })
    } finally {
      // Clear before context injection or activation, including a failed callback.
      runtime.managed!.initialBindingPending = false
    }
    if (!content) return original
    if (content.deferInitialActivation) {
      if (activation !== 'initial') throw new Error('Only a new participant can defer its first activation')
      runtime.managed!.lifecycle = 'parking'
      runtime.managed!.signalInactive()
    }
    const objective = content.objective ?? request.objective
    requireNonEmpty(objective, 'managed activation objective')
    if (activation !== 'initial' && objective !== request.objective) {
      if (original.mode !== 'goal' || activation !== 'recover' || nativeGoalState !== 'absent') {
        throw new Error('existing native execution objective cannot be replaced during resume')
      }
      if ((content.initialContextText !== undefined && content.initialContextText !== request.initialContextText)
          || (content.initialInput !== undefined && JSON.stringify(content.initialInput) !== JSON.stringify(original.initialInput))) {
        throw new Error('absent Goal carrier repair cannot replace retained scientific content')
      }
    }
    if (content.initialContextText !== undefined && content.initialContextText !== null && typeof content.initialContextText !== 'string') {
      throw new Error('managed activation context must be text or null')
    }
    const refreshed = { ...original, objective,
      ...(content.initialContextText === undefined ? {} : { initialContextText: content.initialContextText ?? undefined }),
      ...(content.initialInput === undefined ? {} : { initialInput: content.initialInput }),
    }
    this.validateManagedRequest(refreshed)
    request.objective = objective
    if (content.initialContextText !== undefined) request.initialContextText = content.initialContextText
    request.managed = refreshed
    runtime.expectedObjective = objective
    runtime.managed!.objective = objective
    return refreshed
  }

  private async beforeManagedParticipantRelease(managed: ManagedParticipantRecord): Promise<void> {
    if (managed.internalHelperParentThreadId) throw new Error('Only the parent execution can release native helper admission')
    if (managed.lifecycle !== 'active') return
    if (!managed.custodyId) throw new Error('Managed policy delivery has no exact native custody')
    await this.options.onManagedParticipantBeforeRelease?.({ ...managed.identity, custodyId: managed.custodyId })
  }

  private async releaseResumedManagedTurn(runtime: GoalRuntime, request: ManagedParticipantRequest): Promise<void> {
    const managed = runtime.managed!
    await this.beforeManagedParticipantRelease(managed)
    await this.serializeManagedControl(managed, async () => {
      if (managed.lifecycle !== 'active') return
      const original = managed.unsubmittedInitialTurnSha256
      if (original) {
        const held = await this.readManagedParticipantState(runtime.threadId)
        if (original !== managedInitialTurnDigest(request.initialInput!) || this.managedExecutionRemains(held) ||
            held.goal !== null || runtime.activeTurnId !== null || held.activeTurnId !== null || held.latestTurn !== null ||
            held.commands.length || held.internalHelpers?.length || held.control?.commandSequence !== 0 ||
            held.control.blockedTools !== 0 || held.control.waitingInference !== 0 || held.control.unsupportedReason ||
            managed.inputs.has(request.initialInput!.deliveryId)) {
          throw new Error('Original unsubmitted assignment differs from the held native turn history')
        }
        if (managed.lifecycle !== 'active') return
      }
      if ((await this.releaseManagedControl(managed)).held) return
      if (original) await this.activateManagedTurn(runtime, request.initialInput!)
      runtime.acceptingTools = true
    })
  }

  private async activateManagedParticipant(runtime: GoalRuntime, request: ManagedParticipantRequest, newGoal: boolean): Promise<boolean> {
    // The callback uses canonical input's own queue. Do not invoke it from inside
    // that queue, or a retained policy append would deadlock its own release.
    await this.beforeManagedParticipantRelease(runtime.managed!)
    return this.serializeManagedControl(runtime.managed!, async () => {
      // Parking may win after identity binding or context injection. A materialized
      // execution is still returned to its owner, without starting cognition.
      if (runtime.managed!.lifecycle !== 'active') return false
      if ((await this.releaseManagedControl(runtime.managed!)).held) return false
      if (request.mode === 'turn') {
        await this.activateManagedTurn(runtime, request.initialInput!)
      } else {
        const goal = coerceThreadGoal(extractThreadResult(await this.request('thread/goal/set', {
          threadId: runtime.threadId, status: 'active', ...(newGoal ? { objective: request.objective } : {}),
        })).goal)
        if (goal.threadId !== runtime.threadId || goal.objective !== request.objective || goal.status !== 'active') {
          throw new Error('managed activation did not preserve its exact Goal')
        }
        this.observeGoalStatus(runtime, goal, 'host_issued_mutation', 'thread/goal/set', null)
      }
      return true
    })
  }

  private notifyManagedHelperInputOpportunity(binding: ThreadBinding, turnId: string): void {
    const child = binding.descendant, parent = binding.runtime.managed
    if (!binding.runtime.stopping && parent?.lifecycle === 'active' && child?.activeTurnId === turnId
        && child.status === 'active' && this.nativeHelperPolicy === RH_NATIVE_HELPER_POLICY) {
      this.options.onManagedHelperInputOpportunity?.({ executionId: parent.identity.executionId, rootThreadId: binding.rootThreadId,
        threadId: child.threadId, parentThreadId: child.parentThreadId, turnId })
    }
  }

  private notifyManagedInputOpportunity(runtime: GoalRuntime): void {
    if (!runtime.managed || runtime.managed.lifecycle !== 'active') return
    const identity = { ...runtime.managed.identity }
    // Never await Host reconciliation on the native notification admission lane.
    void Promise.resolve().then(() => this.options.onParticipantInputOpportunity?.(identity))
      .catch((error) => this.logger.warn('managed input opportunity callback failed', { error: String(error) }))
  }

  private observeManagedCommand(record: ManagedParticipantRecord, turnId: unknown, item: any, origin?: 'nativeCompletion' | 'historyPage'): void {
    if (item?.type !== 'commandExecution' || typeof item.id !== 'string' || typeof turnId !== 'string') return
    const prior = record.commands.get(item.id)
    if (origin === 'historyPage' && record.currentSessionHistoryOnly && !record.closedCommands.has(item.id)) return
    // Projected history can cross Session and release boundaries. Only a native
    // completion from this bound producer (which runs under never-approval)
    // establishes the pre-exec refusal here.
    const producer = this.options.goalPolicy?.nativeExecutableSha256
    const refusedBeforeExec = origin === 'nativeCompletion' && record.custodyId !== null && process.platform === 'linux' &&
      ((this.options.goalPolicy?.nativeStartupRefusalQualified === true && isNativePreExecStartupRefusal(item)) ||
        (producer === NATIVE_PRE_EXEC_STARTUP_REFUSAL_EXECUTABLE_SHA256 && isNativePreExecStartupRefusal(item)) ||
        isQualifiedNativeArgumentListStartupRefusal(producer, item) ||
        isQualifiedNativeNulStartupRefusal(this.options.goalPolicy?.expectedCliVersion, producer, item) ||
        (producer === NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256 && isNativeMissingPathStartupRefusal(item)))
    const previouslyFailedWithoutProcess = prior?.processId === null && prior.status === 'failed' && prior.descendantStatus === 'settled'
    const differentProcess = prior && typeof item.processId === 'string' &&
      ((prior.processId !== null && prior.processId !== item.processId) || previouslyFailedWithoutProcess)
    if (prior && (prior.turnId !== turnId || differentProcess || (refusedBeforeExec && prior.processId !== null))) {
      record.commandCoverage = 'recovered_partial'
      throw new Error('native command observation contradicts its original identity')
    }
    const projectedStartup = origin === 'historyPage' && item.source === 'unifiedExecStartup'
      && item.status === 'failed' && item.exitCode === -1 && typeof item.processId === 'string' && item.processId.length > 0
    if (record.closedCommands.has(item.id)) {
      const qualifiedProjection = projectedStartup && prior && item.processId === prior.processId && hasQualifiedCanonicalStartupFailure(prior)
      if (typeof item.exitCode === 'number' && prior?.exitCode !== null && item.exitCode !== prior?.exitCode && !qualifiedProjection) {
        record.commandCoverage = 'recovered_partial'
        throw new Error('native command history contradicts its closed custody')
      }
      return // Historical observations cannot recreate a closed Session process.
    }
    if (prior && ['completed', 'failed', 'declined'].includes(prior.status) &&
        !['completed', 'failed', 'declined'].includes(item.status)) return
    const command: ManagedParticipantCommand = {
      itemId: item.id, turnId, processId: typeof item.processId === 'string' ? item.processId : prior?.processId ?? null,
      status: typeof item.status === 'string' ? item.status : 'unknown',
      exitCode: typeof item.exitCode === 'number' ? item.exitCode : null,
      descendantStatus: refusedBeforeExec ? 'settled' : prior?.descendantStatus ?? 'unestablished',
    }
    if (origin === 'historyPage') this.beforeHistoryPage.set(command,
      prior && this.beforeHistoryPage.has(prior) ? this.beforeHistoryPage.get(prior)! : prior ?? null)
    if (projectedStartup) this.projectedStartupFailures.add(command)
    record.commands.set(item.id, command)
  }

  restoreClosedManagedCustody(threadId: string, proofs: readonly ManagedParticipantClosedCustody[], priorCustodyId?: string | null): void {
    const managed = this.managedParticipant(threadId)
    if (managed.custodyId === null) throw new Error('closed command custody restoration requires the new bound Session')
    if (priorCustodyId != null && (typeof priorCustodyId !== 'string' || !priorCustodyId || priorCustodyId === managed.custodyId ||
        !proofs.some(proof => proof.custodyId === priorCustodyId && (proof.finalCommandSequence !== null || isManagedParticipantLostSession(proof))))) {
      throw new Error('complete historical custody requires the immediately preceding closed Session and its actual final cut')
    }
    const previous = proofs.find(proof => proof.custodyId === priorCustodyId)
    const restoreInitial = previous !== undefined && !managed.acknowledgedClosedCustodies?.has(previous.custodyId)
    const additions = new Map<string, { custodyId: string; command: ManagedParticipantCommand }>()
    const losses = new Map<string, string>()
    for (const proof of proofs) {
      if (Object.hasOwn(proof, 'lostSession')) {
        if (!isManagedParticipantLostSession(proof) || proof.custodyId === managed.custodyId
          || proofs.some(other => other !== proof && other.custodyId === proof.custodyId)
          || (managed.lostSessions?.has(proof.custodyId) && managed.lostSessions.get(proof.custodyId) !== proof.lostSession!.evidenceSha256)
          || (managed.acknowledgedClosedCustodies?.has(proof.custodyId) && !managed.lostSessions?.has(proof.custodyId))) {
          throw new Error('Physical Session exit conflicts with its original closed custody')
        }
        losses.set(proof.custodyId, proof.lostSession!.evidenceSha256)
      } else if (managed.lostSessions?.has(proof.custodyId)) throw new Error('Physical Session exit cannot establish a historical command frontier')
      if (proof.executionId !== managed.identity.executionId || proof.nativeThreadId !== threadId ||
          typeof proof.custodyId !== 'string' || !proof.custodyId || (proof.custodyId === managed.custodyId && !managed.internalHelperClosed) ||
          typeof proof.closedAt !== 'string' || !Number.isFinite(Date.parse(proof.closedAt)) || !Array.isArray(proof.commands) ||
          !(proof.finalCommandSequence === null || (Number.isSafeInteger(proof.finalCommandSequence) && proof.finalCommandSequence >= 0))) {
        throw new Error('closed command custody has an invalid original execution or Session binding')
      }
      if (proof.unsubmittedInitialTurnSha256 !== undefined && (managed.identity.mode !== 'turn' || managed.internalHelperParentThreadId || managed.continuation?.retainedGoal ||
          !/^[a-f0-9]{64}$/.test(proof.unsubmittedInitialTurnSha256) || proof.finalCommandSequence !== 0 || proof.commands.length !== 0)) {
        throw new Error('Invalid closed custody for a never-submitted initial turn')
      }
      for (const command of proof.commands) {
        if (!command || typeof command.itemId !== 'string' || !command.itemId || typeof command.turnId !== 'string' || !command.turnId ||
            !(command.processId === null || (typeof command.processId === 'string' && command.processId !== '')) ||
            !(command.exitCode === null || Number.isSafeInteger(command.exitCode)) ||
            (Object.hasOwn(command, 'canonicalStartupFailureSha256') && !hasQualifiedCanonicalStartupFailure(command)) ||
            !['settled', 'unestablished'].includes(command.descendantStatus) ||
            !((command.status === 'declined' && command.processId === null) || (['completed', 'failed'].includes(command.status) && command.descendantStatus === 'settled'))) {
          throw new Error('closed custody cannot restore live or unestablished command execution')
        }
        const previous = additions.get(command.itemId) ?? managed.closedCommands.get(command.itemId)
        if (previous && (previous.custodyId !== proof.custodyId ||
            (['itemId', 'turnId', 'processId', 'status', 'exitCode', 'descendantStatus', 'canonicalStartupFailureSha256'] as const).some(field => previous.command[field] !== command[field]))) {
          throw new Error('closed command custody has conflicting original source facts')
        }
        const observed = managed.commands.get(command.itemId)
        const qualifiedProjection = observed && this.projectedStartupFailures.has(observed)
          && observed.processId === command.processId && hasQualifiedCanonicalStartupFailure(command)
        if (observed && (observed.turnId !== command.turnId ||
            (observed.processId !== null && observed.processId !== command.processId) ||
            !['completed', 'failed', 'declined'].includes(observed.status) ||
            (observed.exitCode !== null && command.exitCode !== null && observed.exitCode !== command.exitCode && !qualifiedProjection))) {
          throw new Error('closed custody contradicts a retained command observation')
        }
        additions.set(command.itemId, { custodyId: proof.custodyId, command: structuredClone(command) })
      }
      if (proof.custodyId === managed.custodyId && proof.finalCommandSequence !== null) {
        if (managed.helperFinalCommandSequence !== undefined && proof.finalCommandSequence !== managed.helperFinalCommandSequence) {
          throw new Error('Retired helper original commands differ from the native final cut')
        }
        managed.commandSequence = proof.finalCommandSequence
        managed.commandCoverage = 'closed_custody'
      }
    }
    const acknowledged = managed.acknowledgedClosedCustodies ??= new Set<string>()
    for (const proof of proofs) {
      acknowledged.add(proof.custodyId)
      if (managed.continuation && proof.finalCommandSequence !== null) {
        (managed.closedSamplingCustodies ??= new Set()).add(proof.custodyId)
      }
    }
    if (losses.size) {
      for (const [id, digest] of losses) (managed.lostSessions ??= new Map()).set(id, digest)
      for (const member of this.managedParticipants.values()) {
        if (member !== managed && (managed.internalHelperParentThreadId || member.identity.executionId !== managed.identity.executionId)) continue
        member.currentSessionHistoryOnly = true
        for (const [id, command] of member.commands) {
          const previousOwner = this.beforeHistoryPage.get(command)
          if (previousOwner === null) member.commands.delete(id)
          else if (previousOwner) member.commands.set(id, previousOwner)
        }
      }
    }
    for (const [id, value] of additions) {
      managed.closedCommands.set(id, value)
      managed.commands.set(id, value.command)
    }
    if (restoreInitial && previous.unsubmittedInitialTurnSha256) managed.unsubmittedInitialTurnSha256 = previous.unsubmittedInitialTurnSha256
    if (priorCustodyId != null) managed.commandCoverage = managed.currentSessionHistoryOnly ? 'connection_lifetime' : 'closed_custody'
  }

  async listManagedParticipantItems(threadId: string, input: ManagedParticipantItemPageRequest = {}, signal?: AbortSignal): Promise<ManagedParticipantItemPage> {
    const record = this.managedParticipant(threadId)
    return this.readManagedItemPage(threadId, input, signal, record)
  }

  async listRetainedParticipantItems(threadId: string, request: ManagedParticipantRequest, input: ManagedParticipantItemPageRequest = {}, signal?: AbortSignal): Promise<ManagedParticipantItemPage> {
    await this.assertRetainedParticipantIdentity(threadId, request, signal)
    return this.readManagedItemPage(threadId, input, signal)
  }

  async listRetainedInternalHelperItems(rootThreadId: string, threadId: string, request: ManagedParticipantRequest,
    input: ManagedParticipantItemPageRequest = {}, signal?: AbortSignal): Promise<ManagedParticipantItemPage> {
    await this.assertRetainedParticipantIdentity(rootThreadId, request, signal)
    await this.assertRetainedHelperLineage(rootThreadId, threadId, signal)
    return this.readManagedItemPage(threadId, input, signal)
  }

  private async assertRetainedHelperLineage(rootThreadId: string, threadId: string, signal?: AbortSignal): Promise<void> {
    const seen = new Set<string>()
    let current = requireNonEmpty(threadId, 'helper threadId')
    for (let depth = 0; depth < GOAL_DELEGATION_MAX_DEPTH; depth += 1) {
      if (current === rootThreadId || seen.has(current)) throw new Error('retained helper lineage is cyclic or not a child')
      seen.add(current)
      const thread = extractThreadResult(await this.request('thread/read', { threadId: current, includeTurns: false }, signal, 'retained helper identity')).thread
      const originalParent = thread?.source?.subAgent?.thread_spawn?.parent_thread_id
      if (thread?.id !== current || typeof thread.parentThreadId !== 'string' || !thread.parentThreadId
          || (originalParent !== undefined && originalParent !== thread.parentThreadId)
          || typeof thread.cwd !== 'string' || path.resolve(thread.cwd) !== path.resolve(this.workspaceRoot)) {
        throw new Error('retained helper differs from its original native lineage or execution workspace')
      }
      if (thread.parentThreadId === rootThreadId) return
      current = thread.parentThreadId
    }
    throw new Error('retained helper does not belong to this parent execution')
  }

  /** Cold, metadata-only lookup in the exact managed root or its retained helper. */
  async readRetainedParticipantTurnStatus(rootThreadId: string, threadId: string, request: ManagedParticipantRequest,
    turnId: string, signal?: AbortSignal): Promise<ManagedParticipantTurnStatus | null> {
    requireNonEmpty(turnId, 'turnId')
    await this.assertRetainedParticipantIdentity(rootThreadId, request, signal)
    if (threadId !== rootThreadId) await this.assertRetainedHelperLineage(rootThreadId, threadId, signal)
    const seen = new Set<string>()
    let cursor: string | null = null
    do {
      const page = extractResult(await this.request('thread/turns/list', {
        threadId, itemsView: 'notLoaded', limit: 100, sortDirection: 'desc', ...(cursor ? { cursor } : {}),
      }, signal, 'retained turn metadata'))
      if (!Array.isArray(page?.data) || !(page.nextCursor === null || (typeof page.nextCursor === 'string' && page.nextCursor))) {
        throw new Error('native turn metadata page has an invalid envelope')
      }
      for (const turn of page.data) {
        if (typeof turn?.id !== 'string' || turn.itemsView !== 'notLoaded' || !Array.isArray(turn.items) || turn.items.length ||
            !['completed', 'interrupted', 'failed', 'inProgress'].includes(turn.status)) {
          throw new Error('native turn metadata response does not establish a turn status')
        }
        if (turn.id === turnId) return turn.status
      }
      cursor = page.nextCursor
      if (cursor && seen.has(cursor)) throw new Error('native turn metadata cursor did not advance')
      if (cursor) seen.add(cursor)
    } while (cursor)
    return null
  }

  private async readRetainedParticipantThread(threadId: string, request: ManagedParticipantRequest, signal?: AbortSignal) {
    requireNonEmpty(threadId, 'threadId')
    requireNonEmpty(request.executionId, 'executionId')
    if (request.mode !== 'goal' && request.mode !== 'turn') throw new Error('invalid retained participant mode')
    validateContinuation(request)
    await this.ensureReady(signal)
    const thread = extractThreadResult(await this.request('thread/read', { threadId, includeTurns: false }, signal, 'retained participant identity')).thread
    if (thread?.id !== threadId || thread.parentThreadId !== null || thread.ephemeral !== false ||
        typeof thread.cwd !== 'string' || path.resolve(thread.cwd) !== path.resolve(this.workspaceRoot)) {
      throw new Error('retained participant differs from its exact execution workspace or original native root')
    }
    return thread
  }

  private async assertRetainedParticipantIdentity(threadId: string, request: ManagedParticipantRequest, signal?: AbortSignal): Promise<void> {
    await this.readRetainedParticipantThread(threadId, request, signal)
    const goal = managedGoalFromReply(await this.request('thread/goal/get', { threadId }, signal, 'retained participant identity'))
    if (!matchesManagedGoal(goal, threadId, request.objective, request.mode, request.continuation)) {
      throw new Error('retained participant Goal differs from its execution binding')
    }
  }

  /** The Host owns the original stopped execution, its closed custody and the authorized old/new pair. */
  async reconcileStoppedParticipantGoalObjective(threadId: string, original: ManagedParticipantRequest, replacement: string, signal?: AbortSignal): Promise<ThreadGoal> {
    if (!this.freshManagedRecoveryBoundary() || original.mode !== 'goal' || replacement === original.objective ||
        requireNonEmpty(replacement, 'replacement Goal objective') !== replacement || Array.from(replacement).length > 4000) {
      throw new Error('Goal correction requires a fresh boundary and an exact bounded replacement')
    }
    const thread = await this.readRetainedParticipantThread(threadId, original, signal)
    if (thread.status?.type !== 'notLoaded') throw new Error('Goal correction requires the original unloaded native thread')
    const read = async () => coerceThreadGoal(extractThreadResult(await this.request('thread/goal/get', { threadId })).goal)
    const before = await read()
    if (before.threadId !== threadId || before.status !== 'paused' ||
        !(before.tokenBudget === null || Number.isSafeInteger(before.tokenBudget)) ||
        (before.objective !== original.objective && before.objective !== replacement)) {
      throw new Error('Goal correction differs from the exact paused predecessor or its authorized result')
    }
    if (before.objective === replacement) return before
    throwIfCancelled(signal, 'before paused Goal correction')
    // The native Goal service updates the existing goal_id. Omit tokenBudget.
    // Even a lost RPC reply is resolved from the original owner's state.
    let mutationError: unknown
    try { await this.request('thread/goal/set', { threadId, objective: replacement, status: 'paused', origin: 'automatic' }) }
    catch (error) { mutationError = error }
    const after = await read()
    if (after.threadId !== before.threadId || after.objective !== replacement || after.status !== before.status ||
        after.createdAt !== before.createdAt || after.tokenBudget !== before.tokenBudget ||
        after.tokensUsed !== before.tokensUsed || after.timeUsedSeconds !== before.timeUsedSeconds) {
      throw new Error('Paused Goal correction did not preserve the original Goal and its accounting', { cause: mutationError })
    }
    return after
  }

  private async readManagedItemPage(threadId: string, input: ManagedParticipantItemPageRequest, signal?: AbortSignal, record?: ManagedParticipantRecord): Promise<ManagedParticipantItemPage> {
    if (input.limit !== undefined && (!Number.isInteger(input.limit) || input.limit <= 0)) throw new Error('history limit must be a positive integer')
    if (input.sortDirection !== undefined && !['asc', 'desc'].includes(input.sortDirection)) throw new Error('invalid history sort direction')
    await this.ensureReady(signal)
    const result = extractResult(await this.request('thread/items/list', {
      threadId,
      ...(input.cursor == null ? {} : { cursor: input.cursor }),
      ...(input.turnId === undefined ? {} : { turnId: input.turnId }),
      ...(input.limit === undefined ? {} : { limit: input.limit }),
      ...(input.sortDirection === undefined ? {} : { sortDirection: input.sortDirection }),
    }, signal, 'managed participant history'))
    if (!Array.isArray(result?.data) || result.data.some((entry: any) =>
      typeof entry?.turnId !== 'string' || !entry.item || typeof entry.item !== 'object') ||
      !(result.nextCursor == null || typeof result.nextCursor === 'string') ||
      !(result.backwardsCursor == null || typeof result.backwardsCursor === 'string')) {
      throw new Error('native managed history response has an invalid page')
    }
    if (record) for (const entry of result.data) this.observeManagedCommand(record, entry.turnId, entry.item, 'historyPage')
    // Projected history can omit or delay original command registrations. Its
    // final page cannot establish Session execution coverage or a safe stop.
    return { data: result.data, nextCursor: result.nextCursor ?? null, backwardsCursor: result.backwardsCursor ?? null }
  }

  async readCapacity(signal?: AbortSignal, options?: { liveAllowance: true }): Promise<ManagedCapacityObservation> {
    // Monitoring may use an existing native transport only. request() rejects
    // closed transports without starting/restarting a participant process.
    if (!options?.liveAllowance) await this.ensureReady(signal)
    let signedInEmail: string | null = null
    if (options?.liveAllowance) {
      const identity = extractResult(await this.request('account/read', { refreshToken: false }, signal, 'managed account identity'))
      if (identity?.account?.type === 'chatgpt' && typeof identity.account.email === 'string') signedInEmail = identity.account.email
    }
    const params = options?.liveAllowance ? { excludeResetCreditDetails: true } : {}
    const reply = await this.request('account/rateLimits/read', params, signal, 'managed account capacity')
    const observed = projectManagedCapacity(extractResult(reply), new Date().toISOString())
    return options?.liveAllowance ? { ...observed, signedInEmail } : observed
  }

  private async nativeManagedControl(managed: ManagedParticipantRecord, action: 'bind' | 'hold' | 'release' | 'read' | 'recover_helpers', signal?: AbortSignal): Promise<ManagedParticipantControl> {
    const reply = await this.request('thread/managed/control', {
      threadId: managed.identity.threadId, executionId: managed.identity.executionId, action,
    }, signal, 'managed participant control')
    return this.acceptManagedControl(managed, action, reply)
  }

  /** A retired helper may get another Session on the same native thread.
   * Never rebind an already admitted effect or carry an old Session's tool
   * across that change. The native child must own this exact open RPC. */
  private async reopenedHelperCall(call: DynamicToolCall, context: GoalEpochOperationContext,
    root: ManagedParticipantRecord, child: ManagedParticipantRecord): Promise<string | DynamicToolCallResult> {
    const closed = context.helperCustodyId
    const refuse = (reason: string) => undeliveredManagedHelperTool(call, reason)
    if (!closed || !child.acknowledgedClosedCustodies?.has(closed) || !context.rootCustodyId ||
        child.identity.executionId !== root.identity.executionId || child.internalHelperParentThreadId !== context.parentThreadId)
      return refuse('helper_session_ended')
    // Observe the caller before refreshing the family. A late call must not
    // replace a closed binding merely by triggering a membership census.
    const signal = context.signal
    let current: ManagedParticipantControl
    try {
      const reply = await this.request('thread/managed/control', {
        threadId: call.threadId, executionId: root.identity.executionId, action: 'read',
      }, signal, 'reopened helper admission')
      current = this.validatedManagedControl(root.identity.executionId, reply)
    }
    catch (error) {
      if (error instanceof GoalEpochSharedAuthorityLossError || error instanceof GoalEpochMissionConsistencyError) throw error
      return refuse('helper_membership_unavailable')
    }
    if (current.held) return refuse('participant_held_before_dispatch')
    if (current.unsupportedReason || current.custodyId === closed ||
        child.acknowledgedClosedCustodies.has(current.custodyId) ||
        !current.admittedToolCalls.some(item => item.turnId === call.turnId && item.callId === call.callId
          && item.handler === 'dynamic' && item.toolName === call.tool)) return refuse('helper_session_ended')
    if (signal.aborted) return refuse('helper_no_longer_active')
    const family = await this.helperMembership(context.rootThreadId, signal,
      { threadId: call.threadId, parentThreadId: context.parentThreadId, custodyId: current.custodyId })
    if (!family || family.unsupportedReason) return refuse('helper_membership_unavailable')
    if (family.held) return refuse('participant_held_before_dispatch')
    const member = family.helperMembers?.find(m => m.threadId === call.threadId)
    if (!member || member.closed || member.custodyId !== current.custodyId || member.parentThreadId !== context.parentThreadId ||
        family.custodyId !== context.rootCustodyId || family.executionId !== root.identity.executionId ||
        child.internalHelperClosed || child.custodyId !== member.custodyId || child.acknowledgedClosedCustodies.has(member.custodyId))
      return refuse('helper_session_ended')
    return member.custodyId
  }

  /** One root-owned membership snapshot. Positive protocol or custody
   * conflicts still throw; a missing reply grants no authority. */
  async readManagedHelperMembership(threadId: string, signal: AbortSignal): Promise<ManagedParticipantControl | null> {
    return this.helperMembership(threadId, signal)
  }

  private async helperMembership(threadId: string, signal: AbortSignal,
    reopening?: { threadId: string; parentThreadId: string | null; custodyId: string }): Promise<ManagedParticipantControl | null> {
    const root = this.managedParticipant(threadId)
    if (root.internalHelperParentThreadId) throw new Error('helper membership requires its managed root')
    let reply: unknown
    try {
      reply = await this.request('thread/managed/control', { threadId, executionId: root.identity.executionId, action: 'read' },
        signal, 'helper tool membership')
    } catch (error) {
      if (error instanceof GoalEpochSharedAuthorityLossError || error instanceof GoalEpochMissionConsistencyError) throw error
      if (error instanceof JsonRpcResponseError && error.jsonRpcCode === -32600 &&
          (error.message === 'managed execution identity does not match' || error.message === 'participant is not bound to managed execution')) {
        throw new GoalEpochSharedAuthorityLossError('Native root no longer belongs to its managed execution', { cause: error })
      }
      return null
    }
    const observed = extractResult(reply)
    if ((observed?.executionId && observed.executionId !== root.identity.executionId) ||
        (observed?.custodyId && observed.custodyId !== root.custodyId)) {
      throw new GoalEpochSharedAuthorityLossError('Native root no longer belongs to its managed execution or Session')
    }
    if (!observed?.executionId || !observed.custodyId || observed.helpersCoverage !== 'current_family_incarnation' ||
        !Array.isArray(observed.helperMembers) || observed.helperGeneration === undefined) return null
    if (reopening) {
      // acceptManagedControl updates the local membership. A mismatch on the
      // first call must not prime that cache for an unverified later call.
      const snapshot = this.validatedManagedControl(root.identity.executionId, reply)
      const caller = snapshot.helperMembers?.find(m => m?.threadId === reopening.threadId)
      if (snapshot.held || snapshot.unsupportedReason) return snapshot
      if (signal.aborted || !caller || caller.closed || caller.parentThreadId !== reopening.parentThreadId ||
          caller.custodyId !== reopening.custodyId) return null
    }
    return this.acceptManagedControl(root, 'read', reply)
  }

  private validatedManagedControl(executionId: string, reply: unknown): ManagedParticipantControl {
    const result = extractResult(reply)
    if (result?.samplingFailure !== undefined) validateManagedSamplingFailure(result.samplingFailure)
    if (result?.managedContinuation !== undefined && result.managedContinuation !== 'compare_and_start_v1') {
      throw new Error('unknown native managed continuation capability')
    }
    if (result?.executionId !== executionId || typeof result.custodyId !== 'string' || result.custodyId === '' || typeof result.held !== 'boolean' ||
        !(result.unsupportedReason == null || typeof result.unsupportedReason === 'string') ||
        !(result.helperRetirementEligible === undefined || typeof result.helperRetirementEligible === 'boolean') ||
        ['commandSequence', 'admittedTools', 'activeInference', 'activeOwnerOperations', 'blockedTools', 'waitingInference'].some(field =>
          !Number.isSafeInteger(result[field]) || result[field] < 0)) {
      throw new Error('native managed control returned an invalid execution or admission state')
    }
    if (!Array.isArray(result.admittedToolCalls) || result.admittedToolCalls.length !== result.admittedTools ||
        result.admittedToolCalls.some((call: any) => typeof call?.turnId !== 'string' || !call.turnId ||
          typeof call.callId !== 'string' || !call.callId || typeof call.toolName !== 'string' || !call.toolName ||
          !['other', 'dynamic', 'code_mode_execute', 'code_mode_wait'].includes(call.handler) ||
          ['sourceCellId', 'sourceRuntimeToolCallId', 'cellId'].some(field => !(call[field] == null || (typeof call[field] === 'string' && call[field] !== ''))) ||
          !(call.terminatesCell == null || typeof call.terminatesCell === 'boolean'))) {
      throw new Error('native managed control returned invalid admitted call identities')
    }
    if (!Array.isArray(result.unresolvedCodeModeExecutions) ||
        result.unresolvedCodeModeExecutions.some((cell: any) => typeof cell?.turnId !== 'string' || !cell.turnId ||
          typeof cell.callId !== 'string' || !cell.callId ||
          !(cell.cellId === null || (typeof cell.cellId === 'string' && cell.cellId !== ''))) ||
        new Set(result.unresolvedCodeModeExecutions.map((cell: any) => JSON.stringify([cell.turnId, cell.callId]))).size !== result.unresolvedCodeModeExecutions.length) {
      throw new Error('native managed control returned invalid code-mode execution custody')
    }
    return result as ManagedParticipantControl
  }

  private acceptManagedControl(managed: ManagedParticipantRecord, action: 'bind' | 'hold' | 'release' | 'read' | 'recover_helpers', reply: unknown): ManagedParticipantControl {
    const result = this.validatedManagedControl(managed.identity.executionId, reply)
    if (managed.custodyId !== null && result.custodyId !== managed.custodyId) throw new Error('native managed Session custody changed')
    if (action === 'bind') managed.custodyId = result.custodyId
    else if (managed.custodyId === null) throw new Error('native managed Session has not been bound')
    if ((action === 'hold' && !result.held) || (action === 'release' && result.held)) throw new Error('native managed control did not apply its requested state')
    if (!managed.internalHelperParentThreadId && this.nativeHelperPolicy === RH_NATIVE_HELPER_POLICY) {
      if (result.helpersCoverage !== 'current_family_incarnation' || result.helperGeneration === undefined || !Number.isSafeInteger(result.helperGeneration)
          || result.helperGeneration < 0 || !Array.isArray(result.helperMembers)
          || [result.familyAdmittedTools, result.familyActiveInference, result.familyWaitingInference, result.familyActiveOwnerOperations]
            .some(value => value === undefined || !Number.isSafeInteger(value) || value < 0)) {
        throw new Error('native managed helper family custody is incomplete')
      }
      this.reconcileManagedHelperMembers(managed, result.helperMembers)
    }
    return result
  }

  private reconcileManagedHelperMembers(root: ManagedParticipantRecord, members: ManagedParticipantControl['helperMembers']): void {
    const runtime = this.activeGoals.get(root.identity.threadId)
    if (!runtime || runtime.managed !== root || !members) throw new Error('native helper family has no exact root custody')
    const pending = new Map<string, NonNullable<ManagedParticipantControl['helperMembers']>[number]>()
    for (const member of members) {
      if (!member || [member.threadId, member.parentThreadId, member.custodyId].some(value => typeof value !== 'string' || !value)
          || member.threadId === root.identity.threadId || member.threadId === member.parentThreadId || pending.has(member.threadId)
          || (member.closed !== undefined && typeof member.closed !== 'boolean')
          || (member.retirementOperationId !== undefined && (typeof member.retirementOperationId !== 'string' || !member.retirementOperationId || member.closed !== true))
          || (member.finalCommandSequence !== undefined && (!Number.isSafeInteger(member.finalCommandSequence) || member.finalCommandSequence < 0 || member.closed !== true))) {
        throw new Error('native helper family has invalid or duplicate member identity')
      }
      pending.set(member.threadId, member)
    }
    const known = new Set([root.identity.threadId])
    while (pending.size > 0) {
      let advanced = false
      for (const [threadId, member] of pending) {
        if (!known.has(member.parentThreadId)) continue
        const child = this.registerDescendant(threadId, member.parentThreadId)
        if (!child?.descendant || child.rootThreadId !== root.identity.threadId) throw new Error('native helper changed its owning execution')
        const retained = this.managedParticipants.get(threadId)
        if (retained && (retained.internalHelperParentThreadId !== member.parentThreadId
            || retained.identity.executionId !== root.identity.executionId)) throw new Error('native helper changed original Session custody')
        if (retained && retained.custodyId !== member.custodyId) {
          if (!retained.internalHelperClosed || !retained.custodyId || !retained.acknowledgedClosedCustodies?.has(retained.custodyId)) {
            throw new Error('native helper reopened before its original custody was retained closed')
          }
          retained.custodyId = member.custodyId
          retained.commandSequence = 0
          retained.commandCoverage = retained.currentSessionHistoryOnly ? 'connection_lifetime' : 'closed_custody'
          retained.inputs.clear()
          retained.retainedClosedState = undefined
          retained.helperRetirementOperationId = undefined
          retained.helperFinalCommandSequence = undefined
        }
        if (!retained) this.managedParticipants.set(threadId, {
          internalHelperParentThreadId: member.parentThreadId, policyDigest: root.policyDigest,
          currentSessionHistoryOnly: root.currentSessionHistoryOnly,
          custodyId: member.custodyId, initialBindingPending: false, helperRecoveryPending: false,
          identity: { threadId, executionId: root.identity.executionId, mode: 'turn' },
          objective: '', lifecycle: member.closed ? 'retired' : root.lifecycle,
          internalHelperClosed: member.closed === true, helperRetirementOperationId: member.retirementOperationId,
          commandCoverage: member.closed ? 'recovered_partial' : 'connection_lifetime',
          commands: new Map(), commandSequence: 0, closedCommands: new Map(), pendingOwnerCalls: new Set(),
          inputQueue: Promise.resolve(), inputs: new Map(), inactive: root.inactive, signalInactive: () => {},
        })
        else {
          retained.internalHelperClosed = member.closed === true
          retained.helperRetirementOperationId = member.retirementOperationId
          retained.lifecycle = member.closed ? 'retired' : root.lifecycle
        }
        if (member.closed) {
          this.managedParticipants.get(threadId)!.helperFinalCommandSequence = member.finalCommandSequence
          this.managedParticipants.get(threadId)!.commandSequence = member.finalCommandSequence ?? this.managedParticipants.get(threadId)!.commandSequence
          child.descendant.status = 'complete'
          child.descendant.activeTurnId = null
        }
        known.add(threadId)
        pending.delete(threadId)
        advanced = true
      }
      if (!advanced) throw new Error('native helper family has an unresolved parent or lineage cycle')
    }
    for (const [threadId, member] of this.managedParticipants) {
      if (member.internalHelperParentThreadId && member.identity.executionId === root.identity.executionId && !known.has(threadId)) {
        throw new Error('native helper disappeared from its original family custody')
      }
    }
  }

  holdManagedParticipant(threadId: string): Promise<ManagedParticipantControl> {
    const managed = this.managedParticipant(threadId)
    managed.pendingHolds = (managed.pendingHolds ?? 0) + 1
    return this.serializeManagedControl(managed, async () => {
      try { return await this.nativeManagedControl(managed, 'hold') }
      finally { managed.pendingHolds = managed.pendingHolds! - 1 }
    })
  }

  private async checkContinuationGoal(managed: ManagedParticipantRecord): Promise<void> {
    const { threadId, mode } = managed.identity
    const goal = managedGoalFromReply(await this.request('thread/goal/get', { threadId }))
    if (!matchesManagedGoal(goal, threadId, managed.objective, mode, managed.continuation)) {
      throw new Error('Apeiros continuation differs from the original native Goal state')
    }
  }

  /** Called inside the native control queue. A pause crossing a sent release
   * reholds that same Session before a new Goal or bounded turn can start. */
  private async releaseManagedControl(managed: ManagedParticipantRecord): Promise<ManagedParticipantControl> {
    if (managed.continuation) {
      // The Host may have delivered policy, reviewed custody or waited for
      // another owner since binding. Verify before authorizing any cognition.
      const [control] = await Promise.all([this.nativeManagedControl(managed, 'read'), this.checkContinuationGoal(managed)])
      if (control.managedContinuation !== 'compare_and_start_v1' || control.unsupportedReason) {
        throw new Error('native Session cannot admit Apeiros continuation')
      }
    }
    const mayRelease = () => managed.lifecycle === 'active' && !managed.pendingHolds &&
      this.options.mayReleaseManagedParticipant?.() !== false
    if (mayRelease()) {
      const released = await this.nativeManagedControl(managed, 'release')
      if (mayRelease()) return released
    }
    if (managed.lifecycle === 'active' && this.options.mayReleaseManagedParticipant?.() === false) {
      managed.lifecycle = 'parking'
      managed.signalInactive()
    }
    return this.nativeManagedControl(managed, 'hold')
  }

  releaseManagedParticipant(threadId: string): Promise<ManagedParticipantControl> {
    const managed = this.managedParticipant(threadId)
    return this.serializeManagedControl(managed, () => {
      if (managed.lifecycle !== 'active') throw new Error('inactive managed participant cannot be released by a direction-only control')
      return this.releaseManagedControl(managed)
    })
  }

  private async helperRetirement(threadId: string, input: ManagedParticipantHelperRetirementRequest,
    action: 'retire_helper' | 'read_helper_retirement'): Promise<ManagedParticipantHelperRetirementRead> {
    const root = this.managedParticipant(threadId)
    if (root.internalHelperParentThreadId) throw new Error('Native helper retirement belongs to its root execution')
    for (const value of Object.values(input)) requireNonEmpty(value, 'helper retirement identity')
    return this.serializeManagedControl(root, async () => {
      const control = await this.nativeManagedControl(root, 'read')
      if (!control.held) throw new Error('Native helper retirement requires held family admission')
      const member = control.helperMembers?.find(value => value.threadId === input.helperThreadId)
      if (!member || member.custodyId !== input.expectedCustodyId) {
        // A historical operation can still be read after the same helper reopens.
        if (action !== 'read_helper_retirement') throw new Error('Native helper retirement changed its exact custody')
      }
      const helper = this.managedParticipants.get(input.helperThreadId)
      if (action === 'retire_helper' && helper && !helper.internalHelperClosed) {
        const runtime = this.activeGoals.get(threadId)!
        await Promise.all([...runtime.pendingMaterials].filter(([id]) => runtime.materials.get(id)?.childThreadId === input.helperThreadId)
          .map(([, delivery]) => delivery))
        const before = await this.readManagedParticipantState(input.helperThreadId)
        if (before.freshness !== 'fresh' || before.control?.helperRetirementEligible === false || before.activeTurnId !== null || before.pendingOwnerOperations !== 0 || before.uncertainInputs.length !== 0
            || before.control === null || !before.control.held || before.control.admittedTools !== 0 || before.control.activeInference !== 0
            || before.control.activeOwnerOperations !== 0 || before.control.unresolvedCodeModeExecutions.length !== 0
            || before.commandCoverage === 'recovered_partial'
            || before.commands.some(command => !(command.status === 'declined' && command.processId === null)
              && (!['completed', 'failed'].includes(command.status) || command.descendantStatus !== 'settled'))) {
          throw new Error('Native helper retirement has no settled original custody')
        }
        helper.retainedClosedState = before
      }
      const result = extractResult(await this.request('thread/managed/control', {
        threadId, executionId: root.identity.executionId, action, ...input,
      }, undefined, 'native helper retirement'))
      const receipt = result?.helperRetirement
      if (result?.helperRetirementUnattempted === true) {
        if (action !== 'read_helper_retirement' || receipt != null || !member || member.closed || member.custodyId !== input.expectedCustodyId
            || result.executionId !== root.identity.executionId || result.custodyId !== control.custodyId) {
          throw new Error('Native helper retirement absence is not bound to the live original custody')
        }
        return { unattempted: true }
      }
      if (receipt == null && action === 'read_helper_retirement') return null
      if (!receipt || receipt.operationId !== input.operationId || receipt.threadId !== input.helperThreadId
          || receipt.custodyId !== input.expectedCustodyId || typeof receipt.parentThreadId !== 'string' || !receipt.parentThreadId
          || !Number.isSafeInteger(receipt.finalCommandSequence) || receipt.finalCommandSequence < 0
          || receipt.closed !== true || receipt.state !== 'closed') throw new Error('Native helper retirement returned no exact closed receipt')
      if (helper && helper.custodyId === receipt.custodyId) {
        if (helper.internalHelperParentThreadId !== receipt.parentThreadId) throw new Error('Native helper retirement changed its original lineage')
        helper.internalHelperClosed = true
        helper.helperRetirementOperationId = receipt.operationId
        helper.helperFinalCommandSequence = receipt.finalCommandSequence
        if ((action === 'retire_helper' || helper.commandCoverage !== 'recovered_partial') && helper.commandSequence !== receipt.finalCommandSequence) {
          throw new Error('Native helper retirement changed its final original command cut')
        }
        helper.lifecycle = 'retired'
      }
      return receipt as ManagedParticipantHelperRetirement
    })
  }

  async retireManagedHelper(threadId: string, input: ManagedParticipantHelperRetirementRequest): Promise<ManagedParticipantHelperRetirement> {
    const result = await this.helperRetirement(threadId, input, 'retire_helper')
    if (!result || 'unattempted' in result) throw new Error('Native helper retirement is unresolved')
    return result
  }

  readManagedHelperRetirement(threadId: string, input: ManagedParticipantHelperRetirementRequest): Promise<ManagedParticipantHelperRetirementRead> {
    return this.helperRetirement(threadId, input, 'read_helper_retirement')
  }

  async captureManagedCommandScope(threadId: string): Promise<ManagedParticipantCommandScope> {
    const managed = this.managedParticipant(threadId)
    const control = await this.nativeManagedControl(managed, 'read')
    if (!control.held) throw new Error('managed command registration cut requires held native admission')
    return { executionId: control.executionId, custodyId: control.custodyId, commandSequence: control.commandSequence }
  }

  async listManagedCommands(threadId: string, input: ManagedParticipantCommandPageRequest, signal?: AbortSignal): Promise<ManagedParticipantCommandPage> {
    const managed = this.managedParticipant(threadId)
    requireNonEmpty(input.custodyId, 'custodyId')
    if (input.custodyId !== managed.custodyId) throw new Error('managed command census requires the original live Session')
    if (!Number.isSafeInteger(input.afterCommandSequence) || input.afterCommandSequence < 0 ||
        (input.throughCommandSequence !== undefined && (!Number.isSafeInteger(input.throughCommandSequence) || input.throughCommandSequence < input.afterCommandSequence)) ||
        (input.limit !== undefined && (!Number.isSafeInteger(input.limit) || input.limit <= 0))) {
      throw new Error('invalid managed command census interval or page size')
    }
    if (input.expectedSourceCommand !== undefined) requireNonEmpty(input.expectedSourceCommand, 'expectedSourceCommand')
    const result = extractResult(await this.request('thread/managed/commands', {
      threadId, executionId: managed.identity.executionId, ...input,
    }, signal, 'managed original command census'))
    if (result?.executionId !== managed.identity.executionId || result.custodyId !== input.custodyId ||
        result.afterCommandSequence !== input.afterCommandSequence ||
        !Number.isSafeInteger(result.throughCommandSequence) || result.throughCommandSequence < input.afterCommandSequence ||
        (input.throughCommandSequence !== undefined && result.throughCommandSequence !== input.throughCommandSequence) ||
        !Number.isSafeInteger(result.nextAfterCommandSequence) || result.nextAfterCommandSequence < input.afterCommandSequence ||
        result.nextAfterCommandSequence > result.throughCommandSequence || typeof result.hasMore !== 'boolean' ||
        result.hasMore !== (result.nextAfterCommandSequence < result.throughCommandSequence) || !Array.isArray(result.commands) ||
        (input.limit !== undefined && result.commands.length > input.limit) ||
        result.commands.length !== result.nextAfterCommandSequence - input.afterCommandSequence) {
      throw new Error('native managed command census returned an invalid interval')
    }
    for (let index = 0; index < result.commands.length; index += 1) {
      const command = result.commands[index]
      if (command?.commandSequence !== input.afterCommandSequence + index + 1 ||
          typeof command.itemId !== 'string' || !command.itemId || typeof command.turnId !== 'string' || !command.turnId ||
          typeof command.processId !== 'string' || !command.processId || typeof command.cwd !== 'string' || !command.cwd ||
          !['running', 'completed', 'failed', 'declined'].includes(command.status) ||
          !(command.exitCode === null || Number.isSafeInteger(command.exitCode)) ||
          !['settled', 'unestablished'].includes(command.descendantStatus) ||
          !(command.sourceCommandMatches === null || typeof command.sourceCommandMatches === 'boolean') ||
          managed.closedCommands.has(command.itemId)) {
        throw new Error('native managed command census returned an invalid original command')
      }
    }
    for (const command of result.commands) {
      this.observeManagedCommand(managed, command.turnId, { type: 'commandExecution', id: command.itemId,
        processId: command.processId, status: command.status, exitCode: command.exitCode })
      if (command.descendantStatus === 'settled') {
        managed.commands.set(command.itemId, { ...managed.commands.get(command.itemId)!, descendantStatus: 'settled' })
      }
    }
    // Only a contiguous original-owner interval advances discovery; arbitrary
    // selected pages must never conceal an earlier unseen registration.
    if (input.afterCommandSequence <= managed.commandSequence && result.nextAfterCommandSequence > managed.commandSequence) {
      managed.commandSequence = result.nextAfterCommandSequence
    }
    return {
      executionId: result.executionId, custodyId: result.custodyId,
      afterCommandSequence: result.afterCommandSequence, throughCommandSequence: result.throughCommandSequence,
      nextAfterCommandSequence: result.nextAfterCommandSequence, hasMore: result.hasMore,
      commands: result.commands.map((command: any) => ({
        commandSequence: command.commandSequence, itemId: command.itemId, turnId: command.turnId,
        processId: command.processId, cwd: command.cwd, status: command.status, exitCode: command.exitCode,
        descendantStatus: command.descendantStatus, sourceCommandMatches: command.sourceCommandMatches,
      })),
    }
  }

  async controlManagedCommand(threadId: string, operation: ManagedParticipantCommandOperation): Promise<ManagedParticipantCommandOutcome> {
    const managed = this.managedParticipant(threadId)
    for (const [name, value] of Object.entries({ operationId: operation.operationId, itemId: operation.itemId, processId: operation.processId })) requireNonEmpty(value, name)
    if (managed.closedCommands.has(operation.itemId)) throw new Error('closed historical command custody does not grant native Session control or source lookup')
    if (managed.currentSessionHistoryOnly) {
      if (operation.custodyId != null && operation.custodyId !== managed.custodyId) throw new Error('historical Session control is unavailable after physical exit')
      if (managed.commands.get(operation.itemId)?.processId !== operation.processId) {
        await this.readManagedCommandMetadata(managed)
        if (managed.commands.get(operation.itemId)?.processId !== operation.processId) throw new Error('command has no registration in the current Session after physical exit')
      }
    }
    if (!['poll', 'write', 'interrupt', 'interruptOwned', 'sigterm', 'terminate', 'readOperation'].includes(operation.action)) throw new Error('invalid managed command action')
    if (operation.action === 'write' && (typeof operation.chars !== 'string' || operation.chars === '')) throw new Error('managed command write requires explicit nonempty chars')
    if (operation.action !== 'write' && operation.chars !== undefined) throw new Error('chars are only valid for managed command write')
    if (operation.expectedSourceCommand !== undefined) requireNonEmpty(operation.expectedSourceCommand, 'expectedSourceCommand')
    if (['write', 'interrupt', 'interruptOwned', 'sigterm', 'terminate'].includes(operation.action)) requireNonEmpty(operation.custodyId, 'custodyId')
    if (operation.action === 'interruptOwned') {
      const actor = operation.requester
      if (!actor || typeof actor !== 'object' || Array.isArray(actor)
        || Object.keys(actor).some(key => !['threadId', 'custodyId', 'turnId', 'callId'].includes(key))) {
        throw new Error('live command interruption requires the exact calculation requester')
      }
      for (const key of ['threadId', 'custodyId', 'turnId', 'callId'] as const) requireNonEmpty(actor[key], 'requester.' + key)
      const requester = this.managedParticipant(actor.threadId)
      if (managed.internalHelperClosed || requester.internalHelperClosed
        || managed.lifecycle === 'retired' || requester.lifecycle === 'retired'
        || managed.custodyId !== operation.custodyId || requester.custodyId !== actor.custodyId
        || requester.identity.executionId !== managed.identity.executionId
        || (requester !== managed && requester.internalHelperParentThreadId !== undefined)) {
        throw new Error('live command interruption requires the launching member or current root in the same original custody')
      }
    } else if ('requester' in operation) {
      throw new Error('requester is exclusive to interruptOwned')
    }
    const custodyId = operation.custodyId ?? managed.custodyId
    if (!custodyId) throw new Error('managed command requires a bound native Session')
    const identity = { executionId: managed.identity.executionId, custodyId, operationId: operation.operationId }
    return this.serializeManagedControl(managed, async () => {
      const pendingKey = 'managed-command:' + operation.operationId
      managed.pendingOwnerCalls.add(pendingKey)
      try {
        const wire = operation.action === 'readOperation'
          ? { operationId: operation.operationId, action: operation.action,
            ...(operation.expectedSourceCommand === undefined ? {} : { expectedSourceCommand: operation.expectedSourceCommand }) }
          : operation
        const result = extractResult(await this.request('thread/managed/command', {
          ...wire, threadId, executionId: managed.identity.executionId, custodyId,
        }, undefined, 'managed original command control'))
        if (result?.executionId !== identity.executionId || result.custodyId !== custodyId || result.operationId !== identity.operationId ||
            !['completed', 'pending', 'absent'].includes(result.state)) throw new Error('managed command returned an invalid operation identity or state')
        const output = result.result ?? null
        if (output !== null) {
          if (output.itemId !== operation.itemId || output.processId !== operation.processId || typeof output.turnId !== 'string' ||
              typeof output.output !== 'string' || output.outputScope !== 'retained_head_tail_snapshot' ||
              !['current', 'operation'].includes(output.snapshotMode) || !['settled', 'unestablished'].includes(output.descendantStatus) ||
              !(output.error == null || typeof output.error === 'string') ||
              typeof output.exited !== 'boolean' || typeof output.controlApplied !== 'boolean' ||
              !(output.sourceCommandMatches === null || typeof output.sourceCommandMatches === 'boolean') ||
              !(output.exitCode === null || Number.isSafeInteger(output.exitCode)) ||
              !Number.isSafeInteger(output.totalOutputBytes) || output.totalOutputBytes < 0 ||
              !Number.isSafeInteger(output.omittedOutputBytes) || output.omittedOutputBytes < 0 || output.omittedOutputBytes > output.totalOutputBytes) {
            throw new Error('managed command returned invalid original-session output')
          }
          const prior = managed.commands.get(output.itemId)
          if (prior && (prior.turnId !== output.turnId || (prior.processId !== null && prior.processId !== output.processId))) {
            throw new Error('managed command result changed its original source identity')
          }
          // Operation receipts can be historical. They cannot revive a command
          // whose later terminal state or namespace settlement is already known.
          this.observeManagedCommand(managed, output.turnId, { type: 'commandExecution', id: output.itemId,
            processId: output.processId, status: output.exited ? (output.exitCode === 0 ? 'completed' : 'failed') : 'inProgress', exitCode: output.exitCode })
          if (output.descendantStatus === 'settled') {
            const current = managed.commands.get(output.itemId)!
            managed.commands.set(output.itemId, { ...current, descendantStatus: 'settled' })
          }
        }
        if (result.state === 'completed' && output === null) throw new Error('completed managed command operation has no actual result')
        const uncertain = result.state === 'pending' && result.reason != null
        return { ...identity, state: uncertain ? 'uncertain' : result.state,
          reason: uncertain ? 'native_command_outcome_unknown' : output?.error != null ? 'native_command_control_failed' : null,
          result: output === null ? null : {
            itemId: output.itemId, turnId: output.turnId, processId: output.processId,
            output: output.output, totalOutputBytes: output.totalOutputBytes, omittedOutputBytes: output.omittedOutputBytes,
            outputScope: output.outputScope, snapshotMode: output.snapshotMode, descendantStatus: output.descendantStatus,
            exited: output.exited, exitCode: output.exitCode, controlApplied: output.controlApplied,
            sourceCommandMatches: output.sourceCommandMatches,
            error: output.error == null ? null : 'native_command_control_failed',
          } }
      } catch {
        // The original native Session owns operation replay/reconciliation.
        // A lost reply or lost process must never become another stdin write.
        return { ...identity, state: 'uncertain', result: null, reason: 'native_command_outcome_unknown' }
      } finally {
        managed.pendingOwnerCalls.delete(pendingKey)
      }
    })
  }

  async controlManagedCodeMode(threadId: string, operation: ManagedParticipantCodeModeOperation): Promise<ManagedParticipantCodeModeOutcome> {
    const managed = this.managedParticipant(threadId)
    for (const [name, value] of Object.entries({ operationId: operation.operationId, custodyId: operation.custodyId,
      turnId: operation.turnId, callId: operation.callId, cellId: operation.cellId })) requireNonEmpty(value, name)
    if (!['poll', 'terminate', 'readOperation', 'acknowledge'].includes(operation.action)) throw new Error('invalid managed code-mode action')
    const identity = { executionId: managed.identity.executionId, custodyId: operation.custodyId, operationId: operation.operationId }
    return this.serializeManagedControl(managed, async () => {
      const pendingKey = 'managed-code-mode:' + operation.operationId
      managed.pendingOwnerCalls.add(pendingKey)
      try {
        const wire = operation.action === 'readOperation'
          ? { operationId: operation.operationId, action: operation.action, custodyId: operation.custodyId }
          : operation
        const reply = extractResult(await this.request('thread/managed/codeMode', {
          threadId, executionId: managed.identity.executionId, ...wire,
        }, undefined, 'managed original code-mode collection'))
        if (reply?.executionId !== identity.executionId || reply.custodyId !== identity.custodyId ||
            reply.operationId !== identity.operationId || !['absent', 'pending', 'completed'].includes(reply.state)) {
          throw new Error('managed code-mode collection returned an invalid operation identity or state')
        }
        const output = reply.result ?? null
        if (output !== null) {
          if (output.turnId !== operation.turnId || output.callId !== operation.callId || output.cellId !== operation.cellId ||
              !['live', 'missing'].includes(output.source) || typeof output.terminal !== 'boolean' ||
              typeof output.acknowledged !== 'boolean' || !output.runtimeResponse ||
              typeof output.runtimeResponse !== 'object' || Array.isArray(output.runtimeResponse)) {
            throw new Error('managed code-mode collection changed its original identity or result')
          }
          const variants = ['Yielded', 'Result', 'Terminated'].filter(name => Object.hasOwn(output.runtimeResponse, name))
          const body = variants.length === 1 ? output.runtimeResponse[variants[0]!] : null
          if (!body || typeof body !== 'object' || Array.isArray(body) || body.cell_id !== operation.cellId ||
              output.terminal !== (output.source === 'live' && variants[0] !== 'Yielded')) {
            throw new Error('managed code-mode result does not establish its stated runtime outcome')
          }
        }
        if (reply.state === 'completed' && output === null) throw new Error('completed code-mode collection has no actual response')
        const uncertain = reply.state === 'pending' && reply.reason != null
        return { ...identity, state: uncertain ? 'uncertain' : reply.state,
          reason: uncertain ? 'native_code_mode_outcome_unknown' : output?.source === 'missing' ? 'native_code_mode_cell_missing' : null,
          result: output === null ? null : {
            turnId: output.turnId, callId: output.callId, cellId: output.cellId, source: output.source,
            terminal: output.terminal, runtimeResponse: output.runtimeResponse, acknowledged: output.acknowledged,
          } }
      } catch {
        // Poll can collect output before its reply is lost. Reconcile the exact
        // original operation; never substitute another poll or discard custody.
        return { ...identity, state: 'uncertain', reason: 'native_code_mode_outcome_unknown', result: null }
      } finally {
        managed.pendingOwnerCalls.delete(pendingKey)
      }
    })
  }

  private async readManagedCommandMetadata(managed: ManagedParticipantRecord, signal?: AbortSignal,
    running?: ManagedParticipantCommand[]): Promise<boolean> {
    if (managed.custodyId === null) throw new Error('managed command metadata requires original Session custody')
    let through: number | undefined
    let after = managed.commandSequence
    for (;;) {
      const page = await this.listManagedCommands(managed.identity.threadId, {
        custodyId: managed.custodyId, afterCommandSequence: after,
        ...(through === undefined ? {} : { throughCommandSequence: through }),
      }, signal)
      through = page.throughCommandSequence
      if (!page.hasMore) break
      if (page.nextAfterCommandSequence === page.afterCommandSequence) throw new Error('native command census did not advance')
      after = page.nextAfterCommandSequence
    }
    const commands = [...managed.commands.values()].filter(command => command.processId !== null &&
      command.status !== 'declined' && command.descendantStatus !== 'settled')
      .map(command => ({ itemId: command.itemId, processId: command.processId! }))
    if (commands.length === 0) return true
    const reply = extractResult(await this.request('thread/managed/commandStates/read', {
      threadId: managed.identity.threadId, executionId: managed.identity.executionId, custodyId: managed.custodyId, commands,
    }, signal, 'managed command metadata'))
    if (reply?.executionId !== managed.identity.executionId || reply.custodyId !== managed.custodyId ||
        !Array.isArray(reply.commands) || reply.commands.length !== commands.length) throw new Error('invalid managed command metadata envelope')
    const requested = new Map(commands.map(command => [command.itemId, command.processId]))
    for (const row of reply.commands) {
      if (requested.get(row?.itemId) !== row?.processId || typeof row.found !== 'boolean') throw new Error('managed command metadata changed an original selector')
      requested.delete(row.itemId)
      if (!row.found) continue // A new/lost Session does not prove an old process ended.
      if (typeof row.turnId !== 'string' || typeof row.exited !== 'boolean' ||
          !(row.exitCode === null || Number.isSafeInteger(row.exitCode)) ||
          !['settled', 'unestablished'].includes(row.descendantStatus)) throw new Error('invalid managed command metadata state')
      const prior = managed.commands.get(row.itemId)!
      if (prior.turnId !== row.turnId) throw new Error('managed command metadata changed its original turn')
      this.observeManagedCommand(managed, row.turnId, { type: 'commandExecution', id: row.itemId,
        processId: row.processId, status: row.exited ? (row.exitCode === 0 ? 'completed' : 'failed') : 'inProgress', exitCode: row.exitCode })
      if (row.descendantStatus === 'settled') managed.commands.set(row.itemId, { ...managed.commands.get(row.itemId)!, descendantStatus: 'settled' })
      else if (!row.exited && row.exitCode === null && !managed.closedCommands.has(row.itemId)) {
        const current = managed.commands.get(row.itemId)!
        if (current.status === 'inProgress') running?.push(current)
      }
    }
    return true
  }

  async readManagedParticipantState(threadId: string, signal?: AbortSignal): Promise<ManagedParticipantState> {
    const managed = this.managedParticipant(threadId)
    if (managed.internalHelperClosed) {
      const prior = managed.retainedClosedState
      const known = managed.commandCoverage !== 'recovered_partial'
      const control: ManagedParticipantControl = { executionId: managed.identity.executionId, custodyId: managed.custodyId!,
        commandSequence: prior?.control?.commandSequence ?? managed.commandSequence, held: true,
        admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [], activeInference: 0,
        activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0, unsupportedReason: null }
      return { goal: null, threadStatus: 'idle', activeTurnId: null, descendants: [], nativeMaterialObservations: [],
        ...managed.identity, internalHelperParentThreadId: managed.internalHelperParentThreadId, internalHelperClosed: true,
        ...(prior?.internalHelperAgentPath ? { internalHelperAgentPath: prior.internalHelperAgentPath } : {}),
        freshness: known ? 'fresh' : 'partial', observedAt: new Date().toISOString(),
        readErrors: known ? [] : [{ source: 'commands', reason: 'Original retired helper custody has not been restored' }],
        lifecycle: 'retired', commands: [...managed.commands.values()], commandCoverage: managed.commandCoverage,
        latestTurn: prior?.latestTurn ?? null, control, pendingOwnerOperations: 0, uncertainInputs: [] }
    }
    const running: ManagedParticipantCommand[] = []
    const observedCustody = managed.custodyId
    const runtime = this.activeGoals.get(threadId)
    const helper = managed.internalHelperParentThreadId ? this.findBinding(threadId) : null
    const retained = this.suspendedStates.get(threadId) ?? this.terminalStates.get(threadId)
    if (!runtime && !retained && !helper?.descendant) throw new Error('managed participant has no retained execution state')
    const state = structuredClone(runtime ? this.stateFromRuntime(runtime) : retained ?? {
      goal: null, threadStatus: helper!.descendant!.status, activeTurnId: helper!.descendant!.activeTurnId,
      descendants: [], nativeMaterialObservations: [...helper!.runtime.materials.values()].filter(item => item.childThreadId === threadId),
    })
    const readErrors: { source: 'thread' | 'goal' | 'control' | 'commands'; reason: string }[] = []
    let successes = 0
    let latestTurn: ManagedParticipantState['latestTurn'] = null
    let internalHelperAgentPath: string | undefined
    const controlReadback: { current: ManagedParticipantControl | null; last?: { id: string; status: string;
      error?: { codexErrorInfo?: unknown; message?: unknown } | null } } = { current: null }
    const initialBindingAtRead = managed.initialBindingPending
    const unmaterializedInitialHistory: { value: { status: unknown; error: JsonRpcResponseError } | null } = { value: null }
    const read = async (source: 'thread' | 'goal' | 'control' | 'commands', work: () => Promise<void | boolean>): Promise<void> => {
      try { if (await work() !== false) successes += 1 } catch (error) {
        if (error instanceof GoalEpochCancelledError) throw error
        readErrors.push({ source, reason: error instanceof Error ? error.message : String(error) })
      }
    }
    await Promise.all([
      read('thread', async () => {
        await this.ensureReady(signal)
        const [reply, page] = await Promise.allSettled([
          this.request('thread/read', { threadId, includeTurns: false }, signal, 'managed state'),
          this.request('thread/turns/list', { threadId, limit: 1, sortDirection: 'desc', itemsView: 'notLoaded' }, signal, 'managed state'),
        ])
        if (reply.status === 'rejected') throw reply.reason
        const thread = extractThreadResult(reply.value)?.thread
        if (thread?.id !== threadId) throw new Error('managed thread read returned an invalid identity or turn page')
        // A repeated task label is never a membership or custody check. Only
        // offer the parent a path when this exact child supplies its ancestry.
        if (managed.internalHelperParentThreadId) {
          const spawn = thread.source?.subAgent?.thread_spawn
          const branch = helper?.descendant
          if (branch && branch.parentThreadId === managed.internalHelperParentThreadId
              && thread.parentThreadId === managed.internalHelperParentThreadId
              && spawn?.parent_thread_id === thread.parentThreadId && typeof spawn.agent_path === 'string'
              && ((branch.depth === 1 && /^\/root\/[a-z0-9_]+$/.test(spawn.agent_path))
                || (branch.depth === 2 && /^\/root\/[a-z0-9_]+\/[a-z0-9_]+$/.test(spawn.agent_path)))) {
            internalHelperAgentPath = spawn.agent_path
          }
        }
        if (page.status === 'rejected') {
          const error: unknown = page.reason
          if (initialBindingAtRead && managed.initialBindingPending && runtime &&
              error instanceof JsonRpcResponseError && error.jsonRpcMethod === 'thread/turns/list' && error.jsonRpcCode === -32600 &&
              error.message === `thread ${threadId} is not materialized yet; thread/turns/list is unavailable before first user message` &&
              thread.parentThreadId === null && thread.ephemeral === false && thread.historyMode === 'paginated' &&
              typeof thread.cwd === 'string' && path.resolve(thread.cwd) === runtime.workspaceRoot &&
              (thread.status === 'idle' || thread.status?.type === 'idle')) {
            // The pinned native owner explicitly reports no materialized history
            // before initial input. Decide only after the other fresh reads have
            // established the same held, empty Session; this is not a fallback
            // for an absent historical source or for a failed metadata read.
            unmaterializedInitialHistory.value = { status: thread.status, error }
            return false
          }
          throw error
        }
        const turns = extractResult(page.value)?.data
        if (!Array.isArray(turns) || turns.length > 1) throw new Error('managed thread read returned an invalid identity or turn page')
        const activeTurnId = latestActiveTurnId({ turns })
        if ((thread.status === 'active' || thread.status?.type === 'active') && activeTurnId === null) {
          throw new Error('active managed thread and latest turn read do not establish one current turn')
        }
        state.threadStatus = thread.status
        state.activeTurnId = activeTurnId
        if (turns[0]) {
          if (typeof turns[0].id !== 'string' || !turns[0].id || typeof turns[0].status !== 'string') throw new Error('invalid latest managed turn metadata')
          if (managed.continuation && ['completed', 'interrupted'].includes(turns[0].status) && turns[0].error != null) {
            throw new Error('native turn outcome conflicts with its terminal error')
          }
          controlReadback.last = turns[0]
          latestTurn = { id: turns[0].id, status: turns[0].status,
            ...(nativeTurnFailedForQuota(turns[0]) ? { quotaFailure: true as const } : {}),
            ...(nativeTurnFailedForIncompleteOutput(turns[0], !!managed.continuation) ? { incompleteOutputFailure: true as const } : {}) }
        }
      }),
      read('goal', async () => {
        await this.ensureReady(signal)
        const goal = managedGoalFromReply(await this.request('thread/goal/get', { threadId }, signal, 'managed state'))
        if (!matchesManagedGoal(goal, threadId, managed.objective, managed.identity.mode, managed.continuation)) throw new Error('managed Goal identity changed')
        state.goal = goal
      }),
      read('control', async () => { controlReadback.current = await this.nativeManagedControl(managed, 'read', signal) }),
      read('commands', () => this.readManagedCommandMetadata(managed, signal, running)),
    ])
    let control = controlReadback.current
    const initialHistory = unmaterializedInitialHistory.value
    if (initialHistory !== null) {
      const freshControl = control as ManagedParticipantControl | null
      if (managed.initialBindingPending && this.activeGoals.get(threadId) === runtime &&
          readErrors.length === 0 && state.goal === null && runtime?.activeTurnId === null &&
          freshControl?.held === true && freshControl.commandSequence === 0 &&
          freshControl.admittedTools === 0 && freshControl.activeInference === 0 &&
          freshControl.activeOwnerOperations === 0 && freshControl.blockedTools === 0 && freshControl.waitingInference === 0 &&
          freshControl.unresolvedCodeModeExecutions.length === 0 &&
          managed.commandCoverage === 'connection_lifetime' && managed.commandSequence === 0 &&
          managed.commands.size === 0 && managed.closedCommands.size === 0 &&
          managed.pendingOwnerCalls.size === 0 && managed.inputs.size === 0) {
        state.threadStatus = initialHistory.status
        state.activeTurnId = null
        successes += 1
      } else {
        readErrors.push({ source: 'thread', reason: initialHistory.error.message })
      }
    }
    const internalHelpers: ManagedParticipantState[] | undefined = !managed.internalHelperParentThreadId
      && control?.helpersCoverage === 'current_family_incarnation' ? [] : undefined
    if (internalHelpers && control) {
      const family = control
      const members = family.helperMembers!
      if (members.length > 0) {
        const results = new Array<ManagedParticipantState>(members.length)
        const concurrency = Math.min(8, members.length)
        let nextIndex = 0
        let failed = false
        await Promise.all(Array.from({ length: concurrency }, async () => {
          while (!failed) {
            const index = nextIndex++
            if (index >= members.length) return
            try {
              results[index] = await this.readManagedParticipantState(members[index]!.threadId, signal)
            } catch (error) {
              failed = true
              throw error
            }
          }
        }))
        internalHelpers.push(...results)
      }
      try {
        const after = await this.nativeManagedControl(managed, 'read', signal)
        if (after.helperGeneration !== family.helperGeneration || stableJson(after.helperMembers) !== stableJson(family.helperMembers)) {
          throw new Error('native helper family changed during the member census')
        }
        control = after
      } catch (error) { readErrors.push({ source: 'control', reason: error instanceof Error ? error.message : String(error) }) }
    }
    if (control?.samplingFailure && managed.continuation &&
        (!controlReadback.last || controlReadback.last.id !== control.samplingFailure.turnId || !matchesSamplingError(controlReadback.last, control.samplingFailure))) {
      // A census can straddle a turn change. The next observation must establish
      // a consistent pair before a live or transferred recovery can use it.
      readErrors.push({ source: 'control', reason: 'native sampling receipt differs from the latest failed turn' })
      const { samplingFailure: _unmatched, ...withoutReceipt } = control
      control = withoutReceipt
    }
    // A terminal event or closure can land while another member is being
    // read. Never promote a superseded observation to current activity.
    const observedRunningCommands = running.length && !readErrors.length && observedCustody === control?.custodyId
      && observedCustody === managed.custodyId ? running.filter(row => {
        const current = managed.commands.get(row.itemId)
        return current?.status === 'inProgress' && current.turnId === row.turnId && current.processId === row.processId
          && current.exitCode === null && current.descendantStatus === 'unestablished' && !managed.closedCommands.has(row.itemId)
      }) : undefined
    return {
      ...state, ...managed.identity,
      ...(managed.unsubmittedInitialTurnSha256 ? { unsubmittedInitialTurnSha256: managed.unsubmittedInitialTurnSha256 } : {}),
      ...(managed.internalHelperParentThreadId ? { internalHelperParentThreadId: managed.internalHelperParentThreadId } : {}),
      ...(internalHelperAgentPath ? { internalHelperAgentPath } : {}),
      ...(internalHelpers ? { internalHelpers } : {}),
      freshness: readErrors.length === 0 ? 'fresh' : successes === 0 ? 'cached' : 'partial',
      observedAt: new Date().toISOString(), readErrors, lifecycle: managed.lifecycle,
      commands: [...managed.commands.values()], commandCoverage: managed.commandCoverage,
      ...(observedRunningCommands?.length ? { observedRunningCommands } : {}),
      latestTurn, control,
      pendingOwnerOperations: managed.pendingOwnerCalls.size + (runtime ? runtime.pendingMaterials.size
        : helper ? [...helper.runtime.pendingMaterials.keys()].filter(id => helper.runtime.materials.get(id)?.childThreadId === threadId).length : 0),
      ...(runtime?.pendingMaterials.size ? { pendingHelperCaptures: this.pendingHelperCaptures(runtime) } : {}),
      uncertainInputs: [...managed.inputs.entries()].filter(([, input]) => input.result.state === 'uncertain').map(([id]) => id),
    }
  }

  private managedInputLocator(managed: ManagedParticipantRecord, deliveryId: string, value: unknown, inputKind?: 'runtime_policy',
    expectedTurnId?: string): ManagedParticipantInputLocator {
    const locator = value as ManagedParticipantInputLocator
    const keys = ['byteOffset', 'custodyId', 'deliveryId', 'executionId', 'nativeItemId', 'nextOrdinal', 'sourceName', 'threadId', 'version',
      ...(inputKind ? ['inputKind'] : []), ...(expectedTurnId ? ['expectedTurnId'] : [])]
    if (!locator || Object.keys(locator).sort().join(',') !== keys.sort().join(',') || locator.inputKind !== inputKind ||
        locator.expectedTurnId !== expectedTurnId || (expectedTurnId !== undefined && (!managed.internalHelperParentThreadId || inputKind !== undefined))
        || locator.version !== 1 || locator.threadId !== managed.identity.threadId || locator.executionId !== managed.identity.executionId ||
        locator.deliveryId !== deliveryId || typeof locator.custodyId !== 'string' || !locator.custodyId ||
        typeof locator.nativeItemId !== 'string' || !locator.nativeItemId || typeof locator.sourceName !== 'string' || !locator.sourceName ||
        locator.sourceName.includes('/') || locator.sourceName.includes('\\') ||
        !Number.isSafeInteger(locator.byteOffset) || locator.byteOffset < 0 || !Number.isSafeInteger(locator.nextOrdinal) || locator.nextOrdinal < 0) {
      throw new Error('managed input original locator is invalid')
    }
    return structuredClone(locator)
  }

  private async managedCanonicalInput(managed: ManagedParticipantRecord, input: ManagedParticipantInput,
    locator: ManagedParticipantInputLocator, action: 'append' | 'reconcile', cursor?: string | null): Promise<ManagedParticipantInputReconciliation> {
    const unknown = (reason: string): ManagedParticipantInputResult => ({ state: 'uncertain', deliveryId: input.deliveryId,
      nativeTurnId: null, nativeInputId: null, reason })
    if (!managed.custodyId || (action === 'append' && locator.custodyId !== managed.custodyId)) {
      return { result: unknown('original input append custody is unavailable'), nextCursor: null }
    }
    const output = extractResult(await this.request('thread/managed/input', {
      threadId: managed.identity.threadId, executionId: managed.identity.executionId, custodyId: managed.custodyId,
      deliveryId: input.deliveryId, text: input.text, locator, action,
      ...(locator.expectedTurnId ? { expectedTurnId: locator.expectedTurnId } : {}),
      ...(input.inputKind ? { inputKind: input.inputKind } : {}),
      ...(action === 'reconcile' ? { limit: 64, ...(cursor ? { cursor: JSON.parse(cursor) } : {}) } : {}),
    }, undefined, 'managed canonical owner input'))
    if (!output || output.threadId !== locator.threadId || output.executionId !== locator.executionId ||
        output.custodyId !== locator.custodyId || output.deliveryId !== locator.deliveryId || output.nativeItemId !== locator.nativeItemId ||
        output.inputKind !== input.inputKind || output.clientId !== locator.deliveryId || output.turnId !== null || output.source !== 'canonical_history' ||
        !(output.state === 'queued' && locator.expectedTurnId || ['accepted', 'absent', 'more', 'unknown'].includes(output.state))) throw new Error('managed canonical input returned a different original identity')
    let result = unknown(typeof output.reason === 'string' ? output.reason : 'original canonical input is not established')
    let nextCursor: string | null = null
    if (output.state === 'accepted') {
      const evidence = output.record
      if (!evidence || !Number.isSafeInteger(evidence.byteOffset) || evidence.byteOffset < locator.byteOffset ||
          !Number.isSafeInteger(evidence.endByteOffset) || evidence.endByteOffset <= evidence.byteOffset ||
          !Number.isSafeInteger(evidence.ordinal) || evidence.ordinal < locator.nextOrdinal) throw new Error('managed input canonical record is invalid')
      result = output.contextApplied === true
        ? { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: locator.nativeItemId, reason: null }
        : unknown('canonical receipt is retained but current context application is not established')
    } else if (output.state === 'more') {
      if (!output.cursor || typeof output.cursor !== 'object' || Array.isArray(output.cursor)) throw new Error('managed input continuation is missing')
      nextCursor = JSON.stringify(output.cursor)
    } else if (locator.expectedTurnId && output.state === 'absent' && output.originalAppendAbsent === true) {
      result = { state: 'unavailable', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: null,
        reason: 'the original helper turn did not incorporate this notice' }
    } else if (!locator.expectedTurnId && action === 'reconcile' && output.state === 'absent' && output.originalAppendAbsent === true &&
        locator.custodyId === managed.custodyId) {
      // Native has serialized every admitted original append and examined the
      // current canonical suffix. Complete this SAME prepared operation only;
      // a reconstructed Session's absence never authorizes another append.
      return this.managedCanonicalInput(managed, input, locator, 'append')
    }
    managed.inputs.set(input.deliveryId, { text: input.text, ...(input.inputKind ? { inputKind: input.inputKind } : {}), result })
    return { result, nextCursor }
  }

  private pendingHelperCaptures(runtime: GoalRuntime): number {
    let count = 0
    for (const id of runtime.pendingMaterials.keys()) {
      const material = runtime.materials.get(id)
      if (material && material.rootThreadId === runtime.threadId && material.childThreadId !== runtime.threadId
          && (material.materialKind === 'output' || material.materialKind === 'assignment')) count++
    }
    return count
  }

  /** Direct root mail and hold/release requests use the same queue. Native
   * helper mail can still start a turn independently, so the native owner
   * must compare the predecessor under its turn lock at submission. */
  private continuationStillAllowed(runtime: GoalRuntime, managed: ManagedParticipantRecord, after: ContinuationPredecessor,
    inputRevision: number | undefined, ordinary: boolean): boolean {
    if (this.activeGoals.get(runtime.threadId) !== runtime || runtime.managed !== managed || runtime.stopping ||
        runtime.activeTurnId !== null || managed.lifecycle !== 'active' || managed.custodyId !== after.custodyId ||
        managed.pendingHolds || managed.inputRevision !== inputRevision || managed.unsubmittedInitialTurnSha256 ||
        (runtime.pendingMaterials.size && (!ordinary || this.pendingHelperCaptures(runtime) !== runtime.pendingMaterials.size)) ||
        (managed.lastStartedTurnId !== undefined && managed.lastStartedTurnId !== after.turnId) ||
        this.options.mayReleaseManagedParticipant?.() === false) return false
    for (const entry of managed.inputs.values()) if (entry.result.state === 'uncertain') return false
    for (const call of managed.pendingOwnerCalls) if (typeof call === 'string' || call.threadId === runtime.threadId) return false
    return true
  }

  private async readContinuationPredecessor(runtime: GoalRuntime, managed: ManagedParticipantRecord, control: ManagedParticipantControl,
    after: ContinuationClaim | undefined, interrupted: ManagedParticipantInputOptions['afterInterruptedTurn']): Promise<ContinuationPredecessor | undefined> {
    if (control.held || control.unsupportedReason || (after && control.custodyId !== after.custodyId) || control.activeOwnerOperations ||
        control.activeInference || control.admittedTools || control.waitingInference ||
        (control.blockedTools !== 0 && (!managed.continuation || after?.turnId === null)) ||
        (managed.continuation && control.managedContinuation !== 'compare_and_start_v1')) return
    const { threadId } = runtime
    const [metadata, history] = await Promise.all([
      this.request('thread/read', { threadId, includeTurns: false }),
      this.request('thread/turns/list', { threadId, limit: 1, sortDirection: 'desc', itemsView: 'notLoaded' }),
      this.checkContinuationGoal(managed),
    ])
    const thread = extractThreadResult(metadata)?.thread
    const status = typeof thread?.status === 'string' ? thread.status : thread?.status?.type
    const page = extractResult(history)
    if (thread?.id !== threadId || thread.parentThreadId !== null || thread.ephemeral !== false ||
        typeof thread.cwd !== 'string' || path.resolve(thread.cwd) !== runtime.workspaceRoot ||
        !Array.isArray(page?.data) || page.data.length > 1) return
    if (after?.turnId === null) {
      return managed.continuation?.retainedGoal === true && status === 'idle' && !control.samplingFailure &&
        page.data.length === 0 && page.nextCursor === null && control.commandSequence === 0 &&
        !control.helperMembers?.length && managed.commands.size === 0 ? after : undefined
    }
    const latest = page.data[0]
    if (!latest || (after && latest.id !== after.turnId) || (status !== 'idle' && !(status === 'systemError' && latest.status === 'failed'))) return
    const sampling = control.samplingFailure
    // Ordinary correspondence may start a new turn only after clean completion.
    // All other terminal states need their own explicit Host decision.
    if (!interrupted) {
      if (sampling || latest.status !== 'completed' || latest.error != null) return
      return { custodyId: control.custodyId, turnId: requireExactIdentifier(latest.id, 'completed predecessor') }
    }
    if (interrupted.samplingFailure) {
      const receipt = interrupted.priorSamplingFailure ?? sampling
      if (!receipt || !matchesSamplingError(latest, receipt)) return
      const prior = interrupted.priorSamplingCustodyId
      if (prior !== undefined) {
        return !sampling && prior !== managed.custodyId && managed.closedSamplingCustodies?.has(prior) ? interrupted : undefined
      }
      return sampling?.turnId === interrupted.turnId && (sampling.retryAfterMs === null || sampling.retryAfterMs === 0) ? interrupted : undefined
    }
    if (sampling) return
    if (interrupted.quotaFailure) return nativeTurnFailedForQuota(latest) ? interrupted : undefined
    if (interrupted.incompleteOutputFailure) return nativeTurnFailedForIncompleteOutput(latest, !!managed.continuation) ? interrupted : undefined
    return latest.status === 'interrupted' && latest.error == null ? interrupted : undefined
  }

  async presentParticipantInput(threadId: string, input: ManagedParticipantInput, options: ManagedParticipantInputOptions = {}): Promise<ManagedParticipantInputResult> {
    const managed = this.managedParticipant(threadId)
    requireNonEmpty(input.deliveryId, 'deliveryId')
    requireNonEmpty(input.text, 'text')
    if (input.inputKind !== undefined && input.inputKind !== 'runtime_policy') throw new Error('unknown managed input kind')
    const active = options.activeHelperTurn
    const after = validateContinuationClaim(managed, input, options)
    const steer = options.requireActiveTurn
    if (steer !== undefined && (!steer?.turnId || !steer.custodyId || typeof steer.current !== 'function' || active || after || options.requireHeld ||
        options.prepared || input.inputKind || managed.internalHelperParentThreadId || !managed.continuation)) {
      throw new Error('active root notices require an exact continuing root turn and custody')
    }
    // Only a compare-and-start after a completed root can overlap child capture.
    const ordinary = !!options.afterCompletedTurn?.turnId
    if (active && (!managed.internalHelperParentThreadId || input.inputKind !== undefined || options.requireHeld
        || options.prepared || !options.onPrepared || !active.turnId || !active.custodyId)) {
      throw new Error('active helper notices require the original child turn and its canonical receipt owner')
    }
    // A scoped advisory must never cancel an unrelated pending continuation.
    if (!after && !steer && managed.continuation) managed.inputRevision = (managed.inputRevision ?? 0) + 1
    const inputRevision = managed.inputRevision
    const execute = async (): Promise<ManagedParticipantInputResult> => {
      const retained = managed.inputs.get(input.deliveryId)
      if (retained) {
        if (retained.afterTurnId !== undefined && retained.afterTurnId !== after?.turnId) throw new Error('managed delivery ID changed its predecessor')
        if (retained.inputKind !== input.inputKind) throw new Error('managed delivery ID changed its input kind')
        if (!retained.result.notSubmitted && retained.text !== null && retained.text !== input.text) throw new Error('managed delivery ID changed its text')
        if (retained.result.state !== 'unavailable') return retained.result
      }
      const result: ManagedParticipantInputResult = {
        state: 'unavailable', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: null,
        reason: 'managed execution is not accepting new input',
      }
      const binding = this.findBinding(threadId)
      const runtime = binding?.runtime
      if (!runtime || runtime.stopping || ['retired', 'retiring'].includes(managed.lifecycle)) return result
      const control = await this.nativeManagedControl(managed, 'read')
      if (after && !this.continuationStillAllowed(runtime, managed, after, inputRevision, ordinary)) return result
      if (steer && (control.held || control.custodyId !== steer.custodyId || managed.custodyId !== steer.custodyId
          || runtime.activeTurnId !== steer.turnId)) return result
      if (active && (control.held || managed.internalHelperClosed || managed.custodyId !== active.custodyId
          || control.custodyId !== active.custodyId || binding?.descendant?.parentThreadId !== managed.internalHelperParentThreadId
          || binding?.descendant?.status !== 'active' || binding.descendant.activeTurnId !== active.turnId)) return result
      if (options.requireHeld && !control.held) return { ...result, reason: 'owner input requires held canonical admission' }
      if (managed.internalHelperParentThreadId && !control.held && !active) return { ...result,
        reason: 'internal helper owner input requires held canonical admission' }
      if (input.inputKind === 'runtime_policy' && !control.held) return { ...result, reason: 'runtime policy requires held canonical input admission' }
      if (control.held || options.prepared || active) {
        // Held owner input is durable history, never a temporary admission release
        // or a fresh cognitive turn. Its original locator belongs to Host custody.
        if ((!control.held && !active) || (!options.prepared && !options.onPrepared)) return { ...result,
          reason: 'held input needs its durable original locator owner' }
        let locator: ManagedParticipantInputLocator
        if (options.prepared) locator = this.managedInputLocator(managed, input.deliveryId, options.prepared, input.inputKind)
        else {
          let response: unknown
          try {
            // Only a newly dispatched preparation supersedes the earlier proof.
            // Returning before this point did not submit another original input.
            if (retained?.preparationNotSubmitted) managed.inputs.delete(input.deliveryId)
            response = await this.request('thread/managed/input', {
              threadId, executionId: managed.identity.executionId, custodyId: control.custodyId,
              deliveryId: input.deliveryId, text: input.text, action: 'prepare',
              ...(active ? { expectedTurnId: active.turnId } : {}),
              ...(input.inputKind ? { inputKind: input.inputKind } : {}),
            }, undefined, 'prepare managed canonical owner input')
          } catch (error) {
            // This pinned refusal precedes locator creation and any append.
            // The same error during APPEND is not this non-submission evidence.
            const refusal = active ? 'managed author notice requires its active unheld regular helper turn'
              : 'managed input requires held, settled tool and inference admission'
            if (!(error instanceof JsonRpcResponseError) || error.jsonRpcMethod !== 'thread/managed/input'
                || error.jsonRpcCode !== -32600 || error.message !== refusal) throw error
            const unavailable = { ...result, reason: 'native managed input preparation was not submitted' }
            managed.inputs.set(input.deliveryId, { text: input.text, ...(input.inputKind ? { inputKind: input.inputKind } : {}), result: unavailable, preparationNotSubmitted: true })
            return unavailable
          }
          const prepared = extractResult(response)
          if (prepared?.state !== 'prepared' || prepared.inputKind !== input.inputKind) throw new Error('native input preparation did not return an original locator')
          locator = this.managedInputLocator(managed, input.deliveryId, prepared.locator, input.inputKind, active?.turnId)
          if (locator.custodyId !== control.custodyId) throw new Error('native input prepared a different Session custody')
          await options.onPrepared!(locator)
        }
        managed.inputs.set(input.deliveryId, { text: input.text, ...(input.inputKind ? { inputKind: input.inputKind } : {}), result: { ...result, state: 'uncertain', reason: 'original canonical append acknowledgement pending' } })
        try { return (await this.managedCanonicalInput(managed, input, locator, 'append')).result }
        catch (error) {
          const uncertain = { ...result, state: 'uncertain' as const, reason: error instanceof Error ? error.message : String(error) }
          managed.inputs.set(input.deliveryId, { text: input.text, ...(input.inputKind ? { inputKind: input.inputKind } : {}), result: uncertain })
          return uncertain
        }
      }
      if (managed.lifecycle !== 'active' || (managed.identity.mode === 'goal' && !['active', 'blocked'].includes(runtime.goal?.status ?? ''))) return result
      const turnId = runtime.activeTurnId
      let predecessor: ContinuationPredecessor | undefined
      if (after || (managed.continuation && !turnId)) {
        predecessor = await this.readContinuationPredecessor(runtime, managed, control, after, options.afterInterruptedTurn)
        if (!predecessor || !this.continuationStillAllowed(runtime, managed, predecessor, after ? inputRevision : managed.inputRevision, ordinary)) return result
      } else if (managed.continuation) {
        if (control.managedContinuation !== 'compare_and_start_v1' || control.unsupportedReason) return result
        await this.checkContinuationGoal(managed)
        if (runtime.activeTurnId !== turnId || runtime.stopping || managed.lifecycle !== 'active' ||
            managed.pendingHolds || this.options.mayReleaseManagedParticipant?.() === false) return result
      }
      const method = turnId ? 'turn/steer' : 'turn/start'
      if (steer && (turnId !== steer.turnId || managed.custodyId !== steer.custodyId || !steer.current())) return result
      // Capability rejection is known before dispatch, not uncertain delivery.
      this.assertInferenceAllowed(method, {})
      const managedContinuation = predecessor && control.managedContinuation === 'compare_and_start_v1'
        ? { executionId: managed.identity.executionId, custodyId: predecessor.custodyId, afterTurnId: predecessor.turnId } : undefined
      const original = { text: input.text, ...(after ? { afterTurnId: after.turnId } : {}) }
      if (after) {
        if (method !== 'turn/start' || await after.admit() !== true) return result
        // A positive Host claim precedes native submission. Preserve affirmative
        // non-submission only for this claim, never for a prior pending operation.
        if (!this.continuationStillAllowed(runtime, managed, after, inputRevision, ordinary)) {
          const declined = { ...result, notSubmitted: true as const, reason: 'continuation admission changed before native dispatch' }
          managed.inputs.set(input.deliveryId, { ...original, result: declined })
          return declined
        }
      }
      // Identity is recorded before dispatch. clientUserMessageId is a correlation
      // identity, not a native deduplication guarantee.
      const pending = { ...result, state: 'uncertain' as const, reason: 'native input acknowledgement pending' }
      managed.inputs.set(input.deliveryId, { ...original, result: pending })
      try {
        const response = extractThreadResult(await this.request(method, {
          threadId, clientUserMessageId: input.deliveryId,
          input: [{ type: 'text', text: input.text, text_elements: [] }],
          ...(turnId ? { expectedTurnId: turnId } : {}),
          ...(managedContinuation ? { managedContinuation } : {}),
        }))
        const nativeTurnId = extractTurnId(response)
        if (!nativeTurnId) throw new Error('native input acknowledgement has no turn ID')
        if (nativeTurnId === predecessor?.turnId || (turnId && nativeTurnId !== turnId)) throw new Error('native input acknowledgement changed its requested turn')
        if (managed.continuation && predecessor && (managed.lastStartedTurnId === undefined || managed.lastStartedTurnId === predecessor.turnId)) {
          managed.lastStartedTurnId = nativeTurnId
        }
        const accepted: ManagedParticipantInputResult = { ...pending, state: 'accepted', nativeTurnId, reason: null }
        managed.inputs.set(input.deliveryId, { ...original, result: accepted })
        return accepted
      } catch (error) {
        const rejected = managedInputNotSubmitted(error, method, managedContinuation !== undefined)
        const outcome: ManagedParticipantInputResult = {
          ...pending, state: rejected ? 'unavailable' : 'uncertain',
          ...(after && rejected ? { notSubmitted: true as const } : {}),
          reason: after ? (rejected ? 'native continuation was not submitted' : 'native continuation acknowledgement is uncertain')
            : error instanceof Error ? error.message : String(error),
        }
        managed.inputs.set(input.deliveryId, { ...original, result: outcome })
        return outcome
      }
    }
    return this.serializeManagedControl(managed, execute)
  }

  async reconcileParticipantInput(threadId: string, deliveryId: string, cursor?: string | null, prepared?: ManagedParticipantPreparedInput,
    expectedInput?: ManagedParticipantInput): Promise<ManagedParticipantInputReconciliation> {
    requireNonEmpty(deliveryId, 'deliveryId')
    const managed = this.managedParticipant(threadId)
    const retained = managed.inputs.get(deliveryId)
    if (expectedInput) {
      requireNonEmpty(expectedInput.text, 'expected input text')
      if (prepared || expectedInput.inputKind || expectedInput.deliveryId !== deliveryId ||
          (retained?.text != null && expectedInput.text !== retained.text)) {
        throw new Error('managed input reconciliation differs from its original request')
      }
    }
    if (!prepared && (retained?.preparationNotSubmitted || retained?.result.notSubmitted)) return { result: retained.result, nextCursor: null }
    if (prepared) {
      requireNonEmpty(prepared.text, 'prepared text')
      if (prepared.inputKind !== undefined && prepared.inputKind !== 'runtime_policy') throw new Error('unknown prepared input kind')
      if (retained && retained.inputKind !== prepared.inputKind) throw new Error('managed input changed its retained original kind')
      if (retained?.text != null && retained.text !== prepared.text) throw new Error('managed input changed its retained original text')
      const locator = this.managedInputLocator(managed, deliveryId, prepared.locator, prepared.inputKind, prepared.locator.expectedTurnId)
      return this.serializeManagedControl(managed, async () => {
        if (managed.inputs.get(deliveryId)?.preparationNotSubmitted) {
          // A supplied original locator can reconcile/apply an input. The old
          // rejected preparation cannot settle that operation if its reply is lost.
          managed.inputs.set(deliveryId, { text: prepared.text, ...(prepared.inputKind ? { inputKind: prepared.inputKind } : {}), result: {
            state: 'uncertain', deliveryId, nativeTurnId: null, nativeInputId: null,
            reason: 'original prepared input reconciliation pending',
          } })
        }
        try { return await this.managedCanonicalInput(managed, { deliveryId, text: prepared.text, ...(prepared.inputKind ? { inputKind: prepared.inputKind } : {}) }, locator, 'reconcile', cursor) }
        catch (error) { return { result: { state: 'uncertain', deliveryId, nativeTurnId: null, nativeInputId: null,
          reason: error instanceof Error ? error.message : String(error) }, nextCursor: cursor ?? null } }
      })
    }
    return this.serializeManagedControl(managed, async () => {
      const current = managed.inputs.get(deliveryId)
      if (current?.inputKind === 'runtime_policy') throw new Error('runtime policy reconciliation requires its original canonical locator')
      if (current?.result.notSubmitted || current?.preparationNotSubmitted) return { result: current.result, nextCursor: null }
      if (expectedInput && current?.text != null && current.text !== expectedInput.text) throw new Error('managed delivery ID changed its text')
      return this.reconcileOrdinaryInput(managed, deliveryId, cursor, expectedInput)
    })
  }

  private async reconcileOrdinaryInput(managed: ManagedParticipantRecord, deliveryId: string, cursor?: string | null,
    expectedInput?: ManagedParticipantInput): Promise<ManagedParticipantInputReconciliation> {
    const retained = managed.inputs.get(deliveryId)
    const text = retained?.text ?? expectedInput?.text ?? null
    // A previous ID-only lookup does not establish the content of a new
    // exact-text claim. Keep its identities for comparison across pages.
    const verify = !retained || (expectedInput && retained.text === null)
    let result = verify ? {
      state: 'uncertain' as const, deliveryId, nativeTurnId: retained?.result.nativeTurnId ?? null,
      nativeInputId: retained?.result.nativeInputId ?? null,
      reason: 'delivery is not established by this history page',
    } : retained.result
    if (verify) managed.inputs.set(deliveryId, { ...retained, text, result })
    // Recovery of a recent continuation usually needs only the newest page.
    // Preserve the established cursor direction for the general history reader.
    const page = await this.listManagedParticipantItems(managed.identity.threadId, { cursor, sortDirection: expectedInput ? 'desc' : 'asc' })
    // Native 0.153.4 ThreadItem::UserMessage exposes clientId independently of id.
    const matches = page.data.filter(({ item }) => item.type === 'userMessage' && item.clientId === deliveryId)
    if (matches.length > 1) throw new Error('more than one native user message has the same managed delivery identity')
    if (matches[0]) {
      const { turnId, item } = matches[0]
      const content = Array.isArray(item.content) ? item.content as { type?: string; text?: string }[] : []
      if (text !== null && (content.length !== 1 || content[0]?.type !== 'text' || content[0]?.text !== text)) {
        throw new Error('native managed delivery content differs from its exact request')
      }
      if (!turnId || turnId === retained?.afterTurnId || (result.nativeTurnId && result.nativeTurnId !== turnId) ||
          (result.nativeInputId && result.nativeInputId !== item.id) ||
          (expectedInput && (typeof item.id !== 'string' || !item.id))) {
        throw new Error('native managed delivery has conflicting input or turn identity')
      }
      result = { state: 'accepted', deliveryId, nativeTurnId: turnId,
        nativeInputId: typeof item.id === 'string' ? item.id : null, reason: null }
      if (managed.continuation && retained?.afterTurnId !== undefined &&
          (managed.lastStartedTurnId === undefined || managed.lastStartedTurnId === retained.afterTurnId)) {
        managed.lastStartedTurnId = turnId
      }
      managed.inputs.set(deliveryId, { ...retained, text, result })
    }
    return { result, nextCursor: page.nextCursor }
  }

  async suspendManagedParticipant(threadId: string, reason: 'operator_stop' | 'usage_limited'): Promise<GoalEpochStopResult> {
    const managed = this.managedParticipant(threadId)
    // This is the Host's explicit interrupt decision. Merely retiring or observing
    // quota does not call it: interruption can terminate native command children.
    const result = await this.suspendBoundedGoalEpoch(threadId, undefined, reason)
    managed.lifecycle = 'suspended'
    return result
  }

  private async holdManagedContinuation(threadId: string, target: 'paused' | 'usageLimited'): Promise<void> {
    const managed = this.managedParticipant(threadId)
    await this.serializeManagedControl(managed, async () => {
      const runtime = this.activeGoals.get(threadId)
      const current = runtime && managed.identity.mode === 'goal' ? await this.getThreadGoal(threadId) : null
      if (runtime && current && !['paused', 'usageLimited', 'complete'].includes(current.status)) {
        const held = coerceThreadGoal(extractThreadResult(await this.request('thread/goal/set', { threadId, status: target })).goal)
        if (held.threadId !== threadId || held.objective !== managed.objective || held.status !== target) throw new Error('managed hold did not stop exact Goal continuation')
        runtime.goal = held
      }
      await this.nativeManagedControl(managed, 'bind')
      await this.nativeManagedControl(managed, 'hold')
    })
  }

  private static readonly CLOCKSLEEP_INTERRUPT_SETTLE_TIMEOUT_MS = 1500
  private static readonly CLOCKSLEEP_INTERRUPT_POLL_INTERVAL_MS = 50

  private isManagedCommandSettled(command: ManagedParticipantCommand): boolean {
    return (command.status === 'declined' && command.processId === null) ||
      (['completed', 'failed'].includes(command.status) && command.descendantStatus === 'settled')
  }

  private managedExecutionRemains(state: ManagedParticipantState,
    permitsCommand?: (member: ManagedParticipantState, command: ManagedParticipantCommand) => boolean): boolean {
    // A held RegularTask can retain its unfinished turn while waiting at native
    // admission. Actual admitted work and original output/process custody decide
    // whether it is safe to park; the turn identifier is not a completion claim.
    return state.freshness !== 'fresh' || !state.control?.held || state.control.admittedTools !== 0 || state.control.unresolvedCodeModeExecutions.length !== 0 || state.control.activeInference !== 0 || state.control.activeOwnerOperations !== 0 ||
      (state.control.familyAdmittedTools ?? 0) !== 0 || (state.control.familyActiveInference ?? 0) !== 0 || (state.control.familyActiveOwnerOperations ?? 0) !== 0 ||
      (permitsCommand !== undefined && !!state.control.unsupportedReason) ||
      (state.internalHelpers?.some(helper => this.managedExecutionRemains(helper, permitsCommand)) ?? false) ||
      state.commands.some((command) => !this.isManagedCommandSettled(command) && !permitsCommand?.(state, command)) ||
      state.commandCoverage === 'recovered_partial' || state.pendingOwnerOperations > 0 || state.uncertainInputs.length > 0
  }

  private clocksleepTargetKey(target: Readonly<{ threadId: string; turnId: string }>): string {
    return `${target.threadId}\0${target.turnId}`
  }

  private pureClocksleepInterruptTargets(state: ManagedParticipantState): { threadId: string; turnId: string }[] {
    const members: ManagedParticipantState[] = [
      ...(state.internalHelpers ?? []).filter(helper => !helper.internalHelperClosed),
      ...(!state.internalHelperClosed ? [state] : []),
    ]
    const seen = new Set<string>()
    const targets: { threadId: string; turnId: string }[] = []
    for (const member of members) {
      const control = member.control
      if (member.freshness !== 'fresh' || !control || !control.held || control.unsupportedReason ||
          control.activeInference !== 0 || control.activeOwnerOperations !== 0 ||
          member.pendingOwnerOperations !== 0 || member.uncertainInputs.length !== 0 ||
          control.unresolvedCodeModeExecutions.length !== 0 ||
          member.commandCoverage === 'recovered_partial' ||
          member.commands.some(command => !this.isManagedCommandSettled(command)) ||
          control.admittedToolCalls.length === 0 ||
          control.admittedToolCalls.length !== control.admittedTools ||
          control.admittedToolCalls.some(call => call.toolName !== 'clocksleep' || call.handler !== 'other' ||
            typeof call.turnId !== 'string' || call.turnId.trim().length === 0)) {
        continue
      }
      for (const call of control.admittedToolCalls) {
        const target = { threadId: member.threadId, turnId: call.turnId }
        const key = this.clocksleepTargetKey(target)
        if (seen.has(key)) continue
        seen.add(key)
        targets.push(target)
      }
    }
    return targets
  }

  private isAwaitingInterruptedClocksleep(
    state: ManagedParticipantState,
    interruptedKeys: ReadonlySet<string>,
    interruptedThreadIds: ReadonlySet<string>,
  ): boolean {
    if (state.freshness !== 'fresh') return true
    const members: ManagedParticipantState[] = [
      state,
      ...(state.internalHelpers ?? []).filter(helper => !helper.internalHelperClosed),
    ]
    for (const member of members) {
      if (!interruptedThreadIds.has(member.threadId)) continue
      if (member.freshness !== 'fresh') return true
      if (member.control?.admittedToolCalls.some(call =>
          call.toolName === 'clocksleep' && call.handler === 'other' &&
          interruptedKeys.has(this.clocksleepTargetKey({ threadId: member.threadId, turnId: call.turnId })))) {
        return true
      }
    }
    return false
  }

  private async interruptPureClocksleepTargets(
    rootThreadId: string,
    targets: readonly Readonly<{ threadId: string; turnId: string }>[],
  ): Promise<ManagedParticipantState> {
    for (const target of targets) {
      try {
        await this.request('turn/interrupt', { threadId: target.threadId, turnId: target.turnId })
      } catch (error) {
        if (error instanceof JsonRpcResponseError && error.jsonRpcMethod === 'turn/interrupt' &&
            error.jsonRpcCode === -32600 && error.message === 'no active turn to interrupt') {
          continue
        }
        throw error
      }
    }
    const interruptedKeys = new Set(targets.map(target => this.clocksleepTargetKey(target)))
    const interruptedThreadIds = new Set(targets.map(target => target.threadId))
    const deadline = Date.now() + CodexAppServerBoundary.CLOCKSLEEP_INTERRUPT_SETTLE_TIMEOUT_MS
    let participant = await this.readManagedParticipantState(rootThreadId)
    while (this.managedExecutionRemains(participant) &&
        this.isAwaitingInterruptedClocksleep(participant, interruptedKeys, interruptedThreadIds)) {
      const remainingMs = deadline - Date.now()
      if (remainingMs <= 0) break
      await new Promise(resolve => setTimeout(resolve, Math.min(CodexAppServerBoundary.CLOCKSLEEP_INTERRUPT_POLL_INTERVAL_MS, remainingMs)))
      participant = await this.readManagedParticipantState(rootThreadId)
    }
    return participant
  }

  private async retainFailedManagedActivation(runtime: GoalRuntime, cause: unknown): Promise<never> {
    runtime.acceptingTools = false
    runtime.managed!.lifecycle = 'parking'
    runtime.managed!.signalInactive()
    try { await this.holdManagedContinuation(runtime.threadId, 'paused') }
    catch (error) { throw new AggregateError([cause, error], 'managed activation failed; original execution custody retained with uncertain hold') }
    throw cause
  }

  async parkManagedParticipant(threadId: string, reason: 'operator_stop' | 'usage_limited', plannedPauseId?: string,
    continuingLocalCommands: readonly ManagedParticipantContinuingCommand[] = []): Promise<ManagedParticipantParking> {
    const managed = this.managedParticipant(threadId)
    if (managed.lifecycle === 'retired' || managed.lifecycle === 'retiring') throw new Error('retiring execution cannot be silently converted to a resumable park')
    const runtime = this.activeGoals.get(threadId)
    const queuedRootTurn = managed.queuedRootToolTurn
    if (plannedPauseId !== undefined) {
      if (reason !== 'operator_stop') throw new Error('a planned operational pause requires an operator stop')
      const pauseId = requireNonEmpty(plannedPauseId, 'planned pause ID')
      if (queuedRootTurn && managed.lifecycle === 'active' && runtime?.acceptingTools &&
          !runtime.stopping && !runtime.dynamicOperationController.signal.aborted && runtime.activeTurnId === queuedRootTurn.turnId) {
        queuedRootTurn.plannedPauseId = pauseId
      }
    }
    delete managed.queuedRootToolTurn
    managed.lifecycle = 'parking'
    managed.signalInactive()
    if (runtime) runtime.acceptingTools = false
    await this.holdManagedContinuation(threadId, reason === 'usage_limited' ? 'usageLimited' : 'paused')
    let participant = await this.readManagedParticipantState(threadId)
    if (this.managedExecutionRemains(participant)) {
      const clocksleepTargets = this.pureClocksleepInterruptTargets(participant)
      if (clocksleepTargets.length > 0) {
        participant = await this.interruptPureClocksleepTargets(threadId, clocksleepTargets)
      }
    }
    if (this.managedExecutionRemains(participant)) {
      if (reason === 'usage_limited' && continuingLocalCommands.length > 0
          && participant.control?.helpersCoverage === 'current_family_incarnation' && participant.internalHelpers) {
        const matched = new Set<ManagedParticipantContinuingCommand>()
        const otherWork = this.managedExecutionRemains(participant, (member, command) => {
          const permit = continuingLocalCommands.find(target => member.executionId === target.executionId &&
            member.threadId === target.nativeThreadId && member.control?.custodyId === target.custodyId &&
            command.turnId === target.turnId && command.itemId === target.itemId && command.processId === target.processId)
          if (!permit || command.status !== 'inProgress' || command.exitCode !== null) return false
          matched.add(permit)
          return true
        })
        if (!otherWork && matched.size === continuingLocalCommands.length)
          return { state: 'inference_held_with_local_compute', participant }
      }
      return { state: 'retained_execution', participant }
    }
    // This held execution retains its original live runtime, Session, turn and
    // observation/custody binding. Detached suspended snapshots must not shadow
    // that current owner after an in-place resume or during failed activation.
    // The legacy suspended maps remain for runtimes that were actually removed.
    managed.lifecycle = 'suspended'
    for (const member of this.managedParticipants.values()) {
      if (member.internalHelperParentThreadId && member.identity.executionId === managed.identity.executionId
          && !member.internalHelperClosed && member.lifecycle !== 'retired') {
        member.lifecycle = 'suspended'
      }
    }
    const internalHelpers = participant.internalHelpers?.map(helper =>
      helper.internalHelperClosed || helper.lifecycle === 'retired'
        ? helper
        : { ...helper, lifecycle: 'suspended' as const })
    return {
      state: 'parked',
      participant: {
        ...participant,
        lifecycle: 'suspended',
        ...(internalHelpers ? { internalHelpers } : {}),
      },
    }
  }

  async retireManagedParticipant(threadId: string, options: Readonly<{ interrupt?: boolean }> = {}): Promise<ManagedParticipantRetirement> {
    const managed = this.managedParticipant(threadId)
    if (managed.lifecycle === 'retired') return { state: 'retired', participant: await this.readManagedParticipantState(threadId), stopResult: null }
    const runtime = this.activeGoals.get(threadId)
    managed.lifecycle = 'retiring'
    managed.signalInactive()
    if (runtime) runtime.acceptingTools = false
    // Paused Goal removes native automatic continuation under its goal-state
    // lock. Unlike turn/interrupt it leaves the active turn and commands alive.
    await this.holdManagedContinuation(threadId, 'paused')
    let stopResult: GoalEpochStopResult | null = null
    if (options.interrupt) stopResult = await this.suspendManagedParticipant(threadId, 'operator_stop')
    const participant = await this.readManagedParticipantState(threadId)
    if (this.managedExecutionRemains(participant)) {
      managed.lifecycle = 'retiring'
      return { state: 'retained_execution', participant: { ...participant, lifecycle: 'retiring' }, stopResult }
    }
    if (runtime && this.activeGoals.get(threadId) === runtime) {
      await this.drainRuntimeMessagesAndMaterials(runtime)
      this.terminalStates.set(threadId, structuredClone(this.stateFromRuntime(runtime)))
      // Retirement closes research admission, not the still-live native Session.
      // Keep its exact family/command owner available for the Host's final held
      // readback; stop() validates current custody and removes it after closure.
      runtime.acceptingTools = false
      runtime.stopping = true
      await this.retireAllDescendantOperations(runtime, 'goal_stopped')
    }
    // No native archive or process termination. Host closes the container only
    // after command/result custody and its scientific retirement obligations end.
    managed.lifecycle = 'retired'
    return { state: 'retired', participant: { ...participant, lifecycle: 'retired' }, stopResult }
  }

  async startBoundedGoalEpoch(
    requestInput: BoundedGoalEpochRequest,
    signal?: AbortSignal,
  ): Promise<BoundedGoalEpochIdentity> {
    return this.startParticipant(requestInput, signal)
  }

  private async startParticipant(
    requestInput: BoundedGoalEpochRequest,
    signal?: AbortSignal,
    managed?: ManagedParticipantRequest,
  ): Promise<BoundedGoalEpochIdentity> {
    throwIfCancelled(signal, 'before thread/start')
    const request = this.validateBoundedGoalEpochRequest(requestInput)
    request.managed = managed
    if (this.activeGoals.size !== 0 || this.suspendedStates.size !== 0) {
      throw new Error('this dedicated boundary already owns an active or suspended bounded Goal')
    }
    await this.ensureReady(signal)
    throwIfCancelled(signal, 'before thread/start')
    this.assertInferenceAllowed('thread/start', {})
    const selectedCapabilityRoots = request.selectedCapabilities.localRoots.map(
      ({ id, location }) => ({ id, location }),
    )
    let started: any
    try {
      // thread/start is a durable mutation. Once sent, explicit cancellation waits for
      // its reply so the exact returned thread can be contained rather than forgotten.
      this.participantThreadSubmitted = true
      started = await this.request('thread/start', {
        cwd: request.workspaceRoot,
        approvalPolicy: 'never',
        approvalsReviewer: 'user',
        developerInstructions: request.developerInstructions,
        model: request.expectedModel,
        modelProvider: request.expectedModelProvider,
        allowProviderModelFallback: false,
        config: {
          ...(request.publicReasoningSummary ? { model_reasoning_summary: request.publicReasoningSummary } : {}),
          ...Object.fromEntries(
            Object.entries(goalThreadFeatureConfig(request.selectedCapabilities, request.networkAccess)).map(([name, enabled]) => [
              'features.' + name,
              enabled,
            ]),
          ),
          ...(managed ? managedDelegationThreadConfig(managed, request.reasoningEffort)
            : { ...goalDelegationThreadConfig(), ...nativeAgentRoleThreadConfig(request.nativeAgentRoles) }),
          ...goalCapabilityThreadConfig(
            request.selectedCapabilities,
            request.trustedMcpServerIds,
            request.trustedAppIds,
          ),
          'tools.experimental_request_user_input.enabled': false,
          web_search: request.networkAccess ? 'live' : 'disabled',
        },
        dynamicTools: request.dynamicTools,
        environments: request.environments,
        selectedCapabilityRoots,
        runtimeWorkspaceRoots: [request.workspaceRoot],
        permissions: request.permissionProfileId,
        experimentalRawEvents: true,
        ephemeral: false,
        ...(managed ? { historyMode: 'paginated' } : {}),
      })
    } catch (error) {
      if (signal?.aborted) {
        throw new GoalEpochStartEffectUnknownError(signal.reason, { cause: error })
      }
      throw error
    }
    const result = extractThreadResult(started)
    const threadId = extractThreadId(result)
    if (!threadId) {
      if (signal?.aborted) {
        throw new GoalEpochStartEffectUnknownError(signal.reason)
      }
      throw new Error('thread/start returned no root thread id')
    }
    if (
      (managed && (result.thread?.parentThreadId !== null || result.thread?.ephemeral !== false)) ||
      path.resolve(String(result.cwd)) !== request.workspaceRoot ||
      result.activePermissionProfile?.id !== request.permissionProfileId ||
      result.sandbox?.networkAccess !== request.networkAccess ||
      effectiveModelDrift(
        result,
        request.expectedModelProvider,
        request.expectedModel,
        request.reasoningEffort,
      )
    ) {
      await this.request('thread/archive', { threadId }).catch(() => undefined)
      throw new Error('thread/start did not preserve root Goal containment and model contract')
    }
    if (signal?.aborted) {
      try {
        await this.request('thread/archive', { threadId })
      } catch (error) {
        throw new GoalEpochStartEffectUnknownError(signal.reason, { cause: error })
      }
      throw cancellationError(signal, 'thread/start reconciliation')
    }
    const runtime = this.createGoalRuntime(
      threadId,
      request,
      result.thread?.status ?? null,
      null,
    )
    this.activeGoals.set(threadId, runtime)
    this.observeWorkerState({ rootThreadId: threadId, runtime, descendant: null }, 'registered')
    let signalStopPromise: Promise<GoalEpochStopResult> | null = null
    try {
      if (this.options.onGoalEpochIdentityMaterialized) {
        await this.options.onGoalEpochIdentityMaterialized({
          threadId,
          workspaceRoot: request.workspaceRoot,
        })
      }
      if (runtime.managed) {
        managed = await this.bindManagedParticipant(runtime, request, 'initial')
      }
      throwIfCancelled(signal, 'materialized Goal identity')
      await this.injectInitialGoalContext(threadId, request.initialContextText, signal)
      // thread/goal/set is also a mutation. Drain its exact reply before acting on
      // cancellation so a late activation cannot race after local containment.
      if (managed) {
        // The native opening is now durable. Keep positive evidence only until
        // this exact assignment's first turn/start is attempted.
        if (managed.mode === 'turn') runtime.managed!.unsubmittedInitialTurnSha256 = managedInitialTurnDigest(managed.initialInput!)
        if (!await this.activateManagedParticipant(runtime, managed, true)) return { threadId }
      } else {
      const goalResponse = await this.request('thread/goal/set', {
        threadId,
        objective: request.objective,
        status: 'active',
      })
      const goal = coerceThreadGoal(extractThreadResult(goalResponse).goal)
      if (
        goal.threadId !== threadId ||
        goal.objective !== request.objective ||
        goal.status !== 'active'
      ) {
        throw new Error('thread/goal/set did not preserve the bounded Goal objective')
      }
      this.observeGoalStatus(
        runtime,
        goal,
        'host_issued_mutation',
        'thread/goal/set',
        null,
      )
      }
      if (signal?.aborted) {
        await this.containCancelledGoal(threadId, signal)
        throw cancellationError(signal, 'Goal activation reconciliation')
      }
      const requestSignalStop = (): void => {
        signalStopPromise ??= this.containCancelledGoal(threadId, signal!)
        void signalStopPromise.catch(() => undefined)
      }
      signal?.addEventListener('abort', requestSignalStop, { once: true })
      if (signal?.aborted) {
        requestSignalStop()
      }
      try {
        await (runtime.managed ? Promise.race([runtime.firstTurn, runtime.managed.inactive]) : runtime.firstTurn)
        if (signal?.aborted) {
          requestSignalStop()
          await signalStopPromise
          throw cancellationError(signal, 'first Goal turn')
        }
      } finally {
        signal?.removeEventListener('abort', requestSignalStop)
      }
      return { threadId }
    } catch (error) {
      if (runtime.managed && !(signal?.aborted && isExplicitForceStop(signal))) return this.retainFailedManagedActivation(runtime, error)
      let containmentError: unknown = null
      try {
        await (
          signalStopPromise ??
          (signal?.aborted && runtime.goal !== null
            ? this.containCancelledGoal(threadId, signal)
            : this.stopBoundedGoalEpoch(
                threadId,
                signal?.aborted && isExplicitForceStop(signal)
                  ? 'explicit_force_stop'
                  : 'turn_start_failure',
              ))
        )
      } catch (stopError) {
        containmentError = stopError
      }
      if (containmentError) {
        throw new AggregateError(
          [error, containmentError],
          'bounded Goal start failed and its known root could not be reconciled',
        )
      }
      if (signal?.aborted) {
        throw cancellationError(signal, 'known Goal containment')
      }
      throw error
    }
  }

  async resumeBoundedGoalEpoch(
    threadIdInput: string,
    requestInput: BoundedGoalEpochRequest,
    signal?: AbortSignal,
  ): Promise<BoundedGoalEpochIdentity> {
    return this.resumeParticipant(threadIdInput, requestInput, signal)
  }

  private async resumeParticipant(
    threadIdInput: string,
    requestInput: BoundedGoalEpochRequest,
    signal?: AbortSignal,
    managed?: ManagedParticipantRequest,
    activate = true,
  ): Promise<BoundedGoalEpochIdentity> {
    const freshRecovery = managed !== undefined && !activate && this.freshManagedRecoveryBoundary()
    let threadId: string
    let request: ValidatedBoundedGoalEpochRequest
    let preflightStage: 'request_validation' | 'native_identity_preflight' = 'request_validation'
    try {
      throwIfCancelled(signal, 'before thread/resume')
      threadId = threadIdInput.trim()
      if (!threadId) throw new Error('suspended Goal threadId must be non-empty')
      request = this.validateBoundedGoalEpochRequest(requestInput)
      request.managed = managed
      if (this.activeGoals.size !== 0) throw new Error('this dedicated boundary already owns an active bounded Goal')
      if (this.suspendedStates.size !== 0 && !this.suspendedStates.has(threadId)) {
        throw new Error('this dedicated boundary already owns another suspended bounded Goal')
      }
      if (this.terminalStates.has(threadId)) throw new Error('a terminal bounded Goal cannot be resumed')
      if (this.suspensionErrors.has(threadId)) throw new Error('suspended Goal has not completed safe suspension reconciliation')
      preflightStage = 'native_identity_preflight'
      await this.ensureReady(signal)
      throwIfCancelled(signal, 'before thread/resume')
      if (managed) {
        const retained = this.managedParticipants.get(threadId)
        if (retained && (retained.policyDigest !== this.managedPolicyDigest(request) || retained.identity.executionId !== managed.executionId ||
            retained.identity.mode !== managed.mode || retained.objective !== request.objective)) {
          throw new Error('managed resume differs from the retained execution binding')
        }
        const original = extractThreadResult(await this.request('thread/read', { threadId, includeTurns: false }, signal, 'managed resume identity')).thread
        if (original?.id !== threadId || original.parentThreadId !== null || original.ephemeral !== false ||
            typeof original.cwd !== 'string' || path.resolve(original.cwd) !== request.workspaceRoot) {
          throw new Error('managed resume differs from the original native root or execution workspace')
        }
        // Native resume restores Goal scheduling. Hold the exact persisted Goal
        // before loading its context so the Host callback always precedes cognition.
        const previous = managedGoalFromReply(await this.request('thread/goal/get', { threadId }, signal, 'managed resume preflight'))
        if (!matchesManagedGoal(previous, threadId, request.objective, managed.mode, managed.continuation)) {
          throw new Error('managed resume preflight found a different Goal')
        }
        if (activate && previous?.status === 'complete') throw new Error('completed managed Goal needs a new execution, not implicit reactivation')
        if (managed.mode === 'goal' && previous && ['active', 'blocked'].includes(previous.status)) {
          const held = coerceThreadGoal(extractThreadResult(await this.request('thread/goal/set', { threadId, status: 'paused' })).goal)
          if (held.threadId !== threadId || held.objective !== request.objective || held.status !== 'paused') throw new Error('managed resume could not hold exact Goal scheduling')
        }
        throwIfCancelled(signal, 'managed resume preflight reconciliation')
      } else {
        await this.holdPersistedGoalBeforeResume(threadId, request.objective, signal)
      }
    } catch (error) {
      // Only a fresh, inert recovery before the actual resume submission earns
      // this classification. A rejected/lost resume or a later binding failure
      // can own real native work even before the Host callback has run.
      if (freshRecovery && this.freshManagedRecoveryBoundary()) {
        throw new ManagedParticipantRecoveryPreflightError(error, preflightStage)
      }
      throw error
    }
    // thread/resume is a durable mutation. Drain its exact reply before acting
    // on cancellation so a late resume cannot escape local reconciliation.
    this.participantThreadSubmitted = true
    const resumed = await this.request(
      'thread/resume',
      {
        threadId,
        model: request.expectedModel,
        modelProvider: request.expectedModelProvider,
        cwd: request.workspaceRoot,
        runtimeWorkspaceRoots: [request.workspaceRoot],
        approvalPolicy: 'never',
        approvalsReviewer: 'user',
        permissions: request.permissionProfileId,
        config: {
          // Native recovery restores the original turn's preference unless this override is explicit.
          ...(request.publicReasoningSummary ? { model_reasoning_summary: request.publicReasoningSummary } : {}),
          ...Object.fromEntries(
            Object.entries(goalThreadFeatureConfig(request.selectedCapabilities, request.networkAccess)).map(([name, enabled]) => [
              'features.' + name,
              enabled,
            ]),
          ),
          ...(managed ? managedDelegationThreadConfig(managed, request.reasoningEffort)
            : { ...goalDelegationThreadConfig(), ...nativeAgentRoleThreadConfig(request.nativeAgentRoles) }),
          ...goalCapabilityThreadConfig(
            request.selectedCapabilities,
            request.trustedMcpServerIds,
            request.trustedAppIds,
          ),
          'tools.experimental_request_user_input.enabled': false,
          web_search: request.networkAccess ? 'live' : 'disabled',
        },
        developerInstructions: request.developerInstructions,
        excludeTurns: true,
      },
    )
    if (signal?.aborted && (activate || !managed)) {
      await this.containCancelledResume(
        threadId,
        request,
        null,
        this.suspendedStates.get(threadId)?.goal ?? null,
        signal,
      )
    }
    const result = extractThreadResult(resumed)
    const resumedWorkspaceRoots = Array.isArray(result.runtimeWorkspaceRoots)
      ? result.runtimeWorkspaceRoots
      : []
    if (
      extractThreadId(result) !== threadId ||
      result.thread?.parentThreadId !== null ||
      result.thread?.ephemeral !== false ||
      path.resolve(String(result.cwd)) !== request.workspaceRoot ||
      resumedWorkspaceRoots.length !== 1 ||
      path.resolve(String(resumedWorkspaceRoots[0])) !== request.workspaceRoot ||
      result.approvalPolicy !== 'never' ||
      result.approvalsReviewer !== 'user' ||
      result.activePermissionProfile?.id !== request.permissionProfileId ||
      result.sandbox?.networkAccess !== request.networkAccess ||
      result.modelProvider !== request.expectedModelProvider ||
      result.model !== request.expectedModel ||
      result.reasoningEffort !== request.reasoningEffort ||
      effectiveModelDrift(
        result,
        request.expectedModelProvider,
        request.expectedModel,
        request.reasoningEffort,
      )
    ) {
      throw new Error('thread/resume did not preserve root Goal containment and model contract')
    }
    const goalResponse = await this.request(
      'thread/goal/get',
      { threadId },
    )
    const goal = managedGoalFromReply(goalResponse)
    if (!matchesManagedGoal(goal, threadId, request.objective, managed?.mode ?? 'goal', managed?.continuation)
        || (!managed && goal === null)
        || (goal && !(managed && !activate ? ['usageLimited', 'paused', 'complete'] : ['usageLimited', 'paused']).includes(goal.status))) {
      throw new Error('thread/resume did not recover the exact suspended Goal')
    }
    if (signal?.aborted && (activate || !managed)) {
      await this.containCancelledResume(
        threadId,
        request,
        result.thread?.status ?? null,
        goal,
        signal,
      )
    }
    const priorManagedCoverage = this.managedParticipants.get(threadId)?.commandCoverage
    const runtime = this.createGoalRuntime(
      threadId,
      request,
      result.thread?.status ?? null,
      goal,
    )
    if (runtime.managed) {
      runtime.managed.commandCoverage = priorManagedCoverage ?? 'recovered_partial'
      if (!activate) runtime.managed.lifecycle = 'parking'
    }
    this.suspendedStates.delete(threadId)
    this.suspendedObjectives.delete(threadId)
    this.suspensionErrors.delete(threadId)
    this.activeGoals.set(threadId, runtime)
    this.observeWorkerState({ rootThreadId: threadId, runtime, descendant: null }, 'registered')
    let signalStopPromise: Promise<GoalEpochStopResult> | null = null
    try {
      if (runtime.managed) {
        await this.options.onGoalEpochIdentityMaterialized?.({ threadId, workspaceRoot: request.workspaceRoot })
        managed = await this.bindManagedParticipant(runtime, request, activate ? 'resume' : 'recover')
      }
      if (managed && !activate) {
        runtime.managed!.lifecycle = 'parking'
        runtime.acceptingTools = false
        throwIfCancelled(signal, 'managed recovery binding')
        return { threadId }
      }
      // A continuing root already has its original opening, including after
      // conversion. Only newly attributed Host input may extend that history.
      if (!managed?.continuation) await this.injectInitialGoalContext(threadId, request.initialContextText, signal)
      // Resuming a bounded turn restores custody, not another copy of its initial
      // assignment. The Host reconciles its actual last turn and, when warranted,
      // submits a separately identified continuation through presentParticipantInput.
      if (managed?.mode === 'turn') {
        await this.releaseResumedManagedTurn(runtime, managed)
        throwIfCancelled(signal, 'resumed managed turn release reconciliation')
        return { threadId }
      }
      if (managed) {
        if (!await this.activateManagedParticipant(runtime, managed, goal === null)) return { threadId }
      } else {
      const activatedResponse = await this.request('thread/goal/set', {
        threadId, status: 'active', ...(goal === null && managed ? { objective: request.objective } : {}),
      })
      const activated = coerceThreadGoal(extractThreadResult(activatedResponse).goal)
      if (
        activated.threadId !== threadId ||
        activated.objective !== request.objective ||
        activated.status !== 'active'
      ) {
        throw new Error('thread/goal/set did not reactivate the exact suspended Goal')
      }
      this.observeGoalStatus(
        runtime,
        activated,
        'host_issued_mutation',
        'thread/goal/set',
        null,
      )
      }
      const requestSignalStop = (): void => {
        signalStopPromise ??= this.containCancelledGoal(threadId, signal!)
        void signalStopPromise.catch(() => undefined)
      }
      signal?.addEventListener('abort', requestSignalStop, { once: true })
      if (signal?.aborted) {
        requestSignalStop()
      }
      try {
        await (runtime.managed ? Promise.race([runtime.firstTurn, runtime.managed.inactive]) : runtime.firstTurn)
        if (runtime.stopPromise) {
          await runtime.stopPromise
          throw new Error('resumed Goal returned to suspension before admission opened')
        }
        if (signal?.aborted) {
          requestSignalStop()
          await signalStopPromise
          throw cancellationError(signal, 'resumed Goal first turn')
        }
      } finally {
        signal?.removeEventListener('abort', requestSignalStop)
      }
      return { threadId }
    } catch (error) {
      // Inert recovery has not admitted new cognition. Preserve its exact
      // connection/command custody for reconciliation, including callback loss.
      if (managed && !(signal?.aborted && isExplicitForceStop(signal))) return this.retainFailedManagedActivation(runtime, error)
      const uncertainInitialAppend = error instanceof GoalEpochInitialContextAppendError
      let containmentError: unknown = null
      if (uncertainInitialAppend || this.activeGoals.get(threadId) === runtime) {
        try {
          await (
            uncertainInitialAppend
              ? this.stopBoundedGoalEpoch(
                  threadId,
                  signal?.aborted && isExplicitForceStop(signal)
                    ? 'explicit_force_stop'
                    : 'turn_start_failure',
                )
              : signal?.aborted
                ? signalStopPromise ?? this.containCancelledGoal(threadId, signal)
                : runtime.stopPromise ?? this.stopBoundedGoalEpoch(threadId, 'turn_start_failure')
          )
        } catch (caught) {
          containmentError = caught
        }
      }
      if (containmentError) {
        throw new AggregateError(
          [error, containmentError],
          'suspended Goal resume failed and safe containment also failed',
        )
      }
      if (signal?.aborted && !uncertainInitialAppend) {
        throw cancellationError(signal, 'suspended Goal resume')
      }
      throw error
    }
  }

  async findMaterializedGoalEpoch(
    signal?: AbortSignal,
  ): Promise<BoundedGoalEpochIdentity | null> {
    if (this.activeGoals.size !== 0) {
      throw new Error('materialized Goal discovery requires an empty local boundary')
    }
    await this.ensureReady(signal)
    const workspaceRoot = path.resolve(this.workspaceRoot)
    const matches = new Set<string>()
    let cursor: string | null = null
    const seenNextCursors = new Set<string>()
    while (true) {
      const response = await this.request(
        'thread/list',
        {
          archived: false,
          limit: 100,
          sourceKinds: THREAD_SOURCE_KINDS,
          ...(cursor === null ? {} : { cursor }),
        },
        signal,
        'materialized Goal discovery',
      )
      const page = coerceThreadListPage(response)
      if (
        page.nextCursor !== null &&
        (page.nextCursor === cursor || seenNextCursors.has(page.nextCursor))
      ) {
        throw new Error('thread/list pagination cursor did not advance')
      }
      for (const row of page.data) {
        const thread = asThreadSummary(row)
        if (!thread) {
          throw new Error('thread/list returned an invalid root thread entry')
        }
        if (typeof row?.parentThreadId === 'string' && row.parentThreadId.length > 0) {
          continue
        }
        let candidateCwd = thread.cwd
        if (typeof candidateCwd !== 'string' || candidateCwd.length === 0) {
          const read = coerceThreadReadResult(
            await this.request(
              'thread/read',
              { threadId: thread.id, includeTurns: false },
              signal,
              'materialized Goal discovery',
            ),
          )
          candidateCwd = read.thread.cwd
        }
        if (
          typeof candidateCwd === 'string' &&
          pathIsWithin(workspaceRoot, candidateCwd) &&
          pathIsWithin(candidateCwd, workspaceRoot)
        ) {
          matches.add(thread.id)
        }
      }
      if (page.nextCursor === null) {
        break
      }
      seenNextCursors.add(page.nextCursor)
      cursor = page.nextCursor
    }
    if (matches.size > 1) {
      throw new Error('Goal workspace identifies more than one materialized root thread')
    }
    const [threadId] = matches
    return threadId ? { threadId } : null
  }

  async getThreadGoal(threadId: string): Promise<ThreadGoal | null> {
    const suspended = this.suspendedStates.get(threadId)
    if (suspended) {
      return suspended.goal
    }
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return terminal.goal
    }
    await this.ensureReady()
    let response: any
    try {
      response = await this.request('thread/goal/get', { threadId })
    } catch (error) {
      if (
        error instanceof JsonRpcResponseError &&
        error.jsonRpcMethod === 'thread/goal/get' &&
        error.jsonRpcCode === -32600 &&
        await this.isExactArchivedGoalRoot(threadId)
      ) {
        return null
      }
      throw error
    }
    const goal = extractThreadResult(response).goal
    return goal == null ? null : coerceThreadGoal(goal)
  }

  private descendantStates(runtime: GoalRuntime): GoalEpochDescendantState[] {
    return [...runtime.descendants.values()]
      .map(({ threadId, parentThreadId, activeTurnId, status }) => ({
        threadId,
        parentThreadId,
        activeTurnId,
        status,
      }))
      .sort((left, right) => left.threadId.localeCompare(right.threadId))
  }

  private stateFromRuntime(runtime: GoalRuntime): GoalEpochState {
    return {
      goal: runtime.goal,
      threadStatus: runtime.threadStatus,
      activeTurnId: runtime.activeTurnId,
      descendants: this.descendantStates(runtime),
      nativeMaterialObservations: [...runtime.materials.values()],
    }
  }

  async readGoalEpochState(threadId: string, signal?: AbortSignal): Promise<GoalEpochState> {
    const suspended = this.suspendedStates.get(threadId)
    if (suspended) {
      return structuredClone(suspended)
    }
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return structuredClone(terminal)
    }
    const runtime = this.activeGoals.get(threadId)
    if (!runtime) {
      throw new Error('bounded Goal is not owned by this boundary')
    }
    await this.ensureReady(signal)
    const tolerateReadFailure = async <T>(operation: Promise<T>, fallback: T): Promise<T> => {
      try {
        return await operation
      } catch (error) {
        if (error instanceof GoalEpochCancelledError) {
          throw error
        }
        return fallback
      }
    }
    const [goal, read] = await Promise.all([
      tolerateReadFailure(
        this.request(
          'thread/goal/get',
          { threadId },
          signal,
          'Goal state read',
        ).then((response) => {
          const value = extractThreadResult(response).goal
          return value == null ? null : coerceThreadGoal(value)
        }),
        runtime.goal,
      ),
      tolerateReadFailure(
        this.request(
          'thread/read',
          { threadId, includeTurns: true },
          signal,
          'Goal state read',
        ),
        null,
      ),
    ])
    const thread = extractThreadResult(read)?.thread
    if (thread) {
      runtime.threadStatus = thread.status
      runtime.activeTurnId ??= latestActiveTurnId(thread)
    }
    if (goal) {
      this.observeGoalStatus(runtime, goal, 'readback', 'thread/goal/get', null)
    }
    return structuredClone(this.stateFromRuntime(runtime))
  }

  async pauseAndInterruptGoalEpoch(threadId: string): Promise<GoalEpochStopResult> {
    return this.suspendBoundedGoalEpoch(threadId, undefined, 'operator_stop')
  }

  private async discoverDescendants(runtime: GoalRuntime): Promise<void> {
    const pendingParents = [runtime.threadId]
    const visited = new Set<string>()
    while (pendingParents.length > 0) {
      const parentThreadId = pendingParents.shift()!
      if (visited.has(parentThreadId)) {
        continue
      }
      visited.add(parentThreadId)
      let cursor: string | null = null
      const seenNextCursors = new Set<string>()
      while (true) {
        const response = await this.request('thread/list', {
          parentThreadId,
          archived: false,
          limit: 100,
          sourceKinds: THREAD_SOURCE_KINDS,
          ...(cursor === null ? {} : { cursor }),
        })
        const page = coerceThreadListPage(response)
        if (
          page.nextCursor !== null &&
          (page.nextCursor === cursor || seenNextCursors.has(page.nextCursor))
        ) {
          throw new Error('thread/list pagination cursor did not advance')
        }
        for (const row of page.data) {
          if (typeof row?.id !== 'string') {
            throw new Error('thread/list returned an invalid descendant entry')
          }
          const child = this.registerDescendant(row.id, parentThreadId)
          if (child?.descendant) {
            pendingParents.push(row.id)
          }
        }
        if (page.nextCursor === null) {
          break
        }
        seenNextCursors.add(page.nextCursor)
        cursor = page.nextCursor
      }
    }
  }

  private async currentTurnId(threadId: string, fallback: string | null): Promise<string | null> {
    if (fallback) {
      return fallback
    }
    const response = await this.request('thread/read', { threadId, includeTurns: true }).catch(() => null)
    return latestActiveTurnId(extractThreadResult(response)?.thread)
  }

  private async containThreads(runtime: GoalRuntime): Promise<{
    descendantsContained: number
    rootInterruptedTurnId: string | null
    appServerTerminated: boolean
  }> {
    let appServerTerminated = false
    try {
      await this.discoverDescendants(runtime)
    } catch {
      appServerTerminated = true
    }
    const descendants = [...runtime.descendants.values()].sort(
      (left, right) => right.depth - left.depth,
    )
    try {
      for (const descendant of descendants) {
        const turnId = await this.currentTurnId(descendant.threadId, descendant.activeTurnId)
        if (turnId) {
          await this.request('turn/interrupt', { threadId: descendant.threadId, turnId })
        }
        await this.request('thread/archive', { threadId: descendant.threadId })
        descendant.activeTurnId = null
        descendant.status = 'archived'
      }
      const rootTurnId = await this.currentTurnId(runtime.threadId, runtime.activeTurnId)
      if (rootTurnId) {
        if (runtime.diagnostic.blockedTurnId !== null) {
          runtime.diagnostic.hostInterventionAfterBlocked = true
        }
        this.emitGoalEpochDiagnostic(runtime, {
          kind: 'host_turn_interrupt_requested',
          turnId: rootTurnId,
          transitionSource: 'host_issued_mutation',
          hostTurnInterruptRequested: true,
        })
        await this.request('turn/interrupt', { threadId: runtime.threadId, turnId: rootTurnId })
      }
      runtime.activeTurnId = null
      return {
        descendantsContained: descendants.length,
        rootInterruptedTurnId: rootTurnId,
        appServerTerminated,
      }
    } catch {
      appServerTerminated = true
      return {
        descendantsContained: descendants.filter((item) => item.status === 'archived').length,
        rootInterruptedTurnId: runtime.activeTurnId,
        appServerTerminated,
      }
    }
  }

  private async holdPersistedGoalBeforeResume(
    threadId: string,
    expectedObjective: string,
    signal?: AbortSignal,
  ): Promise<void> {
    // A native resume can restore automatic Goal scheduling. Read the persisted
    // Goal directly and hold it before loading any context, including recovery
    // through an older process that cannot admit new Ultra inference.
    const response = extractThreadResult(await this.request('thread/goal/get', { threadId }, signal, 'Goal recovery preflight'))
    if (!Object.prototype.hasOwnProperty.call(response, 'goal') || response.goal === undefined) {
      throw new Error('Goal recovery could not establish persisted scheduling state')
    }
    if (response.goal === null) return
    const previous = coerceThreadGoal(response.goal)
    if (previous.threadId !== threadId || previous.objective !== expectedObjective) {
      throw new Error('recovered Goal differs from its durable objective')
    }
    if (!['active', 'blocked'].includes(previous.status)) return
    const held = coerceThreadGoal(extractThreadResult(await this.request('thread/goal/set', {
      threadId, status: 'paused',
    }, signal, 'hold Goal before recovery')).goal)
    if (held.threadId !== threadId || held.objective !== expectedObjective || held.status !== 'paused') {
      throw new Error('Goal recovery could not hold exact persisted scheduling')
    }
  }

  private async reconstructRecoveryRuntime(
    threadId: string,
    recovery: DeadRunnerRecoveryRequest,
  ): Promise<GoalRuntime | null> {
    if (!this.options.goalPolicy) {
      throw new Error('dead-runner Goal recovery requires a process-wide Goal policy')
    }
    const normalizedPolicy = normalizeGoalProcessConfig(
      this.options.goalPolicy,
      this.workspaceRoot,
    )
    await this.holdPersistedGoalBeforeResume(threadId, recovery.expectedObjective)
    try {
      this.participantThreadSubmitted = true
      await this.request('thread/resume', { threadId, cwd: path.resolve(this.workspaceRoot) })
    } catch (error) {
      if (recovery.phase === 'pending') {
        await this.invokeScopedStopCallback(this.stopContext(threadId, null, 'dead_runner_recovery'))
        return null
      }
      throw error
    }
    const goal = await this.getThreadGoal(threadId)
    if (goal && goal.objective !== recovery.expectedObjective) {
      throw new Error('recovered Goal differs from its durable objective')
    }
    const firstTurn = deferred<string>()
    void firstTurn.promise.catch(() => undefined)
    const runtime: GoalRuntime = {
      threadId,
      workspaceRoot: path.resolve(this.workspaceRoot),
      expectedObjective: recovery.expectedObjective,
      expectedModelProvider: normalizedPolicy.expectedModelProvider,
      expectedModel: normalizedPolicy.expectedModel,
      reasoningEffort: normalizedPolicy.reasoningEffort,
      organicHelperReasoningEffort: normalizedPolicy.organicHelperReasoningEffort,
      goal,
      threadStatus: null,
      activeTurnId: null,
      toolNames: new Set(),
      acceptingTools: false,
      stopping: false,
      dynamicOperationController: new AbortController(),
      materialOperationController: new AbortController(),
      stopPromise: null,
      transitionKind: null,
      firstTurn: firstTurn.promise,
      resolveFirstTurn: firstTurn.resolve,
      rejectFirstTurn: firstTurn.reject,
      descendants: new Map(),
      pendingAgentMessages: [],
      materials: new Map(),
      pendingMaterials: new Map(),
      diagnostic: {
        sequence: 0,
        blockedTurnId: null,
        errorTurnId: null,
        sameTurnActivityAfterBlockedEmitted: false,
        sameTurnActivityAfterErrorEmitted: false,
        hostInterventionAfterBlocked: false,
        pendingReadbackTransition: null,
      },
    }
    this.activeGoals.set(threadId, runtime)
    this.observeWorkerState({ rootThreadId: threadId, runtime, descendant: null }, 'registered')
    return runtime
  }

  private async isExactArchivedGoalRoot(threadId: string): Promise<boolean> {
    const workspaceRoot = path.resolve(this.workspaceRoot)
    let cursor: string | null = null
    const seenNextCursors = new Set<string>()
    while (true) {
      const response = await this.request('thread/list', {
        archived: true,
        limit: 100,
        sourceKinds: THREAD_SOURCE_KINDS,
        ...(cursor === null ? {} : { cursor }),
      })
      const page = coerceThreadListPage(response)
      if (
        page.nextCursor !== null &&
        (page.nextCursor === cursor || seenNextCursors.has(page.nextCursor))
      ) {
        throw new Error('thread/list pagination cursor did not advance')
      }
      for (const row of page.data) {
        const thread = asThreadSummary(row)
        if (!thread) {
          throw new Error('thread/list returned an invalid archived thread entry')
        }
        if (thread.id !== threadId) {
          continue
        }
        if (typeof row?.parentThreadId === 'string' && row.parentThreadId.length > 0) {
          throw new Error('archived Goal identity resolves to a descendant thread')
        }
        let candidateCwd = thread.cwd
        if (typeof candidateCwd !== 'string' || candidateCwd.length === 0) {
          const read = coerceThreadReadResult(
            await this.request('thread/read', { threadId, includeTurns: false }),
          )
          if (read.thread.id !== threadId) {
            throw new Error('thread/read returned the wrong archived Goal identity')
          }
          candidateCwd = read.thread.cwd
        }
        if (
          typeof candidateCwd !== 'string' ||
          !pathIsWithin(workspaceRoot, candidateCwd) ||
          !pathIsWithin(candidateCwd, workspaceRoot)
        ) {
          throw new Error('archived Goal differs from its durable workspace')
        }
        return true
      }
      if (page.nextCursor === null) {
        return false
      }
      seenNextCursors.add(page.nextCursor)
      cursor = page.nextCursor
    }
  }

  async suspendBoundedGoalEpoch(
    threadId: string,
    recovery?: DeadRunnerRecoveryRequest,
    requestedReason: GoalEpochSuspensionReason = 'usage_limited',
  ): Promise<GoalEpochStopResult> {
    const suspended = this.suspendedStates.get(threadId)
    if (suspended) {
      const suspensionError = this.suspensionErrors.get(threadId)
      if (suspensionError) {
        throw suspensionError
      }
      return {
        threadId,
        goal: suspended.goal,
        interruptedTurnId: null,
        goalCleared: false,
        descendantsContained: suspended.descendants.length,
        appServerTerminated: false,
      }
    }
    if (this.terminalStates.has(threadId)) {
      throw new Error('a terminal bounded Goal cannot be converted into a suspension')
    }
    await this.ensureReady()
    let runtime: GoalRuntime | null | undefined = this.activeGoals.get(threadId)
    if (!runtime) {
      if (!recovery) {
        throw new Error('bounded Goal epoch is not active in this boundary')
      }
      runtime = await this.reconstructRecoveryRuntime(threadId, recovery)
      if (!runtime) {
        throw new Error('suspended Goal recovery found no materialized root thread')
      }
    }
    if (runtime.stopPromise) {
      return runtime.stopPromise
    }
    await this.closeAdmission(runtime, 'goal_suspended')
    runtime.rejectFirstTurn(
      new Error('bounded Goal suspended before its first turn: ' + requestedReason),
    )
    this.cancelRuntimeDynamicOperations(
      runtime,
      'bounded Goal owner operation cancelled: ' + requestedReason,
    )
    const suspensionWork = (async () => {
      await this.drainRuntimeMessagesAndMaterials(runtime!)
      let goalError: unknown = null
      let goal = await this.getThreadGoal(threadId).catch((error) => {
        goalError = error
        return runtime!.goal
      })
      const reason: GoalEpochSuspensionReason =
        !runtime!.managed?.continuation && goal?.status === 'usageLimited' ? 'usage_limited' : requestedReason
      const targetStatus: ThreadGoalStatus =
        reason === 'usage_limited' ? 'usageLimited' : 'paused'
      let callbackError: unknown = null
      try {
        await this.invokeScopedStopCallback(
          this.stopContext(threadId, runtime!.activeTurnId, reason),
        )
      } catch (error) {
        callbackError = error
      }
      if (runtime!.managed?.continuation && !matchesManagedGoal(goal, threadId, runtime!.expectedObjective, 'turn', runtime!.managed.continuation)) {
        goalError = new Error('managed suspension found a different native Goal')
      } else if (goal && goal.objective !== runtime!.expectedObjective) {
        goalError = new Error('suspended Goal differs from its bounded objective')
      } else if (runtime!.managed?.identity.mode !== 'turn' && goal?.status !== targetStatus) {
        try {
          const suspendedGoal = await this.request('thread/goal/set', {
            threadId,
            status: targetStatus,
          })
          goal = coerceThreadGoal(extractThreadResult(suspendedGoal).goal)
          if (
            goal.threadId !== threadId ||
            goal.objective !== runtime!.expectedObjective ||
            goal.status !== targetStatus
          ) {
            throw new Error('thread/goal/set did not preserve the suspended Goal')
          }
          this.observeGoalStatus(
            runtime!,
            goal,
            'host_issued_mutation',
            'thread/goal/set',
            null,
          )
        } catch (error) {
          goalError = error
        }
      }
      if (goal) runtime!.goal = runtime!.managed?.continuation ? goal : { ...goal, status: targetStatus }
      const containment = await this.containThreads(runtime!)
      await this.drainRuntimeMessagesAndMaterials(runtime!)
      if (goalError) {
        containment.appServerTerminated = true
      }
      if (containment.appServerTerminated) {
        await this.terminateDedicatedAppServer(
          'suspended Goal containment required process termination',
        )
      }
      this.suspendedStates.set(
        threadId,
        structuredClone(this.stateFromRuntime(runtime!)),
      )
      this.suspendedObjectives.set(threadId, runtime!.expectedObjective)
      if (runtime!.managed) runtime!.managed.lifecycle = 'suspended'
      await this.removeRuntime(threadId)
      const result: GoalEpochStopResult = {
        threadId,
        goal: runtime!.goal,
        interruptedTurnId: containment.rootInterruptedTurnId,
        goalCleared: false,
        descendantsContained: containment.descendantsContained,
        appServerTerminated: containment.appServerTerminated,
      }
      const errors = [callbackError, goalError].filter((error) => error !== null)
      if (errors.length > 0) {
        const suspensionError = new AggregateError(
          errors,
          'Goal was locally suspended with reconciliation errors',
        )
        this.suspensionErrors.set(threadId, suspensionError)
        throw suspensionError
      }
      this.suspensionErrors.delete(threadId)
      return result
    })()
    const suspensionPromise = suspensionWork.catch((error) => {
      if (
        this.activeGoals.get(threadId) === runtime &&
        runtime!.transitionKind === 'suspending' &&
        runtime!.stopPromise === suspensionPromise
      ) {
        runtime!.stopPromise = null
        runtime!.transitionKind = null
      }
      throw error
    })
    runtime.transitionKind = 'suspending'
    runtime.stopPromise = suspensionPromise
    return suspensionPromise
  }

  async stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recovery?: DeadRunnerRecoveryRequest,
  ): Promise<GoalEpochStopResult> {
    const suspended = this.suspendedStates.get(threadId)
    if (suspended) {
      if (reason === 'usage_limited' || reason === 'boundary_shutdown' ||
          (this.managedParticipants.get(threadId)?.continuation && reason !== 'explicit_force_stop')) {
        // The original turn has already been contained. Never reload an
        // Apeiros thread through Goal-epoch reconstruction on terminal cleanup.
        if (reason !== 'usage_limited' && reason !== 'boundary_shutdown') {
          const error = this.suspensionErrors.get(threadId)
          if (error) throw error
          await this.invokeScopedStopCallback(this.stopContext(threadId, null, reason))
          this.terminalStates.set(threadId, structuredClone(suspended))
          this.suspendedStates.delete(threadId)
          this.suspendedObjectives.delete(threadId)
        }
        return {
          threadId,
          goal: suspended.goal,
          interruptedTurnId: null,
          goalCleared: false,
          descendantsContained: suspended.descendants.length,
          appServerTerminated: false,
        }
      }
      if (reason === 'explicit_force_stop') {
        this.suspendedStates.delete(threadId)
        this.suspendedObjectives.delete(threadId)
        this.suspensionErrors.delete(threadId)
        await this.forceTerminateDedicatedAppServer(
          'explicit force-stop interrupted Goal suspension',
        )
        await this.invokeScopedStopCallback(this.stopContext(threadId, null, reason))
        this.terminalStates.set(threadId, structuredClone(suspended))
        return {
          threadId,
          goal: suspended.goal,
          interruptedTurnId: null,
          goalCleared: false,
          descendantsContained: suspended.descendants.length,
          appServerTerminated: true,
        }
      }
      this.suspendedStates.delete(threadId)
      const expectedObjective = this.suspendedObjectives.get(threadId)
      this.suspendedObjectives.delete(threadId)
      const suspensionError = this.suspensionErrors.get(threadId)
      this.suspensionErrors.delete(threadId)
      try {
        await this.ensureReady()
        const reconstructed = await this.reconstructRecoveryRuntime(threadId, {
          phase: 'registered',
          expectedObjective: expectedObjective ?? suspended.goal?.objective ?? '',
        })
        if (!reconstructed) {
          throw new Error('suspended Goal terminal containment found no materialized root thread')
        }
      } catch (error) {
        this.suspendedStates.set(threadId, suspended)
        if (expectedObjective !== undefined) {
          this.suspendedObjectives.set(threadId, expectedObjective)
        }
        if (suspensionError) {
          this.suspensionErrors.set(threadId, suspensionError)
        }
        throw error
      }
    }
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return {
        threadId,
        goal: terminal.goal,
        interruptedTurnId: null,
        goalCleared: !this.managedParticipants.get(threadId)?.continuation && terminal.goal === null,
        descendantsContained: terminal.descendants.length,
        appServerTerminated: false,
      }
    }
    await this.ensureReady()
    let runtime: GoalRuntime | null | undefined = this.activeGoals.get(threadId)
    if (!runtime) {
      if (!recovery) {
        throw new Error('bounded Goal epoch is not active in this boundary')
      }
      if (
        (reason === 'owner_checkpoint' || reason === 'dead_runner_recovery') &&
        await this.isExactArchivedGoalRoot(threadId)
      ) {
        await this.invokeScopedStopCallback(this.stopContext(threadId, null, reason))
        const result: GoalEpochStopResult = {
          threadId,
          goal: null,
          interruptedTurnId: null,
          goalCleared: false,
          descendantsContained: 0,
          appServerTerminated: false,
        }
        this.terminalStates.set(threadId, {
          goal: null,
          threadStatus: 'archived',
          activeTurnId: null,
          descendants: [],
          nativeMaterialObservations: [],
        })
        return result
      }
      runtime = await this.reconstructRecoveryRuntime(threadId, recovery)
      if (!runtime) {
        const result: GoalEpochStopResult = {
          threadId,
          goal: null,
          interruptedTurnId: null,
          goalCleared: false,
          descendantsContained: 0,
          appServerTerminated: false,
        }
        this.terminalStates.set(threadId, {
          goal: null,
          threadStatus: null,
          activeTurnId: null,
          descendants: [],
          nativeMaterialObservations: [],
        })
        return result
      }
    }
    if (runtime.stopPromise) {
      if (
        runtime.transitionKind === 'suspending' &&
        reason !== 'usage_limited' &&
        reason !== 'boundary_shutdown'
      ) {
        this.cancelRuntimeOperations(runtime, 'bounded Goal operation cancelled: ' + reason)
        if (reason === 'explicit_force_stop') {
          await this.forceTerminateDedicatedAppServer(
            'explicit force-stop interrupted an in-flight Goal suspension',
          )
        }
        let suspensionError: unknown = null
        try {
          await runtime.stopPromise
        } catch (error) {
          suspensionError = error
        }
        let terminalResult: GoalEpochStopResult
        try {
          terminalResult = await this.stopBoundedGoalEpoch(threadId, reason, recovery)
        } catch (error) {
          if (suspensionError) {
            throw new AggregateError(
              [suspensionError, error],
              'Goal suspension and requested terminal containment both reported errors',
            )
          }
          throw error
        }
        if (suspensionError) {
          throw new AggregateError(
            [suspensionError],
            'requested terminal containment completed after Goal suspension reported an error',
          )
        }
        return terminalResult
      }
      return runtime.stopPromise
    }
    runtime.stopping = true
    runtime.acceptingTools = false
    await this.retireAllDescendantOperations(runtime, 'goal_stopped')
    runtime.rejectFirstTurn(new Error('bounded Goal stopped before its first turn: ' + reason))
    const ownerCheckpoint = reason === 'owner_checkpoint'
    const explicitForceStop = reason === 'explicit_force_stop'
    if (ownerCheckpoint) {
      this.cancelRuntimeDynamicOperations(runtime, 'bounded Goal owner operation cancelled: ' + reason)
    } else {
      this.cancelRuntimeOperations(runtime, 'bounded Goal operation cancelled: ' + reason)
    }
    const stopPromise = (async () => {
      let containment = {
        descendantsContained: runtime!.descendants.size,
        rootInterruptedTurnId: runtime!.activeTurnId,
        appServerTerminated: explicitForceStop,
      }
      if (explicitForceStop) {
        await this.forceTerminateDedicatedAppServer(
          'explicit force-stop terminated the active Goal App Server',
        )
        runtime!.activeTurnId = null
        for (const descendant of runtime!.descendants.values()) {
          descendant.activeTurnId = null
        }
      } else if (ownerCheckpoint) {
        await this.drainRuntimeMessagesAndMaterials(runtime!)
      } else {
        await this.drainRuntimeMessages()
        await Promise.all([...runtime!.pendingMaterials.values()])
      }
      let callbackError: unknown = null
      try {
        await this.invokeScopedStopCallback(this.stopContext(threadId, runtime!.activeTurnId, reason))
      } catch (error) {
        callbackError = error
      }
      if (!explicitForceStop) {
        containment = await this.containThreads(runtime!)
      }
      if (ownerCheckpoint && !explicitForceStop) {
        await this.drainRuntimeMessagesAndMaterials(runtime!)
      }
      let goal = explicitForceStop
        ? runtime!.goal
        : await this.getThreadGoal(threadId).catch(() => runtime!.goal)
      // The retained Goal keeps its original state and accounting even on a
      // terminal stop or consistency fence.
      const continuing = runtime!.managed?.continuation
      if (!continuing && goal && ownerCheckpoint) {
        goal = { ...goal, status: 'complete' }
      } else if (!continuing && !explicitForceStop && goal?.status === 'active') {
        const paused = await this.request('thread/goal/set', { threadId, status: 'paused' }).catch(
          () => null,
        )
        if (paused) {
          goal = coerceThreadGoal(extractThreadResult(paused).goal)
          this.observeGoalStatus(
            runtime!,
            goal,
            'host_issued_mutation',
            'thread/goal/set',
            null,
          )
        }
      }
      if (!continuing && goal && reason === 'usage_limited') {
        goal = { ...goal, status: 'usageLimited' }
      }
      runtime!.goal = goal
      let goalCleared = false
      if (!explicitForceStop && !continuing) {
        try {
          goalCleared = await this.clearThreadGoal(threadId)
        } catch {
          containment.appServerTerminated = true
        }
        try {
          await this.request('thread/archive', { threadId })
        } catch {
          containment.appServerTerminated = true
        }
      }
      if (containment.appServerTerminated && !explicitForceStop) {
        await this.terminateDedicatedAppServer('Goal containment required process termination')
      }
      this.saveTerminalState(runtime!)
      await this.removeRuntime(threadId)
      const result = {
        threadId,
        goal,
        interruptedTurnId: containment.rootInterruptedTurnId,
        goalCleared,
        descendantsContained: containment.descendantsContained,
        appServerTerminated: containment.appServerTerminated,
      }
      if (callbackError) {
        throw new AggregateError(
          [callbackError],
          'bounded Goal was locally contained after its owner stop callback failed',
        )
      }
      return result
    })()
    runtime.transitionKind = 'stopping'
    runtime.stopPromise = stopPromise
    return stopPromise
  }

  async finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState> {
    if (this.managedParticipants.get(threadId)?.continuation) throw new Error('Apeiros owns participant retirement')
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return structuredClone(terminal)
    }
    const runtime = this.activeGoals.get(threadId)
    if (!runtime || runtime.stopPromise) {
      throw new Error('bounded Goal epoch is unavailable for successful finalization')
    }
    runtime.acceptingTools = false
    runtime.stopping = true
    await this.retireAllDescendantOperations(runtime, 'goal_finalized')
    await this.drainRuntimeMessages()
    if (runtime.stopPromise || this.activeGoals.get(threadId) !== runtime) {
      throw new Error('bounded Goal entered containment during successful finalization')
    }
    const toolPrefix = threadId + '\u0000'
    await Promise.all(
      [...this.dynamicToolCalls.entries()]
        .filter(([key]) => key.startsWith(toolPrefix))
        .map(([, cached]) => cached.result),
    )
    await Promise.all([...runtime.pendingMaterials.values()])
    if (runtime.stopPromise || this.activeGoals.get(threadId) !== runtime) {
      throw new Error('bounded Goal entered containment during successful finalization')
    }
    const goal = await this.getThreadGoal(threadId).catch(() => runtime.goal)
    if (
      goal?.status !== 'complete' &&
      !(goal?.status === 'blocked' && runtime.activeTurnId === null)
    ) {
      throw new Error('bounded Goal has not reached an inert terminal state')
    }
    runtime.goal = goal
    const containment = await this.containThreads(runtime)
    if (containment.appServerTerminated) {
      await this.terminateDedicatedAppServer('completed Goal cleanup required process termination')
    } else {
      await this.clearThreadGoal(threadId).catch(() => false)
      await this.request('thread/archive', { threadId }).catch(async () => {
        await this.terminateDedicatedAppServer('completed Goal root archive failed')
      })
    }
    this.saveTerminalState(runtime)
    await this.removeRuntime(threadId)
    return structuredClone(this.terminalStates.get(threadId)!)
  }

  private saveTerminalState(runtime: GoalRuntime): void {
    this.terminalStates.set(runtime.threadId, structuredClone(this.stateFromRuntime(runtime)))
  }

  private async closeAdmission(
    runtime: GoalRuntime,
    reason: 'root_checkpoint' | 'goal_suspended' | 'boundary_process_exit',
  ): Promise<void> {
    runtime.acceptingTools = false
    runtime.stopping = true
    await this.retireAllDescendantOperations(runtime, reason)
  }

  private async drainRuntimeMessagesAndMaterials(runtime: GoalRuntime): Promise<void> {
    for (;;) {
      const queued = this.messageQueue
      // Retain the actual in-flight custody promises: they remove themselves
      // when settled, but a failed drain must still surface to its caller.
      const materials = [...runtime.pendingMaterials.values()]
      await this.drainRuntimeMessages()
      await Promise.all(materials)
      await Promise.all([...runtime.pendingMaterials.values()])
      if (queued === this.messageQueue && runtime.pendingMaterials.size === 0) {
        return
      }
    }
  }

  private cancelRuntimeDynamicOperations(runtime: GoalRuntime, reason: string): void {
    if (!runtime.dynamicOperationController.signal.aborted) {
      runtime.dynamicOperationController.abort(new Error(reason))
    }
  }

  private cancelRuntimeOperations(runtime: GoalRuntime, reason: string): void {
    this.cancelRuntimeDynamicOperations(runtime, reason)
    if (!runtime.materialOperationController.signal.aborted) {
      runtime.materialOperationController.abort(new Error(reason))
    }
  }

  private async removeRuntime(threadId: string): Promise<void> {
    const runtime = this.activeGoals.get(threadId)
    if (runtime) {
      runtime.acceptingTools = false
      runtime.stopping = true
      await this.retireAllDescendantOperations(runtime, 'runtime_removed')
      this.observeWorkerState({ rootThreadId: threadId, runtime, descendant: null }, 'status', 'removed')
      for (const descendant of runtime.descendants.values()) {
        this.observeWorkerState({ rootThreadId: threadId, runtime, descendant }, 'status', 'removed')
      }
      this.activeGoals.delete(threadId)
    }
    const prefix = threadId + '\u0000'
    for (const key of this.dynamicToolCalls.keys()) {
      if (key.startsWith(prefix)) {
        this.dynamicToolCalls.delete(key)
      }
    }
  }

  async waitForFatalBoundaryFence(): Promise<void> {
    await this.fatalFencePromise
    if (this.fatalFenceError) {
      throw this.fatalFenceError
    }
  }

  async clearThreadGoal(threadId: string): Promise<boolean> {
    if (this.managedParticipants.get(threadId)?.continuation) throw new Error('Apeiros continuation cannot clear native Goals')
    await this.ensureReady()
    const response = await this.request('thread/goal/clear', { threadId })
    const cleared = extractThreadResult(response).cleared
    if (typeof cleared !== 'boolean') {
      throw new Error('thread/goal/clear returned the wrong shape')
    }
    return cleared
  }

  isReady(): boolean {
    return this.ready
  }

  getReadyReason(): string | null {
    return this.readyReason
  }

  async sanityCheck(signal?: AbortSignal): Promise<void> {
    const result = await this.request('config/read', {}, signal, 'boundary startup')
    if (!extractResult(result)?.config) {
      throw new Error('boundary sanity check did not return config')
    }
  }

  async listProjects(): Promise<CodexNativeProject[]> {
    await this.ensureReady()
    const projects: CodexNativeProject[] = []
    const ids = new Set<string>()
    const cursors = new Set<string>()
    let cursor: string | null = null
    while (true) {
      const page = extractResult(await this.request('project/list', { limit: 100, ...(cursor === null ? {} : { cursor }) }))
      if (!page || !Array.isArray(page.data) || (page.nextCursor != null && typeof page.nextCursor !== 'string')) throw new Error('project/list returned an invalid page')
      for (const project of page.data) {
        if (!project || typeof project.id !== 'string' || !project.id || ids.has(project.id)
          || typeof project.name !== 'string' || !project.name || !Array.isArray(project.roots)
          || project.roots.some((root: any) => !root || typeof root.path !== 'string' || !root.path)) throw new Error('project/list returned an invalid project')
        ids.add(project.id)
        projects.push({ id: project.id, name: project.name, roots: project.roots.map((root: { path: string }) => ({ path: root.path })) })
      }
      if (page.nextCursor == null) return projects
      if (!page.nextCursor || cursors.has(page.nextCursor)) throw new Error('project/list pagination cursor did not advance')
      cursors.add(page.nextCursor)
      cursor = page.nextCursor
    }
  }

  async listThreads(): Promise<CodexRawThreadSummary[]> {
    await this.ensureReady()
    const threads: CodexRawThreadSummary[] = []
    let cursor: string | null = null
    const seenNextCursors = new Set<string>()
    while (true) {
      const page = coerceThreadListPage(
        await this.request('thread/list', {
          limit: 100,
          ...(cursor === null ? {} : { cursor }),
        }),
      )
      if (
        page.nextCursor !== null &&
        (page.nextCursor === cursor || seenNextCursors.has(page.nextCursor))
      ) {
        throw new Error('thread/list pagination cursor did not advance')
      }
      for (const row of page.data) {
        const thread = asThreadSummary(row)
        if (!thread) {
          throw new Error('thread/list returned an invalid thread entry')
        }
        threads.push(thread)
      }
      if (page.nextCursor === null) {
        return threads
      }
      seenNextCursors.add(page.nextCursor)
      cursor = page.nextCursor
    }
  }

  async readThread(threadId: string, includeTurns = true): Promise<CodexRawThreadReadResult> {
    await this.ensureReady()
    return coerceThreadReadResult(
      await this.request('thread/read', { threadId, includeTurns }),
    )
  }

  async resumeThread(threadId: string): Promise<void> {
    if (this.options.goalPolicy) {
      throw new Error('generic thread resume is disabled inside a bounded Goal boundary')
    }
    await this.ensureReady()
    if (this.resumedThreadIds.has(threadId)) {
      return
    }
    this.participantThreadSubmitted = true
    await this.request('thread/resume', { threadId, cwd: this.workspaceRoot })
    this.resumedThreadIds.add(threadId)
  }

  async createThread(prompt: string): Promise<CreateThreadResponse> {
    if (this.options.goalPolicy) {
      throw new Error('generic thread creation is disabled inside a bounded Goal boundary')
    }
    await this.ensureReady()
    this.participantThreadSubmitted = true
    const started = await this.request('thread/start', {
      cwd: this.workspaceRoot,
      approvalPolicy: 'never',
      sandbox: 'workspace-write',
      experimentalRawEvents: false,
      persistExtendedHistory: true,
    })
    const threadId = extractThreadId(extractResult(started))
    if (!threadId) {
      throw new Error('thread/start did not return a thread id')
    }
    const turn = await this.request('turn/start', {
      threadId,
      cwd: this.workspaceRoot,
      approvalPolicy: 'never',
      input: [{ type: 'text', text: prompt, text_elements: [] }],
    })
    return { threadId, turnId: extractTurnId(extractResult(turn)) }
  }

  async submitPrompt(threadId: string, prompt: string): Promise<SubmitPromptResponse> {
    if (this.options.goalPolicy) {
      throw new Error('generic prompt submission is disabled inside a bounded Goal boundary')
    }
    await this.ensureReady()
    const turn = await this.request('turn/start', {
      threadId,
      cwd: this.workspaceRoot,
      approvalPolicy: 'never',
      input: [{ type: 'text', text: prompt, text_elements: [] }],
    })
    return { threadId, turnId: extractTurnId(extractResult(turn)) }
  }

  subscribe(listener: (message: any) => void): () => void {
    this.on('notification', listener)
    return () => this.off('notification', listener)
  }

  private async stopNativeAppServerProcess(signal: NodeJS.Signals = 'SIGTERM'): Promise<void> {
    const child = this.child
    if (!child || this.childClosed) {
      return
    }
    const closed = new Promise<void>((resolve) => child.once('close', () => resolve()))
    if (
      child.exitCode === null &&
      child.signalCode === null &&
      (signal === 'SIGKILL' || !child.killed)
    ) {
      // A false return can race a natural child exit. `close` is the authoritative
      // lifecycle edge because it also proves the stdio streams have drained.
      child.kill(signal)
    }
    await closed
  }

  private async terminateDedicatedAppServer(reason: string): Promise<void> {
    this.intentionalTerminationReason = reason
    this.ready = false
    this.readyReason = reason
    await this.stopNativeAppServerProcess()
    this.cancelPendingRequests(reason)
  }

  private async forceTerminateDedicatedAppServer(reason: string): Promise<void> {
    this.intentionalTerminationReason = reason
    this.ready = false
    this.readyReason = reason
    await this.stopNativeAppServerProcess('SIGKILL')
    this.cancelPendingRequests(reason)
  }

  async stop(): Promise<void> {
    // Closing a parked managed Session is physical custody release, not Goal
    // termination. Validate every retained managed runtime before any shutdown
    // effect; failure must not fall through to the unconditional process close.
    const managedClosures = new Map<string, ManagedParticipantState>()
    for (const runtime of this.activeGoals.values()) {
      if (!runtime.managed) continue
      if (runtime.stopPromise !== null) throw new Error('Managed participant has an unresolved lifecycle operation')
      await this.drainRuntimeMessagesAndMaterials(runtime)
      const actual = await this.readManagedParticipantState(runtime.threadId)
      if (this.managedExecutionRemains(actual) || actual.control?.unsupportedReason
          || actual.control?.custodyId !== runtime.managed.custodyId
          || (actual.goal !== null && ['active', 'blocked'].includes(actual.goal.status))) {
        throw new Error('Managed participant physical close requires fresh held quiescent custody and inactive Goal scheduling')
      }
      managedClosures.set(runtime.threadId, actual)
    }
    const errors: unknown[] = []
    for (const threadId of [...this.activeGoals.keys()]) {
      if (managedClosures.has(threadId)) continue
      try {
        await this.stopBoundedGoalEpoch(threadId, 'boundary_shutdown')
      } catch (error) {
        errors.push(error)
      }
    }
    this.stopped = true
    this.intentionalTerminationReason ??= 'stopped'
    this.ready = false
    this.readyReason = this.intentionalTerminationReason
    if (this.restartTimer) {
      clearTimeout(this.restartTimer)
      this.restartTimer = null
    }
    try {
      await this.stopNativeAppServerProcess()
      this.cancelPendingRequests(this.readyReason)
      // Retain an honest stopped readback without clearing or archiving the
      // native Goal/history. A future boundary must recover this same thread.
      for (const [threadId, actual] of managedClosures) {
        this.suspendedStates.set(threadId, structuredClone({
          goal: actual.goal, threadStatus: actual.threadStatus, activeTurnId: actual.activeTurnId,
          descendants: actual.descendants, nativeMaterialObservations: actual.nativeMaterialObservations,
        }))
        this.suspendedObjectives.set(threadId, this.managedParticipant(threadId).objective)
        await this.removeRuntime(threadId)
      }
    } catch (error) {
      errors.push(error)
    }
    this.lineReader?.close()
    this.lineReader = null
    this.child = null
    this.resumedThreadIds.clear()
    this.dynamicToolCalls.clear()
    if (errors.length > 0) {
      throw new AggregateError(errors, 'Codex Goal boundary stopped with containment errors')
    }
  }
}
