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
