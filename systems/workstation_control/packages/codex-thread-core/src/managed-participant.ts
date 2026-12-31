import { createHash } from 'node:crypto'
import type { BoundedGoalEpochRequest, GoalEpochState, GoalEpochStopResult, ThreadGoal } from './boundary.js'

/** Native roots are execution containers; the Host/Core owns their scientific roles. */
export type ManagedParticipantMode = 'goal' | 'turn'
export type ManagedHelperTurn = Readonly<{
  rootThreadId: string
  executionId: string
  threadId: string
  parentThreadId: string
  turnId: string
}>
export type ManagedParticipantInput = Readonly<{
  deliveryId: string
  text: string
  /** Host-authored developer policy; omission preserves historical user input. */
  inputKind?: 'runtime_policy'
}>
export function managedInitialTurnDigest(input: ManagedParticipantInput): string {
  return createHash('sha256').update(JSON.stringify([input.deliveryId,input.text])).digest('hex')
}

/** Original canonical-history boundary retained by the Host before native append. */
export type ManagedParticipantInputLocator = Readonly<{
  version: 1
  threadId: string
  executionId: string
  custodyId: string
  deliveryId: string
  nativeItemId: string
  sourceName: string
  byteOffset: number
  nextOrdinal: number
  expectedTurnId?: string
  inputKind?: 'runtime_policy'
}>
export type ManagedParticipantPreparedInput = Readonly<{
  text: string
  locator: ManagedParticipantInputLocator
  inputKind?: 'runtime_policy'
}>
export type ManagedParticipantInputOptions = Readonly<{
  prepared?: ManagedParticipantInputLocator
  /** Use only the held canonical history path for this delivery, including on a root thread. */
  requireHeld?: true
  /** The helper's parent has already opened this turn under the named native custody. */
  activeHelperTurn?: Readonly<{ turnId: string; custodyId: string }>
  /** Advisory input to this running root turn only. Never start a new turn or append under a hold. */
  requireActiveTurn?: Readonly<{ turnId: string; custodyId: string; current: () => boolean }>
  /** At most one failure selector. Omission means an actual interrupted turn.
   * A recovered sampling failure needs the Host's original receipt, elapsed
   * deadline and the exact prior closed Session in this root's custody. */
  afterInterruptedTurn?: Readonly<{
    turnId: string
    custodyId: string
    quotaFailure?: true
    incompleteOutputFailure?: true
    samplingFailure?: true
    priorSamplingCustodyId?: string
    priorSamplingFailure?: Pick<ManagedSamplingFailure, 'kind' | 'httpStatus'>
    admit: () => Promise<boolean>
  }>
  /** Apeiros authorizes a new turn after this completed one. A null predecessor
   * is reserved for a converted, inert Goal with an explicitly empty history. */
  afterCompletedTurn?: Readonly<{ turnId: string | null; custodyId: string; admit: () => Promise<boolean> }>
  /** Must return only after the actual delivery owner durably retains this locator. */
  onPrepared?: (locator: ManagedParticipantInputLocator) => Promise<void>
}>
export type ManagedParticipantRequest = BoundedGoalEpochRequest & Readonly<{
  executionId: string
  mode: ManagedParticipantMode
  /** A continuing turn root has no native Goal scheduler. An existing inert
   * Goal can remain on a converted native thread with its exact objective. */
  continuation?: Readonly<{ owner: 'apeiros'; retainedGoal?: true }>
  /** A specifically constrained role may prohibit native helper work. */
  allowInternalHelpers?: boolean
  /** Required for turn mode. Goal mode starts from its objective and initial context. */
  initialInput?: ManagedParticipantInput
}>
export type ManagedParticipantIdentity = Readonly<{
  threadId: string
  executionId: string
  mode: ManagedParticipantMode
}>
/** Scientific launch content may be refreshed after the Host binds the exact root. */
export type ManagedParticipantActivationContent = Readonly<{
  /** Finish writing the original opening while held and defer the first activation. */
  deferInitialActivation?: true
  objective?: string
  initialContextText?: string | null
  initialInput?: ManagedParticipantInput
}>
export type ManagedParticipantMaterializedIdentity = ManagedParticipantIdentity & Readonly<{
  workspaceRoot: string
  activation: 'initial' | 'resume' | 'recover'
  objective: string
  custodyId: string
  /** Fresh native Goal read while held during recovery; omission is unknown. */
  nativeGoalState?: 'absent' | 'present'
}>
export type ManagedParticipantItemPageRequest = Readonly<{
  cursor?: string | null
  limit?: number
  turnId?: string
  sortDirection?: 'asc' | 'desc'
}>
export type ManagedParticipantTurnStatus = 'completed' | 'interrupted' | 'failed' | 'inProgress'
/** Trusted Host-only wire data. Project expressed content before exposing it to agents. */
export type ManagedParticipantItemPage = Readonly<{
  data: readonly Readonly<{ turnId: string; item: Record<string, unknown> }>[]
  nextCursor: string | null
  backwardsCursor: string | null
}>
export type ManagedParticipantInputResult = Readonly<{
  state: 'accepted' | 'unavailable' | 'uncertain'
  deliveryId: string
  nativeTurnId: string | null
  nativeInputId: string | null
  reason: string | null
  /** A positively admitted continuation did not reach native turn submission. */
  notSubmitted?: true
}>
export type ManagedParticipantInputReconciliation = Readonly<{
  result: ManagedParticipantInputResult
  /** Absence on a page, including the final page, never licenses uncertain replay. */
  nextCursor: string | null
}>
export type ManagedParticipantCommand = Readonly<{
  itemId: string
  turnId: string
  processId: string | null
  status: string
  exitCode: number | null
  descendantStatus: 'settled' | 'unestablished'
  /** Exact startup terminal record for a physically closed command whose Session reported 137. */
  canonicalStartupFailureSha256?: string
}>

