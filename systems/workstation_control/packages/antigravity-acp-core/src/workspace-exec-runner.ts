import { spawn, type ChildProcess } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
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

function sleepMs(ms: number): Promise<void> {
  return new Promise<void>((resolve) => {
    setTimeout(resolve, ms)
  })
}

import type {
  DynamicToolCallResult,
  DynamicToolSpec,
  ManagedParticipantCommand,
  ManagedParticipantCommandOperation,
  ManagedParticipantCommandOutcome,
  ManagedParticipantCommandPage,
  ManagedParticipantCommandPageRequest,
  ManagedParticipantCommandScope,
  ManagedParticipantRegisteredCommand,
} from '../../codex-thread-core/dist/index.js'

const CALC_RUNS_DIRNAME = '.rh-calc-runs'
const DEFAULT_FOREGROUND_TIMEOUT_MS = 120_000
const DEFAULT_MAX_RETAINED_OUTPUT_BYTES = 65_536
const DEFAULT_MAX_READ_FILE_BYTES = 512_000
const TERMINATE_GRACE_MS = 1_500

const EXPLICIT_STRIPPED_ENV_KEYS = new Set([
  'GEMINI_API_KEY',
  'GOOGLE_API_KEY',
  'GOOGLE_GEMINI_BASE_URL',
  'OPENAI_API_KEY',
  'OPENAI_ORG_ID',
  'OPENAI_PROJECT_ID',
  'ANTHROPIC_API_KEY',
  'GITHUB_TOKEN',
  'GH_TOKEN',
  'CLOUDFLARE_API_TOKEN',
  'HETZNER_API_TOKEN',
  'HCLOUD_TOKEN',
  'AWS_ACCESS_KEY_ID',
  'AWS_SECRET_ACCESS_KEY',
  'AWS_SESSION_TOKEN',
  'CODEX_HOME',
  'ANTIGRAVITY_API_KEY',
  'ANTIGRAVITY_TOKEN',
])

const SECRET_ENV_PATTERN = /(?:_API_KEY|_TOKEN|_SECRET|_PASSWORD|_CREDENTIAL|_PRIVATE_KEY)$/i

export const WORKSPACE_EXEC_TOOL_SPEC: DynamicToolSpec = {
  type: 'function',
  name: 'rh_mission_workspace_exec',
  description:
    'Host-owned bounded workspace file and calculation runner. Use this tool for all file writes, edits, directory listings, and local shell/Python/Lean computations inside your assigned workspace. Built-in shell and file-edit tools are disabled.',
  inputSchema: {
    type: 'object',
    properties: {
      action: {
        type: 'string',
        enum: [
          'read_file',
          'write_file',
          'edit_file',
          'list_dir',
          'run_command',
          'poll_command',
          'stop_command',
        ],
      },
      path: { type: 'string', description: 'Workspace-relative or absolute path (read_file also permits authorized read-only roots).' },
      start_line: { type: 'integer', minimum: 1 },
      end_line: { type: 'integer', minimum: 1 },
      content: { type: 'string' },
      append: { type: 'boolean' },
      old_text: { type: 'string' },
      new_text: { type: 'string' },
      replace_all: { type: 'boolean' },
      command: { type: 'string', description: 'Shell command executed via /bin/bash -lc inside cwd.' },
      cwd: { type: 'string', description: 'Working directory strictly inside the participant workspace.' },
      background: { type: 'boolean', description: 'If true, return immediately with item_id and process_id while the command continues.' },
      timeout_ms: { type: 'integer', minimum: 100, maximum: 600000 },
      item_id: { type: 'string' },
      signal: { type: 'string', enum: ['SIGINT', 'SIGTERM', 'SIGKILL'] },
    },
    required: ['action'],
    additionalProperties: false,
  },
}

export interface HostWorkspaceExecutionRunnerOptions {
  readonly workspaceRoot: string
  readonly readOnlyRoots?: readonly string[]
  readonly shellBinPath?: string
  readonly pythonModulePath?: string
  readonly defaultForegroundTimeoutMs?: number
  readonly maxRetainedOutputBytes?: number
  readonly maxReadFileBytes?: number
}

export interface CalculationLaunchDirective {
  readonly command: string
  readonly cwd: string
  readonly calculation_id: string
  readonly run_token: string
}

interface PersistedRunMeta {
  readonly itemId: string
  readonly turnId: string
  readonly commandSequence: number
  readonly custodyId: string
  readonly command: string
  readonly cwd: string
  readonly processId: string
  readonly startedAt: string
  readonly calculationId?: string
  readonly runToken?: string
}

