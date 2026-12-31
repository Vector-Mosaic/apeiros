import type { ManagedParticipantControl, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantExecutionRecord, ParticipantNativeHelperCustody, ParticipantParkedHelpers } from './participant-state.js'

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/** Take the old turn cut before a new Session replaces the parked readback.
 * This also works when the closing release had no recovery-notice support. */
export function parkedFamilyHelpers(execution: ParticipantExecutionRecord, nextCustodyId: string): ParticipantParkedHelpers | null {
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
  const children = new Map(prior.internalHelpers.filter(record).map(child => [child.threadId, child]))
  if (children.size !== prior.internalHelpers.length || members.size !== prior.control.helperMembers.length) return null
  const parked = (id: string, parent: string) => {
    const child = children.get(id), member = members.get(id), retained = execution.nativeHelpers?.[id]
    if (!child || child.internalHelperParentThreadId !== parent || child.internalHelperClosed === true
        || child.lifecycle === 'retired' || child.freshness !== 'fresh' || child.executionId !== execution.executionId
        || !record(child.control) || child.control.held !== true || child.control.executionId !== execution.executionId
        || member?.parentThreadId !== parent || member.closed === true || member.custodyId !== child.control.custodyId
        || retained?.parentThreadId !== parent || retained.nativeCustodyId !== member.custodyId
        || !retained.closedNativeCustodies[retained.nativeCustodyId]) return null
    return { threadId: id, custodyId: retained.nativeCustodyId }
  }
  const turns: ParticipantParkedHelpers['turns'] = []
  for (const child of children.values()) {
    const parent = child.internalHelperParentThreadId
    if (typeof parent !== 'string' || typeof child.threadId !== 'string'
        || typeof child.activeTurnId !== 'string' || !child.activeTurnId || !record(child.latestTurn)
        || child.activeTurnId !== child.latestTurn.id
        || (child.latestTurn.status !== 'inProgress' && child.latestTurn.status !== 'active')) continue
    const original = parked(child.threadId, parent)
    if (!original) continue
    if (parent === root) turns.push({ ...original, turnId: child.activeTurnId })
    else if (execution.role === 'role1') {
      const via = parked(parent, root)
      if (via) turns.push({ ...original, turnId: child.activeTurnId, via })
    }
  }
  return turns.length ? { rootCustodyId: custody, turns } : null
}

export type InterruptedHelper = { thread_id: string; turn_id: string; agent_path?: string; parent_thread_id?: string }
type Member = NonNullable<ManagedParticipantControl['helperMembers']>[number]
type Unloaded = { custody: string; operation: string; sequence: number }

// A Host-unloaded idle Session with an exact closure can still receive
// followup_task on its original thread. Never infer this from retired alone.
function unloaded(execution: string, parent: string, member?: Member, child?: ParticipantNativeHelperCustody): Unloaded | undefined {
  if (!member?.closed || !member.retirementOperationId || member.parentThreadId !== parent || !child
      || child.nativeCustodyId !== member.custodyId || child.nativeThreadId !== member.threadId
      || child.parentThreadId !== parent) return
  const closed = child.closedNativeCustodies[member.custodyId]
  if (!closed || closed.custodyId !== member.custodyId || closed.nativeThreadId !== member.threadId
      || closed.executionId !== execution || closed.lostSession || closed.finalCommandSequence === null
      || closed.finalCommandSequence !== member.finalCommandSequence) return
  return { custody: member.custodyId, operation: member.retirementOperationId, sequence: closed.finalCommandSequence }
}

function sameUnload(proof: Unloaded | undefined, member: Member, child: ManagedParticipantState): boolean {
  return !!proof && !!member.closed && !!child.internalHelperClosed &&
    proof.custody === member.custodyId && proof.operation === member.retirementOperationId &&
    proof.sequence === member.finalCommandSequence && proof.sequence === child.control?.commandSequence
}

// A notice, an accepted tool call, a new native turn, and a model reply
// are separate observations. Only the inference owner can report the last.
// This cache is advisory and local to one parent Session. It never grants
// a turn, changes a receipt, or causes an idle participant to be woken.
export class HelperHandoffActivity {
  private readonly presented = new Map<string, InterruptedHelper>()
  // A restored idle session can be released before the parent even receives
  // the notice. This is a resource decision, not a decision about the task.
  private readonly unloadedAtNotice = new Map<string, Unloaded>()
  private opening?: { predecessor: string | null; scope: string }
  private lastReport = ''

  constructor(readonly custodyId: string) {}

