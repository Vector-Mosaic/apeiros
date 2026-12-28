import { createHash } from 'node:crypto'
import type { ManagedParticipantRequest, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantExecutionRecord, ParticipantRole } from './participant-state.js'
import { continuationPrompt, responsibilityGoal, type ContinuingRole } from './participant-continuation-guidance.js'

export type ContinuationBinding = NonNullable<ManagedParticipantRequest['continuation']>
export type TurnEvent = Parameters<typeof continuationPrompt>[1]
type TurnDecision = { action: 'finish' | 'wait'; turnId: string; scope: string; operationId: string; authoredReason?: string }
export type TurnSubmission = {
  deliveryId: string
  predecessor: string | null
  custodyId: string
  event: TurnEvent
  scope: string
  text: string
}
type ProviderDelay = {
  turnId: string
  custodyId: string
  kind: 'gateway' | 'overload' | 'rateLimited'
  httpStatus: 502 | 503 | 504 | 429 | null
  observedAt: number
  adviceMs: number | null
  retryAt: number
  delayMs: number
}
export type TurnProgress = {
  state: 'starting' | 'active' | 'waiting' | 'cooldown' | 'uncertain' | 'blocked' | 'completed' | 'draining'
  decision?: TurnDecision
  /** Save before admission. Native history retains all settled turns. */
  pending?: TurnSubmission
  last?: Omit<TurnSubmission, 'text'> & { turnId: string }
  delay?: ProviderDelay
  revisionPending?: true
  authorizedResume?: string
  reason?: string
}

export function continuingRole(role?: string): role is ContinuingRole {
  return role === 'role1' || role === 'executive' || role === 'researcher'
}
type Binding = Pick<ParticipantExecutionRecord, 'role' | 'request' | 'continuation'>
export function continuesResearch<T extends Binding>(e: T): e is T & { role: ContinuingRole; continuation: ContinuationBinding } {
  return continuingRole(e.role) && e.continuation?.owner === 'apeiros' && (e.continuation.retainedGoal === true
    ? e.request.mode === 'goal' && e.request.continuation === undefined
    : e.continuation.retainedGoal === undefined && e.request.mode === 'turn'
      && e.request.continuation?.owner === 'apeiros' && e.request.continuation.retainedGoal === undefined)
}

/** On a retained thread the old objective only identifies the parked Goal. */
export function continuationRequest(request: ManagedParticipantRequest, role: ParticipantRole,
  retainedGoal = false): ManagedParticipantRequest {
  if (!continuingRole(role)) return request
  if (request.mode !== (retainedGoal ? 'goal' : 'turn') || request.continuation !== undefined || typeof retainedGoal !== 'boolean') {
    throw new Error('Invalid input to the Apeiros research turn builder')
  }
  return {
    ...request, mode: 'turn',
    continuation: { owner: 'apeiros', ...(retainedGoal ? { retainedGoal: true } : {}) },
    objective: retainedGoal ? request.objective : responsibilityGoal(role),
    initialInput: { deliveryId: 'initial-' + request.executionId, text: continuationPrompt(role, retainedGoal ? 'transition' : 'opening') },
  }
}

export function turnScope(assignment: string): string {
  return createHash('sha256').update(assignment).digest('hex')
}
export function turnSubmission(e: Binding & Pick<ParticipantExecutionRecord, 'executionId' | 'nativeThreadId' | 'nativeCustodyId'>,
  predecessor: string | null, event: TurnEvent, scope: string): TurnSubmission {
  if (!continuesResearch(e) || !e.nativeThreadId || !e.nativeCustodyId) throw new Error('Missing continuing thread identity')
  // A restart or changed wording cannot create a second ID for the same edge.
  const deliveryId = 'apeiros-' + turnScope(JSON.stringify([e.executionId, e.nativeThreadId, predecessor]))
  return { deliveryId, predecessor, custodyId: e.nativeCustodyId, event, scope, text: continuationPrompt(e.role, event) }
}

/** Keep the operator and stopped-state comparisons on one projection.
 * The pending instruction and worker's explanation belong to their owner. */
