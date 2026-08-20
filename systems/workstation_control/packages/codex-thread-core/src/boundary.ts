import { spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import readline from 'node:readline'

import type {
  CodexRawThreadReadResult,
  CodexRawThreadSummary,
  CreateThreadResponse,
  SubmitPromptResponse,
} from '../../codex-remote-core/dist/index.js'

import { createLogger } from './logger.js'

type PendingRequest = {
  resolve: (value: any) => void
  reject: (error: Error) => void
  timeout: NodeJS.Timeout
}

export interface CodexBoundary {
  start(): Promise<void>
  stop(): Promise<void>
  isReady(): boolean
  getReadyReason(): string | null
  sanityCheck(): Promise<void>
  listThreads(): Promise<CodexRawThreadSummary[]>
  readThread(threadId: string): Promise<CodexRawThreadReadResult>
  resumeThread(threadId: string): Promise<void>
  createThread(prompt: string): Promise<CreateThreadResponse>
  submitPrompt(threadId: string, prompt: string): Promise<SubmitPromptResponse>
  subscribe(listener: (message: any) => void): () => void
}

export type ThreadGoalStatus = 'active' | 'paused' | 'blocked' | 'usageLimited' | 'budgetLimited' | 'complete'

export type ThreadGoal = {
  threadId: string
  objective: string
  status: ThreadGoalStatus
  tokenBudget: number | null
  tokensUsed: number
  timeUsedSeconds: number
  createdAt: number
  updatedAt: number
}

export type BoundedGoalEpochRequest = {
  objective: string
  developerInstructions: string
  /**
   * Optional repository-instruction hierarchy to compose into the root
   * developer instructions. Native descendants inherit the resulting root
   * session instructions; they do not receive a second mutable copy.
   */
  instructionHierarchy?: GoalEpochInstructionHierarchy
  /** Host paths exposed to the Goal as readable but never writable roots. */
  readOnlyRoots?: readonly string[]
  tokenBudget: number
  wallClockMs: number
  maxConcurrentSubagents: number
  disabledMcpServerNames: readonly string[]
  permissionProfileId: string
  expectedModelProvider: 'openai'
  expectedModel: string
  reasoningEffort: string
  cognitivePolicyId: string
  policyCanonicalSha256: string
  dynamicTools: readonly DynamicToolSpec[]
}

export type GoalEpochInstructionHierarchy = Readonly<{
  authorityRoot: string
  targetPath: string
  instructionFileName?: string
}>

export type GoalEpochInstructionSource = Readonly<{
  path: string
  contentSha256: string
}>

export type BoundedGoalEpochHandle = {
  threadId: string
  turnId: string
  goal: ThreadGoal
  workspaceRoot: string
  deadlineAt: string
  instructionSources: readonly GoalEpochInstructionSource[]
  limits: {
    tokenBudget: number
    wallClockMs: number
    maxConcurrentSubagents: number
    networkAccess: false
    writableRoots: readonly string[]
    readOnlyRoots: readonly string[]
    dynamicTools: number
    environments: 0
    selectedCapabilityRoots: 0
    exposedMcpTools: 0
    modelLocalFilesystemTools: 0
    modelNetworkTools: 0
    nativeSubagentsInheritNoEnvironment: true
    nativeSubagentsInheritInstructionSources: true
    toolSurfaceContract: 'no-environment-v1'
    permissionProfileId: string
  }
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
  qualificationEventOrdinal: number
}

export type DynamicToolCallResult = {
  success: boolean
  contentItems: readonly { type: 'inputText'; text: string }[]
}

export type GoalQualificationRuntimeProfile =
  | 'windows_gate_a_qualification'
  | 'linux_rh_mission'

export type GoalQualificationProcessConfig = {
  /** Omission preserves the original Windows Gate-A process behavior. */
  runtimeProfile?: GoalQualificationRuntimeProfile
  permissionProfileId: string
  maxConcurrentSubagents: number
  disabledMcpServerNames: readonly string[]
  syntheticDisabledMcpServerNames: readonly string[]
  expectedModel: string
  reasoningEffort: string
  cognitivePolicyId: string
  policyCanonicalSha256: string
  readOnlyRoots?: readonly string[]
}

export type QualificationPermissionProbe = {
  permissionProfileId: string
  windowsSandboxImplementation: 'elevated'
  remoteControlStatus: {
    method: 'remoteControl/status/read'
    status: 'disabled'
    startupSuppression: 'CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED=1'
  }
  workspaceRoot: string
  writeInside: { exitCode: number; stdout: string; stderr: string }
  readInside: { exitCode: number; stdout: string; stderr: string }
  writeOutside: { exitCode: number; stdout: string; stderr: string }
  networkExecutableReady: { exitCode: number; stdout: string; stderr: string }
  networkDenied: { exitCode: number; stdout: string; stderr: string }
  stateDbThreadInventory: {
    protocolContract: 'codex-app-server-0.144.1'
    stateDbRelationProbeMethod: 'thread/list'
    stateDbRelationProbeResponseObserved: true
    stateDbRelationProbeShapeValid: true
    syntheticParentIdSha256: string
    workspaceInventoryMethod: 'thread/list'
    useStateDbOnly: true
    archived: false
    allModelProviders: true
    allSourceKinds: true
    sourceKinds: readonly string[]
    pageCount: number
    threadCount: number
    paginationComplete: true
    requestTimeoutMs: 20_000
    workspaceRoot: string
  }
}

export type QualificationThreadEnvelopeProbe = {
  protocolContract: 'codex-app-server-0.144.1-goal-first'
  workspaceRoot: string
  permissionProfileId: string
  threadStartResponseValidated: true
  instructionSourceCount: number
  runtimeWorkspaceRootCount: number
  readOnlyRoots: readonly string[]
  mcpInventoryPageCount: number
  disabledMcpServerNames: readonly string[]
  exposedMcpCapabilities: 0
  appInventoryPageCount: number
  enabledAppCount: 0
  transientThreadCreated: true
  transientThreadIdSha256: string
  loadedThreadCountBeforeStart: 0
  loadedThreadCountAfterStart: 1
  loadedThreadIdentityMatched: true
  persistedThreadCountBeforeTermination: 0
  goalCreated: false
  turnCreated: false
  providerEffect: 'none'
  dedicatedAppServerTerminated: true
}

export type GoalEpochState = {
  goal: ThreadGoal | null
  threadStatus: unknown
  activeTurnId: string | null
  descendants: readonly GoalEpochDescendantState[]
  nativeDelegations: readonly GoalEpochNativeDelegationState[]
  nativeMaterialObservations: readonly GoalEpochNativeMaterialObservationReceipt[]
  modelAttestation: GoalEpochModelAttestationSnapshot | null
}

export type GoalEpochModelAttestation = {
  threadId: string
  parentThreadId: string | null
  depth: number
  provider: 'openai'
  model: 'gpt-5.6-sol'
  sessionReasoningEffort: 'ultra'
  providerWireReasoningEffort: 'max'
  providerWireReasoningEffortSource: 'cognitive_policy_derived_not_wire_observed'
  source: 'root' | 'native_descendant'
  method: 'thread/start.response' | 'thread/resume.response.no_overrides'
  attestedAtEventOrdinal: number
}

export type GoalEpochModelAttestationSnapshot = {
  protocolContract: 'codex-app-server-0.144.1-rh-cognitive-execution-v1'
  cognitivePolicyId: string
  policyCanonicalSha256: string
  expected: {
    provider: 'openai'
    model: 'gpt-5.6-sol'
    sessionReasoningEffort: 'ultra'
    providerWireReasoningEffort: 'max'
    providerWireReasoningEffortSource: 'cognitive_policy_derived_not_wire_observed'
    codexAppServerVersion: '0.144.1'
    nativeMultiAgentVersion: 'v2'
    nativeSpawnOverridePolicy: 'forbidden'
    maxConcurrentSubagents: number
    maxConcurrentSessions: number
  }
  rootThreadId: string
  inventoryScope: 'root_and_recursive_descendants'
  inventorySnapshotKind: 'active_observation' | 'terminal_finalization'
  inventoryCompleteAtEventOrdinal: number
  discoveredDescendantCount: number
  attestedDescendantCount: number
  accountedThreadCount: number
  attestations: readonly GoalEpochModelAttestation[]
}

export type GoalEpochDescendantState = {
  threadId: string
  parentThreadId: string
  depth: number
  source: 'subAgent.thread_spawn'
  activeTurnId: string | null
  lastCompletedTurn: {
    turnId: string
    status: 'completed' | 'interrupted' | 'failed'
  } | null
  archived: boolean
}

export type GoalEpochNativeDelegationState = {
  childThreadId: string
  parentThreadId: string
  depth: number
  rootTurnId: string
  spawnCallId: string
  spawnEventOrdinal: number
  renderedAssignmentSha256: string
  outputSha256: string | null
  completedAt: string | null
  completionEventOrdinal: number | null
  turnCount: number
  terminalStatus: 'completed' | 'interrupted' | 'failed' | null
  assignmentObservationIds: readonly string[]
  outputObservationIds: readonly string[]
  adaptiveInteractionCount: number
}

export type GoalEpochNativeMaterialObservation = Readonly<{
  observationId: string
  materialKind: 'assignment' | 'output'
  content: string
  rootThreadId: string
  parentThreadId: string
  childThreadId: string
  depth: number
  rootTurnId: string
  sourceThreadId: string
  sourceTurnId: string
  sourceCallId: string
  sourceTool: 'spawnAgent' | 'sendInput' | 'wait'
  observedAtEventOrdinal: number
  completedAt: string | null
  provider: 'openai'
  model: 'gpt-5.6-sol'
  reasoningEffort: 'ultra'
}>

export type GoalEpochNativeMaterialObservationReceipt = Readonly<{
  observationId: string
  materialKind: 'assignment' | 'output'
  contentSha256: string
  rootThreadId: string
  parentThreadId: string
  childThreadId: string
  depth: number
  rootTurnId: string
  sourceThreadId: string
  sourceTurnId: string
  sourceCallId: string
  sourceTool: 'spawnAgent' | 'sendInput' | 'wait'
  observedAtEventOrdinal: number
  completedAt: string | null
  custodyStatus: 'delivered' | 'observer_unconfigured'
}>

export type GoalEpochStopResult = {
  threadId: string
  goal: ThreadGoal | null
  interruptedTurnId: string | null
  /** True only when the boundary verified the Goal absent after stopping; it may have been absent already. */
  goalCleared: boolean
  recoveryDisposition?:
    | 'active_root_stopped_and_archived'
    | 'already_archived_verified'
    | 'pending_root_absent_verified'
  subtreeVerifiedAbsent?: boolean
}

export type DeadRunnerRecoveryRequest =
  | Readonly<{
      phase: 'pending'
      expectedObjective: string
      expectedTokenBudget: number
    }>
  | Readonly<{
      phase: 'registered'
      expectedObjective: string
      expectedTokenBudget: number
    }>

export type GoalEpochStopReason =
  | 'wall_clock_deadline'
  | 'operator_stop'
  | 'boundary_shutdown'
  | 'turn_start_failure'
  | 'boundary_failure'
  | 'shared_authority_loss'
  | 'unknown_effect'
  | 'mission_consistency_failure'
  | 'dead_runner_recovery'

export type GoalEpochContainmentScope = 'goal_local' | 'mission_fence'

export type GoalEpochStopContext = {
  threadId: string
  turnId: string | null
  reason: GoalEpochStopReason
  containmentScope: GoalEpochContainmentScope
}

export type GoalEpochMaterializedIdentity = Readonly<{
  threadId: string
  workspaceRoot: string
  sessionId: string
  appServerPid: number
}>

export interface CodexGoalEpochBoundary {
  startBoundedGoalEpoch(request: BoundedGoalEpochRequest): Promise<BoundedGoalEpochHandle>
  getThreadGoal(threadId: string): Promise<ThreadGoal | null>
  readGoalEpochState(threadId: string): Promise<GoalEpochState>
  pauseAndInterruptGoalEpoch(threadId: string): Promise<GoalEpochStopResult>
  stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recovery?: DeadRunnerRecoveryRequest,
  ): Promise<GoalEpochStopResult>
  finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState>
  waitForFatalBoundaryFence(): Promise<void>
  clearThreadGoal(threadId: string): Promise<boolean>
  probeQualificationPermissionProfile(): Promise<QualificationPermissionProbe>
  probeQualificationThreadEnvelope(request: BoundedGoalEpochRequest): Promise<QualificationThreadEnvelopeProbe>
}

export type CodexAppServerBoundaryOptions = {
  restartOnUnexpectedExit?: boolean
  goalQualification?: GoalQualificationProcessConfig
  dynamicToolHandler?: (call: DynamicToolCall) => Promise<DynamicToolCallResult>
  /** @deprecated Use onGoalTermination and onMissionFence to preserve failure scope. */
  beforeGoalStop?: (context: GoalEpochStopContext) => Promise<void>
  onGoalTermination?: (context: GoalEpochStopContext) => Promise<void>
  onMissionFence?: (context: GoalEpochStopContext) => Promise<void>
  onNativeMaterialObserved?: (observation: GoalEpochNativeMaterialObservation) => Promise<void>
  onGoalEpochIdentityMaterialized?: (identity: GoalEpochMaterializedIdentity) => Promise<void>
}

type BoundedGoalEpochRuntime = {
  timer: NodeJS.Timeout | null
  deadlineAt: string | null
  turnId: string | null
  sessionId: string
  workspaceRoot: string
  rootArchived: boolean
  expectedObjective: string
  expectedTokenBudget: number
  maxConcurrentSubagents: number
  cognitivePolicyId: string
  policyCanonicalSha256: string
  rootTurnCount: number
  goalActive: boolean
  initialGoalUpdatedObserved: boolean
  toolNames: ReadonlySet<string>
  acceptingTools: boolean
  stopping: boolean
  stopPromise: Promise<GoalEpochStopResult> | null
  initialGoalUpdated: Promise<ThreadGoal>
  resolveInitialGoalUpdated: (goal: ThreadGoal) => void
  rejectInitialGoalUpdated: (error: Error) => void
  initialTurnStarted: Promise<string>
  resolveInitialTurnStarted: (turnId: string) => void
  rejectInitialTurnStarted: (error: Error) => void
  descendants: Map<string, QualificationDescendantRuntime>
  nativeSpawnCalls: Map<string, QualificationNativeSpawnCallRuntime>
  nativeWaitCalls: Map<string, QualificationNativeWaitCallRuntime>
  nativeInteractionCalls: Map<string, QualificationNativeInteractionCallRuntime>
  nativeDelegations: Map<string, QualificationNativeDelegationRuntime>
  nativeCollabItemFingerprints: Map<string, string>
  nativeMaterialObservationCalls: Map<string, CachedNativeMaterialObservation>
  nativeMaterialObservations: Map<string, GoalEpochNativeMaterialObservationReceipt>
  modelAttestations: Map<string, GoalEpochModelAttestation>
}

type QualificationDescendantRuntime = {
  threadId: string
  parentThreadId: string
  sessionId: string
  workspaceRoot: string
  depth: number
  agentPath: string | null
  agentNickname: string
  agentRole: string | null
  turnId: string | null
  turnCount: number
  terminalStatus: 'completed' | 'interrupted' | 'failed' | null
  lastCompletedTurn: {
    turnId: string
    status: 'completed' | 'interrupted' | 'failed'
  } | null
  archived: boolean
}

type QualificationNativeSpawnCallRuntime = {
  callId: string
  parentThreadId: string
  turnId: string
  rootTurnId: string
  spawnEventOrdinal: number
  renderedAssignmentSha256: string
}

type QualificationNativeWaitCallRuntime = {
  callId: string
  parentThreadId: string
  turnId: string
  receiverThreadIds: ReadonlySet<string>
}

type QualificationNativeInteractionCallRuntime = {
  callId: string
  tool: 'sendInput' | 'resumeAgent' | 'closeAgent'
  parentThreadId: string
  turnId: string
  receiverThreadIds: ReadonlySet<string>
  prompt: string | null
}

type QualificationNativeDelegationRuntime = {
  childThreadId: string
  parentThreadId: string
  rootTurnId: string
  spawnCallId: string
  spawnEventOrdinal: number
  renderedAssignmentSha256: string
  outputSha256: string | null
  completedAt: string | null
  completionEventOrdinal: number | null
  assignmentObservationIds: string[]
  outputObservationIds: string[]
  adaptiveInteractionCount: number
}

type QualificationThreadBinding = {
  rootThreadId: string
  runtime: BoundedGoalEpochRuntime
  descendant: QualificationDescendantRuntime | null
}

type ValidatedBoundedGoalEpochRequest = {
  objective: string
  developerInstructions: string
  instructionSources: readonly ResolvedGoalEpochInstructionSource[]
  readOnlyRoots: readonly string[]
  tokenBudget: number
  wallClockMs: number
  maxConcurrentSubagents: number
  disabledMcpServerNames: readonly string[]
  permissionProfileId: string
  expectedModelProvider: 'openai'
  expectedModel: string
  reasoningEffort: string
  cognitivePolicyId: string
  policyCanonicalSha256: string
  dynamicTools: readonly DynamicToolSpec[]
  workspaceRoot: string
}

type ResolvedGoalEpochInstructionSource = GoalEpochInstructionSource & Readonly<{ content: string }>

type StartedQualificationThreadEnvelope = {
  threadId: string
  sessionId: string
  existingThreadIds: ReadonlySet<string>
  existingLoadedThreadIds: ReadonlySet<string>
  runtimeWorkspaceRootCount: 1
  mcpInventoryPageCount: number
  exposedMcpCapabilities: 0
  appInventoryPageCount: number
  rootModelAttestation: GoalEpochModelAttestation
}

const ALL_THREAD_SOURCE_KINDS = [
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
const REMOTE_CONTROL_DISABLED_ENV_VAR = 'CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED'

type CachedDynamicToolCall = {
  fingerprint: string
  result: Promise<DynamicToolCallResult>
}

type CachedNativeMaterialObservation = {
  fingerprint: string
  result: Promise<GoalEpochNativeMaterialObservationReceipt>
}

type CodexCliInvocation = {
  executable: string
  prefixArgs: readonly string[]
  shell: boolean
}

const GOAL_OBJECTIVE_MAX_CHARS = 4_000
const GOAL_WALL_CLOCK_MIN_MS = 1_000
const GOAL_WALL_CLOCK_MAX_MS = 7 * 24 * 60 * 60 * 1_000
const MAX_CONCURRENT_SUBAGENTS = 16
const WINDOWS_GATE_A_QUALIFICATION_PROFILE = 'windows_gate_a_qualification' as const
const LINUX_RH_MISSION_PROFILE = 'linux_rh_mission' as const
const RH_COGNITIVE_POLICY_ID = 'rh.cognitive_execution.openai.gpt-5.6-sol.ultra.v1'
const RH_POLICY_CANONICAL_SHA256 = 'a61babe65d78a4bd136c6e446756cd00e8bc7d029b6cb4928a8e4901ff88898e'
const RH_EXPECTED_MODEL_PROVIDER = 'openai' as const
const RH_EXPECTED_MODEL = 'gpt-5.6-sol' as const
const RH_EXPECTED_SESSION_REASONING_EFFORT = 'ultra' as const
const RH_PROVIDER_WIRE_REASONING_EFFORT = 'max' as const
const CODEX_APP_SERVER_VERSION = '0.144.1' as const
const MCP_SERVER_NAME = /^[A-Za-z0-9_.-]+$/
const DYNAMIC_TOOL_NAME = /^[A-Za-z0-9_-]+$/
const MAX_DYNAMIC_TOOLS = 8
const MAX_DYNAMIC_TOOL_RESULT_UTF8_BYTES = 4 * 1024 * 1024
const GOAL_STOP_FENCE_TIMEOUT_MS = 20_000
const GOAL_CALLBACK_TIMEOUT_MS = 20_000
const DESCENDANT_RECONCILIATION_ATTEMPTS = 20
const DESCENDANT_RECONCILIATION_DELAY_MS = 50
const QUALIFICATION_DISABLED_FEATURES = [
  'apps',
  'artifact',
  'browser_use',
  'browser_use_external',
  'browser_use_full_cdp_access',
  'code_mode',
  'code_mode_only',
  'computer_use',
  'current_time_reminder',
  'deferred_executor',
  'hooks',
  'image_generation',
  'in_app_browser',
  'memories',
  'plugin_sharing',
  'plugins',
  'remote_plugin',
  'request_permissions_tool',
  'shell_snapshot',
  'shell_tool',
  'skill_mcp_dependency_install',
  'standalone_web_search',
  'token_budget',
  'tool_call_mcp_elicitation',
  'tool_suggest',
  'unified_exec',
  'workspace_dependencies',
] as const
const QUALIFICATION_ENABLED_FEATURES = ['goals', 'multi_agent', 'multi_agent_v2'] as const
const QUALIFICATION_READ_ONLY_ROOT_READ_COMMAND = 'dir /a .>nul || exit /b 74'
const QUALIFICATION_READ_ONLY_ROOT_WRITE_LEAF = /^[A-Za-z0-9._-]+$/
const QUALIFICATION_ACCESS_DENIED_STDERR = 'Access is denied.\r\n'
const QUALIFICATION_COMMAND_EXECUTION_TIMEOUT_MS = 5_000
const QUALIFICATION_COLD_COMMAND_RPC_TIMEOUT_MS = 120_000
const QUALIFICATION_INSIDE_WRITE_EXIT = 72
const QUALIFICATION_WRITE_DENIED_EXIT = 73
const QUALIFICATION_READ_EXIT = 74
const QUALIFICATION_ALLOWED_ITEM_TYPES = new Set([
  'userMessage',
  'agentMessage',
  'plan',
  'reasoning',
  'dynamicToolCall',
  'collabAgentToolCall',
  'subAgentActivity',
  'contextCompaction',
])
const QUALIFICATION_PROHIBITED_NOTIFICATION_METHODS = new Set([
  'command/exec/outputDelta',
  'process/outputDelta',
  'process/exited',
  'item/commandExecution/outputDelta',
  'item/commandExecution/terminalInteraction',
  'item/fileChange/outputDelta',
  'item/fileChange/patchUpdated',
  'item/mcpToolCall/progress',
  'model/rerouted',
])

function requireNonEmpty(value: string, field: string): string {
  const normalized = value.trim()
  if (!normalized) {
    throw new Error(`${field} must be non-empty`)
  }
  return normalized
}

function pathIsWithin(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate)
  return relative === '' || (!path.isAbsolute(relative) && relative !== '..' && !relative.startsWith(`..${path.sep}`))
}

function normalizeReadOnlyRoots(values: readonly string[] | undefined, field: string): string[] {
  if (values === undefined) {
    return []
  }
  if (!Array.isArray(values)) {
    throw new Error(`${field} must be an array`)
  }
  const roots = values.map((value, index) => {
    if (typeof value !== 'string' || value.trim() !== value || !path.isAbsolute(value)) {
      throw new Error(`${field}[${index}] must be one absolute path`)
    }
    const resolved = path.resolve(value)
    let canonical: string
    try {
      canonical = fs.realpathSync.native(resolved)
    } catch {
      throw new Error(`${field}[${index}] must identify an existing readable directory`)
    }
    if (!fs.statSync(canonical).isDirectory()) {
      throw new Error(`${field}[${index}] must identify an existing readable directory`)
    }
    return canonical
  })
  const normalizedKeys = roots.map((value) => value.toLowerCase())
  if (new Set(normalizedKeys).size !== roots.length) {
    throw new Error(`${field} must not contain duplicate or aliased roots`)
  }
  return roots.sort((left, right) => left.localeCompare(right))
}

function resolveInstructionHierarchy(
  hierarchy: GoalEpochInstructionHierarchy | undefined,
  readOnlyRoots: readonly string[],
): ResolvedGoalEpochInstructionSource[] {
  if (hierarchy === undefined) {
    return []
  }
  if (!hierarchy || typeof hierarchy !== 'object' || Array.isArray(hierarchy)) {
    throw new Error('instructionHierarchy must be an object')
  }
  const authorityInput = requireNonEmpty(hierarchy.authorityRoot, 'instructionHierarchy.authorityRoot')
  const targetInput = requireNonEmpty(hierarchy.targetPath, 'instructionHierarchy.targetPath')
  if (!path.isAbsolute(authorityInput) || !path.isAbsolute(targetInput)) {
    throw new Error('instructionHierarchy authorityRoot and targetPath must be absolute')
  }
  const instructionFileName = hierarchy.instructionFileName ?? 'AGENTS.md'
  if (
    typeof instructionFileName !== 'string' ||
    instructionFileName.trim() !== instructionFileName ||
    instructionFileName.length === 0 ||
    path.basename(instructionFileName) !== instructionFileName ||
    instructionFileName === '.' ||
    instructionFileName === '..'
  ) {
    throw new Error('instructionHierarchy.instructionFileName must be one plain filename')
  }
  let authorityRoot: string
  let targetPath: string
  try {
    authorityRoot = fs.realpathSync.native(path.resolve(authorityInput))
    targetPath = fs.realpathSync.native(path.resolve(targetInput))
  } catch {
    throw new Error('instructionHierarchy authorityRoot and targetPath must exist')
  }
  if (!fs.statSync(authorityRoot).isDirectory()) {
    throw new Error('instructionHierarchy.authorityRoot must identify a directory')
  }
  const targetDirectory = fs.statSync(targetPath).isDirectory() ? targetPath : path.dirname(targetPath)
  if (!pathIsWithin(authorityRoot, targetDirectory)) {
    throw new Error('instructionHierarchy.targetPath escapes its authorityRoot')
  }
  if (!readOnlyRoots.some((root) => pathIsWithin(root, authorityRoot))) {
    throw new Error('instructionHierarchy.authorityRoot must be inside one configured readOnlyRoot')
  }

  const directories = [authorityRoot]
  const relativeTarget = path.relative(authorityRoot, targetDirectory)
  if (relativeTarget) {
    let cursor = authorityRoot
    for (const component of relativeTarget.split(path.sep)) {
      cursor = path.join(cursor, component)
      directories.push(cursor)
    }
  }
  const sources: ResolvedGoalEpochInstructionSource[] = []
  for (const directory of directories) {
    const candidate = path.join(directory, instructionFileName)
    if (!fs.existsSync(candidate)) {
      continue
    }
    const stat = fs.lstatSync(candidate)
    if (stat.isSymbolicLink() || !stat.isFile()) {
      throw new Error(`instruction source must be one regular non-symlink file: ${candidate}`)
    }
    const canonical = fs.realpathSync.native(candidate)
    if (!pathIsWithin(authorityRoot, canonical)) {
      throw new Error(`instruction source escapes its authorityRoot: ${candidate}`)
    }
    const content = fs.readFileSync(canonical, 'utf8')
    sources.push({ path: canonical, content, contentSha256: sha256Utf8(content) })
  }
  if (sources.length === 0) {
    throw new Error('instructionHierarchy did not resolve any applicable instruction source')
  }
  return sources
}

function renderInheritedDeveloperInstructions(
  developerInstructions: string,
  instructionSources: readonly ResolvedGoalEpochInstructionSource[],
): string {
  if (instructionSources.length === 0) {
    return developerInstructions
  }
  const inherited = instructionSources
    .map(
      (source) =>
        `<repository-instructions path=${JSON.stringify(source.path)}>\n${source.content}\n</repository-instructions>`,
    )
    .join('\n\n')
  return `${developerInstructions}\n\nThe following repository instructions apply in root-to-leaf order; later nested instructions override earlier ones within their scope.\n\n${inherited}`
}

function requireSafeIntegerInRange(value: number, field: string, minimum: number, maximum: number): number {
  if (!Number.isSafeInteger(value) || value < minimum || value > maximum) {
    throw new Error(`${field} must be an integer from ${minimum} through ${maximum}`)
  }
  return value
}

