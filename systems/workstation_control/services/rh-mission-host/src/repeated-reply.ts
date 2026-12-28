import { createHash } from 'node:crypto'
import type { CodexExecutionObservation } from '../../../packages/codex-thread-core/dist/index.js'

/** A hint for the same continuation only. No transcript is kept here. An
 * observation gap, an intervening action or an ambiguous boundary cancels it.
 * A repeated reply establishes neither completion nor an instruction to stop. */
export class RepeatedReply {
  private current?: { turn: string; digest?: string; request?: string }
  private prior?: { turn: string; digest: string; same: boolean; request?: string; consecutive: number }

  observe(event: CodexExecutionObservation) {
    if (event.phase === 'rejected') { this.clear(); return }
    if (event.phase !== 'received') return
    const { root_thread_id: root, thread_id: thread, turn_id: turn } = event.identity
    if (!root || !thread || thread !== root) return
    // Generic receive/processed bookkeeping surrounds the semantic event.
    // Private reasoning is deliberately never observed. Token meters and
    // moderation annotations carry no action completion. The native unread
    // marker has no turn and can arrive between the final and turn/completed.
    if (event.kind === 'lifecycle' && event.summary !== 'Turn lifecycle') return
    if (event.kind === 'coverage' && (event.details.reason === 'native_reasoning_content_not_projected'
        || (event.details.reason === 'unsupported_native_notification'
          && (['thread/tokenUsage/updated', 'turn/moderationMetadata'].includes(event.source_method)
            || (event.source_method === 'thread/readState/changed' && !turn && !event.contents.length))))) return
    if (event.kind === 'coverage' || event.kind === 'error' || event.kind === 'tool' || event.kind === 'command'
      || event.kind === 'file' || event.kind === 'work' || event.kind === 'artifact'
      || event.source_method.includes('compact')) {
      this.clear()
      return
    }
    if (!turn) return
    if (event.source_method === 'turn/started') {
      if (this.current || this.prior?.turn === turn) this.clear()
      this.current = { turn }
      return
    }
    if (this.current?.turn !== turn) return
    if (event.kind === 'message' && event.source_method === 'item/completed') {
      const [part, extra] = event.contents
      if (event.details.role === 'user' && !this.current.digest) {
        // Count only exact, unaccompanied continuation inputs. An intervening
        // message may carry a new direction even within the same assignment.
        if (this.current.request || !part?.complete || extra
            || part.field !== 'message' || part.update_mode !== 'snapshot' || !part.text) {
          this.clear()
        } else this.current.request = createHash('sha256').update(part.text).digest('hex')
        return
      }
      if (!this.current.digest && event.details.role === 'assistant' && event.details.phase !== 'commentary'
          && part?.primary_assistant_text && !extra && part.complete && part.update_mode === 'snapshot'
          && part.field === 'message' && part.text.trim()) {
        this.current.digest = createHash('sha256').update(part.text).digest('hex')
      } else this.clear()
    } else if (event.source_method === 'turn/completed') {
      const { digest } = this.current
      if (event.kind === 'lifecycle' && event.details.state === 'completed' && digest) {
        const { request } = this.current
        const consecutive = request && request === this.prior?.request ? this.prior.consecutive + 1 : 1
        const same = this.prior?.digest === digest && this.prior.request === request
        this.prior = { turn, digest, same, request, consecutive }
        delete this.current
      } else this.clear()
    }
  }

  matches(id: string | null, prompt?: string): boolean {
    return !!id && this.prior?.turn === id && this.prior.same
      && (!this.prior.request || !prompt || this.prior.request === createHash('sha256').update(prompt).digest('hex'))
  }

  // Distinct final messages need not have the same meaning. Recognize the
  // repeated interaction, without classifying the writer's mathematical intent.
  repliesOnly(id: string, ordinaryPrompt: string): boolean {
    return this.prior?.turn === id && (this.prior.consecutive >= 3 || this.prior.same)
      && this.prior.request === createHash('sha256').update(ordinaryPrompt).digest('hex')
  }

  clear() { delete this.current; delete this.prior }
}