export function operationalProgress(p: TurnProgress | undefined) {
  if (!p) return undefined
  const { pending, decision, ...progress } = p
  const { text: _text, ...delivery } = pending ?? {} as TurnSubmission
  const { authoredReason: _reason, ...choice } = decision ?? {} as TurnDecision
  return { ...progress, ...(pending ? { pending: delivery } : {}), ...(decision ? { decision: choice } : {}) }
}

export function researchControlGuide(_role: ContinuingRole) {
  return {
    operation: 'continuation',
    input: { action: ['status', 'continue', 'wait'],
      reason: 'Supply a concise reason for wait only. After it takes effect, authorized organization inspectors can read it.' },
    effect: 'Ordinary replies continue automatically. Wait yields until input or a new direction. Only the responsible executive can end a researcher assignment. Continue clears this turn’s choice. These controls send no message and change no assignment, evidence, hold or scientific standing.',
  }
}
export function controlAction(_role: ContinuingRole, input: Record<string, unknown>): 'status' | 'continue' | 'wait' | null {
  const { action, reason } = input
  if ((action === 'status' || action === 'continue') && Object.keys(input).length === 1) return action
  if (action === 'wait' && Object.keys(input).length === 2
      && typeof reason === 'string' && reason.trim() && reason.length <= 2000) return action
  return null
}

// Only the readback of a settled historical receipt accepts the retired action.
export function matchesRecordedChoice(role: ContinuingRole, input: Record<string, unknown>, expected: TurnDecision['action']): boolean {
  if (expected === 'wait') return controlAction(role, input) === 'wait'
  return role === 'researcher' && input.action === 'finish' && controlAction(role, { ...input, action: 'wait' }) === 'wait'
}

export function continuedTurnTerminal(e: ParticipantExecutionRecord,
  actual: { mode: unknown; latestTurn?: { status?: unknown; id?: unknown } | null }): boolean {
  return e.phase === 'completed' && boundHistoricalFinish(e, actual)
}

/** Shutdown can relabel the execution as suspending. Stopped recovery checks
 * the original phase and custody separately. Never infer a finish from a
 * request that was still in flight at the cut. */
export function boundHistoricalFinish(e: ParticipantExecutionRecord,
  actual: { mode: unknown; latestTurn?: { status?: unknown; id?: unknown } | null }): boolean {
  const p = e.turnProgress
  return p?.state === 'completed'
    && continuesResearch(e) && e.role === 'researcher' && actual.mode === 'turn'
    && !p?.pending && !p?.revisionPending && p?.decision?.action === 'finish'
    && actual.latestTurn?.status === 'completed' && actual.latestTurn.id === p.decision.turnId
}

/** Keep provider advice across repeated observations and service closure. */
export function samplingDelay(e: ParticipantExecutionRecord, actual: ManagedParticipantState, now: number): ProviderDelay | undefined {
  const previous = e.turnProgress?.delay
  const turn = actual.latestTurn
  const proof = actual.control?.samplingFailure
  if (!continuesResearch(e) || !turn || turn.status !== 'failed' || turn.quotaFailure || turn.incompleteOutputFailure
      || !e.nativeCustodyId || actual.control?.custodyId !== e.nativeCustodyId
      || actual.control?.executionId !== e.executionId || actual.freshness !== 'fresh' || actual.mode !== 'turn'
      || actual.executionId !== e.executionId || actual.threadId !== e.nativeThreadId || actual.activeTurnId) return
  if (previous?.turnId === turn.id) {
    if (!validAdvice(previous)) return
    if (previous.custodyId === e.nativeCustodyId) {
      return proof?.turnId === turn.id && proof.kind === previous.kind && proof.httpStatus === previous.httpStatus ? previous : undefined
    }
    const before = e.closedNativeCustodies[previous.custodyId]
    if (!proof && before?.nativeThreadId === e.nativeThreadId && before.executionId === e.executionId && !before.lostSession
        && before.custodyId === previous.custodyId && Number.isSafeInteger(before.finalCommandSequence)
        && before.finalCommandSequence !== null && before.finalCommandSequence >= 0) return previous
    return
  }
  if (!proof || proof.turnId !== turn.id || (proof.retryAfterMs !== null
      && (!Number.isSafeInteger(proof.retryAfterMs) || proof.retryAfterMs < 0 || !Number.isSafeInteger(now + proof.retryAfterMs)))) return
  const delayMs = previous && e.turnProgress?.last?.turnId === turn.id
    && e.turnProgress.last.predecessor === previous.turnId ? Math.min(900_000, previous.delayMs * 2) : 60_000
  const result = { turnId: turn.id, custodyId: e.nativeCustodyId, kind: proof.kind, httpStatus: proof.httpStatus, observedAt: now,
    adviceMs: proof.retryAfterMs, retryAt: now + Math.max(delayMs, proof.retryAfterMs ?? 0), delayMs }
  return validAdvice(result) ? result : undefined
}