export function hasQualifiedCanonicalStartupFailure(command: {
  canonicalStartupFailureSha256?: unknown; processId?: unknown; status?: unknown; exitCode?: unknown; descendantStatus?: unknown
}): boolean {
  return typeof command.canonicalStartupFailureSha256 === 'string' && /^[a-f0-9]{64}$/.test(command.canonicalStartupFailureSha256)
    && typeof command.processId === 'string' && command.processId.length > 0 && command.status === 'failed'
    && command.exitCode === 137 && command.descendantStatus === 'settled'
}

/** Linux unified-exec producer qualified for both E2BIG and ENOENT. */
export const NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256 = 'fab71a378a60a57859b1e5dc64381735e14e4a9e54564d257db20e50263cfb80'

/** Live verified Linux patched Codex producer qualified for kernel pre-exec spawn/chdir refusals. */
export const NATIVE_PRE_EXEC_STARTUP_REFUSAL_EXECUTABLE_SHA256 = 'eeceb2af2655e2b420509724b6ee3e3d0f4fca38b397fe292b04cf0c071cf959'

/** Patched Linux Codex 0.177.2 whose launcher rejects an embedded NUL before process creation. */
export const NATIVE_NUL_STARTUP_REFUSAL_EXECUTABLE_SHA256 = '4e02bcce34b6f6bd421fcbc1cda5e25b94a2fbfbfc9187a94f70999c8bf2c847'

/** Only exact Linux builds with original NUL rejection and executed lookalike controls.
 * Retained families continue to bind their original producer across releases. */