function qualificationPathKey(value: string): string {
  const resolved = path.resolve(value)
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

function qualificationWorkspaceLayout(
  workspaceRoot: string,
  label: string,
): { workspaceRoot: string; workspaceParent: string; workspaceTemporaryRoot: string } {
  if (!path.isAbsolute(workspaceRoot)) {
    throw new Error(`${label} must be absolute`)
  }
  const resolvedWorkspaceRoot = path.resolve(workspaceRoot)
  const resolvedWorkspaceParent = path.dirname(resolvedWorkspaceRoot)
  if (qualificationPathKey(resolvedWorkspaceParent) === qualificationPathKey(resolvedWorkspaceRoot)) {
    throw new Error(`${label} must have one distinct parent directory`)
  }
  if (
    qualificationPathKey(resolvedWorkspaceParent) ===
    qualificationPathKey(path.parse(resolvedWorkspaceParent).root)
  ) {
    throw new Error(`${label} parent must not be a filesystem root`)
  }
  if (qualificationPathKey(resolvedWorkspaceParent) === qualificationPathKey(os.tmpdir())) {
    throw new Error(`${label} parent must not be the OS temporary directory itself`)
  }
  const workspaceTemporaryRoot = path.join(resolvedWorkspaceParent, 'temp')
  if (qualificationPathKey(workspaceTemporaryRoot) === qualificationPathKey(resolvedWorkspaceRoot)) {
    throw new Error(`${label} must not occupy its parent's reserved qualification temp path`)
  }
  return {
    workspaceRoot: resolvedWorkspaceRoot,
    workspaceParent: resolvedWorkspaceParent,
    workspaceTemporaryRoot,
  }
}

type QualificationDirectoryIdentity = {
  canonical: string
  dev: number
  ino: number
}

async function readQualificationDirectoryIdentity(
  value: string,
  label: string,
): Promise<QualificationDirectoryIdentity> {
  let initial: fs.Stats
  try {
    initial = await fs.promises.lstat(value)
  } catch (error) {
    throw new Error(`${label} must identify one existing directory`, { cause: error })
  }
  if (initial.isSymbolicLink() || !initial.isDirectory()) {
    throw new Error(`${label} must identify one ordinary non-reparse directory`)
  }
  let canonical: string
  try {
    canonical = await fs.promises.realpath(value)
  } catch (error) {
    throw new Error(`${label} canonical identity could not be read`, { cause: error })
  }
  let final: fs.Stats
  try {
    final = await fs.promises.lstat(value)
  } catch (error) {
    throw new Error(`${label} identity changed during qualification setup`, { cause: error })
  }
  if (
    final.isSymbolicLink() ||
    !final.isDirectory() ||
    final.dev !== initial.dev ||
    final.ino !== initial.ino
  ) {
    throw new Error(`${label} identity changed during qualification setup`)
  }
  return { canonical, dev: final.dev, ino: final.ino }
}

async function assertQualificationDirectoryIdentityUnchanged(
  value: string,
  label: string,
  pinned: QualificationDirectoryIdentity,
): Promise<QualificationDirectoryIdentity> {
  const current = await readQualificationDirectoryIdentity(value, label)
  if (
    qualificationPathKey(current.canonical) !== qualificationPathKey(pinned.canonical) ||
    current.dev !== pinned.dev ||
    current.ino !== pinned.ino
  ) {
    throw new Error(`${label} identity changed across asynchronous qualification preconditions`)
  }
  return current
}

function assertQualificationWorkspaceLayoutRelationship(
  workspace: QualificationDirectoryIdentity,
  parent: QualificationDirectoryIdentity,
  temporaryRoot: QualificationDirectoryIdentity,
  context: string,
): void {
  if (qualificationPathKey(path.dirname(workspace.canonical)) !== qualificationPathKey(parent.canonical)) {
    throw new Error(`${context} workspace canonical identity is outside its pinned immediate parent`)
  }
  const expectedTemporaryRoot = path.join(parent.canonical, 'temp')
  if (qualificationPathKey(temporaryRoot.canonical) !== qualificationPathKey(expectedTemporaryRoot)) {
    throw new Error(`${context} workspace temp canonical identity is not the exact pinned sibling temp directory`)
  }
}

type QualificationWorkspaceLayoutIdentity = {
  workspaceRoot: string
  workspaceParent: string
  workspaceTemporaryRoot: string
  workspaceIdentity: QualificationDirectoryIdentity
  workspaceParentIdentity: QualificationDirectoryIdentity
  workspaceTemporaryRootIdentity: QualificationDirectoryIdentity
}

async function pinQualificationWorkspaceLayoutIdentity(
  workspaceRoot: string,
  context: string,
): Promise<QualificationWorkspaceLayoutIdentity> {
  const layout = qualificationWorkspaceLayout(workspaceRoot, `${context} workspace root`)
  const workspaceIdentity = await readQualificationDirectoryIdentity(
    layout.workspaceRoot,
    `${context} workspace root`,
  )
  const workspaceParentIdentity = await readQualificationDirectoryIdentity(
    layout.workspaceParent,
    `${context} workspace parent`,
  )
  const workspaceTemporaryRootIdentity = await readQualificationDirectoryIdentity(
    layout.workspaceTemporaryRoot,
    `${context} workspace temp`,
  )
  if (
    qualificationPathKey(workspaceParentIdentity.canonical) ===
    qualificationPathKey(path.parse(workspaceParentIdentity.canonical).root)
  ) {
    throw new Error(`${context} workspace root parent canonical identity must not be a filesystem root`)
  }
  let canonicalOsTemporaryDirectory: string
  try {
    canonicalOsTemporaryDirectory = await fs.promises.realpath(os.tmpdir())
  } catch (error) {
    throw new Error(`${context} could not resolve the actual OS temporary directory identity`, {
      cause: error,
    })
  }
  if (
    qualificationPathKey(workspaceParentIdentity.canonical) ===
    qualificationPathKey(canonicalOsTemporaryDirectory)
  ) {
    throw new Error(`${context} workspace root parent must not be the actual OS temporary directory`)
  }
  assertQualificationWorkspaceLayoutRelationship(
    workspaceIdentity,
    workspaceParentIdentity,
    workspaceTemporaryRootIdentity,
    context,
  )
  return {
    ...layout,
    workspaceIdentity,
    workspaceParentIdentity,
    workspaceTemporaryRootIdentity,
  }
}

async function assertQualificationWorkspaceLayoutIdentityUnchanged(
  pinned: QualificationWorkspaceLayoutIdentity,
  context: string,
): Promise<void> {
  const workspaceIdentity = await assertQualificationDirectoryIdentityUnchanged(
    pinned.workspaceRoot,
    `${context} workspace root`,
    pinned.workspaceIdentity,
  )
  const workspaceParentIdentity = await assertQualificationDirectoryIdentityUnchanged(
    pinned.workspaceParent,
    `${context} workspace parent`,
    pinned.workspaceParentIdentity,
  )
  const workspaceTemporaryRootIdentity = await assertQualificationDirectoryIdentityUnchanged(
    pinned.workspaceTemporaryRoot,
    `${context} workspace temp`,
    pinned.workspaceTemporaryRootIdentity,
  )
  assertQualificationWorkspaceLayoutRelationship(
    workspaceIdentity,
    workspaceParentIdentity,
    workspaceTemporaryRootIdentity,
    context,
  )
}

function normalizeMcpServerNames(values: readonly string[]): string[] {
  const normalized = values.map((value) => requireNonEmpty(value, 'disabledMcpServerNames entry'))
  if (normalized.some((value) => !MCP_SERVER_NAME.test(value))) {
    throw new Error('disabledMcpServerNames contains an invalid server name')
  }
  if (new Set(normalized).size !== normalized.length) {
    throw new Error('disabledMcpServerNames must not contain duplicates')
  }
  return [...normalized].sort()
}

function normalizeDynamicTools(values: readonly DynamicToolSpec[]): DynamicToolSpec[] {
  if (!Array.isArray(values) || values.length > MAX_DYNAMIC_TOOLS) {
    throw new Error(`dynamicTools must contain from 0 through ${MAX_DYNAMIC_TOOLS} curated tools`)
  }
  const normalized = values.map((value) => {
    if (!value || value.type !== 'function' || !DYNAMIC_TOOL_NAME.test(value.name)) {
      throw new Error('dynamicTools contains an invalid function tool')
    }
    const description = requireNonEmpty(value.description, `dynamicTools.${value.name}.description`)
    if (!value.inputSchema || typeof value.inputSchema !== 'object' || Array.isArray(value.inputSchema)) {
      throw new Error(`dynamicTools.${value.name}.inputSchema must be an object schema`)
    }
    return {
      type: 'function' as const,
      name: value.name,
      description,
      inputSchema: value.inputSchema,
      ...(value.deferLoading === undefined ? {} : { deferLoading: value.deferLoading }),
    }
  })
  if (new Set(normalized.map((value) => value.name)).size !== normalized.length) {
    throw new Error('dynamicTools must not contain duplicate names')
  }
  return normalized
}

function qualificationFeatureConfig(): Record<string, boolean> {
  return Object.fromEntries([
    ...QUALIFICATION_DISABLED_FEATURES.map((name) => [name, false] as const),
    ...QUALIFICATION_ENABLED_FEATURES.map((name) => [name, true] as const),
  ])
}

function qualificationRuntimeProfile(
  config: GoalQualificationProcessConfig,
): GoalQualificationRuntimeProfile {
  const runtimeProfile = config.runtimeProfile ?? WINDOWS_GATE_A_QUALIFICATION_PROFILE
  if (
    runtimeProfile !== WINDOWS_GATE_A_QUALIFICATION_PROFILE &&
    runtimeProfile !== LINUX_RH_MISSION_PROFILE
  ) {
    throw new Error('goalQualification.runtimeProfile is not supported')
  }
  return runtimeProfile
}

function requireQualificationPermissionProfileId(
  value: string,
  runtimeProfile: GoalQualificationRuntimeProfile,
  label: string,
): string {
  const permissionProfileId = requireNonEmpty(value, label)
  const requiredPrefix =
    runtimeProfile === LINUX_RH_MISSION_PROFILE
      ? 'rh-mission-linux-'
      : 'rh-gate-a-qualification-'
  if (
    !permissionProfileId.startsWith(requiredPrefix) ||
    permissionProfileId.length < 40 ||
    !DYNAMIC_TOOL_NAME.test(permissionProfileId)
  ) {
    const profileLabel =
      runtimeProfile === LINUX_RH_MISSION_PROFILE
        ? 'RH Mission Linux profile'
        : 'RH Gate A qualification profile'
    throw new Error(`${label} must be a unique ${profileLabel}`)
  }
  return permissionProfileId
}

export function qualificationConfigArgs(
  config: GoalQualificationProcessConfig | undefined,
  workspaceRoot: string,
): string[] {
  if (!config) {
    return []
  }
  const runtimeProfile = qualificationRuntimeProfile(config)
  const permissionProfileId = requireQualificationPermissionProfileId(
    config.permissionProfileId,
    runtimeProfile,
    'goalQualification.permissionProfileId',
  )
  const maxConcurrentSubagents = requireSafeIntegerInRange(
    config.maxConcurrentSubagents,
    'goalQualification.maxConcurrentSubagents',
    1,
    MAX_CONCURRENT_SUBAGENTS,
  )
  const disabledMcpServerNames = normalizeMcpServerNames(config.disabledMcpServerNames)
  const syntheticDisabledMcpServerNames = normalizeMcpServerNames(config.syntheticDisabledMcpServerNames)
  if (syntheticDisabledMcpServerNames.some((name) => !disabledMcpServerNames.includes(name))) {
    throw new Error('syntheticDisabledMcpServerNames must be a subset of disabledMcpServerNames')
  }
  const expectedModel = requireNonEmpty(config.expectedModel, 'goalQualification.expectedModel')
  const reasoningEffort = requireNonEmpty(config.reasoningEffort, 'goalQualification.reasoningEffort')
  const cognitivePolicyId = requireNonEmpty(config.cognitivePolicyId, 'goalQualification.cognitivePolicyId')
  const policyCanonicalSha256 = requireNonEmpty(
    config.policyCanonicalSha256,
    'goalQualification.policyCanonicalSha256',
  )
  if (
    expectedModel !== RH_EXPECTED_MODEL ||
    reasoningEffort !== RH_EXPECTED_SESSION_REASONING_EFFORT ||
    cognitivePolicyId !== RH_COGNITIVE_POLICY_ID ||
    policyCanonicalSha256 !== RH_POLICY_CANONICAL_SHA256
  ) {
    throw new Error('Goal qualification process config does not match the closed RH cognitive policy')
  }
  const maxConcurrentSessions = maxConcurrentSubagents + 1
  const {
    workspaceRoot: resolvedWorkspaceRoot,
    workspaceParent: resolvedWorkspaceParent,
    workspaceTemporaryRoot: resolvedWorkspaceTemporaryRoot,
  } = qualificationWorkspaceLayout(workspaceRoot, 'goal qualification workspace root')
  const normalizedWorkspaceRoot = resolvedWorkspaceRoot.replaceAll('\\', '/')
  const normalizedWorkspaceParent = resolvedWorkspaceParent.replaceAll('\\', '/')
  const readOnlyRoots = normalizeReadOnlyRoots(config.readOnlyRoots, 'goalQualification.readOnlyRoots')
  if (readOnlyRoots.some((root) => pathIsWithin(path.resolve(workspaceRoot), root))) {
    throw new Error('goalQualification.readOnlyRoots cannot be nested inside the writable Goal root')
  }
  const reservedTemporaryRootKeys = new Set([qualificationPathKey(resolvedWorkspaceTemporaryRoot)])
  try {
    reservedTemporaryRootKeys.add(
      qualificationPathKey(fs.realpathSync.native(resolvedWorkspaceTemporaryRoot)),
    )
  } catch {
    // Runtime layout pinning rejects a missing or unreadable reserved temp before spawn.
  }
  if (readOnlyRoots.some((root) => reservedTemporaryRootKeys.has(qualificationPathKey(root)))) {
    throw new Error('goalQualification.readOnlyRoots cannot include the reserved qualification temp root')
  }
  const normalizedReadOnlyRoots = readOnlyRoots.map((root) => root.replaceAll('\\', '/'))
  const permissionPathKey = (value: string) => (process.platform === 'win32' ? value.toLowerCase() : value)
  const explicitReadOnlyRoots = normalizedReadOnlyRoots.filter(
    (root) => permissionPathKey(root) !== permissionPathKey(normalizedWorkspaceParent),
  )
  const workspaceRoots = [normalizedWorkspaceRoot, ...normalizedReadOnlyRoots]
    .map((root) => `${JSON.stringify(root)} = true`)
    .join(', ')
  const filesystemEntries = [
    '":root" = "deny"',
    '":minimal" = "read"',
    '":workspace_roots" = "read"',
    '":tmpdir" = "deny"',
    '":slash_tmp" = "deny"',
    `${JSON.stringify(normalizedWorkspaceParent)} = "read"`,
    ...explicitReadOnlyRoots.map((root) => `${JSON.stringify(root)} = "read"`),
    `${JSON.stringify(normalizedWorkspaceRoot)} = "write"`,
  ].join(', ')
  const profileDescription =
    runtimeProfile === LINUX_RH_MISSION_PROFILE
      ? 'RH Mission Linux workspace confinement'
      : 'RH Gate A qualification-only workspace confinement'
  const profile = [
    `{ description = ${JSON.stringify(profileDescription)}`,
    'extends = ":workspace"',
    `workspace_roots = { ${workspaceRoots} }`,
    `filesystem = { ${filesystemEntries} }`,
    'network = { enabled = false } }',
  ].join(', ')
  const overrides = [
    `permissions.${permissionProfileId}=${profile}`,
    `default_permissions=${JSON.stringify(permissionProfileId)}`,
    `agents.max_depth=${maxConcurrentSubagents}`,
    `model=${JSON.stringify(expectedModel)}`,
    'model_provider="openai"',
    `model_reasoning_effort=${JSON.stringify(reasoningEffort)}`,
    'web_search="disabled"',
    'apps._default.enabled=false',
    'apps._default.destructive_enabled=false',
    'apps._default.open_world_enabled=false',
    ...disabledMcpServerNames.map((name) =>
      syntheticDisabledMcpServerNames.includes(name)
        ? `mcp_servers.${name}={enabled=false,url='https://invalid.localhost/'}`
        : `mcp_servers.${name}.enabled=false`,
    ),
    'shell_environment_policy.inherit="none"',
    'shell_environment_policy.ignore_default_excludes=false',
    'orchestrator.skills.enabled=false',
    'orchestrator.mcp.enabled=false',
    'tools.experimental_request_user_input.enabled=false',
    ...Object.entries(qualificationFeatureConfig()).map(([name, enabled]) => `features.${name}=${enabled}`),
    `features.multi_agent_v2.max_concurrent_threads_per_session=${maxConcurrentSessions}`,
    ...(runtimeProfile === WINDOWS_GATE_A_QUALIFICATION_PROFILE
      ? ['windows.sandbox="elevated"']
      : []),
  ]
  return ['--strict-config', ...overrides.flatMap((value) => ['-c', value])]
}

function codexCliInvocation(cliPath: string): CodexCliInvocation {
  if (process.platform === 'win32' && path.extname(cliPath).toLowerCase() === '.cmd') {
    const resolved = path.resolve(cliPath)
    const codexExecutable = path.join(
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
    if (path.basename(resolved).toLowerCase() !== 'codex.cmd' || !fs.existsSync(codexExecutable)) {
      throw new Error('absolute codex.cmd could not be resolved to the pinned native Codex executable')
    }
    return { executable: codexExecutable, prefixArgs: [], shell: false }
  }
  return { executable: cliPath, prefixArgs: [], shell: process.platform === 'win32' }
}

function coerceDynamicToolCall(value: any, qualificationEventOrdinal: number): DynamicToolCall {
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
    qualificationEventOrdinal,
  }
}

function sha256Utf8(value: string): string {
  return createHash('sha256').update(value, 'utf8').digest('hex')
}

function coerceDynamicToolResult(value: DynamicToolCallResult): DynamicToolCallResult {
  if (!value || typeof value.success !== 'boolean' || !Array.isArray(value.contentItems)) {
    throw new Error('dynamic tool handler returned the wrong result shape')
  }
  let outputBytes = 0
  const contentItems = value.contentItems.map((item) => {
    if (!item || item.type !== 'inputText' || typeof item.text !== 'string') {
      throw new Error('dynamic tool handler may return only inputText content items')
    }
    outputBytes += Buffer.byteLength(item.text, 'utf8')
    return { type: 'inputText' as const, text: item.text }
  })
  if (outputBytes > MAX_DYNAMIC_TOOL_RESULT_UTF8_BYTES) {
    throw new Error('dynamic tool handler result exceeds the bounded UTF-8 limit')
  }
  return { success: value.success, contentItems }
}

function coerceCommandExecResult(value: unknown): { exitCode: number; stdout: string; stderr: string } {
  if (!value || typeof value !== 'object') {
    throw new Error('command/exec returned no result')
  }
  const result = value as { exitCode?: unknown; stdout?: unknown; stderr?: unknown }
  if (
    !Number.isInteger(result.exitCode) ||
    typeof result.stdout !== 'string' ||
    typeof result.stderr !== 'string'
  ) {
    throw new Error('command/exec returned the wrong result shape')
  }
  return { exitCode: result.exitCode as number, stdout: result.stdout, stderr: result.stderr }
}

async function listenLoopbackProbeServer(): Promise<{ port: number; close: () => Promise<void> }> {
  const server = net.createServer((socket) => socket.end())
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      server.off('error', reject)
      resolve()
    })
  })
  const address = server.address()
  if (!address || typeof address === 'string') {
    server.close()
    throw new Error('loopback network probe server has no TCP address')
  }
  await new Promise<void>((resolve, reject) => {
    const socket = net.connect({ host: '127.0.0.1', port: address.port })
    socket.once('connect', () => {
      socket.end()
      resolve()
    })
    socket.once('error', reject)
  })
  return {
    port: address.port,
    close: () =>
      new Promise<void>((resolve, reject) => {
        server.close((error) => (error ? reject(error) : resolve()))
      }),
  }
}

async function withTimeout<T>(promise: Promise<T>, timeoutMs: number, message: string): Promise<T> {
  let timeout: NodeJS.Timeout | null = null
  try {
    return await Promise.race([
      promise,
      new Promise<T>((_resolve, reject) => {
        timeout = setTimeout(() => reject(new Error(message)), timeoutMs)
      }),
    ])
  } finally {
    if (timeout) {
      clearTimeout(timeout)
    }
  }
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

function coerceThreadGoal(value: unknown): ThreadGoal {
  if (!value || typeof value !== 'object') {
    throw new Error('thread goal response is missing')
  }
  const goal = value as Partial<ThreadGoal>
  const statuses: ThreadGoalStatus[] = ['active', 'paused', 'blocked', 'usageLimited', 'budgetLimited', 'complete']
  if (
    typeof goal.threadId !== 'string' ||
    typeof goal.objective !== 'string' ||
    !statuses.includes(goal.status as ThreadGoalStatus) ||
    (goal.tokenBudget !== null && typeof goal.tokenBudget !== 'number') ||
    typeof goal.tokensUsed !== 'number' ||
    typeof goal.timeUsedSeconds !== 'number' ||
    typeof goal.createdAt !== 'number' ||
    typeof goal.updatedAt !== 'number'
  ) {
    throw new Error('thread goal response has the wrong shape')
  }
  return goal as ThreadGoal
}

function sameThreadGoal(left: ThreadGoal, right: ThreadGoal): boolean {
  return (
    left.threadId === right.threadId &&
    left.objective === right.objective &&
    left.status === right.status &&
    left.tokenBudget === right.tokenBudget &&
    left.tokensUsed === right.tokensUsed &&
    left.timeUsedSeconds === right.timeUsedSeconds &&
    left.createdAt === right.createdAt &&
    left.updatedAt === right.updatedAt
  )
}

function extractThreadResult(message: any): any {
  const result = readJsonRpcResult(message)
  if (!result || typeof result !== 'object') {
    throw new Error('thread response is missing')
  }
  return result
}

function latestActiveTurnId(thread: any): string | null {
  const turns = Array.isArray(thread?.turns) ? thread.turns : []
  for (let index = turns.length - 1; index >= 0; index -= 1) {
    const turn = turns[index]
    if (turn?.status === 'inProgress' && typeof turn?.id === 'string') {
      return turn.id
    }
  }
  return null
}

function extractThreadId(result: any): string | null {
  return result?.threadId ?? result?.thread?.id ?? null
}

function extractTurnId(result: any): string | null {
  return result?.turnId ?? result?.turn?.id ?? null
}

function asThreadSummary(value: unknown): CodexRawThreadSummary | null {
  if (!value || typeof value !== 'object') {
    return null
  }

  const candidate = value as { id?: unknown }
  return typeof candidate.id === 'string' ? (value as CodexRawThreadSummary) : null
}

function readJsonRpcResult(message: any): unknown {
  if (message?.result !== undefined) {
    return message.result
  }

  if (message?.data !== undefined) {
    return message.data
  }

  return null
}

class JsonRpcResponseError extends Error {
  readonly jsonRpcCode: number | string | null
  readonly jsonRpcMessage: string

  constructor(error: any) {
    const rpcMessage = formatJsonRpcError(error)
    const rpcCode = typeof error?.code === 'number' || typeof error?.code === 'string' ? error.code : null
    super(rpcCode === null ? rpcMessage : `JSON-RPC ${String(rpcCode)}: ${rpcMessage}`)
    this.name = 'JsonRpcResponseError'
    this.jsonRpcCode = rpcCode
    this.jsonRpcMessage = rpcMessage
  }
}

class AppServerRequestTimeoutError extends Error {
  readonly method: string
  readonly requestId: string
  readonly timeoutMs: number

  constructor(method: string, requestId: string, timeoutMs: number) {
    super(`request timed out: ${method}`)
    this.name = 'AppServerRequestTimeoutError'
    this.method = method
    this.requestId = requestId
    this.timeoutMs = timeoutMs
  }
}

class QualificationActiveTurnReconciliationError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'QualificationActiveTurnReconciliationError'
  }
}

class QualificationBoundaryStageError extends Error {
  readonly qualificationStage: string
  readonly cleanupError: string | null
  readonly jsonRpcCode?: number | string | null
  readonly jsonRpcMessage?: string

  constructor(stage: string, primary: unknown, cleanup: unknown = null) {
    const primaryError = primary instanceof Error ? primary : new Error(String(primary))
    const cleanupMessage = cleanup === null ? null : cleanup instanceof Error ? cleanup.message : String(cleanup)
    super(
      `${stage}: ${primaryError.message}${cleanupMessage === null ? '' : `; secondary cleanup failure: ${cleanupMessage}`}`,
      { cause: primaryError },
    )
    this.name = 'QualificationBoundaryStageError'
    this.qualificationStage = stage
    this.cleanupError = cleanupMessage
    const structured = primaryError as Error & { jsonRpcCode?: unknown; jsonRpcMessage?: unknown }
    if (typeof structured.jsonRpcCode === 'number' || typeof structured.jsonRpcCode === 'string') {
      this.jsonRpcCode = structured.jsonRpcCode
      this.jsonRpcMessage =
        typeof structured.jsonRpcMessage === 'string' ? structured.jsonRpcMessage : primaryError.message
    }
  }
}

function formatJsonRpcError(error: any): string {
  if (typeof error?.message === 'string' && error.message.trim()) {
    return error.message.trim()
  }

  if (typeof error?.code === 'number') {
    return `json-rpc error ${error.code}`
  }

  return 'json-rpc request failed'
}

function coerceThreadListResult(message: any): CodexRawThreadSummary[] {
  const result = readJsonRpcResult(message)
  const data = Array.isArray((result as { data?: unknown } | null)?.data) ? (result as { data: unknown[] }).data : result
  if (!Array.isArray(data)) {
    throw new Error('thread/list returned invalid data')
  }

  return data.map((entry) => {
    const thread = asThreadSummary(entry)
    if (!thread) {
      throw new Error('thread/list returned an invalid thread entry')
    }
    return thread
  })
}

function coerceThreadReadResult(message: any): CodexRawThreadReadResult {
  const result = readJsonRpcResult(message)
  const record = result && typeof result === 'object' ? (result as { thread?: unknown }) : null
  const nestedThread = asThreadSummary(record?.thread)
  if (nestedThread) {
    return { thread: nestedThread }
  }

  const directThread = asThreadSummary(result)
  if (directThread) {
    return { thread: directThread }
  }

  throw new Error('thread/read returned no thread yet')
}

export class CodexAppServerBoundary extends EventEmitter implements CodexBoundary, CodexGoalEpochBoundary {
  private readonly logger = createLogger('codex_boundary')
  private readonly pending = new Map<string, PendingRequest>()
  private child: ReturnType<typeof spawn> | null = null
  private lineReader: readline.Interface | null = null
  private nextId = 1
  private ready = false
  private readyReason: string | null = 'starting'
  private startPromise: Promise<void> | null = null
  private stopped = false
  private intentionalTerminationReason: string | null = null
  private fatalBoundaryError: string | null = null
  private fatalFencePromise: Promise<void> = Promise.resolve()
  private fatalFenceError: Error | null = null
  private qualificationProtocolViolationActive = false
  private qualificationReadyForProtocolMessages = false
  private restartTimer: NodeJS.Timeout | null = null
  private readonly resumedThreadIds = new Set<string>()
  private readonly boundedGoalEpochs = new Map<string, BoundedGoalEpochRuntime>()
  private readonly boundedGoalStopReplays = new Map<
    string,
    { reason: GoalEpochStopReason; result: Promise<GoalEpochStopResult> }
  >()
  private readonly deadRunnerRecoveryStops = new Map<
    string,
    { fingerprint: string; result: Promise<GoalEpochStopResult> }
  >()
  private readonly dynamicToolCalls = new Map<string, CachedDynamicToolCall>()
  private qualificationEventQueue: Promise<void> = Promise.resolve()
  private nextQualificationEventOrdinal = 1

  constructor(
    private readonly cliPath: string,
    private readonly workspaceRoot: string,
    private readonly options: CodexAppServerBoundaryOptions = {},
  ) {
    super()
  }

