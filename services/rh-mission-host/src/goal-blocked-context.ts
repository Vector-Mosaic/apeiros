import type { GoalEpochDiagnosticEvent } from '../../../packages/codex-thread-core/dist/index.js'

type Statement = { content_id: string; revision: number }
type Block = {
  sequence: number
  association: 'native_turn' | 'active_turn_at_readback' | 'unknown'
}
type Turn = {
  root: string
  epoch: string
  turn: string | null
  terminal: boolean
  admissionFailed: boolean
  statements: Map<string, Statement>
  blocks: Map<number, Block>
}
type ContextStatus = 'awaiting_statement' | 'statement_reference_admitted' | 'no_completed_statement_observed' |
  'turn_identity_unavailable' | 'statement_admission_failed' | 'correlation_window_evicted'

/** Reference-only correlation. Content stays in the existing sanitized observation store. */
export class GoalBlockedContext {
  private readonly turns = new Map<string, Turn>()

  constructor(
    private readonly incarnation: string,
    private readonly publish: (fields: Record<string, unknown>) => void,
  ) {}

  diagnostic(event: GoalEpochDiagnosticEvent, epoch: string): void {
    const blocked = event.kind === 'goal_status_transition' && event.newGoalStatus === 'blocked'
    if (!blocked && event.kind !== 'root_turn_terminal') return
    // A readback may have no native turn identity. Use its explicitly observed
    // active turn, never guess the last completed turn from a different request.
    const turnId = event.turnId ?? (blocked ? event.activeTurnId : null)
    const state = this.state(event.rootThreadId, epoch, turnId)
    if (!blocked) {
      state.terminal = true
      if (state.statements.size === 0) this.reportMissing(state)
      return
    }
    if (state.blocks.has(event.sequence)) return
    if (state.blocks.size >= 64) {
      const oldest = state.blocks.values().next().value as Block
      this.emit(state, oldest, 'correlation_window_evicted')
      state.blocks.delete(oldest.sequence)
    }
    const block: Block = { sequence: event.sequence, association: event.turnId !== null
      ? 'native_turn' : event.activeTurnId !== null ? 'active_turn_at_readback' : 'unknown' }
    state.blocks.set(block.sequence, block)
    if (state.statements.size > 0) {
      for (const statement of state.statements.values()) this.emit(state, block, 'statement_reference_admitted', statement)
    } else this.emit(state, block, this.missingStatus(state))
  }

  statement(root: string, epoch: string, turn: string, statement: Statement | null): void {
    const state = this.state(root, epoch, turn)
    if (statement === null) {
      state.admissionFailed = true
      this.reportMissing(state)
      return
    }
    const previous = state.statements.get(statement.content_id)
    if (previous?.revision === statement.revision) return
    if (!previous && state.statements.size >= 32) {
      // Do not silently promise complete pre-transition correlation after loss.
      for (const block of state.blocks.values()) this.emit(state, block, 'correlation_window_evicted')
      state.statements.delete(state.statements.keys().next().value as string)
      state.admissionFailed = true
    }
    state.statements.set(statement.content_id, statement)
    for (const block of state.blocks.values()) this.emit(state, block, 'statement_reference_admitted', statement)
  }

  private state(root: string, epoch: string, turn: string | null): Turn {
    const key = JSON.stringify([root, epoch, turn])
    let state = this.turns.get(key)
    if (state) return state
    // Bounded reference retention is not a time limit or a research constraint.
    if (this.turns.size >= 128) {
      const oldestKey = this.turns.keys().next().value as string
      const oldest = this.turns.get(oldestKey)!
      for (const block of oldest.blocks.values()) this.emit(oldest, block, 'correlation_window_evicted')
      this.turns.delete(oldestKey)
    }
    state = { root, epoch, turn, terminal: false, admissionFailed: false,
      statements: new Map(), blocks: new Map() }
    this.turns.set(key, state)
    return state
  }

  private missingStatus(state: Turn): ContextStatus {
    if (state.turn === null) return 'turn_identity_unavailable'
    if (state.admissionFailed) return 'statement_admission_failed'
    return state.terminal ? 'no_completed_statement_observed' : 'awaiting_statement'
  }

  private reportMissing(state: Turn): void {
    for (const block of state.blocks.values()) this.emit(state, block, this.missingStatus(state))
  }

  private emit(state: Turn, block: Block, status: ContextStatus, statement?: Statement): void {
    this.publish({
      executive_epoch_id: state.epoch,
      root_thread_id: state.root,
      observation_incarnation: this.incarnation,
      blocked_diagnostic_sequence: block.sequence,
      turn_id: state.turn,
      turn_association: block.association,
      context_status: status,
      native_reason_status: 'not_supplied_by_supported_goal_state',
      statement_content_id: statement?.content_id ?? null,
      statement_revision: statement?.revision ?? null,
    })
  }
}
