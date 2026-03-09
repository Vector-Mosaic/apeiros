import {
  type CodexRawAgentMessage,
  type CodexRawItem,
  type CodexRawSystemMessage,
  type CodexRawThreadReadResult,
  type CodexRawThreadSummary,
  type CodexRawTurn,
  type CodexRawUserMessage,
  type PublicThreadStatus,
  type ThreadDetail,
  type ThreadSummary,
  type TranscriptItem,
} from './types.js'
import { fromUnixSeconds, normalizeWorkspacePath } from './paths.js'

function compactWhitespace(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function inferTitle(rawThread: CodexRawThreadSummary): string {
  const named = compactWhitespace(rawThread.name ?? '')
  if (named) {
    return named
  }

  const preview = compactWhitespace(rawThread.preview ?? '')
  if (preview) {
    return preview.slice(0, 96)
  }

  return rawThread.id
}

function inferPreview(rawThread: CodexRawThreadSummary): string {
  return compactWhitespace(rawThread.preview ?? rawThread.name ?? '') || 'No preview available.'
}

function rawStatusType(rawThread: CodexRawThreadSummary): string | null {
  if (!rawThread.status) {
    return null
  }

  if (typeof rawThread.status === 'string') {
    return rawThread.status
  }

  return rawThread.status.type ?? null
}

function hasTurnError(turn: CodexRawTurn | undefined): boolean {
  return Boolean(turn?.error) || turn?.status === 'failed'
}

function lastTurn(rawThread: CodexRawThreadSummary): CodexRawTurn | undefined {
  return rawThread.turns?.[rawThread.turns.length - 1]
}

export function reducePublicThreadStatus(rawThread: CodexRawThreadSummary): PublicThreadStatus {
  const turn = lastTurn(rawThread)
  if (hasTurnError(turn)) {
    return 'error'
  }

  const turnStatus = turn?.status?.toLowerCase()
  if (turnStatus) {
    if (turnStatus.includes('approval')) {
      return 'waiting_on_approval'
    }

    if (turnStatus === 'completed' || turnStatus === 'done' || turnStatus === 'idle') {
      return 'done'
    }

    if (turnStatus === 'failed' || turnStatus === 'error') {
      return 'error'
    }

    return 'thinking'
  }

  const status = rawStatusType(rawThread)?.toLowerCase()
  if (!status || status === 'notloaded' || status === 'loaded' || status === 'completed' || status === 'done') {
    return 'done'
  }

  if (status.includes('approval')) {
    return 'waiting_on_approval'
  }

  if (status.includes('error') || status.includes('failed')) {
    return 'error'
  }

  return 'thinking'
}

function flattenUserContent(item: Extract<CodexRawItem, { type: 'userMessage' }>): string {
  const parts = (item.content ?? [])
    .filter((entry) => entry.type === 'text' && typeof entry.text === 'string')
    .map((entry) => entry.text?.trim() ?? '')
    .filter(Boolean)

  return parts.join('\n\n')
}

function isUserMessage(item: CodexRawItem): item is CodexRawUserMessage {
  return item.type === 'userMessage'
}

function isAgentMessage(item: CodexRawItem): item is CodexRawAgentMessage {
  return item.type === 'agentMessage'
}

function reduceSystemItem(turn: CodexRawTurn, item: CodexRawSystemMessage): TranscriptItem | null {
  const systemText = compactWhitespace(item.text ?? item.title ?? item.type)
  if (!systemText) {
    return null
  }

  return {
    id: item.id ?? `${turn.id}:${item.type}`,
    turnId: turn.id,
    role: 'system',
    text: systemText,
    createdAt: null,
  }
}

function reduceItem(turn: CodexRawTurn, item: CodexRawItem): TranscriptItem | null {
  if (isUserMessage(item)) {
    const text = flattenUserContent(item)
    if (!text) {
      return null
    }

    return {
      id: item.id,
      turnId: turn.id,
      role: 'user',
      text,
      createdAt: null,
    }
  }

  if (isAgentMessage(item)) {
    const text = item.text?.trim()
    if (!text) {
      return null
    }

    return {
      id: item.id,
      turnId: turn.id,
      role: 'assistant',
      text,
      createdAt: null,
    }
  }

  return reduceSystemItem(turn, item)
}

export function reduceTranscriptItems(rawThread: CodexRawThreadSummary): TranscriptItem[] {
  const items: TranscriptItem[] = []
  for (const turn of rawThread.turns ?? []) {
    for (const item of turn.items ?? []) {
      const reduced = reduceItem(turn, item)
      if (reduced) {
        items.push(reduced)
      }
    }
  }

  return items
}

export function toThreadSummary(rawThread: CodexRawThreadSummary): ThreadSummary {
  return {
    id: rawThread.id,
    title: inferTitle(rawThread),
    preview: inferPreview(rawThread),
    cwd: normalizeWorkspacePath(rawThread.cwd),
    createdAt: fromUnixSeconds(rawThread.createdAt),
    updatedAt: fromUnixSeconds(rawThread.updatedAt),
    source: rawThread.source ?? null,
    status: reducePublicThreadStatus(rawThread),
  }
}

export function toThreadDetail(rawThread: CodexRawThreadReadResult | CodexRawThreadSummary): ThreadDetail {
  const thread = 'thread' in rawThread ? rawThread.thread : rawThread
  return {
    thread: toThreadSummary(thread),
    items: reduceTranscriptItems(thread),
  }
}

export function summariseAgentMessage(item: CodexRawAgentMessage): string {
  return compactWhitespace(item.text ?? '')
}
