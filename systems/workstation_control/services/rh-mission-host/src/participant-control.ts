import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import net from 'node:net'
import path from 'node:path'
import { prepareControlDirectory, readControlRecord } from './participant-control-files.js'
import type { ParticipantParkedHelpers } from './participant-state.js'
import { readParticipantReceipt } from './participant-state-files.js'
import type { WriterTimings } from './participant-timing.js'

type JsonObject = Record<string, unknown>

/** Only the control owner can establish that it declined to invoke the callback. */
export class ParticipantAdmissionDeniedError extends Error {
  constructor(readonly code: 'participant_execution_paused' | 'participant_control_admission_closed',
    readonly plannedPauseId: string | null = null, readonly quotaOnly = false) {
    super(code)
    this.name = 'ParticipantAdmissionDeniedError'
  }
}

export interface ParticipantControlBinding {
  mission_id: string
  release_sha: string
  workspace_root: string
}

type WriterOrder = 'ordered' | 'scientific_material' | 'materialization'
interface WaitingWriter {
  queuedAt: number
  order: WriterOrder
  run(): Promise<void>
  refusePause?(pauses: readonly ParticipantPause[]): boolean
  refuseShutdown?(): boolean
}

export type ParticipantControlOperation = 'status' | 'allowance' | 'operation' | 'pause' | 'resume' | 'prepare_recovery_source' | 'preempt_recovery_source_for_update'
  | 'send_role1_request' | 'read_role1_request' | 'worker_transfer'

export interface ParticipantControlRequest {
  operation_id: string
  operation: ParticipantControlOperation
  binding: ParticipantControlBinding
  input: JsonObject
}

export interface ParticipantPause {
  operation_id: string
  reason: 'operator' | 'maintenance' | 'quota'
  detail: string
  requested_at: string
  account_binding: string | null
  observation_id: string | null
  observed_at: string | null
  reset_at: string | null
  native_account_id?: string | null
  /** Exact intent survives a crash before the separate operation receipt exists. */
  original_request?: ParticipantControlRequest
}

/** This is operational admission state; current scientific authority remains in Core. */
export interface ParticipantControlSnapshot {
  schema_version: 1
  mission_id: string
  workspace_root: string
  revision: number
  pauses: ParticipantPause[]
}

export interface ParticipantControlEffect {
  state: 'completed' | 'pending' | 'unknown'
  result: JsonObject
}

export interface ParticipantControlOperationRecord {
  schema_version: 1
  request: ParticipantControlRequest
  request_digest: string
  state: 'prepared' | 'pending' | 'completed' | 'unknown'
  result: JsonObject | null
  /** An explicit original-owner reconciliation never erases an earlier failure. */
  original_result?: JsonObject
  reconciliation?: { reconciled_at: string; result: JsonObject }
  created_at: string
  updated_at: string
}

export interface ParticipantCapacityObservation {
  /** Hash of the canonical selected Codex home, not credentials or a token. */
  account_binding: string
  observation_id: string
  observed_at: string
  fresh: boolean
  availability: 'available' | 'unavailable' | 'unknown'
  reset_at?: string | null
  native_account_id?: string | null
}

function verifiedQuotaStop(effect: ParticipantControlEffect): boolean {
  return effect.state === 'completed' && (effect.result.status === 'stopped' || effect.result.status === 'inference_held')
    && (effect.result.participants as JsonObject | null)?.status === effect.result.status
    && (effect.result.recovery as JsonObject | null)?.status === 'ready'
}

interface CapacityCheck {
  observation: ParticipantCapacityObservation
  cleared_pause_operation_ids: string[]
  state?: 'pending'
  reason?: string
}

export interface ParticipantControlOwners {
  /** Synchronous lifecycle fence, checked under the control lock before admission release. */
  canReleaseAdmission?(): boolean
  /** Admission is already closed durably. Report actual stopping, not just a sent signal. */
  stop(pause: ParticipantPause): Promise<ParticipantControlEffect>
  /** Reconcile original stops and usable continuation. This MUST NOT start research. */
  prepareResume(request: ParticipantControlRequest, pauses: readonly ParticipantPause[]): Promise<{
    ready: boolean
    result: JsonObject
  }>
  prepareRecoverySource(request: ParticipantControlRequest, updatePreemption?: AbortSignal): Promise<ParticipantControlEffect>
  /** not_started needs positive original-owner evidence, not absence of a reply. */
  reconcileOperation(original: ParticipantControlOperationRecord): Promise<ParticipantControlEffect | {
    state: 'not_started'
    result: JsonObject
  }>
  /** Validate the current account selection before using its actual native capacity read. */
  readCapacity(): Promise<ParticipantCapacityObservation>
  /** Observer read only. Never reconcile quota or change admission. */
  readAllowance(): Promise<JsonObject>
  /** Private observer read. No retirement, direction, dispatch or effect recovery. */
  readWorkerTransfer?(executionId: string, parked?: ParticipantParkedHelpers): Promise<{
    transfer: JsonObject; idle_sample?: JsonObject; helper_recovery?: { locator: JsonObject; text_sha256: string }
  } | null>
  role1Requests?: {
    send(operationId: string, body: string, references: unknown[]): Promise<JsonObject>
    read(operationId: string): Promise<JsonObject>
  }
  status?(): Promise<JsonObject>
  /** Signal loaded native families immediately after durable admission closure.
   * Does not replace stop() or its independent readback of the entire fleet. */
  closeNativeAdmission?(pauseId: string): void
  /** A wake hint only. All subsequent launches must pass admit and Core's current authority. */
  restrictionsChanged?(snapshot: ParticipantControlSnapshot): void
  /** In-process shutdown barrier wake hint; no durable pause is written. */
  onShutdown?(): void
  now?: () => Date
}

export interface ParticipantControlOptions {
  directory: string
  binding: ParticipantControlBinding
  accountBinding: string
  owners: ParticipantControlOwners
}

/** Stopped-owner read only: unlike loadState, this never creates a directory,
 * repairs a missing operation, initializes admission, or changes a pause. The
 * caller holds the same exclusive runtime lease used by the live Host. */
export async function readStoppedParticipantControl(directory: string, binding: ParticipantControlBinding, pauseId: string): Promise<{
  state: ParticipantControlSnapshot; operation: ParticipantControlOperationRecord; stateSha256: string; operationSha256: string;
}> {
  if (!path.isAbsolute(directory)) throw new Error('participant_control_path_invalid')
  string(pauseId)
  let current = directory
  while (true) {
    const stat = await fs.promises.lstat(current)
    if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('participant_control_directory_invalid')
    if (current === directory && process.platform !== 'win32' && ((stat.mode & 0o077) !== 0 || (process.geteuid && stat.uid !== process.geteuid()))) {
      throw new Error('participant_control_directory_not_private')
    }
    const parent = path.dirname(current)
    if (parent === current) break
    current = parent
  }
  const read = async (name: string): Promise<Buffer> => {
    const file = await fs.promises.open(path.join(directory, name), fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0))
    try {
      const before = await file.stat()
      if (!before.isFile() || before.nlink !== 1 || (process.platform !== 'win32' && (before.mode & 0o077) !== 0)) throw new Error('participant_control_file_invalid')
      const raw = await file.readFile()
      const after = await file.stat()
      if (before.size !== after.size || before.mtimeMs !== after.mtimeMs || before.size !== raw.length) throw new Error('participant_control_file_changed')
      return raw
    } finally { await file.close() }
  }
  const operationName = `operation.${digest(pauseId)}.json`
  const stateRaw = await read('state.json'), operationRaw = await read(operationName)
  const state = JSON.parse(stateRaw.toString('utf8')) as ParticipantControlSnapshot
  const operation = JSON.parse(operationRaw.toString('utf8')) as ParticipantControlOperationRecord
  if (state.schema_version !== 1 || state.mission_id !== binding.mission_id || state.workspace_root !== binding.workspace_root
      || !Number.isSafeInteger(state.revision) || state.revision < 0 || !Array.isArray(state.pauses)) throw new Error('participant_control_state_invalid')
  const ids = new Set<string>()
  for (const pause of state.pauses) {
    if (!['operator', 'maintenance', 'quota'].includes(pause.reason) || ids.has(string(pause.operation_id))) throw new Error('participant_control_state_invalid')
    ids.add(pause.operation_id); timestamp(pause.requested_at); string(pause.detail)
  }
  const pause = state.pauses.find(value => value.operation_id === pauseId)
  if (!pause || !pause.original_request || !['operator', 'maintenance'].includes(pause.reason)) throw new Error('participant_control_original_pause_required')
  const request = operation.request
  if (operation.schema_version !== 1 || !request || request.operation_id !== pauseId || request.operation !== 'pause'
      || operation.request_digest !== digest(request) || !['prepared', 'pending', 'unknown'].includes(operation.state)
      || digest(request.binding) !== digest(binding) || digest(pause.original_request) !== digest(request)
      || request.input.reason !== pause.reason || request.input.detail !== pause.detail) throw new Error('participant_control_original_pause_changed')
  if (!stateRaw.equals(await read('state.json')) || !operationRaw.equals(await read(operationName))) throw new Error('participant_control_file_changed')
  return { state, operation, stateSha256: createHash('sha256').update(stateRaw).digest('hex'), operationSha256: createHash('sha256').update(operationRaw).digest('hex') }
}

