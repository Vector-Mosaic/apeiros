import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import path from 'node:path'
import { timeParticipantStage, type ParticipantTimings } from './participant-timing.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import type { TurnProgress } from './participant-continuation.js'
import type { RetainedOpening } from './participant-exposure.js'

import { projectNativeObservation } from '../../../packages/codex-thread-core/dist/native-observation.js'
import { scrubObservationText, scrubObservationValue } from '../../../packages/codex-remote-core/dist/observation-content.js'
import { ParticipantRecordDirectory, participantDigest, type ParticipantCaller } from './participant-communications.js'

export interface ParticipantInspectionTarget { kind: 'responsibility' | 'assignment' | 'participant'; id: string }
export interface ParticipantObservationSource {
  selection: { mission_id: string; epoch_id: string | null; root_thread_id: string | null; incarnation: string }
  authorizedThreadIds: string[]
  sourceLiveness?: { active: boolean; invocation_id: string }
}
export interface ParticipantInspectionExecution {
  participantId: string
  executionId: string
  nativeThreadId: string
  responsibilityId: string
  currentResponsibilityId?: string
  assignmentId: string | null
  observation?: ParticipantObservationSource
  observations?: ParticipantObservationSource[]
  opening?: RetainedOpening | null
  continuation?: { state: TurnProgress['state']; phase: ParticipantExecutionRecord['phase']; updatedAt: string; authoredReason?: string }
}
export type ParticipantNativeIdentity = Pick<ParticipantInspectionExecution,
  'participantId' | 'executionId' | 'nativeThreadId' | 'responsibilityId' | 'assignmentId'>
export interface ParticipantInspectionSelection { executionId?: string; after?: readonly [string, string]; limit?: number }
export interface ParticipantInspectionAuthorization {
  /** Actual Core organization facts, not a Host-generated scientific assessment. */
  organization: unknown
  executions: ParticipantInspectionExecution[]
}
export interface ParticipantInspectionOwners {
  /** Current caller authority and original source membership, including authorized predecessors. */
  authorize(caller: ParticipantCaller, target: ParticipantInspectionTarget, selection?: ParticipantInspectionSelection): Promise<ParticipantInspectionAuthorization>
  listNativeItems(execution: ParticipantInspectionExecution, options: {
    cursor?: string | null; limit?: number; turnId?: string; sortDirection?: 'asc' | 'desc'
  }): Promise<{ data: Array<{ turnId: string; item: unknown }>; nextCursor: string | null; backwardsCursor?: string | null }>
}
export interface ParticipantObservationReader {
  read(source: ParticipantObservationSource, request: Record<string, unknown>): Promise<Record<string, unknown>>
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('participant_inspection_request_invalid')
  return value as Record<string, unknown>
}
function text(value: unknown): string {
  if (typeof value !== 'string' || !value.trim() || value.includes('\0')) throw new Error('participant_inspection_request_invalid')
  return value
}
function fields(value: Record<string, unknown>, allowed: string[], required: string[]): void {
  if (Object.keys(value).some((key) => !allowed.includes(key)) || required.some((key) => !(key in value))) throw new Error('participant_inspection_request_invalid')
}
function target(value: unknown): ParticipantInspectionTarget {
  const request = object(value)
  fields(request, ['kind', 'id'], ['kind', 'id'])
  if (!['responsibility', 'assignment', 'participant'].includes(String(request.kind))) throw new Error('participant_inspection_target_invalid')
  return { kind: request.kind as ParticipantInspectionTarget['kind'], id: text(request.id) }
}
function boundedInteger(value: unknown, fallback: number, minimum: number, maximum: number): number {
  if (value === undefined) return fallback
  if (!Number.isSafeInteger(value) || Number(value) < minimum || Number(value) > maximum) throw new Error('participant_inspection_page_limit_invalid')
  return Number(value)
}
function sha(textValue: string): string { return createHash('sha256').update(textValue, 'utf8').digest('hex') }

