import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { continuesResearch, boundHistoricalFinish, operationalProgress } from './participant-continuation.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

/** A retained dispatch is immutable. Its original mode can be Goal even
 * though the continuing Session has no active native scheduler. A missing
 * or inconsistent marker must never admit an old Goal as an ordinary turn. */
export function hasContinuation(e: ParticipantExecutionRecord): boolean {
  return e.continuation !== undefined || e.request.continuation !== undefined
}

/** Compare every public field, including the exact turn and decision binding. */
export function sameContinuation(e: ParticipantExecutionRecord, row: JsonObject): boolean {
  return same(row.continuation, e.continuation) && same(row.turnProgress, operationalProgress(e.turnProgress))
}

export function stoppedModeMatches(e: ParticipantExecutionRecord, native: JsonObject,
  legacyGoals: readonly string[]): boolean {
  if (hasContinuation(e)) {
    return continuesResearch(e) && native.mode === 'turn'
      && (e.continuation?.retainedGoal
        ? native.goalStatus === 'paused' || native.goalStatus === 'usageLimited'
        : native.goalStatus === null)
  }
  return native.mode === e.request.mode && (native.mode === 'turn' ? native.goalStatus === null
    : native.mode === 'goal' && typeof native.goalStatus === 'string' && legacyGoals.includes(native.goalStatus))
}

/** A completed model turn alone is not a completed continuing assignment.
 * Bind the original Host's explicit finish to the same drained native turn. */
export function finishedResearchTurn(e: ParticipantExecutionRecord, native: JsonObject, row?: JsonObject): boolean {
  const progress = e.turnProgress
  const turn = native.latestTurn as JsonObject | null | undefined
  return stoppedModeMatches(e, native, []) && progress?.state === 'completed'
    && native.activeTurnId === null && typeof turn?.id === 'string' && turn.id.length > 0
    && boundHistoricalFinish(e, { mode: native.mode, latestTurn: turn })
    && (!row || sameContinuation(e, row))
}