export const NATIVE_NUL_STARTUP_REFUSAL_PRODUCERS = Object.freeze([
  Object.freeze({ version: '0.177.2', sha256: NATIVE_NUL_STARTUP_REFUSAL_EXECUTABLE_SHA256 }),
  Object.freeze({ version: '0.177.2', sha256: 'ace747448dde22efa4cebe32c49399f074a2d2ba70c2a3c77d53231ea576277c' }),
  Object.freeze({ version: '0.177.4', sha256: 'f36db3314f3fb01f22dad16e81da11bcb9d5013a022bb0061cdf76ed3f9fc4eb' }),
  Object.freeze({ version: '0.177.4', sha256: '5d4cbb973a737f5fd9e538ed4c80499b0ca36039a07d62cd212eb4cda2a4a50c' }),
  Object.freeze({ version: '0.177.4', sha256: '06584b83fd7ff3a4e4cb2847331a2cb8e11ad15d7654118b6d9ae84134880594' }),
  Object.freeze({ version: '0.177.4', sha256: 'f12ba39ddab253fe801df4a6035db9c464a392924ab9e0fb7035e484bfb489d6' }),
  Object.freeze({ version: '0.177.4', sha256: 'd800233b6722164efddafb81b9fade3563fb8a2c86d2596890c94967efd797f0' }),
  Object.freeze({ version: '0.177.4', sha256: 'dc41c31a18add9328960903715f0153e72c747df3e506c97fcf8c2fa2db97d5e' }),
  Object.freeze({ version: '0.177.4', sha256: '0d6edd2cb67ae743a05ceb5c90363d995c16cea45f7dde127a2ae24208b94196' }),
  Object.freeze({ version: '0.177.4', sha256: '52dbce953570db90c55c2fba765cbe2f63d3e84cb9bff1b1b611a13962d364c7' }),
  Object.freeze({ version: '0.177.4', sha256: 'eb41a021bac102d1521a823db78b7d2c604b9132d98b9bae411c2523542b1801' }),
  Object.freeze({ version: '0.177.4', sha256: '3068088a9036b7f8e303a3cd813a347df6e29385de53e79ba22d938d21ce49eb' }),
  Object.freeze({ version: '0.177.4', sha256: 'e411dd7545ce3c3648eb0cc2d639345c3862bd1bbb5794ca8e206a3c9d78cc01' }),
  Object.freeze({ version: '0.177.4', sha256: '857b1a56acdb8506e3446d8e5b8b26a9f4bf22aa7ca2a3b125fd1ed44e0d3285' }),
  Object.freeze({ version: '0.177.4', sha256: 'be8ba540524320cc982703d210e192e40b6008ca9254bb9fdf00170502311ca7' }),
  Object.freeze({ version: '0.177.4', sha256: '586fe9bbae6341f41d509436c66915d43b8f01a0fd81792f5e06b3ef2f877b9d' }),
])

export function isQualifiedNativeNulProducer(version: unknown, sha256: unknown): boolean {
  return NATIVE_NUL_STARTUP_REFUSAL_PRODUCERS.some(producer => producer.version === version && producer.sha256 === sha256)
}

const NATIVE_PRE_EXEC_STARTUP_REFUSAL_DIAGNOSTICS: ReadonlySet<string> = new Set([
  'Failed to create unified exec process: Argument list too long (os error 7)',
  'Failed to create unified exec process: No such file or directory (os error 2)',
  'Failed to create unified exec process: Not a directory (os error 20)',
  'Failed to create unified exec process: Permission denied (os error 13)',
  'Failed to create unified exec process: File name too long (os error 36)',
  'Failed to create unified exec process: Exec format error (os error 8)',
])

/** Call only with an original, bound native item. Shell output alone cannot establish launch failure. */
function matchesNativeStartupRefusal(value: unknown, diagnostic: string): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const item = value as Record<string, unknown>
  return item.type === 'commandExecution' && typeof item.id === 'string' && item.id.length > 0 &&
    item.source === 'unifiedExecStartup' && item.status === 'failed' && item.processId === null &&
    item.exitCode === -1 && item.durationMs === 0 &&
    item.aggregatedOutput === diagnostic
}

export function isNativePreExecStartupRefusal(value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const item = value as Record<string, unknown>
  return typeof item.aggregatedOutput === 'string' &&
    NATIVE_PRE_EXEC_STARTUP_REFUSAL_DIAGNOSTICS.has(item.aggregatedOutput) &&
    matchesNativeStartupRefusal(value, item.aggregatedOutput)
}

export function isNativeArgumentListStartupRefusal(value: unknown): boolean {
  return matchesNativeStartupRefusal(value, 'Failed to create unified exec process: Argument list too long (os error 7)')
}

/** Qualified Linux producers for E2BIG with the original helper command and a same-output executed control. */
export function isQualifiedNativeArgumentListStartupRefusal(executableSha256: string | null | undefined, item: unknown): boolean {
  return (executableSha256 === NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256 ||
    executableSha256 === '8e597746918f3d6c1964e3533a48464a6100f1dcac0dcfc3a33e975d9d87660b' ||
    executableSha256 === NATIVE_PRE_EXEC_STARTUP_REFUSAL_EXECUTABLE_SHA256) &&
    isNativeArgumentListStartupRefusal(item)
}

