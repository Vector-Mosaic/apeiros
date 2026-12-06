import { randomBytes } from 'node:crypto'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import readline from 'node:readline'
import { fileURLToPath } from 'node:url'

import type { DynamicToolCallResult, DynamicToolSpec } from '../../codex-thread-core/dist/index.js'

export interface McpBridgeCallMeta {
  readonly connectionId: string
  readonly connectionOrdinal: number
  readonly isConcurrentHelper: boolean
  readonly callId: string
}

export type McpBridgeToolHandler = (
  toolName: string,
  args: Record<string, unknown>,
  meta: McpBridgeCallMeta,
) => Promise<DynamicToolCallResult>

export interface AcpMcpServerConfig {
  readonly name: string
  readonly command: string
  readonly args: readonly string[]
  readonly env: readonly { readonly name: string; readonly value: string }[]
}

const DEFAULT_MCP_PROTOCOL_VERSION = '2024-11-05'
const SERVER_NAME = 'rh_mission_host'
const SERVER_VERSION = '1.0.0'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

const UNSUPPORTED_RE2_LOOKAROUND = /\(\?[=!<]/

function sanitizeRe2Pattern(raw: string): string | null {
  const rewritten = raw.replaceAll('(?![\\s\\S])', '$')
  if (UNSUPPORTED_RE2_LOOKAROUND.test(rewritten)) {
    return null
  }
  return rewritten
}

/**
 * Recursively clone a JSON Schema and sanitize ECMA-262 regex patterns for Go RE2
 * compatibility (used by `agy` Draft 2020-12 MCP tool validation):
 * - Replaces `(?![\s\S])` end-of-string anchors with `$`.
 * - Omits any remaining `pattern` containing lookarounds (`(?=`, `(?!`, `(?<=`, `(?<!`),
 *   leaving all other schema constraints intact while Core enforces the exact regex on call.
 * Never mutates the input schema.
 */
export function sanitizeMcpSchemaForRe2(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map((item) => sanitizeMcpSchemaForRe2(item))
  }
  if (!isRecord(value)) {
    return value
  }
  const out: Record<string, unknown> = {}
  for (const [key, entry] of Object.entries(value)) {
    if (key === 'pattern' && typeof entry === 'string') {
      const sanitized = sanitizeRe2Pattern(entry)
      if (sanitized !== null) {
        out[key] = sanitized
      }
      continue
    }
    if (key === 'patternProperties' && isRecord(entry)) {
      const sanitizedProps: Record<string, unknown> = {}
      for (const [patKey, patSchema] of Object.entries(entry)) {
        const sanitizedKey = sanitizeRe2Pattern(patKey)
        if (sanitizedKey !== null) {
          sanitizedProps[sanitizedKey] = sanitizeMcpSchemaForRe2(patSchema)
        }
      }
      out[key] = sanitizedProps
      continue
    }
    out[key] = sanitizeMcpSchemaForRe2(entry)
  }
  return out
}

function normalizeMcpInputSchema(schema: unknown): Record<string, unknown> {
  if (!isRecord(schema)) {
    return { type: 'object', additionalProperties: true }
  }
  const sanitized = sanitizeMcpSchemaForRe2(schema) as Record<string, unknown>
  if (sanitized.type === 'object') {
    return sanitized
  }
  return { type: 'object', ...sanitized }
}

/** Strip `agy`-injected UI metadata (`toolSummary`) so closed RH schemas validate cleanly. */
export function stripAgyInjectedToolMetadata(rawArgs: unknown): Record<string, unknown> {
  if (!isRecord(rawArgs)) return {}
  if (!Object.hasOwn(rawArgs, 'toolSummary')) return { ...rawArgs }
  const { toolSummary: _ignored, ...cleaned } = rawArgs
  return cleaned
}