interface PersistedRunExit {
  readonly exited: true
  readonly exitCode: number | null
  readonly signal: NodeJS.Signals | null
  readonly status: 'completed' | 'failed' | 'interrupted'
  readonly exitedAt: string
}

interface RunRecord {
  readonly meta: PersistedRunMeta
  readonly dir: string
  readonly stdoutPath: string
  readonly stderrPath: string
  readonly exitPath: string
  readonly opsDir: string
  exited: boolean
  exitCode: number | null
  signal: NodeJS.Signals | null
  status: 'inProgress' | 'completed' | 'failed' | 'interrupted'
  child: ChildProcess | null
  exitPromise: Promise<void>
  readonly operations: Map<string, ManagedParticipantCommandOutcome>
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
      if (parent === probe) {
        return absolute
      }
      suffix.push(path.basename(probe))
      probe = parent
    }
  }
}

function processGroupAlive(pid: number): boolean {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false
  try {
    process.kill(-pid, 0)
    return true
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'EPERM'
  }
}

function sendSignalToProcessGroup(pid: number, signal: NodeJS.Signals): boolean {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false
  try {
    process.kill(-pid, signal)
    return true
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ESRCH') return false
    throw error
  }
}

function writeJsonAtomicSync(targetPath: string, value: unknown): void {
  const tempPath = `${targetPath}.tmp-${process.pid}-${randomUUID().slice(0, 8)}`
  fs.writeFileSync(tempPath, JSON.stringify(value, null, 2) + '\n', { encoding: 'utf8', mode: 0o600 })
  fs.renameSync(tempPath, targetPath)
}

function jsonToolResult(success: boolean, payload: Record<string, unknown>): DynamicToolCallResult {
  return {
    success,
    contentItems: [{ type: 'inputText', text: JSON.stringify(payload) }],
  }
}

function operationDigest(operationId: string): string {
  return createHash('sha256').update(operationId).digest('hex')
}

export class HostWorkspaceExecutionRunner {
  readonly workspaceRoot: string
  private readonly realWorkspaceRoot: string
  private readonly readOnlyRoots: readonly string[]
  private readonly runsRoot: string
  private readonly shellBinPath?: string
  private readonly pythonModulePath?: string
  private readonly defaultForegroundTimeoutMs: number
  private readonly maxRetainedOutputBytes: number
  private readonly maxReadFileBytes: number
  private readonly runs = new Map<string, RunRecord>()
  private commandSequence = 0

  constructor(options: HostWorkspaceExecutionRunnerOptions) {
    if (!options.workspaceRoot || !path.isAbsolute(options.workspaceRoot)) {
      throw new Error('HostWorkspaceExecutionRunner requires an absolute workspaceRoot')
    }
    fs.mkdirSync(options.workspaceRoot, { recursive: true, mode: 0o700 })
    this.workspaceRoot = path.resolve(options.workspaceRoot)
    this.realWorkspaceRoot = fs.realpathSync(this.workspaceRoot)
    this.readOnlyRoots = (options.readOnlyRoots ?? [])
      .filter((root) => typeof root === 'string' && path.isAbsolute(root))
      .map((root) => resolveRealAncestorPath(root))
    this.runsRoot = path.join(this.realWorkspaceRoot, CALC_RUNS_DIRNAME)
    this.shellBinPath = options.shellBinPath
    this.pythonModulePath = options.pythonModulePath
    this.defaultForegroundTimeoutMs = options.defaultForegroundTimeoutMs ?? DEFAULT_FOREGROUND_TIMEOUT_MS
    this.maxRetainedOutputBytes = options.maxRetainedOutputBytes ?? DEFAULT_MAX_RETAINED_OUTPUT_BYTES
    this.maxReadFileBytes = options.maxReadFileBytes ?? DEFAULT_MAX_READ_FILE_BYTES
  }

  get currentCommandSequence(): number {
    return this.commandSequence
  }