/** This pinned app-server uses a fixed display marker when its argv contains a NUL.
 * Stopped recovery has the original vector and must also prove the byte is present. */
export const NATIVE_NUL_COMMAND_DISPLAY = '<command included NUL byte>'
export function isQualifiedNativeNulStartupRefusal(version: unknown, executableSha256: unknown, item: unknown): boolean {
  if (!isQualifiedNativeNulProducer(version, executableSha256) ||
      !matchesNativeStartupRefusal(item, 'Failed to create unified exec process: nul byte found in provided data')) return false
  const { command } = item as Record<string, unknown>
  return command === NATIVE_NUL_COMMAND_DISPLAY
}

export function isNativeMissingPathStartupRefusal(value: unknown): boolean {
  return matchesNativeStartupRefusal(value, 'Failed to create unified exec process: No such file or directory (os error 2)')
}

/** Original Session registration frontier, independent of projected conversation history. */
export type ManagedParticipantCommandScope = Readonly<{
  executionId: string
  custodyId: string
  commandSequence: number
}>
export type ManagedParticipantCommandPageRequest = Readonly<{
  custodyId: string
  afterCommandSequence: number
  /** The first page fixes this upper bound; continuations must retain it. */
  throughCommandSequence?: number
  limit?: number
  expectedSourceCommand?: string
}>
export type ManagedParticipantRegisteredCommand = ManagedParticipantCommand & Readonly<{
  commandSequence: number
  processId: string
  cwd: string
  sourceCommandMatches: boolean | null
}>
export type ManagedParticipantCommandPage = Readonly<{
  executionId: string
  custodyId: string
  afterCommandSequence: number
  throughCommandSequence: number
  nextAfterCommandSequence: number
  hasMore: boolean
  commands: readonly ManagedParticipantRegisteredCommand[]
}>
/** Trusted Host custody published only after its actual successful native stop. */
export type ManagedParticipantLostSession = Readonly<{ basis: 'physical_process_exit'; evidenceSha256: string }>

/** A stopped owner verified that the original Session exited before its registration frontier could be captured. */
export function isManagedParticipantLostSession(proof: {
  lostSession?: unknown; commands?: unknown; finalCommandSequence?: unknown; unsubmittedInitialTurnSha256?: unknown
}): boolean {
  const marker = proof.lostSession
  if (!marker || typeof marker !== 'object' || Array.isArray(marker)) return false
  const fields = marker as Record<string, unknown>
  return fields.basis === 'physical_process_exit' && typeof fields.evidenceSha256 === 'string'
    && /^[a-f0-9]{64}$/.test(fields.evidenceSha256) && Object.keys(fields).length === 2
    && proof.finalCommandSequence === null && Array.isArray(proof.commands) && proof.commands.length === 0
    && !Object.hasOwn(proof, 'unsubmittedInitialTurnSha256')
}

export type ManagedParticipantClosedCustody = Readonly<{
  lostSession?: ManagedParticipantLostSession
  /** Original prepared turn which this Session closed before submitting to native. */
  unsubmittedInitialTurnSha256?: string
  custodyId: string
  executionId: string
  nativeThreadId: string
  closedAt: string
  /** Null preserves a legacy proof whose actual final registration cut is unknown. */
  finalCommandSequence: number | null
  commands: readonly ManagedParticipantCommand[]
}>
/** Only the original native sampling owner can classify a temporary failure.
 * retryAfterMs is remaining provider advice at the time of this read. */
