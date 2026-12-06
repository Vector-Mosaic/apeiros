import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import {
  AcpProcessClient,
  ParticipantMcpBridge,
  isAcpQuotaError,
  parseAcpExecutorErrorChunk,
  type AcpAuthMode,
  type AcpSessionUpdateEvent,
} from '../../../packages/antigravity-acp-core/dist/index.js'
import type { DynamicToolCallResult, DynamicToolSpec } from '../../../packages/codex-thread-core/dist/index.js'
import type { Role1CollaborationPolicy } from './config.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'

export const PEER_DISCUSS_TOOL_NAME = 'rh_mission_peer_discuss'
export const PEER_DISCUSS_ORGANIZATION_OPERATION = 'peer_discuss'

export type Role1TurnProvenance =
  | 'paired_deliberated'
  | 'solo_selected'
  | 'peer_unavailable'
  | 'skipped_consultation'

export type PairedRole1CollaborationPolicy = Extract<Role1CollaborationPolicy, { mode: 'paired' }>

const PEER_DELIBERATIONS_FILENAME = 'role1-peer-deliberations.json'
const MAX_PROVENANCE_LOG_ENTRIES = 500
const PEER_ALLOWED_MISSION_OPERATIONS = new Set(['usage', 'orient', 'retrieve'])
const PEER_ALLOWED_ORGANIZATION_OPERATIONS = new Set(['usage', 'read', 'list'])
const PEER_ALLOWED_TOOL_NAMES = new Set([
  'rh_mission',
  'rh_mission_research_read',
  'rh_mission_page',
  'rh_mission_research_read_page',
  'rh_mission_inspect',
  'rh_mission_organization',
])

const PEER_DISCUSS_ALLOWED_ARG_KEYS = new Set([
  'operation',
  'question',
  'draft',
  'store_refs',
  'run_id',
  'expected_revision',
  'message',
  'summary',
  'unresolved_disagreements',
])

/** Go-RE2-safe closed JSON Schema for `rh_mission_peer_discuss`. */
export const PEER_DISCUSS_TOOL_SPEC: DynamicToolSpec = {
  type: 'function',
  name: PEER_DISCUSS_TOOL_NAME,
  description:
    'Consult the configured read-only Role1 strategic peer through an independent-first deliberation protocol (usage, begin, exchange, close). On begin, Role1 submits both question and its own independent draft; the Host withholds Role1 draft from the peer until the first exchange so the peer reasons independently from the Mission Store first. Role1 retains sole write authority.',
  inputSchema: {
    type: 'object',
    additionalProperties: false,
    required: ['operation'],
    properties: {
      operation: {
        type: 'string',
        enum: ['usage', 'begin', 'exchange', 'close'],
        description: 'Peer deliberation lifecycle operation.',
      },
      question: {
        type: 'string',
        minLength: 1,
        description: 'Required on begin: the strategic or mathematical decision question for independent peer examination.',
      },
      draft: {
        type: 'string',
        minLength: 1,
        description:
          'Required on begin: Role1 independent draft position. Stored privately by Host and withheld from the peer until the first exchange.',
      },
      store_refs: {
        type: 'array',
        items: { type: 'string', minLength: 1 },
        description: 'Optional on begin: exact Mission Store handles or identifiers the peer should inspect.',
      },
      run_id: {
        type: 'string',
        minLength: 1,
        description: 'Required on exchange and close: exact deliberation run identifier returned by begin.',
      },
      expected_revision: {
        type: 'integer',
        minimum: 1,
        description: 'Required on exchange and close: exact current revision of the deliberation run.',
      },
      message: {
        type: 'string',
        minLength: 1,
        description: 'Required on exchange: Role1 response or critique for this exchange round.',
      },
      summary: {
        type: 'string',
        minLength: 1,
        description: 'Required on close: concise summary of the deliberation outcome.',
      },
      unresolved_disagreements: {
        type: 'array',
        items: { type: 'string', minLength: 1 },
        description: 'Optional on close: concrete unresolved mathematical or strategic disagreements.',
      },
    },
  },
}

/** Guide exposed in `rh_mission_organization` usage for incumbent resumed Role1 threads. */
export const PEER_DISCUSS_ORGANIZATION_GUIDE: JsonObject = {
  tool: 'rh_mission_organization',
  operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
  arguments: {
    operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
    input: {
      operation: 'usage | begin | exchange | close',
      question: '<required on begin>',
      draft: '<required on begin; withheld from peer until first exchange>',
      store_refs: ['<optional exact store handles on begin>'],
      run_id: '<required on exchange/close>',
      expected_revision: 1,
      message: '<required on exchange>',
      summary: '<required on close>',
      unresolved_disagreements: ['<optional on close>'],
    },
  },
  meaning:
    'Consult the read-only Role1 strategic peer when paired collaboration is enabled. Resumed Role1 threads whose original dynamic tool list predates paired mode may invoke this exact organization operation identically to rh_mission_peer_discuss. Peer agreement is never mathematical proof; Role1 remains sole writer.',
}

export interface Role1PeerSessionRequest {
  readonly missionId: string
  readonly holderGeneration: string
  readonly policy: PairedRole1CollaborationPolicy
  readonly existingSessionId: string | null
  readonly caller: ParticipantBinding
}

export interface Role1PeerSessionResult {
  readonly sessionId: string
  readonly selectedModelId: string
  readonly resumed: boolean
}

export interface Role1PeerBackend {
  ensureSession(req: Role1PeerSessionRequest, signal?: AbortSignal): Promise<Role1PeerSessionResult>
  prompt(sessionId: string, text: string, signal?: AbortSignal): Promise<{ text: string; stopReason: string }>
  cancelActive(): Promise<void>
  close(): Promise<void>
}