  /** Load durable command runs persisted across cold Host restarts. */
  loadPersistedRuns(): void {
    if (!fs.existsSync(this.runsRoot)) return
    let entries: fs.Dirent[]
    try {
      entries = fs.readdirSync(this.runsRoot, { withFileTypes: true })
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
      throw error
    }
    for (const entry of entries) {
      if (!entry.isDirectory()) continue
      const dir = path.join(this.runsRoot, entry.name)
      const metaPath = path.join(dir, 'meta.json')
      if (!fs.existsSync(metaPath)) continue
      let rawMeta: unknown
      try {
        rawMeta = JSON.parse(fs.readFileSync(metaPath, 'utf8'))
      } catch {
        continue
      }
      if (!isRecord(rawMeta)) continue
      const itemId = typeof rawMeta.itemId === 'string' ? rawMeta.itemId : null
      const turnId = typeof rawMeta.turnId === 'string' ? rawMeta.turnId : null
      const custodyId = typeof rawMeta.custodyId === 'string' ? rawMeta.custodyId : null
      const command = typeof rawMeta.command === 'string' ? rawMeta.command : null
      const cwd = typeof rawMeta.cwd === 'string' ? rawMeta.cwd : null
      const processId = typeof rawMeta.processId === 'string' ? rawMeta.processId : null
      const startedAt = typeof rawMeta.startedAt === 'string' ? rawMeta.startedAt : null
      const commandSequence =
        typeof rawMeta.commandSequence === 'number' && Number.isSafeInteger(rawMeta.commandSequence)
          ? rawMeta.commandSequence
          : null
      if (!itemId || !turnId || !custodyId || !command || !cwd || !processId || !startedAt || commandSequence === null) {
        continue
      }
      if (commandSequence > this.commandSequence) this.commandSequence = commandSequence
      if (this.runs.has(itemId)) continue

      const meta: PersistedRunMeta = {
        itemId,
        turnId,
        commandSequence,
        custodyId,
        command,
        cwd,
        processId,
        startedAt,
        ...(typeof rawMeta.calculationId === 'string' ? { calculationId: rawMeta.calculationId } : {}),
        ...(typeof rawMeta.runToken === 'string' ? { runToken: rawMeta.runToken } : {}),
      }
      const exitPath = path.join(dir, 'exit.json')
      let exited = false
      let exitCode: number | null = null
      let signal: NodeJS.Signals | null = null
      let status: RunRecord['status'] = 'inProgress'

      if (fs.existsSync(exitPath)) {
        try {
          const parsed = JSON.parse(fs.readFileSync(exitPath, 'utf8')) as Partial<PersistedRunExit>
          exited = true
          exitCode = typeof parsed.exitCode === 'number' ? parsed.exitCode : null
          signal = typeof parsed.signal === 'string' ? (parsed.signal as NodeJS.Signals) : null
          status =
            parsed.status === 'completed' || parsed.status === 'failed' || parsed.status === 'interrupted'
              ? parsed.status
              : exitCode === 0
                ? 'completed'
                : 'failed'
        } catch {
          exited = true
          status = 'interrupted'
        }
      } else {
        const pid = Number(processId)
        if (!processGroupAlive(pid)) {
          exited = true
          exitCode = null
          status = 'interrupted'
        }
      }

      const opsDir = path.join(dir, 'ops')
      const operations = new Map<string, ManagedParticipantCommandOutcome>()
      if (fs.existsSync(opsDir)) {
        for (const opFile of fs.readdirSync(opsDir)) {
          if (!opFile.endsWith('.json')) continue
          try {
            const parsed = JSON.parse(fs.readFileSync(path.join(opsDir, opFile), 'utf8')) as ManagedParticipantCommandOutcome
            if (parsed && typeof parsed.operationId === 'string') {
              operations.set(parsed.operationId, parsed)
            }
          } catch {
            // Ignore corrupt operation cache entries.
          }
        }
      }

      this.runs.set(itemId, {
        meta,
        dir,
        stdoutPath: path.join(dir, 'stdout.log'),
        stderrPath: path.join(dir, 'stderr.log'),
        exitPath,
        opsDir,
        exited,
        exitCode,
        signal,
        status,
        child: null,
        exitPromise: Promise.resolve(),
        operations,
      })
    }
  }

  /** Strictly resolve a path inside workspaceRoot (rejecting `..` and symlink escapes). */
  resolveInsideWorkspace(inputPath: string): string {
    if (typeof inputPath !== 'string' || !inputPath.trim() || inputPath.includes('\0')) {
      throw new Error('Path must be a non-empty string without null bytes')
    }
    const candidate = path.isAbsolute(inputPath)
      ? path.resolve(inputPath)
      : path.resolve(this.realWorkspaceRoot, inputPath)
    const real = resolveRealAncestorPath(candidate)
    if (!isWithinRoot(real, this.realWorkspaceRoot)) {
      throw new Error(`Path escapes participant workspace containment: ${inputPath}`)
    }
    return real
  }

  /** Resolve a readable path inside workspaceRoot or an authorized readOnlyRoot. */
  resolveReadablePath(inputPath: string): string {
    if (typeof inputPath !== 'string' || !inputPath.trim() || inputPath.includes('\0')) {
      throw new Error('Path must be a non-empty string without null bytes')
    }
    const candidate = path.isAbsolute(inputPath)
      ? path.resolve(inputPath)
      : path.resolve(this.realWorkspaceRoot, inputPath)
    const real = resolveRealAncestorPath(candidate)
    if (isWithinRoot(real, this.realWorkspaceRoot)) return real
    for (const root of this.readOnlyRoots) {
      if (isWithinRoot(real, root)) return real
    }
    throw new Error(`Path is outside authorized workspace and read-only roots: ${inputPath}`)
  }

