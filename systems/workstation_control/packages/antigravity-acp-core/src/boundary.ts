import { randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

function raceWithTimeout(promise: Promise<unknown>, timeoutMs: number): Promise<void> {
  return new Promise<void>((resolve) => {
    let settled = false
    const finish = () => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      resolve()
    }
    const timer = setTimeout(finish, timeoutMs)
    promise.then(finish, finish)
  })
}

import {
  managedInitialTurnDigest,
  resolveGoalEpochInstructions,
  type CodexAppServerBoundaryOptions,
  type CodexManagedParticipantBoundary,
  type DynamicToolCall,
  type DynamicToolCallResult,
  type DynamicToolSpec,
  type GoalEpochDiagnosticErrorSubtype,
  type GoalEpochDiagnosticEvent,
  type GoalEpochOperationContext,
  type GoalEpochStopResult,
  type ManagedCapacityObservation,
  type ManagedParticipantAdmittedToolCall,
  type ManagedParticipantClosedCustody,
  type ManagedParticipantCodeModeOperation,
  type ManagedParticipantCodeModeOutcome,
  type ManagedParticipantCommandOperation,
  type ManagedParticipantCommandOutcome,
  type ManagedParticipantCommandPage,
  type ManagedParticipantCommandPageRequest,
  type ManagedParticipantCommandScope,
  type ManagedParticipantContinuingCommand,
  type ManagedParticipantControl,
  type ManagedParticipantIdentity,
  type ManagedParticipantInput,
  type ManagedParticipantInputLocator,
  type ManagedParticipantInputOptions,
  type ManagedParticipantInputReconciliation,
  type ManagedParticipantInputResult,
  type ManagedParticipantItemPage,
  type ManagedParticipantItemPageRequest,
  type ManagedParticipantMode,
  type ManagedParticipantParking,
  type ManagedParticipantPreparedInput,
  type ManagedParticipantRequest,
  type ManagedParticipantRetirement,
  type ManagedParticipantState,
  type ManagedParticipantTurnStatus,
  type ThreadGoal,
} from '../../codex-thread-core/dist/index.js'

import {
  AcpProcessClient,
  isAcpQuotaError,
  parseAcpExecutorErrorChunk,
  verifyAgyBinary,
  type AcpAgentProfile,
  type AcpAuthMode,
  type AcpPermissionAudit,
  type AcpSessionUpdateEvent,
} from './acp-client.js'
import { ParticipantMcpBridge, type McpBridgeCallMeta } from './mcp-bridge.js'
import { materializeTrustedRules, type TrustedRuleSection } from './rules-materializer.js'
import {
  HostWorkspaceExecutionRunner,
  WORKSPACE_EXEC_TOOL_SPEC,
} from './workspace-exec-runner.js'

const STATE_FILENAME = '.rh-acp-state.json'
const ISOLATED_HOME_DIRNAME = '.rh-agy-home'

export interface AntigravityAcpBoundaryOptions {
  readonly expectedBinarySha256?: string
  readonly expectedModel: string
  readonly reasoningEffort: string
  readonly helperReasoningEffort?: string
  readonly authMode: AcpAuthMode
  readonly agyHome?: string
  readonly geminiApiKey?: string
  readonly geminiBaseUrl?: string
  readonly agentProfile?: AcpAgentProfile
  readonly readOnlyRoots?: readonly string[]
  readonly shellBinPath?: string
  readonly pythonModulePath?: string
  readonly networkAccess?: boolean
  readonly includeWorkspaceExecTool?: boolean
  readonly controlRequestTimeoutMs?: number
  readonly managedDynamicToolExclusions?: CodexAppServerBoundaryOptions['managedDynamicToolExclusions']
  readonly dynamicToolHandler?: CodexAppServerBoundaryOptions['dynamicToolHandler']
  readonly isIndependentDynamicToolRead?: CodexAppServerBoundaryOptions['isIndependentDynamicToolRead']
  readonly prepareManagedHelperTool?: CodexAppServerBoundaryOptions['prepareManagedHelperTool']
  readonly onManagedToolParkedBeforeDispatch?: CodexAppServerBoundaryOptions['onManagedToolParkedBeforeDispatch']
  readonly preflightDynamicToolCall?: CodexAppServerBoundaryOptions['preflightDynamicToolCall']
  readonly onGoalTermination?: CodexAppServerBoundaryOptions['onGoalTermination']
  readonly onMissionFence?: CodexAppServerBoundaryOptions['onMissionFence']
  readonly onNativeMaterialObserved?: CodexAppServerBoundaryOptions['onNativeMaterialObserved']
  readonly onManagedParticipantIdentityMaterialized?: CodexAppServerBoundaryOptions['onManagedParticipantIdentityMaterialized']
  readonly onManagedParticipantBeforeRelease?: CodexAppServerBoundaryOptions['onManagedParticipantBeforeRelease']
  readonly mayReleaseManagedParticipant?: CodexAppServerBoundaryOptions['mayReleaseManagedParticipant']
  readonly onParticipantInputOpportunity?: CodexAppServerBoundaryOptions['onParticipantInputOpportunity']
  readonly onManagedHelperInputOpportunity?: CodexAppServerBoundaryOptions['onManagedHelperInputOpportunity']
  readonly onGoalEpochDiagnostic?: CodexAppServerBoundaryOptions['onGoalEpochDiagnostic']
  readonly onExecutionObservation?: CodexAppServerBoundaryOptions['onExecutionObservation']
  readonly onPermissionDecision?: (decision: AcpPermissionAudit) => void
}

interface PersistedTurnItem {
  readonly id: string
  readonly type: 'agentMessage' | 'reasoning'
  readonly phase?: 'commentary' | 'partial_answer' | 'final_answer'
  text?: string
  summary?: string[]
}

interface PersistedTurn {
  readonly id: string
  status: ManagedParticipantTurnStatus
  quotaFailure?: true
  incompleteOutputFailure?: true
  readonly items: PersistedTurnItem[]
}

interface PersistedDeliveredInput {
  readonly deliveryId: string
  readonly text: string
  readonly inputKind?: 'runtime_policy'
  readonly locator: ManagedParticipantInputLocator
  state: 'prepared' | 'accepted'
  turnId: string | null
}

interface PersistedAcpState {
  readonly version: 1
  sessionId: string | null
  executionId: string | null
  custodyId: string | null
  mode: ManagedParticipantMode
  lifecycle: ManagedParticipantState['lifecycle']
  objective: string
  goal: ThreadGoal | null
  unsubmittedInitialTurnSha256?: string
  runtimePolicyText?: string
  selectedModelId?: string
  nextInputOrdinal: number
  turns: PersistedTurn[]
  deliveredInputs: Record<string, PersistedDeliveredInput>
  closedCustodies: ManagedParticipantClosedCustody[]
}

const WORKSPACE_EXEC_GUIDANCE = [
  'Workspace file editing and local command execution:',
  'Built-in shell, write_file, edit_file, and web fetch tools are disabled by Host containment.',
  'Use the `rh_mission_workspace_exec` MCP tool (`read_file`, `write_file`, `edit_file`, `list_dir`, `run_command`, `poll_command`, `stop_command`) for all workspace edits and local computations, and `rh_mission_calculation` for registered long-running calculations.',
].join('\n')