function object(value: unknown): JsonObject {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error('participant_control_object_required')
  return value as JsonObject
}

function string(value: unknown): string {
  if (typeof value !== 'string' || value.trim() === '' || value.includes('\0')) throw new Error('participant_control_text_required')
  return value
}

function keys(value: JsonObject, required: readonly string[], optional: readonly string[] = []): void {
  if (required.some((key) => !(key in value)) || Object.keys(value).some((key) => !required.includes(key) && !optional.includes(key))) {
    throw new Error('participant_control_fields_invalid')
  }
}

function canonical(value: unknown): string {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return JSON.stringify(value)
  if (typeof value === 'number' && Number.isFinite(value)) return JSON.stringify(value)
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']'
  if (value !== null && typeof value === 'object') {
    return '{' + Object.entries(value).sort(([a], [b]) => a.localeCompare(b))
      .map(([key, entry]) => JSON.stringify(key) + ':' + canonical(entry)).join(',') + '}'
  }
  throw new Error('participant_control_json_required')
}

function digest(value: unknown): string {
  return createHash('sha256').update(canonical(value)).digest('hex')
}

function clone<T>(value: T): T { return JSON.parse(JSON.stringify(value)) as T }

export function preemptedBeforeSourceDispatch(operationId: string): ParticipantControlEffect {
  return { state: 'completed', result: { operation_id: operationId, status: 'safe_skip', recovery_cut: null,
    failure: { code: 'recovery_source_preempted_before_dispatch' } } }
}

function unresolvedSourceFailure(record: ParticipantControlOperationRecord): boolean {
  return record.request.operation === 'prepare_recovery_source' && record.result?.status === 'unsafe_failure'
}

function timestamp(value: unknown): string {
  const text = string(value)
  if (!Number.isFinite(Date.parse(text))) throw new Error('participant_control_timestamp_invalid')
  return text
}

function parkedWaits(value: unknown): ParticipantParkedHelpers {
  const waits = object(value)
  keys(waits, ['root_custody_id', 'turns'])
  const id = (raw: unknown) => {
    const result = string(raw)
    if (result !== result.trim()) throw new Error('participant_control_parked_waits_invalid')
    return result
  }
  const rootCustodyId = id(waits.root_custody_id)
  if (!Array.isArray(waits.turns) || !waits.turns.length) throw new Error('participant_control_parked_waits_invalid')
  const turns = waits.turns.map(raw => {
    const turn = object(raw)
    keys(turn, ['thread_id', 'custody_id', 'turn_id'])
    return { threadId: id(turn.thread_id), custodyId: id(turn.custody_id), turnId: id(turn.turn_id) }
  })
  if (new Set(turns.map(t => t.threadId)).size !== turns.length || new Set(turns.map(t => t.turnId)).size !== turns.length
      || new Set([rootCustodyId, ...turns.map(t => t.custodyId)]).size !== turns.length + 1) {
    throw new Error('participant_control_parked_waits_invalid')
  }
  return { rootCustodyId, turns }
}

function parseRequest(value: unknown, binding: ParticipantControlBinding): ParticipantControlRequest {
  const request = object(value)
  keys(request, ['operation_id', 'operation', 'binding', 'input'])
  const actualBinding = object(request.binding)
  keys(actualBinding, ['mission_id', 'release_sha', 'workspace_root'])
  if (canonical(actualBinding) !== canonical(binding)) throw new Error('participant_control_binding_mismatch')
  const operation = string(request.operation)
  if (!['status', 'allowance', 'operation', 'pause', 'resume', 'prepare_recovery_source', 'preempt_recovery_source_for_update',
    'send_role1_request', 'read_role1_request', 'worker_transfer'].includes(operation)) throw new Error('participant_control_operation_invalid')
  const input = object(request.input)
  if (operation === 'status' || operation === 'allowance') keys(input, [])
  if (operation === 'operation') { keys(input, ['operation_id']); string(input.operation_id) }
  if (operation === 'worker_transfer') { keys(input, ['execution_id'], ['parked_waits']); string(input.execution_id) }
  if (operation === 'send_role1_request') {
    keys(input, ['body'], ['references'])
    string(input.body)
    if (input.references !== undefined && !Array.isArray(input.references)) throw new Error('participant_control_references_invalid')
  }
  if (operation === 'read_role1_request') { keys(input, ['request_operation_id']); string(input.request_operation_id) }
  if (operation === 'pause') {
    keys(input, ['reason', 'detail'])
    if (input.reason !== 'operator' && input.reason !== 'maintenance') throw new Error('participant_control_pause_reason_invalid')
    string(input.detail)
  }
  if (operation === 'resume') {
    keys(input, ['pause_operation_ids'])
    if (!Array.isArray(input.pause_operation_ids) || input.pause_operation_ids.length === 0) throw new Error('participant_control_pause_selection_required')
    const selected = input.pause_operation_ids.map(string)
    if (new Set(selected).size !== selected.length) throw new Error('participant_control_pause_selection_duplicate')
  }
  if (operation === 'prepare_recovery_source' || operation === 'preempt_recovery_source_for_update') {
    keys(input, ['protected_cut', 'protected_position'])
    if (input.protected_cut !== null) {
      const cut = object(input.protected_cut)
      keys(cut, ['project_commit', 'root_digest', 'canonical_authority_digest', 'source_root_identity'])
      if (!Number.isSafeInteger(cut.project_commit) || (cut.project_commit as number) < 0) throw new Error('participant_control_cut_invalid')
      string(cut.root_digest)
      string(cut.canonical_authority_digest)
      string(cut.source_root_identity)
    }
    if (input.protected_position !== null) {
      const position = object(input.protected_position)
      keys(position, ['project_commit', 'root_digest', 'source_root_identity'])
      if (!Number.isSafeInteger(position.project_commit) || (position.project_commit as number) < 0) throw new Error('participant_control_cut_invalid')
      string(position.root_digest)
      string(position.source_root_identity)
      if (input.protected_cut !== null) {
        const cut = object(input.protected_cut)
        if (['project_commit', 'root_digest', 'source_root_identity'].some((field) => cut[field] !== position[field])) throw new Error('participant_control_cut_position_mismatch')
      }
    }
  }
  const result = { operation_id: string(request.operation_id), operation, binding: clone(binding), input: clone(input) } as ParticipantControlRequest
  canonical(result)
  return result
}

/** One Host owns this directory under its existing exclusive runtime lock. */
export class ParticipantControl {
  private state: ParticipantControlSnapshot | null = null
  private pending: Map<string, ParticipantControlOperationRecord> | null = null
  private serial: Promise<void> = Promise.resolve()
  private waiting: WaitingWriter[] = []
  private writerSince: number | null = null
  private writerServiced = 0
  private writerRefused = 0

  /** Independent of completed-tool telemetry. Includes callers still waiting.
   * These are scheduling counts; a writer can serve multiple operations or fail. */
  writerActivity() {
    const now = performance.now()
    const oldest = this.waiting.reduce((start, item) => Math.min(start, item.queuedAt), now)
    return { waiting: this.waiting.length, oldest_ms: Math.round(now - oldest),
      running_ms: this.writerSince === null ? null : Math.round(now - this.writerSince),
      serviced: this.writerServiced, refused_while_waiting: this.writerRefused }
  }
  private writer: Promise<void> | null = null
  private readonly installingPauses = new Map<string, { digest: string; reason: ParticipantPause['reason'] }>()
  private readonly executing = new Map<string, Promise<ParticipantControlOperationRecord>>()

