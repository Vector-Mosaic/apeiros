import { scrubObservationText, type ObservationRedactionReason } from '../../codex-remote-core/dist/index.js'

/** Exact displayed fields on a native participant item. The caller binds the
 * native thread and owns access to the resulting messages. */
export interface VisibleParticipantItem {
  turnId: string
  itemId: string
  kind: 'reasoning_summary' | 'agent_message'
  phase: 'commentary' | 'partial_answer' | 'final_answer' | null
  parts: string[]
  redactions: ObservationRedactionReason[]
}

export function projectVisibleParticipantItem(turnId: string, item: unknown): VisibleParticipantItem | null {
  if (!turnId.trim() || !item || typeof item !== 'object' || Array.isArray(item)) return null
  const native = item as Record<string, unknown>
  if (typeof native.id !== 'string' || !native.id.trim()) return null
  let phase: VisibleParticipantItem['phase'] = null
  let parts: string[]
  if (native.type === 'reasoning' && Array.isArray(native.summary)) {
    parts = native.summary.filter((part): part is string => typeof part === 'string' && Boolean(part.trim()))
  } else if (native.type === 'agentMessage') {
    if (native.moderation !== null && native.moderation !== undefined) {
      const moderation = native.moderation as { moderated?: boolean; display?: unknown }
      // Only the native client can interpret a special display instruction.
      if (moderation.moderated !== false || moderation.display !== null) return null
    }
    if (native.phase !== null && native.phase !== undefined) {
      if (native.phase !== 'commentary' && native.phase !== 'partial_answer' && native.phase !== 'final_answer') return null
      phase = native.phase
    }
    if (typeof native.text !== 'string' || !native.text.trim()) return null
    parts = [native.text]
  } else {
    return null
  }
  if (!parts.length) return null
  const scrubbed = scrubObservationText(parts.join('\n\n'))
  // A sensitive span can start in one summary paragraph and end in another.
  // Preserve paragraph boundaries when safe, and redact the whole span otherwise.
  if (scrubbed.redactionCount) {
    const separate = parts.map((part) => scrubObservationText(part).text)
    parts = separate.join('\n\n') === scrubbed.text ? separate : [scrubbed.text]
  }
  return { turnId, itemId: native.id, kind: native.type === 'reasoning' ? 'reasoning_summary' : 'agent_message',
    phase, parts, redactions: scrubbed.reasons }
}