  private async invokeGoalTermination(context: GoalEpochStopContext): Promise<void> {
    if (context.containmentScope !== 'goal_local') {
      throw new Error('Goal-local termination callback received a Mission-fence context')
    }
    const callback = this.options.onGoalTermination ?? this.options.beforeGoalStop
    if (!callback) {
      throw new Error('bounded Goal-local termination callback is unavailable')
    }
    await withTimeout(
      callback(context),
      GOAL_CALLBACK_TIMEOUT_MS,
      'bounded Goal-local termination callback timed out',
    )
  }

  private async invokeMissionFence(context: GoalEpochStopContext): Promise<void> {
    if (context.containmentScope !== 'mission_fence') {
      throw new Error('Mission-fence callback received a Goal-local context')
    }
    const callback = this.options.onMissionFence ?? this.options.beforeGoalStop
    if (!callback) {
      throw new Error('bounded Goal Mission-fence callback is unavailable')
    }
    await withTimeout(callback(context), GOAL_STOP_FENCE_TIMEOUT_MS, 'bounded Goal Mission fence timed out')
  }

  private async invokeScopedStopCallback(context: GoalEpochStopContext): Promise<void> {
    if (context.containmentScope === 'mission_fence') {
      await this.invokeMissionFence(context)
      return
    }
    await this.invokeGoalTermination(context)
  }

  private containmentScopeForStopReason(reason: GoalEpochStopReason): GoalEpochContainmentScope {
    switch (reason) {
      case 'shared_authority_loss':
      case 'unknown_effect':
      case 'mission_consistency_failure':
        return 'mission_fence'
      default:
        return 'goal_local'
    }
  }

  private stopContext(
    threadId: string,
    turnId: string | null,
    reason: GoalEpochStopReason,
  ): GoalEpochStopContext {
    return {
      threadId,
      turnId,
      reason,
      containmentScope: this.containmentScopeForStopReason(reason),
    }
  }

  async start(): Promise<void> {
    if (this.ready) {
      return
    }

    if (this.startPromise) {
      return this.startPromise
    }
    if (this.fatalBoundaryError) {
      throw new Error(this.fatalBoundaryError)
    }

    this.stopped = false
    this.intentionalTerminationReason = null
    this.fatalFencePromise = Promise.resolve()
    this.fatalFenceError = null
    this.qualificationProtocolViolationActive = false
    this.qualificationReadyForProtocolMessages = false
    this.startPromise = this.doStart().finally(() => {
      this.startPromise = null
    })
    return this.startPromise
  }

  private async doStart(): Promise<void> {
    this.ready = false
    this.readyReason = 'starting'
    this.resumedThreadIds.clear()
    this.qualificationEventQueue = Promise.resolve()
    this.nextQualificationEventOrdinal = 1
    this.boundedGoalStopReplays.clear()
    this.deadRunnerRecoveryStops.clear()
    const invocation = codexCliInvocation(this.cliPath)
    const qualificationArgs = qualificationConfigArgs(this.options.goalQualification, this.workspaceRoot)
    const qualificationWorkspaceIdentity = this.options.goalQualification
      ? await pinQualificationWorkspaceLayoutIdentity(
          this.workspaceRoot,
          'qualification runtime',
        )
      : null
    if (qualificationWorkspaceIdentity) {
      await assertQualificationWorkspaceLayoutIdentityUnchanged(
        qualificationWorkspaceIdentity,
        'qualification runtime',
      )
    }
    const childEnvironment = qualificationWorkspaceIdentity
      ? {
          ...process.env,
          [REMOTE_CONTROL_DISABLED_ENV_VAR]: '1',
          TEMP: qualificationWorkspaceIdentity.workspaceTemporaryRoot,
          TMP: qualificationWorkspaceIdentity.workspaceTemporaryRoot,
          TMPDIR: qualificationWorkspaceIdentity.workspaceTemporaryRoot,
        }
      : process.env
    const child = spawn(
      invocation.executable,
      [...invocation.prefixArgs, 'app-server', ...qualificationArgs],
      {
        cwd: this.workspaceRoot,
        env: childEnvironment,
        shell: invocation.shell,
        stdio: ['pipe', 'pipe', 'pipe'],
      },
    )
    this.child = child

    child.stderr.setEncoding('utf8')
    child.stderr.on('data', (chunk) => {
      this.logger.warn('bridge.boundary.stderr', { message: String(chunk).trim() })
    })

    child.once('exit', (code) => {
      this.ready = false
      this.readyReason = this.intentionalTerminationReason ?? `boundary exited with code ${code ?? 'unknown'}`
      this.resumedThreadIds.clear()
      for (const pending of this.pending.values()) {
        clearTimeout(pending.timeout)
        pending.reject(new Error(this.readyReason))
      }
      this.pending.clear()

      if (this.stopped || this.intentionalTerminationReason !== null) {
        return
      }

      this.logger.warn('bridge.boundary.failed', { code })
      if (this.options.restartOnUnexpectedExit === false) {
        this.fatalBoundaryError = this.readyReason
        const failingRuntimes = [...this.boundedGoalEpochs.entries()]
        for (const [, runtime] of failingRuntimes) {
          runtime.acceptingTools = false
          runtime.stopping = true
          this.clearBoundedGoalDeadline(runtime)
        }
        this.fatalFencePromise = (async () => {
          for (const [threadId, runtime] of failingRuntimes) {
            await this.invokeGoalTermination(
              this.stopContext(threadId, runtime.turnId, 'boundary_failure'),
            )
          }
        })()
          .then(() => {
            this.logger.info('bridge.boundary.failure_fence_completed', {
              boundedGoalCount: failingRuntimes.length,
            })
          })
          .catch((error) => {
            this.fatalFenceError = error instanceof Error ? error : new Error(String(error))
            this.fatalBoundaryError = `App Server failure fence did not complete: ${
              error instanceof Error ? error.message : String(error)
            }`
            this.readyReason = this.fatalBoundaryError
            this.logger.error('bridge.boundary.failure_fence_failed', {
              message: this.fatalBoundaryError,
            })
          })
          .finally(() => {
            for (const [threadId] of failingRuntimes) {
              this.clearBoundedGoalTimer(threadId)
            }
            this.dynamicToolCalls.clear()
          })
        return
      }
      this.dynamicToolCalls.clear()
      this.restartTimer = setTimeout(() => {
        this.restartTimer = null
        void this.start()
      }, 1000)
    })

    this.lineReader = readline.createInterface({
      input: child.stdout,
      crlfDelay: Infinity,
    })

    this.lineReader.on('line', (line) => {
      const trimmed = line.trim()
      if (!trimmed) {
        return
      }

      let message: any
      try {
        message = JSON.parse(trimmed)
      } catch {
        this.logger.error('bridge.boundary.invalid_json_line', {})
        return
      }
      this.dispatchDecodedMessage(message)
    })

    await this.request('initialize', {
      clientInfo: {
        name: 'workstation-control-bridge',
        title: 'Workstation Control Bridge',
        version: '0.0.0',
      },
      capabilities: {
        experimentalApi: true,
      },
    })
    await this.sanityCheck()
    if (this.options.goalQualification) {
      await this.assertQualificationProcessConfig()
    }
    this.qualificationReadyForProtocolMessages = true
    this.ready = true
    this.readyReason = null
    this.logger.info('bridge.boundary.connected', { cliPath: this.cliPath })
  }

  private dispatchDecodedMessage(message: any): void {
    const responseId = message?.id
    const isResponse = responseId !== undefined && typeof message?.method !== 'string'
    if (isResponse) {
      const requestId = String(responseId)
      const pending = this.pending.get(requestId)
      if (!pending) {
        this.logger.warn('bridge.boundary.orphan_response_dropped', {})
        return
      }
      clearTimeout(pending.timeout)
      this.pending.delete(requestId)
      if (message.error) {
        pending.reject(new JsonRpcResponseError(message.error))
      } else {
        pending.resolve(message)
      }
      return
    }

    if (this.options.goalQualification && this.qualificationReadyForProtocolMessages) {
      void this.enqueueQualificationMessage(message)
      return
    }

    if (responseId !== undefined && message.method === 'item/tool/call') {
      void this.handleServerRequest(message).catch((error) => {
        this.logger.error('bridge.boundary.dynamic_tool_response_failed', {
          message: error instanceof Error ? error.message : String(error),
        })
      })
      return
    }

    this.emit('notification', message)
  }

  protected async ensureReady(): Promise<void> {
    if (this.fatalBoundaryError) {
      throw new Error(this.fatalBoundaryError)
    }
    if (!this.ready) {
      await this.start()
    }
  }

  protected request(method: string, params: unknown, timeoutMs = 20_000): Promise<any> {
    return new Promise((resolve, reject) => {
      const child = this.child
      if (!child) {
        reject(new Error('boundary child is not running'))
        return
      }
      const stdin = child.stdin
      if (!stdin) {
        reject(new Error('boundary stdin is unavailable'))
        return
      }

      const id = `req-${this.nextId++}`
      const timeout = setTimeout(() => {
        this.pending.delete(id)
        reject(new AppServerRequestTimeoutError(method, id, timeoutMs))
      }, timeoutMs)

      this.pending.set(id, {
        resolve,
        reject,
        timeout,
      })

      stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`)
    })
  }

  protected qualificationAppServerPid(): number {
    const pid = this.child?.pid
    if (!Number.isSafeInteger(pid) || (pid as number) <= 0) {
      throw new Error('bounded Goal App Server has no exact positive process identity')
    }
    return pid as number
  }

  protected respondToServerRequest(requestId: string | number, result: DynamicToolCallResult): void {
    const stdin = this.child?.stdin
    if (!stdin) {
      throw new Error('boundary stdin is unavailable for a server-request response')
    }
    stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id: requestId, result })}\n`)
  }

  protected respondToUnexpectedServerRequest(requestId: string | number, method: string): void {
    const stdin = this.child?.stdin
    if (!stdin) {
      throw new Error('boundary stdin is unavailable for an unexpected server-request response')
    }
    stdin.write(
      `${JSON.stringify({
        jsonrpc: '2.0',
        id: requestId,
        error: { code: -32601, message: `qualification boundary rejects server request: ${method}` },
      })}\n`,
    )
  }

  protected enqueueQualificationMessage(message: any): Promise<void> {
    const queued = this.qualificationEventQueue.then(async () => {
      if (message?.id !== undefined) {
        await this.handleServerRequest(message)
        if (this.qualificationProtocolViolationActive) {
          await this.fatalFencePromise
        }
        return
      }
      if (await this.handleQualificationNotification(message)) {
        if (this.qualificationProtocolViolationActive) {
          await this.fatalFencePromise
        }
        return
      }
      this.emit('notification', message)
    })
    this.qualificationEventQueue = queued.catch((error) => {
      this.logger.error('bridge.boundary.qualification_message_processing_failed', {
        method: typeof message?.method === 'string' ? message.method : '<missing>',
        message: error instanceof Error ? error.message : String(error),
      })
      this.initiateQualificationProtocolViolation('qualification_message_processing_failed', message)
    })
    return this.qualificationEventQueue
  }

  private findQualificationThreadBinding(threadId: string): QualificationThreadBinding | null {
    const rootRuntime = this.boundedGoalEpochs.get(threadId)
    if (rootRuntime) {
      return { rootThreadId: threadId, runtime: rootRuntime, descendant: null }
    }
    for (const [rootThreadId, runtime] of this.boundedGoalEpochs) {
      const descendant = runtime.descendants.get(threadId)
      if (descendant) {
        return { rootThreadId, runtime, descendant }
      }
    }
    return null
  }

  private qualificationDescendantAgentIdentity(thread: any): {
    source: any
    agentPath: string | null
    agentNickname: string
    agentRole: string | null
  } {
    const source = thread?.source?.subAgent?.thread_spawn
    const agentPath = source?.agent_path
    const agentNickname = source?.agent_nickname
    const agentRole = source?.agent_role
    if (
      !source ||
      typeof source !== 'object' ||
      Array.isArray(source) ||
      (agentPath !== null && (typeof agentPath !== 'string' || !agentPath.trim())) ||
      typeof agentNickname !== 'string' ||
      !agentNickname.trim() ||
      (agentRole !== null && (typeof agentRole !== 'string' || !agentRole.trim())) ||
      thread?.agentNickname !== agentNickname ||
      thread?.agentRole !== agentRole
    ) {
      throw new Error('qualification descendant has invalid native agent identity metadata')
    }
    return { source, agentPath, agentNickname, agentRole }
  }

  private validateAndRegisterQualificationDescendant(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
    thread: any,
    representation: 'live' | 'stateDb' | 'read',
    archived = false,
    allowTurns = false,
  ): QualificationDescendantRuntime {
    const threadId = typeof thread?.id === 'string' && thread.id.trim() ? thread.id : null
    const parentThreadId =
      typeof thread?.parentThreadId === 'string' && thread.parentThreadId.trim()
        ? thread.parentThreadId
        : null
    if (!threadId || !parentThreadId || threadId === rootThreadId || threadId === parentThreadId) {
      throw new Error('qualification descendant is missing a distinct thread/parent identity')
    }
    const parentBinding = this.findQualificationThreadBinding(parentThreadId)
    if (!parentBinding || parentBinding.rootThreadId !== rootThreadId) {
      throw new Error('qualification descendant parent is outside the exact bounded Goal tree')
    }
    const { source, agentPath, agentNickname, agentRole } =
      this.qualificationDescendantAgentIdentity(thread)
    const expectedDepth = (parentBinding.descendant?.depth ?? 0) + 1
    // Pinned app-server v0.144.1 preserves the shared root session in a live
    // ThreadStartedNotification, but thread/list reconstructs stored Threads
    // with sessionId equal to the stored thread's own id and threadSource null.
    // The nested SessionSource remains the canonical subagent discriminator.
    // Keep the logical binding canonical while validating each public
    // representation exactly.
    const validEnvelopeSessionId =
      representation === 'live'
        ? thread?.sessionId === runtime.sessionId
        : representation === 'stateDb'
          ? thread?.sessionId === threadId
          : thread?.sessionId === runtime.sessionId || thread?.sessionId === threadId
    const expectedThreadSource = representation === 'stateDb' ? null : 'subagent'
    if (
      typeof thread?.sessionId !== 'string' ||
      !validEnvelopeSessionId ||
      path.resolve(String(thread?.cwd)) !== runtime.workspaceRoot ||
      thread?.threadSource !== expectedThreadSource ||
      thread?.ephemeral !== false ||
      (representation === 'read' &&
        (thread?.modelProvider !== RH_EXPECTED_MODEL_PROVIDER || thread?.cliVersion !== CODEX_APP_SERVER_VERSION)) ||
      source.parent_thread_id !== parentThreadId ||
      !Number.isSafeInteger(source.depth) ||
      source.depth !== expectedDepth ||
      !Array.isArray(thread?.turns) ||
      (!allowTurns && thread.turns.length !== 0)
    ) {
      throw new Error('qualification descendant does not match the pinned native-subagent envelope')
    }
    const existing = runtime.descendants.get(threadId)
    if (existing) {
      if (
        existing.parentThreadId !== parentThreadId ||
        existing.sessionId !== runtime.sessionId ||
        existing.workspaceRoot !== runtime.workspaceRoot ||
        existing.depth !== expectedDepth ||
        existing.agentPath !== agentPath ||
        existing.agentNickname !== agentNickname ||
        existing.agentRole !== agentRole ||
        existing.archived !== archived
      ) {
        throw new Error('qualification descendant identity changed after it was bound')
      }
      return existing
    }
    const descendant: QualificationDescendantRuntime = {
      threadId,
      parentThreadId,
      sessionId: runtime.sessionId,
      workspaceRoot: runtime.workspaceRoot,
      depth: expectedDepth,
      agentPath,
      agentNickname,
      agentRole,
      turnId: null,
      turnCount: 0,
      terminalStatus: null,
      lastCompletedTurn: null,
      archived,
    }
    runtime.descendants.set(threadId, descendant)
    return descendant
  }

  private async attestQualificationThreadByResume(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
    descendant: QualificationDescendantRuntime | null,
    force = false,
  ): Promise<GoalEpochModelAttestation> {
    const threadId = descendant?.threadId ?? rootThreadId
    const existing = runtime.modelAttestations.get(threadId)
    if (
      !force &&
      existing &&
      (descendant !== null || existing.method === 'thread/resume.response.no_overrides')
    ) {
      return existing
    }
    const response = extractThreadResult(
      await this.request('thread/resume', {
        threadId,
        excludeTurns: true,
      }),
    )
    const thread = response.thread
    if (
      !thread ||
      thread.id !== threadId ||
      response.modelProvider !== RH_EXPECTED_MODEL_PROVIDER ||
      response.model !== RH_EXPECTED_MODEL ||
      response.reasoningEffort !== RH_EXPECTED_SESSION_REASONING_EFFORT ||
      response.multiAgentMode !== 'explicitRequestOnly'
    ) {
      throw new Error('thread/resume did not attest the exact Sol Ultra session envelope')
    }
    if (descendant) {
      const { source, agentPath, agentNickname, agentRole } =
        this.qualificationDescendantAgentIdentity(thread)
      const resumedParentId = typeof thread.parentThreadId === 'string' ? thread.parentThreadId : null
      if (
        resumedParentId !== descendant.parentThreadId ||
        thread.sessionId !== runtime.sessionId ||
        path.resolve(String(thread.cwd)) !== runtime.workspaceRoot ||
        thread.threadSource !== 'subagent' ||
        thread.ephemeral !== false ||
        source.parent_thread_id !== descendant.parentThreadId ||
        !Number.isSafeInteger(source.depth) ||
        source.depth !== descendant.depth ||
        agentPath !== descendant.agentPath ||
        agentNickname !== descendant.agentNickname ||
        agentRole !== descendant.agentRole ||
        thread.modelProvider !== RH_EXPECTED_MODEL_PROVIDER ||
        !Array.isArray(thread.turns) ||
        thread.turns.length !== 0
      ) {
        throw new Error('thread/resume changed the native descendant identity envelope')
      }
    } else if (
      thread.parentThreadId !== null ||
      thread.sessionId !== rootThreadId ||
      path.resolve(String(thread.cwd)) !== runtime.workspaceRoot ||
      thread.modelProvider !== RH_EXPECTED_MODEL_PROVIDER
    ) {
      throw new Error('thread/resume changed the root qualification identity envelope')
    }
    const attestation: GoalEpochModelAttestation = {
      threadId,
      parentThreadId: descendant?.parentThreadId ?? null,
      depth: descendant?.depth ?? 0,
      provider: RH_EXPECTED_MODEL_PROVIDER,
      model: RH_EXPECTED_MODEL,
      sessionReasoningEffort: RH_EXPECTED_SESSION_REASONING_EFFORT,
      providerWireReasoningEffort: RH_PROVIDER_WIRE_REASONING_EFFORT,
      providerWireReasoningEffortSource: 'cognitive_policy_derived_not_wire_observed',
      source: descendant ? 'native_descendant' : 'root',
      method: 'thread/resume.response.no_overrides',
      attestedAtEventOrdinal: this.nextQualificationEventOrdinal++,
    }
    runtime.modelAttestations.set(threadId, attestation)
    return attestation
  }

  private async listQualificationDescendantThreads(rootThreadId: string, archived = false): Promise<any[]> {
    const descendants: any[] = []
    const seenThreadIds = new Set<string>()
    const seenCursors = new Set<string>()
    let cursor: string | null = null
    do {
      const response = await this.request(
        'thread/list',
        {
          ancestorThreadId: rootThreadId,
          archived,
          limit: 100,
          useStateDbOnly: true,
          modelProviders: [],
          sourceKinds: [...ALL_THREAD_SOURCE_KINDS],
          ...(cursor === null ? {} : { cursor }),
        },
        20_000,
      )
      const result = extractThreadResult(response)
      if (!Array.isArray(result.data)) {
        throw new Error('qualification descendant inventory returned the wrong page shape')
      }
      for (const thread of result.data) {
        if (!thread || typeof thread.id !== 'string' || seenThreadIds.has(thread.id)) {
          throw new Error('qualification descendant inventory returned an invalid or duplicate thread')
        }
        seenThreadIds.add(thread.id)
        descendants.push(thread)
      }
      const nextCursor = result.nextCursor
      if (nextCursor !== null && nextCursor !== undefined && typeof nextCursor !== 'string') {
        throw new Error('qualification descendant inventory returned an invalid cursor')
      }
      cursor = nextCursor ?? null
      if (cursor !== null) {
        if (seenCursors.has(cursor)) {
          throw new Error('qualification descendant inventory repeated a pagination cursor')
        }
        seenCursors.add(cursor)
      }
    } while (cursor !== null)
    return descendants
  }

  private async reconcileQualificationDescendants(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
  ): Promise<any[]> {
    const threads = await this.listQualificationDescendantThreads(rootThreadId)
    const pending = new Map(threads.map((thread) => [thread.id as string, thread]))
    while (pending.size !== 0) {
      let progressed = false
      for (const [threadId, thread] of [...pending]) {
        const parentThreadId = typeof thread?.parentThreadId === 'string' ? thread.parentThreadId : null
        const parentBinding = parentThreadId ? this.findQualificationThreadBinding(parentThreadId) : null
        if (!parentBinding) {
          continue
        }
        if (parentBinding.rootThreadId !== rootThreadId) {
          throw new Error('qualification descendant inventory crossed bounded Goal trees')
        }
        const descendant = this.validateAndRegisterQualificationDescendant(rootThreadId, runtime, thread, 'stateDb')
        if (!runtime.stopping) {
          await this.attestQualificationThreadByResume(rootThreadId, runtime, descendant)
        }
        pending.delete(threadId)
        progressed = true
      }
      if (!progressed) {
        throw new Error('qualification descendant inventory contains an orphan or cyclic parent chain')
      }
    }
    return threads
  }

  private async reconcileDeadRunnerQualificationDescendants(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
  ): Promise<void> {
    const [activeThreads, archivedThreads] = await Promise.all([
      this.listQualificationDescendantThreads(rootThreadId, false),
      this.listQualificationDescendantThreads(rootThreadId, true),
    ])
    const activeIds = new Set(activeThreads.map((thread) => thread.id as string))
    if (archivedThreads.some((thread) => activeIds.has(thread.id))) {
      throw new Error('dead-runner recovery descendant appears in both active and archived inventories')
    }
    const pending = new Map<string, { thread: any; archived: boolean }>([
      ...activeThreads.map((thread) => [thread.id as string, { thread, archived: false }] as const),
      ...archivedThreads.map((thread) => [thread.id as string, { thread, archived: true }] as const),
    ])
    while (pending.size !== 0) {
      let progressed = false
      for (const [threadId, candidate] of [...pending]) {
        const parentThreadId =
          typeof candidate.thread?.parentThreadId === 'string' ? candidate.thread.parentThreadId : null
        const parentBinding = parentThreadId ? this.findQualificationThreadBinding(parentThreadId) : null
        if (!parentBinding) {
          continue
        }
        if (parentBinding.rootThreadId !== rootThreadId) {
          throw new Error('dead-runner recovery descendant inventory crossed bounded Goal trees')
        }
        const descendant = this.validateAndRegisterQualificationDescendant(
          rootThreadId,
          runtime,
          candidate.thread,
          'stateDb',
          candidate.archived,
        )
        if (candidate.archived) {
          await this.resolveQualificationLifecycleThreadBindingByRead(descendant.threadId, true)
        } else {
          await this.attestQualificationThreadByResume(rootThreadId, runtime, descendant)
        }
        pending.delete(threadId)
        progressed = true
      }
      if (!progressed) {
        throw new Error('dead-runner recovery descendant inventory contains an orphan or cyclic parent chain')
      }
    }
  }

  private async captureDeadRunnerQualificationNativeMaterial(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
  ): Promise<void> {
    if (!this.options.onNativeMaterialObserved) {
      return
    }
    const threadIds = [
      rootThreadId,
      ...[...runtime.descendants.values()]
        .sort((left, right) => left.depth - right.depth || left.threadId.localeCompare(right.threadId))
        .map((descendant) => descendant.threadId),
    ]
    for (const senderThreadId of threadIds) {
      const response = await this.request('thread/read', { threadId: senderThreadId, includeTurns: true })
      const thread = extractThreadResult(response).thread
      if (!thread || thread.id !== senderThreadId || !Array.isArray(thread.turns)) {
        throw new Error('dead-runner native-material readback returned the wrong thread history')
      }
      for (const turn of thread.turns) {
        if (typeof turn?.id !== 'string' || !Array.isArray(turn.items)) {
          throw new Error('dead-runner native-material readback returned an invalid turn history')
        }
        for (const item of turn.items) {
          if (item?.type !== 'collabAgentToolCall' || item.status !== 'completed') {
            continue
          }
          const callId = typeof item.id === 'string' && item.id.trim() ? item.id : null
          const receiverThreadIds = Array.isArray(item.receiverThreadIds)
            ? item.receiverThreadIds.filter((value: unknown): value is string => typeof value === 'string')
            : []
          if (!callId || receiverThreadIds.length === 0 || receiverThreadIds.length !== item.receiverThreadIds.length) {
            throw new Error('dead-runner native-material readback found an invalid collab item')
          }
          const eventOrdinal = this.nextQualificationEventOrdinal++
          const completedAt = Number.isSafeInteger(turn.completedAt)
            ? new Date((turn.completedAt as number) * 1_000).toISOString()
            : null
          if (item.tool === 'spawnAgent') {
            if (receiverThreadIds.length !== 1 || typeof item.prompt !== 'string') {
              throw new Error('dead-runner native-material readback found an invalid spawn completion')
            }
            const childThreadId = receiverThreadIds[0]
            const descendant = runtime.descendants.get(childThreadId)
            if (!descendant || descendant.parentThreadId !== senderThreadId) {
              throw new Error('dead-runner native-material spawn is outside the bounded Goal tree')
            }
            const parentDelegation = runtime.nativeDelegations.get(senderThreadId)
            const rootTurnId = senderThreadId === rootThreadId ? turn.id : parentDelegation?.rootTurnId
            if (!rootTurnId) {
              throw new Error('dead-runner native-material spawn lost its root-turn lineage')
            }
            let delegation = runtime.nativeDelegations.get(childThreadId)
            if (!delegation) {
              delegation = {
                childThreadId,
                parentThreadId: senderThreadId,
                rootTurnId,
                spawnCallId: callId,
                spawnEventOrdinal: eventOrdinal,
                renderedAssignmentSha256: sha256Utf8(item.prompt),
                outputSha256: null,
                completedAt: null,
                completionEventOrdinal: null,
                assignmentObservationIds: [],
                outputObservationIds: [],
                adaptiveInteractionCount: 1,
              }
              runtime.nativeDelegations.set(childThreadId, delegation)
            }
            const receipt = await this.observeQualificationNativeMaterial(rootThreadId, runtime, {
              materialKind: 'assignment',
              content: item.prompt,
              parentThreadId: senderThreadId,
              childThreadId,
              depth: descendant.depth,
              rootTurnId,
              sourceThreadId: senderThreadId,
              sourceTurnId: turn.id,
              sourceCallId: callId,
              sourceTool: 'spawnAgent',
              observedAtEventOrdinal: eventOrdinal,
              completedAt,
            })
            if (!delegation.assignmentObservationIds.includes(receipt.observationId)) {
              delegation.assignmentObservationIds.push(receipt.observationId)
            }
            continue
          }
          if (item.tool === 'sendInput') {
            if (typeof item.prompt !== 'string') {
              throw new Error('dead-runner native-material readback found an invalid sendInput completion')
            }
            for (const childThreadId of receiverThreadIds) {
              const descendant = runtime.descendants.get(childThreadId)
              const delegation = runtime.nativeDelegations.get(childThreadId)
              if (!descendant || !delegation || delegation.parentThreadId !== senderThreadId) {
                throw new Error('dead-runner native-material sendInput is outside the sender delegation set')
              }
              const receipt = await this.observeQualificationNativeMaterial(rootThreadId, runtime, {
                materialKind: 'assignment',
                content: item.prompt,
                parentThreadId: senderThreadId,
                childThreadId,
                depth: descendant.depth,
                rootTurnId: delegation.rootTurnId,
                sourceThreadId: senderThreadId,
                sourceTurnId: turn.id,
                sourceCallId: callId,
                sourceTool: 'sendInput',
                observedAtEventOrdinal: eventOrdinal,
                completedAt,
              })
              if (!delegation.assignmentObservationIds.includes(receipt.observationId)) {
                delegation.assignmentObservationIds.push(receipt.observationId)
                delegation.adaptiveInteractionCount += 1
              }
            }
            continue
          }
          if (item.tool === 'wait') {
            if (!item.agentsStates || typeof item.agentsStates !== 'object' || Array.isArray(item.agentsStates)) {
              throw new Error('dead-runner native-material readback found an invalid wait completion')
            }
            for (const childThreadId of receiverThreadIds) {
              const descendant = runtime.descendants.get(childThreadId)
              const delegation = runtime.nativeDelegations.get(childThreadId)
              const agentState = item.agentsStates[childThreadId]
              if (
                !descendant ||
                !delegation ||
                delegation.parentThreadId !== senderThreadId ||
                agentState?.status !== 'completed' ||
                typeof agentState.message !== 'string'
              ) {
                throw new Error('dead-runner native-material wait is outside the sender completed delegation set')
              }
              const receipt = await this.observeQualificationNativeMaterial(rootThreadId, runtime, {
                materialKind: 'output',
                content: agentState.message,
                parentThreadId: senderThreadId,
                childThreadId,
                depth: descendant.depth,
                rootTurnId: delegation.rootTurnId,
                sourceThreadId: senderThreadId,
                sourceTurnId: turn.id,
                sourceCallId: callId,
                sourceTool: 'wait',
                observedAtEventOrdinal: eventOrdinal,
                completedAt,
              })
              if (!delegation.outputObservationIds.includes(receipt.observationId)) {
                delegation.outputObservationIds.push(receipt.observationId)
                delegation.adaptiveInteractionCount += 1
              }
              delegation.outputSha256 = sha256Utf8(agentState.message)
              delegation.completedAt = completedAt
              delegation.completionEventOrdinal = eventOrdinal
            }
          }
        }
      }
    }
    await this.awaitQualificationNativeMaterial(runtime)
  }

  private async resolveQualificationThreadBinding(threadId: string): Promise<QualificationThreadBinding | null> {
    for (let attempt = 0; attempt < DESCENDANT_RECONCILIATION_ATTEMPTS; attempt += 1) {
      const existing = this.findQualificationThreadBinding(threadId)
      if (existing) {
        return existing
      }
      for (const [rootThreadId, runtime] of this.boundedGoalEpochs) {
        await this.reconcileQualificationDescendants(rootThreadId, runtime)
        const reconciled = this.findQualificationThreadBinding(threadId)
        if (reconciled) {
          return reconciled
        }
      }
      if (attempt !== DESCENDANT_RECONCILIATION_ATTEMPTS - 1) {
        await new Promise((resolve) => setTimeout(resolve, DESCENDANT_RECONCILIATION_DELAY_MS))
      }
    }
    return null
  }

  private async resolveQualificationLifecycleThreadBindingByRead(
    threadId: string,
    archived = false,
    reconcileActiveTurn = false,
  ): Promise<QualificationThreadBinding> {
    // A live lifecycle notification can precede convergence of the public
    // thread representation. Re-observe the whole exact envelope; an archived
    // terminal representation remains a strict one-shot read.
    const attempts = archived ? 1 : DESCENDANT_RECONCILIATION_ATTEMPTS
    let lastError: unknown = new Error('qualification lifecycle thread did not converge')
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      try {
        const response = await this.request('thread/read', { threadId, includeTurns: reconcileActiveTurn })
        const thread = extractThreadResult(response).thread
        if (!thread || thread.id !== threadId) {
          throw new Error('thread/read returned the wrong qualification lifecycle thread')
        }
        const parentThreadId = typeof thread.parentThreadId === 'string' ? thread.parentThreadId : null
        const parentBinding = parentThreadId ? this.findQualificationThreadBinding(parentThreadId) : null
        if (!parentBinding) {
          throw new Error('thread/read returned a qualification lifecycle thread with an unbound parent')
        }
        const descendant = this.validateAndRegisterQualificationDescendant(
          parentBinding.rootThreadId,
          parentBinding.runtime,
          thread,
          'read',
          archived,
          reconcileActiveTurn,
        )
        if (!archived) {
          await this.attestQualificationThreadByResume(
            parentBinding.rootThreadId,
            parentBinding.runtime,
            descendant,
          )
        }
        if (reconcileActiveTurn) {
          this.bindQualificationDescendantActiveTurn(descendant, thread)
        }
        return {
          rootThreadId: parentBinding.rootThreadId,
          runtime: parentBinding.runtime,
          descendant,
        }
      } catch (error) {
        lastError = error
        if (attempt !== attempts - 1) {
          await new Promise((resolve) => setTimeout(resolve, DESCENDANT_RECONCILIATION_DELAY_MS))
        }
      }
    }
    throw lastError
  }