  private capacityCheck: Promise<CapacityCheck> | null = null
  private quotaParking: Promise<void> = Promise.resolve()
  private readonly newDenials = new Map<string | null, ParticipantPause[]>()
  // Compare actual receipt bytes with the last observed or durably published
  // version for this live hold. A digest never substitutes for a fresh read.
  private readonly quotaReceipts = new WeakMap<ParticipantPause, string>()
  private readonly reconcilingQuotaStops = new Set<string>()
  private readonly settlingPauseStops = new Set<string>()
  private readonly sourcePreemptions = new Map<string, AbortController>()
  private shutdownRequested = false
  private shutdownOperationIdValue: string | null = null

  constructor(readonly options: ParticipantControlOptions) {
    if (!path.isAbsolute(options.directory) || !path.isAbsolute(options.binding.workspace_root)) throw new Error('participant_control_path_invalid')
    string(options.accountBinding)
    string(options.binding.mission_id)
    string(options.binding.release_sha)
  }

  private now(): string { return (this.options.owners.now?.() ?? new Date()).toISOString() }

  private canReleaseAdmission(): boolean { return !this.shutdownRequested && (this.options.owners.canReleaseAdmission?.() ?? true) }

  /** In-process shutdown fence: closes admission without writing a durable operator pause. */
  beginShutdown(operationId?: string): string {
    this.shutdownRequested = true
    if (this.shutdownOperationIdValue === null) {
      this.shutdownOperationIdValue = operationId ? string(operationId) : randomUUID()
    }
    this.waiting = this.waiting.filter(entry => !entry.refuseShutdown?.())
    try { this.options.owners.onShutdown?.() } catch { /* Host loop still sees activationBlocked */ }
    return this.shutdownOperationIdValue
  }

  isShuttingDown(): boolean { return this.shutdownRequested }

  shutdownOperationId(): string | null { return this.shutdownOperationIdValue }

  private admissionPending(): ParticipantControlEffect {
    return { state: 'pending', result: { status: 'pending', reason: 'participant_control_admission_closed' } }
  }

  private locked<T>(action: () => Promise<T>): Promise<T> {
    const result = this.serial.then(action)
    this.serial = result.then(() => undefined, () => undefined)
    return result
  }

  /** The held native Session checks this synchronously at its final release. */
  activationBlocked(): boolean {
    return this.installingPauses.size > 0 || !this.state || this.state.pauses.length > 0 || !this.canReleaseAdmission()
  }

  /** No scientific publication takes place here. Order the reservation
   * against restrictions without waiting on a Store writer that may need
   * the same native command queue. The caller rechecks the live gate at
   * state publication and native submit. */
  async admitTurn(reserve: () => Promise<boolean>): Promise<boolean> {
    const admission = await this.locked(async () => {
      await this.loadState()
      return this.activationBlocked() ? null : { running: reserve() }
    })
    return admission ? admission.running : false
  }

  /** Applies only while a quota hold fences admission and no stronger stop is taking effect. */
  quotaOnlyBlocked(): boolean {
    return this.canReleaseAdmission() && !!this.state && this.state.pauses.length > 0
      && this.state.pauses.every(pause => pause.reason === 'quota')
      && [...this.installingPauses.values()].every(pause => pause.reason === 'quota')
  }

  private runNextWriter(): void {
    if (this.writer !== null) return
    const next = this.waiting.shift()
    if (!next) return
    this.writerSince = performance.now()
    this.writer = Promise.resolve().then(next.run).finally(() => {
      this.writerSince = null
      this.writerServiced++
      this.writer = null
      this.runNextWriter()
    })
  }

