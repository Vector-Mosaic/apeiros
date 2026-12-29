import type { ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantExecutionRecord, ParticipantParkedHelpers } from './participant-state.js'

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/** Take the old turn cut before a new Session replaces the parked readback.
 * This also works when the closing release had no recovery-notice support. */
export function parkedDirectHelpers(execution: ParticipantExecutionRecord, nextCustodyId: string): ParticipantParkedHelpers | null {
  const root = execution.nativeThreadId, custody = execution.nativeCustodyId
  const stopped = execution.lastNativeState
  const prior = stopped?.participant
  if (!root || !custody || custody === nextCustodyId || stopped?.state !== 'parked'
      || !execution.closedNativeCustodies[custody] || !record(prior) || prior.threadId !== root
      || prior.executionId !== execution.executionId || prior.freshness !== 'fresh' || prior.lifecycle !== 'suspended'
      || !record(prior.control) || prior.control.custodyId !== custody || prior.control.executionId !== execution.executionId
      || prior.control.held !== true || prior.control.helpersCoverage !== 'current_family_incarnation'
      || !Array.isArray(prior.control.helperMembers) || !Array.isArray(prior.internalHelpers)) return null
  const members = new Map(prior.control.helperMembers.filter(record).map(member => [member.threadId, member]))
  const turns: ParticipantParkedHelpers['turns'] = []
  for (const child of prior.internalHelpers) {
    if (!record(child) || child.internalHelperParentThreadId !== root || child.internalHelperClosed === true
        || child.freshness !== 'fresh' || child.executionId !== execution.executionId || typeof child.threadId !== 'string'
        || !record(child.control) || child.control.held !== true || child.control.executionId !== execution.executionId
        || typeof child.activeTurnId !== 'string' || !child.activeTurnId || !record(child.latestTurn)
        || child.activeTurnId !== child.latestTurn.id
        || (child.latestTurn.status !== 'inProgress' && child.latestTurn.status !== 'active')) continue
    const member = members.get(child.threadId)
    const original = execution.nativeHelpers?.[child.threadId]
    if (member?.parentThreadId !== root || member.closed === true || member.custodyId !== child.control.custodyId
        || original?.parentThreadId !== root || original.nativeCustodyId !== member.custodyId
        || !original.closedNativeCustodies[original.nativeCustodyId]) continue
    turns.push({ threadId: child.threadId, custodyId: original.nativeCustodyId, turnId: child.activeTurnId })
  }
  return turns.length ? { rootCustodyId: custody, turns } : null
}

export type InterruptedHelper = { thread_id: string; turn_id: string; agent_path?: string }

// A notice, an accepted tool call, a new native turn, and a model reply
// are separate observations. Only the inference owner can report the last.
// This cache is advisory and local to one parent Session. It never grants
// a turn, changes a receipt, or causes an idle participant to be woken.
export class HelperHandoffActivity {
  private readonly presented = new Map<string, string>()
  // A restored idle session can be released before the parent even receives
  // the notice. This is a resource decision, not a decision about the task.
  private readonly unloadedAtNotice = new Map<string, { custody: string; operation: string; sequence: number }>()
  private opening?: { predecessor: string | null; scope: string }
  private lastReport = ''

  constructor(readonly custodyId: string) {}