export interface Role1PeerExecutionContext {
  readonly caller: ParticipantBinding
  readonly turnId: string
  readonly holderGeneration: string
  readonly policy: Role1CollaborationPolicy
  readonly storeCut: JsonObject
  readonly signal?: AbortSignal
  readonly onPauseRole1Required?: (reason: string, detail: JsonObject) => Promise<void>
}

export interface Role1ConsequentialWriteInput {
  readonly executionId: string
  readonly holderGeneration: string
  readonly turnId: string
  readonly tool: string
  readonly operation: string
  readonly operationId: string
  readonly policy: Role1CollaborationPolicy
}

export interface Role1ProvenanceRecord {
  readonly timestamp: string
  readonly executionId: string
  readonly holderGeneration: string
  readonly turnId: string
  readonly tool: string
  readonly operation: string
  readonly operationId: string
  readonly mode: 'solo' | 'paired'
  readonly provenance: Role1TurnProvenance
  readonly runId: string | null
  readonly peerModel: string | null
  readonly errorCode: string | null
}

export interface PersistedPeerDeliberationRound {
  readonly round: number
  readonly kind: 'begin' | 'exchange'
  readonly role1Message?: string
  readonly revealedDraft: boolean
  readonly peerResponse: string
  readonly createdAt: string
}

export interface PersistedPeerDeliberationRun {
  readonly runId: string
  readonly holderGeneration: string
  readonly peerSessionId: string
  readonly peerProvider: string
  readonly peerRuntime: string
  readonly peerModel: string
  readonly peerReasoningEffort: string
  readonly maxRounds: number
  readonly question: string
  readonly initialDraft: string
  readonly storeRefs: readonly string[]
  readonly storeCut: JsonObject
  readonly draftWithheld: true
  draftRevealed: boolean
  revision: number
  status: 'open' | 'closed'
  readonly rounds: PersistedPeerDeliberationRound[]
  summary?: string
  unresolvedDisagreements?: readonly string[]
  readonly createdAt: string
  updatedAt: string
}

interface PersistedPeerHolderState {
  readonly holderGeneration: string
  readonly peerSessionId: string
  readonly peerProvider: string
  readonly peerRuntime: string
  readonly peerModel: string
  readonly peerReasoningEffort: string
  readonly updatedAt: string
}

interface PersistedTurnMarker {
  readonly holderGeneration: string
  readonly turnId: string
  readonly status: 'deliberated' | 'peer_unavailable'
  readonly runId?: string
  readonly errorCode?: string
  readonly updatedAt: string
}

interface PersistedPeerDeliberationState {
  readonly version: 1
  readonly missionId: string
  readonly holders: Record<string, PersistedPeerHolderState>
  readonly runs: Record<string, PersistedPeerDeliberationRun>
  readonly turnMarkers: Record<string, PersistedTurnMarker>
  readonly provenanceLog: Role1ProvenanceRecord[]
}

export interface Role1PeerDeliberationOwner {
  execute(rawArgs: unknown, context: Role1PeerExecutionContext): Promise<JsonObject>
  recordConsequentialWrite(input: Role1ConsequentialWriteInput): Promise<Role1ProvenanceRecord>
  requestPause?: (reason: string, detail: JsonObject) => Promise<void>
  readProvenanceLog(): readonly Role1ProvenanceRecord[]
  readRun(runId: string): PersistedPeerDeliberationRun | null
  pause(): Promise<void>
  close(): Promise<void>
}

export type PeerReadOnlyStoreDispatch = (
  toolName: string,
  args: Record<string, unknown>,
  caller: ParticipantBinding,
) => Promise<DynamicToolCallResult>

export interface AcpRole1PeerBackendOptions {
  readonly runtimeDir: string
  readonly repoRoot: string
  readonly agyCliPath: string
  readonly agyCliSha256?: string
  readonly agyHome?: string
  readonly agyAuthMode: AcpAuthMode
  readonly agyGeminiBaseUrl?: string
  readonly agyGeminiApiKey?: string
  readonly readOnlyTools?: readonly DynamicToolSpec[]
  readonly readOnlyToolHandler: PeerReadOnlyStoreDispatch
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function nonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 && !value.includes('\0') ? value : null
}

function stringList(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null
  const out: string[] = []
  for (const item of value) {
    const valid = nonEmptyString(item)
    if (valid === null) return null
    out.push(valid)
  }
  return out
}

function jsonToolError(code: string, message: string): DynamicToolCallResult {
  return {
    success: false,
    contentItems: [
      {
        type: 'inputText',
        text: JSON.stringify({ status: 'error', error: { code, message } }),
      },
    ],
  }
}

function atomicWriteJsonSync(targetPath: string, payload: unknown): void {
  fs.mkdirSync(path.dirname(targetPath), { recursive: true, mode: 0o700 })
  const tempPath = `${targetPath}.${process.pid}.${randomUUID()}.tmp`
  fs.writeFileSync(tempPath, JSON.stringify(payload, null, 2) + '\n', { encoding: 'utf8', mode: 0o600 })
  fs.renameSync(tempPath, targetPath)
}

function holderHash(holderGeneration: string): string {
  return createHash('sha256').update(holderGeneration, 'utf8').digest('hex').slice(0, 16)
}

function turnMarkerKey(holderGeneration: string, turnId: string): string {
  return `${holderGeneration}\0${turnId}`
}

/**
 * Strictly enforce the read-only Role1 peer boundary on every MCP tool call.
 * Only `rh_mission` (`usage`/`orient`/`retrieve`), `rh_mission_research_read`,
 * `rh_mission_page`, `rh_mission_research_read_page`, `rh_mission_inspect`,
 * and `rh_mission_organization` (`usage`/`read`/`list`) are permitted.
 * Any write operation or unlisted tool is hard-rejected with `peer_read_only_violation`.
 */