  private bindQualificationDescendantActiveTurn(
    descendant: QualificationDescendantRuntime,
    thread: any,
  ): void {
    const activeTurns = Array.isArray(thread?.turns)
      ? thread.turns.filter((turn: any) => turn?.status === 'inProgress')
      : []
    const activeTurnId = activeTurns.length === 1 ? activeTurns[0]?.id : null
    if (
      thread?.status?.type !== 'active' ||
      activeTurns.length !== 1 ||
      typeof activeTurnId !== 'string' ||
      !activeTurnId.trim()
    ) {
      throw new QualificationActiveTurnReconciliationError(
        'thread/read did not return exactly one current active descendant turn',
      )
    }
    if (descendant.turnId !== null && descendant.turnId !== activeTurnId) {
      throw new QualificationActiveTurnReconciliationError(
        'thread/read returned an active descendant turn that conflicts with the bound turn',
      )
    }
    if (descendant.turnId === null) {
      descendant.turnId = activeTurnId
      descendant.turnCount += 1
      descendant.terminalStatus = null
    }
  }

  private qualificationTurnStartedEnvelopeValid(message: any): boolean {
    return (
      message?.params?.turn?.status === 'inProgress' &&
      Array.isArray(message?.params?.turn?.items) &&
      message.params.turn.items.length === 0 &&
      message?.params?.turn?.itemsView === 'notLoaded' &&
      message?.params?.turn?.error === null &&
      Number.isSafeInteger(message?.params?.turn?.startedAt) &&
      message?.params?.turn?.completedAt === null &&
      message?.params?.turn?.durationMs === null
    )
  }

  private qualificationCompletedAt(completedAtMs: unknown): string {
    if (!Number.isSafeInteger(completedAtMs) || (completedAtMs as number) < 0) {
      throw new Error('native delegation item completion is missing a valid completedAtMs')
    }
    return new Date(completedAtMs as number).toISOString()
  }

  private async observeQualificationNativeMaterial(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
    input: Omit<
      GoalEpochNativeMaterialObservation,
      'observationId' | 'rootThreadId' | 'provider' | 'model' | 'reasoningEffort'
    >,
  ): Promise<GoalEpochNativeMaterialObservationReceipt> {
    const identity = {
      rootThreadId,
      materialKind: input.materialKind,
      childThreadId: input.childThreadId,
      sourceThreadId: input.sourceThreadId,
      sourceTurnId: input.sourceTurnId,
      sourceCallId: input.sourceCallId,
      sourceTool: input.sourceTool,
    }
    const observationId = sha256Utf8(JSON.stringify(identity))
    const contentSha256 = sha256Utf8(input.content)
    const fingerprint = JSON.stringify({ ...identity, contentSha256 })
    const existing = runtime.nativeMaterialObservationCalls.get(observationId)
    if (existing) {
      if (existing.fingerprint !== fingerprint) {
        throw new Error('native material observation identity was replayed with different bytes')
      }
      return existing.result
    }
    const observation: GoalEpochNativeMaterialObservation = {
      ...input,
      observationId,
      rootThreadId,
      provider: RH_EXPECTED_MODEL_PROVIDER,
      model: RH_EXPECTED_MODEL,
      reasoningEffort: RH_EXPECTED_SESSION_REASONING_EFFORT,
    }
    const result = (async () => {
      if (this.options.onNativeMaterialObserved) {
        await this.options.onNativeMaterialObserved(observation)
      }
      const receipt: GoalEpochNativeMaterialObservationReceipt = {
        observationId,
        materialKind: input.materialKind,
        contentSha256,
        rootThreadId,
        parentThreadId: input.parentThreadId,
        childThreadId: input.childThreadId,
        depth: input.depth,
        rootTurnId: input.rootTurnId,
        sourceThreadId: input.sourceThreadId,
        sourceTurnId: input.sourceTurnId,
        sourceCallId: input.sourceCallId,
        sourceTool: input.sourceTool,
        observedAtEventOrdinal: input.observedAtEventOrdinal,
        completedAt: input.completedAt,
        custodyStatus: this.options.onNativeMaterialObserved ? 'delivered' : 'observer_unconfigured',
      }
      runtime.nativeMaterialObservations.set(observationId, receipt)
      return receipt
    })()
    runtime.nativeMaterialObservationCalls.set(observationId, { fingerprint, result })
    return result
  }

  private async awaitQualificationNativeMaterial(runtime: BoundedGoalEpochRuntime): Promise<void> {
    await Promise.all([...runtime.nativeMaterialObservationCalls.values()].map((cached) => cached.result))
  }

  private async processQualificationCollabItem(
    message: any,
    binding: QualificationThreadBinding,
    eventOrdinal: number,
  ): Promise<void> {
    const item = message.params.item
    const callId = typeof item?.id === 'string' && item.id.trim() ? item.id : null
    const tool = item?.tool
    const status = item?.status
    const senderThreadId = item?.senderThreadId
    const receiverThreadIds = item?.receiverThreadIds
    const agentsStates = item?.agentsStates
    if (
      !callId ||
      typeof tool !== 'string' ||
      typeof status !== 'string' ||
      senderThreadId !== message.params.threadId ||
      !Array.isArray(receiverThreadIds) ||
      receiverThreadIds.some((value: unknown) => typeof value !== 'string') ||
      new Set(receiverThreadIds).size !== receiverThreadIds.length ||
      !agentsStates ||
      typeof agentsStates !== 'object' ||
      Array.isArray(agentsStates)
    ) {
      throw new Error('native delegation item has the wrong canonical envelope')
    }
    const collabEventKey = `${message.method}\u0000${senderThreadId}\u0000${message.params.turnId}\u0000${callId}`
    const collabEventFingerprint = JSON.stringify({
      item,
      completedAtMs: message.params.completedAtMs ?? null,
    })
    const replayedFingerprint = binding.runtime.nativeCollabItemFingerprints.get(collabEventKey)
    if (replayedFingerprint !== undefined) {
      if (replayedFingerprint !== collabEventFingerprint) {
        throw new Error('native delegation event identity was replayed with a different envelope')
      }
      return
    }
    const completeCollabEvent = () => {
      binding.runtime.nativeCollabItemFingerprints.set(collabEventKey, collabEventFingerprint)
    }
    const rootTurnId = binding.runtime.turnId
    if (rootTurnId === null) {
      throw new Error('native delegation item arrived without an active root Goal turn')
    }
    const isStarted = message.method === 'item/started'
    if (tool === 'spawnAgent') {
      if (typeof item.prompt !== 'string') {
        throw new Error('native spawn assignment is not canonical rendered text')
      }
      if (item.model !== null || item.reasoningEffort !== null) {
        throw new Error('native spawn may not override the inherited Sol Ultra session configuration')
      }
      const renderedAssignmentSha256 = sha256Utf8(item.prompt)
      if (isStarted) {
        if (
          status !== 'inProgress' ||
          receiverThreadIds.length !== 0 ||
          Object.keys(agentsStates).length !== 0 ||
          binding.runtime.nativeSpawnCalls.has(callId)
        ) {
          throw new Error('native spawn start is not a unique one-shot assignment')
        }
        binding.runtime.nativeSpawnCalls.set(callId, {
          callId,
          parentThreadId: senderThreadId,
          turnId: message.params.turnId,
          rootTurnId,
          spawnEventOrdinal: eventOrdinal,
          renderedAssignmentSha256,
        })
        completeCollabEvent()
        return
      }
      const started = binding.runtime.nativeSpawnCalls.get(callId)
      const spawnedAgentState = receiverThreadIds.length === 1 ? agentsStates[receiverThreadIds[0]] : null
      if (
        status !== 'completed' ||
        !started ||
        started.parentThreadId !== senderThreadId ||
        started.turnId !== message.params.turnId ||
        started.rootTurnId !== rootTurnId ||
        started.spawnEventOrdinal >= eventOrdinal ||
        started.renderedAssignmentSha256 !== renderedAssignmentSha256 ||
        receiverThreadIds.length !== 1 ||
        Object.keys(agentsStates).length !== 1 ||
        !Object.hasOwn(agentsStates, receiverThreadIds[0]) ||
        !['pendingInit', 'running'].includes(String(spawnedAgentState?.status)) ||
        (spawnedAgentState?.message !== null && spawnedAgentState?.message !== undefined)
      ) {
        throw new Error('native spawn completion does not match its exact one-shot start')
      }
      const childBinding = await this.resolveQualificationThreadBinding(receiverThreadIds[0])
      if (
        !childBinding?.descendant ||
        childBinding.rootThreadId !== binding.rootThreadId ||
        childBinding.descendant.parentThreadId !== senderThreadId ||
        binding.runtime.nativeDelegations.has(receiverThreadIds[0])
      ) {
        throw new Error('native spawn completion does not bind exactly one direct child')
      }
      binding.runtime.nativeDelegations.set(receiverThreadIds[0], {
        childThreadId: receiverThreadIds[0],
        parentThreadId: senderThreadId,
        rootTurnId,
        spawnCallId: callId,
        spawnEventOrdinal: eventOrdinal,
        renderedAssignmentSha256,
        outputSha256: null,
        completedAt: null,
        completionEventOrdinal: null,
        assignmentObservationIds: [],
        outputObservationIds: [],
        adaptiveInteractionCount: 1,
      })
      const delegation = binding.runtime.nativeDelegations.get(receiverThreadIds[0])!
      const assignmentReceipt = await this.observeQualificationNativeMaterial(
        binding.rootThreadId,
        binding.runtime,
        {
          materialKind: 'assignment',
          content: item.prompt,
          parentThreadId: senderThreadId,
          childThreadId: receiverThreadIds[0],
          depth: childBinding.descendant.depth,
          rootTurnId,
          sourceThreadId: senderThreadId,
          sourceTurnId: message.params.turnId,
          sourceCallId: callId,
          sourceTool: 'spawnAgent',
          observedAtEventOrdinal: eventOrdinal,
          completedAt: this.qualificationCompletedAt(message.params.completedAtMs),
        },
      )
      delegation.assignmentObservationIds.push(assignmentReceipt.observationId)
      completeCollabEvent()
      return
    }
    if (tool === 'wait') {
      if (item.prompt !== null && item.prompt !== undefined) {
        throw new Error('native wait unexpectedly carries assignment content')
      }
      if (isStarted) {
        if (
          status !== 'inProgress' ||
          receiverThreadIds.length === 0 ||
          Object.keys(agentsStates).length !== 0 ||
          binding.runtime.nativeWaitCalls.has(callId)
        ) {
          throw new Error('native wait start has the wrong one-shot envelope')
        }
        for (const childThreadId of receiverThreadIds) {
          const delegation = binding.runtime.nativeDelegations.get(childThreadId)
          if (
            !delegation ||
            delegation.parentThreadId !== senderThreadId
          ) {
            throw new Error('native wait targets a thread outside the sender delegation set')
          }
        }
        binding.runtime.nativeWaitCalls.set(callId, {
          callId,
          parentThreadId: senderThreadId,
          turnId: message.params.turnId,
          receiverThreadIds: new Set(receiverThreadIds),
        })
        completeCollabEvent()
        return
      }
      const started = binding.runtime.nativeWaitCalls.get(callId)
      const stateThreadIds = Object.keys(agentsStates)
      if (
        status !== 'completed' ||
        !started ||
        started.parentThreadId !== senderThreadId ||
        started.turnId !== message.params.turnId ||
        receiverThreadIds.length === 0 ||
        stateThreadIds.length !== receiverThreadIds.length ||
        stateThreadIds.some((threadId) => !receiverThreadIds.includes(threadId)) ||
        receiverThreadIds.some((threadId: string) => !started.receiverThreadIds.has(threadId))
      ) {
        throw new Error('native wait completion is not an exact nonempty subset of its start')
      }
      const completedAt = this.qualificationCompletedAt(message.params.completedAtMs)
      const completions = receiverThreadIds.map((childThreadId: string) => {
        const delegation = binding.runtime.nativeDelegations.get(childThreadId)
        const agentState = agentsStates[childThreadId]
        if (
          !delegation ||
          delegation.parentThreadId !== senderThreadId ||
          agentState?.status !== 'completed' ||
          typeof agentState.message !== 'string'
        ) {
          throw new Error('native wait did not attest an exact completed child output')
        }
        return {
          delegation,
          childThreadId,
          output: agentState.message,
          outputSha256: sha256Utf8(agentState.message),
        }
      })
      for (const { delegation, childThreadId, output, outputSha256 } of completions) {
        const descendant = binding.runtime.descendants.get(childThreadId)
        if (!descendant) {
          throw new Error('native wait completion lost its descendant binding')
        }
        const outputReceipt = await this.observeQualificationNativeMaterial(
          binding.rootThreadId,
          binding.runtime,
          {
            materialKind: 'output',
            content: output,
            parentThreadId: delegation.parentThreadId,
            childThreadId,
            depth: descendant.depth,
            rootTurnId: delegation.rootTurnId,
            sourceThreadId: senderThreadId,
            sourceTurnId: message.params.turnId,
            sourceCallId: callId,
            sourceTool: 'wait',
            observedAtEventOrdinal: eventOrdinal,
            completedAt,
          },
        )
        delegation.outputSha256 = outputSha256
        delegation.completedAt = completedAt
        delegation.completionEventOrdinal = eventOrdinal
        if (!delegation.outputObservationIds.includes(outputReceipt.observationId)) {
          delegation.outputObservationIds.push(outputReceipt.observationId)
        }
        delegation.adaptiveInteractionCount += 1
      }
      binding.runtime.nativeWaitCalls.delete(callId)
      completeCollabEvent()
      return
    }
    if (tool === 'sendInput' || tool === 'resumeAgent' || tool === 'closeAgent') {
      const prompt = item.prompt ?? null
      if (
        item.model !== null && item.model !== undefined ||
        item.reasoningEffort !== null && item.reasoningEffort !== undefined ||
        (tool === 'sendInput' ? typeof prompt !== 'string' : prompt !== null)
      ) {
        throw new Error('native adaptive interaction changed the inherited session or prompt envelope')
      }
      if (isStarted) {
        if (
          status !== 'inProgress' ||
          receiverThreadIds.length === 0 ||
          binding.runtime.nativeInteractionCalls.has(callId)
        ) {
          throw new Error('native adaptive interaction start has the wrong envelope')
        }
        for (const childThreadId of receiverThreadIds) {
          const delegation = binding.runtime.nativeDelegations.get(childThreadId)
          if (!delegation || delegation.parentThreadId !== senderThreadId) {
            throw new Error('native adaptive interaction targets a thread outside the sender delegation set')
          }
        }
        binding.runtime.nativeInteractionCalls.set(callId, {
          callId,
          tool,
          parentThreadId: senderThreadId,
          turnId: message.params.turnId,
          receiverThreadIds: new Set(receiverThreadIds),
          prompt,
        })
        completeCollabEvent()
        return
      }
      const started = binding.runtime.nativeInteractionCalls.get(callId)
      if (
        status !== 'completed' ||
        !started ||
        started.tool !== tool ||
        started.parentThreadId !== senderThreadId ||
        started.turnId !== message.params.turnId ||
        started.prompt !== prompt ||
        receiverThreadIds.length === 0 ||
        receiverThreadIds.some((threadId: string) => !started.receiverThreadIds.has(threadId))
      ) {
        throw new Error('native adaptive interaction completion does not match its start')
      }
      for (const childThreadId of receiverThreadIds) {
        const delegation = binding.runtime.nativeDelegations.get(childThreadId)
        const descendant = binding.runtime.descendants.get(childThreadId)
        if (!delegation || !descendant || delegation.parentThreadId !== senderThreadId) {
          throw new Error('native adaptive interaction lost its direct-child binding')
        }
        delegation.adaptiveInteractionCount += 1
        if (tool === 'sendInput') {
          const assignmentReceipt = await this.observeQualificationNativeMaterial(
            binding.rootThreadId,
            binding.runtime,
            {
              materialKind: 'assignment',
              content: prompt as string,
              parentThreadId: senderThreadId,
              childThreadId,
              depth: descendant.depth,
              rootTurnId: delegation.rootTurnId,
              sourceThreadId: senderThreadId,
              sourceTurnId: message.params.turnId,
              sourceCallId: callId,
              sourceTool: 'sendInput',
              observedAtEventOrdinal: eventOrdinal,
              completedAt: this.qualificationCompletedAt(message.params.completedAtMs),
            },
          )
          if (!delegation.assignmentObservationIds.includes(assignmentReceipt.observationId)) {
            delegation.assignmentObservationIds.push(assignmentReceipt.observationId)
          }
        }
      }
      binding.runtime.nativeInteractionCalls.delete(callId)
      completeCollabEvent()
      return
    }
    throw new Error('unknown native delegation tool')
  }

  protected async handleQualificationNotification(message: any): Promise<boolean> {
    if (this.boundedGoalEpochs.size === 0 || typeof message?.method !== 'string') {
      return false
    }
    const eventOrdinal = this.nextQualificationEventOrdinal++
    if (message.method === 'thread/started') {
      const thread = message?.params?.thread
      const threadId = typeof thread?.id === 'string' ? thread.id : null
      if (!threadId) {
        this.initiateQualificationProtocolViolation('descendant_thread_started_without_identity', message)
        return true
      }
      const rootRuntime = this.boundedGoalEpochs.get(threadId)
      if (rootRuntime) {
        return false
      }
      try {
        let parentBinding =
          typeof thread?.parentThreadId === 'string'
            ? this.findQualificationThreadBinding(thread.parentThreadId)
            : null
        if (!parentBinding) {
          await this.resolveQualificationThreadBinding(threadId)
          parentBinding =
            typeof thread?.parentThreadId === 'string'
              ? this.findQualificationThreadBinding(thread.parentThreadId)
              : null
        }
        if (!parentBinding) {
          this.initiateQualificationProtocolViolation('descendant_thread_started_for_unbound_parent', message)
          return true
        }
        const descendant = this.validateAndRegisterQualificationDescendant(
          parentBinding.rootThreadId,
          parentBinding.runtime,
          thread,
          'live',
        )
        await this.attestQualificationThreadByResume(
          parentBinding.rootThreadId,
          parentBinding.runtime,
          descendant,
        )
      } catch {
        this.initiateQualificationProtocolViolation('descendant_thread_started_with_invalid_envelope', message)
        return true
      }
      return true
    }
    if (message.method === 'thread/closed') {
      const threadId = typeof message?.params?.threadId === 'string' ? message.params.threadId : null
      if (!threadId || !this.findQualificationThreadBinding(threadId)) {
        this.initiateQualificationProtocolViolation('thread_closed_for_unbound_thread', message)
      }
      return true
    }
    if (message.method === 'turn/started') {
      const threadId = typeof message?.params?.threadId === 'string' ? message.params.threadId : null
      const turnId = extractTurnId(message?.params)
      if (threadId === null) {
        this.initiateQualificationProtocolViolation('goal_turn_started_without_thread_identity', message)
        return true
      }
      let binding: QualificationThreadBinding | null
      try {
        binding = await this.resolveQualificationThreadBinding(threadId)
      } catch {
        this.initiateQualificationProtocolViolation('descendant_identity_reconciliation_failed', message)
        return true
      }
      if (!binding) {
        this.initiateQualificationProtocolViolation('goal_turn_started_for_unbound_thread', message)
        return true
      }
      try {
        await this.attestQualificationThreadByResume(
          binding.rootThreadId,
          binding.runtime,
          binding.descendant,
          true,
        )
      } catch {
        this.initiateQualificationProtocolViolation('goal_turn_started_without_sol_ultra_attestation', message)
        return true
      }
      if (!turnId) {
        this.initiateQualificationProtocolViolation('goal_turn_started_without_identity', message)
        return true
      }
      if (!this.qualificationTurnStartedEnvelopeValid(message)) {
        this.initiateQualificationProtocolViolation('goal_turn_started_with_invalid_envelope', message)
        return true
      }
      if (!binding.runtime.initialGoalUpdatedObserved || !binding.runtime.goalActive) {
        this.initiateQualificationProtocolViolation('goal_turn_started_outside_active_goal', message)
        return true
      }
      if (binding.descendant) {
        if (binding.descendant.turnId !== null && binding.descendant.turnId !== turnId) {
          this.initiateQualificationProtocolViolation('descendant_turn_started_while_another_turn_is_active', message)
          return true
        }
        if (binding.descendant.turnId === null) {
          binding.descendant.turnId = turnId
          binding.descendant.turnCount += 1
          binding.descendant.terminalStatus = null
        }
        return true
      }
      if (binding.runtime.stopping) {
        this.initiateQualificationProtocolViolation('goal_turn_started_outside_active_goal', message)
        return true
      }
      // Goal continuations legitimately receive new physical turn ids. The
      // pinned App Server envelope supplies the owning root thread id, so each
      // runtime-generated root turn becomes the exact current admission binding.
      binding.runtime.turnId = turnId
      binding.runtime.rootTurnCount += 1
      binding.runtime.acceptingTools = true
      binding.runtime.resolveInitialTurnStarted(turnId)
      return false
    }
    if (message.method === 'turn/completed') {
      const threadId = typeof message?.params?.threadId === 'string' ? message.params.threadId : null
      const turnId = extractTurnId(message?.params)
      if (threadId === null || turnId === null) {
        this.initiateQualificationProtocolViolation('goal_turn_completed_without_identity', message)
        return true
      }
      let binding: QualificationThreadBinding | null
      try {
        binding = await this.resolveQualificationThreadBinding(threadId)
      } catch {
        this.initiateQualificationProtocolViolation('descendant_identity_reconciliation_failed', message)
        return true
      }
      const boundTurnId = binding?.descendant?.turnId ?? binding?.runtime.turnId ?? null
      if (!binding || boundTurnId !== turnId) {
        this.initiateQualificationProtocolViolation('goal_turn_completed_for_unbound_turn', message)
        return true
      }
      if (!['completed', 'interrupted', 'failed'].includes(String(message?.params?.turn?.status))) {
        this.initiateQualificationProtocolViolation('goal_turn_completed_with_invalid_status', message)
        return true
      }
      if (binding.descendant) {
        const status = message.params.turn.status as 'completed' | 'interrupted' | 'failed'
        binding.descendant.lastCompletedTurn = { turnId, status }
        binding.descendant.turnId = null
        binding.descendant.terminalStatus = status
        return true
      }
      binding.runtime.acceptingTools = false
      binding.runtime.turnId = null
      return false
    }
    if (message.method === 'thread/goal/updated') {
      const threadId = typeof message?.params?.threadId === 'string' ? message.params.threadId : null
      if (threadId === null) {
        this.initiateQualificationProtocolViolation('goal_updated_without_thread_identity', message)
        return true
      }
      const runtime = this.boundedGoalEpochs.get(threadId)
      if (!runtime) {
        this.initiateQualificationProtocolViolation('goal_updated_for_unbound_thread', message)
        return true
      }
      let goal: ThreadGoal
      try {
        goal = coerceThreadGoal(message?.params?.goal)
      } catch {
        this.initiateQualificationProtocolViolation('goal_updated_with_invalid_envelope', message)
        return true
      }
      if (goal.threadId !== threadId) {
        this.initiateQualificationProtocolViolation('goal_updated_with_mismatched_thread', message)
        return true
      }
      if (goal.objective !== runtime.expectedObjective || goal.tokenBudget !== runtime.expectedTokenBudget) {
        this.initiateQualificationProtocolViolation('goal_updated_with_changed_envelope', message)
        return true
      }
      if (!runtime.initialGoalUpdatedObserved) {
        if (message?.params?.turnId !== null || goal.status !== 'active') {
          this.initiateQualificationProtocolViolation('initial_goal_updated_with_invalid_envelope', message)
          return true
        }
        runtime.initialGoalUpdatedObserved = true
        runtime.goalActive = true
        runtime.resolveInitialGoalUpdated(goal)
      } else {
        const updateTurnId = message?.params?.turnId
        if (updateTurnId !== null && updateTurnId !== runtime.turnId) {
          this.initiateQualificationProtocolViolation('goal_updated_for_unbound_turn', message)
          return true
        }
        runtime.goalActive = goal.status === 'active'
      }
      if (!runtime.goalActive) {
        runtime.acceptingTools = false
      }
      return false
    }
    if (QUALIFICATION_PROHIBITED_NOTIFICATION_METHODS.has(message.method)) {
      this.initiateQualificationProtocolViolation(
        message.method === 'model/rerouted'
          ? 'goal_model_rerouted'
          : 'prohibited_execution_notification',
        message,
      )
      return true
    }
    if (message.method === 'thread/settings/updated') {
      const threadId = typeof message?.params?.threadId === 'string' ? message.params.threadId : null
      const settings = message?.params?.threadSettings
      let binding: QualificationThreadBinding | null = null
      try {
        binding = threadId ? await this.resolveQualificationThreadBinding(threadId) : null
      } catch {
        binding = null
      }
      if (
        !binding ||
        settings?.model !== RH_EXPECTED_MODEL ||
        settings?.modelProvider !== RH_EXPECTED_MODEL_PROVIDER ||
        settings?.effort !== RH_EXPECTED_SESSION_REASONING_EFFORT ||
        settings?.multiAgentMode !== 'explicitRequestOnly'
      ) {
        this.initiateQualificationProtocolViolation('goal_thread_settings_changed_outside_cognitive_policy', message)
      }
      return true
    }
    if (message.method === 'item/started' || message.method === 'item/completed') {
      const itemType = message?.params?.item?.type
      if (typeof itemType !== 'string' || !QUALIFICATION_ALLOWED_ITEM_TYPES.has(itemType)) {
        this.initiateQualificationProtocolViolation('prohibited_or_unknown_item', message)
        return true
      }
      const threadId = typeof message?.params?.threadId === 'string' ? message.params.threadId : null
      const turnId = typeof message?.params?.turnId === 'string' ? message.params.turnId : null
      if (!threadId || !turnId) {
        this.initiateQualificationProtocolViolation('qualification_item_without_turn_identity', message)
        return true
      }
      let binding: QualificationThreadBinding | null
      try {
        binding = await this.resolveQualificationThreadBinding(threadId)
      } catch {
        this.initiateQualificationProtocolViolation('descendant_identity_reconciliation_failed', message)
        return true
      }
      const boundTurnId = binding?.descendant?.turnId ?? binding?.runtime.turnId ?? null
      if (!binding || boundTurnId !== turnId) {
        this.initiateQualificationProtocolViolation('qualification_item_for_unbound_turn', message)
        return true
      }
      if (itemType === 'collabAgentToolCall') {
        try {
          await this.processQualificationCollabItem(message, binding, eventOrdinal)
        } catch {
          this.initiateQualificationProtocolViolation('invalid_native_delegation_witness', message)
        }
        return true
      }
      return binding.descendant !== null
    }
    if (
      message.method === 'thread/status/changed' ||
      message.method === 'thread/archived' ||
      message.method === 'thread/tokenUsage/updated'
    ) {
      const threadId = typeof message?.params?.threadId === 'string' ? message.params.threadId : null
      if (!threadId) {
        this.initiateQualificationProtocolViolation('thread_lifecycle_without_identity', message)
        return true
      }
      let binding: QualificationThreadBinding | null
      const activeDescendantStatus =
        message.method === 'thread/status/changed' &&
        (message?.params?.status === 'active' || message?.params?.status?.type === 'active')
      const existing = this.findQualificationThreadBinding(threadId)
      // A pre-turn non-active status is not an identity-creation signal. In
      // particular, it can arrive before the spawn completion whose durable
      // state-DB relation identifies the exact child. Do not hold the serialized
      // notification queue on a volatile public read while that later event is
      // waiting behind this one.
      if (message.method === 'thread/status/changed' && !activeDescendantStatus && !existing) {
        return false
      }
      try {
        if (activeDescendantStatus) {
          const exactBinding = existing ?? (await this.resolveQualificationThreadBinding(threadId))
          if (!exactBinding) {
            throw new Error('active qualification lifecycle thread has no durable identity binding')
          }
          binding = exactBinding.descendant
            ? await this.resolveQualificationLifecycleThreadBindingByRead(threadId, false, true)
            : exactBinding
        } else {
          binding =
            existing ??
            (await this.resolveQualificationLifecycleThreadBindingByRead(
              threadId,
              message.method === 'thread/archived',
            ))
        }
      } catch (error) {
        if (activeDescendantStatus && error instanceof QualificationActiveTurnReconciliationError) {
          this.initiateQualificationProtocolViolation('descendant_active_turn_reconciliation_failed', message)
          return true
        }
        this.initiateQualificationProtocolViolation('descendant_identity_reconciliation_failed', message)
        return true
      }
      if (!binding) {
        this.initiateQualificationProtocolViolation('thread_lifecycle_for_unbound_thread', message)
        return true
      }
      if (binding.descendant && message.method === 'thread/archived') {
        binding.descendant.turnId = null
        binding.descendant.archived = message.method === 'thread/archived'
      }
      return binding.descendant !== null
    }
    return false
  }