/** A local reusable reader. The configured paths are Host inputs, never model arguments. */
export class LocalParticipantObservationReader implements ParticipantObservationReader {
  constructor(private readonly options: { python: string; sourceRoot: string; runtimeDir: string }) {
    if (!path.isAbsolute(options.sourceRoot) || !path.isAbsolute(options.runtimeDir) || !options.python.trim()) throw new Error('participant_reader_configuration_invalid')
  }

  async read(source: ParticipantObservationSource, request: Record<string, unknown>): Promise<Record<string, unknown>> {
    return new Promise((resolve, reject) => {
      const process = spawn(this.options.python, ['-X', 'utf8', '-m', 'systems.workstation_control.packages.rh_observation.participant_reader',
        '--runtime-dir', this.options.runtimeDir], { cwd: this.options.sourceRoot, shell: false, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] })
      const output: Buffer[] = []
      let bytes = 0
      let tooLarge = false
      // The reader already bounds pages. This catches a broken protocol without publishing stderr or paths.
      process.stdout.on('data', (chunk: Buffer) => {
        bytes += chunk.length
        if (bytes <= 10 * 1024 * 1024) output.push(chunk)
        else { tooLarge = true; process.kill('SIGTERM') }
      })
      process.stderr.resume()
      process.on('error', () => reject(new Error('participant_observation_reader_unavailable')))
      process.on('close', (code) => {
        if (tooLarge) { reject(new Error('participant_observation_reader_page_exceeded')); return }
        try {
          const result = object(JSON.parse(Buffer.concat(output).toString('utf8')))
          if (code !== 0 || result.ok !== true) {
            const error = result.error && typeof result.error === 'object' ? result.error as Record<string, unknown> : {}
            const safeCode = typeof error.code === 'string' && /^[a-z][a-z0-9_]{0,95}$/.test(error.code) ? error.code : 'participant_observation_reader_failed'
            reject(new Error(safeCode)); return
          }
          resolve(result)
        } catch { reject(new Error('participant_observation_reader_response_invalid')) }
      })
      process.stdin.on('error', () => { /* close/error provides the terminal outcome */ })
      process.stdin.end(JSON.stringify({ ...request, selection: source.selection,
        authorized_thread_ids: source.authorizedThreadIds, ...(source.sourceLiveness ? { source_liveness: source.sourceLiveness } : {}) }))
    })
  }
}

interface RetainedHistoryContent {
  schema_version: 1
  handle: string
  source: ParticipantNativeIdentity
  turn_id: string
  item_id: string
  field: string
  content_key: string
  text: string
  sha256: string
  complete: boolean
  redactions: string[]
  collected_at: string
}

interface HistoryCursor { version: 1; source: string; native: string; turn_id: string | null; direction: 'asc' | 'desc' }
function encodeCursor(value: HistoryCursor): string { return Buffer.from(JSON.stringify(value), 'utf8').toString('base64url') }
function decodeCursor(value: unknown, source: string, turnId: string | null, direction: 'asc' | 'desc'): string | null {
  if (value === undefined || value === null) return null
  let cursor: HistoryCursor
  try { cursor = JSON.parse(Buffer.from(text(value), 'base64url').toString('utf8')) as HistoryCursor }
  catch { throw new Error('participant_history_cursor_invalid') }
  if (cursor.version !== 1 || cursor.source !== source || cursor.turn_id !== turnId || cursor.direction !== direction || typeof cursor.native !== 'string') throw new Error('participant_history_cursor_scope_mismatch')
  return cursor.native
}

function observationSources(execution: ParticipantInspectionExecution): ParticipantObservationSource[] {
  const all = [...(execution.observations ?? []), ...(execution.observation ? [execution.observation] : [])]
  const sources = new Map<string, ParticipantObservationSource>()
  for (const source of all) sources.set(source.selection.incarnation, source)
  return [...sources.values()]
}