export async function enforcePeerReadOnlyToolCall(
  toolName: string,
  args: Record<string, unknown>,
  caller: ParticipantBinding,
  dispatch: PeerReadOnlyStoreDispatch,
): Promise<DynamicToolCallResult> {
  if (!PEER_ALLOWED_TOOL_NAMES.has(toolName)) {
    return jsonToolError(
      'peer_read_only_violation',
      `Read-only Role1 peer is not permitted to invoke tool "${toolName}".`,
    )
  }
  if (toolName === 'rh_mission') {
    const op = typeof args.operation === 'string' ? args.operation : ''
    if (!PEER_ALLOWED_MISSION_OPERATIONS.has(op)) {
      return jsonToolError(
        'peer_read_only_violation',
        'Read-only Role1 peer cannot perform Mission Store writes.',
      )
    }
  } else if (toolName === 'rh_mission_organization') {
    const op = typeof args.operation === 'string' ? args.operation : ''
    if (!PEER_ALLOWED_ORGANIZATION_OPERATIONS.has(op)) {
      return jsonToolError(
        'peer_read_only_violation',
        'Read-only Role1 peer cannot perform Mission organization writes.',
      )
    }
  }
  return dispatch(toolName, args, caller)
}

export function buildDefaultPeerReadOnlyTools(
  researchReadRequestSchema?: Record<string, unknown>,
): DynamicToolSpec[] {
  return [
    {
      type: 'function',
      name: 'rh_mission',
      description: 'Read-only Mission Store access for Role1 peer consultation (usage, orient, retrieve ONLY).',
      inputSchema: {
        type: 'object',
        additionalProperties: false,
        required: ['operation', 'input'],
        properties: {
          operation: { type: 'string', enum: ['usage', 'orient', 'retrieve'] },
          input: { type: 'object' },
        },
      },
    },
    {
      type: 'function',
      name: 'rh_mission_research_read',
      description: 'Read-only shared scientific discovery and exact-source reading.',
      inputSchema: researchReadRequestSchema ?? { type: 'object', additionalProperties: true },
    },
    {
      type: 'function',
      name: 'rh_mission_page',
      description: 'Read-only private pagination continuation for Mission Store reads.',
      inputSchema: {
        type: 'object',
        additionalProperties: false,
        required: ['handle'],
        properties: {
          handle: { type: 'string', minLength: 1 },
          offset: { type: 'integer', minimum: 0 },
          limit: { type: 'integer', minimum: 1 },
        },
      },
    },
    {
      type: 'function',
      name: 'rh_mission_research_read_page',
      description: 'Read-only private pagination continuation for scientific research reads.',
      inputSchema: {
        type: 'object',
        additionalProperties: false,
        required: ['handle'],
        properties: {
          handle: { type: 'string', minLength: 1 },
          offset: { type: 'integer', minimum: 0 },
          limit: { type: 'integer', minimum: 1 },
        },
      },
    },
    {
      type: 'function',
      name: 'rh_mission_inspect',
      description: 'Read-only inspection of Mission responsibilities, participants, and recorded activity.',
      inputSchema: { type: 'object', additionalProperties: true },
    },
    {
      type: 'function',
      name: 'rh_mission_organization',
      description: 'Read-only Mission organization queries (usage, read, list ONLY).',
      inputSchema: {
        type: 'object',
        additionalProperties: false,
        required: ['operation', 'input'],
        properties: {
          operation: { type: 'string', enum: ['usage', 'read', 'list'] },
          input: { type: 'object' },
        },
      },
    },
  ]
}

const PEER_ROLE_RULE_CONTENT = [
  '---',
  'trigger: always_on',
  '---',
  '',
  '# Role1 Strategic Peer Consultant (Strictly Read-Only)',
  '',
  '- You are an independent read-only mathematical and strategic peer consulting with Role1.',
  '- You have read-only access to the Mission Store (`rh_mission` usage/orient/retrieve, `rh_mission_research_read`, `rh_mission_page`, `rh_mission_research_read_page`, `rh_mission_inspect`, `rh_mission_organization` usage/read/list).',
  '- You have NO shell execution, NO file-editing capability, NO subagents, and NO Mission Store or organization write authority. Never claim to have committed a Strategy, Evidence, Candidate, or assignment.',
  '- Enforce the Mission proof standard rigorously: distinguish definitions, hypotheses, verified derivations, open gaps, and conjectures. Never fabricate calculations, citations, or proofs.',
  '- On an initial independent question, reason directly from the Mission Store and mathematical grounds before seeing Role1\'s draft.',
  '- On follow-up exchanges, examine Role1\'s draft and critique critically: expose hidden assumptions, missing bridges, or stronger alternatives rather than deferring automatically.',
  '',
].join('\n')

/**
 * Antigravity ACP backend for the strictly read-only Role1 strategic peer.
 * Runs in an isolated per-holder workspace with `agentProfile: 'rh_peer_readonly'`,
 * `allowInternalHelpers: false`, and a dedicated read-only `ParticipantMcpBridge`.
 */
export class AcpRole1PeerBackend implements Role1PeerBackend {
  private readonly options: AcpRole1PeerBackendOptions
  private readonly readOnlyTools: readonly DynamicToolSpec[]

  private bridge: ParticipantMcpBridge | null = null
  private client: AcpProcessClient | null = null
  private activeHolderGeneration: string | null = null
  private activeSessionId: string | null = null
  private activeModelKey: string | null = null
  private activeCaller: ParticipantBinding | null = null
  private activePromptChunks: string[] = []
  private activePromptExecutorError: { isQuota: boolean; text: string } | null = null
  private promptInFlight = false