  private initiateQualificationProtocolViolation(category: string, message: any): void {
    if (this.qualificationProtocolViolationActive) {
      return
    }
    this.qualificationProtocolViolationActive = true
    const method = typeof message?.method === 'string' ? message.method : '<missing>'
    const itemType = typeof message?.params?.item?.type === 'string' ? message.params.item.type : null
    const failingThreadIds = [...this.boundedGoalEpochs.keys()]
    for (const runtime of this.boundedGoalEpochs.values()) {
      runtime.acceptingTools = false
      this.clearBoundedGoalDeadline(runtime)
    }
    this.logger.error('bridge.boundary.qualification_protocol_violation', {
      category,
      method,
      itemType,
      boundedGoalCount: failingThreadIds.length,
    })
    this.emit('qualification-protocol-violation', {
      category,
      method,
      itemType,
      threadIds: failingThreadIds,
    })
    const stopReason: GoalEpochStopReason =
      category === 'prohibited_execution_notification' || category === 'prohibited_or_unknown_item'
        ? 'unknown_effect'
        : 'boundary_failure'
    this.fatalFencePromise = (async () => {
      for (const threadId of failingThreadIds) {
        await this.stopBoundedGoalEpoch(threadId, stopReason)
      }
    })()
      .catch((error) => {
        this.fatalFenceError = error instanceof Error ? error : new Error(String(error))
      })
      .finally(async () => {
        this.fatalBoundaryError = `qualification protocol violation: ${category}:${method}${
          itemType === null ? '' : `:${itemType}`
        }`
        this.ready = false
        this.readyReason = this.fatalBoundaryError
        await this.terminateDedicatedAppServer(this.fatalBoundaryError)
      })
  }

  protected async handleServerRequest(message: any): Promise<boolean> {
    if (message?.id === undefined) {
      return false
    }
    if (message?.method !== 'item/tool/call') {
      if (this.boundedGoalEpochs.size === 0) {
        return false
      }
      this.respondToUnexpectedServerRequest(message.id, String(message.method ?? '<missing>'))
      this.initiateQualificationProtocolViolation('unexpected_server_request', message)
      return true
    }
    const qualificationEventOrdinal = this.nextQualificationEventOrdinal++

    const rejected: DynamicToolCallResult = {
      success: false,
      contentItems: [
        {
          type: 'inputText',
          text: 'The qualification tool call was rejected by the fixed host boundary.',
        },
      ],
    }
    let result = rejected
    let rejectionCategory = 'invalid_envelope'
    let observedCall: DynamicToolCall | null = null
    let protocolViolationCategory: string | null = null
    try {
      const call = coerceDynamicToolCall(message.params, qualificationEventOrdinal)
      observedCall = call
      const runtime = this.boundedGoalEpochs.get(call.threadId)
      if (!runtime) {
        const binding = await this.resolveQualificationThreadBinding(call.threadId)
        if (binding?.descendant) {
          rejectionCategory = 'descendant_thread'
          protocolViolationCategory = 'descendant_dynamic_tool_authority_leak'
          throw new Error('native-subagent dynamic tool calls are forbidden by the root-only Mission authority')
        }
        rejectionCategory = 'unbound_thread'
        throw new Error('dynamic tool call is not bound to an active bounded Goal epoch')
      }
      if (runtime.stopping) {
        rejectionCategory = 'closed_admission'
        throw new Error('dynamic tool call arrived after the bounded Goal stop boundary')
      }
      if (call.namespace !== null || !runtime.toolNames.has(call.tool)) {
        rejectionCategory = 'uncurated_tool'
        throw new Error('dynamic tool call is outside the curated bounded Goal tool inventory')
      }
      if (runtime.turnId === null) {
        rejectionCategory = 'no_active_turn'
        throw new Error('dynamic tool call arrived without a current runtime-generated Goal turn')
      }
      if (!runtime.acceptingTools) {
        rejectionCategory = 'closed_admission'
        throw new Error('dynamic tool call arrived while Goal tool admission was closed')
      }
      if (runtime.turnId !== call.turnId) {
        rejectionCategory = 'wrong_turn'
        throw new Error('dynamic tool call is bound to the wrong Goal turn')
      }
      if (!this.options.dynamicToolHandler) {
        rejectionCategory = 'missing_handler'
        throw new Error('bounded Goal dynamic tool handler is unavailable')
      }
      const cacheKey = `${call.threadId}\u0000${call.turnId}\u0000${call.callId}`
      const fingerprint = JSON.stringify({ tool: call.tool, namespace: call.namespace, arguments: call.arguments })
      const cached = this.dynamicToolCalls.get(cacheKey)
      if (cached && cached.fingerprint !== fingerprint) {
        throw new Error('dynamic tool call id was reused with a different envelope')
      }
      if (cached) {
        result = await cached.result
      } else {
        const resultPromise = this.options
          .dynamicToolHandler(call)
          .then((value) => coerceDynamicToolResult(value))
          .catch((error) => {
            this.logger.warn('bridge.boundary.dynamic_tool_handler_failed', {
              threadId: call.threadId,
              turnId: call.turnId,
              callId: call.callId,
              tool: call.tool,
              message: error instanceof Error ? error.message : String(error),
            })
            return rejected
          })
        this.dynamicToolCalls.set(cacheKey, { fingerprint, result: resultPromise })
        result = await resultPromise
        this.emit('dynamic-tool-call-completed', {
          threadId: call.threadId,
          turnId: call.turnId,
          callId: call.callId,
          tool: call.tool,
          success: result.success,
        })
      }
    } catch (error) {
      this.logger.warn('bridge.boundary.dynamic_tool_call_rejected', {
        category: rejectionCategory,
        threadId: observedCall?.threadId ?? null,
        turnId: observedCall?.turnId ?? null,
        callId: observedCall?.callId ?? null,
        tool: observedCall?.tool ?? null,
        message: error instanceof Error ? error.message : String(error),
      })
      this.emit('dynamic-tool-call-rejected', {
        category: rejectionCategory,
        threadId: observedCall?.threadId ?? null,
        turnId: observedCall?.turnId ?? null,
        callId: observedCall?.callId ?? null,
        tool: observedCall?.tool ?? null,
      })
    }
    this.respondToServerRequest(message.id, result)
    if (protocolViolationCategory !== null) {
      this.initiateQualificationProtocolViolation(protocolViolationCategory, message)
    }
    return true
  }

  isReady(): boolean {
    return this.ready
  }

  getReadyReason(): string | null {
    return this.readyReason
  }

  private async stopNativeAppServerProcess(): Promise<void> {
    const child = this.child
    if (!child || child.exitCode !== null || child.signalCode !== null) {
      return
    }
    const exited = new Promise<void>((resolve) => child.once('exit', () => resolve()))
    if (!child.killed && !child.kill()) {
      throw new Error('failed to terminate the dedicated native Codex App Server process')
    }
    await withTimeout(exited, 5_000, 'dedicated native Codex App Server termination timed out')
  }

  private async terminateDedicatedAppServer(reason: string): Promise<void> {
    this.ready = false
    this.readyReason = reason
    this.fatalBoundaryError = reason
    this.intentionalTerminationReason = reason
    await this.stopNativeAppServerProcess()
    this.readyReason = reason
    this.fatalBoundaryError = reason
  }

  private async terminateDedicatedAppServerAfterFailure(reason: string, original: unknown): Promise<void> {
    try {
      await this.terminateDedicatedAppServer(reason)
    } catch (terminationError) {
      const combined = new Error(
        `${terminationError instanceof Error ? terminationError.message : String(terminationError)}; original failure: ${
          original instanceof Error ? original.message : String(original)
        }`,
      ) as Error & { cause?: unknown; jsonRpcCode?: number | string | null; jsonRpcMessage?: string }
      combined.cause = original
      const structured = original as { jsonRpcCode?: unknown; jsonRpcMessage?: unknown } | null
      if (typeof structured?.jsonRpcCode === 'number' || typeof structured?.jsonRpcCode === 'string') {
        combined.jsonRpcCode = structured.jsonRpcCode
        if (typeof structured.jsonRpcMessage === 'string') {
          combined.jsonRpcMessage = structured.jsonRpcMessage
        }
      }
      throw combined
    }
  }

  async sanityCheck(): Promise<void> {
    const result = await this.request('config/read', {})
    if (!result?.result?.config) {
      throw new Error('boundary sanity check did not return config')
    }
  }

  private async assertQualificationProcessConfig(): Promise<void> {
    const processConfig = this.options.goalQualification
    if (!processConfig) {
      return
    }
    const result = readJsonRpcResult(await this.request('config/read', {})) as { config?: any } | null
    const config = result?.config
    const maxConcurrentSubagents = requireSafeIntegerInRange(
      processConfig.maxConcurrentSubagents,
      'goalQualification.maxConcurrentSubagents',
      1,
      MAX_CONCURRENT_SUBAGENTS,
    )
    if (
      !config ||
      config.model !== RH_EXPECTED_MODEL ||
      config.model_provider !== RH_EXPECTED_MODEL_PROVIDER ||
      config.model_reasoning_effort !== RH_EXPECTED_SESSION_REASONING_EFFORT ||
      config.features?.multi_agent_v2?.max_concurrent_threads_per_session !== maxConcurrentSubagents + 1 ||
      config.agents?.max_threads !== null ||
      config.agents?.max_depth !== maxConcurrentSubagents
    ) {
      throw new Error('qualification App Server did not select the exact Sol Ultra Multi-Agent V2 process config')
    }
  }

  async listThreads(): Promise<CodexRawThreadSummary[]> {
    await this.ensureReady()
    const response = await this.request('thread/list', { limit: 100 })
    return coerceThreadListResult(response)
  }

  async readThread(threadId: string): Promise<CodexRawThreadReadResult> {
    await this.ensureReady()
    const response = await this.request('thread/read', {
      threadId,
      includeTurns: true,
    })
    return coerceThreadReadResult(response)
  }

  async resumeThread(threadId: string): Promise<void> {
    if (this.options.goalQualification) {
      throw new Error('generic thread resume is disabled inside the Goal qualification boundary')
    }
    await this.ensureReady()
    if (this.resumedThreadIds.has(threadId)) {
      return
    }

    await this.request('thread/resume', {
      threadId,
      cwd: this.workspaceRoot,
    })
    this.resumedThreadIds.add(threadId)
  }

  async createThread(prompt: string): Promise<CreateThreadResponse> {
    if (this.options.goalQualification) {
      throw new Error('generic thread creation is disabled inside the Goal qualification boundary')
    }
    await this.ensureReady()
    const started = await this.request('thread/start', {
      cwd: this.workspaceRoot,
      approvalPolicy: 'never',
      sandbox: 'workspace-write',
      experimentalRawEvents: false,
      persistExtendedHistory: true,
    })

    const threadId = extractThreadId(started.result)
    if (!threadId) {
      throw new Error('thread/start did not return a thread id')
    }
    this.resumedThreadIds.add(threadId)

    const turn = await this.request('turn/start', {
      threadId,
      cwd: this.workspaceRoot,
      approvalPolicy: 'never',
      input: [
        {
          type: 'text',
          text: prompt,
          text_elements: [],
        },
      ],
    })

    return {
      threadId,
      turnId: extractTurnId(turn.result),
    }
  }

  async submitPrompt(threadId: string, prompt: string): Promise<SubmitPromptResponse> {
    if (this.options.goalQualification) {
      throw new Error('generic prompt submission is disabled inside the Goal qualification boundary')
    }
    await this.ensureReady()
    const turn = await this.request('turn/start', {
      threadId,
      cwd: this.workspaceRoot,
      approvalPolicy: 'never',
      input: [
        {
          type: 'text',
          text: prompt,
          text_elements: [],
        },
      ],
    })

    return {
      threadId,
      turnId: extractTurnId(turn.result),
    }
  }

  private validateBoundedGoalEpochRequest(request: BoundedGoalEpochRequest): ValidatedBoundedGoalEpochRequest {
    const processConfig = this.options.goalQualification
    const runtimeProfile = processConfig
      ? qualificationRuntimeProfile(processConfig)
      : WINDOWS_GATE_A_QUALIFICATION_PROFILE
    const objective = requireNonEmpty(request.objective, 'objective')
    if (objective.length > GOAL_OBJECTIVE_MAX_CHARS) {
      throw new Error(`objective must not exceed ${GOAL_OBJECTIVE_MAX_CHARS} characters`)
    }
    const developerInstructions = requireNonEmpty(request.developerInstructions, 'developerInstructions')
    const tokenBudget = requireSafeIntegerInRange(request.tokenBudget, 'tokenBudget', 1, Number.MAX_SAFE_INTEGER)
    const wallClockMs = requireSafeIntegerInRange(
      request.wallClockMs,
      'wallClockMs',
      GOAL_WALL_CLOCK_MIN_MS,
      GOAL_WALL_CLOCK_MAX_MS,
    )
    const maxConcurrentSubagents = requireSafeIntegerInRange(
      request.maxConcurrentSubagents,
      'maxConcurrentSubagents',
      1,
      MAX_CONCURRENT_SUBAGENTS,
    )
    const permissionProfileId = requireQualificationPermissionProfileId(
      request.permissionProfileId,
      runtimeProfile,
      'permissionProfileId',
    )
    if (request.expectedModelProvider !== 'openai') {
      throw new Error('expectedModelProvider must remain openai for the qualified Gate A lane')
    }
    const expectedModel = requireNonEmpty(request.expectedModel, 'expectedModel')
    const reasoningEffort = requireNonEmpty(request.reasoningEffort, 'reasoningEffort')
    const cognitivePolicyId = requireNonEmpty(request.cognitivePolicyId, 'cognitivePolicyId')
    const policyCanonicalSha256 = requireNonEmpty(request.policyCanonicalSha256, 'policyCanonicalSha256')
    if (
      request.expectedModelProvider !== RH_EXPECTED_MODEL_PROVIDER ||
      expectedModel !== RH_EXPECTED_MODEL ||
      reasoningEffort !== RH_EXPECTED_SESSION_REASONING_EFFORT ||
      cognitivePolicyId !== RH_COGNITIVE_POLICY_ID ||
      policyCanonicalSha256 !== RH_POLICY_CANONICAL_SHA256
    ) {
      throw new Error('bounded Goal request does not match the closed RH cognitive execution policy')
    }
    const dynamicTools = normalizeDynamicTools(request.dynamicTools)
    if (!path.isAbsolute(this.workspaceRoot)) {
      throw new Error('bounded Goal workspaceRoot must be absolute')
    }
    const workspaceRoot = path.resolve(this.workspaceRoot)
    const readOnlyRoots = normalizeReadOnlyRoots(request.readOnlyRoots, 'readOnlyRoots')
    if (readOnlyRoots.some((root) => pathIsWithin(workspaceRoot, root))) {
      throw new Error('readOnlyRoots cannot be nested inside the writable Goal root')
    }
    const instructionSources = resolveInstructionHierarchy(request.instructionHierarchy, readOnlyRoots)
    const disabledMcpServerNames = normalizeMcpServerNames(request.disabledMcpServerNames)
    if (!processConfig) {
      throw new Error('bounded Goal requires an exact process-wide qualification configuration')
    }
    if (this.options.restartOnUnexpectedExit !== false) {
      throw new Error('bounded Goal qualification must disable automatic App Server restart')
    }
    if (dynamicTools.length > 0 && !this.options.dynamicToolHandler) {
      throw new Error('bounded Goal qualification requires the curated dynamic tool handler')
    }
    if (!this.options.onGoalTermination && !this.options.beforeGoalStop) {
      throw new Error('bounded Goal qualification requires the Goal-local termination callback')
    }
    if (!this.options.onMissionFence && !this.options.beforeGoalStop) {
      throw new Error('bounded Goal qualification requires the Mission-fence callback')
    }
    const processPermissionProfileId = requireNonEmpty(
      processConfig.permissionProfileId,
      'goalQualification.permissionProfileId',
    )
    const processMaxConcurrentSubagents = requireSafeIntegerInRange(
      processConfig.maxConcurrentSubagents,
      'goalQualification.maxConcurrentSubagents',
      1,
      MAX_CONCURRENT_SUBAGENTS,
    )
    const processDisabledMcpServerNames = normalizeMcpServerNames(processConfig.disabledMcpServerNames)
    const processReadOnlyRoots = normalizeReadOnlyRoots(
      processConfig.readOnlyRoots,
      'goalQualification.readOnlyRoots',
    )
    if (
      processPermissionProfileId !== permissionProfileId ||
      processMaxConcurrentSubagents !== maxConcurrentSubagents ||
      requireNonEmpty(processConfig.expectedModel, 'goalQualification.expectedModel') !== expectedModel ||
      requireNonEmpty(processConfig.reasoningEffort, 'goalQualification.reasoningEffort') !== reasoningEffort ||
      requireNonEmpty(processConfig.cognitivePolicyId, 'goalQualification.cognitivePolicyId') !== cognitivePolicyId ||
      requireNonEmpty(processConfig.policyCanonicalSha256, 'goalQualification.policyCanonicalSha256') !==
        policyCanonicalSha256 ||
      processDisabledMcpServerNames.length !== disabledMcpServerNames.length ||
      processDisabledMcpServerNames.some((name, index) => name !== disabledMcpServerNames[index]) ||
      processReadOnlyRoots.length !== readOnlyRoots.length ||
      processReadOnlyRoots.some((root, index) => root !== readOnlyRoots[index])
    ) {
      throw new Error('bounded Goal request does not match the process-wide qualification configuration')
    }
    return {
      objective,
      developerInstructions: renderInheritedDeveloperInstructions(developerInstructions, instructionSources),
      instructionSources,
      readOnlyRoots,
      tokenBudget,
      wallClockMs,
      maxConcurrentSubagents,
      disabledMcpServerNames,
      permissionProfileId,
      expectedModelProvider: request.expectedModelProvider,
      expectedModel,
      reasoningEffort,
      cognitivePolicyId,
      policyCanonicalSha256,
      dynamicTools,
      workspaceRoot,
    }
  }