function writeJsonAtomicSync(targetPath: string, value: unknown): void {
  const tempPath = `${targetPath}.tmp-${process.pid}-${randomUUID().slice(0, 8)}`
  fs.writeFileSync(tempPath, JSON.stringify(value, null, 2) + '\n', { encoding: 'utf8', mode: 0o600 })
  fs.renameSync(tempPath, targetPath)
}

function defaultState(): PersistedAcpState {
  return {
    version: 1,
    sessionId: null,
    executionId: null,
    custodyId: null,
    mode: 'goal',
    lifecycle: 'active',
    objective: '',
    goal: null,
    nextInputOrdinal: 1,
    turns: [],
    deliveredInputs: {},
    closedCustodies: [],
  }
}

/**
 * Antigravity ACP implementation of `ParticipantNativeExecution` (`CodexManagedParticipantBoundary`).
 * Manages one isolated `agy acp` process, its private Unix-socket MCP bridge, Host-owned
 * `HostWorkspaceExecutionRunner` command custody, and chunked `.agents/rules/rh_*.md` delivery.
 */
export class AntigravityAcpBoundary implements CodexManagedParticipantBoundary {
  private readonly agyCliPath: string
  private readonly workspaceRoot: string
  private readonly statePath: string
  private readonly isolatedHomeDir: string
  private readonly options: AntigravityAcpBoundaryOptions
  private readonly runner: HostWorkspaceExecutionRunner

  private started = false
  private stopped = false
  private state: PersistedAcpState = defaultState()
  private currentRequest: ManagedParticipantRequest | null = null
  private mcpBridge: ParticipantMcpBridge | null = null
  private acpClient: AcpProcessClient | null = null

  private held = true
  private activeTurnId: string | null = null
  private activePromptPromise: Promise<void> | null = null
  private activePromptAbort: AbortController | null = null
  private readonly admittedCalls = new Map<string, ManagedParticipantAdmittedToolCall>()
  private blockedTools = 0
  private waitingInference = 0
  private readonly queuedPrompts: Array<{ deliveryId: string | null; text: string }> = []
  private readonly releaseWaiters = new Set<() => void>()
  private diagnosticSequence = 0
  private quotaExhausted = false
  private quotaObservedAt: string | null = null
  private quotaResetsAt: number | null = null
  private activeTurnExecutorError: {
    turnId: string
    isQuota: boolean
    resetDelaySeconds: number | null
  } | null = null
  private fatalFencePromise: Promise<void> | null = null
  private fatalFenceError: Error | null = null
  private materializedInThisIncarnation = false

  constructor(
    agyCliPath: string,
    workspaceRoot: string,
    options: AntigravityAcpBoundaryOptions,
  ) {
    if (!agyCliPath || !path.isAbsolute(agyCliPath)) {
      throw new Error('AntigravityAcpBoundary requires an absolute agyCliPath')
    }
    if (!workspaceRoot || !path.isAbsolute(workspaceRoot)) {
      throw new Error('AntigravityAcpBoundary requires an absolute workspaceRoot')
    }
    this.agyCliPath = agyCliPath
    fs.mkdirSync(workspaceRoot, { recursive: true, mode: 0o700 })
    this.workspaceRoot = fs.realpathSync(workspaceRoot)
    this.statePath = path.join(this.workspaceRoot, STATE_FILENAME)
    this.isolatedHomeDir = path.join(this.workspaceRoot, ISOLATED_HOME_DIRNAME)
    this.options = options
    this.runner = new HostWorkspaceExecutionRunner({
      workspaceRoot: this.workspaceRoot,
      readOnlyRoots: options.readOnlyRoots,
      shellBinPath: options.shellBinPath,
      pythonModulePath: options.pythonModulePath,
    })
  }

  get executionRunner(): HostWorkspaceExecutionRunner {
    return this.runner
  }

  async start(_signal?: AbortSignal): Promise<void> {
    if (this.started) return
    verifyAgyBinary(this.agyCliPath, this.options.expectedBinarySha256)
    this.stopped = false
    this.started = true
    this.runner.loadPersistedRuns()
    this.loadPersistedState()
  }

  async stop(): Promise<void> {
    this.stopped = true
    this.held = true
    this.wakeReleaseWaiters()
    if (this.activeTurnId && this.state.sessionId) {
      this.acpClient?.cancelSession(this.state.sessionId)
    }
    this.activePromptAbort?.abort('boundary_shutdown')
    if (this.activePromptPromise) {
      await raceWithTimeout(this.activePromptPromise.catch(() => undefined), 1_500)
    }
    await this.acpClient?.close()
    this.acpClient = null
    await this.mcpBridge?.close()
    this.mcpBridge = null
    await this.runner.stopRunningCommands()
    this.started = false
  }

  async waitForFatalBoundaryFence(): Promise<void> {
    await this.fatalFencePromise
    if (this.fatalFenceError) {
      throw this.fatalFenceError
    }
  }

  private loadPersistedState(): void {
    if (!fs.existsSync(this.statePath)) return
    try {
      const parsed = JSON.parse(fs.readFileSync(this.statePath, 'utf8')) as Partial<PersistedAcpState>
      if (parsed && parsed.version === 1) {
        this.state = {
          version: 1,
          sessionId: typeof parsed.sessionId === 'string' ? parsed.sessionId : null,
          executionId: typeof parsed.executionId === 'string' ? parsed.executionId : null,
          custodyId: typeof parsed.custodyId === 'string' ? parsed.custodyId : null,
          mode: parsed.mode === 'turn' ? 'turn' : 'goal',
          lifecycle: parsed.lifecycle ?? 'active',
          objective: typeof parsed.objective === 'string' ? parsed.objective : '',
          goal: parsed.goal ?? null,
          ...(typeof parsed.unsubmittedInitialTurnSha256 === 'string'
            ? { unsubmittedInitialTurnSha256: parsed.unsubmittedInitialTurnSha256 }
            : {}),
          ...(typeof parsed.runtimePolicyText === 'string' ? { runtimePolicyText: parsed.runtimePolicyText } : {}),
          ...(typeof parsed.selectedModelId === 'string' ? { selectedModelId: parsed.selectedModelId } : {}),
          nextInputOrdinal: typeof parsed.nextInputOrdinal === 'number' ? parsed.nextInputOrdinal : 1,
          turns: Array.isArray(parsed.turns) ? parsed.turns : [],
          deliveredInputs: parsed.deliveredInputs && typeof parsed.deliveredInputs === 'object' ? parsed.deliveredInputs : {},
          closedCustodies: Array.isArray(parsed.closedCustodies) ? parsed.closedCustodies : [],
        }
      }
    } catch {
      this.state = defaultState()
    }
  }

  private persistState(): void {
    writeJsonAtomicSync(this.statePath, this.state)
  }

  private wakeReleaseWaiters(): void {
    for (const waiter of this.releaseWaiters) {
      waiter()
    }
    this.releaseWaiters.clear()
  }

  private waitForRelease(signal?: AbortSignal): Promise<void> {
    if (!this.held || this.stopped) return Promise.resolve()
    return new Promise<void>((resolve, reject) => {
      const onWake = () => {
        signal?.removeEventListener('abort', onAbort)
        resolve()
      }
      const onAbort = () => {
        this.releaseWaiters.delete(onWake)
        reject(new Error('Operation aborted while participant was held'))
      }
      if (signal?.aborted) {
        reject(new Error('Operation aborted while participant was held'))
        return
      }
      signal?.addEventListener('abort', onAbort, { once: true })
      this.releaseWaiters.add(onWake)
    })
  }