  private enqueueWriter<T>(order: WriterOrder, action: () => Promise<T>,
    pauseError?: (pauses: readonly ParticipantPause[]) => Error | null,
    shutdownError?: () => Error | null, timings?: WriterTimings, waiting?: AbortSignal): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      const finish = timings?.start('writer_queue')
      const withdrawn = (): void => {
        const index = this.waiting.indexOf(entry)
        if (index < 0) return
        this.waiting.splice(index, 1)
        dequeued(true)
        reject(waiting!.reason)
      }
      const dequeued = (failed = false) => {
        if (failed) this.writerRefused++
        waiting?.removeEventListener('abort', withdrawn)
        finish?.(failed)
      }
      const entry: WaitingWriter = { order, queuedAt: performance.now(), run: async () => {
        dequeued()
        try { resolve(await action()) } catch (error) { reject(error) }
      } }
      if (pauseError) entry.refusePause = pauses => {
        const error = pauseError(pauses)
        if (!error) return false
        dequeued(true)
        reject(error)
        return true
      }
      if (shutdownError) entry.refuseShutdown = () => {
        const error = shutdownError()
        if (!error) return false
        dequeued(true)
        reject(error)
        return true
      }
      if (this.shutdownRequested && entry.refuseShutdown?.()) return
      if (this.state?.pauses.length && entry.refusePause?.(this.state.pauses)) return
      if (waiting?.aborted) { dequeued(true); reject(waiting.reason); return }
      waiting?.addEventListener('abort', withdrawn, { once: true })
      // A held bind can pass only the trailing ordinary material. Every unknown
      // or governing callback is an ordering barrier, including another bind.
      let index = this.waiting.length
      if (order === 'materialization') while (index > 0 && this.waiting[index - 1]!.order === 'scientific_material') index--
      this.waiting.splice(index, 0, entry)
      this.runNextWriter()
    })
  }

  private async readFile<T>(filename: string): Promise<T | null> {
    const raw = await readControlRecord(this.options.directory, filename)
    return raw === null ? null : JSON.parse(raw) as T
  }

  private async writeFile(filename: string, value: unknown): Promise<string> {
    await prepareControlDirectory(this.options.directory)
    const target = path.join(this.options.directory, filename)
    const temporary = target + '.' + randomUUID() + '.tmp'
    const raw = canonical(value) + '\n'
    const file = await fs.promises.open(temporary, 'wx', 0o600)
    try { await file.writeFile(raw, 'utf8'); await file.sync() }
    finally { await file.close() }
    await fs.promises.rename(temporary, target)
    if (process.platform !== 'win32') {
      const directory = await fs.promises.open(this.options.directory, fs.constants.O_RDONLY | fs.constants.O_DIRECTORY)
      try { await directory.sync() } finally { await directory.close() }
    }
    return raw
  }

  private async loadState(): Promise<ParticipantControlSnapshot> {
    await this.loadPendingOperations()
    if (this.state) return this.state
    const stored = await this.readFile<ParticipantControlSnapshot>('state.json')
    if (stored) {
      if (stored.schema_version !== 1 || stored.mission_id !== this.options.binding.mission_id || stored.workspace_root !== this.options.binding.workspace_root
        || !Number.isSafeInteger(stored.revision) || stored.revision < 0 || !Array.isArray(stored.pauses)) throw new Error('participant_control_state_invalid')
      const ids = new Set<string>()
      for (const pause of stored.pauses) {
        if (!['operator', 'maintenance', 'quota'].includes(pause.reason) || ids.has(string(pause.operation_id))) throw new Error('participant_control_state_invalid')
        ids.add(pause.operation_id)
        timestamp(pause.requested_at)
        string(pause.detail)
        if (pause.reason === 'quota' && pause.account_binding !== this.options.accountBinding) throw new Error('participant_control_account_changed')
        if (pause.original_request) {
          const request = pause.original_request
          if (request.operation !== 'pause' || request.operation_id !== pause.operation_id
            || request.binding.mission_id !== stored.mission_id || request.binding.workspace_root !== stored.workspace_root
            || request.input.reason !== pause.reason || request.input.detail !== pause.detail) throw new Error('participant_control_pause_intent_invalid')
          const operation = await this.readOperation(pause.operation_id, pause)
          if (operation && operation.request_digest !== digest(request)) throw new Error('participant_control_pause_intent_invalid')
          if (!operation) {
            await this.saveOperation({ schema_version: 1, request: clone(request), request_digest: digest(request), state: 'pending',
              result: { status: 'stop_requested', recovered_from_durable_pause: true }, created_at: pause.requested_at, updated_at: this.now() }, pause)
          }
        }
      }
      this.state = stored
    } else {
      this.state = { schema_version: 1, mission_id: this.options.binding.mission_id, workspace_root: this.options.binding.workspace_root, revision: 0, pauses: [] }
    }
    return this.state
  }

  private async saveState(pauses: ParticipantPause[]): Promise<void> {
    const previous = await this.loadState()
    const next = { ...previous, revision: previous.revision + 1, pauses }
    try { await this.writeFile('state.json', next) }
    catch (error) { this.state = null; throw error }
    this.state = next
    // The state is already durable. A wake failure cannot undo or hide the restriction.
    try { this.options.owners.restrictionsChanged?.(clone(next)) } catch { /* the next Host read still sees the change */ }
  }

  private operationFile(operationId: string): string { return `operation.${digest(operationId)}.json` }

  private async readOperation(operationId: string, recovering?: ParticipantPause): Promise<ParticipantControlOperationRecord | null> {
    const raw = await readControlRecord(this.options.directory, this.operationFile(operationId))
    if (raw === null) return null
    const record = this.validateOperation(JSON.parse(raw), operationId)
    if (recovering?.reason === 'quota') this.quotaReceipts.set(recovering, createHash('sha256').update(raw).digest('hex'))
    return record
  }

  protected readDenialFile(name: string): Promise<string | null> {
    return readParticipantReceipt(this.options.directory, name)
  }

  /** Only during an existing quota hold. Keep the serial lock and both
   * separate receipt reads; move their filesystem awaits off the Host loop. */
  private async denialReceipt(operationId: string): Promise<ParticipantControlOperationRecord | null> {
    if (!this.state?.pauses.some(pause => pause.reason === 'quota')) return this.readOperation(operationId)
    const hold = this.state.pauses.find(pause => pause.reason === 'quota' && pause.operation_id === operationId)
    const raw = await this.readDenialFile(this.operationFile(operationId))
    if (hold) {
      const expected = this.quotaReceipts.get(hold)
      if (expected && (raw === null || createHash('sha256').update(raw).digest('hex') !== expected)) {
        throw new Error('participant_control_file_changed')
      }
    }
    if (raw === null) return null
    const record = this.validateOperation(JSON.parse(raw), operationId)
    if (hold?.original_request && record.request_digest !== digest(hold.original_request)) {
      throw new Error('participant_control_pause_intent_invalid')
    }
    return record
  }

  private validateOperation(record: ParticipantControlOperationRecord, operationId: string): ParticipantControlOperationRecord {
    if (!record || record.schema_version !== 1 || record.request?.operation_id !== operationId || record.request_digest !== digest(record.request)
      || !['prepared', 'pending', 'completed', 'unknown'].includes(record.state)) throw new Error('participant_control_operation_record_invalid')
    return record
  }

  private async saveOperation(record: ParticipantControlOperationRecord, recovering?: ParticipantPause): Promise<void> {
    const pending = await this.loadPendingOperations()
    try {
      const raw = await this.writeFile(this.operationFile(record.request.operation_id), record)
      const hold = recovering ?? this.state?.pauses.find(pause => pause.operation_id === record.request.operation_id)
      if (hold?.reason === 'quota') this.quotaReceipts.set(hold, createHash('sha256').update(raw).digest('hex'))
    }
    catch (error) {
      // A rename may have taken effect before its final durability check failed.
      // Recover actual receipts before trusting the in-memory admission index again.
      this.pending = null
      throw error
    }
    if (record.state !== 'completed' || unresolvedSourceFailure(record)) pending.set(record.request.operation_id, clone(record))
    else pending.delete(record.request.operation_id)
  }

  async snapshot(): Promise<ParticipantControlSnapshot> { return this.locked(async () => clone(await this.loadState())) }

  /** Only active original outcomes are revisited; retained terminal receipts stay on disk. */
  async pendingOperations(operation?: ParticipantControlOperation): Promise<ParticipantControlOperationRecord[]> {
    return this.locked(() => this.readPendingOperations(operation))
  }

  private async readPendingOperations(operation?: ParticipantControlOperation): Promise<ParticipantControlOperationRecord[]> {
    // A pending read can be the first call after restart. Recover missing stop
    // receipts from durable pause intents before returning the active index.
    await this.loadState()
    // A single unresolved pause can retain the entire fleet readback. A
    // source-only status check has no use for any of those bytes.
    const pending = [...this.pending!.values()]
    return clone(operation === undefined ? pending : pending.filter(row => row.request.operation === operation))
  }

  /** Called only under the control lock; a new Host reconstructs this index once. */
  private async loadPendingOperations(): Promise<Map<string, ParticipantControlOperationRecord>> {
    if (this.pending) return this.pending
    await prepareControlDirectory(this.options.directory)
    const pending = new Map<string, ParticipantControlOperationRecord>()
    for (const filename of await fs.promises.readdir(this.options.directory)) {
      if (!/^operation\.[a-f0-9]{64}\.json$/.test(filename)) continue
      const value = await this.readFile<ParticipantControlOperationRecord>(filename)
      if (!value) continue
      const checked = this.validateOperation(value, value.request.operation_id)
      if (this.operationFile(checked.request.operation_id) !== filename) throw new Error('participant_control_operation_record_invalid')
      if (checked.state !== 'completed' || unresolvedSourceFailure(checked)) pending.set(checked.request.operation_id, checked)
    }
    this.pending = pending
    return pending
  }

  /** Admit the whole effect once. A prepared owner may withdraw its queue
   * entry on termination. Once admitted the writer retains it to settlement. */
  admit<T>(recordAdmission: () => Promise<T>, order: 'ordered' | 'scientific_material' = 'ordered',
    timings?: WriterTimings, waiting?: AbortSignal): Promise<T> {
    const pauseError = (pauses: readonly ParticipantPause[]) => new ParticipantAdmissionDeniedError(
      this.canReleaseAdmission() ? 'participant_execution_paused' : 'participant_control_admission_closed',
      pauses.find(pause => pause.reason !== 'quota')?.operation_id ?? null,
      pauses.length > 0 && pauses.every(pause => pause.reason === 'quota'))
    return this.enqueueWriter(order, async () => {
      // The lock and live restrictions are checked after dequeue. Stop this
      // timer before invoking any operation, even if its callback throws.
      let admitted = timings?.start('writer_admission')
      try {
        const { running } = await this.locked(async () => {
          const state = await this.loadState()
          if (!this.canReleaseAdmission()) throw new ParticipantAdmissionDeniedError('participant_control_admission_closed')
          if (state.pauses.length) throw pauseError(state.pauses)
          if (this.installingPauses.size) throw new Error('participant_control_pause_persistence_unresolved')
          waiting?.throwIfAborted()
          admitted?.()
          admitted = undefined
          return { running: recordAdmission() }
        })
        return running
      } finally { admitted?.(true) }
    }, pauseError, () => new ParticipantAdmissionDeniedError('participant_control_admission_closed'), timings, waiting)
  }

  /** Internal settlement of already-owned work shares the Core writer lane.
   * It does not release admission or authorize fresh research while paused. */
  settle<T>(recordSettlement: () => Promise<T>, order: WriterOrder = 'ordered', timings?: WriterTimings): Promise<T> {
    return this.enqueueWriter(order, recordSettlement, undefined, undefined, timings)
  }

  private async checkRecoverySourceAdmission(): Promise<void> {
    const state = await this.loadState()
    if (!this.canReleaseAdmission()) throw new Error('participant_control_admission_closed')
    if (state.pauses.some(pause => pause.reason !== 'quota')) throw new Error('participant_control_recovery_source_paused')
  }

  /** Serialize the cut through the reply that proves the writer usable again.
   * Copy, publication and finalizer collection run outside this lane. */
  acquireRecoverySource<T>(acquire: () => Promise<T>): Promise<T> {
    return this.enqueueWriter('ordered', async () => {
      const { running } = await this.locked(async () => {
        await this.checkRecoverySourceAdmission()
        if (this.installingPauses.size) throw new Error('participant_control_pause_persistence_unresolved')
        return { running: acquire() }
      })
      return running
    }, pauses => pauses.some(pause => pause.reason !== 'quota') ? new Error('participant_control_recovery_source_paused') : null,
      () => new Error('participant_control_admission_closed'))
  }

  async execute(value: unknown): Promise<JsonObject> {
    const request = parseRequest(value, this.options.binding)
    if (request.operation === 'send_role1_request' || request.operation === 'read_role1_request') {
      const inbox = this.options.owners.role1Requests
      if (!inbox) throw new Error('participant_control_communications_unavailable')
      if (request.operation === 'read_role1_request') return inbox.read(request.input.request_operation_id as string)
      // A pause restricts presentation. It need not prevent recording an incoming request.
      if (!this.canReleaseAdmission()) throw new Error('participant_control_admission_closed')
      return inbox.send(request.operation_id, request.input.body as string, (request.input.references as unknown[] | undefined) ?? [])
    }
    if (request.operation === 'allowance') return { binding: clone(this.options.binding), allowance: await this.options.owners.readAllowance() }
    if (request.operation === 'worker_transfer') {
      const parked = Object.hasOwn(request.input, 'parked_waits') ? parkedWaits(request.input.parked_waits) : undefined
      const evidence = await this.options.owners.readWorkerTransfer?.(request.input.execution_id as string, parked)
      if (parked && !evidence?.helper_recovery) return { binding: clone(this.options.binding), transfer: null }
      return { binding: clone(this.options.binding), transfer: evidence?.transfer ?? null,
        ...(parked && evidence?.helper_recovery ? { helper_recovery: evidence.helper_recovery } : {}),
        ...(evidence?.idle_sample ? { idle_sample: evidence.idle_sample } : {}) }
    }
    if (request.operation === 'status') return { binding: clone(this.options.binding), state: await this.snapshot(), ...(this.options.owners.status ? { host: await this.options.owners.status() } : {}) }
    if (request.operation === 'operation') {
      let found = await this.locked(() => this.readOperation(request.input.operation_id as string))
      if (!found) return { status: 'not_found', operation_id: request.input.operation_id }
      const quotaId = found.request.operation === 'pause' && found.request.input.reason === 'quota' ? found.request.operation_id : null
      if ((found.state !== 'completed' || unresolvedSourceFailure(found)) && !this.executing.has(found.request.operation_id)
        && !this.settlingPauseStops.has(found.request.operation_id)
        && !(quotaId && this.reconcilingQuotaStops.has(quotaId))) {
        if (quotaId) this.reconcilingQuotaStops.add(quotaId)
        // Refresh through the original owner. A status request never dispatches an effect.
        try {
          const readback = await this.options.owners.reconcileOperation(clone(found))
          if (readback.state !== 'not_started') {
            const original = found
            found = await this.locked(async () => {
              const current = await this.readOperation(original.request.operation_id)
              if (!current) throw new Error('participant_control_operation_missing')
              if (digest(current) !== digest(original)) return current
              const reconciledAt = this.now()
              const next = { ...original, state: readback.state, result: clone(readback.result), updated_at: reconciledAt,
                ...(unresolvedSourceFailure(original) ? { original_result: original.original_result ?? clone(original.result!),
                  reconciliation: { reconciled_at: reconciledAt, result: clone(readback.result) } } : {}) }
              await this.saveOperation(next)
              return next
            })
          }
        } catch { /* Keep the recorded unresolved outcome; a failed read is not a failed effect. */ }
        finally { if (quotaId) this.reconcilingQuotaStops.delete(quotaId) }
      }
      return { status: 'found', operation: clone(found) }
    }
    if (request.operation === 'preempt_recovery_source_for_update') {
      const original = { ...request, operation: 'prepare_recovery_source' as const }
      const state = await this.locked(async () => {
        const record = await this.readOperation(original.operation_id)
        if (!record) {
          // Fence a delayed delivery under its original identity, including after restart.
          const now = this.now()
          const skipped: ParticipantControlOperationRecord = { schema_version: 1, request: original,
            request_digest: digest(original), ...preemptedBeforeSourceDispatch(original.operation_id), created_at: now, updated_at: now }
          await this.saveOperation(skipped)
          return { record: skipped }
        }
        if (record.request_digest !== digest(original)) throw new Error('participant_control_operation_reused')
        if (record.state !== 'completed' || unresolvedSourceFailure(record)) {
          this.sourcePreemptions.get(original.operation_id)?.abort()
          return { active: this.executing.get(original.operation_id) }
        }
        return { record }
      })
      if (state.record) return clone(state.record) as unknown as JsonObject
      // The original owner writes the outcome after collecting the native child.
      // Wait outside the control lock so it can persist its result.
      if (state.active) await state.active
      const readback = await this.execute({ ...request, operation: 'operation', input: { operation_id: original.operation_id } })
      return object(readback.operation)
    }
    return clone(await this.runEffect(request)) as unknown as JsonObject
  }

  private async runEffect(request: ParticipantControlRequest): Promise<ParticipantControlOperationRecord> {
    const existing = this.executing.get(request.operation_id)
    if (existing) {
      const record = await existing
      if (record.request_digest !== digest(request)) throw new Error('participant_control_operation_reused')
      return clone(record)
    }
    const preemption = request.operation === 'prepare_recovery_source' ? new AbortController() : undefined
    if (preemption) this.sourcePreemptions.set(request.operation_id, preemption)
    const action = this.executeEffect(request, preemption?.signal)
    this.executing.set(request.operation_id, action)
    try { return clone(await action) }
    finally {
      if (this.executing.get(request.operation_id) === action) {
        this.executing.delete(request.operation_id)
        this.sourcePreemptions.delete(request.operation_id)
      }
    }
  }

  private async executeEffect(request: ParticipantControlRequest, updatePreemption?: AbortSignal): Promise<ParticipantControlOperationRecord> {
    const preparation = await this.locked(async () => {
      const old = await this.readOperation(request.operation_id)
      if (old) {
        if (old.request_digest !== digest(request)) throw new Error('participant_control_operation_reused')
        if (request.operation === 'pause' && this.installingPauses.has(request.operation_id)) await this.installPause(request)
        return { record: old, original: false }
      }
      if (request.operation === 'prepare_recovery_source') {
        await this.checkRecoverySourceAdmission()
        const prior = (await this.readPendingOperations('prepare_recovery_source')).length !== 0
        // Core retains the latest source journal. Never let a newer demand erase
        // the only owner evidence for an uncollected earlier original operation.
        if (prior) throw new Error('participant_control_previous_source_unresolved')
        if (!this.canReleaseAdmission()) throw new Error('participant_control_admission_closed')
      }
      if (request.operation === 'resume') {
        const state = await this.loadState()
        for (const id of request.input.pause_operation_ids as string[]) {
          const pause = state.pauses.find((entry) => entry.operation_id === id)
          if (!pause) throw new Error('participant_control_pause_not_active')
          if (pause.reason === 'quota') throw new Error('participant_control_quota_requires_capacity')
        }
      }
      const now = this.now()
      const record: ParticipantControlOperationRecord = { schema_version: 1, request, request_digest: digest(request), state: 'prepared', result: null, created_at: now, updated_at: now }
      // Close admission before handing anything to the execution owner. A crash between
      // these two durable records may leave a pause without an attempted stop, never an
      // attempted stop whose restriction disappeared. The pause carries the same exact id.
      if (request.operation === 'pause') await this.installPause(request)
      await this.saveOperation(record)
      return { record, original: true }
    })
    if (preparation.record.state === 'completed' && !unresolvedSourceFailure(preparation.record)) return preparation.record
    let outcome: ParticipantControlEffect
    try {
      if (!preparation.original) {
        const reconciled = await this.options.owners.reconcileOperation(clone(preparation.record))
        if (reconciled.state !== 'not_started') outcome = reconciled
        else outcome = await this.performOriginal(request, updatePreemption)
      } else outcome = await this.performOriginal(request, updatePreemption)
    } catch {
      outcome = { state: 'unknown', result: { reason: 'owner_outcome_unknown', original_operation_id: request.operation_id } }
    }
    return this.locked(async () => {
      const current = await this.readOperation(request.operation_id)
      if (current?.state === 'completed' && !unresolvedSourceFailure(current)) return current
      const reconciledAt = this.now()
      const next = { ...preparation.record, state: outcome.state, result: clone(outcome.result), updated_at: reconciledAt,
        ...(unresolvedSourceFailure(preparation.record) ? { original_result: preparation.record.original_result ?? clone(preparation.record.result!),
          reconciliation: { reconciled_at: reconciledAt, result: clone(outcome.result) } } : {}) }
      await this.saveOperation(next)
      return next
    })
  }

  private async installPause(request: ParticipantControlRequest): Promise<ParticipantPause> {
    const state = await this.loadState()
    const old = state.pauses.find((pause) => pause.operation_id === request.operation_id)
    const requestDigest = digest(request)
    const installing = this.installingPauses.get(request.operation_id)
    if ((installing && installing.digest !== requestDigest) || (old?.original_request && digest(old.original_request) !== requestDigest)) {
      throw new Error('participant_control_operation_reused')
    }
    if (old && !this.installingPauses.has(request.operation_id)) return old
    const pause: ParticipantPause = old ?? {
      operation_id: request.operation_id, reason: request.input.reason as ParticipantPause['reason'], detail: request.input.detail as string,
      requested_at: this.now(), account_binding: null, observation_id: null, observed_at: null, reset_at: null,
      original_request: clone(request),
    }
    if (pause.reason === 'quota') {
      const evidence = request.input.evidence as unknown as ParticipantCapacityObservation
      pause.account_binding = evidence.account_binding
      pause.observation_id = evidence.observation_id
      pause.observed_at = evidence.observed_at
      pause.reset_at = evidence.reset_at ? timestamp(evidence.reset_at) : null
      pause.native_account_id = evidence.native_account_id ?? null
    }
    // Fence native release even during the fsync. If persistence fails, keep
    // the live gate shut until this exact restriction is successfully installed.
    this.installingPauses.set(request.operation_id, { digest: requestDigest, reason: pause.reason })
    await this.saveState(old ? state.pauses : [...state.pauses, pause])
    // The admitted writer, peer settlement and recovery reads can take minutes.
    // Already bound Sessions can start further requests on their current turn
    // without entering admitTurn. Fence those families ahead of that drain.
    try { this.options.owners.closeNativeAdmission?.(request.operation_id) }
    catch { /* the durable fence and authoritative stop still apply */ }
    this.installingPauses.delete(request.operation_id)
    const pauses = this.state!.pauses
    this.waiting = this.waiting.filter(entry => !entry.refusePause?.(pauses))
    return pause
  }

  private async performOriginal(request: ParticipantControlRequest, updatePreemption?: AbortSignal): Promise<ParticipantControlEffect> {
    if (request.operation === 'pause') {
      const pause = await this.locked(() => this.installPause(request))
      await this.writer
      return this.options.owners.stop(clone(pause))
    }
    if (request.operation === 'prepare_recovery_source') {
      if (updatePreemption?.aborted) return preemptedBeforeSourceDispatch(request.operation_id)
      return this.options.owners.prepareRecoverySource(clone(request), updatePreemption)
    }
    if (request.operation === 'resume') {
      const ids = request.input.pause_operation_ids as string[]
      const admission = await this.locked(async () => {
        const state = await this.loadState()
        return { allowed: this.canReleaseAdmission(), selected: clone(state.pauses.filter((pause) => ids.includes(pause.operation_id))) }
      })
      const selected = admission.selected
      if (!selected.length) return { state: 'completed', result: { released_pause_operation_ids: ids, status: 'already_released' } }
      if (!admission.allowed) return this.admissionPending()
      const readiness = await this.options.owners.prepareResume(clone(request), selected)
      if (!readiness.ready) return { state: 'pending', result: clone(readiness.result) }
      const released = await this.locked(async () => {
        const state = await this.loadState()
        // Readiness was asynchronous. Shutdown/initialization may have closed
        // admission since it began; only a current owner permits this commit.
        if (!this.canReleaseAdmission()) return false
        // Other pauses, including a quota denial or a later maintenance request, remain effective.
        const active = state.pauses.filter((pause) => !ids.includes(pause.operation_id))
        await this.saveState(active)
        return true
      })
      if (!released) return this.admissionPending()
      return { state: 'completed', result: { ...readiness.result, released_pause_operation_ids: ids } }
    }
    throw new Error('participant_control_effect_invalid')
  }

  async recordQuotaSuspension(input: { operation_id: string; detail: string; evidence: ParticipantCapacityObservation }): Promise<ParticipantControlEffect> {
    const evidence = input.evidence
    string(input.operation_id)
    string(input.detail)
    string(evidence.observation_id)
    timestamp(evidence.observed_at)
    if (!evidence.fresh || evidence.availability !== 'unavailable' || evidence.account_binding !== this.options.accountBinding) throw new Error('participant_control_quota_evidence_invalid')
    const request: ParticipantControlRequest = {
      operation_id: input.operation_id, operation: 'pause', binding: clone(this.options.binding),
      input: { reason: 'quota', detail: input.detail, evidence: clone(evidence) },
    }
    return this.locked(async () => {
      const old = await this.denialReceipt(request.operation_id)
      if (old) {
        if (old.request_digest !== digest(request)) throw new Error('participant_control_operation_reused')
        return { state: old.state === 'prepared' ? 'unknown' as const : old.state,
          result: clone(old.result ?? { reason: 'owner_outcome_unknown' }) }
      }
      if (this.capacityCheck === null) {
        const state = await this.loadState()
        const incomingAccount = evidence.native_account_id ?? null
        const existing = state.pauses.find(pause => {
          if (pause.reason !== 'quota' || pause.account_binding !== evidence.account_binding) return false
          const existingAccount = pause.native_account_id ?? null
          return existingAccount === incomingAccount || (existingAccount !== null && incomingAccount === null)
        })
        if (existing) {
          const existingRecord = await this.denialReceipt(existing.operation_id)
          if (existingRecord && existingRecord.state !== 'completed'
            && !this.reconcilingQuotaStops.has(existing.operation_id)
            && !this.executing.has(existing.operation_id)) {
            this.scheduleDenialStop(existing)
          }
          return {
            state: existingRecord?.state === 'prepared' ? 'unknown' as const : (existingRecord?.state ?? 'pending' as const),
            result: { ...clone(existingRecord?.result ?? { status: 'stop_requested' }), coalesced_into_operation_id: existing.operation_id },
          }
        }
      }
      const pause = await this.installPause(request)
      const now = this.now()
      const original: ParticipantControlOperationRecord = { schema_version: 1, request, request_digest: digest(request),
        state: 'pending', result: { status: 'stop_requested' }, created_at: now, updated_at: now }
      await this.saveOperation(original)
      this.scheduleDenialStop(pause)
      return { state: 'pending' as const, result: clone(original.result!) }
    })
  }

  /** Reconcile unresolved pause receipts in a resume batch with at most one fleet stop pass. */
  async settlePauseStops(pauses: readonly ParticipantPause[]): Promise<string[]> {
    const { unresolved, candidates } = await this.locked(async () => {
      const state = await this.loadState()
      const active = new Map(state.pauses.map(pause => [pause.operation_id, pause]))
      const unresolvedIds: string[] = []
      const batch: Array<{ pause: ParticipantPause; record: ParticipantControlOperationRecord }> = []
      for (const pause of pauses) {
        const record = await this.readOperation(pause.operation_id)
        if (!record) { unresolvedIds.push(pause.operation_id); continue }
        if (record.state === 'completed') continue
        const currentPause = active.get(pause.operation_id) ?? pause
        const quota = currentPause.reason === 'quota'
        if (this.executing.has(pause.operation_id) || this.settlingPauseStops.has(pause.operation_id)
          || (quota && this.reconcilingQuotaStops.has(pause.operation_id))) {
          unresolvedIds.push(pause.operation_id)
          continue
        }
        batch.push({ pause: clone(currentPause), record: clone(record) })
      }
      if (batch.length > 1) {
        for (const entry of batch) {
          this.settlingPauseStops.add(entry.pause.operation_id)
          if (entry.pause.reason === 'quota') this.reconcilingQuotaStops.add(entry.pause.operation_id)
        }
      }
      return { unresolved: unresolvedIds, candidates: batch }
    })
    if (candidates.length === 0) return unresolved
    if (candidates.length === 1) {
      const only = candidates[0]!
      const readback = await this.execute({ operation_id: randomUUID(), operation: 'operation',
        binding: clone(this.options.binding), input: { operation_id: only.pause.operation_id } })
      if (readback.status !== 'found' || (readback.operation as ParticipantControlOperationRecord).state !== 'completed') {
        unresolved.push(only.pause.operation_id)
      }
      return unresolved
    }
    try {
      // Pick a non-quota pause as leader whenever present so a deliberate
      // operator/maintenance stop is never downgraded to usage_limited.
      const leader = candidates.find(entry => entry.pause.reason !== 'quota') ?? candidates[0]!
      await this.writer
      let stop: ParticipantControlEffect
      try { stop = await this.options.owners.stop(clone(leader.pause)) }
      catch { return [...unresolved, ...candidates.map(entry => entry.pause.operation_id)] }
      if (stop.state !== 'completed' || (leader.pause.reason === 'quota' && !verifiedQuotaStop(stop))) {
        return [...unresolved, ...candidates.map(entry => entry.pause.operation_id)]
      }
      const stillUnresolved = await this.locked(async () => {
        const failed: string[] = []
        const stopDigest = digest(stop.result)
        const ordered = [leader, ...candidates.filter(entry => entry !== leader)]
        for (const entry of ordered) {
          const current = await this.readOperation(entry.pause.operation_id)
          if (!current) { failed.push(entry.pause.operation_id); continue }
          if (current.state === 'completed') continue
          if (current.request_digest !== entry.record.request_digest || this.executing.has(entry.pause.operation_id)) {
            failed.push(entry.pause.operation_id)
            continue
          }
          const shared_pause_stop = {
            leader_operation_id: leader.pause.operation_id,
            original_request_digest: current.request_digest,
            performing_release_sha: this.options.binding.release_sha,
            owner_result_sha256: stopDigest,
          }
          await this.saveOperation({
            ...current,
            ...(current.result ? { original_result: current.original_result ?? clone(current.result) } : {}),
            state: 'completed',
            result: entry === leader
              ? { ...clone(stop.result), shared_pause_stop }
              : { status: stop.result.status ?? 'stopped', shared_pause_stop },
            updated_at: this.now(),
          })
        }
        return failed
      })
      return [...unresolved, ...stillUnresolved]
    } finally {
      for (const entry of candidates) {
        this.settlingPauseStops.delete(entry.pause.operation_id)
        if (entry.pause.reason === 'quota') this.reconcilingQuotaStops.delete(entry.pause.operation_id)
      }
    }
  }

  private queueQuotaParking<T>(action: () => Promise<T>): Promise<T> {
    const work = this.quotaParking.then(action)
    this.quotaParking = work.then(() => undefined, () => undefined)
    return work
  }

  /** Called under the control lock after both the hold and exact original are durable.
   * One Host instance has one Mission, release, workspace and selected account home. */
  private scheduleDenialStop(pause: ParticipantPause): void {
    const account = pause.native_account_id ?? null
    this.reconcilingQuotaStops.add(pause.operation_id)
    const existing = this.newDenials.get(account)
    if (existing) {
      existing.push(pause)
      return
    }
    const group = [pause]
    this.newDenials.set(account, group)
    void this.queueQuotaParking(async () => {
      try {
        // The native denial callback can still own its participant lock.
        await new Promise<void>(resolve => setImmediate(resolve))
        await this.writer
        let stop: ParticipantControlEffect
        try { stop = await this.options.owners.stop(clone(pause)) }
        catch { stop = { state: 'unknown', result: { reason: 'owner_outcome_unknown', original_operation_id: pause.operation_id } } }
        await this.locked(async () => {
          this.newDenials.delete(account)
          const state = await this.loadState()
          const active = new Map(state.pauses.map(hold => [hold.operation_id, hold]))
          const verified = verifiedQuotaStop(stop)
          const ownerDigest = group.length > 1 ? digest(stop.result) : undefined
          // The leader hold fenced the whole Mission throughout parking. Concurrent
          // same-account denials may share that closure, each with its own receipt.
          // Persist the actual owner result before publishing any references to it.
          for (const member of group) {
            const original = this.pending!.get(member.operation_id)
            if (!original || original.request_digest !== digest(member.original_request)
              || canonical(active.get(member.operation_id) ?? null) !== canonical(member)) return
            let outcome = stop
            if (member !== pause) {
              const shared_quota_stop = { leader_operation_id: pause.operation_id, original_request_digest: original.request_digest,
                denial_observation_id: pause.observation_id, performing_release_sha: this.options.binding.release_sha,
                owner_result_sha256: ownerDigest }
              outcome = verified ? { state: 'completed', result: { status: stop.result.status, shared_quota_stop } }
                : { state: 'pending', result: { status: 'pending', reason: 'shared_quota_stop_unresolved', shared_quota_stop } }
            }
            await this.saveOperation({ ...original, ...outcome, updated_at: this.now() })
          }
        })
      } finally {
        if (this.newDenials.get(account) === group) this.newDenials.delete(account)
        for (const member of group) this.reconcilingQuotaStops.delete(member.operation_id)
      }
    }).catch(() => { /* Durable holds and the original stop requests survive a receipt failure. */ })
  }

  /** Originals already held when one whole-Mission stop begins may share its evidence.
   * The native owner receives only the leader's actual pause ID. */
  private async settleQuotaStops(eligible: readonly ParticipantPause[], observation: ParticipantCapacityObservation): Promise<boolean> {
    if (eligible.length < 2) return true
    const groups = await this.locked(async () => {
      const state = await this.loadState()
      const active = new Map(state.pauses.map(pause => [pause.operation_id, pause]))
      const byBinding = new Map<string, ParticipantPause[]>()
      for (const pause of eligible) {
        const id = pause.operation_id, request = pause.original_request
        const original = this.pending!.get(id)
        if (!request || !original || original.request_digest !== digest(request)
          || !active.has(id) || canonical(active.get(id)) !== canonical(pause)
          || this.executing.has(id) || this.reconcilingQuotaStops.has(id)) continue
        const evidence = request.input.evidence as Partial<ParticipantCapacityObservation> | undefined
        if (request.operation !== 'pause' || request.operation_id !== id || request.input.reason !== 'quota'
          || request.input.detail !== pause.detail || request.binding.mission_id !== this.options.binding.mission_id
          || request.binding.workspace_root !== this.options.binding.workspace_root || !request.binding.release_sha
          || evidence?.availability !== 'unavailable' || !evidence.fresh || evidence.account_binding !== observation.account_binding
          || evidence.observed_at !== pause.observed_at || evidence.observation_id !== pause.observation_id
          || (evidence.native_account_id ?? null) !== (pause.native_account_id ?? null)
          || (evidence.reset_at ?? null) !== pause.reset_at) continue
        const key = canonical([request.binding, pause.native_account_id ?? null])
        const group = byBinding.get(key)
        if (group) group.push(pause)
        else byBinding.set(key, [pause])
      }
      const work = [...byBinding.values()].filter(group => group.length > 1)
      for (const group of work) for (const pause of group) this.reconcilingQuotaStops.add(pause.operation_id)
      return work
    })
    try {
      for (const group of groups) {
        const leader = group[0]!
        await this.writer
        if (!this.canReleaseAdmission()) return false
        // Owner stop can read the control ledger. Never invoke it under the control lock.
        let stop: ParticipantControlEffect
        try { stop = await this.options.owners.stop(clone(leader)) }
        catch { return false }
        if (!verifiedQuotaStop(stop)) return false
        const published = await this.locked(async () => {
          const state = await this.loadState()
          if (!this.canReleaseAdmission()) return false
          const active = new Map(state.pauses.map(pause => [pause.operation_id, pause]))
          const stopDigest = digest(stop.result)
          // Publish the actual leader evidence before any dependent receipt.
          for (const pause of group) {
            const id = pause.operation_id, original = this.pending!.get(id)
            if (!this.canReleaseAdmission() || !active.has(id) || canonical(active.get(id)) !== canonical(pause) || !original
              || original.request_digest !== digest(pause.original_request) || this.executing.has(id)) return false
            const shared_quota_stop = { leader_operation_id: leader.operation_id, original_request_digest: original.request_digest,
              capacity_observation_id: observation.observation_id, performing_release_sha: this.options.binding.release_sha,
              owner_result_sha256: stopDigest }
            await this.saveOperation({ ...original, ...(original.result ? { original_result: original.original_result ?? original.result } : {}),
              state: 'completed', result: { ...(id === leader.operation_id ? stop.result : { status: stop.result.status }), shared_quota_stop },
              updated_at: this.now() })
          }
          return true
        })
        if (!published) return false
      }
      return true
    } finally {
      for (const group of groups) for (const pause of group) this.reconcilingQuotaStops.delete(pause.operation_id)
    }
  }

  async checkCapacity(): Promise<CapacityCheck> {
    if (this.capacityCheck) return clone(await this.capacityCheck)
    const check = this.checkCurrentCapacity()
    this.capacityCheck = check
    try { return await check }
    finally { this.capacityCheck = null }
  }

  private async checkCurrentCapacity(): Promise<CapacityCheck> {
    const observation = await this.options.owners.readCapacity()
    timestamp(observation.observed_at)
    string(observation.observation_id)
    if (observation.account_binding !== this.options.accountBinding) throw new Error('participant_control_account_changed')
    const eligible = await this.locked(async () => (await this.loadState()).pauses.filter((pause) => pause.reason === 'quota'
      && observation.fresh && observation.availability === 'available'
      && pause.account_binding === observation.account_binding && pause.observation_id !== observation.observation_id
      && pause.observed_at !== null && Date.parse(observation.observed_at) > Date.parse(pause.observed_at)).map(clone))
    if (eligible.some(pause => pause.native_account_id && pause.native_account_id !== observation.native_account_id)) {
      throw new Error('participant_control_native_account_changed')
    }
    if (!eligible.length) return { observation: clone(observation), cleared_pause_operation_ids: [] }
    if (!await this.locked(async () => this.canReleaseAdmission())) return {
      observation: clone(observation), cleared_pause_operation_ids: [], state: 'pending', reason: 'participant_control_admission_closed',
    }
    // A fresh capacity observation does not settle an outstanding old cancellation.
    if (!await this.queueQuotaParking(() => this.settleQuotaStops(eligible, observation))) return {
      observation: clone(observation), cleared_pause_operation_ids: [], state: 'pending',
      reason: this.canReleaseAdmission() ? 'quota_stop_unresolved' : 'participant_control_admission_closed',
    }
    // This final owner check concerns surviving execution; independent deliberate
    // restrictions are still retained below and cannot be released by this path.
    const readiness = await this.options.owners.prepareResume({
      operation_id: `capacity-return:${observation.observation_id}`, operation: 'resume', binding: clone(this.options.binding),
      input: { pause_operation_ids: eligible.map((pause) => pause.operation_id) },
    }, clone(eligible))
    if (!readiness.ready) return { observation: clone(observation), cleared_pause_operation_ids: [] }
    const cleared = await this.locked(async () => {
      const state = await this.loadState()
      if (!this.canReleaseAdmission()) return null
      const quota = state.pauses.filter((pause) => eligible.some((prior) => canonical(prior) === canonical(pause)))
      if (!quota.length) return []
      const ids = quota.map((pause) => pause.operation_id)
      await this.saveState(state.pauses.filter((pause) => !ids.includes(pause.operation_id)))
      return ids
    })
    if (cleared === null) return { observation: clone(observation), cleared_pause_operation_ids: [], state: 'pending', reason: 'participant_control_admission_closed' }
    return { observation: clone(observation), cleared_pause_operation_ids: cleared }
  }

  async close(): Promise<void> {
    await this.serial
    await Promise.allSettled(this.executing.values())
    // A physical stop can itself report another native denial before it exits.
    let parking: Promise<void>
    do { parking = this.quotaParking; await parking } while (parking !== this.quotaParking)
    while (this.writer) await this.writer
    await this.serial
  }
}