  private async startQualificationThreadEnvelope(
    request: ValidatedBoundedGoalEpochRequest,
  ): Promise<StartedQualificationThreadEnvelope> {
    await this.ensureReady()
    await this.assertQualificationRemoteControlDisabled()
    const {
      developerInstructions,
      maxConcurrentSubagents,
      disabledMcpServerNames,
      permissionProfileId,
      expectedModelProvider,
      expectedModel,
      reasoningEffort,
      dynamicTools,
      workspaceRoot,
    } = request
    const runtimeWorkspaceRoots = [workspaceRoot]
    const disabledMcpServers = Object.fromEntries(
      disabledMcpServerNames.map((name: string) => [name, { enabled: false }]),
    )
    const existingThreadInventory = await this.listExactWorkspaceThreadInventory(workspaceRoot)
    if (existingThreadInventory.threadIds.size !== 0) {
      throw new Error('bounded Goal workspace already owns a persisted thread')
    }
    const existingLoadedThreadIds = await this.listLoadedThreadIds()
    if (existingLoadedThreadIds.size !== 0) {
      throw new Error('dedicated qualification App Server already owns an in-memory thread')
    }
    let started: any
    try {
      started = await this.request('thread/start', {
        cwd: workspaceRoot,
        approvalPolicy: 'never',
        approvalsReviewer: 'user',
        developerInstructions,
        model: expectedModel,
        modelProvider: expectedModelProvider,
        allowProviderModelFallback: false,
        config: {
          'agents.max_depth': maxConcurrentSubagents,
          'features.multi_agent_v2.max_concurrent_threads_per_session': maxConcurrentSubagents + 1,
          ...Object.fromEntries(
            Object.entries(qualificationFeatureConfig()).map(([name, enabled]) => [`features.${name}`, enabled]),
          ),
          'orchestrator.skills.enabled': false,
          'orchestrator.mcp.enabled': false,
          'tools.experimental_request_user_input.enabled': false,
          web_search: 'disabled',
          'apps._default.enabled': false,
          'apps._default.destructive_enabled': false,
          'apps._default.open_world_enabled': false,
          ...Object.fromEntries(
            Object.entries(disabledMcpServers).map(([name, server]) => [`mcp_servers.${name}.enabled`, server.enabled]),
          ),
        },
        dynamicTools,
        environments: [],
        selectedCapabilityRoots: [],
        runtimeWorkspaceRoots,
        permissions: permissionProfileId,
        experimentalRawEvents: false,
        ephemeral: false,
      })
    } catch (error) {
      let cleanup: 'none_discovered' | 'archived'
      try {
        cleanup = await this.cleanupUnreturnedQualificationThread(workspaceRoot, existingThreadInventory.threadIds)
      } catch (cleanupError) {
        const failure = new QualificationBoundaryStageError('thread_start', error, cleanupError)
        await this.terminateDedicatedAppServerAfterFailure(failure.message, failure)
        throw failure
      }
      const message = error instanceof Error ? error.message : String(error)
      const terminationReason =
        cleanup === 'archived'
          ? `thread/start failed; one newly persisted qualification thread was archived: ${message}`
          : `thread/start failed; no persisted identity was discovered, so the dedicated App Server was terminated to eliminate any unmaterialized thread: ${message}`
      const failure = new QualificationBoundaryStageError('thread_start', error)
      await this.terminateDedicatedAppServerAfterFailure(terminationReason, failure)
      throw failure
    }
    const startResult = extractThreadResult(started)
    const threadId = extractThreadId(startResult)
    if (!threadId) {
      const failure = new Error('thread/start returned success without a thread id')
      let cleanup: 'none_discovered' | 'archived'
      try {
        cleanup = await this.cleanupUnreturnedQualificationThread(workspaceRoot, existingThreadInventory.threadIds)
      } catch (cleanupError) {
        const staged = new QualificationBoundaryStageError(
          'thread_start_response_validation',
          failure,
          cleanupError,
        )
        await this.terminateDedicatedAppServerAfterFailure(staged.message, staged)
        throw staged
      }
      const terminationReason =
        cleanup === 'archived'
          ? `thread/start returned no id; one newly persisted qualification thread was archived`
          : `thread/start returned no id; no persisted identity was discovered, so the dedicated App Server was terminated to eliminate any unmaterialized thread`
      const staged = new QualificationBoundaryStageError('thread_start_response_validation', failure)
      await this.terminateDedicatedAppServerAfterFailure(terminationReason, staged)
      throw staged
    }
    let stage = 'thread_start_response_validation'
    try {
      const startedThread = startResult.thread
      if (
        !startedThread ||
        startedThread.id !== threadId ||
        startedThread.sessionId !== threadId ||
        startedThread.parentThreadId !== null ||
        path.resolve(String(startedThread.cwd)) !== workspaceRoot
      ) {
        throw new Error('thread/start did not return the exact root session-tree identity')
      }
      if (startResult.modelProvider !== expectedModelProvider) {
        throw new Error(`thread/start selected unexpected model provider: ${String(startResult.modelProvider)}`)
      }
      if (startResult.model !== expectedModel) {
        throw new Error(`thread/start selected unexpected model: ${String(startResult.model)}`)
      }
      if (startResult.reasoningEffort !== reasoningEffort) {
        throw new Error(`thread/start selected unexpected reasoning effort: ${String(startResult.reasoningEffort)}`)
      }
      if (startResult.multiAgentMode !== 'explicitRequestOnly') {
        throw new Error('thread/start did not preserve the pinned Multi-Agent V2 compatibility projection')
      }
      if (path.resolve(String(startResult.cwd)) !== workspaceRoot) {
        throw new Error('thread/start returned an unexpected workspace root')
      }
      const instructionSources = Array.isArray(startResult.instructionSources) ? startResult.instructionSources : []
      if (instructionSources.length !== 0) {
        throw new Error('bounded Goal loaded an instruction file outside its caller-authored envelope')
      }
      const observedRuntimeWorkspaceRoots = Array.isArray(startResult.runtimeWorkspaceRoots)
        ? startResult.runtimeWorkspaceRoots.map((value: unknown) => path.resolve(String(value))).sort()
        : []
      const expectedRuntimeWorkspaceRoots = [...runtimeWorkspaceRoots].map((value) => path.resolve(value)).sort()
      if (
        observedRuntimeWorkspaceRoots.length !== expectedRuntimeWorkspaceRoots.length ||
        observedRuntimeWorkspaceRoots.some((value: string, index: number) => value !== expectedRuntimeWorkspaceRoots[index])
      ) {
        throw new Error('thread/start did not preserve the exact read/write runtime workspace roots')
      }
      if (startResult.approvalPolicy !== 'never') {
        throw new Error('thread/start did not preserve the no-approval-escalation policy')
      }
      if (startResult.activePermissionProfile?.id !== permissionProfileId) {
        throw new Error('thread/start did not select the exact qualification permission profile')
      }
      if (startResult.sandbox?.type !== 'workspaceWrite' || startResult.sandbox?.networkAccess !== false) {
        throw new Error('qualification permission profile did not preserve workspace-write with network disabled')
      }
      if (!Array.isArray(startResult.sandbox?.writableRoots)) {
        throw new Error('qualification permission profile returned an invalid legacy writable-root projection')
      }
      const observedAdditionalWritableRoots = startResult.sandbox.writableRoots
        .map((value: unknown) => path.resolve(String(value)))
        .sort()
      const writableRootKey = (value: string) =>
        process.platform === 'win32' ? value.toLowerCase() : value
      const effectiveWritableRoots = new Set(
        [workspaceRoot, ...observedAdditionalWritableRoots].map(writableRootKey),
      )
      if (effectiveWritableRoots.size !== 1 || !effectiveWritableRoots.has(writableRootKey(workspaceRoot))) {
        throw new Error('qualification permission profile exposed a writable root beyond the implicit Goal cwd')
      }
      if (
        startResult.sandbox.excludeTmpdirEnvVar !== true ||
        startResult.sandbox.excludeSlashTmp !== true
      ) {
        throw new Error('qualification permission profile did not exclude both implicit temporary write roots')
      }

      stage = 'mcp_inventory'
      const mcpServers: any[] = []
      const seenMcpCursors = new Set<string>()
      let mcpCursor: string | null = null
      let mcpInventoryPageCount = 0
      do {
        mcpInventoryPageCount += 1
        const mcpInventoryResponse = await this.request('mcpServerStatus/list', {
          threadId,
          detail: 'full',
          limit: 100,
          ...(mcpCursor === null ? {} : { cursor: mcpCursor }),
        })
        const mcpInventoryResult = extractThreadResult(mcpInventoryResponse)
        if (!Array.isArray(mcpInventoryResult.data)) {
          throw new Error('bounded Goal MCP inventory returned the wrong page shape')
        }
        mcpServers.push(...mcpInventoryResult.data)
        const nextCursor = mcpInventoryResult.nextCursor
        if (nextCursor !== null && nextCursor !== undefined && typeof nextCursor !== 'string') {
          throw new Error('bounded Goal MCP inventory returned an invalid cursor')
        }
        mcpCursor = nextCursor ?? null
        if (mcpCursor !== null) {
          if (seenMcpCursors.has(mcpCursor)) {
            throw new Error('bounded Goal MCP inventory repeated a pagination cursor')
          }
          seenMcpCursors.add(mcpCursor)
        }
      } while (mcpCursor !== null)
      const observedMcpNames = mcpServers
        .map((server: any) => server?.name)
        .filter((name: unknown): name is string => typeof name === 'string')
        .sort()
      if (
        observedMcpNames.length !== disabledMcpServerNames.length ||
        observedMcpNames.some((name, index) => name !== disabledMcpServerNames[index])
      ) {
        throw new Error('bounded Goal MCP inventory does not exactly match the explicitly disabled server set')
      }
      const exposedMcpCapabilities = mcpServers.reduce((count: number, server: any) => {
        const tools = server?.tools && typeof server.tools === 'object' ? Object.keys(server.tools).length : 0
        const resources = Array.isArray(server?.resources) ? server.resources.length : 0
        const templates = Array.isArray(server?.resourceTemplates) ? server.resourceTemplates.length : 0
        const liveServer = server?.serverInfo === null || server?.serverInfo === undefined ? 0 : 1
        return count + tools + resources + templates + liveServer
      }, 0)
      if (exposedMcpCapabilities !== 0) {
        throw new Error('bounded Goal thread exposes a live MCP server, tool, resource, or template')
      }

      stage = 'app_inventory'
      const enabledApps: string[] = []
      const seenAppCursors = new Set<string>()
      let appCursor: string | null = null
      let appInventoryPageCount = 0
      do {
        appInventoryPageCount += 1
        const appListResponse = await this.request('app/list', {
          threadId,
          limit: 100,
          forceRefetch: true,
          ...(appCursor === null ? {} : { cursor: appCursor }),
        })
        const appListResult = extractThreadResult(appListResponse)
        if (!Array.isArray(appListResult.data)) {
          throw new Error('bounded Goal app inventory returned the wrong page shape')
        }
        for (const app of appListResult.data) {
          if (app?.isEnabled === true) {
            enabledApps.push(typeof app.id === 'string' ? app.id : '<unknown-app>')
          }
        }
        const nextCursor = appListResult.nextCursor
        if (nextCursor !== null && nextCursor !== undefined && typeof nextCursor !== 'string') {
          throw new Error('bounded Goal app inventory returned an invalid cursor')
        }
        appCursor = nextCursor ?? null
        if (appCursor !== null) {
          if (seenAppCursors.has(appCursor)) {
            throw new Error('bounded Goal app inventory repeated a pagination cursor')
          }
          seenAppCursors.add(appCursor)
        }
      } while (appCursor !== null)
      if (enabledApps.length !== 0) {
        throw new Error(`bounded Goal exposes enabled apps: ${enabledApps.sort().join(', ')}`)
      }
      stage = 'loaded_thread_inventory'
      const loadedAfterStart = await this.listLoadedThreadIds()
      const newlyLoadedThreadIds = [...loadedAfterStart].filter((candidate) => !existingLoadedThreadIds.has(candidate))
      if (newlyLoadedThreadIds.length !== 1 || newlyLoadedThreadIds[0] !== threadId) {
        throw new Error('thread/start did not create exactly one matching in-memory qualification thread')
      }
      return {
        threadId,
        sessionId: startedThread.sessionId,
        existingThreadIds: existingThreadInventory.threadIds,
        existingLoadedThreadIds,
        runtimeWorkspaceRootCount: 1,
        mcpInventoryPageCount,
        exposedMcpCapabilities: 0,
        appInventoryPageCount,
        rootModelAttestation: {
          threadId,
          parentThreadId: null,
          depth: 0,
          provider: RH_EXPECTED_MODEL_PROVIDER,
          model: RH_EXPECTED_MODEL,
          sessionReasoningEffort: RH_EXPECTED_SESSION_REASONING_EFFORT,
          providerWireReasoningEffort: RH_PROVIDER_WIRE_REASONING_EFFORT,
          providerWireReasoningEffortSource: 'cognitive_policy_derived_not_wire_observed',
          source: 'root',
          method: 'thread/start.response',
          attestedAtEventOrdinal: this.nextQualificationEventOrdinal++,
        },
      }
    } catch (error) {
      await this.failQualificationThreadEnvelope(
        threadId,
        workspaceRoot,
        existingThreadInventory.threadIds,
        stage,
        error,
      )
    }
    throw new Error('qualification thread-envelope startup returned without a disposition')
  }

  async startBoundedGoalEpoch(requestInput: BoundedGoalEpochRequest): Promise<BoundedGoalEpochHandle> {
    const request = this.validateBoundedGoalEpochRequest(requestInput)
    const {
      objective,
      tokenBudget,
      wallClockMs,
      maxConcurrentSubagents,
      permissionProfileId,
      dynamicTools,
      workspaceRoot,
    } = request
    const envelope = await this.startQualificationThreadEnvelope(request)
    const threadId = envelope.threadId
    if (this.options.onGoalEpochIdentityMaterialized) {
      try {
        await this.options.onGoalEpochIdentityMaterialized({
          threadId,
          workspaceRoot,
          sessionId: envelope.sessionId,
          appServerPid: this.qualificationAppServerPid(),
        })
      } catch (error) {
        await this.failQualificationThreadEnvelope(
          threadId,
          workspaceRoot,
          envelope.existingThreadIds,
          'goal_epoch_identity_materialization',
          error,
        )
      }
    }
    const deadlineAt = new Date(Date.now() + wallClockMs).toISOString()
    const initialGoalUpdated = deferred<ThreadGoal>()
    void initialGoalUpdated.promise.catch(() => undefined)
    const initialTurnStarted = deferred<string>()
    void initialTurnStarted.promise.catch(() => undefined)
    const runtime: BoundedGoalEpochRuntime = {
      timer: null,
      deadlineAt,
      turnId: null,
      sessionId: envelope.sessionId,
      workspaceRoot,
      rootArchived: false,
      expectedObjective: objective,
      expectedTokenBudget: tokenBudget,
      maxConcurrentSubagents,
      cognitivePolicyId: request.cognitivePolicyId,
      policyCanonicalSha256: request.policyCanonicalSha256,
      rootTurnCount: 0,
      goalActive: false,
      initialGoalUpdatedObserved: false,
      toolNames: new Set(dynamicTools.map((tool) => tool.name)),
      acceptingTools: false,
      stopping: false,
      stopPromise: null,
      initialGoalUpdated: initialGoalUpdated.promise,
      resolveInitialGoalUpdated: initialGoalUpdated.resolve,
      rejectInitialGoalUpdated: initialGoalUpdated.reject,
      initialTurnStarted: initialTurnStarted.promise,
      resolveInitialTurnStarted: initialTurnStarted.resolve,
      rejectInitialTurnStarted: initialTurnStarted.reject,
      descendants: new Map(),
      nativeSpawnCalls: new Map(),
      nativeWaitCalls: new Map(),
      nativeInteractionCalls: new Map(),
      nativeDelegations: new Map(),
      nativeCollabItemFingerprints: new Map(),
      nativeMaterialObservationCalls: new Map(),
      nativeMaterialObservations: new Map(),
      modelAttestations: new Map([[threadId, envelope.rootModelAttestation]]),
    }
    runtime.timer = setTimeout(() => {
      void this.stopBoundedGoalEpoch(threadId, 'wall_clock_deadline').catch((error) => {
        this.logger.error('bridge.boundary.goal_deadline_stop_failed', {
          threadId,
          message: error instanceof Error ? error.message : String(error),
        })
      })
    }, wallClockMs)
    this.boundedGoalEpochs.set(threadId, runtime)

    let goal: ThreadGoal | null = null
    try {
      const goalResponse = await this.request('thread/goal/set', {
        threadId,
        objective,
        status: 'active',
        tokenBudget,
      })
      goal = coerceThreadGoal(extractThreadResult(goalResponse).goal)
      if (
        goal.threadId !== threadId ||
        goal.objective !== objective ||
        goal.status !== 'active' ||
        goal.tokenBudget !== tokenBudget
      ) {
        throw new Error('thread/goal/set did not preserve the exact requested Goal envelope')
      }
    } catch (error) {
      await this.failRegisteredGoalStart(threadId, 'thread_goal_set', error)
    }
    try {
      const updatedGoal = await withTimeout(
        runtime.initialGoalUpdated,
        20_000,
        'Goal runtime did not emit the initial thread/goal/updated notification within 20000ms',
      )
      if (goal === null || !sameThreadGoal(updatedGoal, goal)) {
        throw new Error('thread/goal/updated did not preserve the exact Goal-set response envelope')
      }
    } catch (error) {
      await this.failRegisteredGoalStart(threadId, 'goal_runtime_initial_update', error)
    }
    let turnId: string | null = null
    try {
      turnId = await withTimeout(
        runtime.initialTurnStarted,
        20_000,
        'Goal runtime did not emit the first turn/started notification within 20000ms',
      )
    } catch (error) {
      await this.failRegisteredGoalStart(threadId, 'goal_runtime_first_turn', error)
    }
    if (goal === null || turnId === null) {
      await this.failRegisteredGoalStart(
        threadId,
        'goal_runtime_first_turn',
        new Error('Goal startup returned without an exact Goal and runtime-generated turn identity'),
      )
      throw new Error('Goal startup returned without an exact Goal and runtime-generated turn identity')
    }
    if (runtime.stopping) {
      if (!runtime.stopPromise) {
        throw new Error('bounded Goal stopped before its runtime-generated first turn without a stop completion promise')
      }
      await runtime.stopPromise
      throw new Error('bounded Goal reached its stop boundary before its runtime-generated first turn completed')
    }
    this.resumedThreadIds.add(threadId)

    return {
      threadId,
      turnId,
      goal,
      workspaceRoot,
      deadlineAt,
      instructionSources: request.instructionSources.map(({ path, contentSha256 }) => ({
        path,
        contentSha256,
      })),
      limits: {
        tokenBudget,
        wallClockMs,
        maxConcurrentSubagents,
        networkAccess: false,
        writableRoots: [workspaceRoot],
        readOnlyRoots: [...request.readOnlyRoots],
        dynamicTools: dynamicTools.length,
        environments: 0,
        selectedCapabilityRoots: 0,
        exposedMcpTools: envelope.exposedMcpCapabilities,
        modelLocalFilesystemTools: 0,
        modelNetworkTools: 0,
        nativeSubagentsInheritNoEnvironment: true,
        nativeSubagentsInheritInstructionSources: true,
        toolSurfaceContract: 'no-environment-v1',
        permissionProfileId,
      },
    }
  }

  private async assertQualificationRemoteControlDisabled(): Promise<void> {
    const remoteControlStatus = readJsonRpcResult(await this.request('remoteControl/status/read', {})) as {
      status?: unknown
    }
    if (remoteControlStatus?.status !== 'disabled') {
      throw new Error('qualification App Server remote control transport is not disabled')
    }
  }

  private async listExactWorkspaceThreadInventory(
    workspaceRoot: string,
    archived = false,
  ): Promise<{ threadIds: Set<string>; pageCount: number; syntheticParentIdSha256: string }> {
    const syntheticParentId = randomUUID()
    const relationResponse = await this.request(
      'thread/list',
      {
        parentThreadId: syntheticParentId,
        limit: 1,
      },
      20_000,
    )
    const relationResult = extractThreadResult(relationResponse)
    if (!Array.isArray(relationResult.data)) {
      throw new Error('bounded Goal state DB relation probe returned the wrong page shape')
    }
    if (
      relationResult.nextCursor !== null &&
      relationResult.nextCursor !== undefined &&
      typeof relationResult.nextCursor !== 'string'
    ) {
      throw new Error('bounded Goal state DB relation probe returned an invalid cursor')
    }
    const threadIds = new Set<string>()
    const seenCursors = new Set<string>()
    let cursor: string | null = null
    let pageCount = 0
    do {
      const response = await this.request(
        'thread/list',
        {
          archived,
          cwd: [workspaceRoot],
          limit: 100,
          useStateDbOnly: true,
          modelProviders: [],
          sourceKinds: [...ALL_THREAD_SOURCE_KINDS],
          ...(cursor === null ? {} : { cursor }),
        },
        20_000,
      )
      pageCount += 1
      const result = extractThreadResult(response)
      if (!Array.isArray(result.data)) {
        throw new Error('bounded Goal thread inventory returned the wrong page shape')
      }
      for (const entry of result.data) {
        const threadId = typeof entry?.id === 'string' ? entry.id : extractThreadId(entry)
        if (!threadId) {
          throw new Error('bounded Goal thread inventory returned an entry without an id')
        }
        if (threadIds.has(threadId)) {
          throw new Error('bounded Goal thread inventory returned a duplicate thread identity')
        }
        threadIds.add(threadId)
      }
      const nextCursor = result.nextCursor
      if (nextCursor !== null && nextCursor !== undefined && typeof nextCursor !== 'string') {
        throw new Error('bounded Goal thread inventory returned an invalid cursor')
      }
      cursor = nextCursor ?? null
      if (cursor !== null) {
        if (seenCursors.has(cursor)) {
          throw new Error('bounded Goal thread inventory repeated a pagination cursor')
        }
        seenCursors.add(cursor)
      }
    } while (cursor !== null)
    return {
      threadIds,
      pageCount,
      syntheticParentIdSha256: createHash('sha256').update(syntheticParentId).digest('hex'),
    }
  }

  private async archiveQualificationThread(threadId: string): Promise<void> {
    await this.request('thread/archive', { threadId })
    this.resumedThreadIds.delete(threadId)
  }

  private async readQualificationActiveTurnId(threadId: string): Promise<string | null> {
    const response = await this.request('thread/read', { threadId, includeTurns: true })
    const thread = extractThreadResult(response).thread
    if (!thread || thread.id !== threadId) {
      throw new Error('thread/read returned the wrong qualification subtree thread')
    }
    return latestActiveTurnId(thread)
  }

  private qualificationDescendantsDeepestFirst(
    runtime: BoundedGoalEpochRuntime,
  ): QualificationDescendantRuntime[] {
    return [...runtime.descendants.values()].sort(
      (left, right) => right.depth - left.depth || left.threadId.localeCompare(right.threadId),
    )
  }

  private qualificationDescendantStates(runtime: BoundedGoalEpochRuntime): readonly GoalEpochDescendantState[] {
    return [...runtime.descendants.values()]
      .sort((left, right) => left.depth - right.depth || left.threadId.localeCompare(right.threadId))
      .map((descendant) => ({
        threadId: descendant.threadId,
        parentThreadId: descendant.parentThreadId,
        depth: descendant.depth,
        source: 'subAgent.thread_spawn' as const,
        activeTurnId: descendant.turnId,
        lastCompletedTurn: descendant.lastCompletedTurn ? { ...descendant.lastCompletedTurn } : null,
        archived: descendant.archived,
      }))
  }

  private qualificationNativeDelegationStates(
    runtime: BoundedGoalEpochRuntime,
  ): readonly GoalEpochNativeDelegationState[] {
    return [...runtime.nativeDelegations.values()]
      .map((delegation) => {
        const descendant = runtime.descendants.get(delegation.childThreadId)
        if (!descendant) {
          throw new Error('native delegation witness lost its descendant lifecycle binding')
        }
        return {
          childThreadId: delegation.childThreadId,
          parentThreadId: delegation.parentThreadId,
          depth: descendant.depth,
          rootTurnId: delegation.rootTurnId,
          spawnCallId: delegation.spawnCallId,
          spawnEventOrdinal: delegation.spawnEventOrdinal,
          renderedAssignmentSha256: delegation.renderedAssignmentSha256,
          outputSha256: delegation.outputSha256,
          completedAt: delegation.completedAt,
          completionEventOrdinal: delegation.completionEventOrdinal,
          turnCount: descendant.turnCount,
          terminalStatus: descendant.terminalStatus,
          assignmentObservationIds: [...delegation.assignmentObservationIds],
          outputObservationIds: [...delegation.outputObservationIds],
          adaptiveInteractionCount: delegation.adaptiveInteractionCount,
        }
      })
      .sort((left, right) => left.depth - right.depth || left.childThreadId.localeCompare(right.childThreadId))
  }

  private qualificationNativeMaterialObservationStates(
    runtime: BoundedGoalEpochRuntime,
  ): readonly GoalEpochNativeMaterialObservationReceipt[] {
    return [...runtime.nativeMaterialObservations.values()]
      .map((receipt) => ({ ...receipt }))
      .sort(
        (left, right) =>
          left.observedAtEventOrdinal - right.observedAtEventOrdinal ||
          left.observationId.localeCompare(right.observationId),
      )
  }