  presentedAtHold(parent: ManagedParticipantState, scope: string, turns: InterruptedHelper[],
      retained?: ParticipantExecutionRecord['nativeHelpers']) {
    if (!turns.length || !parent.control?.held || parent.control.custodyId !== this.custodyId) return
    const members = new Map(parent.control.helperMembers?.map(m => [m.threadId, m]))
    for (const { thread_id, turn_id } of turns) {
      this.presented.set(thread_id, turn_id)
      this.unloadedAtNotice.delete(thread_id)
      const member = members.get(thread_id)
      const child = retained?.[thread_id]
      if (!member?.closed || !member.retirementOperationId || member.parentThreadId !== parent.threadId || !child ||
          child.nativeCustodyId !== member.custodyId || child.nativeThreadId !== thread_id ||
          child.parentThreadId !== parent.threadId) continue
      const closed = child.closedNativeCustodies[member.custodyId]
      if (!closed || closed.custodyId !== member.custodyId || closed.nativeThreadId !== thread_id ||
          closed.executionId !== parent.executionId || closed.lostSession || closed.finalCommandSequence === null ||
          closed.finalCommandSequence !== member.finalCommandSequence) continue
      this.unloadedAtNotice.set(thread_id, { custody: member.custodyId, operation: member.retirementOperationId,
        sequence: closed.finalCommandSequence })
    }
    this.opening = { predecessor: parent.latestTurn?.id ?? null, scope }
  }

  observe(parent: ManagedParticipantState) {
    const control = parent.control
    if (parent.freshness !== 'fresh' || control?.custodyId !== this.custodyId ||
        control.executionId !== parent.executionId || control.held ||
        control.helpersCoverage !== 'current_family_incarnation') return
    const counts = control.familyHelperCalls
    const observed = counts && typeof counts === 'object' && !Array.isArray(counts) && Object.entries(counts).every(
      ([key, value]) => /^(spawn|queue|followup)_(attempted|accepted(_(active|idle|unknown|parent))?|failed|interrupted|duplicate_path|execution_capacity|other_capacity|closed|not_found|target_error|report_retained)$/.test(key)
        && Number.isSafeInteger(value) && value >= 0)
    if (!this.presented.size && !observed) return
    const pending: string[] = []
    let retired = 0, newTurns = 0
    if (this.presented.size) {
      const members = new Map(control.helperMembers?.map(m => [m.threadId, m]))
      for (const child of parent.internalHelpers ?? []) {
        const previous = this.presented.get(child.threadId)
        const member = members.get(child.threadId)
        if (!previous || !member || child.freshness !== 'fresh' || child.executionId !== parent.executionId
            || member.parentThreadId !== parent.threadId || child.internalHelperParentThreadId !== parent.threadId
            || child.control?.custodyId !== member.custodyId || child.control.executionId !== parent.executionId) continue
        if ((child.activeTurnId && child.activeTurnId !== previous) ||
            (child.latestTurn?.id && child.latestTurn.id !== previous)) newTurns++
        else {
          const unloaded = this.unloadedAtNotice.get(child.threadId)
          const sameClosure = unloaded && member.closed && child.internalHelperClosed &&
            unloaded.custody === member.custodyId && unloaded.operation === member.retirementOperationId &&
            unloaded.sequence === member.finalCommandSequence && unloaded.sequence === child.control.commandSequence
          if (!sameClosure && (child.internalHelperClosed || member.closed)) { retired++; continue }
          if (unloaded && !sameClosure) continue
          if (child.activeTurnId === null && child.latestTurn?.id === previous &&
              child.latestTurn.status === 'interrupted') pending.push(child.threadId)
        }
      }
    }
    const report = { helper_calls: observed ? counts : null, presented: this.presented.size,
      later_turn: newTurns, still_interrupted: pending.length, closed_without_observed_turn: retired,
      unconfirmed: this.presented.size - newTurns - retired - pending.length }
    const key = JSON.stringify(report)
    const changed = key !== this.lastReport
    this.lastReport = key
    return { changed, report, pending }
  }

