import { createHash } from 'node:crypto'
import type { ManagedParticipantRequest, ManagedParticipantState } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantExecutionRecord, ParticipantRole } from './participant-state.js'
import { continuationPrompt, responsibilityGoal, type ContinuingRole } from './participant-continuation-guidance.js'

export type ContinuationBinding = NonNullable<ManagedParticipantRequest['continuation']>
export type TurnEvent = Parameters<typeof continuationPrompt>[1]
/** Read-only evidence from earlier releases. No live control creates a choice. */
export type TurnDecision = {
  action: 'finish' | 'wait'
  turnId: string
  scope: string
  operationId: string
  authoredReason?: string
  requestedAt?: string
}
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
  const { authoredReason: _reason, requestedAt: _at, ...choice } = decision ?? {} as TurnDecision
  return { ...progress, ...(pending ? { pending: delivery } : {}), ...(decision ? { decision: choice } : {}) }
}

export function researchControlGuide(role: ContinuingRole) {
  return {
    operation: 'continuation',
    input: { action: ['status', 'continue'] },
    effect: (role === 'researcher'
      ? 'If one approach is blocked, pursue other useful mathematics. Only Role1 can end your service or replace you. '
      : 'Leadership stays on duty. ')
      + 'Ordinary replies continue automatically. Status reads the current state. Continue acknowledges the default and starts no new turn. Neither action accepts a reason, sends a message, suspends work or changes an assignment, hold or scientific standing.',
  }
}
export function controlAction(_role: ContinuingRole, input: Record<string, unknown>): 'status' | 'continue' | null {
  if (!Object.hasOwn(input, 'action')) return null
  const { action } = input
  if ((action === 'status' || action === 'continue') && Object.keys(input).length === 1) return action
  return null
}

// Authorship of a historical choice is distinct from permission to make it
// today. Preserve old waits and researcher finishes for inspection.
export function matchesRecordedChoice(role: ContinuingRole, input: Record<string, unknown>, expected: TurnDecision['action']): boolean {
  return (expected === 'wait' || (role === 'researcher' && expected === 'finish'))
    && Object.hasOwn(input, 'action') && input.action === expected
    && Object.hasOwn(input, 'reason') && Object.keys(input).length === 2
    && typeof input.reason === 'string' && input.reason.trim().length > 0 && input.reason.length <= 2000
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

export function validDecision(d: TurnDecision) {
  if (!d || typeof d !== 'object' || (d.action !== 'wait' && d.action !== 'finish')
      || typeof d.turnId !== 'string' || !d.turnId.trim() || typeof d.operationId !== 'string' || !d.operationId.trim()
      || typeof d.scope !== 'string' || !/^[a-f0-9]{64}$/.test(d.scope)
      || (d.authoredReason !== undefined && (typeof d.authoredReason !== 'string' || !d.authoredReason.trim() || d.authoredReason.length > 2000))
      || Object.keys(d).some(key => !['action','turnId','operationId','scope','authoredReason','requestedAt'].includes(key))) return false
  if (d.requestedAt === undefined) return true
  const at = d.requestedAt
  return typeof at === 'string' && Number.isFinite(Date.parse(at)) && new Date(at).toISOString() === at
}

/** Validate the small mutable part with its original immutable dispatch. */
export function validateContinuation(e: ParticipantExecutionRecord, previous?: ParticipantExecutionRecord): void {
  if (e.continuation === undefined && e.turnProgress === undefined && e.request.continuation === undefined
      && previous?.continuation === undefined && e.pendingHandbacks === undefined && e.reportedHandback === undefined) return
  const p = e.turnProgress
  const id = (x: string) => typeof x === 'string' && x.trim().length > 0
  const scope = (x: string) => typeof x === 'string' && /^[a-f0-9]{64}$/.test(x)
  if (!continuesResearch(e) || !p || (previous?.continuation && previous.continuation.retainedGoal !== e.continuation.retainedGoal)
      || (p.authorizedResume !== undefined && !id(p.authorizedResume))
      || !['starting','active','waiting','cooldown','uncertain','blocked','completed','draining'].includes(p.state)
      || (p.revisionPending !== undefined && p.revisionPending !== true)) throw new Error('Invalid Apeiros continuation binding')
  const d = p.decision
  // Previous releases let participants end or suspend their own work. Preserve
  // original evidence while forbidding new choices and settlement after upgrade.
  if (previous && d !== undefined) {
    const prior = previous.turnProgress?.decision
    if (!d || !prior || prior.action !== d.action || previous.role !== e.role || prior.operationId !== d.operationId
        || prior.turnId !== d.turnId || prior.scope !== d.scope || prior.authoredReason !== d.authoredReason || prior.requestedAt !== d.requestedAt
        || ((p.state === 'waiting' || p.state === 'completed') && previous.turnProgress?.state !== p.state)) {
      throw new Error('Apeiros cannot create or settle a voluntary turn decision')
    }
  }
  if ((d !== undefined && (!validDecision(d) || (d.action === 'finish' && e.role !== 'researcher')))
      || (p.state === 'completed' && d?.action !== 'finish') || (p.state === 'waiting' && d?.action !== 'wait')
      || (p.state === 'cooldown' && !p.delay)
      || (p.delay !== undefined && (!p.delay || !id(p.delay.turnId) || !id(p.delay.custodyId) || !validAdvice(p.delay)))) {
    throw new Error('Invalid Apeiros continuation decision or delay')
  }
  if (e.reportedHandback !== undefined && (e.role !== 'researcher' || d?.action !== 'wait' || d.operationId !== e.reportedHandback)) {
    throw new Error('Invalid researcher handback receipt')
  }
  if (e.pendingHandbacks !== undefined) {
    if (e.role !== 'researcher' || !Array.isArray(e.pendingHandbacks) || !e.pendingHandbacks.length) {
      throw new Error('Invalid researcher handback inventory')
    }
    const seen = new Set<string>()
    for (const original of e.pendingHandbacks) {
      if (!validDecision(original) || original.action !== 'wait' || original.operationId === e.reportedHandback
          || seen.has(original.operationId)
          || (d && original.operationId === d.operationId && (original.turnId !== d.turnId || original.scope !== d.scope
            || original.action !== d.action || original.authoredReason !== d.authoredReason || original.requestedAt !== d.requestedAt))) {
        throw new Error('Invalid researcher handback original')
      }
      seen.add(original.operationId)
    }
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
