import { performance } from 'node:perf_hooks'
import type { DynamicToolCall, GoalEpochOperationContext } from '../../../packages/codex-thread-core/dist/index.js'
import type { MissionExecutionObserver } from './execution-observer.js'

type CalculationQueue = 'calculation_hold_queue' | 'calculation_publication_queue'
export interface WriterTimings {
  start(stage: 'writer_queue' | 'writer_admission'): (failed?: boolean) => void
}

// One fixed-size accumulator per invocation. Host wall time and the Python
// process CPU/wall measurements have separate units, scopes and projections.
type ParticipantStage =
  | 'host_total' | 'preflight_validation' | 'request_custody' | 'writer_queue' | 'writer_admission'
  | 'bridge_call' | 'pack_prepare' | 'pack_commit' | 'response_custody' | 'response_delivery' | 'research_read'
  | CalculationQueue | 'calculation' | 'calculation_hold' | 'calculation_launch_request'
  | 'calculation_support' | 'calculation_publication'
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
  ['rh_mission_research_read', ['usage', 'retrieve']],
  ['rh_mission_calculation', ['usage', 'launch', 'register', 'read', 'list', 'continuation', 'poll', 'write',
    'interrupt', 'terminate', 'readOperation', 'code_mode_list', 'code_mode_collect', 'code_mode_receipt',
    'delivery_prepare', 'delivery_read', 'delivery_advance', 'delivery_run']],
  ['rh_mission_organization', ['usage', 'read', 'list', 'original_operation', 'preview_opening', 'peer_discuss', 'commission_intermediate_review', 'commission_a1_review',
    'open_intermediate_admission_case', 'submit_intermediate_review',
    'establish_investigation', 'revise_investigation', 'assign_work', 'revise_assignment', 'set_work_state',
    'prepare_successor', 'transfer_responsibility', 'transfer_supervision', 'grant_maintenance', 'revoke_maintenance']],
  ['rh_mission_peer_discuss', ['usage', 'begin', 'exchange', 'close']],
  ['rh_mission_message', ['usage', 'send', 'read', 'list', 'attention_note', 'pack_files', 'unpack_files']],
  ['rh_mission_inspect', ['usage', 'organization', 'activity', 'snapshot', 'content', 'history', 'history_content']],
])

export function timedParticipantTool(tool: string): boolean { return actions.has(tool) }

// Project just the search selector and whether this is a logical continuation.
// Byte paging uses other tools. A batch is one invocation regardless of its contents.
function searchAction(selection: unknown, reader = false): string | undefined {
  if (!selection || typeof selection !== 'object' || Array.isArray(selection)) return undefined
  const { mode, cursor, operation, action } = selection as Record<string, unknown>
  if (operation !== undefined || action !== undefined) return undefined
  if (mode === 'discover_batch') return cursor === undefined ? 'discover_batch' : undefined
  if (mode !== 'discover' && mode !== 'search' && mode !== 'history_search'
      && !(reader && (mode === 'compare' || mode === 'contributions'))) return undefined
  if (cursor === undefined) return mode
  return typeof cursor === 'string' && cursor.length > 0 ? `${mode}_continuation` : undefined
}