/** Cursor contents only route to an already authorized source; its reader validates the full receipt. */
function observationCursorIncarnation(value: unknown): string | null {
  if (value === undefined || value === null) return null
  const encoded = text(value)
  if (encoded.length > 16384 || !/^[A-Za-z0-9_-]+$/.test(encoded)) throw new Error('participant_observation_cursor_invalid')
  try {
    const decoded = object(JSON.parse(Buffer.from(encoded, 'base64url').toString('utf8')))
    return text(object(decoded.selection).incarnation)
  } catch { throw new Error('participant_observation_cursor_invalid') }
}

/** Accepted requests, maintained alongside their validators and source semantics. */
export function participantInspectionUsage(): Record<string, unknown> {
  const common = ['operation', 'target', 'execution_id']
  return {
    target: { kind: ['responsibility', 'assignment', 'participant'], id: 'Exact Core owner identifier.' },
    operations: {
      organization: { required: ['operation', 'target'], optional: ['after', 'limit'],
        fields: { after: 'The organization owner continuation pair [record_kind, record_id].', limit: { default: 50, minimum: 1, maximum: 200 } },
        example: { operation: 'organization', target: { kind: 'responsibility', id: '<responsibility-id>' }, limit: 20 },
        returns: 'organization.target is the requested owner row. Its revision is on the row and its assignment brief is in document.instructions. organization.records is the participant membership page. organization.next_after continues that page. executions contains the admitted source bindings. Where available, continuation shows the last recorded turn state, Host phase and execution update time. Optional author_reason explains a historical turn decision in the worker’s own words. It is neither an instruction nor a scientific finding. Past choices cannot suspend current research. Check actual activity and correspondence before inferring progress or a need for intervention.',
        opening: 'executions[].opening describes the retained Host request. Compare requested with initial. Pass brief_read directly to rh_mission_organization to read the original assignment or mandate under current permissions. An assignment carries its brief. An executive can have inline material or a descriptor, header or first portion with more available privately. A null field or unknown origin gives no basis for assuming today’s default. preview_match concerns the proposed rendering only. This excludes one-time notes and subsequent inputs.',
        compare: 'For that execution use history in ascending order and history_content for exact expressed work. Check earlier and later inputs, including messages and helper returns. Where retained, activity on the original source incarnation distinguishes initial startup from continuation via rh_mission/participant_exposure. Missing history is inconclusive. A shared outcome may use a shared premise.',
        code_mode: `// Set assignmentId to the selected assignment ID.
let reply = JSON.parse(await tools.rh_mission_inspect({
  operation: "organization", target: {kind: "assignment", id: assignmentId}, limit: 5
}));
if (reply.transport === "host_private_json_pages") {
  const parts = [reply.content];
  while (!reply.complete) {
    reply = JSON.parse(await tools.rh_mission_page({handle: reply.handle, offset: reply.next_offset}));
    if (reply.transport !== "host_private_json_pages") throw Error(JSON.stringify(reply));
    parts.push(reply.content);
  }
  reply = JSON.parse(parts.join(""));
}
const org = reply.organization;
if (!org?.target) {
  text(org ?? reply);
} else {
  const {record_id, revision, document} = org.target;
  const brief = Object.hasOwn(document, "instructions") ? {instructions: document.instructions}
    : {missing_field: "instructions", available_fields: Object.keys(document)};
  const sources = new Map(reply.executions.map(e => [e.participantId, {execution_id: e.executionId, opening: e.opening}]));
  text({id: record_id, revision, ...brief, holder: document.current_holder_participant_id,
    members: org.records.map(row => ({id: row.record_id, role: row.document.role,
      ...sources.get(row.record_id),
      assignment_id: row.document.assignment_id, responsibility_id: row.document.responsibility_id})),
    next_after: org.next_after});
}` },
      activity: { required: common, optional: ['incarnation', 'cursor', 'limit'],
        fields: { incarnation: 'Exact authorized diagnostic source; omitted fresh reads use the latest source. Continuation always selects its original source.',
          cursor: 'Exact returned activity cursor.', limit: { default: 200, minimum: 1, maximum: 500 } },
        example: { operation: 'activity', target: { kind: 'participant', id: '<participant-id>' }, execution_id: '<execution-id>', incarnation: '<source-incarnation>', limit: 50 } },
      snapshot: { required: common, optional: ['incarnation', 'limit'], fields: { limit: { default: 200, minimum: 1, maximum: 500 } },
        meaning: 'Current bounded source snapshot, not historical coverage.' },
      content: { required: [...common, 'content_id', 'revision'], optional: ['incarnation', 'offset_bytes', 'max_bytes'],
        fields: { incarnation: 'Use the exact content handle/source incarnation; required when more than one source is retained.',
          revision: 'Exact returned content revision.', offset_bytes: 'UTF-8 boundary; default is the original handle start.', max_bytes: { default: 65536, maximum: 65536 } },
        example: { operation: 'content', target: { kind: 'participant', id: '<participant-id>' }, execution_id: '<execution-id>', incarnation: '<source-incarnation>', content_id: '<returned-content-id>', revision: 1 } },
      history: { required: common, optional: ['cursor', 'limit', 'turn_id', 'direction'],
        fields: { cursor: 'Exact returned source/turn/direction-bound cursor.', limit: { default: 30, minimum: 1, maximum: 100 }, direction: { values: ['asc', 'desc'], default: 'asc' }, turn_id: 'Optional exact native turn.' },
        example: { operation: 'history', target: { kind: 'participant', id: '<participant-id>' }, execution_id: '<execution-id>', limit: 30 } },
      history_content: { required: ['operation', 'target', 'handle'], optional: ['offset_bytes', 'max_bytes'],
        fields: { handle: 'Exact returned retained original-content handle; current authorization is resolved afresh.', offset_bytes: 'UTF-8 boundary, default 0.', max_bytes: { default: 65536, minimum: 4, maximum: 524288 } },
        example: { operation: 'history_content', target: { kind: 'participant', id: '<participant-id>' }, handle: '<returned-handle>' } },
    },
    meaning: ['Caller, configured paths and authorized thread scope come from the Host and Core; requests cannot supply them.',
      'Diagnostic activity, supported native retained history and current scientific status are distinct sources.',
      'Hidden reasoning is excluded; missing completion or coverage remains unknown.',
      'Inspection and delivery do not certify mathematical correctness or change responsibility.'],
  }
}