  private buildSanitizedEnv(): NodeJS.ProcessEnv {
    const env: NodeJS.ProcessEnv = {}
    for (const [key, value] of Object.entries(process.env)) {
      if (value === undefined) continue
      if (EXPLICIT_STRIPPED_ENV_KEYS.has(key)) continue
      if (SECRET_ENV_PATTERN.test(key)) continue
      env[key] = value
    }
    const basePath = env.PATH || '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
    env.PATH = this.shellBinPath ? `${this.shellBinPath}:${basePath}` : basePath
    env.HOME = this.realWorkspaceRoot
    env.LANG = env.LANG || 'C.UTF-8'
    if (this.pythonModulePath) {
      env.PYTHONPATH = this.pythonModulePath
    }
    return env
  }

  private refreshRunLiveness(run: RunRecord): void {
    if (run.exited) return
    if (run.child !== null) return
    const pid = Number(run.meta.processId)
    if (!processGroupAlive(pid)) {
      run.exited = true
      if (run.status === 'inProgress') {
        run.status = 'interrupted'
      }
    }
  }

  private descendantStatus(run: RunRecord): 'settled' | 'unestablished' {
    this.refreshRunLiveness(run)
    const pid = Number(run.meta.processId)
    return run.exited && !processGroupAlive(pid) ? 'settled' : 'unestablished'
  }

  private async waitForRunSettle(run: RunRecord, timeoutMs: number): Promise<void> {
    const pid = Number(run.meta.processId)
    const deadline = Date.now() + timeoutMs
    if (run.child !== null && !run.exited) {
      await raceWithTimeout(run.exitPromise, timeoutMs)
    }
    while (processGroupAlive(pid) && Date.now() < deadline) {
      await sleepMs(20)
    }
    this.refreshRunLiveness(run)
  }

  private readOutputSnapshot(run: RunRecord): {
    output: string
    totalOutputBytes: number
    omittedOutputBytes: number
  } {
    const stdoutBuf = fs.existsSync(run.stdoutPath) ? fs.readFileSync(run.stdoutPath) : Buffer.alloc(0)
    const stderrBuf = fs.existsSync(run.stderrPath) ? fs.readFileSync(run.stderrPath) : Buffer.alloc(0)
    let combined: Buffer
    if (stdoutBuf.length > 0 && stderrBuf.length > 0) {
      combined = Buffer.concat([stdoutBuf, Buffer.from('\n[stderr]\n', 'utf8'), stderrBuf])
    } else if (stderrBuf.length > 0) {
      combined = stderrBuf
    } else {
      combined = stdoutBuf
    }
    const totalOutputBytes = combined.length
    if (totalOutputBytes <= this.maxRetainedOutputBytes) {
      return { output: combined.toString('utf8'), totalOutputBytes, omittedOutputBytes: 0 }
    }
    const half = Math.floor(this.maxRetainedOutputBytes / 2)
    const head = combined.subarray(0, half).toString('utf8')
    const tail = combined.subarray(totalOutputBytes - half).toString('utf8')
    const omittedOutputBytes = totalOutputBytes - half * 2
    return {
      output: `${head}\n... [omitted ${omittedOutputBytes} bytes] ...\n${tail}`,
      totalOutputBytes,
      omittedOutputBytes,
    }
  }