/** Only a recognized selector is a diagnostic. Never copy free text or nested input. */
function knownAction(call: DynamicToolCall): string | undefined {
  if (!call.arguments || typeof call.arguments !== 'object' || Array.isArray(call.arguments)) return undefined
  const { operation, mode, action, input, selection } = call.arguments as Record<string, unknown>
  if (call.tool === 'rh_mission_research_read') {
    if (operation !== undefined || action !== undefined) return undefined
    if (mode === 'retrieve') return searchAction(selection, true) ?? 'retrieve'
    if (mode === 'discover' || mode === 'discover_batch') return searchAction(call.arguments)
  }
  if (call.tool === 'rh_mission') {
    if (mode !== undefined || action !== undefined) return undefined
    if (operation === 'retrieve') return searchAction(input) ?? 'retrieve'
  }
  if (call.tool === 'rh_mission_calculation') {
    return operation === undefined && mode === undefined && typeof action === 'string'
      && actions.get(call.tool)?.includes(action) ? action : undefined
  }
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

  /** Keep both the invocation total and the exact visit, including refused visits. */
  calculationWriter(queue: CalculationQueue): WriterTimings {
    return { start: stage => this.measure(stage, stage === 'writer_queue' ? queue : undefined) }
  }

  private record(stage: ParticipantStage, elapsed: number, failed: boolean): void {
    const totals = this.stages[stage] ??= { calls: 0, failed_calls: 0, wall_inclusive_seconds: 0 }
    totals.calls++
    if (failed) totals.failed_calls++
    totals.wall_inclusive_seconds += elapsed
  }

  start(stage: ParticipantStage): (failed?: boolean) => void { return this.measure(stage) }

  private measure(stage: ParticipantStage, queue?: CalculationQueue): (failed?: boolean) => void {
    const start = this.tick()
    return (failed = false) => {
      const elapsed = (this.tick() - start) / 1000
      if (!Number.isFinite(elapsed) || elapsed < 0) return
      this.record(stage, elapsed, failed)
      if (queue) this.record(queue, elapsed, failed)
    }
  }

  snapshot(): Partial<Record<ParticipantStage, StageTotals>> {
    return structuredClone(this.stages)
  }

  publish(observer: MissionExecutionObserver, executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): void {
    if (!this.replayed) this.publishTiming(observer, executionId, context, call.callId, call.tool, call)
  }

  /** Native custody has an observation ID and no tool selector or turn on the Core timing row. */
  publishMaterial(observer: MissionExecutionObserver, executionId: string, context: GoalEpochOperationContext,
    observationId: string): void {
    this.publishTiming(observer, executionId, context, observationId, 'rh_native_material_capture')
  }

  private publishTiming(observer: MissionExecutionObserver, executionId: string, context: GoalEpochOperationContext,
    id: string, tool: string, call?: DynamicToolCall): void {
    try {
      observer.observe({
        phase: 'processed', kind: 'tool', source_method: 'rh_mission/participant_operation_timing',
        received_at: new Date().toISOString(), source_time: null, caused_by: null,
        identity: { root_thread_id: context.rootThreadId, thread_id: context.callerThreadId,
          parent_thread_id: context.parentThreadId, turn_id: context.turnId, item_id: null, operation_id: id },
        summary: 'Participant Host numeric stage timings', details: { tool_name: tool },
        contents: [{ content_key: `${executionId}:${context.callerThreadId}:${id}:participant-stage-timings`,
          field: 'result', text: JSON.stringify({ action: call && knownAction(call), host_stage_timings: this.stages }),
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


// Observe independently of diagnostic publication. Only allowlisted action
// names and counts leave this window. Includes local errors and cached replies.
// A successful tool return does not establish a new commit or message receipt.
function operations(at: number) {
  return { at, calls: new Map<string, { ok: number; failed: number; max_ms: number }>(),
    searches: { pages: 0, present: 0, none: 0, unavailable: 0, deferred: 0, other: 0,
      multiple: 0, partial: 0, resumable: 0, fresh_search_required: 0, unavailable_methods: 0, deferred_methods: 0 } }
}
const record = (o: unknown): o is Record<string, unknown> => !!o && typeof o === 'object' && !Array.isArray(o)

export class ToolActivity {
  private readonly running = new Map<symbol, { action: string; start: number }>()
  private readonly frames: ReturnType<typeof operations>[] = []
  private readonly start: number
  private errors = 0
  constructor(private readonly time = () => performance.now()) { this.start = time() }

  private frame(now: number) {
    const at = Math.floor(now / 5000) * 5000
    while (this.frames.length && this.frames[0]!.at < at - 300000) this.frames.shift()
    let frame = this.frames.at(-1)
    if (!frame || frame.at !== at) {
      frame = operations(at)
      this.frames.push(frame)
    }
    return frame
  }

  begin(call: DynamicToolCall) {
    const action = call.tool + '.' + (knownAction(call) ?? 'other')
    const key = Symbol()
    const start = this.time()
    this.running.set(key, { action, start })
    return (success: boolean) => {
      if (!this.running.delete(key)) return
      const now = this.time()
      const m = this.frame(now).calls
      const row = m.get(action) ?? { ok: 0, failed: 0, max_ms: 0 }
      if (success) row.ok++
      else row.failed++
      row.max_ms = Math.max(row.max_ms, Math.round(now - start))
      m.set(action, row)
    }
  }

  discovery(output: unknown) {
    try {
      if (!record(output) || output.schema_version !== 'mathematical_research.participant_research_read_result.v1'
        || output.mode !== 'retrieve' || !record(output.result)) return
      const r = output.result
      const q = r.mode === 'compare' && record(r.coverage) ? r.coverage.discovery : r
      if (!record(q)) return
      const s = this.frame(this.time()).searches
      const collect = (p: unknown) => {
        if (!record(p) || p.mode !== 'discover') return
        s.pages++
        switch (p.state) {
          case 'present': case 'none': case 'unavailable': case 'deferred': s[p.state]++; break
          default: s.other++
        }
        const c = p.coverage
        if (!record(c)) return
        if (record(c.resume)) s.resumable++
        if (Array.isArray(c.fresh_search_required) && c.fresh_search_required.length) s.fresh_search_required++
        if (p.state === 'present' && c.all_responded === false) s.partial++
        if (!Array.isArray(c.collections)) return
        if (c.collections.length > 1) s.multiple++
        for (const group of c.collections) {
          if (!record(group)) continue
          for (const item of [group,group.other_method]) if (record(item)) {
            if (item.state === 'deferred') s.deferred_methods++
            if (item.state === 'unavailable') s.unavailable_methods++
          }
        }
      }
      if (q.mode === 'discover_batch' && Array.isArray(q.items)) {
        for (const item of q.items) if (record(item)) collect(item.result)
      } else collect(q)
    } catch { this.errors++ }
  }

  read(now = this.time()) {
    this.frame(now)
    const s = operations(now).searches
    const m = new Map<string, { ok: number; failed: number; max_ms: number; active: number; oldest_ms: number }>()
    const find = (action: string) => {
      let row = m.get(action)
      if (!row) { row = { ok: 0, failed: 0, max_ms: 0, active: 0, oldest_ms: 0 }; m.set(action, row) }
      return row
    }
    for (const f of this.frames) {
      for (const k of Object.keys(s) as Array<keyof typeof s>) s[k] += f.searches[k]
      for (const [action, row] of f.calls) {
        const out = find(action)
        out.ok += row.ok
        out.failed += row.failed
        out.max_ms = Math.max(row.max_ms, out.max_ms)
      }
    }
    for (const { action, start } of this.running.values()) {
      const out = find(action)
      out.active++
      out.oldest_ms = Math.max(out.oldest_ms, Math.round(now - start))
    }
    return { window_ms: Math.round(now - Math.max(this.start, Math.floor(now / 5000) * 5000 - 300000)),
      discovery: s, tool_returns: Object.fromEntries(m), projection_errors_total: this.errors }
  }
}