/** Inspection projects expressed records; it does not judge mathematical adequacy or resolve work. */
export class ParticipantInspection {
  private readonly contents: ParticipantRecordDirectory<RetainedHistoryContent>
  constructor(directory: string, private readonly owners: ParticipantInspectionOwners, private readonly reader: ParticipantObservationReader,
    private readonly now: () => string = () => new Date().toISOString()) {
    this.contents = new ParticipantRecordDirectory(directory, 'inspection-content')
  }

  async execute(input: unknown, caller: ParticipantCaller, timings?: ParticipantTimings): Promise<Record<string, unknown>> {
    const request = object(input)
    const operation = text(request.operation)
    const destination = target(request.target)
    const authorize = (selection: ParticipantInspectionSelection) =>
      timeParticipantStage(timings, 'inspection_authorize', () => this.owners.authorize(caller, destination, selection))
    if (operation === 'organization') {
      fields(request, ['operation', 'target', 'after', 'limit'], ['operation', 'target'])
      let after: readonly [string, string] | undefined
      if (request.after !== undefined && request.after !== null) {
        if (!Array.isArray(request.after) || request.after.length !== 2) throw new Error('participant_inspection_cursor_invalid')
        after = [text(request.after[0]), text(request.after[1])]
      }
      const limit = boundedInteger(request.limit, 50, 1, 200)
      const authorized = await authorize({ ...(after ? { after } : {}), limit })
      return { operation, target: destination, organization: authorized.organization,
        executions: authorized.executions.map((execution) => ({ ...this.source(execution),
          dispatch_responsibility_id: execution.responsibilityId,
          current_responsibility_id: execution.currentResponsibilityId ?? null,
          opening: execution.opening ? {
            source: 'retained_request', launch_purpose: execution.opening.launch_purpose,
            requested: execution.opening.requested, initial: execution.opening.initial,
            selection_origin: execution.opening.selection_origin, target_revision: execution.opening.target_revision,
            project_commit: execution.opening.project_commit, preview_match: execution.opening.preview_match,
            carrier: execution.opening.carrier, portions: execution.opening.portions,
            ...(execution.opening.target_revision ? { brief_read: { operation: 'read', input: {
              kind: execution.assignmentId === null ? 'responsibility' : 'assignment',
              id: execution.assignmentId ?? execution.responsibilityId, revision: execution.opening.target_revision,
            } } } : {}),
          } : null,
          ...(execution.continuation ? { continuation: { state: execution.continuation.state,
            phase: execution.continuation.phase, updated_at: execution.continuation.updatedAt,
            ...((execution.continuation.state === 'completed' || execution.continuation.state === 'waiting')
              && execution.continuation.authoredReason ? { author_reason: execution.continuation.authoredReason } : {}) } } : {}),
          observation_available: observationSources(execution).length > 0, source_selection: execution.observation?.selection ?? null,
          source_selections: observationSources(execution).map((source) => source.selection) })),
        meaning: 'One page of current owner records and source bindings. Continue the organization cursor. Opening facts describe the retained request only. They cannot establish delivery, reading, subsequent contact or independence. A resumed execution keeps its original opening. Inspection and liveness cannot certify scientific progress.' }
    }
    if (operation === 'history_content') {
      fields(request, ['operation', 'target', 'handle', 'offset_bytes', 'max_bytes'], ['operation', 'target', 'handle'])
      const content = await timeParticipantStage(timings, 'inspection_content', () => this.contents.load(text(request.handle)))
      if (!content) throw new Error('participant_history_content_unavailable')
      const authorized = await authorize({ executionId: content.source.executionId })
      return this.readRetained(request, authorized, content)
    }
    const executionId = text(request.execution_id)
    const authorized = await authorize({ executionId })
    const execution = authorized.executions.find((candidate) => candidate.executionId === executionId)
    if (!execution) throw new Error('participant_inspection_source_not_authorized')
    if (operation === 'history') return this.history(request, execution, timings)
    if (operation === 'activity' || operation === 'snapshot' || operation === 'content') {
      const allowed = operation === 'activity' ? ['cursor', 'limit'] : operation === 'snapshot' ? ['limit']
        : ['content_id', 'revision', 'offset_bytes', 'max_bytes']
      fields(request, ['operation', 'target', 'execution_id', 'incarnation', ...allowed], ['operation', 'target', 'execution_id', ...(operation === 'content' ? ['content_id', 'revision'] : [])])
      const sources = observationSources(execution)
      const requestedIncarnation = request.incarnation === undefined ? null : text(request.incarnation)
      const cursorIncarnation = operation === 'activity' ? observationCursorIncarnation(request.cursor) : null
      if (requestedIncarnation && cursorIncarnation && requestedIncarnation !== cursorIncarnation) throw new Error('participant_observation_cursor_scope_mismatch')
      const selectedIncarnation = requestedIncarnation ?? cursorIncarnation
      if (!selectedIncarnation && operation === 'content' && sources.length > 1) throw new Error('participant_observation_source_required')
      const observation = selectedIncarnation ? sources.find((source) => source.selection.incarnation === selectedIncarnation)
        : execution.observation ?? sources.at(-1)
      if (selectedIncarnation && !observation) throw new Error('participant_observation_source_not_authorized')
      if (!observation) return { operation, source: executionId, available: false, reason: 'diagnostic_source_not_retained',
        alternative: 'Use supported native history for retained expressed conversation; absence here is not evidence that no work occurred.' }
      const readerRequest: Record<string, unknown> = { operation }
      for (const key of allowed) if (request[key] !== undefined) readerRequest[key] = request[key]
      const result = await timeParticipantStage(timings, 'inspection_observation', () => this.reader.read(observation, readerRequest))
      return { operation, source: this.source(execution), source_selection: observation.selection, observation: result,
        limitations: ['Diagnostic retention and declared gaps apply. A snapshot is not historical coverage.',
          'Current source authorization does not revive a predecessor private page handle.'] }
    }
    throw new Error('participant_inspection_operation_invalid')
  }

