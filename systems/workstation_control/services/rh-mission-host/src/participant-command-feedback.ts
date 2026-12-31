import type { ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { CalculationTarget } from './participant-calculations.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

/** Only the live process census supplies positive evidence. The ordinary commands
 * inventory can include an old item whose process the Session no longer finds. */
export interface CommandObservation {
  assignmentId: string
  rootThreadId: string
  rootCustodyId: string
  custodyId: string
  command: CalculationTarget
}

function live(member: ManagedParticipantState, executionId: string, custodyId: string): boolean {
  return member.executionId === executionId && member.freshness === 'fresh' && member.lifecycle === 'active'
    && !member.internalHelperClosed && !member.uncertainInputs.length && !member.readErrors.length
    && member.control?.executionId === executionId && member.control.custodyId === custodyId
    && !member.control.held && !member.control.unsupportedReason
    && (member.commandCoverage === 'connection_lifetime' || member.commandCoverage === 'closed_custody')
}

/** An organic child can issue only shell work, including on a reopened
 * thread. Its previous Session must be closed before binding a new one.
 * The Host still reconciles exact live membership before any presentation. */
function helperMayBind(e: ParticipantExecutionRecord, thread: string, parent: string, custody: string): boolean {
  const prior = e.nativeHelpers?.[thread]
  return !prior || (prior.nativeThreadId === thread && prior.parentThreadId === parent
    && !prior.closedNativeCustodies[custody]
    && (prior.nativeCustodyId === custody || !!prior.closedNativeCustodies[prior.nativeCustodyId]))
}

function* running(e: ParticipantExecutionRecord, state: ManagedParticipantState): Generator<CommandObservation> {
  const { assignmentId, nativeThreadId: rootThreadId, nativeCustodyId: rootCustodyId, executionId, participantId } = e
  if (e.role !== 'researcher' || !assignmentId || !rootThreadId || !rootCustodyId || e.closedNativeCustodies[rootCustodyId]
      || state.threadId !== rootThreadId || state.internalHelperParentThreadId || !live(state, executionId, rootCustodyId)) return
  for (const member of [state, ...(state.internalHelpers ?? [])]) {
    if (!member.observedRunningCommands?.length) continue
    const nativeThreadId = member.threadId
    const custodyId = member.control?.custodyId
    if (!custodyId) continue
    if (member !== state) {
      if (!helperMayBind(e, nativeThreadId, rootThreadId, custodyId)
          || nativeThreadId === rootThreadId || member.internalHelperParentThreadId !== rootThreadId || !live(member, executionId, custodyId)
          || state.control?.helpersCoverage !== 'current_family_incarnation' || !state.control.helperMembers?.some(h =>
            !h.closed && h.threadId === nativeThreadId && h.custodyId === custodyId && h.parentThreadId === rootThreadId)) continue
    }
    for (const command of member.observedRunningCommands) {
      const { itemId, processId, turnId } = command
      if (!processId || !turnId || !itemId || command.status !== 'inProgress' || command.exitCode !== null
          || command.descendantStatus !== 'unestablished') continue
      yield { assignmentId, rootThreadId, rootCustodyId, custodyId,
        command: { participantId, executionId, nativeThreadId, turnId, itemId, processId } }
    }
  }
}

type Watch = {
  observation: CommandObservation
  firstObserved: number
  nextCheck: number
  /** A missing observation keeps only timing. It invalidates in-flight delivery. */
  turnId: string | null
}

const observationInterval = 10 * 60_000

/** A missing command or failed family read cannot supply evidence of either
 * activity or completion. Keep a prior sighting for this exact command only.
 * Retire the timer on an actual terminal read, change of holder or new Session. */
function retainClock(e: ParticipantExecutionRecord, state: ManagedParticipantState, o: CommandObservation): boolean {
  const { nativeThreadId: thread, itemId, processId, turnId, participantId } = o.command
  if (e.role !== 'researcher' || e.assignmentId !== o.assignmentId || e.participantId !== participantId
      || e.nativeThreadId !== o.rootThreadId || e.nativeCustodyId !== o.rootCustodyId || e.closedNativeCustodies[o.rootCustodyId]
      || state.threadId !== o.rootThreadId || state.executionId !== e.executionId || state.lifecycle === 'retired'
      || (state.control && state.control.custodyId !== o.rootCustodyId)) return false
  let member: ManagedParticipantState | undefined = state
  if (thread !== o.rootThreadId) {
    if (!helperMayBind(e, thread, o.rootThreadId, o.custodyId)) return false
    if (state.freshness === 'fresh' && state.control?.helpersCoverage === 'current_family_incarnation'
        && !state.control.helperMembers?.some(h => !h.closed && h.threadId === thread
          && h.parentThreadId === o.rootThreadId && h.custodyId === o.custodyId)) return false
    member = state.internalHelpers?.find(m => m.threadId === thread)
    if (!member) return state.freshness !== 'fresh'
  }
  if (member.internalHelperClosed || member.lifecycle === 'retired'
      || (member.control && member.control.custodyId !== o.custodyId)) return false
  const command = member.commands.find(c => c.itemId === itemId)
  return command ? command.processId === processId && command.turnId === turnId
      && command.status === 'inProgress' && command.exitCode === null && command.descendantStatus === 'unestablished'
    : member.freshness !== 'fresh' || member.commandCoverage === 'recovered_partial'
}

/** Monotonic lower bound, local to this Host. No clock task, shell parsing,
 * process controls or new native reads on the normal command path. */
export class CommandFeedback {
  private readonly families = new Map<string, Map<string, Watch>>()

  forget(executionId: string): void { this.families.delete(executionId) }

  observe(e: ParticipantExecutionRecord, state: ManagedParticipantState, now = performance.now()): Watch[] {
    const previous = this.families.get(e.executionId)
    const due: Watch[] = []
    if (!previous && !state.observedRunningCommands?.length && !state.internalHelpers?.some(m => m.observedRunningCommands?.length)) return due
    let seen: Map<string, Watch> | undefined
    const turnId = state.activeTurnId && state.activeTurnId === state.latestTurn?.id && state.latestTurn.status === 'inProgress'
      ? state.activeTurnId : null
    for (const observation of running(e, state)) {
      const key = JSON.stringify(observation)
      const prior = previous?.get(key)
      const watch = prior ? (prior.turnId === turnId ? prior : { ...prior, turnId })
        : { observation, firstObserved: now, nextCheck: now + observationInterval, turnId }
      seen ??= new Map()
      seen.set(key, watch)
      if (turnId && watch.nextCheck <= now) due.push(watch)
    }
    if (previous) for (const [key, prior] of previous) {
      if (seen?.has(key) || !retainClock(e, state, prior.observation)) continue
      seen ??= new Map()
      seen.set(key, prior.turnId === null ? prior : { ...prior, turnId: null })
    }
    if (seen) this.families.set(e.executionId, seen)
    else if (previous) this.forget(e.executionId)
    return due
  }

  current(watch: Watch): boolean {
    const { observation } = watch
    return watch.turnId !== null && this.families.get(observation.command.executionId)?.get(JSON.stringify(observation)) === watch
  }

  /** This is the cold path. A registration check can take time. Require another
   * live observation afterwards and never reuse a stale opportunity as mail. */
  async check(watch: Watch, current: () => boolean, ordinary: () => Promise<boolean | null>,
    reread: () => Promise<{ execution: ParticipantExecutionRecord; state: ManagedParticipantState } | null>,
    send: (turnId: string, stillCurrent: () => boolean, observedMs: number) => Promise<boolean>, now = performance.now()): Promise<void> {
    const stillCurrent = () => this.current(watch) && current()
    if (!stillCurrent() || watch.nextCheck > now) return
    watch.nextCheck = now + 60_000
    const unregistered = await ordinary()
    if (unregistered === false) watch.nextCheck = Infinity
    if (!unregistered || !stillCurrent()) return
    const fresh = await reread()
    if (!fresh || !stillCurrent()) return
    const { state, execution } = fresh
    if (!state.activeTurnId || state.activeTurnId !== watch.turnId || state.latestTurn?.id !== state.activeTurnId
        || state.latestTurn.status !== 'inProgress') return
    const { command, rootThreadId } = watch.observation
    const member = command.nativeThreadId === rootThreadId ? execution : execution.nativeHelpers?.[command.nativeThreadId]
    if (!member || Object.values(member.closedNativeCustodies).some(c => c.commands.some(row => row.itemId === command.itemId))) return
    const key = JSON.stringify(watch.observation)
    for (const row of running(execution, state)) {
      if (JSON.stringify(row) !== key) continue
      if (await send(state.activeTurnId, stillCurrent, Math.floor(now - watch.firstObserved))) watch.nextCheck = Infinity
      return
    }
  }
}
