import { spawn, type ChildProcess } from 'node:child_process'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import readline from 'node:readline'

import type { AcpMcpServerConfig } from './mcp-bridge.js'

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

export type AcpAuthMode = 'oauth_personal' | 'agent_platform' | 'gemini_api_key'
export type AcpAgentProfile = 'rh_standalone_role' | 'rh_peer_readonly'

export interface AcpSessionUpdateEvent {
  readonly sessionId: string
  readonly sessionUpdate: string
  readonly text?: string
  readonly raw: Record<string, unknown>
}

export interface AcpPermissionAudit {
  readonly sessionId: string
  readonly toolName: string
  readonly allowed: boolean
  readonly reason: string
}

export interface AcpClientOptions {
  readonly agyCliPath: string
  readonly expectedBinarySha256?: string
  readonly workspaceRoot: string
  readonly isolatedHomeDir: string
  readonly agyHome?: string
  readonly agentProfile: AcpAgentProfile
  /** Host-owned controlling remit for a peer limited to the supplied Mission MCP bridge. */
  readonly mcpOnlyPeerRemit?: string
  readonly allowInternalHelpers?: boolean
  readonly readOnlyRoots?: readonly string[]
  readonly authMode: AcpAuthMode
  readonly geminiApiKey?: string
  readonly geminiBaseUrl?: string
  readonly networkAccess?: boolean
  readonly controlRequestTimeoutMs?: number
  readonly onSessionUpdate?: (event: AcpSessionUpdateEvent) => void
  readonly onProcessExit?: (info: { code: number | null; signal: NodeJS.Signals | null }) => void
  readonly onPermissionDecision?: (decision: AcpPermissionAudit) => void
}

export interface AcpInitializeResult {
  readonly protocolVersion?: number
  readonly agentCapabilities?: Record<string, unknown>
  readonly raw: Record<string, unknown>
}

export interface AcpSessionResult {
  readonly sessionId: string
  readonly availableModelIds: readonly string[]
  readonly currentModelId: string | null
  readonly raw: Record<string, unknown>
}

export interface AcpPromptResult {
  readonly stopReason: string
  readonly raw: Record<string, unknown>
}

export interface PermissionEvaluationInput {
  readonly toolName: string
  readonly rawInput: Record<string, unknown>
  readonly agentProfile: AcpAgentProfile
  readonly mcpOnlyPeer?: boolean
  readonly allowInternalHelpers: boolean
  readonly workspaceRoot: string
  readonly readOnlyRoots: readonly string[]
}

export interface PermissionEvaluationResult {
  readonly allowed: boolean
  readonly reason: string
}

const DEFAULT_CONTROL_TIMEOUT_MS = 60_000
const GEMINI_DIR_NAME = '.rh-gemini'
const APP_DATA_DIR_NAME = 'rh-mission-cli'
const HEADLESS_CREDENTIAL_FILES = [
  'jetski_state.pbtxt',
  'antigravity-oauth-token',
  'cache/acp-auth-state.json',
  'cache/onboarding.json',
] as const
const QUOTA_ERROR_PATTERN =
  /\b429\b|RESOURCE_EXHAUSTED|quota[\s_-]*(?:exceeded|limit|exhausted)|rate[\s_-]*limit(?:ed|[\s_-]*exceeded)?|too many requests/i
const EXECUTOR_ERROR_CHUNK_PATTERN = /(?:^|\n)\s*⚠\s*agent executor error:/i
const QUOTA_RESET_DELAY_PATTERN = /quotaResetDelay[:=]\s*(\d+(?:\.\d+)?)s(?![a-z])/i

export interface AcpExecutorErrorParse {
  readonly isExecutorError: boolean
  readonly isQuota: boolean
  readonly resetDelaySeconds: number | null
}

interface PendingRpc {
  readonly method: string
  readonly resolve: (value: Record<string, unknown>) => void
  readonly reject: (error: Error) => void
  readonly cleanup: () => void
}

export class AcpRpcError extends Error {
  readonly code: number | null
  readonly data: unknown
  readonly method: string