  private source(execution: ParticipantInspectionExecution): ParticipantNativeIdentity {
    // Diagnostic sources grow across Host restarts; native original identity does not.
    return { participantId: execution.participantId, executionId: execution.executionId, nativeThreadId: execution.nativeThreadId,
      responsibilityId: execution.responsibilityId, assignmentId: execution.assignmentId }
  }

  private async history(request: Record<string, unknown>, execution: ParticipantInspectionExecution,
    timings?: ParticipantTimings): Promise<Record<string, unknown>> {
    fields(request, ['operation', 'target', 'execution_id', 'cursor', 'limit', 'turn_id', 'direction'], ['operation', 'target', 'execution_id'])
    const limit = boundedInteger(request.limit, 30, 1, 100)
    const turnId = request.turn_id === undefined ? null : text(request.turn_id)
    const direction = request.direction ?? 'asc'
    if (direction !== 'asc' && direction !== 'desc') throw new Error('participant_history_direction_invalid')
    const source = this.source(execution)
    const sourceId = participantDigest(source)
    const cursor = decodeCursor(request.cursor, sourceId, turnId, direction)
    const result = await timeParticipantStage(timings, 'inspection_native', () =>
      this.owners.listNativeItems(execution, { cursor, limit, ...(turnId ? { turnId } : {}), sortDirection: direction }))
    if (!Array.isArray(result.data) || (result.nextCursor !== null && typeof result.nextCursor !== 'string')) throw new Error('participant_history_page_invalid')
    const rows: Record<string, unknown>[] = []
    let excludedReasoningItems = 0
    const collected = this.now()
    for (const native of result.data) {
      const item = object(native.item)
      if (typeof item.type !== 'string' || typeof item.id !== 'string' || typeof native.turnId !== 'string') throw new Error('participant_history_item_invalid')
      if (item.type.toLowerCase().includes('reasoning')) { excludedReasoningItems++; continue }
      const inProgress = item.status === 'inProgress' || item.status === 'in_progress'
      const terminal = ['completed', 'failed', 'declined', 'cancelled', 'interrupted'].includes(String(item.status))
      const completion = terminal ? 'terminal' : inProgress ? 'in_progress' : 'not_exposed_by_retained_item'
      const drafts = projectNativeObservation({ method: terminal ? 'item/completed' : 'item/started',
        params: { threadId: execution.nativeThreadId, turnId: native.turnId, item } }, {
        rootThreadId: execution.observation?.selection.root_thread_id ?? null, parentThreadId: null, depth: null,
        receiptId: `history:${sourceId}:${native.turnId}:${item.id}`, receivedAt: collected,
      })
      if (drafts.length === 0) rows.push({ source, turn_id: native.turnId, item_id: item.id,
        coverage: { reason: 'native_item_not_projected', item_type: item.type } })
      for (const draft of drafts) {
        const handles: Record<string, unknown>[] = []
        for (const content of draft.contents) {
          const sanitized = scrubObservationText(content.text)
          const identity = { source, turn_id: native.turnId, item_id: item.id, content_key: content.content_key,
            field: content.field, sha256: sha(sanitized.text), complete: content.complete }
          const handle = participantDigest(identity)
          await timeParticipantStage(timings, 'inspection_content', async () => {
            if (!(await this.contents.load(handle))) await this.contents.save(handle, { schema_version: 1, handle, ...identity,
              text: sanitized.text, redactions: sanitized.reasons, collected_at: collected })
          })
          handles.push({ handle, field: content.field, sha256: identity.sha256, bytes: Buffer.byteLength(sanitized.text, 'utf8'),
            complete: content.complete, redacted: sanitized.redactionCount > 0 })
        }
        const details = scrubObservationValue(draft.details).value as Record<string, unknown>
        // The shared projector accepts notification envelopes; history is not an
        // observed notification. Never infer a started/completed lifecycle from
        // that adapter envelope when the retained item did not expose status.
        if (!terminal && !inProgress && draft.kind === 'lifecycle') details.stage = 'retained_item_completion_unknown'
        rows.push({ source, turn_id: native.turnId, item_id: item.id, kind: draft.kind, source_completion: completion,
          details, summary: scrubObservationText(draft.summary).text,
          content: handles, source_time: draft.source_time,
          presentation: 'Supported native retained-item projection, not replay of an original notification or a current scientific assessment.' })
      }
    }
    return { operation: 'history', source, rows, excluded_reasoning_items: excludedReasoningItems,
      next_cursor: result.nextCursor === null ? null : encodeCursor({ version: 1, source: sourceId, native: result.nextCursor, turn_id: turnId, direction }),
      has_more: result.nextCursor !== null, collected_at: collected,
      coverage: { source: 'native_thread_items', requested_cursor: request.cursor ?? null,
        consumed_native_items: result.data.length, declared_projection_limits: rows.filter((row) => row.kind === 'coverage' || row.coverage).length,
        limitations: ['Only expressed supported items are projected. Hidden reasoning is excluded.',
          'Native history is distinct from diagnostic activity; a returned page does not establish full lifetime coverage.',
          'Retained content preserves the displayed sanitized original version; updated or corrected science is read separately from its owner.'] } }
  }