  private spawnCommand(
    command: string,
    cwdInput: string | undefined,
    turnId: string,
    custodyId: string,
    extra?: { calculationId?: string; runToken?: string },
  ): RunRecord {
    if (typeof command !== 'string' || !command.trim()) {
      throw new Error('command must be a non-empty string')
    }
    const resolvedCwd = cwdInput ? this.resolveInsideWorkspace(cwdInput) : this.realWorkspaceRoot
    const stat = fs.statSync(resolvedCwd)
    if (!stat.isDirectory()) {
      throw new Error(`cwd is not a directory: ${resolvedCwd}`)
    }

    fs.mkdirSync(this.runsRoot, { recursive: true, mode: 0o700 })
    const itemId = `cmd-${randomUUID()}`
    const dir = path.join(this.runsRoot, itemId)
    const opsDir = path.join(dir, 'ops')
    fs.mkdirSync(opsDir, { recursive: true, mode: 0o700 })
    const stdoutPath = path.join(dir, 'stdout.log')
    const stderrPath = path.join(dir, 'stderr.log')
    const exitPath = path.join(dir, 'exit.json')

    const stdoutFd = fs.openSync(stdoutPath, 'w', 0o600)
    const stderrFd = fs.openSync(stderrPath, 'w', 0o600)

    let child: ChildProcess
    try {
      child = spawn('/bin/bash', ['-lc', command], {
        cwd: resolvedCwd,
        env: this.buildSanitizedEnv(),
        detached: true,
        stdio: ['pipe', stdoutFd, stderrFd],
      })
    } catch (error) {
      fs.closeSync(stdoutFd)
      fs.closeSync(stderrFd)
      throw error
    }
    // Child holds its own inherited FDs; close parent copies immediately.
    fs.closeSync(stdoutFd)
    fs.closeSync(stderrFd)

    if (typeof child.pid !== 'number' || !Number.isSafeInteger(child.pid) || child.pid <= 0) {
      throw new Error('Failed to obtain process ID for spawned command')
    }

    this.commandSequence += 1
    const meta: PersistedRunMeta = {
      itemId,
      turnId,
      commandSequence: this.commandSequence,
      custodyId,
      command,
      cwd: resolvedCwd,
      processId: String(child.pid),
      startedAt: new Date().toISOString(),
      ...(extra?.calculationId ? { calculationId: extra.calculationId } : {}),
      ...(extra?.runToken ? { runToken: extra.runToken } : {}),
    }
    writeJsonAtomicSync(path.join(dir, 'meta.json'), meta)

    let resolveExit!: () => void
    const exitPromise = new Promise<void>((resolve) => {
      resolveExit = resolve
    })

    const run: RunRecord = {
      meta,
      dir,
      stdoutPath,
      stderrPath,
      exitPath,
      opsDir,
      exited: false,
      exitCode: null,
      signal: null,
      status: 'inProgress',
      child,
      exitPromise,
      operations: new Map(),
    }
    this.runs.set(itemId, run)

    const recordExit = (code: number | null, signal: NodeJS.Signals | null) => {
      if (run.exited) return
      run.exited = true
      run.exitCode = code
      run.signal = signal
      run.status = code === 0 && signal === null ? 'completed' : signal !== null ? 'interrupted' : 'failed'
      run.child = null
      const exitRecord: PersistedRunExit = {
        exited: true,
        exitCode: code,
        signal,
        status: run.status,
        exitedAt: new Date().toISOString(),
      }
      try {
        writeJsonAtomicSync(run.exitPath, exitRecord)
      } catch {
        // Best-effort durable exit recording if workspace was removed during teardown.
      }
      resolveExit()
    }

    child.once('error', () => recordExit(-1, null))
    child.once('exit', (code, signal) => recordExit(code, signal))
    return run
  }

  /** Launch a registered `rh_mission_calculation` directive under Host command custody. */
  launchCalculationDirective(
    directive: CalculationLaunchDirective,
    turnId: string,
    custodyId: string,
  ): ManagedParticipantRegisteredCommand {
    const run = this.spawnCommand(directive.command, directive.cwd, turnId, custodyId, {
      calculationId: directive.calculation_id,
      runToken: directive.run_token,
    })
    return {
      itemId: run.meta.itemId,
      turnId: run.meta.turnId,
      commandSequence: run.meta.commandSequence,
      processId: run.meta.processId,
      cwd: run.meta.cwd,
      status: run.status,
      exitCode: run.exitCode,
      descendantStatus: this.descendantStatus(run),
      sourceCommandMatches: true,
    }
  }