export type ManagedSamplingFailure = Readonly<{
  turnId: string
  kind: 'gateway' | 'overload' | 'rateLimited'
  httpStatus: 502 | 503 | 504 | 429 | null
  retryAfterMs: number | null
}>
export type ManagedParticipantControl = Readonly<{
  executionId: string
  custodyId: string
  /** Supplied by native versions that check a managed predecessor atomically. */
  managedContinuation?: 'compare_and_start_v1'
  samplingFailure?: ManagedSamplingFailure
  /** Actual original-command registration counter; fresh Sessions start at zero. */
  commandSequence: number
  held: boolean
  admittedTools: number
  admittedToolCalls: readonly ManagedParticipantAdmittedToolCall[]
  /** Includes live cells, uncollected results, and starts with an unknown outcome. */
  unresolvedCodeModeExecutions: readonly ManagedParticipantCodeModeExecution[]
  activeInference: number
  activeOwnerOperations: number
  /** Cumulative calls refused under hold before admission in this native incarnation. */
  blockedTools: number
  waitingInference: number
  /** Configured unsupported side effects latch the native hold and forbid release. */
  unsupportedReason?: string | null
  /** Qualified native family inventory covers this process incarnation only. */
  helpersCoverage?: 'current_family_incarnation'
  helperGeneration?: number
  /** Optional root-only action counters since binding this native family.
   * Local acceptance does not certify inference, delivery or useful work. */
  familyHelperCalls?: Readonly<Record<string, number>>
  /** Native helper Session has no active turn or queued mailbox work. */
  helperRetirementEligible?: boolean
  helperMembers?: readonly Readonly<{ threadId: string; parentThreadId: string; custodyId: string; closed?: boolean; retirementOperationId?: string; finalCommandSequence?: number }>[]
  familyAdmittedTools?: number
  familyActiveInference?: number
  familyWaitingInference?: number
  familyActiveOwnerOperations?: number
}>
export type ManagedParticipantCodeModeExecution = Readonly<{
  turnId: string
  callId: string
  /** Null retains an execute whose actual start response did not establish its cell. */
  cellId: string | null
}>
export type ManagedParticipantCodeModeOperation = Readonly<{
  operationId: string
  action: 'poll' | 'terminate' | 'readOperation' | 'acknowledge'
  custodyId: string
  turnId: string
  callId: string
  cellId: string
}>
/** Trusted owner data. Preserve the receipt before acknowledging; project content for agents. */
export type ManagedParticipantCodeModeOutcome = Readonly<{
  executionId: string
  custodyId: string
  operationId: string
  state: 'absent' | 'pending' | 'completed' | 'uncertain'
  reason: string | null
  result: Readonly<{
    turnId: string
    callId: string
    cellId: string
    source: 'live' | 'missing'
    terminal: boolean
    /** Actual pinned RuntimeResponse serde body, including the original content items. */
    runtimeResponse: Record<string, unknown>
    acknowledged: boolean
  }> | null
}>
export type ManagedParticipantAdmittedToolCall = Readonly<{
  turnId: string
  callId: string
  toolName: string
  handler: 'other' | 'dynamic' | 'code_mode_execute' | 'code_mode_wait'
  sourceCellId?: string
  sourceRuntimeToolCallId?: string
  cellId?: string
  terminatesCell?: boolean
}>

/** Registration-only launch fence; this is not a general parked/idle test. */
export function managedRegistrationAdmissionReady(control: ManagedParticipantControl,
  current: Readonly<{ turnId: string; callId: string }>): boolean {
  if (!control.held || control.unsupportedReason || control.admittedToolCalls.length !== control.admittedTools) return false
  const matching = control.admittedToolCalls.filter(call => call.turnId === current.turnId && call.callId === current.callId)
  if (matching.length !== 1 || matching[0]!.handler !== 'dynamic') return false
  const allowed = new Set<ManagedParticipantAdmittedToolCall>(matching)
  const cells = matching[0]!.sourceCellId ? [matching[0]!.sourceCellId!] : []
  const visited = new Set<string>()
  while (cells.length) {
    const cellId = cells.pop()!
    if (visited.has(cellId)) continue
    visited.add(cellId)
    for (const call of control.admittedToolCalls) {
      if (call.cellId !== cellId || !(call.handler === 'code_mode_execute' ||
          (call.handler === 'code_mode_wait' && call.terminatesCell === false))) continue
      allowed.add(call)
      if (call.sourceCellId) cells.push(call.sourceCellId)
    }
  }
  return control.admittedToolCalls.every(call => allowed.has(call))
}
export type ManagedParticipantCommandOperation = Readonly<{
  operationId: string
  itemId: string
  processId: string
  chars?: string
  /** Exact expected source; native compares its privately retained effective command. */
  expectedSourceCommand?: string
}> & (Readonly<{ action: 'poll' | 'readOperation'; custodyId?: string }> |
  Readonly<{ action: 'write' | 'interrupt' | 'sigterm' | 'terminate'; custodyId: string }> |
  /** A single live calculation call, distinct from held administrative control.
   * Native independently matches this identity and the original command. */
  Readonly<{ action: 'interruptOwned'; custodyId: string; chars?: never
    requester: Readonly<{ threadId: string; custodyId: string; turnId: string; callId: string }> }>)