function toMcpToolResult(result: DynamicToolCallResult): {
  content: Array<Record<string, unknown>>
  isError: boolean
} {
  const content: Array<Record<string, unknown>> = []
  for (const item of result.contentItems) {
    if (item.type === 'inputText') {
      content.push({ type: 'text', text: item.text })
    } else if (item.type === 'inputImage') {
      const match = /^data:([^;,]+);base64,(.+)$/s.exec(item.imageUrl)
      if (match) {
        content.push({ type: 'image', mimeType: match[1]!, data: match[2]! })
      } else {
        content.push({ type: 'text', text: `[image:${item.imageUrl}]` })
      }
    }
  }
  if (content.length === 0) {
    content.push({ type: 'text', text: '' })
  }
  return { content, isError: !result.success }
}

/**
 * Host-owned MCP bridge speaking JSON-RPC 2.0 over a short private Unix domain socket
 * paired with `mcp-stdio-relay.js`. Exposes the participant's exact dynamic tools and
 * strips `agy`-injected `toolSummary` before dispatching to Host tool handlers.
 */
export class ParticipantMcpBridge {
  readonly relayScriptPath: string
  private socketDir: string | null = null
  private _socketPath: string | null = null
  private server: net.Server | null = null
  private readonly sockets = new Set<net.Socket>()
  private readonly connectionOrdinals = new Map<string, number>()
  private activeRootConnectionId: string | null = null
  private nextConnectionOrdinal = 0
  private tools: readonly DynamicToolSpec[]
  private readonly handler: McpBridgeToolHandler
  private closed = false

  constructor(tools: readonly DynamicToolSpec[], handler: McpBridgeToolHandler) {
    this.tools = [...tools]
    this.handler = handler
    this.relayScriptPath = fileURLToPath(new URL('./mcp-stdio-relay.js', import.meta.url))
  }

  get socketPath(): string {
    if (!this._socketPath) {
      throw new Error('ParticipantMcpBridge has not been started')
    }
    return this._socketPath
  }

  activeConnectionCount(): number {
    return this.sockets.size
  }

  observedConnectionIds(): readonly string[] {
    return [...this.connectionOrdinals.keys()]
  }

  updateTools(tools: readonly DynamicToolSpec[]): void {
    this.tools = [...tools]
  }

  mcpServerConfig(serverName = SERVER_NAME): AcpMcpServerConfig {
    return {
      name: serverName,
      command: process.execPath,
      args: [this.relayScriptPath, this.socketPath],
      env: [],
    }
  }

  async start(): Promise<string> {
    if (this.server !== null && this._socketPath !== null) {
      return this._socketPath
    }
    if (this.closed) {
      throw new Error('ParticipantMcpBridge has been closed')
    }
    // Keep the socket path short (< 40 bytes) to stay well within Linux's 108-byte sun_path limit.
    const shortId = randomBytes(6).toString('hex')
    const socketDir = path.join(os.tmpdir(), `rh-acp-${shortId}`)
    await fs.promises.mkdir(socketDir, { recursive: true, mode: 0o700 })
    await fs.promises.chmod(socketDir, 0o700)
    const socketPath = path.join(socketDir, 'b.sock')

    const server = net.createServer((socket) => this.handleConnection(socket))
    await new Promise<void>((resolve, reject) => {
      server.once('error', reject)
      server.listen(socketPath, () => {
        server.off('error', reject)
        resolve()
      })
    })
    await fs.promises.chmod(socketPath, 0o600)
    this.socketDir = socketDir
    this._socketPath = socketPath
    this.server = server
    return socketPath
  }