  constructor(method: string, message: string, code: number | null = null, data?: unknown) {
    super(message)
    this.name = 'AcpRpcError'
    this.method = method
    this.code = code
    this.data = data
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isWithinRoot(candidate: string, root: string): boolean {
  return candidate === root || candidate.startsWith(root + path.sep)
}

function resolveRealAncestorPath(targetPath: string): string {
  const absolute = path.resolve(targetPath)
  const suffix: string[] = []
  let probe = absolute
  for (;;) {
    try {
      const real = fs.realpathSync(probe)
      return suffix.length === 0 ? real : path.join(real, ...suffix.reverse())
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
      const parent = path.dirname(probe)
      if (parent === probe) return absolute
      suffix.push(path.basename(probe))
      probe = parent
    }
  }
}

export function isAcpQuotaError(value: unknown): boolean {
  if (value instanceof AcpRpcError) {
    if (value.code === 429 || value.code === -32029) return true
    if (QUOTA_ERROR_PATTERN.test(value.message)) return true
    if (typeof value.data === 'string' && QUOTA_ERROR_PATTERN.test(value.data)) return true
    if (isRecord(value.data) && QUOTA_ERROR_PATTERN.test(JSON.stringify(value.data))) return true
    return false
  }
  if (value instanceof Error) {
    return QUOTA_ERROR_PATTERN.test(value.message)
  }
  if (typeof value === 'string') {
    return QUOTA_ERROR_PATTERN.test(value)
  }
  if (isRecord(value)) {
    const code = value.code
    if (code === 429 || code === -32029) return true
    return QUOTA_ERROR_PATTERN.test(JSON.stringify(value))
  }
  return false
}

export function parseAcpExecutorErrorChunk(text: string): AcpExecutorErrorParse {
  if (!EXECUTOR_ERROR_CHUNK_PATTERN.test(text)) {
    return { isExecutorError: false, isQuota: false, resetDelaySeconds: null }
  }
  const isQuota = isAcpQuotaError(text)
  const delayMatch = QUOTA_RESET_DELAY_PATTERN.exec(text)
  let resetDelaySeconds: number | null = null
  if (delayMatch) {
    const parsed = Number.parseFloat(delayMatch[1]!)
    if (Number.isFinite(parsed) && parsed >= 0) {
      resetDelaySeconds = parsed
    }
  }
  return { isExecutorError: true, isQuota, resetDelaySeconds }
}

/** Pure fail-closed gate for ACP `session/request_permission` callbacks. */
export function evaluateAcpPermission(input: PermissionEvaluationInput): PermissionEvaluationResult {
  const name = input.toolName.trim()
  if (!name) {
    return { allowed: false, reason: 'missing_tool_name' }
  }

  // 1. Host-owned MCP bridge tools (`rh_mission_host` server).
  if (name.startsWith('mcp_rh_mission_host_') || name.startsWith('mcp__rh_mission_host__')) {
    return { allowed: true, reason: 'rh_mission_host_mcp_tool' }
  }
  if (name === 'call_mcp_tool') {
    const serverName = input.rawInput.ServerName ?? input.rawInput.server_name ?? input.rawInput.serverName
    if (serverName === 'rh_mission_host') {
      return { allowed: true, reason: 'rh_mission_host_call_mcp_tool' }
    }
    return { allowed: false, reason: 'untrusted_mcp_server' }
  }

  if (input.mcpOnlyPeer) return { allowed: false, reason: 'peer_requires_host_mcp' }

  // 2. Bounded read-only file inspection strictly inside workspaceRoot or readOnlyRoots.
  if (name === 'read_file' || name === 'view_file') {
    const rawPath =
      input.rawInput.Path ??
      input.rawInput.path ??
      input.rawInput.AbsolutePath ??
      input.rawInput.file_path ??
      input.rawInput.filePath
    if (typeof rawPath !== 'string' || !rawPath.trim() || rawPath.includes('\0')) {
      return { allowed: false, reason: 'read_file_missing_path' }
    }
    const candidate = path.isAbsolute(rawPath)
      ? path.resolve(rawPath)
      : path.resolve(input.workspaceRoot, rawPath)
    const realTarget = resolveRealAncestorPath(candidate)
    const realWorkspace = resolveRealAncestorPath(input.workspaceRoot)
    if (isWithinRoot(realTarget, realWorkspace)) {
      return { allowed: true, reason: 'read_file_in_workspace' }
    }
    for (const root of input.readOnlyRoots) {
      if (isWithinRoot(realTarget, resolveRealAncestorPath(root))) {
        return { allowed: true, reason: 'read_file_in_readonly_root' }
      }
    }
    return { allowed: false, reason: 'read_file_outside_allowed_roots' }
  }

  // 3. Depth-1 internal helpers (only on standalone role when helpers are permitted).
  if (input.agentProfile === 'rh_standalone_role' && input.allowInternalHelpers) {
    if (name === 'invoke_subagent') {
      const typeName = input.rawInput.TypeName ?? input.rawInput.type_name ?? input.rawInput.typeName
      if (typeName === 'rh_helper_d1') {
        return { allowed: true, reason: 'depth1_helper_subagent' }
      }
      return { allowed: false, reason: 'disallowed_subagent_type' }
    }
    if (name === 'manage_subagents' || name === 'send_message') {
      return { allowed: true, reason: 'depth1_helper_coordination' }
    }
  }

  // 4. Everything else is denied fail-closed (run_command, write_file, edit_file, read_url, execute_url, etc.).
  return { allowed: false, reason: `tool_denied:${name}` }
}

function extractPermissionToolInfo(params: Record<string, unknown>): {
  sessionId: string
  toolName: string
  rawInput: Record<string, unknown>
  options: readonly Record<string, unknown>[]
} {
  const sessionId = typeof params.sessionId === 'string' ? params.sessionId : ''
  const toolCall = isRecord(params.toolCall) ? params.toolCall : {}
  const toolName =
    (typeof toolCall.name === 'string' && toolCall.name) ||
    (typeof toolCall.toolName === 'string' && toolCall.toolName) ||
    (typeof params.toolName === 'string' && params.toolName) ||
    (typeof toolCall.title === 'string' && toolCall.title.split(/\s+/)[0]!) ||
    (typeof toolCall.kind === 'string' && toolCall.kind) ||
    ''
  const rawInput =
    (isRecord(toolCall.rawInput) && toolCall.rawInput) ||
    (isRecord(toolCall.arguments) && toolCall.arguments) ||
    (isRecord(params.arguments) && params.arguments) ||
    {}
  const options = Array.isArray(params.options)
    ? params.options.filter((item): item is Record<string, unknown> => isRecord(item))
    : []
  return { sessionId, toolName, rawInput, options }
}

function selectPermissionOutcome(
  allowed: boolean,
  options: readonly Record<string, unknown>[],
): Record<string, unknown> {
  if (allowed) {
    const allow = options.find(
      (opt) => (opt.kind === 'allow_once' || opt.kind === 'allow_always') && typeof opt.optionId === 'string',
    )
    if (allow) {
      return { outcome: 'selected', optionId: allow.optionId }
    }
    return { outcome: 'cancelled' }
  }
  const reject = options.find(
    (opt) => (opt.kind === 'reject_once' || opt.kind === 'reject_always') && typeof opt.optionId === 'string',
  )
  if (reject) {
    return { outcome: 'selected', optionId: reject.optionId }
  }
  return { outcome: 'cancelled' }
}

export function verifyAgyBinary(cliPath: string, expectedSha256?: string): void {
  if (!cliPath || !path.isAbsolute(cliPath)) {
    throw new Error('agyCliPath must be an absolute path')
  }
  const stat = fs.statSync(cliPath)
  if (!stat.isFile()) {
    throw new Error(`Antigravity CLI path is not a regular file: ${cliPath}`)
  }
  fs.accessSync(cliPath, fs.constants.X_OK)
  if (expectedSha256) {
    if (!/^[0-9a-f]{64}$/.test(expectedSha256)) {
      throw new Error('expectedBinarySha256 must be a lowercase 64-hex SHA-256 digest')
    }
    const actualSha256 = createHash('sha256').update(fs.readFileSync(cliPath)).digest('hex')
    if (actualSha256 !== expectedSha256) {
      throw new Error(
        `Antigravity CLI SHA-256 mismatch: expected ${expectedSha256}, observed ${actualSha256}`,
      )
    }
  }
}

function isExistingFile(filePath: string): boolean {
  try {
    return fs.statSync(filePath).isFile()
  } catch {
    return false
  }
}

function symlinkIfSourceExists(sourcePath: string, targetPath: string): void {
  if (!fs.existsSync(sourcePath)) return
  try {
    const existing = fs.lstatSync(targetPath)
    if (existing.isSymbolicLink() && fs.readlinkSync(targetPath) === sourcePath) return
    if (existing.isFile()) {
      const sourceStat = fs.statSync(sourcePath)
      if (sourceStat.isFile() && sourceStat.mtimeMs > existing.mtimeMs) {
        fs.unlinkSync(targetPath)
      } else {
        return
      }
    } else if (existing.isSymbolicLink()) {
      fs.unlinkSync(targetPath)
    } else {
      return
    }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  fs.mkdirSync(path.dirname(targetPath), { recursive: true, mode: 0o700 })
  fs.symlinkSync(sourcePath, targetPath)
}

function parseSessionResult(raw: Record<string, unknown>, fallbackSessionId?: string): AcpSessionResult {
  const sessionId =
    (typeof raw.sessionId === 'string' && raw.sessionId) ||
    fallbackSessionId ||
    ''
  if (!sessionId) {
    throw new Error('ACP session response did not include a valid sessionId')
  }
  const models = isRecord(raw.models) ? raw.models : {}
  const availableModels = Array.isArray(models.availableModels) ? models.availableModels : []
  const availableModelIds = availableModels
    .map((entry) => (isRecord(entry) && typeof entry.modelId === 'string' ? entry.modelId : null))
    .filter((id): id is string => id !== null)
  const currentModelId = typeof models.currentModelId === 'string' ? models.currentModelId : null
  return { sessionId, availableModelIds, currentModelId, raw }
}

/**
 * Isolated stdio JSON-RPC 2.0 client for the pinned unmodified `agy acp` binary.
 * Enforces isolated `.rh-gemini` settings, custom agent profiles, fail-closed binary
 * verification, exact model selection, and strict `session/request_permission` gating.
 */
export class AcpProcessClient {
  private readonly options: AcpClientOptions
  private readonly realWorkspaceRoot: string
  private readonly readOnlyRoots: readonly string[]
  private child: ChildProcess | null = null
  private stdoutReader: readline.Interface | null = null
  private nextRequestId = 0
  private readonly pending = new Map<number, PendingRpc>()
  private closed = false

  constructor(options: AcpClientOptions) {
    if (options.mcpOnlyPeerRemit !== undefined && (options.agentProfile !== 'rh_peer_readonly' || !options.mcpOnlyPeerRemit.trim())) {
      throw new Error('An MCP-only peer remit requires the read-only peer profile and nonempty instructions')
    }
    if (!options.workspaceRoot || !path.isAbsolute(options.workspaceRoot)) {
      throw new Error('AcpProcessClient requires an absolute workspaceRoot')
    }
    if (!options.isolatedHomeDir || !path.isAbsolute(options.isolatedHomeDir)) {
      throw new Error('AcpProcessClient requires an absolute isolatedHomeDir')
    }
    this.options = options
    fs.mkdirSync(options.workspaceRoot, { recursive: true, mode: 0o700 })
    this.realWorkspaceRoot = fs.realpathSync(options.workspaceRoot)
    this.readOnlyRoots = (options.readOnlyRoots ?? []).map((root) => resolveRealAncestorPath(root))
  }

  get brainDir(): string {
    return path.join(this.options.isolatedHomeDir, GEMINI_DIR_NAME, APP_DATA_DIR_NAME, 'brain')
  }

  get isRunning(): boolean {
    return this.child !== null && !this.closed
  }

  private prepareIsolatedHome(): NodeJS.ProcessEnv {
    const home = path.resolve(this.options.isolatedHomeDir)
    const appDataDir = path.join(home, GEMINI_DIR_NAME, APP_DATA_DIR_NAME)
    const agentsDir = path.join(home, GEMINI_DIR_NAME, 'config', 'agents')
    fs.mkdirSync(appDataDir, { recursive: true, mode: 0o700 })
    fs.mkdirSync(agentsDir, { recursive: true, mode: 0o700 })

    const settings: Record<string, unknown> = {
      commandExecutionPolicy: 'off',
      permissions: {
        deny: [
          'command(*)',
          'write_file(*)',
          'edit_file(*)',
          'read_url(*)',
          'execute_url(*)',
          ...(this.options.mcpOnlyPeerRemit ? ['read_file(*)', 'view_file(*)'] : []),
        ],
      },
      ...(this.options.authMode === 'gemini_api_key' ? { modelProvider: 'gemini' } : {}),
    }
    fs.writeFileSync(path.join(appDataDir, 'settings.json'), JSON.stringify(settings, null, 2) + '\n', {
      encoding: 'utf8',
      mode: 0o600,
    })

    const allowHelpers = this.options.allowInternalHelpers !== false
    const standaloneTools = allowHelpers
      ? '[read_file, invoke_subagent, manage_subagents, send_message]'
      : '[read_file]'

    fs.writeFileSync(
      path.join(agentsDir, 'rh_peer_readonly.md'),
      [
        '---',
        'name: rh_peer_readonly',
        'description: Read-only mathematical peer consultant for Role1 collaboration.',
        this.options.mcpOnlyPeerRemit ? 'tools: [call_mcp_tool]' : 'tools: [read_file]',
        'subagent: false',
        '---',
        '',
        this.options.mcpOnlyPeerRemit ??
          'You are a read-only mathematical peer consultant. Inspect only workspace and authorized read-only files and return rigorous mathematical critique.',
        '',
      ].join('\n'),
      { encoding: 'utf8', mode: 0o600 },
    )

    fs.writeFileSync(
      path.join(agentsDir, 'rh_standalone_role.md'),
      [
        '---',
        'name: rh_standalone_role',
        'description: Independently hosted Mathematical Research participant operating under Host MCP and workspace execution boundaries.',
        `tools: ${standaloneTools}`,
        'subagent: false',
        '---',
        '',
        'You are an independently hosted Mathematical Research participant. Use the rh_mission_host MCP tools for all scientific records, organization actions, and workspace commands/edits.',
        '',
      ].join('\n'),
      { encoding: 'utf8', mode: 0o600 },
    )

    fs.writeFileSync(
      path.join(agentsDir, 'rh_helper_d1.md'),
      [
        '---',
        'name: rh_helper_d1',
        'description: Depth-1 organic mathematical research helper scoped to its parent participant.',
        'tools: [read_file]',
        'subagent: true',
        'model: inherit',
        '---',
        '',
        'You are a depth-1 organic helper for your parent mathematical research participant. Do not spawn further subagents. Work strictly within your parent assignment.',
        '',
      ].join('\n'),
      { encoding: 'utf8', mode: 0o600 },
    )

    const xdgConfigHome = path.join(home, '.config')
    const xdgDataHome = path.join(home, '.local', 'share')
    const xdgCacheHome = path.join(home, '.cache')
    fs.mkdirSync(xdgConfigHome, { recursive: true, mode: 0o700 })
    fs.mkdirSync(xdgDataHome, { recursive: true, mode: 0o700 })
    fs.mkdirSync(xdgCacheHome, { recursive: true, mode: 0o700 })

    const env: NodeJS.ProcessEnv = {
      PATH: process.env.PATH || '/usr/local/bin:/usr/bin:/bin',
      LANG: process.env.LANG || 'C.UTF-8',
      HOME: home,
      XDG_CONFIG_HOME: xdgConfigHome,
      XDG_DATA_HOME: xdgDataHome,
      XDG_CACHE_HOME: xdgCacheHome,
    }

    if (this.options.authMode === 'gemini_api_key') {
      if (!this.options.geminiApiKey || !this.options.geminiApiKey.trim()) {
        throw new Error('authMode=gemini_api_key requires a non-empty geminiApiKey')
      }
      env.GEMINI_API_KEY = this.options.geminiApiKey
      if (this.options.geminiBaseUrl) {
        env.GOOGLE_GEMINI_BASE_URL = this.options.geminiBaseUrl
      }
    } else if (this.options.agyHome) {
      // Link ONLY Antigravity's OAuth credential/state files from agyHome — never personal rules, skills, plugins, MCPs, conversations, or configs.
      const resolvedAgyHome = path.resolve(this.options.agyHome)
      if (resolvedAgyHome !== home) {
        symlinkIfSourceExists(
          path.join(resolvedAgyHome, '.config', 'antigravity'),
          path.join(xdgConfigHome, 'antigravity'),
        )
        const candidateAppDataDirs = [
          path.join(resolvedAgyHome, GEMINI_DIR_NAME, APP_DATA_DIR_NAME),
          path.join(resolvedAgyHome, '.gemini', 'antigravity-cli'),
        ]
        for (const relFile of HEADLESS_CREDENTIAL_FILES) {
          for (const candidateDir of candidateAppDataDirs) {
            const sourcePath = path.join(candidateDir, relFile)
            if (isExistingFile(sourcePath)) {
              symlinkIfSourceExists(sourcePath, path.join(appDataDir, relFile))
              break
            }
          }
        }
      }
    }

    return env
  }

  async start(): Promise<AcpInitializeResult> {
    if (this.child !== null) {
      throw new Error('AcpProcessClient is already running')
    }
    this.closed = false
    verifyAgyBinary(this.options.agyCliPath, this.options.expectedBinarySha256)
    const env = this.prepareIsolatedHome()

    const args = [
      'acp',
      '--agent',
      this.options.agentProfile,
      '--gemini-dir',
      GEMINI_DIR_NAME,
      '--app-data-dir',
      APP_DATA_DIR_NAME,
      '--include-default-customizations=false',
      '--disable-telemetry',
      '--process-per-session',
    ]

    const child = spawn(this.options.agyCliPath, args, {
      cwd: this.realWorkspaceRoot,
      env,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    this.child = child

    // Drain stderr without leaking secrets or letting pipe buffers stall the child.
    child.stderr?.resume()

    const reader = readline.createInterface({ input: child.stdout!, crlfDelay: Infinity })
    this.stdoutReader = reader
    reader.on('line', (line) => this.handleLine(line))

    child.once('error', (error) => {
      this.rejectAllPending(new Error(`Antigravity ACP process error: ${error.message}`))
    })
    child.once('exit', (code, signal) => {
      this.child = null
      this.stdoutReader?.close()
      this.stdoutReader = null
      this.rejectAllPending(
        new Error(`Antigravity ACP process exited unexpectedly (code=${String(code)}, signal=${String(signal)})`),
      )
      this.options.onProcessExit?.({ code, signal })
    })

    const raw = await this.request('initialize', {
      protocolVersion: 1,
      clientCapabilities: {},
    })
    return {
      protocolVersion: typeof raw.protocolVersion === 'number' ? raw.protocolVersion : undefined,
      agentCapabilities: isRecord(raw.agentCapabilities) ? raw.agentCapabilities : undefined,
      raw,
    }
  }

  private sendRaw(message: Record<string, unknown>): void {
    if (!this.child?.stdin || this.child.stdin.destroyed || !this.child.stdin.writable) {
      throw new Error('Antigravity ACP stdin is not writable')
    }
    this.child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`)
  }

  private request(
    method: string,
    params: Record<string, unknown>,
    options: { timeoutMs?: number | null; signal?: AbortSignal } = {},
  ): Promise<Record<string, unknown>> {
    if (!this.child || this.closed) {
      return Promise.reject(new Error(`Antigravity ACP client is not running for ${method}`))
    }
    this.nextRequestId += 1
    const id = this.nextRequestId
    const timeoutMs =
      options.timeoutMs === undefined
        ? (this.options.controlRequestTimeoutMs ?? DEFAULT_CONTROL_TIMEOUT_MS)
        : options.timeoutMs

    return new Promise<Record<string, unknown>>((resolve, reject) => {
      let timer: NodeJS.Timeout | null = null
      const onAbort = () => {
        const entry = this.pending.get(id)
        if (!entry) return
        this.pending.delete(id)
        entry.cleanup()
        reject(new Error(`Antigravity ACP ${method} aborted`))
      }
      const cleanup = () => {
        if (timer !== null) clearTimeout(timer)
        options.signal?.removeEventListener('abort', onAbort)
      }
      if (timeoutMs !== null && timeoutMs > 0) {
        timer = setTimeout(() => {
          const entry = this.pending.get(id)
          if (!entry) return
          this.pending.delete(id)
          entry.cleanup()
          reject(new Error(`Antigravity ACP ${method} timed out after ${timeoutMs}ms`))
        }, timeoutMs)
        timer.unref?.()
      }
      if (options.signal) {
        if (options.signal.aborted) {
          cleanup()
          reject(new Error(`Antigravity ACP ${method} aborted`))
          return
        }
        options.signal.addEventListener('abort', onAbort, { once: true })
      }
      this.pending.set(id, { method, resolve, reject, cleanup })
      try {
        this.sendRaw({ id, method, params })
      } catch (error) {
        this.pending.delete(id)
        cleanup()
        reject(error instanceof Error ? error : new Error(String(error)))
      }
    })
  }

  private rejectAllPending(error: Error): void {
    for (const [id, entry] of this.pending.entries()) {
      this.pending.delete(id)
      entry.cleanup()
      entry.reject(error)
    }
  }

  private handleLine(line: string): void {
    const trimmed = line.trim()
    if (!trimmed) return
    let message: unknown
    try {
      message = JSON.parse(trimmed)
    } catch {
      return
    }
    if (!isRecord(message)) return

    const hasMethod = typeof message.method === 'string'
    const hasId = Object.hasOwn(message, 'id') && message.id !== undefined

    // Response to our request.
    if (!hasMethod && hasId && typeof message.id === 'number') {
      const pending = this.pending.get(message.id)
      if (!pending) return
      this.pending.delete(message.id)
      pending.cleanup()
      if (isRecord(message.error)) {
        const errCode = typeof message.error.code === 'number' ? message.error.code : null
        const errMsg =
          typeof message.error.message === 'string'
            ? message.error.message
            : `Antigravity ACP rejected ${pending.method}`
        pending.reject(new AcpRpcError(pending.method, errMsg, errCode, message.error.data))
      } else {
        pending.resolve(isRecord(message.result) ? message.result : {})
      }
      return
    }

    // Server -> Client JSON-RPC request (`session/request_permission`, etc.).
    if (hasMethod && hasId) {
      const method = message.method as string
      const params = isRecord(message.params) ? message.params : {}
      if (method === 'session/request_permission') {
        const info = extractPermissionToolInfo(params)
        const decision = evaluateAcpPermission({
          toolName: info.toolName,
          rawInput: info.rawInput,
          agentProfile: this.options.agentProfile,
          mcpOnlyPeer: Boolean(this.options.mcpOnlyPeerRemit),
          allowInternalHelpers: this.options.allowInternalHelpers !== false,
          workspaceRoot: this.realWorkspaceRoot,
          readOnlyRoots: this.readOnlyRoots,
        })
        this.options.onPermissionDecision?.({
          sessionId: info.sessionId,
          toolName: info.toolName,
          allowed: decision.allowed,
          reason: decision.reason,
        })
        const outcome = selectPermissionOutcome(decision.allowed, info.options)
        try {
          this.sendRaw({ id: message.id, result: { outcome } })
        } catch {
          // Process may have closed while replying.
        }
      } else {
        try {
          this.sendRaw({
            id: message.id,
            error: { code: -32601, message: `Unsupported client operation: ${method}` },
          })
        } catch {
          // Ignore write errors on closing stream.
        }
      }
      return
    }

    // Server -> Client notification (`session/update`).
    if (hasMethod && !hasId && message.method === 'session/update') {
      const params = isRecord(message.params) ? message.params : {}
      const sessionId = typeof params.sessionId === 'string' ? params.sessionId : ''
      const update = isRecord(params.update) ? params.update : {}
      const sessionUpdate = typeof update.sessionUpdate === 'string' ? update.sessionUpdate : ''
      const content = isRecord(update.content) ? update.content : {}
      const text = content.type === 'text' && typeof content.text === 'string' ? content.text : undefined
      this.options.onSessionUpdate?.({
        sessionId,
        sessionUpdate,
        ...(text !== undefined ? { text } : {}),
        raw: update,
      })
    }
  }

  async newSession(mcpServers: readonly AcpMcpServerConfig[], signal?: AbortSignal): Promise<AcpSessionResult> {
    const raw = await this.request(
      'session/new',
      {
        cwd: this.realWorkspaceRoot,
        mcpServers: mcpServers.map((server) => ({
          name: server.name,
          command: server.command,
          args: [...server.args],
          env: server.env.map((item) => ({ name: item.name, value: item.value })),
        })),
      },
      { signal },
    )
    return parseSessionResult(raw)
  }

  async resumeSession(
    sessionId: string,
    mcpServers: readonly AcpMcpServerConfig[],
    signal?: AbortSignal,
  ): Promise<AcpSessionResult> {
    const raw = await this.request(
      'session/resume',
      {
        sessionId,
        cwd: this.realWorkspaceRoot,
        mcpServers: mcpServers.map((server) => ({
          name: server.name,
          command: server.command,
          args: [...server.args],
          env: server.env.map((item) => ({ name: item.name, value: item.value })),
        })),
      },
      { signal },
    )
    const parsed = parseSessionResult(raw, sessionId)
    if (parsed.sessionId !== sessionId) {
      throw new Error(`ACP session/resume bound another session: expected ${sessionId}, got ${parsed.sessionId}`)
    }
    return parsed
  }

  /**
   * Fail-closed model selection: verifies the requested model (or model-effort pair) is
   * advertised when `availableModelIds` is populated, issues `session/set_model`, and
   * refuses mismatched model confirmation.
   */
  async selectAndVerifyModel(
    session: AcpSessionResult,
    expectedModel: string,
    reasoningEffort: string,
    signal?: AbortSignal,
  ): Promise<string> {
    const combinedId = `${expectedModel}-${reasoningEffort}`
    let selectedModelId: string
    if (session.availableModelIds.length > 0) {
      if (session.availableModelIds.includes(combinedId)) {
        selectedModelId = combinedId
      } else if (session.availableModelIds.includes(expectedModel)) {
        selectedModelId = expectedModel
      } else {
        throw new Error(
          `Antigravity ACP session does not offer expected model ${expectedModel} (or ${combinedId}); available: ${session.availableModelIds.join(', ')}`,
        )
      }
    } else {
      selectedModelId = expectedModel
    }

    const result = await this.request(
      'session/set_model',
      { sessionId: session.sessionId, modelId: selectedModelId },
      { signal },
    )
    const confirmedId =
      (isRecord(result.models) && typeof result.models.currentModelId === 'string' && result.models.currentModelId) ||
      (typeof result.modelId === 'string' && result.modelId) ||
      null
    if (confirmedId !== null && confirmedId !== selectedModelId) {
      throw new Error(
        `Antigravity ACP session/set_model confirmed ${confirmedId} instead of ${selectedModelId}`,
      )
    }
    return selectedModelId
  }

  async prompt(sessionId: string, text: string, signal?: AbortSignal): Promise<AcpPromptResult> {
    const raw = await this.request(
      'session/prompt',
      {
        sessionId,
        prompt: [{ type: 'text', text }],
      },
      { timeoutMs: null, signal },
    )
    const stopReason = typeof raw.stopReason === 'string' ? raw.stopReason : 'end_turn'
    return { stopReason, raw }
  }

  cancelSession(sessionId: string): void {
    if (!this.child || this.closed) return
    try {
      this.sendRaw({ method: 'session/cancel', params: { sessionId } })
    } catch {
      // Process may already be shutting down.
    }
  }

  async close(): Promise<void> {
    if (this.closed) return
    this.closed = true
    const child = this.child
    this.child = null
    this.stdoutReader?.close()
    this.stdoutReader = null
    this.rejectAllPending(new Error('Antigravity ACP client closed'))
    if (!child) return

    const exited = new Promise<void>((resolve) => {
      if (child.exitCode !== null || child.signalCode !== null) {
        resolve()
        return
      }
      child.once('exit', () => resolve())
    })

    try {
      child.stdin?.end()
    } catch {
      // Ignore already-closed stdin.
    }
    await raceWithTimeout(exited, 500)
    if (child.exitCode === null && child.signalCode === null) {
      try {
        child.kill('SIGTERM')
      } catch {
        // Ignore ESRCH.
      }
      await raceWithTimeout(exited, 1_500)
    }
    if (child.exitCode === null && child.signalCode === null) {
      try {
        child.kill('SIGKILL')
      } catch {
        // Ignore ESRCH.
      }
      await raceWithTimeout(exited, 500)
    }
  }
}
