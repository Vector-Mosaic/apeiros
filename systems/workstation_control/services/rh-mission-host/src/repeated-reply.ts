import { createHash } from 'node:crypto'
import type { CodexExecutionObservation } from '../../../packages/codex-thread-core/dist/index.js'
import type { ContinuingRole } from './participant-continuation-guidance.js'

// Empty Host dispatch records carry no participant input. The control method
// also serves hold/release. The Host checks custody, holds and scope separately
// at admission. A rejected dispatch, steer or interrupt still breaks the run.
const hostCensus = new Set(['thread/read', 'thread/turns/list', 'thread/goal/get',
  'thread/managed/control', 'thread/managed/commands', 'thread/managed/commandStates/read'])

export function repeatedReplyHint(role: ContinuingRole): string {
  const observed = ' On consecutive ordinary turns the Host saw final replies and no other action from this root. A final reply here sends no message to other participants. '
  if (role === 'researcher') {
    return observed + 'If you need a decision, convey the specific need to the responsible executive once. Keep the affected step open and start independent mathematical work now. Develop a promising alternative or a new question toward the Mission objective. Avoid repeating the same report or inventing chores.'
  }
  return observed + (role === 'executive'
    ? 'Advance the investigation or resolve a pending decision. Check the team’s work behind research_coverage and act on an opportunity. Give direction directly to affected researchers, use available capacity and bring wider decisions to Role1.'
    : 'Look across investigations for a decision, uncovered opportunity or connection that would change the mathematics. Check the work behind research_coverage and act on what matters through the responsible participants. Stay available to direct the Mission.')
}

/** A hint for the same continuation only. No transcript is kept here. An
 * observation gap, an intervening action or an ambiguous boundary cancels it.
 * A repeated reply establishes neither completion nor an instruction to stop. */
export class RepeatedReply {
  private current?: { turn: string; digest?: string; request?: string }
  private prior?: { turn: string; digest: string; same: boolean; request?: string; consecutive: number }

  private expected?: { exact: string; ordinary: string; scope: string }
  private currentScope?: string

  /** Only the local Host knows the complete text it just admitted. Changing
   * read-only observations must not hide reply-only loops. Never match on
   * a prefix or strip anything from participant-authored messages. */
  admittedObservation(delivered: string, ordinary: string, scope: string) {
    if (this.currentScope !== scope) this.clear()
    this.currentScope = scope
    this.expected = { exact: createHash('sha256').update(delivered).digest('hex'),
      ordinary: createHash('sha256').update(ordinary).digest('hex'), scope }
  }

  observe(event: CodexExecutionObservation) {
    if (event.phase === 'rejected') { this.clear(); return }
    if (event.phase !== 'received') return
    const { root_thread_id: root, thread_id: thread, turn_id: turn } = event.identity
    if (!root || !thread || thread !== root) return
    const method = event.source_method
    // The boundary emits a receipt before the projected observation. Other
    // lifecycle events can represent actual work, including compaction.
    if (event.kind === 'lifecycle') {
      const { stage, state } = event.details
      if (!event.contents.length && (stage === 'native_receipt'
          || (stage === 'request_dispatch' && !turn && (hostCensus.has(method) || (method === 'turn/start' && !this.current)))
          || (method === 'thread/status/changed' && stage === 'thread_status' && (state === 'active' || state === 'idle')))) return
      if (!turn || event.contents.length || event.summary !== 'Turn lifecycle') return this.clear()
      if (method === 'turn/started') {
        if (state && state !== 'inProgress' && state !== 'active') return this.clear()
        if (this.current || this.prior?.turn === turn) this.clear()
        this.current = { turn }
        return
      }
      if (method !== 'turn/completed' || state !== 'completed' || this.current?.turn !== turn || !this.current.digest) {
        return this.clear()
      }
      const { request, digest } = this.current
      const consecutive = request && request === this.prior?.request ? this.prior.consecutive + 1 : 1
      const same = this.prior?.digest === digest && this.prior.request === request
      this.prior = { turn, digest, same, request, consecutive }
      delete this.current
      return
    }
    if (event.kind === 'coverage' && !event.contents.length) {
      const { reason, count } = event.details
      // Core projects agent mail as work or a separate unresolved-message
      // gap. These two empty transport observations accompany ordinary turns.
      // They cannot establish a reply. Only the typed completed items can.
      if (turn && turn === (this.current?.turn ?? this.prior?.turn) && count === 1
          && ((method === 'rawResponseItem/completed' && reason === 'unsupported_native_raw_item')
            || (method === 'rawResponse/completed' && reason === 'unsupported_native_notification'))) return
      if (reason === 'native_reasoning_content_not_projected'
          && (method === 'item/started' || method === 'item/completed' || method.startsWith('item/reasoning/'))) return
      if (reason === 'unsupported_native_notification'
          && (method === 'thread/tokenUsage/updated' || method === 'turn/moderationMetadata'
            || (method === 'thread/readState/changed' && !turn))) return
    }
    if (!turn || this.current?.turn !== turn || event.kind !== 'message') return this.clear()
    if (!this.current.digest && (method === 'item/agentMessage/delta' || (method === 'item/started'
        && (event.summary === 'Assistant message' || (event.summary === 'User message' && !this.current.request))))) return
    if (method === 'item/completed') {
      const [part, extra] = event.contents
      if (event.details.role === 'user' && !this.current.digest) {
        // Count only exact, unaccompanied continuation inputs. An intervening
        // message may carry a new direction even within the same assignment.
        if (this.current.request || !part?.complete || extra
            || part.field !== 'message' || part.update_mode !== 'snapshot' || !part.text) {
          this.clear()
        } else {
          const digest = createHash('sha256').update(part.text).digest('hex')
          const expected = this.expected
          delete this.expected
          if (expected && digest !== expected.exact) return this.clear()
          this.current.request = expected?.ordinary ?? digest
        }
        return
      }
      if (!this.current.digest && event.details.role === 'assistant' && event.details.phase !== 'commentary'
          && part?.primary_assistant_text && !extra && part.complete && part.update_mode === 'snapshot'
          && part.field === 'message' && part.text.trim()) {
        this.current.digest = createHash('sha256').update(part.text).digest('hex')
      } else this.clear()
    } else this.clear()
  }

  matches(id: string | null, prompt?: string): boolean {
    return !this.current && !!id && this.prior?.turn === id && this.prior.same
      && (!this.prior.request || !prompt || this.prior.request === createHash('sha256').update(prompt).digest('hex'))
  }

  // Distinct final messages need not have the same meaning. Recognize the
  // repeated interaction, without classifying the writer's mathematical intent.
  repliesOnly(id: string, ordinaryPrompt: string): boolean {
    return !this.current && this.prior?.turn === id && (this.prior.consecutive >= 3 || this.prior.same)
      && this.prior.request === createHash('sha256').update(ordinaryPrompt).digest('hex')
  }

  clear() { delete this.current; delete this.prior; delete this.expected; delete this.currentScope }
}