  private handleConnection(socket: net.Socket): void {
    this.sockets.add(socket)
    this.nextConnectionOrdinal += 1
    const connectionOrdinal = this.nextConnectionOrdinal
    const connectionId = `mcp-conn-${connectionOrdinal}`
    this.connectionOrdinals.set(connectionId, connectionOrdinal)
    const isConcurrentHelper = this.activeRootConnectionId !== null
    if (!isConcurrentHelper) {
      this.activeRootConnectionId = connectionId
    }

    const reader = readline.createInterface({ input: socket, crlfDelay: Infinity })
    const send = (payload: Record<string, unknown>) => {
      if (socket.destroyed || !socket.writable) return
      socket.write(`${JSON.stringify({ jsonrpc: '2.0', ...payload })}\n`)
    }

    reader.on('line', (line) => {
      const trimmed = line.trim()
      if (!trimmed) return
      let message: unknown
      try {
        message = JSON.parse(trimmed)
      } catch {
        send({ id: null, error: { code: -32700, message: 'Parse error' } })
        return
      }
      if (!isRecord(message)) {
        send({ id: null, error: { code: -32600, message: 'Invalid Request' } })
        return
      }
      void this.handleRpcMessage(message, connectionId, connectionOrdinal, isConcurrentHelper, send)
    })

    const cleanup = () => {
      reader.close()
      this.sockets.delete(socket)
      if (this.activeRootConnectionId === connectionId) {
        this.activeRootConnectionId = null
      }
    }
    socket.once('close', cleanup)
    socket.once('error', cleanup)
  }

  private async handleRpcMessage(
    message: Record<string, unknown>,
    connectionId: string,
    connectionOrdinal: number,
    isConcurrentHelper: boolean,
    send: (payload: Record<string, unknown>) => void,
  ): Promise<void> {
    const method = typeof message.method === 'string' ? message.method : null
    const hasId = Object.hasOwn(message, 'id') && message.id !== undefined
    const id = message.id
    const params = isRecord(message.params) ? message.params : {}

    if (!method) {
      if (hasId) send({ id, error: { code: -32600, message: 'Missing method' } })
      return
    }
    // Notifications (no id) require no response.
    if (!hasId) {
      return
    }

    if (method === 'initialize') {
      const requestedVersion =
        typeof params.protocolVersion === 'string' && params.protocolVersion.trim()
          ? params.protocolVersion
          : DEFAULT_MCP_PROTOCOL_VERSION
      send({
        id,
        result: {
          protocolVersion: requestedVersion,
          capabilities: { tools: { listChanged: false } },
          serverInfo: { name: SERVER_NAME, version: SERVER_VERSION },
        },
      })
      return
    }

    if (method === 'ping') {
      send({ id, result: {} })
      return
    }

    if (method === 'tools/list') {
      send({
        id,
        result: {
          tools: this.tools.map((spec) => ({
            name: spec.name,
            description: spec.description,
            inputSchema: normalizeMcpInputSchema(spec.inputSchema),
          })),
        },
      })
      return
    }

    if (method === 'tools/call') {
      const toolName = typeof params.name === 'string' ? params.name : ''
      if (!toolName || !this.tools.some((spec) => spec.name === toolName)) {
        send({
          id,
          error: { code: -32602, message: `Unknown tool: ${toolName}` },
        })
        return
      }
      const cleanedArgs = stripAgyInjectedToolMetadata(params.arguments)
      const callId = `${connectionId}:${String(id)}`
      try {
        const result = await this.handler(toolName, cleanedArgs, {
          connectionId,
          connectionOrdinal,
          isConcurrentHelper,
          callId,
        })
        send({ id, result: toMcpToolResult(result) })
      } catch (error) {
        const messageText = error instanceof Error ? error.message : String(error)
        send({
          id,
          result: {
            content: [{ type: 'text', text: JSON.stringify({ status: 'error', error: { message: messageText } }) }],
            isError: true,
          },
        })
      }
      return
    }

    send({ id, error: { code: -32601, message: `Method not found: ${method}` } })
  }

  async close(): Promise<void> {
    if (this.closed) return
    this.closed = true
    for (const socket of this.sockets) {
      socket.destroy()
    }
    this.sockets.clear()
    const server = this.server
    this.server = null
    if (server !== null) {
      await new Promise<void>((resolve) => server.close(() => resolve()))
    }
    const socketPath = this._socketPath
    const socketDir = this.socketDir
    this._socketPath = null
    this.socketDir = null
    if (socketPath) {
      try {
        await fs.promises.unlink(socketPath)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
      }
    }
    if (socketDir) {
      await fs.promises.rm(socketDir, { recursive: true, force: true })
    }
  }
}
