import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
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

export type ThreadGoalStatus =
  | 'active'
  | 'paused'
  | 'blocked'
  | 'usageLimited'
  | 'budgetLimited'
  | 'complete'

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

/** Process-wide policy inherited by the root Goal and its native children. */
export type GoalProcessConfig = {
  permissionProfileId: string
  maxConcurrentSubagents: number
  disabledMcpServerNames: readonly string[]
  expectedModelProvider: 'openai'
  expectedModel: string
  reasoningEffort: string
  readOnlyRoots?: readonly string[]
}

export type GoalEpochInstructionHierarchy = Readonly<{
  authorityRoot: string
  targetPath: string
  instructionFileName?: string
}>

export type BoundedGoalEpochRequest = {
  objective: string
  developerInstructions: string
  instructionHierarchy?: GoalEpochInstructionHierarchy
  tokenBudget: number
  wallClockMs: number
  dynamicTools: readonly DynamicToolSpec[]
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

export type DynamicToolCallResult = {
  success: boolean
  contentItems: readonly { type: 'inputText'; text: string }[]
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

export type GoalEpochNativeMaterialObservation = Readonly<{
  /** Opaque custody idempotency key; not an attestation or completion witness. */
  observationId: string
  materialKind: 'assignment' | 'output'
  content: string
  rootThreadId: string
  childThreadId: string
}>

export type GoalEpochState = {
  goal: ThreadGoal | null
  threadStatus: unknown
  activeTurnId: string | null
  descendants: readonly GoalEpochDescendantState[]
  nativeMaterialObservations: readonly GoalEpochNativeMaterialObservation[]
}

export type GoalEpochStopReason =
  | 'wall_clock_deadline'
  | 'usage_limited'
  | 'budget_limited'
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
  expectedTokenBudget: number
}>

export type GoalEpochMaterializedIdentity = Readonly<{
  threadId: string
  workspaceRoot: string
}>

export interface CodexGoalEpochBoundary {
  startBoundedGoalEpoch(request: BoundedGoalEpochRequest): Promise<BoundedGoalEpochIdentity>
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
}

export type CodexAppServerBoundaryOptions = {
  restartOnUnexpectedExit?: boolean
  goalPolicy?: GoalProcessConfig
  dynamicToolHandler?: (call: DynamicToolCall) => Promise<DynamicToolCallResult>
  onGoalTermination?: (context: GoalEpochStopContext) => Promise<void>
  onMissionFence?: (context: GoalEpochStopContext) => Promise<void>
  onNativeMaterialObserved?: (observation: GoalEpochNativeMaterialObservation) => Promise<void>
  onGoalEpochIdentityMaterialized?: (identity: GoalEpochMaterializedIdentity) => Promise<void>
}

type ResolvedInstructionSource = Readonly<{ path: string; content: string }>

type ValidatedBoundedGoalEpochRequest = {
  objective: string
  developerInstructions: string
  readOnlyRoots: readonly string[]
  tokenBudget: number
  wallClockMs: number
  maxConcurrentSubagents: number
  disabledMcpServerNames: readonly string[]
  permissionProfileId: string
  expectedModelProvider: 'openai'
  expectedModel: string
  reasoningEffort: string
  dynamicTools: readonly DynamicToolSpec[]
  workspaceRoot: string
}

type DescendantRuntime = {
  threadId: string
  parentThreadId: string
  depth: number
  activeTurnId: string | null
  status: GoalEpochDescendantStatus
}

type GoalRuntime = {
  threadId: string
  workspaceRoot: string
  expectedObjective: string
  expectedTokenBudget: number
  maxConcurrentSubagents: number
  goal: ThreadGoal | null
  threadStatus: unknown
  activeTurnId: string | null
  timer: NodeJS.Timeout | null
  deadlineAt: string
  toolNames: ReadonlySet<string>
  acceptingTools: boolean
  stopping: boolean
  stopPromise: Promise<GoalEpochStopResult> | null
  firstTurn: Promise<string>
  resolveFirstTurn: (turnId: string) => void
  rejectFirstTurn: (error: Error) => void
  descendants: Map<string, DescendantRuntime>
  materials: Map<string, GoalEpochNativeMaterialObservation>
  pendingMaterials: Map<string, Promise<void>>
}

type CachedDynamicToolCall = {
  fingerprint: string
  result: Promise<DynamicToolCallResult>
}

type ThreadBinding = {
  rootThreadId: string
  runtime: GoalRuntime
  descendant: DescendantRuntime | null
}

type CodexCliInvocation = {
  executable: string
  prefixArgs: readonly string[]
  shell: boolean
}

const REMOTE_CONTROL_DISABLED_ENV_VAR = 'CODEX_INTERNAL_APP_SERVER_REMOTE_CONTROL_DISABLED'
const GOAL_OBJECTIVE_MAX_CHARS = 4_000
const GOAL_WALL_CLOCK_MIN_MS = 1_000
const GOAL_WALL_CLOCK_MAX_MS = 7 * 24 * 60 * 60 * 1_000
const MAX_CONCURRENT_SUBAGENTS = 16
const MAX_DYNAMIC_TOOLS = 8
const MAX_DYNAMIC_TOOL_RESULT_UTF8_BYTES = 4 * 1024 * 1024
const CALLBACK_TIMEOUT_MS = 20_000
const FIRST_TURN_TIMEOUT_MS = 20_000
const MCP_SERVER_NAME = /^[A-Za-z0-9_.-]+$/
const DYNAMIC_TOOL_NAME = /^[A-Za-z0-9_-]+$/
const PERMISSION_PROFILE_ID = /^[A-Za-z0-9_.-]+$/
const DISABLED_FEATURES = [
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

function requireNonEmpty(value: unknown, field: string): string {
  if (typeof value !== 'string' || !value.trim()) {
    throw new Error(field + ' must be a non-empty string')
  }
  return value.trim()
}

function requireInteger(value: unknown, field: string, minimum: number, maximum: number): number {
  if (!Number.isSafeInteger(value) || (value as number) < minimum || (value as number) > maximum) {
    throw new Error(field + ' must be an integer from ' + minimum + ' through ' + maximum)
  }
  return value as number
}

function normalizeStringSet(
  values: readonly string[] | undefined,
  field: string,
  pattern?: RegExp,
): string[] {
  if (!Array.isArray(values)) {
    throw new Error(field + ' must be an array')
  }
  const normalized = values.map((value) => requireNonEmpty(value, field))
  if (pattern && normalized.some((value) => !pattern.test(value))) {
    throw new Error(field + ' contains an invalid value')
  }
  if (new Set(normalized).size !== normalized.length) {
    throw new Error(field + ' must not contain duplicates')
  }
  return [...normalized].sort()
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

function normalizeDynamicTools(values: readonly DynamicToolSpec[]): DynamicToolSpec[] {
  if (!Array.isArray(values) || values.length > MAX_DYNAMIC_TOOLS) {
    throw new Error('dynamicTools must contain at most ' + MAX_DYNAMIC_TOOLS + ' tools')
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

function goalFeatureConfig(): Record<string, boolean> {
  return Object.fromEntries([
    ...DISABLED_FEATURES.map((name) => [name, false] as const),
    ['goals', true],
    ['multi_agent', true],
    ['multi_agent_v2', true],
  ])
}

function normalizeGoalProcessConfig(config: GoalProcessConfig, workspaceRoot: string): GoalProcessConfig & {
  readOnlyRoots: readonly string[]
} {
  const permissionProfileId = requireNonEmpty(config.permissionProfileId, 'goalPolicy.permissionProfileId')
  if (!PERMISSION_PROFILE_ID.test(permissionProfileId)) {
    throw new Error('goalPolicy.permissionProfileId is invalid')
  }
  const maxConcurrentSubagents = requireInteger(
    config.maxConcurrentSubagents,
    'goalPolicy.maxConcurrentSubagents',
    1,
    MAX_CONCURRENT_SUBAGENTS,
  )
  const disabledMcpServerNames = normalizeStringSet(
    config.disabledMcpServerNames,
    'goalPolicy.disabledMcpServerNames',
    MCP_SERVER_NAME,
  )
  if (disabledMcpServerNames.length === 0) {
    throw new Error('goalPolicy.disabledMcpServerNames must not be empty')
  }
  if (config.expectedModelProvider !== 'openai') {
    throw new Error('goalPolicy.expectedModelProvider must be openai')
  }
  const expectedModel = requireNonEmpty(config.expectedModel, 'goalPolicy.expectedModel')
  const reasoningEffort = requireNonEmpty(config.reasoningEffort, 'goalPolicy.reasoningEffort')
  const readOnlyRoots = normalizeRoots(config.readOnlyRoots, 'goalPolicy.readOnlyRoots')
  const writableRoot = path.resolve(workspaceRoot)
  if (!path.isAbsolute(workspaceRoot) || readOnlyRoots.some((root) => pathIsWithin(writableRoot, root))) {
    throw new Error('goalPolicy roots do not preserve one separate writable Goal root')
  }
  return {
    permissionProfileId,
    maxConcurrentSubagents,
    disabledMcpServerNames,
    expectedModelProvider: 'openai',
    expectedModel,
    reasoningEffort,
    readOnlyRoots,
  }
}

export function goalConfigArgs(config: GoalProcessConfig | undefined, workspaceRoot: string): string[] {
  if (!config) {
    return []
  }
  const policy = normalizeGoalProcessConfig(config, workspaceRoot)
  const writableRoot = path.resolve(workspaceRoot).replaceAll('\\', '/')
  const writableParent = path.dirname(path.resolve(workspaceRoot)).replaceAll('\\', '/')
  const readOnlyRoots = policy.readOnlyRoots.map((root) => root.replaceAll('\\', '/'))
  const workspaceRoots = [writableRoot, ...readOnlyRoots]
    .map((root) => JSON.stringify(root) + ' = true')
    .join(', ')
  const explicitReadRoots = readOnlyRoots.filter((root) => root !== writableParent)
  const filesystem = [
    '":root" = "deny"',
    '":minimal" = "read"',
    '":workspace_roots" = "read"',
    '":tmpdir" = "deny"',
    '":slash_tmp" = "deny"',
    JSON.stringify(writableParent) + ' = "read"',
    ...explicitReadRoots.map((root) => JSON.stringify(root) + ' = "read"'),
    JSON.stringify(writableRoot) + ' = "write"',
  ].join(', ')
  const profile = [
    '{ description = "Bounded Goal workspace confinement"',
    'extends = ":workspace"',
    'workspace_roots = { ' + workspaceRoots + ' }',
    'filesystem = { ' + filesystem + ' }',
    'network = { enabled = false } }',
  ].join(', ')
  const disabledServers = policy.disabledMcpServerNames.map(
    (name) => 'mcp_servers.' + name + '.enabled=false',
  )
  const overrides = [
    'permissions.' + policy.permissionProfileId + '=' + profile,
    'default_permissions=' + JSON.stringify(policy.permissionProfileId),
    'agents.max_depth=' + policy.maxConcurrentSubagents,
    'model=' + JSON.stringify(policy.expectedModel),
    'model_provider="openai"',
    'model_reasoning_effort=' + JSON.stringify(policy.reasoningEffort),
    'web_search="disabled"',
    'apps._default.enabled=false',
    'apps._default.destructive_enabled=false',
    'apps._default.open_world_enabled=false',
    ...disabledServers,
    'shell_environment_policy.inherit="none"',
    'shell_environment_policy.ignore_default_excludes=false',
    'orchestrator.skills.enabled=false',
    'orchestrator.mcp.enabled=false',
    'tools.experimental_request_user_input.enabled=false',
    ...Object.entries(goalFeatureConfig()).map(([name, enabled]) => 'features.' + name + '=' + enabled),
    'features.multi_agent_v2.max_concurrent_threads_per_session=' +
      (policy.maxConcurrentSubagents + 1),
  ]
  return ['--strict-config', ...overrides.flatMap((value) => ['-c', value])]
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
    !['active', 'paused', 'blocked', 'usageLimited', 'budgetLimited', 'complete'].includes(
      String(candidate.status),
    ) ||
    (candidate.tokenBudget !== null && !Number.isSafeInteger(candidate.tokenBudget)) ||
    !Number.isSafeInteger(candidate.tokensUsed) ||
    !Number.isFinite(candidate.timeUsedSeconds) ||
    !Number.isFinite(candidate.createdAt) ||
    !Number.isFinite(candidate.updatedAt)
  ) {
    throw new Error('thread Goal has the wrong shape')
  }
  return candidate as ThreadGoal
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

function coerceThreadListResult(message: any): CodexRawThreadSummary[] {
  const result = extractThreadResult(message)
  const data = Array.isArray(result?.data) ? result.data : Array.isArray(result) ? result : null
  if (!data) {
    throw new Error('thread/list returned invalid data')
  }
  return data.map((entry: unknown) => {
    const thread = asThreadSummary(entry)
    if (!thread) {
      throw new Error('thread/list returned an invalid thread entry')
    }
    return thread
  })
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
    value.contentItems.some(
      (item) => !item || item.type !== 'inputText' || typeof item.text !== 'string',
    )
  ) {
    throw new Error('dynamic tool handler returned the wrong shape')
  }
  const bytes = value.contentItems.reduce((total, item) => total + Buffer.byteLength(item.text), 0)
  if (bytes > MAX_DYNAMIC_TOOL_RESULT_UTF8_BYTES) {
    throw new Error('dynamic tool result exceeds the fixed output bound')
  }
  return value
}

class JsonRpcResponseError extends Error {
  readonly jsonRpcCode: number | string | null

  constructor(error: any) {
    super(typeof error?.message === 'string' ? error.message : 'Codex App Server request failed')
    this.name = 'JsonRpcResponseError'
    this.jsonRpcCode =
      typeof error?.code === 'number' || typeof error?.code === 'string' ? error.code : null
  }
}

export class CodexAppServerBoundary
  extends EventEmitter
  implements CodexBoundary, CodexGoalEpochBoundary
{
  private readonly logger = createLogger('codex_boundary')
  private readonly pending = new Map<string, PendingRequest>()
  private readonly resumedThreadIds = new Set<string>()
  private readonly activeGoals = new Map<string, GoalRuntime>()
  private readonly terminalStates = new Map<string, GoalEpochState>()
  private readonly dynamicToolCalls = new Map<string, CachedDynamicToolCall>()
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
  private restartTimer: NodeJS.Timeout | null = null
  private messageQueue: Promise<void> = Promise.resolve()

  constructor(
    private readonly cliPath: string,
    private readonly workspaceRoot: string,
    private readonly options: CodexAppServerBoundaryOptions = {},
  ) {
    super()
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
    this.startPromise = this.doStart().finally(() => {
      this.startPromise = null
    })
    return this.startPromise
  }

  private async doStart(): Promise<void> {
    this.stopped = false
    this.intentionalTerminationReason = null
    this.ready = false
    this.readyReason = 'starting'
    const invocation = codexCliInvocation(this.cliPath)
    const args = goalConfigArgs(this.options.goalPolicy, this.workspaceRoot)
    const child = spawn(invocation.executable, [...invocation.prefixArgs, 'app-server', ...args], {
      cwd: this.workspaceRoot,
      env: {
        ...process.env,
        ...(this.options.goalPolicy ? { [REMOTE_CONTROL_DISABLED_ENV_VAR]: '1' } : {}),
      },
      shell: invocation.shell,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    this.child = child
    child.stderr.setEncoding('utf8')
    child.stderr.on('data', (chunk) => {
      this.logger.warn('bridge.boundary.stderr', { message: String(chunk).trim() })
    })
    child.once('exit', (code) => {
      void this.onProcessExit(code)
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
    await this.request('initialize', {
      clientInfo: {
        name: 'workstation-control-bridge',
        title: 'Workstation Control Bridge',
        version: '0.0.0',
      },
      capabilities: { experimentalApi: true },
    })
    await this.sanityCheck()
    this.ready = true
    this.readyReason = null
  }

  private async onProcessExit(code: number | null): Promise<void> {
    this.ready = false
    this.readyReason =
      this.intentionalTerminationReason ?? 'boundary exited with code ' + (code ?? 'unknown')
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timeout)
      pending.reject(new Error(this.readyReason))
    }
    this.pending.clear()
    if (this.stopped || this.intentionalTerminationReason !== null) {
      return
    }
    if (this.options.restartOnUnexpectedExit === false || this.activeGoals.size > 0) {
      this.fatalBoundaryError = this.readyReason
      this.fatalFencePromise = this.containAfterProcessExit().catch((error) => {
        this.fatalFenceError = error instanceof Error ? error : new Error(String(error))
        throw error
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
      this.closeAdmission(runtime)
      await this.messageQueue
      try {
        await Promise.all([...runtime.pendingMaterials.values()])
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
      this.removeRuntime(runtime.threadId)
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
      clearTimeout(pending.timeout)
      this.pending.delete(requestId)
      if (message.error) {
        pending.reject(new JsonRpcResponseError(message.error))
      } else {
        pending.resolve(message)
      }
      return
    }
    void this.enqueueRuntimeMessage(message)
  }

  protected enqueueRuntimeMessage(message: any): Promise<void> {
    const next = this.messageQueue.then(async () => {
      if (message?.id !== undefined && typeof message?.method === 'string') {
        await this.handleServerRequest(message)
        return
      }
      await this.handleNotification(message)
      this.emit('notification', message)
    })
    this.messageQueue = next.catch((error) => {
      this.logger.error('bridge.boundary.message_failed', {
        message: error instanceof Error ? error.message : String(error),
      })
      this.triggerFatalContainment('boundary_failure', error)
    })
    return next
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
      const stdin = this.child?.stdin
      if (!stdin) {
        reject(new Error('boundary stdin is unavailable'))
        return
      }
      const id = 'req-' + this.nextId++
      const timeout = setTimeout(() => {
        this.pending.delete(id)
        reject(new Error(method + ' timed out after ' + timeoutMs + 'ms'))
      }, timeoutMs)
      this.pending.set(id, { resolve, reject, timeout })
      stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
    })
  }

  protected respondToServerRequest(
    requestId: string | number,
    result: DynamicToolCallResult,
  ): void {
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
        throw new Error('native child identity changed its Goal parent')
      }
      return existing
    }
    const parent = this.findBinding(parentThreadId)
    if (!parent) {
      return null
    }
    const descendant: DescendantRuntime = {
      threadId,
      parentThreadId,
      depth: (parent.descendant?.depth ?? 0) + 1,
      activeTurnId: null,
      status: 'pending',
    }
    parent.runtime.descendants.set(threadId, descendant)
    const live = [...parent.runtime.descendants.values()].filter(
      (item) => !['complete', 'interrupted', 'failed', 'archived'].includes(item.status),
    ).length
    if (live > parent.runtime.maxConcurrentSubagents) {
      throw new Error('native child concurrency exceeds the bounded Goal limit')
    }
    return { rootThreadId: parent.rootThreadId, runtime: parent.runtime, descendant }
  }

  private materialId(input: Omit<GoalEpochNativeMaterialObservation, 'observationId'>): string {
    return createHash('sha256').update(stableJson(input)).digest('hex')
  }

  private observeMaterial(
    runtime: GoalRuntime,
    input: Omit<GoalEpochNativeMaterialObservation, 'observationId'>,
  ): Promise<void> {
    const observationId = this.materialId(input)
    const existing = runtime.materials.get(observationId)
    if (existing) {
      if (stableJson(existing) !== stableJson({ observationId, ...input })) {
        return Promise.reject(new Error('native material identity changed on replay'))
      }
      return runtime.pendingMaterials.get(observationId) ?? Promise.resolve()
    }
    const observation = { observationId, ...input }
    runtime.materials.set(observationId, observation)
    const delivery = this.options.onNativeMaterialObserved
      ? withTimeout(
          this.options.onNativeMaterialObserved(observation),
          CALLBACK_TIMEOUT_MS,
          'native material preservation timed out',
        )
      : Promise.resolve()
    runtime.pendingMaterials.set(observationId, delivery)
    void delivery.then(
      () => runtime.pendingMaterials.delete(observationId),
      () => runtime.pendingMaterials.delete(observationId),
    )
    return delivery
  }

  private async handleCollaborationItem(message: any, binding: ThreadBinding): Promise<void> {
    const item = message?.params?.item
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
      if (receiverThreadIds.length !== 1 || typeof item.prompt !== 'string') {
        return
      }
      const child = this.registerDescendant(receiverThreadIds[0], senderThreadId)
      if (!child?.descendant) {
        return
      }
      await this.observeMaterial(binding.runtime, {
        materialKind: 'assignment',
        content: item.prompt,
        rootThreadId: binding.rootThreadId,
        childThreadId: receiverThreadIds[0],
      })
      return
    }
    if (item.tool === 'sendInput' && typeof item.prompt === 'string') {
      for (const childThreadId of receiverThreadIds) {
        const child = this.findBinding(childThreadId)
        if (!child?.descendant || child.rootThreadId !== binding.rootThreadId) {
          continue
        }
        await this.observeMaterial(binding.runtime, {
          materialKind: 'assignment',
          content: item.prompt,
          rootThreadId: binding.rootThreadId,
          childThreadId,
        })
      }
      return
    }
    if (item.tool === 'wait' && item.agentsStates && typeof item.agentsStates === 'object') {
      for (const childThreadId of receiverThreadIds) {
        const state = item.agentsStates[childThreadId]
        const child = this.findBinding(childThreadId)
        if (
          !child?.descendant ||
          child.rootThreadId !== binding.rootThreadId ||
          typeof state?.message !== 'string'
        ) {
          continue
        }
        child.descendant.status =
          state.status === 'failed'
            ? 'failed'
            : state.status === 'interrupted'
              ? 'interrupted'
              : 'complete'
        child.descendant.activeTurnId = null
        await this.observeMaterial(binding.runtime, {
          materialKind: 'output',
          content: state.message,
          rootThreadId: binding.rootThreadId,
          childThreadId,
        })
      }
    }
  }

  protected async handleNotification(message: any): Promise<void> {
    const method = typeof message?.method === 'string' ? message.method : null
    if (!method || this.activeGoals.size === 0) {
      return
    }
    if (method === 'thread/started') {
      const thread = message?.params?.thread
      if (typeof thread?.id === 'string' && typeof thread?.parentThreadId === 'string') {
        this.registerDescendant(thread.id, thread.parentThreadId)
      }
      return
    }
    if (method === 'turn/started') {
      const threadId = message?.params?.threadId
      const turnId = extractTurnId(message?.params)
      if (typeof threadId !== 'string' || !turnId) {
        return
      }
      const binding = this.findBinding(threadId)
      if (!binding) {
        return
      }
      if (binding.descendant) {
        binding.descendant.activeTurnId = turnId
        binding.descendant.status = 'active'
      } else {
        binding.runtime.activeTurnId = turnId
        binding.runtime.acceptingTools = true
        binding.runtime.resolveFirstTurn(turnId)
      }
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
      const status = message?.params?.turn?.status
      if (binding.descendant) {
        binding.descendant.activeTurnId = null
        binding.descendant.status =
          status === 'failed'
            ? 'failed'
            : status === 'interrupted'
              ? 'interrupted'
              : 'complete'
      } else {
        binding.runtime.activeTurnId = null
        binding.runtime.acceptingTools = false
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
      if (
        goal.threadId !== runtime.threadId ||
        goal.objective !== runtime.expectedObjective ||
        goal.tokenBudget !== runtime.expectedTokenBudget
      ) {
        throw new Error('Goal update changed the bounded objective or token limit')
      }
      runtime.goal = goal
      if (goal.status !== 'active') {
        runtime.acceptingTools = false
      }
      if (goal.status === 'complete') {
        this.clearDeadline(runtime)
      } else if (goal.status === 'usageLimited') {
        this.scheduleStop(runtime.threadId, 'usage_limited')
      } else if (
        goal.status === 'budgetLimited' ||
        (goal.tokenBudget !== null && goal.tokensUsed >= goal.tokenBudget)
      ) {
        this.scheduleStop(runtime.threadId, 'budget_limited')
      }
      return
    }
    if (method === 'item/started' || method === 'item/completed') {
      const threadId = message?.params?.threadId
      const binding = typeof threadId === 'string' ? this.findBinding(threadId) : null
      if (!binding) {
        return
      }
      await this.handleCollaborationItem(message, binding)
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
        } else if (
          message?.params?.status === 'active' ||
          message?.params?.status?.type === 'active'
        ) {
          binding.descendant.status = 'active'
        }
      } else {
        binding.runtime.threadStatus = message?.params?.status ?? null
      }
      return
    }
  }

  protected async handleServerRequest(message: any): Promise<void> {
    if (message?.method !== 'item/tool/call') {
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'unsupported server request' }],
      })
      this.triggerFatalContainment('unknown_effect', new Error('unsupported server request'))
      return
    }
    let call: DynamicToolCall
    try {
      call = coerceDynamicToolCall(message?.params)
    } catch {
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'invalid dynamic tool request' }],
      })
      return
    }
    const binding = this.findBinding(call.threadId)
    if (
      !binding ||
      binding.descendant !== null ||
      !binding.runtime.acceptingTools ||
      !binding.runtime.toolNames.has(call.tool) ||
      !this.options.dynamicToolHandler
    ) {
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'dynamic tool call is outside the active Goal authority' }],
      })
      if (binding?.descendant) {
        this.triggerFatalContainment(
          'mission_consistency_failure',
          new Error('native child attempted an effectful root tool'),
        )
      }
      return
    }
    const key = binding.rootThreadId + '\u0000' + call.callId
    const fingerprint = stableJson({
      threadId: call.threadId,
      tool: call.tool,
      namespace: call.namespace,
      arguments: call.arguments,
    })
    const cached = this.dynamicToolCalls.get(key)
    if (cached && cached.fingerprint !== fingerprint) {
      this.respondToServerRequest(message.id, {
        success: false,
        contentItems: [{ type: 'inputText', text: 'dynamic tool call id changed on replay' }],
      })
      this.triggerFatalContainment(
        'unknown_effect',
        new Error('dynamic tool call id changed after an effect may have occurred'),
      )
      return
    }
    const resultPromise =
      cached?.result ??
      this.options
        .dynamicToolHandler(call)
        .then(coerceDynamicToolResult)
        .catch((error) => {
          this.triggerFatalContainment('unknown_effect', error)
          return {
            success: false,
            contentItems: [
              {
                type: 'inputText' as const,
                text: error instanceof Error ? error.message : String(error),
              },
            ],
          }
        })
    if (!cached) {
      this.dynamicToolCalls.set(key, { fingerprint, result: resultPromise })
    }
    this.respondToServerRequest(message.id, await resultPromise)
  }

  private triggerFatalContainment(reason: GoalEpochStopReason, error: unknown): void {
    if (this.fatalBoundaryError) {
      return
    }
    const message = error instanceof Error ? error.message : String(error)
    const goals = [...this.activeGoals.keys()]
    this.fatalFencePromise = (async () => {
      for (const threadId of goals) {
        await this.stopBoundedGoalEpoch(threadId, reason)
      }
      this.fatalBoundaryError = 'Goal boundary contained a fatal condition: ' + message
      this.readyReason = this.fatalBoundaryError
      this.ready = false
    })().catch((containmentError) => {
      this.fatalFenceError =
        containmentError instanceof Error ? containmentError : new Error(String(containmentError))
      this.fatalBoundaryError = 'Goal fatal containment failed: ' + this.fatalFenceError.message
      this.readyReason = this.fatalBoundaryError
      this.ready = false
      throw containmentError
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
    await withTimeout(callback(context), CALLBACK_TIMEOUT_MS, 'bounded Goal stop callback timed out')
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
    if (objective.length > GOAL_OBJECTIVE_MAX_CHARS) {
      throw new Error('objective exceeds the bounded Goal limit')
    }
    const developerInstructions = requireNonEmpty(
      request.developerInstructions,
      'developerInstructions',
    )
    const tokenBudget = requireInteger(request.tokenBudget, 'tokenBudget', 1, Number.MAX_SAFE_INTEGER)
    const wallClockMs = requireInteger(
      request.wallClockMs,
      'wallClockMs',
      GOAL_WALL_CLOCK_MIN_MS,
      GOAL_WALL_CLOCK_MAX_MS,
    )
    const workspaceRoot = path.resolve(this.workspaceRoot)
    const instructionSources = resolveInstructionHierarchy(
      request.instructionHierarchy,
      normalizedPolicy.readOnlyRoots,
    )
    const dynamicTools = normalizeDynamicTools(request.dynamicTools)
    if (dynamicTools.length > 0 && !this.options.dynamicToolHandler) {
      throw new Error('bounded Goal dynamic tools require one handler')
    }
    return {
      objective,
      developerInstructions: renderInstructions(developerInstructions, instructionSources),
      readOnlyRoots: normalizedPolicy.readOnlyRoots,
      tokenBudget,
      wallClockMs,
      maxConcurrentSubagents: normalizedPolicy.maxConcurrentSubagents,
      disabledMcpServerNames: normalizedPolicy.disabledMcpServerNames,
      permissionProfileId: normalizedPolicy.permissionProfileId,
      expectedModelProvider: normalizedPolicy.expectedModelProvider,
      expectedModel: normalizedPolicy.expectedModel,
      reasoningEffort: normalizedPolicy.reasoningEffort,
      dynamicTools,
      workspaceRoot,
    }
  }

  async startBoundedGoalEpoch(
    requestInput: BoundedGoalEpochRequest,
  ): Promise<BoundedGoalEpochIdentity> {
    const request = this.validateBoundedGoalEpochRequest(requestInput)
    if (this.activeGoals.size !== 0) {
      throw new Error('this dedicated boundary already owns an active bounded Goal')
    }
    await this.ensureReady()
    const disabledServers = Object.fromEntries(
      request.disabledMcpServerNames.map((name) => ['mcp_servers.' + name + '.enabled', false]),
    )
    const started = await this.request('thread/start', {
      cwd: request.workspaceRoot,
      approvalPolicy: 'never',
      approvalsReviewer: 'user',
      developerInstructions: request.developerInstructions,
      model: request.expectedModel,
      modelProvider: request.expectedModelProvider,
      allowProviderModelFallback: false,
      config: {
        'agents.max_depth': request.maxConcurrentSubagents,
        'features.multi_agent_v2.max_concurrent_threads_per_session':
          request.maxConcurrentSubagents + 1,
        ...Object.fromEntries(
          Object.entries(goalFeatureConfig()).map(([name, enabled]) => [
            'features.' + name,
            enabled,
          ]),
        ),
        'orchestrator.skills.enabled': false,
        'orchestrator.mcp.enabled': false,
        'tools.experimental_request_user_input.enabled': false,
        web_search: 'disabled',
        'apps._default.enabled': false,
        'apps._default.destructive_enabled': false,
        'apps._default.open_world_enabled': false,
        ...disabledServers,
      },
      dynamicTools: request.dynamicTools,
      environments: [],
      selectedCapabilityRoots: [],
      runtimeWorkspaceRoots: [request.workspaceRoot],
      permissions: request.permissionProfileId,
      experimentalRawEvents: false,
      ephemeral: false,
    })
    const result = extractThreadResult(started)
    const threadId = extractThreadId(result)
    if (!threadId) {
      throw new Error('thread/start returned no root thread id')
    }
    if (
      path.resolve(String(result.cwd)) !== request.workspaceRoot ||
      result.activePermissionProfile?.id !== request.permissionProfileId ||
      result.sandbox?.networkAccess !== false
    ) {
      await this.request('thread/archive', { threadId }).catch(() => undefined)
      throw new Error('thread/start did not preserve root Goal containment')
    }
    const firstTurn = deferred<string>()
    void firstTurn.promise.catch(() => undefined)
    const deadlineAt = new Date(Date.now() + request.wallClockMs).toISOString()
    const runtime: GoalRuntime = {
      threadId,
      workspaceRoot: request.workspaceRoot,
      expectedObjective: request.objective,
      expectedTokenBudget: request.tokenBudget,
      maxConcurrentSubagents: request.maxConcurrentSubagents,
      goal: null,
      threadStatus: result.thread?.status ?? null,
      activeTurnId: null,
      timer: null,
      deadlineAt,
      toolNames: new Set(request.dynamicTools.map((tool) => tool.name)),
      acceptingTools: false,
      stopping: false,
      stopPromise: null,
      firstTurn: firstTurn.promise,
      resolveFirstTurn: firstTurn.resolve,
      rejectFirstTurn: firstTurn.reject,
      descendants: new Map(),
      materials: new Map(),
      pendingMaterials: new Map(),
    }
    this.activeGoals.set(threadId, runtime)
    runtime.timer = setTimeout(() => this.scheduleStop(threadId, 'wall_clock_deadline'), request.wallClockMs)
    try {
      if (this.options.onGoalEpochIdentityMaterialized) {
        await this.options.onGoalEpochIdentityMaterialized({
          threadId,
          workspaceRoot: request.workspaceRoot,
        })
      }
      const goalResponse = await this.request('thread/goal/set', {
        threadId,
        objective: request.objective,
        status: 'active',
        tokenBudget: request.tokenBudget,
      })
      const goal = coerceThreadGoal(extractThreadResult(goalResponse).goal)
      if (
        goal.threadId !== threadId ||
        goal.objective !== request.objective ||
        goal.status !== 'active' ||
        goal.tokenBudget !== request.tokenBudget
      ) {
        throw new Error('thread/goal/set did not preserve the hard Goal limits')
      }
      runtime.goal = goal
      try {
        await withTimeout(
          runtime.firstTurn,
          FIRST_TURN_TIMEOUT_MS,
          'bounded Goal did not expose its first root turn',
        )
      } catch (error) {
        const read = await this.request('thread/read', { threadId, includeTurns: true }).catch(() => null)
        const recovered = latestActiveTurnId(extractThreadResult(read)?.thread)
        if (!recovered) {
          throw error
        }
        runtime.activeTurnId = recovered
        runtime.acceptingTools = true
      }
      return { threadId }
    } catch (error) {
      await this.stopBoundedGoalEpoch(threadId, 'turn_start_failure').catch(() => undefined)
      throw error
    }
  }

  async getThreadGoal(threadId: string): Promise<ThreadGoal | null> {
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return terminal.goal
    }
    await this.ensureReady()
    const response = await this.request('thread/goal/get', { threadId })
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

  async readGoalEpochState(threadId: string): Promise<GoalEpochState> {
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return structuredClone(terminal)
    }
    const runtime = this.activeGoals.get(threadId)
    if (!runtime) {
      throw new Error('bounded Goal is not owned by this boundary')
    }
    await this.ensureReady()
    const [goal, read] = await Promise.all([
      this.getThreadGoal(threadId).catch(() => runtime.goal),
      this.request('thread/read', { threadId, includeTurns: true }).catch(() => null),
    ])
    if (goal) {
      runtime.goal = goal
    }
    const thread = extractThreadResult(read)?.thread
    if (thread) {
      runtime.threadStatus = thread.status
      runtime.activeTurnId ??= latestActiveTurnId(thread)
    }
    return structuredClone(this.stateFromRuntime(runtime))
  }

  async pauseAndInterruptGoalEpoch(threadId: string): Promise<GoalEpochStopResult> {
    const runtime = this.activeGoals.get(threadId)
    if (!runtime) {
      const terminal = this.terminalStates.get(threadId)
      if (!terminal) {
        throw new Error('bounded Goal is not owned by this boundary')
      }
      return {
        threadId,
        goal: terminal.goal,
        interruptedTurnId: null,
        goalCleared: terminal.goal === null,
        descendantsContained: terminal.descendants.length,
        appServerTerminated: false,
      }
    }
    let goal = await this.getThreadGoal(threadId).catch(() => runtime.goal)
    if (goal?.status === 'active') {
      const response = await this.request('thread/goal/set', { threadId, status: 'paused' })
      goal = coerceThreadGoal(extractThreadResult(response).goal)
      runtime.goal = goal
    }
    const interruptedTurnId = runtime.activeTurnId
    if (interruptedTurnId) {
      await this.request('turn/interrupt', { threadId, turnId: interruptedTurnId })
      runtime.activeTurnId = null
    }
    return {
      threadId,
      goal,
      interruptedTurnId,
      goalCleared: false,
      descendantsContained: 0,
      appServerTerminated: false,
    }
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
      const response = await this.request('thread/list', {
        parentThreadId,
        archived: false,
        limit: 100,
      })
      const result = extractThreadResult(response)
      const rows = Array.isArray(result?.data) ? result.data : Array.isArray(result) ? result : []
      for (const row of rows) {
        if (typeof row?.id !== 'string') {
          continue
        }
        const child = this.registerDescendant(row.id, parentThreadId)
        if (child?.descendant) {
          pendingParents.push(row.id)
        }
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

  private async reconstructRecoveryRuntime(
    threadId: string,
    recovery: DeadRunnerRecoveryRequest,
  ): Promise<GoalRuntime | null> {
    try {
      await this.request('thread/resume', { threadId, cwd: path.resolve(this.workspaceRoot) })
    } catch (error) {
      if (recovery.phase === 'pending') {
        await this.invokeScopedStopCallback(this.stopContext(threadId, null, 'dead_runner_recovery'))
        return null
      }
      throw error
    }
    const goal = await this.getThreadGoal(threadId)
    if (
      goal &&
      (goal.objective !== recovery.expectedObjective ||
        goal.tokenBudget !== recovery.expectedTokenBudget)
    ) {
      throw new Error('recovered Goal differs from its durable objective or token limit')
    }
    const firstTurn = deferred<string>()
    void firstTurn.promise.catch(() => undefined)
    const runtime: GoalRuntime = {
      threadId,
      workspaceRoot: path.resolve(this.workspaceRoot),
      expectedObjective: recovery.expectedObjective,
      expectedTokenBudget: recovery.expectedTokenBudget,
      maxConcurrentSubagents: this.options.goalPolicy?.maxConcurrentSubagents ?? 1,
      goal,
      threadStatus: null,
      activeTurnId: null,
      timer: null,
      deadlineAt: new Date().toISOString(),
      toolNames: new Set(),
      acceptingTools: false,
      stopping: false,
      stopPromise: null,
      firstTurn: firstTurn.promise,
      resolveFirstTurn: firstTurn.resolve,
      rejectFirstTurn: firstTurn.reject,
      descendants: new Map(),
      materials: new Map(),
      pendingMaterials: new Map(),
    }
    this.activeGoals.set(threadId, runtime)
    return runtime
  }

  async stopBoundedGoalEpoch(
    threadId: string,
    reason: GoalEpochStopReason,
    recovery?: DeadRunnerRecoveryRequest,
  ): Promise<GoalEpochStopResult> {
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return {
        threadId,
        goal: terminal.goal,
        interruptedTurnId: null,
        goalCleared: terminal.goal === null,
        descendantsContained: terminal.descendants.length,
        appServerTerminated: false,
      }
    }
    await this.ensureReady()
    let runtime: GoalRuntime | null | undefined = this.activeGoals.get(threadId)
    if (!runtime) {
      if (reason !== 'dead_runner_recovery' || !recovery) {
        throw new Error('bounded Goal epoch is not active in this boundary')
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
      return runtime.stopPromise
    }
    runtime.stopping = true
    runtime.acceptingTools = false
    runtime.rejectFirstTurn(new Error('bounded Goal stopped before its first turn: ' + reason))
    this.clearDeadline(runtime)
    const stopPromise = (async () => {
      await this.messageQueue
      await Promise.all([...runtime!.pendingMaterials.values()])
      let callbackError: unknown = null
      try {
        await this.invokeScopedStopCallback(this.stopContext(threadId, runtime!.activeTurnId, reason))
      } catch (error) {
        callbackError = error
      }
      const containment = await this.containThreads(runtime!)
      let goal = await this.getThreadGoal(threadId).catch(() => runtime!.goal)
      if (goal?.status === 'active') {
        const paused = await this.request('thread/goal/set', { threadId, status: 'paused' }).catch(
          () => null,
        )
        if (paused) {
          goal = coerceThreadGoal(extractThreadResult(paused).goal)
        }
      }
      if (goal && reason === 'usage_limited') {
        goal = { ...goal, status: 'usageLimited' }
      } else if (goal && reason === 'budget_limited') {
        goal = { ...goal, status: 'budgetLimited' }
      }
      runtime!.goal = goal
      let goalCleared = false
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
      if (containment.appServerTerminated) {
        await this.terminateDedicatedAppServer('Goal containment required process termination')
      }
      this.saveTerminalState(runtime!)
      this.removeRuntime(threadId)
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
    runtime.stopPromise = stopPromise
    return stopPromise
  }

  async finalizeCompletedGoalEpoch(threadId: string): Promise<GoalEpochState> {
    const terminal = this.terminalStates.get(threadId)
    if (terminal) {
      return structuredClone(terminal)
    }
    const runtime = this.activeGoals.get(threadId)
    if (!runtime || runtime.stopPromise) {
      throw new Error('bounded Goal epoch is unavailable for successful finalization')
    }
    runtime.acceptingTools = false
    this.clearDeadline(runtime)
    await this.messageQueue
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
    if (goal?.status !== 'complete') {
      throw new Error('bounded Goal is not complete')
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
    this.removeRuntime(threadId)
    return structuredClone(this.terminalStates.get(threadId)!)
  }

  private saveTerminalState(runtime: GoalRuntime): void {
    this.terminalStates.set(runtime.threadId, structuredClone(this.stateFromRuntime(runtime)))
  }

  private clearDeadline(runtime: GoalRuntime): void {
    if (runtime.timer) {
      clearTimeout(runtime.timer)
      runtime.timer = null
    }
  }

  private closeAdmission(runtime: GoalRuntime): void {
    runtime.acceptingTools = false
    runtime.stopping = true
    this.clearDeadline(runtime)
  }

  private removeRuntime(threadId: string): void {
    const runtime = this.activeGoals.get(threadId)
    if (runtime) {
      this.clearDeadline(runtime)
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

  async sanityCheck(): Promise<void> {
    const result = await this.request('config/read', {})
    if (!extractResult(result)?.config) {
      throw new Error('boundary sanity check did not return config')
    }
  }

  async listThreads(): Promise<CodexRawThreadSummary[]> {
    await this.ensureReady()
    return coerceThreadListResult(await this.request('thread/list', { limit: 100 }))
  }

  async readThread(threadId: string): Promise<CodexRawThreadReadResult> {
    await this.ensureReady()
    return coerceThreadReadResult(
      await this.request('thread/read', { threadId, includeTurns: true }),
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
    await this.request('thread/resume', { threadId, cwd: this.workspaceRoot })
    this.resumedThreadIds.add(threadId)
  }

  async createThread(prompt: string): Promise<CreateThreadResponse> {
    if (this.options.goalPolicy) {
      throw new Error('generic thread creation is disabled inside a bounded Goal boundary')
    }
    await this.ensureReady()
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

  private async stopNativeAppServerProcess(): Promise<void> {
    const child = this.child
    if (!child || child.exitCode !== null || child.signalCode !== null) {
      return
    }
    const exited = new Promise<void>((resolve) => child.once('exit', () => resolve()))
    if (!child.killed && !child.kill()) {
      throw new Error('failed to terminate the dedicated Codex App Server process')
    }
    await withTimeout(exited, 5_000, 'Codex App Server termination timed out')
  }

  private async terminateDedicatedAppServer(reason: string): Promise<void> {
    this.intentionalTerminationReason = reason
    this.ready = false
    this.readyReason = reason
    await this.stopNativeAppServerProcess()
  }

  async stop(): Promise<void> {
    const errors: unknown[] = []
    for (const threadId of [...this.activeGoals.keys()]) {
      try {
        await this.stopBoundedGoalEpoch(threadId, 'boundary_shutdown')
      } catch (error) {
        errors.push(error)
      }
    }
    this.stopped = true
    this.ready = false
    this.readyReason = 'stopped'
    if (this.restartTimer) {
      clearTimeout(this.restartTimer)
      this.restartTimer = null
    }
    try {
      await this.stopNativeAppServerProcess()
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