export interface ParticipantControlServerOptions {
  socketPath: string
  /** The caller must actually hold the existing exclusive Mission Host runtime lock. */
  exclusiveRuntimeLockHeld: boolean
  control: ParticipantControl
  /** Transport memory bound for small control records, not a worker or research limit. */
  maxRequestBytes?: number
}

/** Operator-only local route. It is never mounted into a participant sandbox. */
export class ParticipantControlServer {
  private server: net.Server | null = null
  private socketIdentity: { dev: number; ino: number } | null = null
  private readonly sockets = new Set<net.Socket>()
  constructor(readonly options: ParticipantControlServerOptions) {}

  async start(): Promise<void> {
    if (process.platform === 'win32') throw new Error('participant_control_requires_unix_socket')
    if (!this.options.exclusiveRuntimeLockHeld || !path.isAbsolute(this.options.socketPath)) throw new Error('participant_control_owner_lock_required')
    // Linux pathname sockets have 108 bytes including the trailing NUL. libuv
    // can truncate an oversized pathname, accidentally colliding with a parent
    // directory instead of reporting the intended path as too long.
    if (process.platform === 'linux' && Buffer.byteLength(this.options.socketPath, 'utf8') >= 108) throw new Error('participant_control_socket_path_too_long')
    if (this.server) throw new Error('participant_control_already_started')
    await this.options.control.snapshot()
    const directory = path.dirname(this.options.socketPath)
    const controlDirectory = path.resolve(this.options.control.options.directory)
    if (![controlDirectory, path.dirname(controlDirectory)].includes(path.resolve(directory))) throw new Error('participant_control_socket_directory_mismatch')
    const directoryStat = await fs.promises.lstat(directory)
    if (!directoryStat.isDirectory() || directoryStat.isSymbolicLink() || (directoryStat.mode & 0o077) !== 0
      || (process.geteuid && directoryStat.uid !== process.geteuid())) throw new Error('participant_control_socket_directory_not_private')
    let old: fs.Stats | null = null
    try { old = await fs.promises.lstat(this.options.socketPath) }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    if (old) {
      if (!old.isSocket() || (old.mode & 0o077) !== 0 || (process.geteuid && old.uid !== process.geteuid())) throw new Error('participant_control_existing_socket_invalid')
      const absent = await new Promise<boolean>((resolve) => {
        const socket = net.createConnection(this.options.socketPath)
        socket.once('connect', () => { socket.destroy(); resolve(false) })
        socket.once('error', (error: NodeJS.ErrnoException) => { socket.destroy(); resolve(error.code === 'ECONNREFUSED') })
      })
      if (!absent) throw new Error('participant_control_existing_listener')
      const current = await fs.promises.lstat(this.options.socketPath)
      if (current.dev !== old.dev || current.ino !== old.ino || !current.isSocket()) throw new Error('participant_control_socket_changed')
      await fs.promises.unlink(this.options.socketPath)
    }
    const maximum = this.options.maxRequestBytes ?? 256 * 1024
    if (!Number.isSafeInteger(maximum) || maximum <= 0) throw new Error('participant_control_frame_limit_invalid')
    const server = net.createServer((socket) => {
      this.sockets.add(socket)
      socket.once('close', () => this.sockets.delete(socket))
      socket.on('error', () => undefined)
      // Only incomplete operator frames time out; accepted owner work has no socket deadline.
      socket.setTimeout(30_000, () => socket.destroy())
      let received = Buffer.alloc(0)
      let handling = false
      socket.on('data', (chunk: Buffer) => {
        if (handling) return
        if (received.length + chunk.length > maximum) {
          handling = true
          socket.end(JSON.stringify({ error: 'participant_control_request_too_large' }) + '\n')
          return
        }
        received = Buffer.concat([received, chunk])
        const newline = received.indexOf(10)
        if (newline < 0) return
        handling = true
        socket.setTimeout(0)
        if (received.subarray(newline + 1).toString('utf8').trim() !== '') {
          socket.end(JSON.stringify({ error: 'participant_control_one_request_required' }) + '\n')
          return
        }
        void (async () => {
          try {
            const response = await this.options.control.execute(JSON.parse(received.subarray(0, newline).toString('utf8')))
            socket.end(JSON.stringify({ result: response }) + '\n')
          } catch (error) {
            const code = error instanceof Error && /^participant_[a-z_]+$/.test(error.message) ? error.message : 'participant_control_request_failed'
            socket.end(JSON.stringify({ error: code }) + '\n')
          }
        })()
      })
    })
    try {
      await new Promise<void>((resolve, reject) => {
        server.once('error', reject)
        server.listen(this.options.socketPath, () => { server.removeListener('error', reject); resolve() })
      })
      await fs.promises.chmod(this.options.socketPath, 0o600)
      const stat = await fs.promises.lstat(this.options.socketPath)
      if (!stat.isSocket() || (stat.mode & 0o077) !== 0) throw new Error('participant_control_socket_not_private')
      this.socketIdentity = { dev: stat.dev, ino: stat.ino }
      this.server = server
    } catch (error) {
      server.close()
      throw error
    }
  }

  async close(): Promise<void> {
    const server = this.server
    this.server = null
    // Disconnecting an operator never cancels the recorded owner operation.
    for (const socket of this.sockets) socket.destroy()
    if (server) await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()))
    await this.options.control.close()
    if (this.socketIdentity) {
      let stat: fs.Stats | null = null
      try { stat = await fs.promises.lstat(this.options.socketPath) }
      catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
      if (stat && stat.isSocket() && stat.dev === this.socketIdentity.dev && stat.ino === this.socketIdentity.ino) await fs.promises.unlink(this.options.socketPath)
      this.socketIdentity = null
    }
  }
}