export type ManagedParticipantCommandOutcome = Readonly<{
  executionId: string
  custodyId: string
  operationId: string
  state: 'completed' | 'pending' | 'absent' | 'uncertain'
  reason: string | null
  result: Readonly<{
    itemId: string
    turnId: string
    processId: string
    output: string
    totalOutputBytes: number
    omittedOutputBytes: number
    outputScope: 'retained_head_tail_snapshot'
    snapshotMode: 'current' | 'operation'
    descendantStatus: 'settled' | 'unestablished'
    exited: boolean
    exitCode: number | null
    controlApplied: boolean
    /** Null means no expectation was supplied or the original source is unavailable. */
    sourceCommandMatches: boolean | null
    error: string | null
  }> | null
}>
export type ManagedParticipantState = GoalEpochState & ManagedParticipantIdentity & Readonly<{
  unsubmittedInitialTurnSha256?: string
  /** Custody members of this execution, not independent scientific participants. */
  internalHelpers?: readonly ManagedParticipantState[]
  internalHelperParentThreadId?: string
  /** Native direct-child task path from the original spawn, when available. It conveys no authority. */
  internalHelperAgentPath?: string
  /** Actual native retirement, distinct from scientific completion. */
  internalHelperClosed?: boolean
  freshness: 'fresh' | 'partial' | 'cached'
  observedAt: string
  readErrors: readonly Readonly<{ source: 'thread' | 'goal' | 'control' | 'commands'; reason: string }>[]
  lifecycle: 'active' | 'parking' | 'retiring' | 'suspended' | 'retired'
  pendingOwnerOperations: number
  /** Included in pendingOwnerOperations. Child observations settle independently of the root turn. */
  pendingHelperCaptures?: number
  uncertainInputs: readonly string[]
  commands: readonly ManagedParticipantCommand[]
  /** Commands this specific native read positively found running. An old command
   * retained for custody after a missing process is deliberately absent here. */
  observedRunningCommands?: readonly ManagedParticipantCommand[]
  /** Current Session coverage, acknowledged historical custody, or a partially recovered owner. */
  commandCoverage: 'connection_lifetime' | 'closed_custody' | 'recovered_partial'
  /** Fresh bounded native turn metadata; null after a failed read, never inferred completion. */
  latestTurn: Readonly<{ id: string; status: string; quotaFailure?: true; incompleteOutputFailure?: true }> | null
  /** Fresh native action admission state; null means it could not be established. */
  control: ManagedParticipantControl | null
}>
export type ManagedParticipantHelperRetirementRequest = Readonly<{
  helperThreadId: string
  expectedCustodyId: string
  operationId: string
}>
export type ManagedParticipantHelperRetirement = Readonly<{
  operationId: string
  threadId: string
  parentThreadId: string
  custodyId: string
  finalCommandSequence: number
  closed: true
  state: 'closed'
}>
export type ManagedParticipantHelperRetirementRead = ManagedParticipantHelperRetirement | Readonly<{ unattempted: true }> | null
export type ManagedParticipantRetirement = Readonly<{
  state: 'retired' | 'retained_execution'
  participant: ManagedParticipantState
  stopResult: GoalEpochStopResult | null
}>
/** One already admitted local command whose original owner permits it to finish during a provider quota hold. */
export type ManagedParticipantContinuingCommand = Readonly<{
  executionId: string
  nativeThreadId: string
  custodyId: string
  turnId: string
  itemId: string
  processId: string
}>
export type ManagedParticipantParking = Readonly<{
  state: 'parked' | 'retained_execution' | 'inference_held_with_local_compute'
  participant: ManagedParticipantState
}>
export type ManagedCapacityWindow = Readonly<{
  usedPercent: number
  windowDurationMins: number | null
  resetsAt: number | null
}>
export type ManagedCapacityBucket = Readonly<{
  limitId: string | null
  limitName: string | null
  primary: ManagedCapacityWindow | null
  secondary: ManagedCapacityWindow | null
  rateLimitReachedType: string | null
  spendControlReached: boolean | null
  credits: Readonly<{ hasCredits: boolean; unlimited: boolean }> | null
  individualLimit: Readonly<{ remainingPercent: number; resetsAt: number }> | null
}>
export type ManagedCapacityObservation = Readonly<{
  observedAt: string
  accountId: string | null
  /** Available only when the observer requested the signed-in identity on this same connection. */
  signedInEmail?: string | null
  buckets: readonly ManagedCapacityBucket[]
  resetCreditCount?: number | null
  /** Capacity readback is not a successful model invocation or an account change. */
  modelAcceptance: 'unverified'
}>