  private effectiveTools(request: ManagedParticipantRequest): DynamicToolSpec[] {
    const excluded = new Set(
      this.options.managedDynamicToolExclusions &&
      this.options.managedDynamicToolExclusions.executionId === request.executionId
        ? this.options.managedDynamicToolExclusions.tools
        : [],
    )
    const tools = request.dynamicTools.filter((spec) => !excluded.has(spec.name))
    const includeWorkspaceExec =
      this.options.includeWorkspaceExecTool !== false &&
      (this.options.agentProfile ?? 'rh_standalone_role') !== 'rh_peer_readonly'
    if (includeWorkspaceExec && !tools.some((spec) => spec.name === WORKSPACE_EXEC_TOOL_SPEC.name)) {
      tools.push(WORKSPACE_EXEC_TOOL_SPEC)
    }
    return tools
  }

  private async materializeRules(request: ManagedParticipantRequest): Promise<void> {
    const readOnlyRoots = this.options.readOnlyRoots ?? []
    const resolved = resolveGoalEpochInstructions(request, readOnlyRoots)
    const sections: TrustedRuleSection[] = [
      { slug: 'instructions', content: resolved.developerInstructions },
    ]
    if (this.state.runtimePolicyText) {
      sections.push({ slug: 'policy', content: this.state.runtimePolicyText })
    }
    if ((this.options.agentProfile ?? 'rh_standalone_role') !== 'rh_peer_readonly') {
      sections.push({ slug: 'workspace_exec', content: WORKSPACE_EXEC_GUIDANCE })
    }
    await materializeTrustedRules(this.workspaceRoot, sections)
  }

  private async ensureBridgeAndClient(request: ManagedParticipantRequest): Promise<{
    bridge: ParticipantMcpBridge
    client: AcpProcessClient
  }> {
    const tools = this.effectiveTools(request)
    if (!this.mcpBridge) {
      this.mcpBridge = new ParticipantMcpBridge(tools, (toolName, args, meta) =>
        this.handleMcpToolCall(toolName, args, meta),
      )
      await this.mcpBridge.start()
    } else {
      this.mcpBridge.updateTools(tools)
    }

    if (!this.acpClient || !this.acpClient.isRunning) {
      this.acpClient = new AcpProcessClient({
        agyCliPath: this.agyCliPath,
        expectedBinarySha256: this.options.expectedBinarySha256,
        workspaceRoot: this.workspaceRoot,
        isolatedHomeDir: this.isolatedHomeDir,
        agyHome: this.options.agyHome,
        agentProfile: this.options.agentProfile ?? 'rh_standalone_role',
        allowInternalHelpers: request.allowInternalHelpers !== false,
        readOnlyRoots: this.options.readOnlyRoots,
        authMode: this.options.authMode,
        geminiApiKey: this.options.geminiApiKey,
        geminiBaseUrl: this.options.geminiBaseUrl,
        networkAccess: this.options.networkAccess,
        controlRequestTimeoutMs: this.options.controlRequestTimeoutMs,
        onSessionUpdate: (event) => this.handleSessionUpdate(event),
        onPermissionDecision: this.options.onPermissionDecision,
      })
      await this.acpClient.start()
    }
    return { bridge: this.mcpBridge, client: this.acpClient }
  }

  private handleSessionUpdate(event: AcpSessionUpdateEvent): void {
    if (!this.activeTurnId) return
    const turn = this.state.turns.find((item) => item.id === this.activeTurnId)
    if (!turn) return
    if (event.sessionUpdate === 'agent_message_chunk' && typeof event.text === 'string' && event.text.length > 0) {
      let accumulatedText = event.text
      const last = turn.items[turn.items.length - 1]
      if (last && last.type === 'agentMessage') {
        last.text = (last.text ?? '') + event.text
        accumulatedText = last.text
      } else {
        turn.items.push({
          id: `msg-${turn.id}-${turn.items.length + 1}`,
          type: 'agentMessage',
          phase: 'final_answer',
          text: event.text,
        })
      }
      const chunkParse = parseAcpExecutorErrorChunk(event.text)
      const accParse = chunkParse.isExecutorError ? chunkParse : parseAcpExecutorErrorChunk(accumulatedText)
      if (accParse.isExecutorError) {
        const prev = this.activeTurnExecutorError?.turnId === turn.id ? this.activeTurnExecutorError : null
        this.activeTurnExecutorError = {
          turnId: turn.id,
          isQuota: (prev?.isQuota ?? false) || accParse.isQuota,
          resetDelaySeconds: accParse.resetDelaySeconds ?? prev?.resetDelaySeconds ?? null,
        }
      }
      this.persistState()
    } else if (event.sessionUpdate === 'agent_thought_chunk' && typeof event.text === 'string' && event.text.length > 0) {
      const last = turn.items[turn.items.length - 1]
      if (last && last.type === 'reasoning' && Array.isArray(last.summary)) {
        const lastIdx = last.summary.length - 1
        if (lastIdx >= 0) {
          last.summary[lastIdx] = last.summary[lastIdx]! + event.text
        } else {
          last.summary.push(event.text)
        }
      } else {
        turn.items.push({
          id: `rsn-${turn.id}-${turn.items.length + 1}`,
          type: 'reasoning',
          summary: [event.text],
        })
      }
      this.persistState()
    }
  }