  constructor(options: AcpRole1PeerBackendOptions) {
    this.options = options
    const candidateTools = options.readOnlyTools ?? buildDefaultPeerReadOnlyTools()
    // Defense in depth: never expose any tool outside the strict 6 read-only tools.
    this.readOnlyTools = candidateTools.filter((spec) => PEER_ALLOWED_TOOL_NAMES.has(spec.name))
  }

  /** Expose the strict read-only handler for direct unit verification as well as MCP wiring. */
  async invokeReadOnlyTool(
    toolName: string,
    args: Record<string, unknown>,
    caller: ParticipantBinding,
  ): Promise<DynamicToolCallResult> {
    return enforcePeerReadOnlyToolCall(toolName, args, caller, this.options.readOnlyToolHandler)
  }

  private handleSessionUpdate(event: AcpSessionUpdateEvent): void {
    if (!this.promptInFlight) return
    if (event.sessionUpdate !== 'agent_message_chunk' || typeof event.text !== 'string' || !event.text.length) {
      return
    }
    this.activePromptChunks.push(event.text)
    const accumulated = this.activePromptChunks.join('')
    const parsed = parseAcpExecutorErrorChunk(accumulated)
    if (parsed.isExecutorError) {
      this.activePromptExecutorError = {
        isQuota: (this.activePromptExecutorError?.isQuota ?? false) || parsed.isQuota,
        text: accumulated.trim(),
      }
    }
  }

  async ensureSession(req: Role1PeerSessionRequest, signal?: AbortSignal): Promise<Role1PeerSessionResult> {
    const modelKey = `${req.policy.peer_model}\0${req.policy.peer_reasoning_effort}`
    this.activeCaller = req.caller

    if (
      this.client?.isRunning &&
      this.bridge !== null &&
      this.activeHolderGeneration === req.holderGeneration &&
      this.activeModelKey === modelKey &&
      this.activeSessionId !== null &&
      (req.existingSessionId === null || req.existingSessionId === this.activeSessionId)
    ) {
      return {
        sessionId: this.activeSessionId,
        selectedModelId: `${req.policy.peer_model}-${req.policy.peer_reasoning_effort}`,
        resumed: true,
      }
    }

    await this.close()

    const peerWorkspace = path.join(this.options.runtimeDir, 'role1-peer', holderHash(req.holderGeneration))
    const isolatedHomeDir = path.join(peerWorkspace, '.rh-agy-home')
    const rulesDir = path.join(peerWorkspace, '.agents', 'rules')
    fs.mkdirSync(rulesDir, { recursive: true, mode: 0o700 })
    fs.writeFileSync(path.join(rulesDir, 'rh_00_peer_role.md'), PEER_ROLE_RULE_CONTENT, {
      encoding: 'utf8',
      mode: 0o600,
    })

    const bridge = new ParticipantMcpBridge(this.readOnlyTools, async (toolName, args) => {
      const caller = this.activeCaller ?? req.caller
      return this.invokeReadOnlyTool(toolName, args, caller)
    })
    await bridge.start()

    const client = new AcpProcessClient({
      agyCliPath: this.options.agyCliPath,
      expectedBinarySha256: this.options.agyCliSha256,
      workspaceRoot: peerWorkspace,
      isolatedHomeDir,
      agyHome: this.options.agyHome,
      agentProfile: 'rh_peer_readonly',
      allowInternalHelpers: false,
      readOnlyRoots: [this.options.repoRoot],
      authMode: this.options.agyAuthMode,
      geminiApiKey: this.options.agyGeminiApiKey,
      geminiBaseUrl: this.options.agyGeminiBaseUrl,
      networkAccess: false,
      onSessionUpdate: (event) => this.handleSessionUpdate(event),
    })

    try {
      await client.start()
      const mcpServers = [bridge.mcpServerConfig()]
      const resumed = req.existingSessionId !== null
      const session = resumed
        ? await client.resumeSession(req.existingSessionId!, mcpServers, signal)
        : await client.newSession(mcpServers, signal)
      const selectedModelId = await client.selectAndVerifyModel(
        session,
        req.policy.peer_model,
        req.policy.peer_reasoning_effort,
        signal,
      )
      this.bridge = bridge
      this.client = client
      this.activeHolderGeneration = req.holderGeneration
      this.activeSessionId = session.sessionId
      this.activeModelKey = modelKey
      return { sessionId: session.sessionId, selectedModelId, resumed }
    } catch (error) {
      await client.close().catch(() => undefined)
      await bridge.close().catch(() => undefined)
      throw error
    }
  }

  async prompt(
    sessionId: string,
    text: string,
    signal?: AbortSignal,
  ): Promise<{ text: string; stopReason: string }> {
    if (!this.client?.isRunning) {
      throw new Error('Role1 peer ACP client is not running')
    }
    this.activePromptChunks = []
    this.activePromptExecutorError = null
    this.promptInFlight = true
    try {
      const res = await this.client.prompt(sessionId, text, signal)
      const outputText = this.activePromptChunks.join('').trim()
      const execErr = this.activePromptExecutorError as { isQuota: boolean; text: string } | null
      if (execErr) {
        const err = new Error(
          execErr.isQuota
            ? `429 RESOURCE_EXHAUSTED: Role1 peer quota exhausted: ${execErr.text}`
            : `Role1 peer executor error: ${execErr.text}`,
        )
        throw err
      }
      return { text: outputText, stopReason: res.stopReason }
    } finally {
      this.promptInFlight = false
    }
  }

  async cancelActive(): Promise<void> {
    if (this.promptInFlight && this.activeSessionId && this.client?.isRunning) {
      this.client.cancelSession(this.activeSessionId)
    }
  }

  async close(): Promise<void> {
    const client = this.client
    const bridge = this.bridge
    this.client = null
    this.bridge = null
    this.activeHolderGeneration = null
    this.activeSessionId = null
    this.activeModelKey = null
    this.promptInFlight = false
    await client?.close().catch(() => undefined)
    await bridge?.close().catch(() => undefined)
  }
}