function validAdvice(d: ProviderDelay): boolean {
  return Number.isSafeInteger(d.observedAt) && d.observedAt > 0 && Number.isSafeInteger(d.retryAt)
    && [60_000, 120_000, 240_000, 480_000, 900_000].includes(d.delayMs)
    && (d.adviceMs === null ? d.kind === 'gateway' : Number.isSafeInteger(d.adviceMs) && d.adviceMs >= 0)
    && d.retryAt === d.observedAt + Math.max(d.delayMs, d.adviceMs ?? 0)
    && (d.kind === 'gateway' ? [502, 503, 504].includes(d.httpStatus ?? 0)
      : d.kind === 'rateLimited' ? d.httpStatus === 429 : d.kind === 'overload' && d.httpStatus === null)
}

/** Validate the small mutable part with its original immutable dispatch. */
export function validateContinuation(e: ParticipantExecutionRecord, previous?: ParticipantExecutionRecord): void {
  if (e.continuation === undefined && e.turnProgress === undefined && e.request.continuation === undefined
      && previous?.continuation === undefined) return
  const p = e.turnProgress
  const id = (x: string) => typeof x === 'string' && x.trim().length > 0
  const scope = (x: string) => typeof x === 'string' && /^[a-f0-9]{64}$/.test(x)
  if (!continuesResearch(e) || !p || (previous?.continuation && previous.continuation.retainedGoal !== e.continuation.retainedGoal)
      || (p.authorizedResume !== undefined && !id(p.authorizedResume))
      || !['starting','active','waiting','cooldown','uncertain','blocked','completed','draining'].includes(p.state)
      || (p.revisionPending !== undefined && p.revisionPending !== true)) throw new Error('Invalid Apeiros continuation binding')
  const d = p.decision
  if ((d !== undefined && (!d || !id(d.turnId) || !scope(d.scope) || !id(d.operationId)
        || (d.authoredReason !== undefined && (typeof d.authoredReason !== 'string' || !d.authoredReason.trim() || d.authoredReason.length > 2000))
        || (d.action !== 'wait' && (e.role !== 'researcher' || d.action !== 'finish'))))
      || (p.state === 'completed' && d?.action !== 'finish') || (p.state === 'waiting' && d?.action !== 'wait')
      || (p.state === 'cooldown' && !p.delay)
      || (p.delay !== undefined && (!p.delay || !id(p.delay.turnId) || !id(p.delay.custodyId) || !validAdvice(p.delay)))) {
    throw new Error('Invalid Apeiros continuation decision or delay')
  }
  for (const edge of [p.pending, p.last]) {
    if (edge === undefined) continue
    if (!edge || !id(edge.custodyId) || !scope(edge.scope) || (edge.predecessor !== null && !id(edge.predecessor))
        || !['opening','next','interrupted','quota','incomplete','retry','transition','revision'].includes(edge.event)
        || edge.deliveryId !== turnSubmission(e, edge.predecessor, edge.event, edge.scope).deliveryId
        || (edge.custodyId !== e.nativeCustodyId && !Object.hasOwn(e.closedNativeCustodies, edge.custodyId))) {
      throw new Error('Invalid Apeiros continuation edge')
    }
  }
  if ((p.last && (!id(p.last.turnId) || p.last.turnId === p.last.predecessor))
      || (p.pending && (!id(p.pending.text) || p.pending.deliveryId === p.last?.deliveryId))) {
    throw new Error('Invalid Apeiros continuation receipt')
  }
}
