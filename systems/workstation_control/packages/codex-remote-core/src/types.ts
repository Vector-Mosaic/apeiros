export type PublicThreadStatus = 'thinking' | 'done' | 'waiting_on_approval' | 'error'

export interface SessionState {
  authenticated: boolean
  csrfToken: string | null
  expiresAt: string | null
}

export interface ThreadSummary {
  id: string
  title: string
  preview: string
  cwd: string | null
  createdAt: string | null
  updatedAt: string | null
  source: string | null
  status: PublicThreadStatus
}

export interface TranscriptItem {
  id: string
  turnId: string | null
  role: 'user' | 'assistant' | 'system'
  text: string
  createdAt: string | null
}

export interface ThreadDetail {
  thread: ThreadSummary
  items: TranscriptItem[]
}

export interface ThreadEventSnapshot {
  type: 'snapshot'
  threadId: string
  emittedAt: string
  detail: ThreadDetail
}

export interface CreateThreadRequest {
  prompt: string
}

export interface CreateThreadResponse {
  threadId: string
  turnId: string | null
}

export interface SubmitPromptRequest {
  prompt: string
}

export interface SubmitPromptResponse {
  threadId: string
  turnId: string | null
}

export interface HealthResponse {
  ok: boolean
}

export interface ReadyResponse {
  ok: boolean
  ready: boolean
  reason: string | null
}

export interface CodexRawStatusObject {
  type?: string | null
}

export interface CodexRawThreadSummary {
  id: string
  preview?: string | null
  createdAt?: number | null
  updatedAt?: number | null
  status?: CodexRawStatusObject | string | null
  cwd?: string | null
  source?: string | null
  name?: string | null
  turns?: CodexRawTurn[] | null
}

export interface CodexRawThreadReadResult {
  thread: CodexRawThreadSummary
}

export interface CodexRawTurn {
  id: string
  status?: string | null
  error?: unknown
  items?: CodexRawItem[] | null
}

export type CodexRawItem = CodexRawUserMessage | CodexRawAgentMessage | CodexRawSystemMessage

export interface CodexRawUserMessage {
  type: 'userMessage'
  id: string
  content?: Array<{ type?: string; text?: string | null }> | null
}

export interface CodexRawAgentMessage {
  type: 'agentMessage'
  id: string
  text?: string | null
}

export interface CodexRawSystemMessage {
  type: string
  id?: string
  text?: string | null
  title?: string | null
}