  private async handleMcpToolCall(
    toolName: string,
    args: Record<string, unknown>,
    meta: McpBridgeCallMeta,
  ): Promise<DynamicToolCallResult> {
    const sessionId = this.state.sessionId
    const executionId = this.state.executionId
    const custodyId = this.state.custodyId
    if (!sessionId || !executionId || !custodyId) {
      return {
        success: false,
        contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'error', error: { message: 'Participant session not materialized' } }) }],
      }
    }

    const turnId = this.activeTurnId ?? `turn-unscoped-${meta.callId}`
    const isHelperConnection = meta.isConcurrentHelper && this.currentRequest?.allowInternalHelpers === true
    const callerThreadId = isHelperConnection ? `${sessionId}:helper:${meta.connectionId}` : sessionId
    const call: DynamicToolCall = {
      threadId: callerThreadId,
      turnId,
      callId: meta.callId,
      tool: toolName,
      namespace: null,
      arguments: args,
    }
    const controller = new AbortController()
    const context: GoalEpochOperationContext = {
      signal: controller.signal,
      rootThreadId: sessionId,
      callerThreadId,
      parentThreadId: isHelperConnection ? sessionId : null,
      depth: isHelperConnection ? 1 : 0,
      turnId,
      status: isHelperConnection ? 'active' : 'root',
      grantId: null,
      assignmentId: null,
      executionId,
      mode: this.state.mode,
      rootCustodyId: custodyId,
      ...(isHelperConnection ? { internalHelper: true as const, helperCustodyId: `${custodyId}:${meta.connectionId}` } : {}),
    }

    const isWorkspaceRead =
      toolName === WORKSPACE_EXEC_TOOL_SPEC.name &&
      ['read_file', 'list_dir', 'poll_command'].includes(String(args.action ?? ''))
    const independentRead =
      isWorkspaceRead || Boolean(this.options.isIndependentDynamicToolRead?.(call, context))

    if (!independentRead && this.held) {
      if (this.state.lifecycle === 'parking' || this.state.lifecycle === 'suspended' || this.state.lifecycle === 'retired' || this.stopped) {
        const parked = await this.options.onManagedToolParkedBeforeDispatch?.(call, context, {
          pauseId: null,
          argumentsPosition: null,
        })
        if (parked) return parked
        return {
          success: false,
          contentItems: [{
            type: 'inputText',
            text: JSON.stringify({
              status: 'not_executed',
              error: { code: 'participant_execution_paused', message: 'Participant execution is held/paused' },
            }),
          }],
        }
      }
      this.blockedTools += 1
      try {
        await this.waitForRelease(controller.signal)
      } finally {
        this.blockedTools = Math.max(0, this.blockedTools - 1)
      }
      const lifecycleAfterWait = this.state.lifecycle as ManagedParticipantState['lifecycle']
      if (this.stopped || lifecycleAfterWait === 'suspended' || lifecycleAfterWait === 'retired') {
        return {
          success: false,
          contentItems: [{
            type: 'inputText',
            text: JSON.stringify({
              status: 'not_executed',
              error: { code: 'participant_execution_paused', message: 'Participant stopped before tool dispatch' },
            }),
          }],
        }
      }
    }

    if (toolName === WORKSPACE_EXEC_TOOL_SPEC.name) {
      const admittedKey = `${turnId}\0${meta.callId}`
      this.admittedCalls.set(admittedKey, {
        turnId,
        callId: meta.callId,
        toolName,
        handler: 'other',
      })
      try {
        return await this.runner.executeToolCall(args, turnId, custodyId)
      } finally {
        this.admittedCalls.delete(admittedKey)
      }
    }

    if (this.options.preflightDynamicToolCall) {
      const preflight = await this.options.preflightDynamicToolCall(call, context)
      if (preflight !== null) return preflight
    }

    if (!this.options.dynamicToolHandler) {
      return {
        success: false,
        contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'error', error: { message: 'No dynamicToolHandler configured' } }) }],
      }
    }

    const admittedKey = `${turnId}\0${meta.callId}`
    this.admittedCalls.set(admittedKey, {
      turnId,
      callId: meta.callId,
      toolName,
      handler: 'dynamic',
    })
    try {
      const result = await this.options.dynamicToolHandler(call, context)
      if (result.nativeCalculationLaunch) {
        this.runner.launchCalculationDirective(result.nativeCalculationLaunch, turnId, custodyId)
        const { nativeCalculationLaunch: _stripped, ...wireSafe } = result
        return wireSafe
      }
      return result
    } finally {
      this.admittedCalls.delete(admittedKey)
    }
  }

  private buildInitialPrompt(
    request: ManagedParticipantRequest,
    objective: string,
    initialContextText: string | null,
    initialInput?: ManagedParticipantInput,
  ): string {
    const sections: string[] = []
    if (initialContextText) {
      sections.push(initialContextText)
    }
    if (request.mode === 'turn' && initialInput) {
      sections.push(initialInput.text)
    } else if (objective) {
      sections.push(`Objective:\n${objective}`)
    }
    return sections.join('\n\n')
  }

  private emitDiagnostic(
    kind: GoalEpochDiagnosticEvent['kind'],
    fields: Partial<Omit<GoalEpochDiagnosticEvent, 'sequence' | 'kind' | 'rootThreadId'>>,
  ): void {
    if (!this.options.onGoalEpochDiagnostic || !this.state.sessionId) return
    this.diagnosticSequence += 1
    this.options.onGoalEpochDiagnostic({
      sequence: this.diagnosticSequence,
      kind,
      rootThreadId: this.state.sessionId,
      activeTurnId: this.activeTurnId,
      turnId: this.activeTurnId,
      priorGoalStatus: null,
      newGoalStatus: null,
      transitionSource: 'app_server_notification',
      transitionCategory: null,
      appServerEventCategory: null,
      errorCategory: null,
      errorSubtype: null,
      errorClass: null,
      errorCode: null,
      errorWillRetry: null,
      errorAssociatedWithRootTurn: null,
      sameTurnActivityAfterError: null,
      sameTurnActivityAfterBlocked: null,
      compactionEventCategory: null,
      blockedRecoveredWithoutHostIntervention: null,
      rootTurnTerminalStatus: null,
      hostTurnInterruptRequested: false,
      ...fields,
    })
  }

  private async handleQuotaFailure(
    sessionId: string,
    turnId: string,
    turn: PersistedTurn,
    resetDelaySeconds: number | null,
  ): Promise<void> {
    turn.status = 'failed'
    turn.quotaFailure = true
    this.quotaExhausted = true
    this.quotaObservedAt = new Date().toISOString()
    this.quotaResetsAt =
      resetDelaySeconds !== null ? Math.floor(Date.now() / 1000) + Math.ceil(resetDelaySeconds) : null
    const priorStatus = this.state.goal?.status ?? null
    if (this.state.goal) {
      this.state.goal = { ...this.state.goal, status: 'usageLimited', updatedAt: Date.now() }
    }
    this.persistState()
    const subtype: GoalEpochDiagnosticErrorSubtype = 'usageLimitExceeded'
    this.emitDiagnostic('app_server_error', {
      turnId,
      priorGoalStatus: priorStatus,
      newGoalStatus: 'usageLimited',
      errorCategory: 'app_server_turn_error',
      errorSubtype: subtype,
      errorClass: 'TurnError',
      errorCode: 429,
      errorWillRetry: false,
      errorAssociatedWithRootTurn: true,
      rootTurnTerminalStatus: 'failed',
    })
    await this.options.onGoalTermination?.({
      threadId: sessionId,
      turnId,
      reason: 'usage_limited',
      containmentScope: 'goal_local',
    })
  }

  private dispatchPromptTurn(promptText: string, deliveryId: string | null): string {
    const sessionId = this.state.sessionId
    const client = this.acpClient
    if (!sessionId || !client) {
      throw new Error('Cannot dispatch ACP prompt before session is initialized')
    }
    const turnId = `turn-${randomUUID()}`
    const turn: PersistedTurn = { id: turnId, status: 'inProgress', items: [] }
    this.state.turns.push(turn)
    if (deliveryId && this.state.deliveredInputs[deliveryId]) {
      this.state.deliveredInputs[deliveryId]!.turnId = turnId
    }
    this.activeTurnId = turnId
    this.activeTurnExecutorError = null
    this.persistState()

    const abort = new AbortController()
    this.activePromptAbort = abort

    let run!: Promise<void>
    run = (async () => {
      try {
        const res = await client.prompt(sessionId, promptText, abort.signal)
        const executorError =
          this.activeTurnExecutorError?.turnId === turnId ? this.activeTurnExecutorError : null
        if (res.stopReason === 'cancelled') {
          turn.status = 'interrupted'
          this.persistState()
          this.emitDiagnostic('root_turn_terminal', {
            turnId,
            activeTurnId: null,
            rootTurnTerminalStatus: 'interrupted',
          })
        } else if (executorError) {
          if (executorError.isQuota) {
            await this.handleQuotaFailure(sessionId, turnId, turn, executorError.resetDelaySeconds)
          } else {
            turn.status = 'failed'
            this.persistState()
            this.emitDiagnostic('app_server_error', {
              turnId,
              errorCategory: 'app_server_turn_error',
              errorSubtype: 'other',
              errorClass: 'TurnError',
              errorWillRetry: false,
              errorAssociatedWithRootTurn: true,
              rootTurnTerminalStatus: 'failed',
            })
          }
        } else {
          turn.status = 'completed'
          this.persistState()
          this.emitDiagnostic('root_turn_terminal', {
            turnId,
            activeTurnId: null,
            rootTurnTerminalStatus: 'completed',
          })
        }
      } catch (error) {
        const executorError =
          this.activeTurnExecutorError?.turnId === turnId ? this.activeTurnExecutorError : null
        if (isAcpQuotaError(error) || executorError?.isQuota) {
          const errorText = error instanceof Error ? error.message : String(error)
          const parsedDelay =
            executorError?.resetDelaySeconds ??
            parseAcpExecutorErrorChunk(`⚠ agent executor error: ${errorText}`).resetDelaySeconds
          await this.handleQuotaFailure(sessionId, turnId, turn, parsedDelay)
        } else if (abort.signal.aborted || this.stopped) {
          turn.status = 'interrupted'
          this.persistState()
        } else {
          turn.status = 'failed'
          this.persistState()
          this.emitDiagnostic('app_server_error', {
            turnId,
            errorCategory: 'app_server_turn_error',
            errorSubtype: 'other',
            errorClass: 'TurnError',
            errorWillRetry: false,
            errorAssociatedWithRootTurn: true,
            rootTurnTerminalStatus: 'failed',
          })
        }
      } finally {
        if (this.activeTurnExecutorError?.turnId === turnId) {
          this.activeTurnExecutorError = null
        }
        if (this.activeTurnId === turnId) {
          this.activeTurnId = null
        }
        if (this.activePromptAbort === abort) {
          this.activePromptAbort = null
        }
        if (this.activePromptPromise === run) {
          this.activePromptPromise = null
        }
        if (!this.stopped && !this.held && this.state.sessionId && this.state.executionId) {
          if (this.queuedPrompts.length > 0 && !this.quotaExhausted) {
            const next = this.queuedPrompts.shift()!
            this.waitingInference = Math.max(0, this.waitingInference - 1)
            this.dispatchPromptTurn(next.text, next.deliveryId)
          } else {
            void this.options.onParticipantInputOpportunity?.({
              threadId: this.state.sessionId,
              executionId: this.state.executionId,
              mode: this.state.mode,
            })
          }
        }
      }
    })()

    this.activePromptPromise = run
    return turnId
  }

  private flushQueuedPromptsIfReady(): void {
    if (this.held || this.stopped || this.quotaExhausted || this.activeTurnId !== null) return
    if (this.queuedPrompts.length === 0) return
    const next = this.queuedPrompts.shift()!
    this.waitingInference = Math.max(0, this.waitingInference - 1)
    this.dispatchPromptTurn(next.text, next.deliveryId)
  }

  async startManagedParticipant(
    request: ManagedParticipantRequest,
    signal?: AbortSignal,
  ): Promise<ManagedParticipantIdentity> {
    if (!this.started) await this.start(signal)
    this.currentRequest = request
    await this.materializeRules(request)
    const { bridge, client } = await this.ensureBridgeAndClient(request)

    const session = await client.newSession([bridge.mcpServerConfig()], signal)
    const selectedModelId = await client.selectAndVerifyModel(
      session,
      this.options.expectedModel,
      this.options.reasoningEffort,
      signal,
    )

    const now = Date.now()
    const custodyId = randomUUID()
    this.held = true
    this.materializedInThisIncarnation = true
    this.state = {
      ...this.state,
      sessionId: session.sessionId,
      executionId: request.executionId,
      custodyId,
      mode: request.mode,
      lifecycle: 'active',
      objective: request.objective,
      selectedModelId,
      goal:
        request.mode === 'goal'
          ? {
              threadId: session.sessionId,
              objective: request.objective,
              status: 'active',
              tokensUsed: 0,
              timeUsedSeconds: 0,
              createdAt: now,
              updatedAt: now,
            }
          : null,
    }
    this.persistState()

    let objective = request.objective
    let initialContextText = request.initialContextText ?? null
    let initialInput = request.initialInput
    let deferInitialActivation = false

    const content = await this.options.onManagedParticipantIdentityMaterialized?.({
      threadId: session.sessionId,
      executionId: request.executionId,
      mode: request.mode,
      workspaceRoot: this.workspaceRoot,
      activation: 'initial',
      objective: request.objective,
      custodyId,
    })
    if (content) {
      if (content.objective !== undefined) {
        objective = content.objective
        this.state.objective = objective
        if (this.state.goal) {
          this.state.goal = { ...this.state.goal, objective, updatedAt: Date.now() }
        }
      }
      if (content.initialContextText !== undefined) {
        initialContextText = content.initialContextText
      }
      if (content.initialInput !== undefined) {
        initialInput = content.initialInput
      }
      if (content.deferInitialActivation === true) {
        deferInitialActivation = true
      }
    }

    if (deferInitialActivation && initialInput) {
      this.state.unsubmittedInitialTurnSha256 = managedInitialTurnDigest(initialInput)
    } else {
      delete this.state.unsubmittedInitialTurnSha256
    }
    this.persistState()

    await this.options.onManagedParticipantBeforeRelease?.({
      threadId: session.sessionId,
      executionId: request.executionId,
      mode: request.mode,
      custodyId,
    })

    const canRelease = !deferInitialActivation && this.options.mayReleaseManagedParticipant?.() !== false
    const promptText = this.buildInitialPrompt(request, objective, initialContextText, initialInput)
    if (canRelease) {
      this.held = false
      if (promptText.trim()) {
        this.dispatchPromptTurn(promptText, initialInput?.deliveryId ?? null)
      }
    } else if (promptText.trim()) {
      this.queuedPrompts.push({ text: promptText, deliveryId: initialInput?.deliveryId ?? null })
      this.waitingInference += 1
    }

    return {
      threadId: session.sessionId,
      executionId: request.executionId,
      mode: request.mode,
    }
  }

  async findMaterializedManagedParticipant(
    request: ManagedParticipantRequest,
    _signal?: AbortSignal,
  ): Promise<ManagedParticipantIdentity | null> {
    if (!this.started) this.loadPersistedState()
    if (this.state.sessionId && this.state.executionId === request.executionId) {
      return {
        threadId: this.state.sessionId,
        executionId: this.state.executionId,
        mode: this.state.mode,
      }
    }
    return null
  }

  async recoverManagedParticipant(
    threadId: string,
    request: ManagedParticipantRequest,
    signal?: AbortSignal,
  ): Promise<ManagedParticipantState> {
    if (!this.started) await this.start(signal)
    this.currentRequest = request
    await this.materializeRules(request)
    const { bridge, client } = await this.ensureBridgeAndClient(request)

    const session = await client.resumeSession(threadId, [bridge.mcpServerConfig()], signal)
    const selectedModelId = await client.selectAndVerifyModel(
      session,
      this.options.expectedModel,
      this.options.reasoningEffort,
      signal,
    )

    const custodyId = randomUUID()
    this.held = true
    this.materializedInThisIncarnation = true
    this.state = {
      ...this.state,
      sessionId: session.sessionId,
      executionId: request.executionId,
      custodyId,
      mode: request.mode,
      objective: request.objective,
      selectedModelId,
      lifecycle: this.state.lifecycle === 'retired' ? 'retired' : 'suspended',
    }
    this.persistState()

    await this.options.onManagedParticipantIdentityMaterialized?.({
      threadId: session.sessionId,
      executionId: request.executionId,
      mode: request.mode,
      workspaceRoot: this.workspaceRoot,
      activation: 'recover',
      objective: request.objective,
      custodyId,
      nativeGoalState: this.state.goal ? 'present' : 'absent',
    })

    return this.readManagedParticipantState(session.sessionId, signal)
  }

  async resumeManagedParticipant(
    threadId: string,
    request: ManagedParticipantRequest,
    signal?: AbortSignal,
  ): Promise<ManagedParticipantIdentity> {
    if (!this.started) await this.start(signal)
    this.currentRequest = request
    await this.materializeRules(request)
    const { bridge, client } = await this.ensureBridgeAndClient(request)

    const session = await client.resumeSession(threadId, [bridge.mcpServerConfig()], signal)
    const selectedModelId = await client.selectAndVerifyModel(
      session,
      this.options.expectedModel,
      this.options.reasoningEffort,
      signal,
    )

    const custodyId = this.state.custodyId ?? randomUUID()
    this.held = true
    this.state = {
      ...this.state,
      sessionId: session.sessionId,
      executionId: request.executionId,
      custodyId,
      mode: request.mode,
      objective: request.objective,
      selectedModelId,
      lifecycle: 'active',
    }
    if (request.mode === 'goal') {
      const now = Date.now()
      this.state.goal = this.state.goal
        ? { ...this.state.goal, objective: request.objective, status: 'active', updatedAt: now }
        : {
            threadId: session.sessionId,
            objective: request.objective,
            status: 'active',
            tokensUsed: 0,
            timeUsedSeconds: 0,
            createdAt: now,
            updatedAt: now,
          }
    }
    this.persistState()

    if (!this.materializedInThisIncarnation) {
      this.materializedInThisIncarnation = true
      await this.options.onManagedParticipantIdentityMaterialized?.({
        threadId: session.sessionId,
        executionId: request.executionId,
        mode: request.mode,
        workspaceRoot: this.workspaceRoot,
        activation: 'resume',
        objective: request.objective,
        custodyId,
        nativeGoalState: this.state.goal ? 'present' : 'absent',
      })
    }

    await this.options.onManagedParticipantBeforeRelease?.({
      threadId: session.sessionId,
      executionId: request.executionId,
      mode: request.mode,
      custodyId,
    })

    if (this.options.mayReleaseManagedParticipant?.() !== false) {
      this.held = false
      this.quotaExhausted = false
      this.quotaResetsAt = null
      this.wakeReleaseWaiters()
      this.flushQueuedPromptsIfReady()
    }

    return {
      threadId: session.sessionId,
      executionId: request.executionId,
      mode: request.mode,
    }
  }

  private scanInternalHelpers(rootThreadId: string): ManagedParticipantState[] {
    const brainDir = path.join(this.isolatedHomeDir, '.rh-gemini', 'rh-mission-cli', 'brain')
    if (!fs.existsSync(brainDir)) return []
    let entries: fs.Dirent[]
    try {
      entries = fs.readdirSync(brainDir, { withFileTypes: true })
    } catch {
      return []
    }
    const now = new Date().toISOString()
    const helpers: ManagedParticipantState[] = []
    for (const entry of entries) {
      if (!entry.isDirectory()) continue
      if (entry.name === rootThreadId) continue
      const helperId = entry.name
      helpers.push({
        threadId: helperId,
        executionId: this.state.executionId ?? '',
        mode: 'turn',
        goal: null,
        threadStatus: 'idle',
        activeTurnId: null,
        descendants: [],
        nativeMaterialObservations: [],
        internalHelperParentThreadId: rootThreadId,
        internalHelperClosed: false,
        freshness: 'fresh',
        observedAt: now,
        readErrors: [],
        lifecycle: this.state.lifecycle,
        pendingOwnerOperations: 0,
        uncertainInputs: [],
        commands: [],
        commandCoverage: 'connection_lifetime',
        latestTurn: null,
        control: {
          executionId: this.state.executionId ?? '',
          custodyId: `${this.state.custodyId ?? 'none'}:helper:${helperId}`,
          commandSequence: 0,
          held: this.held,
          admittedTools: 0,
          admittedToolCalls: [],
          unresolvedCodeModeExecutions: [],
          activeInference: 0,
          activeOwnerOperations: 0,
          blockedTools: 0,
          waitingInference: 0,
        },
      })
    }
    return helpers
  }

  private buildControl(): ManagedParticipantControl {
    const admittedToolCalls = [...this.admittedCalls.values()]
    const helpers = this.state.sessionId ? this.scanInternalHelpers(this.state.sessionId) : []
    return {
      executionId: this.state.executionId ?? '',
      custodyId: this.state.custodyId ?? '',
      commandSequence: this.runner.currentCommandSequence,
      held: this.held,
      admittedTools: admittedToolCalls.length,
      admittedToolCalls,
      unresolvedCodeModeExecutions: [],
      activeInference: this.activeTurnId ? 1 : 0,
      activeOwnerOperations: 0,
      blockedTools: this.blockedTools,
      waitingInference: this.waitingInference,
      helpersCoverage: 'current_family_incarnation',
      helperGeneration: 1,
      helperMembers: helpers.map((helper) => ({
        threadId: helper.threadId,
        parentThreadId: this.state.sessionId ?? '',
        custodyId: helper.control?.custodyId ?? '',
      })),
      familyAdmittedTools: admittedToolCalls.length,
      familyActiveInference: this.activeTurnId ? 1 : 0,
      familyWaitingInference: this.waitingInference,
      familyActiveOwnerOperations: 0,
    }
  }

  async readManagedHelperMembership(
    rootThreadId: string,
    _signal: AbortSignal,
  ): Promise<ManagedParticipantControl | null> {
    if (!this.state.sessionId || this.state.sessionId !== rootThreadId) return null
    return this.buildControl()
  }

  async readManagedParticipantState(
    threadId: string,
    _signal?: AbortSignal,
  ): Promise<ManagedParticipantState> {
    const resolvedThreadId = this.state.sessionId ?? threadId
    const lastTurn = this.state.turns.length > 0 ? this.state.turns[this.state.turns.length - 1]! : null
    const internalHelpers = this.scanInternalHelpers(resolvedThreadId)
    return {
      threadId: resolvedThreadId,
      executionId: this.state.executionId ?? '',
      mode: this.state.mode,
      goal: this.state.goal,
      threadStatus: this.activeTurnId ? 'running' : 'idle',
      activeTurnId: this.activeTurnId,
      descendants: internalHelpers.map((helper) => ({
        threadId: helper.threadId,
        parentThreadId: resolvedThreadId,
        activeTurnId: null,
        status: 'complete',
      })),
      nativeMaterialObservations: [],
      ...(this.state.unsubmittedInitialTurnSha256
        ? { unsubmittedInitialTurnSha256: this.state.unsubmittedInitialTurnSha256 }
        : {}),
      internalHelpers,
      freshness: 'fresh',
      observedAt: new Date().toISOString(),
      readErrors: [],
      lifecycle: this.state.lifecycle,
      pendingOwnerOperations: 0,
      uncertainInputs: [],
      commands: this.runner.getCommandsSnapshot(),
      commandCoverage: this.state.lifecycle === 'retired' ? 'closed_custody' : 'connection_lifetime',
      latestTurn: lastTurn
        ? {
            id: lastTurn.id,
            status: lastTurn.status,
            ...(lastTurn.quotaFailure ? { quotaFailure: true as const } : {}),
            ...(lastTurn.incompleteOutputFailure ? { incompleteOutputFailure: true as const } : {}),
          }
        : null,
      control: this.buildControl(),
    }
  }

  restoreClosedManagedCustody(
    _threadId: string,
    records: readonly ManagedParticipantClosedCustody[],
    _priorCustodyId?: string | null,
  ): void {
    const byId = new Map(this.state.closedCustodies.map((item) => [item.custodyId, item]))
    for (const record of records) {
      byId.set(record.custodyId, record)
    }
    this.state.closedCustodies = [...byId.values()]
    this.persistState()
  }

  async listManagedParticipantItems(
    _threadId: string,
    request?: ManagedParticipantItemPageRequest,
    _signal?: AbortSignal,
  ): Promise<ManagedParticipantItemPage> {
    let flat: Array<{ turnId: string; item: Record<string, unknown> }> = []
    for (const turn of this.state.turns) {
      if (request?.turnId && turn.id !== request.turnId) continue
      for (const item of turn.items) {
        flat.push({ turnId: turn.id, item: { ...item } })
      }
    }
    if (request?.sortDirection === 'desc') {
      flat = flat.reverse()
    }
    const offset = request?.cursor ? Math.max(0, Number.parseInt(request.cursor, 10) || 0) : 0
    const limit = request?.limit && request.limit > 0 ? request.limit : 100
    const page = flat.slice(offset, offset + limit)
    const nextOffset = offset + page.length
    return {
      data: page,
      nextCursor: nextOffset < flat.length ? String(nextOffset) : null,
      backwardsCursor: offset > 0 ? String(Math.max(0, offset - limit)) : null,
    }
  }

  async listRetainedParticipantItems(
    threadId: string,
    _request: ManagedParticipantRequest,
    page?: ManagedParticipantItemPageRequest,
    signal?: AbortSignal,
  ): Promise<ManagedParticipantItemPage> {
    if (!this.started) this.loadPersistedState()
    return this.listManagedParticipantItems(threadId, page, signal)
  }

  async listRetainedInternalHelperItems(
    _rootThreadId: string,
    _threadId: string,
    _request: ManagedParticipantRequest,
    _page?: ManagedParticipantItemPageRequest,
    _signal?: AbortSignal,
  ): Promise<ManagedParticipantItemPage> {
    return { data: [], nextCursor: null, backwardsCursor: null }
  }

  async readRetainedParticipantTurnStatus(
    _rootThreadId: string,
    _threadId: string,
    _request: ManagedParticipantRequest,
    turnId: string,
    _signal?: AbortSignal,
  ): Promise<ManagedParticipantTurnStatus | null> {
    if (!this.started) this.loadPersistedState()
    const turn = this.state.turns.find((item) => item.id === turnId)
    return turn ? turn.status : null
  }

  async presentParticipantInput(
    threadId: string,
    input: ManagedParticipantInput,
    options?: ManagedParticipantInputOptions,
  ): Promise<ManagedParticipantInputResult> {
    const resolvedThreadId = this.state.sessionId ?? threadId
    const executionId = this.state.executionId ?? ''
    const custodyId = this.state.custodyId ?? ''

    const existing = this.state.deliveredInputs[input.deliveryId]
    if (existing && existing.state === 'accepted') {
      return {
        state: 'accepted',
        deliveryId: input.deliveryId,
        nativeTurnId: existing.turnId,
        nativeInputId: existing.locator.nativeItemId,
        reason: null,
      }
    }

    if (options?.afterInterruptedTurn) {
      if (options.afterInterruptedTurn.quotaFailure === true && options.afterInterruptedTurn.incompleteOutputFailure === true) {
        throw new Error('interrupted turn continuation requires its original bounded root')
      }
      const admitted = await options.afterInterruptedTurn.admit()
      if (!admitted) {
        return {
          state: 'unavailable',
          deliveryId: input.deliveryId,
          nativeTurnId: null,
          nativeInputId: null,
          reason: 'continuation_not_admitted',
        }
      }
    }

    const ordinal = this.state.nextInputOrdinal
    this.state.nextInputOrdinal += 1
    const locator: ManagedParticipantInputLocator = options?.prepared ?? {
      version: 1,
      threadId: resolvedThreadId,
      executionId,
      custodyId,
      deliveryId: input.deliveryId,
      nativeItemId: `acp-input-${ordinal}-${randomUUID().slice(0, 8)}`,
      sourceName: input.inputKind === 'runtime_policy' ? 'rh_02_policy' : 'acp_prompt',
      byteOffset: 0,
      nextOrdinal: ordinal,
      ...(input.inputKind ? { inputKind: input.inputKind } : {}),
    }

    this.state.deliveredInputs[input.deliveryId] = {
      deliveryId: input.deliveryId,
      text: input.text,
      ...(input.inputKind ? { inputKind: input.inputKind } : {}),
      locator,
      state: 'prepared',
      turnId: null,
    }
    this.persistState()

    if (options?.onPrepared) {
      await options.onPrepared(locator)
    }

    if (input.inputKind === 'runtime_policy') {
      this.state.runtimePolicyText = input.text
      if (this.currentRequest) {
        await this.materializeRules(this.currentRequest)
      } else {
        await materializeTrustedRules(this.workspaceRoot, [{ slug: 'policy', content: input.text }])
      }
      this.state.deliveredInputs[input.deliveryId]!.state = 'accepted'
      this.persistState()
      return {
        state: 'accepted',
        deliveryId: input.deliveryId,
        nativeTurnId: null,
        nativeInputId: locator.nativeItemId,
        reason: null,
      }
    }

    // Clear unsubmitted initial turn marker once initial input is delivered.
    if (this.state.unsubmittedInitialTurnSha256 === managedInitialTurnDigest(input)) {
      delete this.state.unsubmittedInitialTurnSha256
    }

    this.state.deliveredInputs[input.deliveryId]!.state = 'accepted'
    if (options?.requireHeld || this.held || this.activeTurnId !== null || !this.acpClient?.isRunning) {
      this.queuedPrompts.push({ deliveryId: input.deliveryId, text: input.text })
      this.waitingInference += 1
      this.persistState()
      return {
        state: 'accepted',
        deliveryId: input.deliveryId,
        nativeTurnId: null,
        nativeInputId: locator.nativeItemId,
        reason: null,
      }
    }

    const turnId = this.dispatchPromptTurn(input.text, input.deliveryId)
    return {
      state: 'accepted',
      deliveryId: input.deliveryId,
      nativeTurnId: turnId,
      nativeInputId: locator.nativeItemId,
      reason: null,
    }
  }

  async reconcileParticipantInput(
    _threadId: string,
    deliveryId: string,
    _cursor?: string | null,
    prepared?: ManagedParticipantPreparedInput,
  ): Promise<ManagedParticipantInputReconciliation> {
    const entry = this.state.deliveredInputs[deliveryId]
    if (entry && entry.state === 'accepted') {
      return {
        result: {
          state: 'accepted',
          deliveryId,
          nativeTurnId: entry.turnId,
          nativeInputId: entry.locator.nativeItemId,
          reason: null,
        },
        nextCursor: null,
      }
    }
    if (prepared && prepared.inputKind === 'runtime_policy') {
      this.state.runtimePolicyText = prepared.text
      if (this.currentRequest) {
        await this.materializeRules(this.currentRequest)
      } else {
        await materializeTrustedRules(this.workspaceRoot, [{ slug: 'policy', content: prepared.text }])
      }
      this.state.deliveredInputs[deliveryId] = {
        deliveryId,
        text: prepared.text,
        inputKind: 'runtime_policy',
        locator: prepared.locator,
        state: 'accepted',
        turnId: null,
      }
      this.persistState()
      return {
        result: {
          state: 'accepted',
          deliveryId,
          nativeTurnId: null,
          nativeInputId: prepared.locator.nativeItemId,
          reason: null,
        },
        nextCursor: null,
      }
    }
    return {
      result: {
        state: 'unavailable',
        deliveryId,
        nativeTurnId: null,
        nativeInputId: null,
        reason: 'delivery_not_found',
      },
      nextCursor: null,
    }
  }

  async readCapacity(
    _signal?: AbortSignal,
    _options?: { liveAllowance: true },
  ): Promise<ManagedCapacityObservation> {
    return {
      observedAt: this.quotaObservedAt ?? new Date().toISOString(),
      accountId: null,
      buckets: [
        {
          limitId: 'antigravity_acp',
          limitName: 'Antigravity ACP',
          primary: {
            usedPercent: this.quotaExhausted ? 100 : 0,
            windowDurationMins: null,
            resetsAt: this.quotaExhausted ? this.quotaResetsAt : null,
          },
          secondary: null,
          rateLimitReachedType: this.quotaExhausted ? 'usage_limit_exceeded' : null,
          spendControlReached: null,
          credits: null,
          individualLimit: null,
        },
      ],
      resetCreditCount: null,
      modelAcceptance: 'unverified',
    }
  }

  async holdManagedParticipant(_threadId: string): Promise<ManagedParticipantControl> {
    this.held = true
    return this.buildControl()
  }

  async releaseManagedParticipant(_threadId: string): Promise<ManagedParticipantControl> {
    if (this.options.mayReleaseManagedParticipant?.() === false) {
      this.held = true
      return this.buildControl()
    }
    this.held = false
    this.wakeReleaseWaiters()
    this.flushQueuedPromptsIfReady()
    return this.buildControl()
  }

  async captureManagedCommandScope(_threadId: string): Promise<ManagedParticipantCommandScope> {
    return this.runner.captureScope(this.state.executionId ?? '', this.state.custodyId ?? '')
  }

  async listManagedCommands(
    _threadId: string,
    request: ManagedParticipantCommandPageRequest,
    _signal?: AbortSignal,
  ): Promise<ManagedParticipantCommandPage> {
    return this.runner.listCommands(this.state.executionId ?? '', this.state.custodyId ?? '', request)
  }

  async controlManagedCommand(
    _threadId: string,
    operation: ManagedParticipantCommandOperation,
  ): Promise<ManagedParticipantCommandOutcome> {
    return this.runner.controlCommand(this.state.executionId ?? '', this.state.custodyId ?? '', operation)
  }

  async controlManagedCodeMode(
    _threadId: string,
    operation: ManagedParticipantCodeModeOperation,
  ): Promise<ManagedParticipantCodeModeOutcome> {
    return {
      executionId: this.state.executionId ?? '',
      custodyId: operation.custodyId,
      operationId: operation.operationId,
      state: 'absent',
      reason: 'code_mode_not_applicable_for_antigravity_acp',
      result: null,
    }
  }

  async parkManagedParticipant(
    threadId: string,
    reason: 'operator_stop' | 'usage_limited',
    _plannedPauseId?: string,
    continuingLocalCommands?: readonly ManagedParticipantContinuingCommand[],
  ): Promise<ManagedParticipantParking> {
    this.held = true
    this.state.lifecycle = 'parking'
    this.persistState()
    this.wakeReleaseWaiters()

    const sessionId = this.state.sessionId ?? threadId
    if (this.activeTurnId && this.acpClient?.isRunning) {
      this.acpClient.cancelSession(sessionId)
      if (this.activePromptPromise) {
        await raceWithTimeout(this.activePromptPromise.catch(() => undefined), 3_000)
      }
    }

    const keepProcessIds =
      reason === 'usage_limited' && continuingLocalCommands
        ? new Set(continuingLocalCommands.map((cmd) => cmd.processId))
        : new Set<string>()
    await this.runner.stopRunningCommands({ keepProcessIds })

    this.state.lifecycle = 'suspended'
    if (this.state.goal) {
      this.state.goal = {
        ...this.state.goal,
        status: reason === 'usage_limited' ? 'usageLimited' : 'paused',
        updatedAt: Date.now(),
      }
    }
    this.persistState()

    const participant = await this.readManagedParticipantState(sessionId)
    const hasContinuingLive =
      keepProcessIds.size > 0 &&
      participant.commands.some(
        (cmd) => cmd.processId !== null && keepProcessIds.has(cmd.processId) && cmd.descendantStatus !== 'settled',
      )
    return {
      state: hasContinuingLive ? 'inference_held_with_local_compute' : 'parked',
      participant,
    }
  }

  async suspendManagedParticipant(
    threadId: string,
    reason: 'operator_stop' | 'usage_limited',
  ): Promise<GoalEpochStopResult> {
    const interruptedTurnId = this.activeTurnId
    await this.parkManagedParticipant(threadId, reason)
    await this.acpClient?.close()
    this.acpClient = null
    return {
      threadId: this.state.sessionId ?? threadId,
      goal: this.state.goal,
      interruptedTurnId,
      goalCleared: false,
      descendantsContained: 0,
      appServerTerminated: true,
    }
  }

  async retireManagedParticipant(
    threadId: string,
    options?: Readonly<{ interrupt?: boolean }>,
  ): Promise<ManagedParticipantRetirement> {
    const sessionId = this.state.sessionId ?? threadId
    const interruptedTurnId = this.activeTurnId
    this.held = true
    this.state.lifecycle = 'retiring'
    this.persistState()
    this.wakeReleaseWaiters()

    if (options?.interrupt !== false && this.activeTurnId && this.acpClient?.isRunning) {
      this.acpClient.cancelSession(sessionId)
      if (this.activePromptPromise) {
        await raceWithTimeout(this.activePromptPromise.catch(() => undefined), 3_000)
      }
    }

    await this.runner.stopRunningCommands()
    await this.acpClient?.close()
    this.acpClient = null
    await this.mcpBridge?.close()
    this.mcpBridge = null

    this.state.lifecycle = 'retired'
    if (this.state.goal) {
      this.state.goal = { ...this.state.goal, status: 'complete', updatedAt: Date.now() }
    }
    if (this.state.custodyId && this.state.executionId) {
      this.state.closedCustodies.push({
        custodyId: this.state.custodyId,
        executionId: this.state.executionId,
        nativeThreadId: sessionId,
        closedAt: new Date().toISOString(),
        finalCommandSequence: this.runner.currentCommandSequence,
        commands: this.runner.getCommandsSnapshot(),
      })
    }
    this.persistState()

    const participant = await this.readManagedParticipantState(sessionId)
    return {
      state: 'retired',
      participant,
      stopResult: {
        threadId: sessionId,
        goal: this.state.goal,
        interruptedTurnId,
        goalCleared: true,
        descendantsContained: participant.descendants.length,
        appServerTerminated: true,
      },
    }
  }
}