export interface CodexManagedParticipantBoundary {
  reconcileStoppedParticipantGoalObjective?(threadId: string, original: ManagedParticipantRequest, replacement: string, signal?: AbortSignal): Promise<ThreadGoal>
  startManagedParticipant(request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantIdentity>
  resumeManagedParticipant(threadId: string, request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantIdentity>
  recoverManagedParticipant(threadId: string, request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantState>
  findMaterializedManagedParticipant(request: ManagedParticipantRequest, signal?: AbortSignal): Promise<ManagedParticipantIdentity | null>
  readManagedParticipantState(threadId: string, signal?: AbortSignal): Promise<ManagedParticipantState>
  restoreClosedManagedCustody(threadId: string, records: readonly ManagedParticipantClosedCustody[], priorCustodyId?: string | null): void
  listManagedParticipantItems(threadId: string, request?: ManagedParticipantItemPageRequest, signal?: AbortSignal): Promise<ManagedParticipantItemPage>
  listRetainedParticipantItems(threadId: string, request: ManagedParticipantRequest, page?: ManagedParticipantItemPageRequest, signal?: AbortSignal): Promise<ManagedParticipantItemPage>
  listRetainedInternalHelperItems?(rootThreadId: string, threadId: string, request: ManagedParticipantRequest, page?: ManagedParticipantItemPageRequest, signal?: AbortSignal): Promise<ManagedParticipantItemPage>
  readRetainedParticipantTurnStatus?(rootThreadId: string, threadId: string, request: ManagedParticipantRequest, turnId: string, signal?: AbortSignal): Promise<ManagedParticipantTurnStatus | null>
  presentParticipantInput(threadId: string, input: ManagedParticipantInput, options?: ManagedParticipantInputOptions): Promise<ManagedParticipantInputResult>
  reconcileParticipantInput(threadId: string, deliveryId: string, cursor?: string | null, prepared?: ManagedParticipantPreparedInput,
    expectedInput?: ManagedParticipantInput): Promise<ManagedParticipantInputReconciliation>
  readCapacity(signal?: AbortSignal, options?: { liveAllowance: true }): Promise<ManagedCapacityObservation>
  holdManagedParticipant(threadId: string): Promise<ManagedParticipantControl>
  releaseManagedParticipant(threadId: string): Promise<ManagedParticipantControl>
  retireManagedHelper?(threadId: string, request: ManagedParticipantHelperRetirementRequest): Promise<ManagedParticipantHelperRetirement>
  readManagedHelperRetirement?(threadId: string, request: ManagedParticipantHelperRetirementRequest): Promise<ManagedParticipantHelperRetirementRead>
  captureManagedCommandScope(threadId: string): Promise<ManagedParticipantCommandScope>
  listManagedCommands(threadId: string, request: ManagedParticipantCommandPageRequest, signal?: AbortSignal): Promise<ManagedParticipantCommandPage>
  controlManagedCommand(threadId: string, operation: ManagedParticipantCommandOperation): Promise<ManagedParticipantCommandOutcome>
  controlManagedCodeMode(threadId: string, operation: ManagedParticipantCodeModeOperation): Promise<ManagedParticipantCodeModeOutcome>
  parkManagedParticipant(threadId: string, reason: 'operator_stop' | 'usage_limited', plannedPauseId?: string,
    continuingLocalCommands?: readonly ManagedParticipantContinuingCommand[]): Promise<ManagedParticipantParking>
  suspendManagedParticipant(threadId: string, reason: 'operator_stop' | 'usage_limited'): Promise<GoalEpochStopResult>
  retireManagedParticipant(threadId: string, options?: Readonly<{ interrupt?: boolean }>): Promise<ManagedParticipantRetirement>
}

function window(value: unknown): ManagedCapacityWindow | null {
  if (value == null) return null
  const row = value as Record<string, unknown>
  if (typeof row.usedPercent !== 'number' || !Number.isSafeInteger(row.usedPercent) || row.usedPercent < -(2 ** 31) || row.usedPercent >= 2 ** 31) {
    throw new Error('native capacity window has no valid integer usedPercent')
  }
  const optionalNumber = (field: string): number | null => {
    const item = row[field]
    if (item == null) return null
    if (typeof item !== 'number' || !Number.isSafeInteger(item)) throw new Error('invalid capacity ' + field)
    return item
  }
  return { usedPercent: row.usedPercent, windowDurationMins: optionalNumber('windowDurationMins'), resetsAt: optionalNumber('resetsAt') }
}

/** Same public capacity fields as rh_accounts; no auth/session material is returned. */
export function projectManagedCapacity(value: unknown, observedAt: string): ManagedCapacityObservation {
  if (!value || typeof value !== 'object') throw new Error('invalid native capacity response')
  const result = value as Record<string, unknown>
  const explicit = result.rateLimitsByLimitId
  let rows: [string | null, unknown][]
  if (explicit != null) {
    if (typeof explicit !== 'object' || Array.isArray(explicit)) throw new Error('invalid capacity bucket map')
    rows = Object.entries(explicit)
  } else if (result.rateLimits != null) {
    rows = [[null, result.rateLimits]]
  } else {
    throw new Error('native capacity response has no limits')
  }
  const buckets = rows.map(([key, value]): ManagedCapacityBucket => {
    if (!value || typeof value !== 'object') throw new Error('invalid capacity bucket')
    const row = value as Record<string, unknown>
    const text = (name: string): string | null => {
      if (row[name] == null) return null
      if (typeof row[name] !== 'string' || row[name] === '') throw new Error('invalid capacity ' + name)
      return row[name] as string
    }
    const limitId = text('limitId')
    if (key !== null && limitId !== null && key !== limitId) throw new Error('capacity bucket identity differs from its map key')
    let credits: ManagedCapacityBucket['credits'] = null
    if (row.credits != null) {
      const value = row.credits as Record<string, unknown>
      if (typeof value.hasCredits !== 'boolean' || typeof value.unlimited !== 'boolean') throw new Error('invalid capacity credits')
      credits = { hasCredits: value.hasCredits, unlimited: value.unlimited }
    }
    if (row.spendControlReached != null && typeof row.spendControlReached !== 'boolean') throw new Error('invalid capacity spend-control status')
    let individualLimit: ManagedCapacityBucket['individualLimit'] = null
    if (row.individualLimit != null) {
      const value = row.individualLimit as Record<string, unknown>
      if (typeof value.remainingPercent !== 'number' || !Number.isSafeInteger(value.remainingPercent) ||
          typeof value.resetsAt !== 'number' || !Number.isSafeInteger(value.resetsAt)) throw new Error('invalid individual capacity limit')
      individualLimit = { remainingPercent: value.remainingPercent, resetsAt: value.resetsAt }
    }
    return {
      limitId: limitId ?? key, limitName: text('limitName'),
      primary: window(row.primary), secondary: window(row.secondary),
      rateLimitReachedType: text('rateLimitReachedType'),
      spendControlReached: row.spendControlReached as boolean | null | undefined ?? null,
      credits, individualLimit,
    }
  })
  if (result.accountId != null && (typeof result.accountId !== 'string' || result.accountId === '')) throw new Error('invalid native capacity account identity')
  // Banked resets are informational. An absent or unreadable count must not
  // discard independently valid rate-limit windows used for quota recovery.
  const resets = result.rateLimitResetCredits
  const count = resets && typeof resets === 'object' && !Array.isArray(resets)
    ? (resets as Record<string, unknown>).availableCount : null
  const resetCreditCount = typeof count === 'number' && Number.isSafeInteger(count) && count >= 0 ? count : null
  return { observedAt, accountId: result.accountId as string | null | undefined ?? null, buckets, resetCreditCount, modelAcceptance: 'unverified' }
}