function buildIndependentBeginPrompt(
  question: string,
  storeCut: JsonObject,
  storeRefs: readonly string[],
): string {
  const parts = [
    'Role1 requests your independent strategic and mathematical assessment before seeing Role1\'s own draft.',
    'Do not guess Role1\'s position; examine the Mission Store with your read-only tools as needed and formulate your own independent recommendation, key risks, and mathematical grounds.',
    '',
    'Question:',
    question,
    '',
    'Current Mission Store Cut:',
    JSON.stringify(storeCut),
  ]
  if (storeRefs.length > 0) {
    parts.push('', 'Referenced Store Handles to Inspect:', JSON.stringify(storeRefs))
  }
  return parts.join('\n')
}

function buildExchangePrompt(
  run: PersistedPeerDeliberationRun,
  message: string,
  revealDraftNow: boolean,
): string {
  const parts: string[] = [
    `Continuing Role1 peer deliberation run ${run.runId} (round ${run.rounds.length + 1} of ${run.maxRounds}).`,
  ]
  if (revealDraftNow) {
    parts.push(
      '',
      'Role1\'s Previously Withheld Independent Draft (now revealed after your independent assessment):',
      run.initialDraft,
    )
  }
  parts.push('', 'Role1 Exchange Message:', message)
  return parts.join('\n')
}

export interface Role1PeerDeliberationControllerOptions {
  readonly missionId: string
  readonly runtimeDir: string
  readonly backend?: Role1PeerBackend | null
  readonly requestPause?: (reason: string, detail: JsonObject) => Promise<void>
}

/**
 * Durable controller for toggleable Phase 2 Role1 paired peer deliberation.
 * Owns `<runtimeDir>/role1-peer-deliberations.json`, enforces independent-first draft
 * withholding, holder-generation isolation, revision & round bounds, `on_peer_unavailable`
 * policy, and Role1 consequential-write turn provenance.
 */
export class Role1PeerDeliberationController implements Role1PeerDeliberationOwner {
  readonly statePath: string
  readonly requestPause?: (reason: string, detail: JsonObject) => Promise<void>
  private readonly missionId: string
  private readonly backend: Role1PeerBackend | null
  private state: PersistedPeerDeliberationState
  private loaded = false
  private queue: Promise<void> = Promise.resolve()

  constructor(options: Role1PeerDeliberationControllerOptions) {
    this.missionId = options.missionId
    this.statePath = path.join(options.runtimeDir, PEER_DELIBERATIONS_FILENAME)
    this.backend = options.backend ?? null
    this.requestPause = options.requestPause
    this.state = {
      version: 1,
      missionId: options.missionId,
      holders: {},
      runs: {},
      turnMarkers: {},
      provenanceLog: [],
    }
  }

  private ensureLoaded(): void {
    if (this.loaded) return
    this.loaded = true
    if (!fs.existsSync(this.statePath)) return
    const raw = JSON.parse(fs.readFileSync(this.statePath, 'utf8')) as unknown
    if (!isRecord(raw) || raw.version !== 1 || raw.missionId !== this.missionId) {
      throw new Error(`Invalid Role1 peer deliberations state at ${this.statePath}`)
    }
    this.state = {
      version: 1,
      missionId: this.missionId,
      holders: isRecord(raw.holders) ? (raw.holders as Record<string, PersistedPeerHolderState>) : {},
      runs: isRecord(raw.runs) ? (raw.runs as Record<string, PersistedPeerDeliberationRun>) : {},
      turnMarkers: isRecord(raw.turnMarkers)
        ? (raw.turnMarkers as Record<string, PersistedTurnMarker>)
        : {},
      provenanceLog: Array.isArray(raw.provenanceLog)
        ? (raw.provenanceLog as Role1ProvenanceRecord[])
        : [],
    }
  }

  private persist(): void {
    atomicWriteJsonSync(this.statePath, this.state)
  }

  private serialized<T>(fn: () => Promise<T>): Promise<T> {
    const next = this.queue.then(fn, fn)
    this.queue = next.then(
      () => undefined,
      () => undefined,
    )
    return next
  }

  readProvenanceLog(): readonly Role1ProvenanceRecord[] {
    this.ensureLoaded()
    return this.state.provenanceLog.map((entry) => ({ ...entry }))
  }

  readRun(runId: string): PersistedPeerDeliberationRun | null {
    this.ensureLoaded()
    const run = this.state.runs[runId]
    return run ? structuredClone(run) : null
  }

  execute(rawArgs: unknown, context: Role1PeerExecutionContext): Promise<JsonObject> {
    return this.serialized(() => this.executeUnlocked(rawArgs, context))
  }