  presentedAtHold(parent: ManagedParticipantState, scope: string, turns: InterruptedHelper[],
      retained?: ParticipantExecutionRecord['nativeHelpers']) {
    if (!turns.length || !parent.control?.held || parent.control.custodyId !== this.custodyId) return
    const members = new Map(parent.control.helperMembers?.map(m => [m.threadId, m]))
    const remember = (id: string, directParent: string) => {
      const proof = unloaded(parent.executionId, directParent, members.get(id), retained?.[id])
      if (proof) this.unloadedAtNotice.set(id, proof)
      else this.unloadedAtNotice.delete(id)
    }
    for (const turn of turns) {
      this.presented.set(turn.thread_id, turn)
      remember(turn.thread_id, turn.parent_thread_id ?? parent.threadId)
      if (turn.parent_thread_id) remember(turn.parent_thread_id, parent.threadId)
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
      let children: Map<string, ManagedParticipantState> | undefined
      for (const child of parent.internalHelpers ?? []) {
        const listed = this.presented.get(child.threadId)
        const previous = listed?.turn_id
        const directParent = listed?.parent_thread_id ?? parent.threadId
        const member = members.get(child.threadId)
        if (!previous || !member || child.freshness !== 'fresh' || child.executionId !== parent.executionId
            || member.parentThreadId !== directParent || child.internalHelperParentThreadId !== directParent
            || child.control?.custodyId !== member.custodyId || child.control.executionId !== parent.executionId) continue
        if (directParent !== parent.threadId) {
          children ??= new Map(parent.internalHelpers?.map(c => [c.threadId, c]))
          const via = members.get(directParent), first = children.get(directParent)
          if (!first || !via || first.freshness !== 'fresh' || first.executionId !== parent.executionId
              || via.parentThreadId !== parent.threadId || first.internalHelperParentThreadId !== parent.threadId
              || first.control?.custodyId !== via.custodyId || first.control.executionId !== parent.executionId
              || ((via.closed || first.internalHelperClosed || first.lifecycle === 'retired')
                && !sameUnload(this.unloadedAtNotice.get(directParent), via, first))) continue
        }
        if ((child.activeTurnId && child.activeTurnId !== previous) ||
            (child.latestTurn?.id && child.latestTurn.id !== previous)) newTurns++
        else {
          const unloaded = this.unloadedAtNotice.get(child.threadId)
          const sameClosure = sameUnload(unloaded, member, child)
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
    const safe = (id: string) => /^[a-zA-Z0-9_-]{1,80}$/.test(id)
    const ids = pending.filter(id => this.presented.has(id) && safe(id) && safe(this.presented.get(id)?.parent_thread_id ?? id))
    if (!ids.length) return
    if (ids.some(id => this.presented.get(id)?.parent_thread_id)) {
      const named = ids.map(id => {
        const via = this.presented.get(id)?.parent_thread_id
        return via ? id + ' via ' + via : id
      })
      return ' At the last check these private helpers still had an interrupted latest turn. ' + named.join(', ') +
        '. Check existing work before any follow-up. For a nested helper contact its original direct parent once, combining outstanding items. Use followup_task only for useful unfinished work on an idle direct thread. Preserve strategic scope and leave covered work closed.'
    }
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
export function interruptedFamilyHelpers(execution: ParticipantExecutionRecord, held: ManagedParticipantState,
  parked: ParticipantParkedHelpers): InterruptedHelper[] {
  const root = execution.nativeThreadId
  if (!root || held.threadId !== root || held.executionId !== execution.executionId || !held.control?.held
      || held.control.executionId !== execution.executionId || held.control.custodyId !== execution.nativeCustodyId
      || held.control.custodyId === parked.rootCustodyId
      || held.freshness !== 'fresh' || held.control.helpersCoverage !== 'current_family_incarnation'
      || !held.internalHelpers || !held.control.helperMembers) throw new Error('Helper recovery requires the current held parent census')
  const current = new Map(held.internalHelpers.map(child => [child.threadId, child]))
  const members = new Map(held.control.helperMembers.map(member => [member.threadId, member]))
  if (current.size !== held.internalHelpers.length || members.size !== held.control.helperMembers.length) {
    throw new Error('Helper recovery has ambiguous native membership')
  }
  const recovered = (id: string, previous: string, parent: string) => {
    const child = current.get(id), member = members.get(id), retained = execution.nativeHelpers?.[id]
    if (!child || child.executionId !== execution.executionId || child.internalHelperParentThreadId !== parent
        || child.freshness !== 'fresh' || !child.control?.held || child.control.executionId !== execution.executionId
        || child.control.custodyId === previous || member?.parentThreadId !== parent || member.custodyId !== child.control.custodyId
        || retained?.parentThreadId !== parent || retained.nativeCustodyId !== member.custodyId
        || !retained.closedNativeCustodies[previous]) return null
    if (execution.role === 'role1' && (member.closed || child.internalHelperClosed || child.lifecycle === 'retired'
        || retained.closedNativeCustodies[member.custodyId])
        && !sameUnload(unloaded(execution.executionId, parent, member, retained), member, child)) return null
    return child
  }
  const interrupted: InterruptedHelper[] = []
  for (const turn of parked.turns) {
    const via = turn.via
    if (via && (execution.role !== 'role1' || !recovered(via.threadId, via.custodyId, root))) continue
    const child = recovered(turn.threadId, turn.custodyId, via?.threadId ?? root)
    if (!child || child.activeTurnId !== null || child.latestTurn?.id !== turn.turnId || child.latestTurn.status !== 'interrupted') continue
    interrupted.push({ thread_id: turn.threadId, turn_id: turn.turnId,
      ...(via ? { parent_thread_id: via.threadId } : {}),
      ...(child.internalHelperAgentPath ? { agent_path: child.internalHelperAgentPath } : {}) })
  }
  return interrupted
}

export function helperRecoveryText(parentThreadId: string, turns: InterruptedHelper[], role?: ParticipantExecutionRecord['role']): string {
  return helperRecoveryTexts(parentThreadId, turns, role)[0]
}

/** The first text is the only one for a new notice. The rest reproduce exact
 * past preparations for this same family cut, until those deliveries settle.
 * A pre-grandchild notice can only describe a direct-only cut. */
export function helperRecoveryTexts(parentThreadId: string, turns: InterruptedHelper[],
  role?: ParticipantExecutionRecord['role']): [current: string, ...prepared: string[]] {
  if (!turns.length) throw new Error('A helper recovery notice requires an interrupted turn')
  const nested = turns.some(turn => turn.parent_thread_id !== undefined)
  if (role !== 'role1' && nested) throw new Error('Only Role1 can recover private grandchildren')
  const evidence = [
    JSON.stringify({ parent_thread_id: parentThreadId, interrupted_helpers: turns }),
    'Check existing messages, captures and operation or calculation outcomes before repeating work. To find captured assignments and results, use rh_mission_research_read with the relevant thread_id as query. Read the matching capture and check its native_lineage.',
    JSON.stringify({ mode: 'retrieve', selection: { mode: 'search', query: turns[0]!.thread_id, kinds: ['capture'],
      purpose: 'Check the original helper task and any work it returned before deciding what remains.' } }),
  ].join('\n')
  const direct = () => [
    'Mission Host recovery. These direct helpers were working at the pause. The same turns were interrupted on restart. You decide what still needs attention. This notice launched no follow-up.',
    evidence,
    'These interrupted turns do not restart themselves. Waiting or reading their status will not continue them. For distinct unfinished work still worth pursuing in parallel, use followup_task with the original agent_path or thread_id and the remaining task. Preserve the depth-1 limit. Take over when appropriate. Leave finished, superseded or unnecessary work closed. This changes no assignment or permission.',
  ].join('\n')
  if (role !== 'role1') return [direct()]
  const strategic = (duty: string) => [
    'Mission Host recovery. These private strategic helpers were working at the pause. The same turns were interrupted on restart. A nested item identifies its immediate parent in parent_thread_id. The other items are direct helpers. This notice launched no follow-up.',
    evidence,
    'These interrupted turns do not restart themselves. Reconcile unfinished work with each original direct helper once, including any nested items under that helper. Use followup_task on an idle direct helper only if useful work remains. A message alone does not restart it. For depth 2 work, have the depth 1 parent check the original child and decide whether to continue it. '
      + duty + ' Leave finished, superseded or unnecessary work closed. This changes no assignment or permission.',
  ].join('\n')
  return [
    strategic('Preserve private strategic scope, attribution and mandatory holds. All continuing participants stay on active duty. Advance independent work when a particular step is blocked.'),
    strategic('Preserve private strategic scope, attribution, holds and wait decisions.'),
    ...(nested ? [] : [direct()]),
    strategic('Preserve private strategic scope, attribution, mandatory holds and justified researcher waits. Role1 and investigation executives stay on active duty. When one question is blocked, advance other work.'),
  ]
}