  /** Execute one `rh_mission_workspace_exec` dynamic tool call. */
  async executeToolCall(
    args: Record<string, unknown>,
    turnId: string,
    custodyId: string,
  ): Promise<DynamicToolCallResult> {
    try {
      const action = typeof args.action === 'string' ? args.action : ''
      if (action === 'read_file') {
        const target = this.resolveReadablePath(String(args.path ?? ''))
        const stat = fs.statSync(target)
        if (!stat.isFile()) return jsonToolResult(false, { error: 'target is not a regular file' })
        const raw = fs.readFileSync(target)
        const truncatedBytes = raw.length > this.maxReadFileBytes ? raw.length - this.maxReadFileBytes : 0
        const text = raw.subarray(0, this.maxReadFileBytes).toString('utf8')
        const lines = text.split('\n')
        const startLine =
          typeof args.start_line === 'number' && Number.isSafeInteger(args.start_line) && args.start_line >= 1
            ? args.start_line
            : 1
        const endLine =
          typeof args.end_line === 'number' && Number.isSafeInteger(args.end_line) && args.end_line >= startLine
            ? Math.min(args.end_line, lines.length)
            : lines.length
        const sliced = lines.slice(startLine - 1, endLine).join('\n')
        return jsonToolResult(true, {
          path: target,
          start_line: startLine,
          end_line: endLine,
          total_lines: lines.length,
          truncated_bytes: truncatedBytes,
          content: sliced,
        })
      }

      if (action === 'write_file') {
        const target = this.resolveInsideWorkspace(String(args.path ?? ''))
        if (typeof args.content !== 'string') {
          return jsonToolResult(false, { error: 'content must be a string' })
        }
        fs.mkdirSync(path.dirname(target), { recursive: true, mode: 0o700 })
        if (args.append === true) {
          fs.appendFileSync(target, args.content, { encoding: 'utf8', mode: 0o600 })
        } else {
          fs.writeFileSync(target, args.content, { encoding: 'utf8', mode: 0o600 })
        }
        return jsonToolResult(true, {
          path: target,
          bytes_written: Buffer.byteLength(args.content, 'utf8'),
          append: args.append === true,
        })
      }

      if (action === 'edit_file') {
        const target = this.resolveInsideWorkspace(String(args.path ?? ''))
        if (typeof args.old_text !== 'string' || !args.old_text) {
          return jsonToolResult(false, { error: 'old_text must be a non-empty string' })
        }
        if (typeof args.new_text !== 'string') {
          return jsonToolResult(false, { error: 'new_text must be a string' })
        }
        const original = fs.readFileSync(target, 'utf8')
        if (!original.includes(args.old_text)) {
          return jsonToolResult(false, { error: 'old_text not found in target file' })
        }
        const updated =
          args.replace_all === true
            ? original.split(args.old_text).join(args.new_text)
            : original.replace(args.old_text, args.new_text)
        fs.writeFileSync(target, updated, { encoding: 'utf8' })
        return jsonToolResult(true, {
          path: target,
          replaced: true,
          replace_all: args.replace_all === true,
        })
      }

      if (action === 'list_dir') {
        const target =
          typeof args.path === 'string' && args.path.trim()
            ? this.resolveInsideWorkspace(args.path)
            : this.realWorkspaceRoot
        const entries = fs
          .readdirSync(target, { withFileTypes: true })
          .filter((entry) => entry.name !== CALC_RUNS_DIRNAME && entry.name !== '.rh-agy-home')
          .map((entry) => ({
            name: entry.name,
            kind: entry.isDirectory() ? 'directory' : entry.isSymbolicLink() ? 'symlink' : 'file',
          }))
          .sort((a, b) => a.name.localeCompare(b.name))
        return jsonToolResult(true, { path: target, entries })
      }

      if (action === 'run_command') {
        const command = typeof args.command === 'string' ? args.command : ''
        const cwd = typeof args.cwd === 'string' && args.cwd.trim() ? args.cwd : undefined
        const background = args.background === true
        const timeoutMs =
          typeof args.timeout_ms === 'number' && Number.isSafeInteger(args.timeout_ms) && args.timeout_ms >= 100
            ? Math.min(args.timeout_ms, 600_000)
            : this.defaultForegroundTimeoutMs
        const run = this.spawnCommand(command, cwd, turnId, custodyId)
        if (!background) {
          await this.waitForRunSettle(run, timeoutMs)
        }
        const snap = this.readOutputSnapshot(run)
        const descendantStatus = this.descendantStatus(run)
        return jsonToolResult(true, {
          item_id: run.meta.itemId,
          process_id: run.meta.processId,
          command_sequence: run.meta.commandSequence,
          cwd: run.meta.cwd,
          status: run.status,
          exited: run.exited,
          exit_code: run.exitCode,
          descendant_status: descendantStatus,
          output: snap.output,
          total_output_bytes: snap.totalOutputBytes,
          omitted_output_bytes: snap.omittedOutputBytes,
        })
      }

      if (action === 'poll_command') {
        const itemId = typeof args.item_id === 'string' ? args.item_id : ''
        const run = this.runs.get(itemId)
        if (!run) {
          return jsonToolResult(false, { error: `Unknown command item_id: ${itemId}` })
        }
        const descendantStatus = this.descendantStatus(run)
        const snap = this.readOutputSnapshot(run)
        return jsonToolResult(true, {
          item_id: run.meta.itemId,
          process_id: run.meta.processId,
          status: run.status,
          exited: run.exited,
          exit_code: run.exitCode,
          descendant_status: descendantStatus,
          output: snap.output,
          total_output_bytes: snap.totalOutputBytes,
          omitted_output_bytes: snap.omittedOutputBytes,
        })
      }

      if (action === 'stop_command') {
        const itemId = typeof args.item_id === 'string' ? args.item_id : ''
        const run = this.runs.get(itemId)
        if (!run) {
          return jsonToolResult(false, { error: `Unknown command item_id: ${itemId}` })
        }
        const sig =
          args.signal === 'SIGINT' || args.signal === 'SIGTERM' || args.signal === 'SIGKILL'
            ? args.signal
            : 'SIGTERM'
        const pid = Number(run.meta.processId)
        let applied = false
        if (!run.exited || processGroupAlive(pid)) {
          applied = sendSignalToProcessGroup(pid, sig)
          await this.waitForRunSettle(run, TERMINATE_GRACE_MS)
          if (sig === 'SIGTERM' && processGroupAlive(pid)) {
            sendSignalToProcessGroup(pid, 'SIGKILL')
            await this.waitForRunSettle(run, 500)
          }
        }
        const descendantStatus = this.descendantStatus(run)
        const snap = this.readOutputSnapshot(run)
        return jsonToolResult(true, {
          item_id: run.meta.itemId,
          process_id: run.meta.processId,
          signal: sig,
          control_applied: applied,
          status: run.status,
          exited: run.exited,
          exit_code: run.exitCode,
          descendant_status: descendantStatus,
          output: snap.output,
          total_output_bytes: snap.totalOutputBytes,
          omitted_output_bytes: snap.omittedOutputBytes,
        })
      }

      return jsonToolResult(false, { error: `Unsupported rh_mission_workspace_exec action: ${action}` })
    } catch (error) {
      return jsonToolResult(false, {
        error: error instanceof Error ? error.message : String(error),
      })
    }
  }