  private async readRetained(request: Record<string, unknown>, authorized: ParticipantInspectionAuthorization, content: RetainedHistoryContent): Promise<Record<string, unknown>> {
    fields(request, ['operation', 'target', 'handle', 'offset_bytes', 'max_bytes'], ['operation', 'target', 'handle'])
    const handle = text(request.handle)
    const execution = authorized.executions.find((candidate) => candidate.executionId === content.source.executionId)
    if (!execution || participantDigest(this.source(execution)) !== participantDigest(content.source)) throw new Error('participant_inspection_source_not_authorized')
    const identity = { source: content.source, turn_id: content.turn_id, item_id: content.item_id,
      content_key: content.content_key, field: content.field, sha256: content.sha256, complete: content.complete }
    if (content.schema_version !== 1 || content.handle !== handle || participantDigest(identity) !== handle || sha(content.text) !== content.sha256) throw new Error('participant_history_content_changed')
    const bytes = Buffer.from(content.text, 'utf8')
    const offset = boundedInteger(request.offset_bytes, 0, 0, bytes.length)
    const maxBytes = boundedInteger(request.max_bytes, 64 * 1024, 4, 512 * 1024)
    if (offset < bytes.length && (bytes[offset] & 0xc0) === 0x80) throw new Error('participant_history_offset_not_utf8_boundary')
    let end = Math.min(bytes.length, offset + maxBytes)
    while (end < bytes.length && (bytes[end] & 0xc0) === 0x80) end--
    return { operation: 'history_content', handle, source: content.source, turn_id: content.turn_id, item_id: content.item_id,
      field: content.field, text: bytes.subarray(offset, end).toString('utf8'), sha256: content.sha256,
      total_bytes: bytes.length, offset_bytes: offset, end_byte: end, next_offset_bytes: end < bytes.length ? end : null,
      complete: content.complete, redactions: content.redactions,
      meaning: 'Original retained expressed content with explicit redaction; not current scientific status or an inherited authority grant.' }
  }
}