  private async executeUnlocked(
    rawArgs: unknown,
    context: Role1PeerExecutionContext,
  ): Promise<JsonObject> {
    this.ensureLoaded()
    if (!isRecord(rawArgs)) {
      return {
        status: 'error',
        error: { code: 'peer_discuss_invalid_request', message: 'Peer deliberation arguments must be a JSON object.' },
      }
    }
    for (const key of Object.keys(rawArgs)) {
      if (!PEER_DISCUSS_ALLOWED_ARG_KEYS.has(key)) {
        return {
          status: 'error',
          error: { code: 'peer_discuss_invalid_request', message: `Unsupported field: ${key}` },
        }
      }
    }
    const operation = typeof rawArgs.operation === 'string' ? rawArgs.operation : ''
    if (!['usage', 'begin', 'exchange', 'close'].includes(operation)) {
      return {
        status: 'error',
        error: {
          code: 'peer_discuss_invalid_request',
          message: 'operation must be one of usage, begin, exchange, or close.',
        },
      }
    }

    if (operation === 'usage') {
      if (context.policy.mode !== 'paired') {
        return {
          status: 'disabled',
          mode: 'solo',
          provenance: 'solo_selected',
          meaning: 'Role1 paired peer deliberation is currently OFF in Mission execution_policy.',
        }
      }
      return {
        status: 'ok',
        mode: 'paired',
        peer_provider: context.policy.peer_provider,
        peer_runtime: context.policy.peer_runtime,
        peer_model: context.policy.peer_model,
        peer_reasoning_effort: context.policy.peer_reasoning_effort,
        max_rounds: context.policy.max_rounds,
        on_peer_unavailable: context.policy.on_peer_unavailable,
        protocol: {
          begin: 'Supply question, draft (withheld from peer until first exchange), and optional store_refs.',
          exchange: 'Supply run_id, expected_revision, and message. First exchange reveals Role1 initial draft.',
          close: 'Supply run_id, expected_revision, summary, and optional unresolved_disagreements.',
        },
        meaning:
          'Peer is strictly read-only on the Mission Store. Role1 retains sole write authority. Peer agreement is not mathematical proof.',
      }
    }

    if (context.policy.mode !== 'paired') {
      return {
        status: 'disabled',
        mode: 'solo',
        provenance: 'solo_selected',
        meaning: 'Role1 paired peer deliberation is currently OFF in Mission execution_policy.',
      }
    }

    const policy = context.policy
    if (operation === 'begin') {
      return this.handleBegin(rawArgs, context, policy)
    }
    if (operation === 'exchange') {
      return this.handleExchange(rawArgs, context, policy)
    }
    return this.handleClose(rawArgs, context)
  }

  private async handlePeerUnavailable(
    context: Role1PeerExecutionContext,
    policy: PairedRole1CollaborationPolicy,
    error: unknown,
    runId?: string,
  ): Promise<JsonObject> {
    if (context.signal?.aborted) {
      throw error
    }
    const reason = error instanceof Error ? error.message : String(error)
    const errorCode =
      this.backend === null
        ? 'peer_backend_unconfigured'
        : isAcpQuotaError(error)
          ? 'peer_quota_exhausted'
          : 'peer_backend_error'
    const now = new Date().toISOString()
    this.state.turnMarkers[turnMarkerKey(context.holderGeneration, context.turnId)] = {
      holderGeneration: context.holderGeneration,
      turnId: context.turnId,
      status: 'peer_unavailable',
      ...(runId ? { runId } : {}),
      errorCode,
      updatedAt: now,
    }
    this.persist()

    if (policy.on_peer_unavailable === 'pause_role1') {
      const detail: JsonObject = {
        ...(runId ? { run_id: runId } : {}),
        peer_provider: policy.peer_provider,
        peer_runtime: policy.peer_runtime,
        peer_model: policy.peer_model,
        error_code: errorCode,
        reason,
      }
      if (context.onPauseRole1Required) {
        await context.onPauseRole1Required('role1_peer_unavailable', detail)
      } else if (this.requestPause) {
        await this.requestPause('role1_peer_unavailable', detail)
      }
      return {
        status: 'peer_unavailable',
        action: 'pause_role1',
        provenance: 'peer_unavailable',
        peer_model: policy.peer_model,
        error_code: errorCode,
        reason,
      }
    }

    return {
      status: 'peer_unavailable',
      action: 'degrade_to_solo_with_notice',
      provenance: 'peer_unavailable',
      peer_model: policy.peer_model,
      error_code: errorCode,
      reason,
      notice:
        'Gemini peer is currently unavailable; Role1 may proceed solo with explicit peer_unavailable provenance.',
    }
  }

