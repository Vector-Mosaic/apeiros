import { performance } from 'node:perf_hooks'
import type { DynamicToolCall, GoalEpochOperationContext } from '../../../packages/codex-thread-core/dist/index.js'
import type { MissionExecutionObserver } from './execution-observer.js'

// One fixed-size accumulator per invocation. Host wall time and the Python
// process CPU/wall measurements have separate units, scopes and projections.
type ParticipantStage =
  | 'host_total' | 'preflight_validation' | 'request_custody' | 'writer_queue' | 'writer_admission'
  | 'bridge_call' | 'response_custody' | 'response_delivery' | 'research_read'
  | 'inspection' | 'inspection_authorize' | 'inspection_native' | 'inspection_observation' | 'inspection_content'
  | 'communication' | 'communication_queue' | 'communication_authorize' | 'communication_store'
  | 'communication_delivery' | 'delivery_resolve' | 'delivery_reconcile' | 'delivery_present' | 'delivery_prepare'
  | 'organization_change'
  | 'peer_snapshot' | 'peer_formal_metadata' | 'peer_scope_queue' | 'peer_begin' | 'peer_exchange' | 'peer_close'
  | 'peer_split_wait' | 'peer_session' | 'peer_prompt' | 'peer_persist' | 'peer_pause' | 'peer_session_close'

type StageTotals = { calls: number; failed_calls: number; wall_inclusive_seconds: number }

const actions = new Map<string, readonly string[]>([
  ['rh_mission', ['usage', 'orient', 'retrieve', 'record_context', 'interpret_material', 'record_candidate',
    'record_branch', 'synthesize', 'record_strategy', 'checkpoint']],
  ['rh_mission_research_read', ['usage', 'retrieve', 'discover', 'discover_batch']],
  ['rh_mission_organization', ['usage', 'read', 'list', 'original_operation', 'peer_discuss', 'commission_intermediate_review',
    'open_intermediate_admission_case', 'submit_intermediate_review',
    'establish_investigation', 'revise_investigation', 'assign_work', 'revise_assignment', 'set_work_state',
    'prepare_successor', 'transfer_responsibility', 'grant_maintenance', 'revoke_maintenance']],
  ['rh_mission_peer_discuss', ['usage', 'begin', 'exchange', 'close']],
  ['rh_mission_message', ['usage', 'send', 'read', 'list', 'attention_note', 'pack_files', 'unpack_files']],
  ['rh_mission_inspect', ['usage', 'organization', 'activity', 'snapshot', 'content', 'history', 'history_content']],
])

export function timedParticipantTool(tool: string): boolean { return actions.has(tool) }

/** Only a recognized selector is a diagnostic. Never copy free text or nested input. */
function knownAction(call: DynamicToolCall): string | undefined {
  if (!call.arguments || typeof call.arguments !== 'object' || Array.isArray(call.arguments)) return undefined
  const { operation, mode } = call.arguments as Record<string, unknown>
  if ((call.tool === 'rh_mission_organization' || call.tool === 'rh_mission_peer_discuss') && mode !== undefined) return undefined
  if (operation !== undefined && mode !== undefined && operation !== mode) return undefined
  const selected = operation ?? mode
  return typeof selected === 'string' && actions.get(call.tool)?.includes(selected) ? selected : undefined
}

export class ParticipantTimings {
  private readonly stages: Partial<Record<ParticipantStage, StageTotals>> = {}
  replayed = false

  constructor(private readonly now = () => performance.now()) {}

  private tick(): number {
    try { return this.now() } catch { return NaN }
  }

  /** Used across queue boundaries. A refused entry can finish without ever running. */
  start(stage: ParticipantStage): (failed?: boolean) => void {
    const start = this.tick()
    return (failed = false) => {
      const elapsed = (this.tick() - start) / 1000
      if (!Number.isFinite(elapsed) || elapsed < 0) return
      const totals = this.stages[stage] ??= { calls: 0, failed_calls: 0, wall_inclusive_seconds: 0 }
      totals.calls++
      if (failed) totals.failed_calls++
      totals.wall_inclusive_seconds += elapsed
    }
  }

  snapshot(): Partial<Record<ParticipantStage, StageTotals>> {
    return structuredClone(this.stages)
  }

  publish(observer: MissionExecutionObserver, executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): void {
    if (this.replayed) return
    try {
      observer.observe({
        phase: 'processed', kind: 'tool', source_method: 'rh_mission/participant_operation_timing',
        received_at: new Date().toISOString(), source_time: null, caused_by: null,
        identity: { root_thread_id: context.rootThreadId, thread_id: context.callerThreadId,
          parent_thread_id: context.parentThreadId, turn_id: context.turnId, item_id: null, operation_id: call.callId },
        summary: 'Participant Host numeric stage timings', details: { tool_name: call.tool },
        contents: [{ content_key: `${executionId}:${context.callerThreadId}:${call.callId}:participant-stage-timings`,
          field: 'result', text: JSON.stringify({ action: knownAction(call), host_stage_timings: this.stages }),
          update_mode: 'snapshot', complete: true }],
      }, executionId)
    } catch { /* A missing diagnostic cannot change the original tool reply. */ }
  }
}

/** Start work synchronously at its original admission point. Never re-run it on a timing failure. */
export function timeParticipantStage<T>(timings: ParticipantTimings | undefined, stage: ParticipantStage,
  action: () => Promise<T>): Promise<T> {
  if (!timings) return action()
  const finish = timings.start(stage)
  let pending: Promise<T>
  try { pending = action() } catch (error) { finish(true); throw error }
  return pending.then(result => { finish(); return result }, error => { finish(true); throw error })
}