  // At most one reminder, only on a natural successor after the parent
  // has had a turn to act on the original notice. Old scopes cannot steer
  // the new one. Never interpolate worker-authored free text.
  reminder(scope: string, predecessor: string | null, pending: string[]): string | undefined {
    if (!this.opening || scope !== this.opening.scope || !predecessor ||
        predecessor === this.opening.predecessor || !pending.length) return
    const ids = pending.filter(id => this.presented.has(id) && /^[a-zA-Z0-9_-]{1,80}$/.test(id))
    if (!ids.length) return
    return ' At the last check these helpers still had the interrupted turn as their latest turn: ' +
      ids.join(', ') + '. Check what remains useful. Use followup_task for distinct unfinished work on the original thread.' +
      (ids.some(id => this.unloadedAtNotice.has(id)) ? ' Releasing an idle session during restart still allows this explicit follow-up.' : '') +
      ' Leave work already covered or superseded alone.'
  }

  reminderAdmitted() { this.opening = undefined }
}

/** A retired Session can still retain an interrupted latest turn. The parent
 * decides what remains useful. Exclude deliberate stops preceding the park,
 * results that settled during the stop, and any intervening follow-up. */
export function interruptedDirectHelpers(execution: ParticipantExecutionRecord, held: ManagedParticipantState,
  parked: ParticipantParkedHelpers): InterruptedHelper[] {
  const root = execution.nativeThreadId
  if (!root || held.threadId !== root || held.executionId !== execution.executionId || !held.control?.held
      || held.control.executionId !== execution.executionId || held.control.custodyId !== execution.nativeCustodyId
      || held.control.custodyId === parked.rootCustodyId
      || held.freshness !== 'fresh' || held.control.helpersCoverage !== 'current_family_incarnation'
      || !held.internalHelpers || !held.control.helperMembers) throw new Error('Helper recovery requires the current held parent census')
  const current = new Map(held.internalHelpers.map(child => [child.threadId, child]))
  const members = new Map(held.control.helperMembers.map(member => [member.threadId, member]))
  const interrupted: InterruptedHelper[] = []
  for (const turn of parked.turns) {
    const child = current.get(turn.threadId)
    const member = members.get(turn.threadId)
    const retained = execution.nativeHelpers?.[turn.threadId]
    if (!child || child.executionId !== execution.executionId || child.internalHelperParentThreadId !== root
        || child.freshness !== 'fresh' || !child.control?.held || child.control.executionId !== execution.executionId
        || child.control.custodyId === turn.custodyId
        || member?.parentThreadId !== root || member.custodyId !== child.control.custodyId
        || retained?.parentThreadId !== root || retained.nativeCustodyId !== member.custodyId
        || !retained.closedNativeCustodies[turn.custodyId]
        || child.activeTurnId !== null || child.latestTurn?.id !== turn.turnId || child.latestTurn.status !== 'interrupted') continue
    interrupted.push({ thread_id: turn.threadId, turn_id: turn.turnId,
      ...(child.internalHelperAgentPath ? { agent_path: child.internalHelperAgentPath } : {}) })
  }
  return interrupted
}

export function helperRecoveryText(parentThreadId: string, turns: InterruptedHelper[]): string {
  if (!turns.length) throw new Error('A helper recovery notice requires an interrupted turn')
  return [
    'Mission Host recovery. These direct helpers were working at the pause. The same turns were interrupted on restart. You decide what still needs attention. This notice launched no follow-up.',
    JSON.stringify({ parent_thread_id: parentThreadId, interrupted_helpers: turns }),
    'Check existing messages, captures and operation or calculation outcomes before repeating work. To find captured assignments and results, use rh_mission_research_read with the relevant thread_id as query. Read the matching capture and check its native_lineage.',
    JSON.stringify({ mode: 'retrieve', selection: { mode: 'search', query: turns[0]!.thread_id, kinds: ['capture'],
      purpose: 'Check the original helper task and any work it returned before deciding what remains.' } }),
    'These interrupted turns do not restart themselves. Waiting or reading their status will not continue them. For distinct unfinished work still worth pursuing in parallel, use followup_task with the original agent_path or thread_id and the remaining task. Preserve the depth-1 limit. Take over when appropriate. Leave finished, superseded or unnecessary work closed. This changes no assignment or permission.',
  ].join('\n')
}