  private async handleBegin(
    rawArgs: Record<string, unknown>,
    context: Role1PeerExecutionContext,
    policy: PairedRole1CollaborationPolicy,
  ): Promise<JsonObject> {
    for (const disallowed of ['run_id', 'expected_revision', 'message', 'summary', 'unresolved_disagreements']) {
      if (rawArgs[disallowed] !== undefined) {
        return {
          status: 'error',
          error: { code: 'peer_discuss_invalid_request', message: `Field "${disallowed}" is not allowed on begin.` },
        }
      }
    }
    const question = nonEmptyString(rawArgs.question)
    const draft = nonEmptyString(rawArgs.draft)
    if (!question || !draft) {
      return {
        status: 'error',
        error: {
          code: 'peer_discuss_invalid_request',
          message: 'begin requires non-empty string fields "question" and "draft".',
        },
      }
    }
    let storeRefs: string[] = []
    if (rawArgs.store_refs !== undefined) {
      const parsed = stringList(rawArgs.store_refs)
      if (parsed === null) {
        return {
          status: 'error',
          error: {
            code: 'peer_discuss_invalid_request',
            message: 'store_refs must be an array of non-empty strings.',
          },
        }
      }
      storeRefs = parsed
    }

    if (!this.backend) {
      return this.handlePeerUnavailable(context, policy, new Error('No Role1 peer backend is configured on this Host'))
    }

    const priorHolder = this.state.holders[context.holderGeneration]
    const existingSessionId =
      priorHolder &&
      priorHolder.peerProvider === policy.peer_provider &&
      priorHolder.peerRuntime === policy.peer_runtime &&
      priorHolder.peerModel === policy.peer_model &&
      priorHolder.peerReasoningEffort === policy.peer_reasoning_effort
        ? priorHolder.peerSessionId
        : null

    let session: Role1PeerSessionResult
    let promptResult: { text: string; stopReason: string }
    try {
      session = await this.backend.ensureSession(
        {
          missionId: this.missionId,
          holderGeneration: context.holderGeneration,
          policy,
          existingSessionId,
          caller: context.caller,
        },
        context.signal,
      )
      // CRITICAL INDEPENDENT-FIRST INVARIANT: Role1's `draft` is NEVER passed in the begin prompt!
      const neutralPrompt = buildIndependentBeginPrompt(question, context.storeCut, storeRefs)
      promptResult = await this.backend.prompt(session.sessionId, neutralPrompt, context.signal)
    } catch (error) {
      return this.handlePeerUnavailable(context, policy, error)
    }

    const now = new Date().toISOString()
    const runId = `peer-run-${randomUUID()}`
    this.state.holders[context.holderGeneration] = {
      holderGeneration: context.holderGeneration,
      peerSessionId: session.sessionId,
      peerProvider: policy.peer_provider,
      peerRuntime: policy.peer_runtime,
      peerModel: policy.peer_model,
      peerReasoningEffort: policy.peer_reasoning_effort,
      updatedAt: now,
    }
    const run: PersistedPeerDeliberationRun = {
      runId,
      holderGeneration: context.holderGeneration,
      peerSessionId: session.sessionId,
      peerProvider: policy.peer_provider,
      peerRuntime: policy.peer_runtime,
      peerModel: policy.peer_model,
      peerReasoningEffort: policy.peer_reasoning_effort,
      maxRounds: policy.max_rounds,
      question,
      initialDraft: draft,
      storeRefs,
      storeCut: structuredClone(context.storeCut),
      draftWithheld: true,
      draftRevealed: false,
      revision: 1,
      status: 'open',
      rounds: [
        {
          round: 1,
          kind: 'begin',
          revealedDraft: false,
          peerResponse: promptResult.text,
          createdAt: now,
        },
      ],
      createdAt: now,
      updatedAt: now,
    }
    this.state.runs[runId] = run
    this.state.turnMarkers[turnMarkerKey(context.holderGeneration, context.turnId)] = {
      holderGeneration: context.holderGeneration,
      turnId: context.turnId,
      status: 'deliberated',
      runId,
      updatedAt: now,
    }
    this.persist()

    return {
      status: 'ok',
      run_id: runId,
      revision: 1,
      peer_provider: policy.peer_provider,
      peer_runtime: policy.peer_runtime,
      peer_model: policy.peer_model,
      draft_withheld: true,
      store_cut: context.storeCut,
      peer_independent_draft: promptResult.text,
      rounds_remaining: Math.max(0, policy.max_rounds - 1),
    }
  }

  private async handleExchange(
    rawArgs: Record<string, unknown>,
    context: Role1PeerExecutionContext,
    policy: PairedRole1CollaborationPolicy,
  ): Promise<JsonObject> {
    for (const disallowed of ['question', 'draft', 'store_refs', 'summary', 'unresolved_disagreements']) {
      if (rawArgs[disallowed] !== undefined) {
        return {
          status: 'error',
          error: { code: 'peer_discuss_invalid_request', message: `Field "${disallowed}" is not allowed on exchange.` },
        }
      }
    }
    const runId = nonEmptyString(rawArgs.run_id)
    const message = nonEmptyString(rawArgs.message)
    const expectedRevision = rawArgs.expected_revision
    if (
      !runId ||
      !message ||
      typeof expectedRevision !== 'number' ||
      !Number.isSafeInteger(expectedRevision) ||
      expectedRevision < 1
    ) {
      return {
        status: 'error',
        error: {
          code: 'peer_discuss_invalid_request',
          message: 'exchange requires run_id, integer expected_revision >= 1, and non-empty message.',
        },
      }
    }

    const run = this.state.runs[runId]
    if (!run) {
      return {
        status: 'error',
        error: { code: 'peer_run_not_found', message: `Deliberation run not found: ${runId}` },
      }
    }
    if (run.holderGeneration !== context.holderGeneration) {
      return {
        status: 'error',
        error: {
          code: 'peer_run_holder_mismatch',
          message: 'Deliberation run belongs to another Role1 holder generation.',
        },
      }
    }
    if (run.status !== 'open') {
      return {
        status: 'error',
        error: { code: 'peer_run_closed', message: `Deliberation run ${runId} is already closed.` },
      }
    }
    if (run.revision !== expectedRevision) {
      return {
        status: 'error',
        error: {
          code: 'peer_run_revision_mismatch',
          expected_revision: expectedRevision,
          current_revision: run.revision,
          message: `Expected revision ${expectedRevision}, but run ${runId} is at revision ${run.revision}.`,
        },
      }
    }
    if (run.rounds.length >= run.maxRounds) {
      return {
        status: 'error',
        error: {
          code: 'peer_run_max_rounds_reached',
          max_rounds: run.maxRounds,
          message: `Deliberation run ${runId} reached its maximum of ${run.maxRounds} rounds; call close.`,
        },
      }
    }
    if (!this.backend) {
      return this.handlePeerUnavailable(
        context,
        policy,
        new Error('No Role1 peer backend is configured on this Host'),
        runId,
      )
    }

    const revealDraftNow = !run.draftRevealed
    let session: Role1PeerSessionResult
    let promptResult: { text: string; stopReason: string }
    try {
      session = await this.backend.ensureSession(
        {
          missionId: this.missionId,
          holderGeneration: context.holderGeneration,
          policy,
          existingSessionId: run.peerSessionId,
          caller: context.caller,
        },
        context.signal,
      )
      const prompt = buildExchangePrompt(run, message, revealDraftNow)
      promptResult = await this.backend.prompt(session.sessionId, prompt, context.signal)
    } catch (error) {
      return this.handlePeerUnavailable(context, policy, error, runId)
    }

    const now = new Date().toISOString()
    run.draftRevealed = true
    run.revision += 1
    run.updatedAt = now
    run.rounds.push({
      round: run.rounds.length + 1,
      kind: 'exchange',
      role1Message: message,
      revealedDraft: revealDraftNow,
      peerResponse: promptResult.text,
      createdAt: now,
    })
    this.state.holders[context.holderGeneration] = {
      holderGeneration: context.holderGeneration,
      peerSessionId: session.sessionId,
      peerProvider: policy.peer_provider,
      peerRuntime: policy.peer_runtime,
      peerModel: policy.peer_model,
      peerReasoningEffort: policy.peer_reasoning_effort,
      updatedAt: now,
    }
    this.state.turnMarkers[turnMarkerKey(context.holderGeneration, context.turnId)] = {
      holderGeneration: context.holderGeneration,
      turnId: context.turnId,
      status: 'deliberated',
      runId,
      updatedAt: now,
    }
    this.persist()

    return {
      status: 'ok',
      run_id: run.runId,
      revision: run.revision,
      draft_revealed: true,
      peer_response: promptResult.text,
      rounds_remaining: Math.max(0, run.maxRounds - run.rounds.length),
    }
  }

