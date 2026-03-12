import { spawn } from 'node:child_process'
import { EventEmitter } from 'node:events'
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

export class CodexAppServerBoundary extends EventEmitter implements CodexBoundary {
  private readonly logger = createLogger('codex_boundary')
  private readonly pending = new Map<string, PendingRequest>()
  private child: ReturnType<typeof spawn> | null = null
  private lineReader: readline.Interface | null = null
  private nextId = 1
  private ready = false
  private readyReason: string | null = 'starting'
  private startPromise: Promise<void> | null = null
  private stopped = false
  private restartTimer: NodeJS.Timeout | null = null
  private readonly resumedThreadIds = new Set<string>()

  constructor(
    private readonly cliPath: string,
    private readonly workspaceRoot: string,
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

    this.stopped = false
    this.startPromise = this.doStart().finally(() => {
      this.startPromise = null
    })
    return this.startPromise
  }

  private async doStart(): Promise<void> {
    this.ready = false
    this.readyReason = 'starting'
    this.resumedThreadIds.clear()
    const child = spawn(this.cliPath, ['app-server'], {
      cwd: this.workspaceRoot,
      shell: process.platform === 'win32',
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    this.child = child

    child.stderr.setEncoding('utf8')
    child.stderr.on('data', (chunk) => {
      this.logger.warn('bridge.boundary.stderr', { message: String(chunk).trim() })
    })

    child.once('exit', (code) => {
      this.ready = false
      this.readyReason = `boundary exited with code ${code ?? 'unknown'}`
      this.resumedThreadIds.clear()
      for (const pending of this.pending.values()) {
        clearTimeout(pending.timeout)
        pending.reject(new Error(this.readyReason))
      }
      this.pending.clear()

      if (this.stopped) {
        return
      }

      this.logger.warn('bridge.boundary.failed', { code })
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

      const message = JSON.parse(trimmed)
      if (message.id && this.pending.has(message.id)) {
        const pending = this.pending.get(message.id)
        if (pending) {
          clearTimeout(pending.timeout)
          this.pending.delete(message.id)
          if (message.error) {
            pending.reject(new Error(formatJsonRpcError(message.error)))
          } else {
            pending.resolve(message)
          }
        }
        return
      }

      this.emit('notification', message)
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
    this.ready = true
    this.readyReason = null
    this.logger.info('bridge.boundary.connected', { cliPath: this.cliPath })
  }

  private async ensureReady(): Promise<void> {
    if (!this.ready) {
      await this.start()
    }
  }

  private request(method: string, params: unknown, timeoutMs = 20_000): Promise<any> {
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
        reject(new Error(`request timed out: ${method}`))
      }, timeoutMs)

      this.pending.set(id, {
        resolve,
        reject,
        timeout,
      })

      stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`)
    })
  }

  isReady(): boolean {
    return this.ready
  }

  getReadyReason(): string | null {
    return this.readyReason
  }

  async sanityCheck(): Promise<void> {
    const result = await this.request('config/read', {})
    if (!result?.result?.config) {
      throw new Error('boundary sanity check did not return config')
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

  subscribe(listener: (message: any) => void): () => void {
    this.on('notification', listener)
    return () => this.off('notification', listener)
  }

  async stop(): Promise<void> {
    this.stopped = true
    this.ready = false
    this.readyReason = 'stopped'
    if (this.restartTimer) {
      clearTimeout(this.restartTimer)
      this.restartTimer = null
    }
    this.resumedThreadIds.clear()
    this.lineReader?.close()
    this.child?.kill()
    this.lineReader = null
    this.child = null
  }
}