  captureScope(executionId: string, custodyId: string): ManagedParticipantCommandScope {
    return {
      executionId,
      custodyId,
      commandSequence: this.commandSequence,
    }
  }

  listCommands(
    executionId: string,
    custodyId: string,
    req: ManagedParticipantCommandPageRequest,
  ): ManagedParticipantCommandPage {
    const throughCommandSequence = req.throughCommandSequence ?? this.commandSequence
    const limit = typeof req.limit === 'number' && Number.isSafeInteger(req.limit) && req.limit > 0 ? req.limit : 100
    const matching = [...this.runs.values()]
      .filter((run) => {
        if (req.custodyId && run.meta.custodyId !== req.custodyId) return false
        return run.meta.commandSequence > req.afterCommandSequence && run.meta.commandSequence <= throughCommandSequence
      })
      .sort((a, b) => a.meta.commandSequence - b.meta.commandSequence)

    const slice = matching.slice(0, limit)
    const commands: ManagedParticipantRegisteredCommand[] = slice.map((run) => {
      const descendantStatus = this.descendantStatus(run)
      return {
        itemId: run.meta.itemId,
        turnId: run.meta.turnId,
        commandSequence: run.meta.commandSequence,
        processId: run.meta.processId,
        cwd: run.meta.cwd,
        status: run.status,
        exitCode: run.exitCode,
        descendantStatus,
        sourceCommandMatches:
          req.expectedSourceCommand === undefined ? null : run.meta.command === req.expectedSourceCommand,
      }
    })
    const nextAfterCommandSequence =
      slice.length > 0 ? slice[slice.length - 1]!.meta.commandSequence : req.afterCommandSequence
    return {
      executionId,
      custodyId: req.custodyId || custodyId,
      afterCommandSequence: req.afterCommandSequence,
      throughCommandSequence,
      nextAfterCommandSequence,
      hasMore: matching.length > slice.length,
      commands,
    }
  }