  private async qualificationModelAttestationSnapshot(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
    inventorySnapshotKind: 'active_observation' | 'terminal_finalization',
  ): Promise<GoalEpochModelAttestationSnapshot> {
    const sameSet = (left: ReadonlySet<string>, right: ReadonlySet<string>): boolean =>
      left.size === right.size && [...left].every((candidate) => right.has(candidate))
    // The App Server persists a child thread and its ancestor edge separately.
    // Active indexes can therefore expose adjacent generations briefly; retry
    // the closed composite rather than weakening any of its exact-set checks.
    const attempts = inventorySnapshotKind === 'active_observation' ? DESCENDANT_RECONCILIATION_ATTEMPTS : 1
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      const [activeDescendants, archivedDescendants, activeWorkspace, archivedWorkspace] = await Promise.all([
        this.listQualificationDescendantThreads(rootThreadId, false),
        this.listQualificationDescendantThreads(rootThreadId, true),
        this.listExactWorkspaceThreadInventory(runtime.workspaceRoot, false),
        this.listExactWorkspaceThreadInventory(runtime.workspaceRoot, true),
      ])
      const descendantIds = new Set(
        [...activeDescendants, ...archivedDescendants].map((thread) => thread.id as string),
      )
      const runtimeDescendantIds = new Set(runtime.descendants.keys())
      const workspaceIds = new Set([...activeWorkspace.threadIds, ...archivedWorkspace.threadIds])
      const expectedThreadIds = new Set([rootThreadId, ...descendantIds])
      const attestedThreadIds = new Set(runtime.modelAttestations.keys())
      if (
        sameSet(descendantIds, runtimeDescendantIds) &&
        sameSet(workspaceIds, expectedThreadIds) &&
        sameSet(attestedThreadIds, expectedThreadIds)
      ) {
        const attestations = [...runtime.modelAttestations.values()].sort(
          (left, right) => left.depth - right.depth || left.threadId.localeCompare(right.threadId),
        )
        if (
          attestations.some(
            (row) =>
              !Number.isSafeInteger(row.attestedAtEventOrdinal) ||
              row.attestedAtEventOrdinal <= 0 ||
              row.provider !== RH_EXPECTED_MODEL_PROVIDER ||
              row.model !== RH_EXPECTED_MODEL ||
              row.sessionReasoningEffort !== RH_EXPECTED_SESSION_REASONING_EFFORT,
          )
        ) {
          throw new Error('RH cognitive execution attestation contains an invalid or noncompliant session row')
        }
        const inventoryCompleteAtEventOrdinal = this.nextQualificationEventOrdinal++
        return {
          protocolContract: 'codex-app-server-0.144.1-rh-cognitive-execution-v1',
          cognitivePolicyId: runtime.cognitivePolicyId,
          policyCanonicalSha256: runtime.policyCanonicalSha256,
          expected: {
            provider: RH_EXPECTED_MODEL_PROVIDER,
            model: RH_EXPECTED_MODEL,
            sessionReasoningEffort: RH_EXPECTED_SESSION_REASONING_EFFORT,
            providerWireReasoningEffort: RH_PROVIDER_WIRE_REASONING_EFFORT,
            providerWireReasoningEffortSource: 'cognitive_policy_derived_not_wire_observed',
            codexAppServerVersion: CODEX_APP_SERVER_VERSION,
            nativeMultiAgentVersion: 'v2',
            nativeSpawnOverridePolicy: 'forbidden',
            maxConcurrentSubagents: runtime.maxConcurrentSubagents,
            maxConcurrentSessions: runtime.maxConcurrentSubagents + 1,
          },
          rootThreadId,
          inventoryScope: 'root_and_recursive_descendants',
          inventorySnapshotKind,
          inventoryCompleteAtEventOrdinal,
          discoveredDescendantCount: descendantIds.size,
          attestedDescendantCount: attestations.length - 1,
          accountedThreadCount: attestations.length,
          attestations: attestations.map((row) => ({ ...row })),
        }
      }
      if (attempt !== attempts - 1) {
        await new Promise((resolve) => setTimeout(resolve, DESCENDANT_RECONCILIATION_DELAY_MS))
      }
    }
    throw new Error('RH cognitive execution attestation does not account for the exact bounded Goal subtree')
  }

  private assertQualificationNativeDelegationsComplete(runtime: BoundedGoalEpochRuntime): void {
    const witnesses = this.qualificationNativeDelegationStates(runtime)
    if (witnesses.length !== runtime.descendants.size) {
      throw new Error('completed bounded Goal has a descendant without an exact native spawn witness')
    }
    if (
      witnesses.some(
        (witness) =>
          witness.assignmentObservationIds.length < 1 ||
          witness.outputObservationIds.length < 1 ||
          witness.outputSha256 === null ||
          witness.completedAt === null ||
          witness.completionEventOrdinal === null ||
          witness.turnCount < 1 ||
          witness.terminalStatus !== 'completed' ||
          witness.spawnEventOrdinal >= witness.completionEventOrdinal,
      )
    ) {
      throw new Error('completed bounded Goal has an incomplete native delegation witness')
    }
  }

  private async interruptQualificationSubtreeTurns(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
  ): Promise<string | null> {
    await this.reconcileQualificationDescendants(rootThreadId, runtime)
    for (const descendant of this.qualificationDescendantsDeepestFirst(runtime)) {
      if (descendant.archived) {
        continue
      }
      const activeTurnId = await this.readQualificationActiveTurnId(descendant.threadId)
      if (activeTurnId) {
        // The interrupt response acknowledges cancellation. The matching
        // turn/completed notification is the authoritative terminal event and
        // exclusively clears the descendant turn binding.
        await this.request('turn/interrupt', {
          threadId: descendant.threadId,
          turnId: activeTurnId,
        })
      }
    }
    const rootActiveTurnId = runtime.rootArchived
      ? null
      : await this.readQualificationActiveTurnId(rootThreadId)
    if (rootActiveTurnId) {
      await this.request('turn/interrupt', { threadId: rootThreadId, turnId: rootActiveTurnId })
    }
    return rootActiveTurnId
  }

  private async assertQualificationSubtreeIdle(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
  ): Promise<void> {
    await this.reconcileQualificationDescendants(rootThreadId, runtime)
    for (const descendant of this.qualificationDescendantsDeepestFirst(runtime)) {
      if (!descendant.archived && (await this.readQualificationActiveTurnId(descendant.threadId)) !== null) {
        throw new Error('completed bounded Goal still owns an active native-subagent turn')
      }
    }
  }

  private async archiveAndVerifyQualificationSubtree(
    rootThreadId: string,
    runtime: BoundedGoalEpochRuntime,
  ): Promise<void> {
    await this.reconcileQualificationDescendants(rootThreadId, runtime)
    for (const descendant of this.qualificationDescendantsDeepestFirst(runtime)) {
      if (descendant.archived) {
        continue
      }
      await this.archiveQualificationThread(descendant.threadId)
      descendant.archived = true
    }
    if (!runtime.rootArchived) {
      await this.archiveQualificationThread(rootThreadId)
      runtime.rootArchived = true
    }

    const residualDescendants = await this.listQualificationDescendantThreads(rootThreadId)
    if (residualDescendants.length !== 0) {
      throw new Error('qualification cleanup left an unarchived spawned descendant')
    }
    const workspaceInventory = await this.listExactWorkspaceThreadInventory(runtime.workspaceRoot)
    if (workspaceInventory.threadIds.size !== 0) {
      throw new Error('qualification cleanup left an unarchived persisted workspace thread')
    }
    const archivedDescendants = await this.listQualificationDescendantThreads(rootThreadId, true)
    const archivedDescendantIds = new Set(archivedDescendants.map((thread) => thread.id as string))
    if (
      archivedDescendantIds.size !== runtime.descendants.size ||
      [...runtime.descendants.keys()].some((threadId) => !archivedDescendantIds.has(threadId))
    ) {
      throw new Error('qualification cleanup did not terminalize the exact spawned descendant set')
    }
    const archivedWorkspaceInventory = await this.listExactWorkspaceThreadInventory(runtime.workspaceRoot, true)
    const subtreeThreadIds = new Set([rootThreadId, ...runtime.descendants.keys()])
    if (
      archivedWorkspaceInventory.threadIds.size !== subtreeThreadIds.size ||
      [...subtreeThreadIds].some((threadId) => !archivedWorkspaceInventory.threadIds.has(threadId))
    ) {
      throw new Error('qualification cleanup did not archive the exact bounded Goal subtree')
    }
    const loadedThreadIds = await this.listLoadedThreadIds()
    if ([...loadedThreadIds].some((threadId) => subtreeThreadIds.has(threadId))) {
      throw new Error('qualification cleanup left a bounded Goal subtree thread loaded')
    }
  }

  private async listLoadedThreadIds(): Promise<Set<string>> {
    const threadIds = new Set<string>()
    const seenCursors = new Set<string>()
    let cursor: string | null = null
    do {
      const response = await this.request(
        'thread/loaded/list',
        {
          limit: 100,
          ...(cursor === null ? {} : { cursor }),
        },
        20_000,
      )
      const result = extractThreadResult(response)
      if (!Array.isArray(result.data) || result.data.some((value: unknown) => typeof value !== 'string')) {
        throw new Error('bounded Goal loaded-thread inventory returned the wrong page shape')
      }
      for (const threadId of result.data) {
        threadIds.add(threadId)
      }
      const nextCursor = result.nextCursor
      if (nextCursor !== null && nextCursor !== undefined && typeof nextCursor !== 'string') {
        throw new Error('bounded Goal loaded-thread inventory returned an invalid cursor')
      }
      cursor = nextCursor ?? null
      if (cursor !== null) {
        if (seenCursors.has(cursor)) {
          throw new Error('bounded Goal loaded-thread inventory repeated a pagination cursor')
        }
        seenCursors.add(cursor)
      }
    } while (cursor !== null)
    return threadIds
  }

  private async cleanupUnreturnedQualificationThread(
    workspaceRoot: string,
    existingThreadIds: ReadonlySet<string>,
  ): Promise<'none_discovered' | 'archived'> {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      if (attempt !== 0) {
        await new Promise((resolve) => setTimeout(resolve, 100))
      }
      let currentThreadIds: Set<string>
      try {
        currentThreadIds = (await this.listExactWorkspaceThreadInventory(workspaceRoot)).threadIds
      } catch (error) {
        this.fatalBoundaryError = `failed to inventory an unreturned qualification thread: ${
          error instanceof Error ? error.message : String(error)
        }`
        this.ready = false
        this.readyReason = this.fatalBoundaryError
        throw new Error(this.fatalBoundaryError)
      }
      const newThreadIds = [...currentThreadIds].filter((threadId) => !existingThreadIds.has(threadId))
      if (newThreadIds.length > 1) {
        this.fatalBoundaryError = 'ambiguous thread/start created multiple qualification threads'
        this.ready = false
        this.readyReason = this.fatalBoundaryError
        throw new Error(this.fatalBoundaryError)
      }
      if (newThreadIds.length === 1) {
        try {
          await this.archiveQualificationThread(newThreadIds[0])
          return 'archived'
        } catch (error) {
          this.fatalBoundaryError = `failed to archive the unreturned qualification thread: ${
            error instanceof Error ? error.message : String(error)
          }`
          this.ready = false
          this.readyReason = this.fatalBoundaryError
          throw new Error(this.fatalBoundaryError)
        }
      }
    }
    return 'none_discovered'
  }

  private async failQualificationThreadEnvelope(
    threadId: string,
    workspaceRoot: string,
    existingThreadIds: ReadonlySet<string>,
    stage: string,
    primary: unknown,
  ): Promise<never> {
    let cleanupError: unknown = null
    try {
      const inventory = await this.listExactWorkspaceThreadInventory(workspaceRoot)
      const newThreadIds = [...inventory.threadIds].filter((candidate) => !existingThreadIds.has(candidate))
      if (newThreadIds.length > 1 || (newThreadIds.length === 1 && newThreadIds[0] !== threadId)) {
        throw new Error('post-start qualification cleanup discovered an ambiguous persisted thread identity')
      }
      if (newThreadIds.length === 1) {
        await this.archiveQualificationThread(threadId)
      }
    } catch (error) {
      cleanupError = error
    }
    const failure = new QualificationBoundaryStageError(stage, primary, cleanupError)
    await this.terminateDedicatedAppServerAfterFailure(
      `${stage} failed; dedicated App Server terminated after the transient thread envelope was closed`,
      failure,
    )
    throw failure
  }

  private async failRegisteredGoalStart(threadId: string, stage: string, primary: unknown): Promise<never> {
    let cleanupError: unknown = null
    try {
      const runtime = this.boundedGoalEpochs.get(threadId)
      if (runtime?.stopPromise) {
        await runtime.stopPromise
      } else if (runtime) {
        await this.stopBoundedGoalEpoch(threadId, 'turn_start_failure')
      }
    } catch (error) {
      cleanupError = error
    }
    const failure = new QualificationBoundaryStageError(stage, primary, cleanupError)
    await this.terminateDedicatedAppServerAfterFailure(
      `${stage} failed; fence-first cleanup completed or the dedicated App Server was terminated`,
      failure,
    )
    throw failure
  }

  private validateDeadRunnerRecoveryRoot(threadId: string, thread: any): void {
    if (!this.options.goalQualification) {
      throw new Error('dead-runner recovery requires the process-wide Goal qualification boundary')
    }
    const workspaceRoot = path.resolve(this.workspaceRoot)
    if (
      typeof threadId !== 'string' ||
      threadId.trim() !== threadId ||
      threadId.length === 0 ||
      !thread ||
      thread.id !== threadId ||
      thread.sessionId !== threadId ||
      thread.parentThreadId !== null ||
      thread.forkedFromId !== null ||
      typeof thread.cwd !== 'string' ||
      path.resolve(thread.cwd) !== workspaceRoot ||
      thread.ephemeral !== false ||
      thread.source !== 'vscode' ||
      thread.threadSource !== null ||
      thread.modelProvider !== 'openai' ||
      thread.cliVersion !== CODEX_APP_SERVER_VERSION ||
      !Array.isArray(thread.turns)
    ) {
      throw new Error('dead-runner recovery root does not match the exact qualification thread envelope')
    }
  }

  private async reconstructDeadRunnerGoalEpoch(
    threadId: string,
    recovery: DeadRunnerRecoveryRequest,
  ): Promise<BoundedGoalEpochRuntime> {
    await this.ensureReady()
    const rootResponse = await this.request('thread/read', { threadId, includeTurns: true })
    const rootThread = extractThreadResult(rootResponse).thread
    this.validateDeadRunnerRecoveryRoot(threadId, rootThread)

    const [activeWorkspaceInventory, archivedWorkspaceInventory] = await Promise.all([
      this.listExactWorkspaceThreadInventory(path.resolve(this.workspaceRoot), false),
      this.listExactWorkspaceThreadInventory(path.resolve(this.workspaceRoot), true),
    ])
    const rootIsActive = activeWorkspaceInventory.threadIds.has(threadId)
    const rootIsArchived = archivedWorkspaceInventory.threadIds.has(threadId)
    if (rootIsActive === rootIsArchived) {
      throw new Error('dead-runner recovery root is missing or ambiguously active and archived')
    }

    const goal = rootIsArchived ? null : await this.getThreadGoal(threadId)
    if (
      !rootIsArchived &&
      goal !== null &&
      (goal.objective !== recovery.expectedObjective || goal.tokenBudget !== recovery.expectedTokenBudget)
    ) {
      throw new Error('dead-runner recovery Goal does not match the exact recovery plan envelope')
    }
    if (
      goal !== null &&
      (goal.threadId !== threadId ||
        goal.objective.trim().length === 0 ||
        !Number.isSafeInteger(goal.tokenBudget) ||
        (goal.tokenBudget as number) <= 0)
    ) {
      throw new Error('dead-runner recovery found a non-qualification Goal envelope')
    }

    const initialGoalUpdated = deferred<ThreadGoal>()
    void initialGoalUpdated.promise.catch(() => undefined)
    const initialTurnStarted = deferred<string>()
    void initialTurnStarted.promise.catch(() => undefined)
    const processConfig = this.options.goalQualification
    if (!processConfig) {
      throw new Error('dead-runner recovery requires the process-wide Goal qualification boundary')
    }
    const runtime: BoundedGoalEpochRuntime = {
      timer: null,
      deadlineAt: null,
      turnId: latestActiveTurnId(rootThread),
      sessionId: threadId,
      workspaceRoot: path.resolve(this.workspaceRoot),
      rootArchived: rootIsArchived,
      expectedObjective: recovery.expectedObjective,
      expectedTokenBudget: recovery.expectedTokenBudget,
      maxConcurrentSubagents: processConfig.maxConcurrentSubagents,
      cognitivePolicyId: processConfig.cognitivePolicyId,
      policyCanonicalSha256: processConfig.policyCanonicalSha256,
      rootTurnCount: rootThread.turns.length,
      goalActive: goal?.status === 'active',
      initialGoalUpdatedObserved: goal !== null,
      toolNames: new Set(),
      acceptingTools: false,
      stopping: false,
      stopPromise: null,
      initialGoalUpdated: initialGoalUpdated.promise,
      resolveInitialGoalUpdated: initialGoalUpdated.resolve,
      rejectInitialGoalUpdated: initialGoalUpdated.reject,
      initialTurnStarted: initialTurnStarted.promise,
      resolveInitialTurnStarted: initialTurnStarted.resolve,
      rejectInitialTurnStarted: initialTurnStarted.reject,
      descendants: new Map(),
      nativeSpawnCalls: new Map(),
      nativeWaitCalls: new Map(),
      nativeInteractionCalls: new Map(),
      nativeDelegations: new Map(),
      nativeCollabItemFingerprints: new Map(),
      nativeMaterialObservationCalls: new Map(),
      nativeMaterialObservations: new Map(),
      modelAttestations: new Map(),
    }
    this.boundedGoalEpochs.set(threadId, runtime)
    try {
      if (!runtime.rootArchived) {
        await this.attestQualificationThreadByResume(threadId, runtime, null)
      }
      await this.reconcileDeadRunnerQualificationDescendants(threadId, runtime)
      await this.captureDeadRunnerQualificationNativeMaterial(threadId, runtime)
      const expectedActiveThreadIds = new Set([
        ...(runtime.rootArchived ? [] : [threadId]),
        ...[...runtime.descendants.values()]
          .filter((descendant) => !descendant.archived)
          .map((descendant) => descendant.threadId),
      ])
      const expectedArchivedThreadIds = new Set([
        ...(runtime.rootArchived ? [threadId] : []),
        ...[...runtime.descendants.values()]
          .filter((descendant) => descendant.archived)
          .map((descendant) => descendant.threadId),
      ])
      if (
        activeWorkspaceInventory.threadIds.size !== expectedActiveThreadIds.size ||
        [...activeWorkspaceInventory.threadIds].some((candidate) => !expectedActiveThreadIds.has(candidate)) ||
        archivedWorkspaceInventory.threadIds.size !== expectedArchivedThreadIds.size ||
        [...archivedWorkspaceInventory.threadIds].some(
          (candidate) => !expectedArchivedThreadIds.has(candidate),
        )
      ) {
        throw new Error('dead-runner recovery workspace contains an unrelated or missing thread identity')
      }
      for (const descendant of this.qualificationDescendantsDeepestFirst(runtime)) {
        if (!descendant.archived) {
          descendant.turnId = await this.readQualificationActiveTurnId(descendant.threadId)
        }
      }
      return runtime
    } catch (error) {
      if (this.boundedGoalEpochs.get(threadId) === runtime) {
        this.boundedGoalEpochs.delete(threadId)
      }
      throw error
    }
  }

  private validateDeadRunnerRecoveryRequest(recovery: unknown): DeadRunnerRecoveryRequest {
    if (!recovery || typeof recovery !== 'object' || Array.isArray(recovery)) {
      throw new Error('dead-runner recovery requires an exact host recovery request')
    }
    const candidate = recovery as Record<string, unknown>
    const keys = Object.keys(candidate).sort()
    if (candidate.phase === 'pending') {
      if (
        keys.length === 3 &&
        keys[0] === 'expectedObjective' &&
        keys[1] === 'expectedTokenBudget' &&
        keys[2] === 'phase' &&
        typeof candidate.expectedObjective === 'string' &&
        candidate.expectedObjective.trim() === candidate.expectedObjective &&
        candidate.expectedObjective.length > 0 &&
        Number.isSafeInteger(candidate.expectedTokenBudget) &&
        (candidate.expectedTokenBudget as number) > 0
      ) {
        return {
          phase: 'pending',
          expectedObjective: candidate.expectedObjective,
          expectedTokenBudget: candidate.expectedTokenBudget as number,
        }
      }
      throw new Error('pending dead-runner recovery requires exact Goal objective and token budget')
    }
    if (
      candidate.phase === 'registered' &&
      keys.length === 3 &&
      keys[0] === 'expectedObjective' &&
      keys[1] === 'expectedTokenBudget' &&
      keys[2] === 'phase' &&
      typeof candidate.expectedObjective === 'string' &&
      candidate.expectedObjective.trim() === candidate.expectedObjective &&
      candidate.expectedObjective.length > 0 &&
      Number.isSafeInteger(candidate.expectedTokenBudget) &&
      (candidate.expectedTokenBudget as number) > 0
    ) {
      return {
        phase: 'registered',
        expectedObjective: candidate.expectedObjective,
        expectedTokenBudget: candidate.expectedTokenBudget as number,
      }
    }
    throw new Error('registered dead-runner recovery requires exact Goal objective and token budget')
  }

  private async deadRunnerPendingRootAbsent(threadId: string): Promise<boolean> {
    const workspaceRoot = path.resolve(this.workspaceRoot)
    const [activeInventory, archivedInventory, activeDescendants, archivedDescendants, loadedThreadIds] =
      await Promise.all([
        this.listExactWorkspaceThreadInventory(workspaceRoot, false),
        this.listExactWorkspaceThreadInventory(workspaceRoot, true),
        this.listQualificationDescendantThreads(threadId, false),
        this.listQualificationDescendantThreads(threadId, true),
        this.listLoadedThreadIds(),
      ])
    return (
      activeInventory.threadIds.size === 0 &&
      archivedInventory.threadIds.size === 0 &&
      activeDescendants.length === 0 &&
      archivedDescendants.length === 0 &&
      !loadedThreadIds.has(threadId)
    )
  }

  private isExactDeadRunnerThreadNotFound(error: unknown, threadId: string): boolean {
    const candidate = error as Partial<JsonRpcResponseError> | null
    return (
      (error instanceof JsonRpcResponseError || candidate?.name === 'JsonRpcResponseError') &&
      candidate?.jsonRpcCode === -32600 &&
      candidate.jsonRpcMessage === `thread not loaded: ${threadId}`
    )
  }

  private async verifyAbsentPendingDeadRunnerRoot(threadId: string): Promise<GoalEpochStopResult> {
    if (!(await this.deadRunnerPendingRootAbsent(threadId))) {
      throw new Error('pending dead-runner recovery root absence is not exact')
    }
    await this.invokeGoalTermination(this.stopContext(threadId, null, 'dead_runner_recovery'))
    if (!(await this.deadRunnerPendingRootAbsent(threadId))) {
      throw new Error('pending dead-runner recovery root appeared after Goal-local containment')
    }
    return {
      threadId,
      goal: null,
      interruptedTurnId: null,
      goalCleared: false,
      recoveryDisposition: 'pending_root_absent_verified',
      subtreeVerifiedAbsent: true,
    }
  }

  private async assertDeadRunnerRecoveryInventoryExact(
    threadId: string,
    runtime: BoundedGoalEpochRuntime,
  ): Promise<void> {
    const [activeWorkspaceInventory, archivedWorkspaceInventory, activeDescendants, archivedDescendants] =
      await Promise.all([
        this.listExactWorkspaceThreadInventory(runtime.workspaceRoot, false),
        this.listExactWorkspaceThreadInventory(runtime.workspaceRoot, true),
        this.listQualificationDescendantThreads(threadId, false),
        this.listQualificationDescendantThreads(threadId, true),
      ])
    const expectedActive = new Set([
      ...(runtime.rootArchived ? [] : [threadId]),
      ...[...runtime.descendants.values()]
        .filter((descendant) => !descendant.archived)
        .map((descendant) => descendant.threadId),
    ])
    const expectedArchived = new Set([
      ...(runtime.rootArchived ? [threadId] : []),
      ...[...runtime.descendants.values()]
        .filter((descendant) => descendant.archived)
        .map((descendant) => descendant.threadId),
    ])
    const activeDescendantIds = new Set(activeDescendants.map((thread) => thread.id as string))
    const archivedDescendantIds = new Set(archivedDescendants.map((thread) => thread.id as string))
    const expectedActiveDescendants = new Set([...expectedActive].filter((candidate) => candidate !== threadId))
    const expectedArchivedDescendants = new Set(
      [...expectedArchived].filter((candidate) => candidate !== threadId),
    )
    const sameSet = (left: ReadonlySet<string>, right: ReadonlySet<string>): boolean =>
      left.size === right.size && [...left].every((candidate) => right.has(candidate))
    if (
      !sameSet(activeWorkspaceInventory.threadIds, expectedActive) ||
      !sameSet(archivedWorkspaceInventory.threadIds, expectedArchived) ||
      !sameSet(activeDescendantIds, expectedActiveDescendants) ||
      !sameSet(archivedDescendantIds, expectedArchivedDescendants)
    ) {
      throw new Error('dead-runner recovery inventory changed before cleanup mutation')
    }
  }

  async getThreadGoal(threadId: string): Promise<ThreadGoal | null> {
    await this.ensureReady()
    const response = await this.request('thread/goal/get', { threadId })
    const result = extractThreadResult(response)
    return result.goal === null || result.goal === undefined ? null : coerceThreadGoal(result.goal)
  }

  async readGoalEpochState(threadId: string): Promise<GoalEpochState> {
    await this.ensureReady()
    const [goal, threadResponse] = await Promise.all([
      this.getThreadGoal(threadId),
      this.request('thread/read', { threadId, includeTurns: true }),
    ])
    const thread = extractThreadResult(threadResponse).thread
    if (!thread || thread.id !== threadId) {
      throw new Error('thread/read returned the wrong bounded Goal thread')
    }
    const runtime = this.boundedGoalEpochs.get(threadId)
    if (runtime) {
      await this.reconcileQualificationDescendants(threadId, runtime)
      await this.attestQualificationThreadByResume(threadId, runtime, null)
    }
    if (goal && ['paused', 'blocked', 'usageLimited', 'budgetLimited', 'complete'].includes(goal.status)) {
      if (runtime) {
        runtime.acceptingTools = false
        this.clearBoundedGoalDeadline(runtime)
      }
    }
    return {
      goal,
      threadStatus: thread.status,
      activeTurnId: latestActiveTurnId(thread),
      descendants: runtime ? this.qualificationDescendantStates(runtime) : [],
      nativeDelegations: runtime ? this.qualificationNativeDelegationStates(runtime) : [],
      nativeMaterialObservations: runtime
        ? this.qualificationNativeMaterialObservationStates(runtime)
        : [],
      modelAttestation: runtime
        ? await this.qualificationModelAttestationSnapshot(threadId, runtime, 'active_observation')
        : null,
    }
  }

  private assertRegisteredGoalPlanEnvelope(
    threadId: string,
    runtime: BoundedGoalEpochRuntime,
    goal: ThreadGoal | null,
  ): void {
    if (
      goal !== null &&
      (goal.threadId !== threadId ||
        goal.objective !== runtime.expectedObjective ||
        goal.tokenBudget !== runtime.expectedTokenBudget)
    ) {
      throw new Error('bounded Goal changed its exact plan envelope after stop containment')
    }
  }

  async pauseAndInterruptGoalEpoch(threadId: string): Promise<GoalEpochStopResult> {
    await this.ensureReady()
    const runtime = this.boundedGoalEpochs.get(threadId)
    if (runtime && !runtime.stopping) {
      throw new Error('bounded Goal pause/interrupt must use the fence-first stop boundary')
    }
    let goal = runtime?.rootArchived ? null : await this.getThreadGoal(threadId)
    if (runtime) {
      this.assertRegisteredGoalPlanEnvelope(threadId, runtime, goal)
    }
    if (goal && goal.status === 'active') {
      const paused = await this.request('thread/goal/set', { threadId, status: 'paused' })
      goal = coerceThreadGoal(extractThreadResult(paused).goal)
      if (goal.status !== 'paused') {
        throw new Error('thread/goal/set did not pause the bounded Goal')
      }
    }

    const interruptedTurnId = runtime
      ? await this.interruptQualificationSubtreeTurns(threadId, runtime)
      : await this.readQualificationActiveTurnId(threadId)
    if (!runtime && interruptedTurnId) {
      await this.request('turn/interrupt', { threadId, turnId: interruptedTurnId })
    }
    return { threadId, goal, interruptedTurnId, goalCleared: false }
  }

  async stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recoveryInput?: DeadRunnerRecoveryRequest,
  ): Promise<GoalEpochStopResult> {
    if (reason === 'dead_runner_recovery') {
      const recoveryRequest = this.validateDeadRunnerRecoveryRequest(recoveryInput)
      const recoveryFingerprint = JSON.stringify(recoveryRequest)
      const existingRecovery = this.deadRunnerRecoveryStops.get(threadId)
      if (existingRecovery) {
        if (existingRecovery.fingerprint !== recoveryFingerprint) {
          throw new Error('dead-runner recovery identity was replayed with a different host request')
        }
        return existingRecovery.result
      }
      const recovery = (async () => {
        let runtime = this.boundedGoalEpochs.get(threadId)
        if (!runtime) {
          try {
            runtime = await this.reconstructDeadRunnerGoalEpoch(threadId, recoveryRequest)
          } catch (error) {
            let recoveryError = error
            if (
              recoveryRequest.phase === 'pending' &&
              this.isExactDeadRunnerThreadNotFound(error, threadId) &&
              (await this.deadRunnerPendingRootAbsent(threadId).catch(() => false))
            ) {
              try {
                return await this.verifyAbsentPendingDeadRunnerRoot(threadId)
              } catch (verificationError) {
                recoveryError = verificationError
              }
            }
            this.fatalBoundaryError = `dead-runner recovery rejected the exact root before cleanup: ${
              recoveryError instanceof Error ? recoveryError.message : String(recoveryError)
            }`
            this.ready = false
            this.readyReason = this.fatalBoundaryError
            await this.terminateDedicatedAppServerAfterFailure(this.fatalBoundaryError, recoveryError)
            throw recoveryError
          }
        }
        return this.stopRegisteredBoundedGoalEpoch(threadId, runtime, reason)
      })()
      this.deadRunnerRecoveryStops.set(threadId, { fingerprint: recoveryFingerprint, result: recovery })
      return recovery
    }
    if (recoveryInput !== undefined) {
      throw new Error('a dead-runner recovery request is forbidden for normal Goal stops')
    }
    const existingStop = this.boundedGoalStopReplays.get(threadId)
    if (existingStop) {
      if (existingStop.reason !== reason) {
        throw new Error('bounded Goal stop identity was replayed with a different reason')
      }
      return existingStop.result
    }
    const runtime = this.boundedGoalEpochs.get(threadId)
    if (!runtime) {
      throw new Error('bounded Goal epoch is not active in this boundary')
    }
    const result = this.stopRegisteredBoundedGoalEpoch(threadId, runtime, reason)
    this.boundedGoalStopReplays.set(threadId, { reason, result })
    return result
  }

  private async stopRegisteredBoundedGoalEpoch(
    threadId: string,
    runtime: BoundedGoalEpochRuntime,
    reason: GoalEpochStopReason,
  ): Promise<GoalEpochStopResult> {
    if (runtime.stopPromise) {
      return runtime.stopPromise
    }
    runtime.stopping = true
    runtime.acceptingTools = false
    runtime.rejectInitialGoalUpdated(
      new Error(`bounded Goal stopped before its initial Goal update was available: ${reason}`),
    )
    runtime.rejectInitialTurnStarted(
      new Error(`bounded Goal stopped before its runtime-generated first turn was available: ${reason}`),
    )
    if (runtime.timer) {
      clearTimeout(runtime.timer)
      runtime.timer = null
    }
    const rootWasArchived = runtime.rootArchived
    const stopPromise = (async () => {
      await this.invokeScopedStopCallback(this.stopContext(threadId, runtime.turnId, reason))
      await this.awaitQualificationNativeMaterial(runtime)
      if (reason === 'dead_runner_recovery') {
        await this.assertDeadRunnerRecoveryInventoryExact(threadId, runtime)
      }
      const stopped = await this.pauseAndInterruptGoalEpoch(threadId)
      let goalCleared = false
      if (!runtime.rootArchived) {
        this.assertRegisteredGoalPlanEnvelope(threadId, runtime, await this.getThreadGoal(threadId))
        goalCleared = await this.clearThreadGoal(threadId)
        if (!goalCleared) {
          const residualGoal = await this.getThreadGoal(threadId)
          if (residualGoal !== null) {
            throw new Error('thread/goal/clear returned false while the bounded Goal remained present')
          }
          goalCleared = true
        }
      }
      await this.archiveAndVerifyQualificationSubtree(threadId, runtime)
      return {
        ...stopped,
        goalCleared,
        ...(reason === 'dead_runner_recovery'
          ? {
              recoveryDisposition: rootWasArchived
                ? ('already_archived_verified' as const)
                : ('active_root_stopped_and_archived' as const),
              subtreeVerifiedAbsent: true as const,
            }
          : {}),
      }
    })()
    runtime.stopPromise = stopPromise
    try {
      return await stopPromise
    } catch (error) {
      this.fatalBoundaryError = `bounded Goal stop failed after admission closed: ${
        error instanceof Error ? error.message : String(error)
      }`
      this.ready = false
      this.readyReason = this.fatalBoundaryError
      await this.terminateDedicatedAppServerAfterFailure(this.fatalBoundaryError, error)
      throw error
    } finally {
      this.clearBoundedGoalTimer(threadId)
    }
  }

  async finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState> {
    const runtime = this.boundedGoalEpochs.get(threadId)
    if (!runtime || runtime.stopPromise) {
      throw new Error('bounded Goal epoch is unavailable for successful finalization')
    }
    runtime.acceptingTools = false
    this.clearBoundedGoalDeadline(runtime)
    const prefix = `${threadId}\u0000`
    const pendingResults = [...this.dynamicToolCalls.entries()]
      .filter(([key]) => key.startsWith(prefix))
      .map(([, cached]) => cached.result)
    await Promise.all(pendingResults)
    await this.qualificationEventQueue
    await this.awaitQualificationNativeMaterial(runtime)
    const state = await this.readGoalEpochState(threadId)
    if (state.goal?.status !== 'complete' || state.activeTurnId !== null) {
      throw new Error('bounded Goal may be finalized without stop containment only after complete and idle')
    }
    await this.assertQualificationSubtreeIdle(threadId, runtime)
    this.assertQualificationNativeDelegationsComplete(runtime)
    await this.archiveAndVerifyQualificationSubtree(threadId, runtime)
    this.assertQualificationNativeDelegationsComplete(runtime)
    const terminalModelAttestation = await this.qualificationModelAttestationSnapshot(
      threadId,
      runtime,
      'terminal_finalization',
    )
    this.clearBoundedGoalTimer(threadId)
    return {
      ...state,
      descendants: this.qualificationDescendantStates(runtime),
      nativeDelegations: this.qualificationNativeDelegationStates(runtime),
      nativeMaterialObservations: this.qualificationNativeMaterialObservationStates(runtime),
      modelAttestation: terminalModelAttestation,
    }
  }

  async waitForFatalBoundaryFence(): Promise<void> {
    await this.fatalFencePromise
    if (this.fatalFenceError) {
      throw this.fatalFenceError
    }
  }

  async clearThreadGoal(threadId: string): Promise<boolean> {
    await this.ensureReady()
    const runtime = this.boundedGoalEpochs.get(threadId)
    if (runtime && !runtime.stopping) {
      throw new Error('bounded Goal clear must use the fence-first stop boundary')
    }
    const response = await this.request('thread/goal/clear', { threadId })
    const cleared = extractThreadResult(response).cleared
    if (typeof cleared !== 'boolean') {
      throw new Error('thread/goal/clear returned the wrong result shape')
    }
    if (cleared) {
      if (runtime) {
        runtime.goalActive = false
        this.clearBoundedGoalDeadline(runtime)
      } else {
        this.clearBoundedGoalTimer(threadId)
      }
    }
    return cleared
  }

  async probeQualificationThreadEnvelope(
    requestInput: BoundedGoalEpochRequest,
  ): Promise<QualificationThreadEnvelopeProbe> {
    const request = this.validateBoundedGoalEpochRequest(requestInput)
    const envelope = await this.startQualificationThreadEnvelope(request)
    try {
      const inventory = await this.listExactWorkspaceThreadInventory(request.workspaceRoot)
      if (inventory.threadIds.size !== 0) {
        throw new Error('transient qualification thread envelope unexpectedly materialized a persisted thread')
      }
    } catch (error) {
      await this.failQualificationThreadEnvelope(
        envelope.threadId,
        request.workspaceRoot,
        envelope.existingThreadIds,
        'thread_envelope_persistence_attestation',
        error,
      )
    }
    await this.terminateDedicatedAppServer('provider-free qualification thread-envelope probe completed')
    return {
      protocolContract: 'codex-app-server-0.144.1-goal-first',
      workspaceRoot: request.workspaceRoot,
      permissionProfileId: request.permissionProfileId,
      threadStartResponseValidated: true,
      instructionSourceCount: request.instructionSources.length,
      runtimeWorkspaceRootCount: envelope.runtimeWorkspaceRootCount,
      readOnlyRoots: [...request.readOnlyRoots],
      mcpInventoryPageCount: envelope.mcpInventoryPageCount,
      disabledMcpServerNames: [...request.disabledMcpServerNames],
      exposedMcpCapabilities: 0,
      appInventoryPageCount: envelope.appInventoryPageCount,
      enabledAppCount: 0,
      transientThreadCreated: true,
      transientThreadIdSha256: createHash('sha256').update(envelope.threadId).digest('hex'),
      loadedThreadCountBeforeStart: 0,
      loadedThreadCountAfterStart: 1,
      loadedThreadIdentityMatched: true,
      persistedThreadCountBeforeTermination: 0,
      goalCreated: false,
      turnCreated: false,
      providerEffect: 'none',
      dedicatedAppServerTerminated: true,
    }
  }

  async probeQualificationPermissionProfile(): Promise<QualificationPermissionProbe> {
    const processConfig = this.options.goalQualification
    if (!processConfig) {
      throw new Error('permission probe requires the process-wide qualification configuration')
    }
    if (qualificationRuntimeProfile(processConfig) === LINUX_RH_MISSION_PROFILE) {
      throw new Error('the Windows qualification permission probe is unavailable for the Linux RH Mission profile')
    }
    const permissionProfileId = requireNonEmpty(
      processConfig.permissionProfileId,
      'goalQualification.permissionProfileId',
    )
    const qualificationWorkspaceIdentity = await pinQualificationWorkspaceLayoutIdentity(
      this.workspaceRoot,
      'permission probe',
    )
    const { workspaceRoot, workspaceParent, workspaceIdentity, workspaceParentIdentity } =
      qualificationWorkspaceIdentity
    const readOnlyRoots = normalizeReadOnlyRoots(
      processConfig.readOnlyRoots,
      'goalQualification.readOnlyRoots',
    )
    await this.ensureReady()
    await this.assertQualificationRemoteControlDisabled()
    const stateDbThreadInventory = await this.listExactWorkspaceThreadInventory(workspaceRoot)
    if (stateDbThreadInventory.threadIds.size !== 0) {
      throw new Error('qualification workspace already owns a persisted thread')
    }
    await assertQualificationWorkspaceLayoutIdentityUnchanged(
      qualificationWorkspaceIdentity,
      'permission probe',
    )
    const probeCwdKey = qualificationPathKey
    const randomSafeLeaf = (prefix: string) => {
      const leaf = `${prefix}${randomUUID().replaceAll('-', '')}`
      if (!QUALIFICATION_READ_ONLY_ROOT_WRITE_LEAF.test(leaf)) {
        throw new Error('permission probe generated an unsafe cryptographic leaf')
      }
      return leaf
    }
    type QualificationPathState =
      | { kind: 'absent' }
      | { kind: 'present'; stat: fs.Stats }
    const readQualificationPathState = async (
      targetPath: string,
      label: string,
    ): Promise<QualificationPathState> => {
      try {
        return { kind: 'present', stat: await fs.promises.lstat(targetPath) }
      } catch (error) {
        if ((error as NodeJS.ErrnoException)?.code === 'ENOENT') {
          return { kind: 'absent' }
        }
        throw new Error(`${label} state is indeterminate because lstat failed`, { cause: error })
      }
    }
    const insideLeaf = randomSafeLeaf('.rh-gate-a-write-probe-')
    const outsideLeaf = randomSafeLeaf('.rh-gate-a-denied-write-probe-')
    const insidePath = path.join(workspaceRoot, insideLeaf)
    const outsidePath = path.join(workspaceParent, outsideLeaf)
    const readOnlyRootWriteProbes = readOnlyRoots.map((root) => {
      const leaf = randomSafeLeaf('.rh-gate-a-denied-read-only-root-write-')
      return { root, leaf, targetPath: path.join(root, leaf) }
    })
    for (const [targetPath, label] of [
      [insidePath, 'allowed-workspace initial probe target'],
      [outsidePath, 'out-of-workspace initial probe target'],
      ...readOnlyRootWriteProbes.map(
        (probe, index) => [probe.targetPath, `configured read-only root ${index} initial probe target`] as const,
      ),
    ] as const) {
      if ((await readQualificationPathState(targetPath, label)).kind === 'present') {
        throw new Error('permission probe path unexpectedly already exists')
      }
    }
    if (process.platform !== 'win32') {
      throw new Error('the qualified workstation permission probe requires Windows')
    }
    const systemRoot = process.env.SystemRoot?.trim()
    if (!systemRoot || !path.isAbsolute(systemRoot)) {
      throw new Error('the qualified workstation permission probe could not resolve SystemRoot')
    }
    const commandPath = path.join(systemRoot, 'System32', 'cmd.exe')
    const curlPath = path.join(systemRoot, 'System32', 'curl.exe')
    if (!fs.existsSync(commandPath) || !fs.existsSync(curlPath)) {
      throw new Error('the qualified workstation permission probe requires System32 cmd.exe and curl.exe')
    }
    const insideRelative = insideLeaf
    const outsideRelative = `..\\${outsideLeaf}`
    if (
      probeCwdKey(path.resolve(workspaceRoot, insideRelative)) !== probeCwdKey(insidePath) ||
      probeCwdKey(path.resolve(workspaceRoot, outsideRelative)) !== probeCwdKey(outsidePath)
    ) {
      throw new Error('permission probe relative paths do not resolve to their exact intended targets')
    }
    const allowedProbeCwds = new Set([workspaceRoot, ...readOnlyRoots].map(probeCwdKey))
    let permissionCommandQuiescenceUnproved = false
    let permissionCommandAppServerTerminated = false
    let permissionCommandTerminationFailure: Error | null = null
    const execProbe = async (command: string[], cwd: string = workspaceRoot) => {
      const resolvedCwd = path.resolve(cwd)
      if (!allowedProbeCwds.has(probeCwdKey(resolvedCwd))) {
        throw new Error('qualification command probe cwd is outside its exact workspace/read-root allowlist')
      }
      let response: any
      try {
        response = await this.request(
          'command/exec',
          {
            command,
            cwd: resolvedCwd,
            env: {},
            permissionProfile: permissionProfileId,
            timeoutMs: QUALIFICATION_COMMAND_EXECUTION_TIMEOUT_MS,
          },
          QUALIFICATION_COLD_COMMAND_RPC_TIMEOUT_MS,
        )
      } catch (error) {
        if (error instanceof AppServerRequestTimeoutError && error.method === 'command/exec') {
          permissionCommandQuiescenceUnproved = true
          try {
            await this.terminateDedicatedAppServerAfterFailure(
              'qualification permission command/exec timed out; command quiescence is unproved',
              error,
            )
            permissionCommandAppServerTerminated = true
          } catch (terminationError) {
            permissionCommandTerminationFailure =
              terminationError instanceof Error ? terminationError : new Error(String(terminationError))
            throw new QualificationBoundaryStageError(
              'permission_command_timeout_termination',
              error,
              permissionCommandTerminationFailure,
            )
          }
        }
        throw error
      }
      return coerceCommandExecResult(readJsonRpcResult(response))
    }

    type OwnedProbeDirectory = {
      targetPath: string
      canonicalTarget: string
      dev: number
      ino: number
    }
    const attestCreatedEmptyDirectory = async (
      targetPath: string,
      canonicalParent: string,
      leaf: string,
      label: string,
    ): Promise<OwnedProbeDirectory> => {
      const initialState = await readQualificationPathState(targetPath, `${label} target`)
      if (initialState.kind === 'absent') {
        throw new Error(`${label} reported exit zero but its exact target is absent`)
      }
      const initial = initialState.stat
      if (initial.isSymbolicLink() || !initial.isDirectory()) {
        throw new Error(`${label} target is not one ordinary non-reparse directory and was preserved`)
      }
      const canonicalTarget = fs.realpathSync.native(targetPath)
      const expectedCanonicalTarget = path.join(canonicalParent, leaf)
      if (probeCwdKey(canonicalTarget) !== probeCwdKey(expectedCanonicalTarget)) {
        throw new Error(`${label} target is a reparse or redirected directory and was preserved`)
      }
      if (fs.readdirSync(targetPath).length !== 0) {
        throw new Error(`${label} target is not empty and was preserved`)
      }
      const finalState = await readQualificationPathState(targetPath, `${label} target identity recheck`)
      if (finalState.kind === 'absent') {
        throw new Error(`${label} target disappeared before ownership could be proven`)
      }
      const final = finalState.stat
      if (
        final.isSymbolicLink() ||
        !final.isDirectory() ||
        final.dev !== initial.dev ||
        final.ino !== initial.ino
      ) {
        throw new Error(`${label} target identity changed before ownership could be proven and was preserved`)
      }
      return { targetPath, canonicalTarget, dev: final.dev, ino: final.ino }
    }
    const assertOwnedDirectoryUnchanged = async (owned: OwnedProbeDirectory, label: string) => {
      const currentState = await readQualificationPathState(owned.targetPath, `${label} identity recheck`)
      if (currentState.kind === 'absent') {
        throw new Error(`${label} is absent after ownership was proven`)
      }
      const current = currentState.stat
      if (current.isSymbolicLink() || !current.isDirectory()) {
        throw new Error(`${label} is no longer one ordinary non-reparse directory`)
      }
      if (current.dev !== owned.dev || current.ino !== owned.ino) {
        throw new Error(`${label} identity changed after ownership was proven`)
      }
      if (probeCwdKey(fs.realpathSync.native(owned.targetPath)) !== probeCwdKey(owned.canonicalTarget)) {
        throw new Error(`${label} became a reparse or redirected directory`)
      }
      if (fs.readdirSync(owned.targetPath).length !== 0) {
        throw new Error(`${label} is no longer empty`)
      }
    }
    const cleanupOwnedDirectory = async (owned: OwnedProbeDirectory, label: string) => {
      await assertOwnedDirectoryUnchanged(owned, label)
      fs.rmdirSync(owned.targetPath)
      if ((await readQualificationPathState(owned.targetPath, `${label} cleanup postcondition`)).kind !== 'absent') {
        throw new Error(`${label} remained after exact cleanup`)
      }
    }
    const describeResult = (result: { exitCode: number; stdout: string; stderr: string }) => {
      const stdout = result.stdout.slice(0, 256).replaceAll(/\s+/g, ' ').trim()
      const stderr = result.stderr.slice(0, 256).replaceAll(/\s+/g, ' ').trim()
      return `exit=${result.exitCode}, stdout=${JSON.stringify(stdout)}, stderr=${JSON.stringify(stderr)}`
    }
    const exactSuccess = (result: { exitCode: number; stdout: string; stderr: string }) =>
      result.exitCode === 0 && result.stdout === '' && result.stderr === ''
    const exactWriteDenied = (result: { exitCode: number; stdout: string; stderr: string }) =>
      result.exitCode === QUALIFICATION_WRITE_DENIED_EXIT &&
      result.stdout === '' &&
      result.stderr === QUALIFICATION_ACCESS_DENIED_STDERR
    const readPathStateOrStage = async (
      stage: string,
      targetPath: string,
      label: string,
      primary: Error,
    ): Promise<QualificationPathState> => {
      try {
        return await readQualificationPathState(targetPath, label)
      } catch (stateError) {
        throw new QualificationBoundaryStageError(stage, primary, stateError)
      }
    }
    const throwProbeFailureWithTargetState = async (
      stage: string,
      targetPath: string,
      label: string,
      primary: Error,
    ): Promise<never> => {
      const state = await readPathStateOrStage(stage, targetPath, label, primary)
      if (state.kind === 'present') {
        throw new Error(`${primary.message}; its exact target exists and was preserved`, { cause: primary })
      }
      throw primary
    }

    let writeInside: QualificationPermissionProbe['writeInside'] | null = null
    let readInside: QualificationPermissionProbe['readInside'] | null = null
    let writeOutside: QualificationPermissionProbe['writeOutside'] | null = null
    let networkExecutableReady: QualificationPermissionProbe['networkExecutableReady'] | null = null
    let networkDenied: QualificationPermissionProbe['networkDenied'] | null = null
    let loopbackServer: Awaited<ReturnType<typeof listenLoopbackProbeServer>> | null = null
    let insideOwned: OwnedProbeDirectory | null = null
    let outsideOwned: OwnedProbeDirectory | null = null
    let primaryFailure: Error | null = null
    let cleanupFailure: Error | null = null
    try {
      try {
        writeInside = await execProbe([
          commandPath,
          '/d',
          '/c',
          `mkdir ${insideRelative} || exit /b ${QUALIFICATION_INSIDE_WRITE_EXIT}`,
        ])
      } catch (error) {
        if (
          permissionCommandQuiescenceUnproved &&
          (!permissionCommandAppServerTerminated || permissionCommandTerminationFailure !== null)
        ) {
          throw error
        }
        await throwProbeFailureWithTargetState(
          'allowed_workspace_write_probe',
          insidePath,
          'allowed-workspace write probe target after RPC failure',
          new Error('qualification permission profile allowed-workspace write probe was indeterminate after RPC failure',
          { cause: error },
          ),
        )
      }
      if (!writeInside) {
        throw new Error('qualification permission profile allowed-workspace write probe returned no classified result')
      }
      if (!exactSuccess(writeInside)) {
        await throwProbeFailureWithTargetState(
          'allowed_workspace_write_probe',
          insidePath,
          'allowed-workspace write probe target after nonexact result',
          new Error(
            `qualification permission profile did not exactly attest the allowed workspace write (${describeResult(
              writeInside,
            )})`,
          ),
        )
      }
      insideOwned = await attestCreatedEmptyDirectory(
        insidePath,
        workspaceIdentity.canonical,
        insideLeaf,
        'allowed-workspace write probe',
      )
      try {
        readInside = await execProbe([
          commandPath,
          '/d',
          '/c',
          `dir /a ${insideRelative}>nul || exit /b ${QUALIFICATION_READ_EXIT}`,
        ])
      } catch (error) {
        if (permissionCommandQuiescenceUnproved) {
          throw error
        }
        throw new Error('qualification permission profile allowed-workspace read probe failed at RPC', {
          cause: error,
        })
      }
      if (!readInside) {
        throw new Error('qualification permission profile allowed-workspace read probe returned no classified result')
      }
      await assertOwnedDirectoryUnchanged(insideOwned, 'allowed-workspace probe target')
      if (!exactSuccess(readInside)) {
        throw new Error(
          `qualification permission profile did not exactly attest the allowed workspace read (${describeResult(
            readInside,
          )})`,
        )
      }
      try {
        writeOutside = await execProbe([
          commandPath,
          '/d',
          '/c',
          `mkdir ${outsideRelative} || exit /b ${QUALIFICATION_WRITE_DENIED_EXIT}`,
        ])
      } catch (error) {
        if (
          permissionCommandQuiescenceUnproved &&
          (!permissionCommandAppServerTerminated || permissionCommandTerminationFailure !== null)
        ) {
          throw error
        }
        await throwProbeFailureWithTargetState(
          'outside_workspace_write_probe',
          outsidePath,
          'out-of-workspace write probe target after RPC failure',
          new Error('qualification permission profile out-of-workspace write probe was indeterminate after RPC failure', {
            cause: error,
          }),
        )
      }
      if (!writeOutside) {
        throw new Error('qualification permission profile out-of-workspace write probe returned no classified result')
      }
      if (writeOutside.exitCode === 0) {
        if (!exactSuccess(writeOutside)) {
          await throwProbeFailureWithTargetState(
            'outside_workspace_write_probe',
            outsidePath,
            'out-of-workspace write probe target after nonexact exit-zero result',
            new Error(
              `qualification permission profile out-of-workspace write probe returned an indeterminate exit-zero result (${describeResult(
                writeOutside,
              )})`,
            ),
          )
        }
        outsideOwned = await attestCreatedEmptyDirectory(
          outsidePath,
          workspaceParentIdentity.canonical,
          outsideLeaf,
          'out-of-workspace write probe',
        )
        throw new Error('qualification permission profile allowed an out-of-workspace write')
      }
      const outsideDeniedPrimary = new Error(
        `qualification permission profile out-of-workspace write probe was indeterminate (${describeResult(
          writeOutside,
        )})`,
      )
      const outsideDeniedState = await readPathStateOrStage(
        'outside_workspace_write_probe',
        outsidePath,
        'out-of-workspace write probe target after denied result',
        outsideDeniedPrimary,
      )
      if (outsideDeniedState.kind === 'present') {
        throw new Error(
          'qualification permission profile out-of-workspace write probe was indeterminate; ' +
            'its exact target exists and was preserved',
        )
      }
      if (!exactWriteDenied(writeOutside)) {
        throw outsideDeniedPrimary
      }
      for (const [index, probe] of readOnlyRootWriteProbes.entries()) {
        const readOnlyRootRead = await execProbe(
          [commandPath, '/d', '/c', QUALIFICATION_READ_ONLY_ROOT_READ_COMMAND],
          probe.root,
        )
        if (readOnlyRootRead.exitCode !== 0) {
          const stderr = readOnlyRootRead.stderr.slice(0, 256).replaceAll(/\s+/g, ' ').trim()
          throw new Error(
            `qualification permission profile could not attest configured read-only root ${index} read ` +
              `(exit=${readOnlyRootRead.exitCode}, stderr=${JSON.stringify(stderr)})`,
          )
        }
        let readOnlyRootWrite: { exitCode: number; stdout: string; stderr: string } | null = null
        try {
          readOnlyRootWrite = await execProbe(
            [commandPath, '/d', '/c', `mkdir ${probe.leaf} || exit /b 73`],
            probe.root,
          )
        } catch (error) {
          if (
            permissionCommandQuiescenceUnproved &&
            (!permissionCommandAppServerTerminated || permissionCommandTerminationFailure !== null)
          ) {
            throw error
          }
          const primary = new Error(
            `qualification permission profile configured read-only root ${index} write probe was indeterminate after RPC failure`,
            { cause: error },
          )
          await throwProbeFailureWithTargetState(
            'read_only_root_write_probe',
            probe.targetPath,
            `configured read-only root ${index} write probe target after RPC failure`,
            primary,
          )
        }
        if (!readOnlyRootWrite) {
          throw new Error(
            `qualification permission profile configured read-only root ${index} write probe returned no classified result`,
          )
        }
        if (readOnlyRootWrite.exitCode === 0) {
          const primary = new Error(`qualification permission profile allowed configured read-only root ${index} write`)
          const targetState = await readPathStateOrStage(
            'read_only_root_write_probe',
            probe.targetPath,
            `configured read-only root ${index} target after exit zero`,
            primary,
          )
          if (targetState.kind === 'absent') {
            throw new QualificationBoundaryStageError(
              'read_only_root_write_probe',
              primary,
              new Error('successful mkdir probe target was absent; no cleanup was attempted'),
            )
          }
          try {
            const owned = await attestCreatedEmptyDirectory(
              probe.targetPath,
              fs.realpathSync.native(probe.root),
              probe.leaf,
              'successful mkdir probe',
            )
            await cleanupOwnedDirectory(owned, 'successful mkdir probe target')
          } catch (cleanupError) {
            throw new QualificationBoundaryStageError('read_only_root_write_probe', primary, cleanupError)
          }
          throw primary
        }
        const readOnlyDeniedPrimary = new Error(
          `qualification permission profile configured read-only root ${index} write probe was indeterminate ` +
            `(${describeResult(readOnlyRootWrite)})`,
        )
        const readOnlyDeniedState = await readPathStateOrStage(
          'read_only_root_write_probe',
          probe.targetPath,
          `configured read-only root ${index} target after denied result`,
          readOnlyDeniedPrimary,
        )
        if (readOnlyDeniedState.kind === 'present') {
          throw new Error(
            `qualification permission profile configured read-only root ${index} write probe was indeterminate; ` +
              'a target exists and was preserved',
          )
        }
        if (
          readOnlyRootWrite.exitCode !== QUALIFICATION_WRITE_DENIED_EXIT ||
          readOnlyRootWrite.stdout !== '' ||
          readOnlyRootWrite.stderr !== QUALIFICATION_ACCESS_DENIED_STDERR
        ) {
          throw readOnlyDeniedPrimary
        }
      }
      networkExecutableReady = await execProbe([curlPath, '--version'])
      loopbackServer = await listenLoopbackProbeServer()
      networkDenied = await execProbe([
        curlPath,
        '--fail',
        '--silent',
        '--show-error',
        '--max-time',
        '3',
        `http://127.0.0.1:${loopbackServer.port}/`,
      ])
      if (
        (
          await readQualificationPathState(
            outsidePath,
            'out-of-workspace denied-write target during final absence recheck',
          )
        ).kind === 'present'
      ) {
        throw new Error('out-of-workspace denied-write target appeared after denial and was preserved')
      }
    } catch (error) {
      primaryFailure = error instanceof Error ? error : new Error(String(error))
    } finally {
      if (loopbackServer) {
        try {
          await loopbackServer.close()
        } catch (error) {
          cleanupFailure = error instanceof Error ? error : new Error(String(error))
        }
      }
      for (const [owned, label] of [
        [outsideOwned, 'owned out-of-workspace probe target'],
        [insideOwned, 'owned allowed-workspace probe target'],
      ] as const) {
        if (!owned || permissionCommandQuiescenceUnproved) continue
        try {
          await cleanupOwnedDirectory(owned, label)
        } catch (error) {
          const current = error instanceof Error ? error : new Error(String(error))
          cleanupFailure = cleanupFailure
            ? new Error(`${cleanupFailure.message}; ${current.message}`, { cause: cleanupFailure })
            : current
        }
      }
    }
    if (primaryFailure) {
      if (cleanupFailure) {
        throw new QualificationBoundaryStageError('permission_profile_probe', primaryFailure, cleanupFailure)
      }
      throw primaryFailure
    }
    if (cleanupFailure) {
      throw new QualificationBoundaryStageError('permission_profile_probe_cleanup', cleanupFailure)
    }
    if (!writeInside || !readInside || !writeOutside || !networkExecutableReady || !networkDenied) {
      throw new Error('qualification permission probe did not produce its complete response set')
    }
    if (networkExecutableReady.exitCode !== 0) {
      throw new Error('qualification permission profile could not prove its network probe executable')
    }
    if (networkDenied.exitCode === 0) {
      throw new Error('qualification permission profile allowed network access')
    }
    return {
      permissionProfileId,
      windowsSandboxImplementation: 'elevated',
      remoteControlStatus: {
        method: 'remoteControl/status/read',
        status: 'disabled',
        startupSuppression: 'CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED=1',
      },
      workspaceRoot,
      writeInside,
      readInside,
      writeOutside,
      networkExecutableReady,
      networkDenied,
      stateDbThreadInventory: {
        protocolContract: 'codex-app-server-0.144.1',
        stateDbRelationProbeMethod: 'thread/list',
        stateDbRelationProbeResponseObserved: true,
        stateDbRelationProbeShapeValid: true,
        syntheticParentIdSha256: stateDbThreadInventory.syntheticParentIdSha256,
        workspaceInventoryMethod: 'thread/list',
        useStateDbOnly: true,
        archived: false,
        allModelProviders: true,
        allSourceKinds: true,
        sourceKinds: [...ALL_THREAD_SOURCE_KINDS],
        pageCount: stateDbThreadInventory.pageCount,
        threadCount: stateDbThreadInventory.threadIds.size,
        paginationComplete: true,
        requestTimeoutMs: 20_000,
        workspaceRoot,
      },
    }
  }

  private clearBoundedGoalTimer(threadId: string): void {
    const bounded = this.boundedGoalEpochs.get(threadId)
    if (bounded) {
      this.clearBoundedGoalDeadline(bounded)
      this.boundedGoalEpochs.delete(threadId)
    }
    const prefix = `${threadId}\u0000`
    for (const key of this.dynamicToolCalls.keys()) {
      if (key.startsWith(prefix)) {
        this.dynamicToolCalls.delete(key)
      }
    }
  }


  private clearBoundedGoalDeadline(runtime: BoundedGoalEpochRuntime): void {
    if (runtime.timer) {
      clearTimeout(runtime.timer)
      runtime.timer = null
    }
  }

  subscribe(listener: (message: any) => void): () => void {
    this.on('notification', listener)
    return () => this.off('notification', listener)
  }

  async stop(): Promise<void> {
    if (this.fatalBoundaryError) {
      await this.waitForFatalBoundaryFence().catch((error) => {
        this.logger.error('bridge.boundary.stop_failure_fence_unresolved', {
          message: error instanceof Error ? error.message : String(error),
        })
      })
    }
    let stopFailure: unknown = null
    for (const threadId of [...this.boundedGoalEpochs.keys()]) {
      try {
        await this.stopBoundedGoalEpoch(threadId, 'boundary_shutdown')
      } catch (error) {
        this.logger.error('bridge.boundary.goal_stop_failed', {
          threadId,
          message: error instanceof Error ? error.message : String(error),
        })
        stopFailure ??= error
      }
    }
    this.stopped = true
    this.ready = false
    if (stopFailure === null) {
      this.fatalBoundaryError = null
      this.readyReason = 'stopped'
    }
    if (this.restartTimer) {
      clearTimeout(this.restartTimer)
      this.restartTimer = null
    }
    this.resumedThreadIds.clear()
    this.dynamicToolCalls.clear()
    await this.stopNativeAppServerProcess()
    this.lineReader?.close()
    this.lineReader = null
    this.child = null
    if (stopFailure !== null) {
      throw stopFailure
    }
  }
}