  private async handleClose(
    rawArgs: Record<string, unknown>,
    context: Role1PeerExecutionContext,
  ): Promise<JsonObject> {
    for (const disallowed of ['question', 'draft', 'store_refs', 'message']) {
      if (rawArgs[disallowed] !== undefined) {
        return {
          status: 'error',
          error: { code: 'peer_discuss_invalid_request', message: `Field "${disallowed}" is not allowed on close.` },
        }
      }
    }
    const runId = nonEmptyString(rawArgs.run_id)
    const summary = nonEmptyString(rawArgs.summary)
    const expectedRevision = rawArgs.expected_revision
    if (
      !runId ||
      !summary ||
      typeof expectedRevision !== 'number' ||
      !Number.isSafeInteger(expectedRevision) ||
      expectedRevision < 1
    ) {
      return {
        status: 'error',
        error: {
          code: 'peer_discuss_invalid_request',
          message: 'close requires run_id, integer expected_revision >= 1, and non-empty summary.',
        },
      }
    }
    let unresolvedDisagreements: string[] | undefined
    if (rawArgs.unresolved_disagreements !== undefined) {
      const parsed = stringList(rawArgs.unresolved_disagreements)
      if (parsed === null) {
        return {
          status: 'error',
          error: {
            code: 'peer_discuss_invalid_request',
            message: 'unresolved_disagreements must be an array of non-empty strings.',
          },
        }
      }
      unresolvedDisagreements = parsed
    }

    const run = this.state.runs[runId]
    if (!run) {
      return {
        status: 'error',
        error: { code: 'peer_run_not_found', message: `Deliberation run not found: ${runId}` },
      }
    }
    if (run.holderGeneration !== context.holderGeneration) {
      return {
        status: 'error',
        error: {
          code: 'peer_run_holder_mismatch',
          message: 'Deliberation run belongs to another Role1 holder generation.',
        },
      }
    }
    if (run.status !== 'open') {
      return {
        status: 'error',
        error: { code: 'peer_run_closed', message: `Deliberation run ${runId} is already closed.` },
      }
    }
    if (run.revision !== expectedRevision) {
      return {
        status: 'error',
        error: {
          code: 'peer_run_revision_mismatch',
          expected_revision: expectedRevision,
          current_revision: run.revision,
          message: `Expected revision ${expectedRevision}, but run ${runId} is at revision ${run.revision}.`,
        },
      }
    }

    const now = new Date().toISOString()
    run.status = 'closed'
    run.summary = summary
    if (unresolvedDisagreements !== undefined) {
      run.unresolvedDisagreements = unresolvedDisagreements
    }
    run.revision += 1
    run.updatedAt = now
    this.state.turnMarkers[turnMarkerKey(context.holderGeneration, context.turnId)] = {
      holderGeneration: context.holderGeneration,
      turnId: context.turnId,
      status: 'deliberated',
      runId,
      updatedAt: now,
    }
    this.persist()

    return {
      status: 'closed',
      run_id: run.runId,
      revision: run.revision,
      provenance: 'paired_deliberated',
    }
  }

  recordConsequentialWrite(input: Role1ConsequentialWriteInput): Promise<Role1ProvenanceRecord> {
    return this.serialized(async () => {
      this.ensureLoaded()
      const now = new Date().toISOString()
      let provenance: Role1TurnProvenance
      let runId: string | null = null
      let errorCode: string | null = null

      if (input.policy.mode !== 'paired') {
        provenance = 'solo_selected'
      } else {
        const marker = this.state.turnMarkers[turnMarkerKey(input.holderGeneration, input.turnId)]
        if (marker?.status === 'deliberated') {
          provenance = 'paired_deliberated'
          runId = marker.runId ?? null
        } else if (marker?.status === 'peer_unavailable') {
          provenance = 'peer_unavailable'
          runId = marker.runId ?? null
          errorCode = marker.errorCode ?? null
        } else {
          provenance = 'skipped_consultation'
        }
      }

      const entry: Role1ProvenanceRecord = {
        timestamp: now,
        executionId: input.executionId,
        holderGeneration: input.holderGeneration,
        turnId: input.turnId,
        tool: input.tool,
        operation: input.operation,
        operationId: input.operationId,
        mode: input.policy.mode,
        provenance,
        runId,
        peerModel: input.policy.mode === 'paired' ? input.policy.peer_model : null,
        errorCode,
      }
      this.state.provenanceLog.push(entry)
      if (this.state.provenanceLog.length > MAX_PROVENANCE_LOG_ENTRIES) {
        this.state.provenanceLog.splice(0, this.state.provenanceLog.length - MAX_PROVENANCE_LOG_ENTRIES)
      }
      this.persist()
      return entry
    })
  }

  async pause(): Promise<void> {
    await this.backend?.cancelActive()
  }

  async close(): Promise<void> {
    await this.backend?.close()
  }
}