  async controlCommand(
    executionId: string,
    custodyId: string,
    op: ManagedParticipantCommandOperation,
  ): Promise<ManagedParticipantCommandOutcome> {
    if (op.action === 'interruptOwned') {
      // This backend has no original Codex callback and custody binding.
      // Do not degrade a requested live interrupt into a poll or PID signal.
      return { executionId, custodyId: op.custodyId, operationId: op.operationId,
        state: 'absent', reason: 'live_calculation_requester_unavailable', result: null }
    }
    const run = this.runs.get(op.itemId)
    if (!run || run.meta.processId !== op.processId) {
      return {
        executionId,
        custodyId: op.custodyId ?? custodyId,
        operationId: op.operationId,
        state: 'absent',
        reason: 'command_not_found',
        result: null,
      }
    }
    if (op.custodyId && op.custodyId !== run.meta.custodyId) {
      return {
        executionId,
        custodyId: op.custodyId,
        operationId: op.operationId,
        state: 'absent',
        reason: 'custody_mismatch',
        result: null,
      }
    }

    if (op.action === 'readOperation') {
      const existing = run.operations.get(op.operationId)
      if (!existing) {
        return {
          executionId,
          custodyId: run.meta.custodyId,
          operationId: op.operationId,
          state: 'absent',
          reason: 'operation_not_found',
          result: null,
        }
      }
      return existing
    }

    const existing = run.operations.get(op.operationId)
    if (existing && op.action !== 'poll') {
      return existing
    }

    const sourceCommandMatches =
      op.expectedSourceCommand === undefined ? null : run.meta.command === op.expectedSourceCommand
    const pid = Number(run.meta.processId)
    let controlApplied = false
    let errorMessage: string | null = null

    if (op.action === 'write') {
      if (run.child?.stdin && !run.child.stdin.destroyed && !run.exited) {
        await new Promise<void>((resolve, reject) => {
          run.child!.stdin!.write(op.chars ?? '', 'utf8', (err) => (err ? reject(err) : resolve()))
        })
        controlApplied = true
      } else {
        errorMessage = 'stdin_unavailable'
      }
    } else if (op.action === 'interrupt') {
      if (!run.exited || processGroupAlive(pid)) {
        controlApplied = sendSignalToProcessGroup(pid, 'SIGINT')
        await this.waitForRunSettle(run, 200)
      }
    } else if (op.action === 'sigterm') {
      if (!run.exited || processGroupAlive(pid)) {
        controlApplied = sendSignalToProcessGroup(pid, 'SIGTERM')
        await this.waitForRunSettle(run, 300)
      }
    } else if (op.action === 'terminate') {
      if (!run.exited || processGroupAlive(pid)) {
        controlApplied = sendSignalToProcessGroup(pid, 'SIGTERM')
        await this.waitForRunSettle(run, TERMINATE_GRACE_MS)
        if (processGroupAlive(pid)) {
          controlApplied = sendSignalToProcessGroup(pid, 'SIGKILL') || controlApplied
          await this.waitForRunSettle(run, 500)
        }
      }
    }

    const descendantStatus = this.descendantStatus(run)
    const snap = this.readOutputSnapshot(run)
    const outcome: ManagedParticipantCommandOutcome = {
      executionId,
      custodyId: run.meta.custodyId,
      operationId: op.operationId,
      state: 'completed',
      reason: null,
      result: {
        itemId: run.meta.itemId,
        turnId: run.meta.turnId,
        processId: run.meta.processId,
        output: snap.output,
        totalOutputBytes: snap.totalOutputBytes,
        omittedOutputBytes: snap.omittedOutputBytes,
        outputScope: 'retained_head_tail_snapshot',
        snapshotMode: op.action === 'poll' ? 'current' : 'operation',
        descendantStatus,
        exited: run.exited,
        exitCode: run.exitCode,
        controlApplied,
        sourceCommandMatches,
        error: errorMessage,
      },
    }

    if (op.action !== 'poll') {
      run.operations.set(op.operationId, outcome)
      try {
        fs.mkdirSync(run.opsDir, { recursive: true, mode: 0o700 })
        writeJsonAtomicSync(path.join(run.opsDir, `${operationDigest(op.operationId)}.json`), outcome)
      } catch {
        // Best-effort durable cache.
      }
    }
    return outcome
  }

  getCommandsSnapshot(): ManagedParticipantCommand[] {
    return [...this.runs.values()]
      .sort((a, b) => a.meta.commandSequence - b.meta.commandSequence)
      .map((run) => ({
        itemId: run.meta.itemId,
        turnId: run.meta.turnId,
        processId: run.meta.processId,
        status: run.status,
        exitCode: run.exitCode,
        descendantStatus: this.descendantStatus(run),
      }))
  }

  async stopRunningCommands(options?: { keepProcessIds?: ReadonlySet<string> }): Promise<void> {
    const keep = options?.keepProcessIds ?? new Set<string>()
    const targets: RunRecord[] = []
    for (const run of this.runs.values()) {
      if (keep.has(run.meta.processId)) continue
      const pid = Number(run.meta.processId)
      if (!run.exited || processGroupAlive(pid)) {
        sendSignalToProcessGroup(pid, 'SIGTERM')
        targets.push(run)
      }
    }
    if (targets.length === 0) return
    await Promise.all(targets.map((run) => this.waitForRunSettle(run, TERMINATE_GRACE_MS)))
    const stubborn: RunRecord[] = []
    for (const run of targets) {
      const pid = Number(run.meta.processId)
      if (processGroupAlive(pid)) {
        sendSignalToProcessGroup(pid, 'SIGKILL')
        stubborn.push(run)
      }
    }
    if (stubborn.length > 0) {
      await Promise.all(stubborn.map((run) => this.waitForRunSettle(run, 500)))
    }
    for (const run of targets) {
      this.refreshRunLiveness(run)
    }
  }
}
