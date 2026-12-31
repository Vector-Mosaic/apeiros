import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import type { JsonObject, OrganizationOperationRequest, ParticipantBinding } from './mission-bridge.js'

const SCHEMA = 'workstation_control.rh_participant_direction_custody.v1'
const INDEX_SCHEMA = 'workstation_control.rh_participant_pending_directions.v1'

type Admission = {
  schema_version: typeof SCHEMA
  mission_id: string
  operation_id: string
  binding: ParticipantBinding | null
  request: OrganizationOperationRequest
  request_digest: string
  admitted_at: string
}
type Commitment = {
  schema_version: typeof SCHEMA
  mission_id: string
  operation_id: string
  request_digest: string
  result_digest: string
  original_result: JsonObject
  committed_at: string
}
export interface ParticipantDirectionPlan {
  preflight: JsonObject
  execution_ids: string[]
}
type Planning = {
  schema_version: typeof SCHEMA
  mission_id: string
  operation_id: string
  request_digest: string
  plan: ParticipantDirectionPlan
  plan_digest: string
  planned_at: string
}
type Settlement = {
  schema_version: typeof SCHEMA
  mission_id: string
  operation_id: string
  request_digest: string
  state: 'applied' | 'not_committed'
  evidence: JsonObject
  settled_at: string
}

/** Host custody, not a second source of scientific or native authority. */
export interface ParticipantDirectionRecord extends Admission {
  state: 'admitted' | 'committed' | 'applied' | 'not_committed'
  plan: ParticipantDirectionPlan | null
  planned_at: string | null
  original_result: JsonObject | null
  committed_at: string | null
  application: JsonObject | null
  settled_at: string | null
}

function text(value: unknown): string {
  if (typeof value !== 'string' || value.length === 0 || value.trim() !== value || value.includes('\0')) {
    throw new Error('participant_direction_identity_invalid')
  }
  return value
}
function object(value: unknown): JsonObject {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error('participant_direction_object_required')
  return value as JsonObject
}
function canonical(value: unknown): string {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return JSON.stringify(value)
  if (typeof value === 'number' && Number.isFinite(value)) return JSON.stringify(value)
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`
  if (value !== null && typeof value === 'object' && [Object.prototype, null].includes(Object.getPrototypeOf(value))) {
    return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${canonical((value as JsonObject)[key])}`).join(',')}}`
  }
  throw new Error('participant_direction_json_required')
}
function digest(value: unknown): string { return createHash('sha256').update(canonical(value)).digest('hex') }
function copy<T>(value: T): T { return JSON.parse(canonical(value)) as T }
// Core validates the selectors and the ownership change. Custody must never
// let an unbound command carry an instruction edit or impersonate an agent.
const assignmentInputs = ['assignment_id', 'expected_revision', 'expected_payload_digest', 'obligations', 'shared_work', 'reason']
function hostInputs(input: JsonObject, keys: string[]): void {
  if (Object.keys(input).length !== keys.length || !keys.every(key => Object.hasOwn(input, key))) {
    throw new Error('participant_direction_host_input_invalid')
  }
}
function binding(value: unknown, command: OrganizationOperationRequest): ParticipantBinding | null {
  const host = command.operation === 'balance_supervision' || command.operation === 'provision_supervisor'
  if ((value === null) !== host) throw new Error('participant_direction_binding_invalid')
  if (value === null) {
    const input = command.input
    if (command.operation === 'provision_supervisor') {
      hostInputs(input, ['responsibility_id', 'participant_id', 'launch_id'])
    } else {
      const { additional_assignments: additional, ...primary } = input
      hostInputs(primary, [...assignmentInputs, 'source_responsibility_id', 'expected_source_revision', 'expected_source_payload_digest',
        'destination_responsibility_id', 'expected_destination_revision', 'expected_destination_payload_digest'])
      if (additional !== undefined) {
        if (!Array.isArray(additional) || !additional.length) throw new Error('participant_direction_host_input_invalid')
        for (const member of additional) hostInputs(object(member), assignmentInputs)
      }
    }
    return null
  }
  const actual = object(value)
  if (Object.keys(actual).sort().join(',') !== 'executionId,nativeThreadId,participantId') throw new Error('participant_direction_binding_invalid')
  return { participantId: text(actual.participantId), executionId: text(actual.executionId), nativeThreadId: text(actual.nativeThreadId) }
}
function request(value: OrganizationOperationRequest): OrganizationOperationRequest {
  const actual = object(value)
  if (Object.keys(actual).sort().join(',') !== 'input,operation,operation_id') throw new Error('participant_direction_request_invalid')
  return { operation_id: text(value.operation_id), operation: text(value.operation), input: copy(object(value.input)) }
}
function plan(value: ParticipantDirectionPlan): ParticipantDirectionPlan {
  const actual = object(value)
  if (Object.keys(actual).sort().join(',') !== 'execution_ids,preflight' || !Array.isArray(actual.execution_ids)) {
    throw new Error('participant_direction_plan_invalid')
  }
  const ids = actual.execution_ids.map(text)
  if (new Set(ids).size !== ids.length) throw new Error('participant_direction_plan_duplicate_execution')
  return { preflight: copy(object(actual.preflight)), execution_ids: ids }
}
function checkPlan(original: Admission, value: ParticipantDirectionPlan): void {
  if (original.binding !== null) return
  const targets = value.preflight.affected_targets
  if (value.execution_ids.length !== 0 || !Array.isArray(targets) || targets.length !== 0) {
    throw new Error('participant_direction_host_native_target')
  }
  // The complete proposal may retain the existing assignment instructions.
  // It is evidence, never a source of new runtime policy or native targets.
  if (Object.hasOwn(value.preflight, 'owner_result')) {
    const owner = object(value.preflight.owner_result)
    if (owner.operation_id !== original.operation_id || owner.operation !== original.request.operation) {
      throw new Error('participant_direction_host_plan_mismatch')
    }
  }
}
function checkCommitment(original: Admission, value: ParticipantDirectionPlan | null, result: JsonObject): void {
  if (original.binding === null && (value === null || result.operation !== original.request.operation || result.status !== 'completed')) {
    throw new Error('participant_direction_host_commitment_mismatch')
  }
}
function checkApplication(original: Admission, evidence: JsonObject): void {
  if (original.binding === null && (!Array.isArray(evidence.dispositions) || evidence.dispositions.length !== 0)) {
    throw new Error('participant_direction_host_native_target')
  }
}
function timestamp(value: unknown): string {
  const actual = text(value)
  if (!Number.isFinite(Date.parse(actual))) throw new Error('participant_direction_timestamp_invalid')
  return actual
}
function privateStat(stat: fs.Stats, directory = false): void {
  if (stat.isSymbolicLink() || (directory ? !stat.isDirectory() : !stat.isFile() || stat.nlink !== 1)
      || (process.platform !== 'win32' && ((stat.mode & 0o077) !== 0 || (process.geteuid && stat.uid !== process.geteuid())))) {
    throw new Error('participant_direction_custody_not_private')
  }
}
async function syncDirectory(directory: string): Promise<void> {
  if (process.platform === 'win32') return
  const file = await fs.promises.open(directory, fs.constants.O_RDONLY)
  try { await file.sync() } finally { await file.close() }
}

/**
 * One Host holds the existing exclusive runtime lease for this directory.
 *
 * admit returns only after both the immutable original request and its pending
 * reference are durable. planned retains the actual preflight and affected
 * execution identities before the Host fences them and invokes Core. That
 * record is not authorization, and recovery does not regenerate it from newer
 * heads. committed records Core's exact original result; it does not apply a
 * native fence or deliver input.
 * markApplied is called only after the actual affected execution dispositions
 * and necessary attributed arrivals are established by their competent owners.
 * It never asserts comprehension, scientific reconciliation or atomicity across
 * the Core and native effects. No method here retries an external operation.
 */
export class ParticipantDirectionCustody {
  private serial: Promise<void> = Promise.resolve()
  private index: Set<string> | null = null
  private directoryReady = false

  constructor(readonly directory: string, readonly missionId: string, private readonly now: () => Date = () => new Date()) {
    if (!path.isAbsolute(directory)) throw new Error('participant_direction_directory_must_be_absolute')
    text(missionId)
  }

  private locked<T>(action: () => Promise<T>): Promise<T> {
    const result = this.serial.then(action)
    this.serial = result.then(() => undefined, () => undefined)
    return result
  }

  private async prepare(): Promise<void> {
    if (this.directoryReady) return
    await fs.promises.mkdir(this.directory, { recursive: true, mode: 0o700 })
    privateStat(await fs.promises.lstat(this.directory), true)
    let parent = path.dirname(this.directory)
    while (true) {
      const stat = await fs.promises.lstat(parent)
      if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('participant_direction_parent_changed')
      const next = path.dirname(parent)
      if (next === parent) break
      parent = next
    }
    await fs.promises.mkdir(path.join(this.directory, 'records'), { mode: 0o700 }).catch(error => {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
    })
    privateStat(await fs.promises.lstat(path.join(this.directory, 'records')), true)
    await syncDirectory(this.directory)
    this.directoryReady = true
  }

  private recordPath(id: string, kind: 'admission' | 'planning' | 'commitment' | 'settlement'): string {
    return path.join(this.directory, 'records', `${digest(text(id))}.${kind}.json`)
  }

  private async readJSON(filename: string): Promise<JsonObject | null> {
    await this.prepare()
    let file: fs.promises.FileHandle
    try { file = await fs.promises.open(filename, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0)) }
    catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null; throw error }
    try {
      privateStat(await file.stat())
      return object(JSON.parse(await file.readFile('utf8')))
    } finally { await file.close() }
  }

  private async publish(filename: string, value: unknown, immutable: boolean): Promise<void> {
    await this.prepare()
    const bytes = canonical(value)
    const prior = await this.readJSON(filename)
    if (prior !== null && immutable) {
      if (canonical(prior) !== bytes) throw new Error('participant_direction_original_record_changed')
      return
    }
    const temporary = `${filename}.${randomUUID()}.tmp`
    const file = await fs.promises.open(temporary, 'wx', 0o600)
    try { await file.writeFile(bytes, 'utf8'); await file.sync() } finally { await file.close() }
    try {
      await fs.promises.rename(temporary, filename)
      await syncDirectory(path.dirname(filename))
    } finally {
      await fs.promises.unlink(temporary).catch(error => { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error })
    }
  }

  private async pendingIndex(): Promise<Set<string>> {
    if (this.index !== null) return this.index
    const value = await this.readJSON(path.join(this.directory, 'pending.json'))
    if (value === null) return (this.index = new Set())
    if (value.schema_version !== INDEX_SCHEMA || value.mission_id !== this.missionId || !Array.isArray(value.operation_ids)) {
      throw new Error('participant_direction_pending_index_invalid')
    }
    const ids = value.operation_ids.map(text)
    if (new Set(ids).size !== ids.length) throw new Error('participant_direction_pending_index_duplicate')
    return (this.index = new Set(ids))
  }

  private async saveIndex(next: Set<string>): Promise<void> {
    try {
      await this.publish(path.join(this.directory, 'pending.json'), {
        schema_version: INDEX_SCHEMA, mission_id: this.missionId, operation_ids: [...next].sort(),
      }, false)
      this.index = next
    } catch (error) {
      // Replacement may have succeeded before a directory-sync error. Re-read
      // the actual index before another mutation; never overwrite from a stale cache.
      this.index = null
      throw error
    }
  }

  private async admission(id: string): Promise<Admission> {
    const value = await this.readJSON(this.recordPath(id, 'admission'))
    if (value === null) throw Object.assign(new Error('participant_direction_original_missing'), { code: 'ENOENT' })
    if (value.schema_version !== SCHEMA || value.mission_id !== this.missionId || value.operation_id !== id) {
      throw new Error('participant_direction_original_identity_changed')
    }
    const actualRequest = request(value.request as OrganizationOperationRequest)
    const actualBinding = binding(value.binding, actualRequest)
    if (actualRequest.operation_id !== id || value.request_digest !== digest({ request: actualRequest, binding: actualBinding })) {
      throw new Error('participant_direction_original_digest_changed')
    }
    return { schema_version: SCHEMA, mission_id: this.missionId, operation_id: id, binding: actualBinding,
      request: actualRequest, request_digest: text(value.request_digest), admitted_at: timestamp(value.admitted_at) }
  }

  private async record(id: string): Promise<ParticipantDirectionRecord> {
    const original = await this.admission(id)
    const planning = await this.readJSON(this.recordPath(id, 'planning'))
    const commitment = await this.readJSON(this.recordPath(id, 'commitment'))
    const settlement = await this.readJSON(this.recordPath(id, 'settlement'))
    for (const value of [planning, commitment, settlement]) {
      if (value !== null && (value.schema_version !== SCHEMA || value.mission_id !== this.missionId
          || value.operation_id !== id || value.request_digest !== original.request_digest)) {
        throw new Error('participant_direction_outcome_binding_changed')
      }
    }
    const originalPlan = planning === null ? null : plan(planning.plan as ParticipantDirectionPlan)
    if (originalPlan !== null) checkPlan(original, originalPlan)
    if (planning && planning.plan_digest !== digest(originalPlan)) throw new Error('participant_direction_original_plan_changed')
    const result = commitment === null ? null : object(commitment.original_result)
    if (result !== null) checkCommitment(original, originalPlan, result)
    if (commitment && (result?.operation_id !== id || commitment.result_digest !== digest(result))) {
      throw new Error('participant_direction_commitment_changed')
    }
    if (settlement && (!['applied', 'not_committed'].includes(String(settlement.state))
        || (settlement.state === 'applied' && commitment === null)
        || (settlement.state === 'not_committed' && commitment !== null))) {
      throw new Error('participant_direction_settlement_inconsistent')
    }
    if (settlement?.state === 'applied') checkApplication(original, object(settlement.evidence))
    return { ...original,
      state: settlement ? settlement.state as 'applied' | 'not_committed' : commitment ? 'committed' : 'admitted',
      plan: originalPlan,
      planned_at: planning === null ? null : timestamp(planning.planned_at),
      original_result: result,
      committed_at: commitment === null ? null : timestamp(commitment.committed_at),
      application: settlement === null ? null : object(settlement.evidence),
      settled_at: settlement === null ? null : timestamp(settlement.settled_at),
    }
  }

  async admit(value: OrganizationOperationRequest, author: ParticipantBinding | null): Promise<ParticipantDirectionRecord> {
    const actualRequest = request(value)
    const actualBinding = binding(author, actualRequest)
    const id = actualRequest.operation_id
    const requestDigest = digest({ request: actualRequest, binding: actualBinding })
    return this.locked(async () => {
      const old = await this.readJSON(this.recordPath(id, 'admission'))
      if (old === null) {
        await this.publish(this.recordPath(id, 'admission'), { schema_version: SCHEMA, mission_id: this.missionId,
          operation_id: id, request: actualRequest, binding: actualBinding, request_digest: requestDigest,
          admitted_at: this.now().toISOString() } satisfies Admission, true)
      }
      const retained = await this.record(id)
      if (retained.request_digest !== requestDigest) throw new Error('participant_direction_operation_id_reused')
      if (retained.state === 'admitted' || retained.state === 'committed') {
        const current = await this.pendingIndex()
        if (!current.has(id)) await this.saveIndex(new Set([...current, id]))
      }
      return copy(retained)
    })
  }

  /** Preserve actual original planning before any fence; this supplies no authority. */
  async planned(operationId: string, originalPlan: ParticipantDirectionPlan): Promise<ParticipantDirectionRecord> {
    const id = text(operationId)
    const actual = plan(originalPlan)
    return this.locked(async () => {
      const retained = await this.record(id)
      checkPlan(retained, actual)
      if (retained.plan !== null) {
        if (canonical(retained.plan) !== canonical(actual)) throw new Error('participant_direction_original_plan_changed')
        return copy(retained)
      }
      if (retained.state !== 'admitted') throw new Error('participant_direction_plan_cannot_follow_outcome')
      await this.publish(this.recordPath(id, 'planning'), { schema_version: SCHEMA, mission_id: this.missionId,
        operation_id: id, request_digest: retained.request_digest, plan: actual, plan_digest: digest(actual),
        planned_at: this.now().toISOString() } satisfies Planning, true)
      return copy(await this.record(id))
    })
  }

  async committed(operationId: string, exactOriginalResult: JsonObject): Promise<ParticipantDirectionRecord> {
    const id = text(operationId)
    const result = copy(object(exactOriginalResult))
    if (result.operation_id !== id) throw new Error('participant_direction_commitment_identity_mismatch')
    return this.locked(async () => {
      const retained = await this.record(id)
      checkCommitment(retained, retained.plan, result)
      if (retained.state === 'not_committed') throw new Error('participant_direction_noncommit_already_established')
      if (retained.original_result !== null) {
        if (canonical(retained.original_result) !== canonical(result)) throw new Error('participant_direction_original_result_changed')
        return copy(retained)
      }
      await this.publish(this.recordPath(id, 'commitment'), { schema_version: SCHEMA, mission_id: this.missionId,
        operation_id: id, request_digest: retained.request_digest, result_digest: digest(result),
        original_result: result, committed_at: this.now().toISOString() } satisfies Commitment, true)
      return copy(await this.record(id))
    })
  }

  /** The caller supplies actual owner evidence; queued delivery is not application. */
  async markApplied(operationId: string, evidence: JsonObject & { dispositions: JsonObject[] }): Promise<ParticipantDirectionRecord> {
    if (!Array.isArray(evidence.dispositions) || evidence.dispositions.some(value => value === null || typeof value !== 'object' || Array.isArray(value))) {
      throw new Error('participant_direction_application_dispositions_required')
    }
    return this.settle(text(operationId), 'applied', copy(evidence))
  }

  /** Absence of a reply is insufficient; only the original owner can establish this. */
  async markNotCommitted(operationId: string, positiveOwnerEvidence: JsonObject): Promise<ParticipantDirectionRecord> {
    const id = text(operationId)
    if (positiveOwnerEvidence.noncommit_established !== true || positiveOwnerEvidence.operation_id !== id) {
      throw new Error('participant_direction_positive_noncommit_required')
    }
    return this.settle(id, 'not_committed', copy(positiveOwnerEvidence))
  }

  private settle(id: string, state: 'applied' | 'not_committed', evidence: JsonObject): Promise<ParticipantDirectionRecord> {
    return this.locked(async () => {
      const retained = await this.record(id)
      if (state === 'applied') checkApplication(retained, evidence)
      if (retained.state === 'applied' || retained.state === 'not_committed') {
        if (retained.state !== state || canonical(retained.application) !== canonical(evidence)) throw new Error('participant_direction_settlement_changed')
      } else {
        if ((state === 'applied') !== (retained.original_result !== null)) throw new Error('participant_direction_settlement_without_original_outcome')
        await this.publish(this.recordPath(id, 'settlement'), { schema_version: SCHEMA, mission_id: this.missionId,
          operation_id: id, request_digest: retained.request_digest, state, evidence,
          settled_at: this.now().toISOString() } satisfies Settlement, true)
      }
      const current = await this.pendingIndex()
      if (current.has(id)) { const next = new Set(current); next.delete(id); await this.saveIndex(next) }
      return copy(await this.record(id))
    })
  }

  async read(operationId: string): Promise<ParticipantDirectionRecord> {
    return this.locked(async () => copy(await this.record(text(operationId))))
  }

  /** Observe original metadata under the stopped runtime lease. No directory creation,
   * index cleanup or publication is part of a stopped inspection. */
  async readStoppedPendingIds(): Promise<string[]> {
    return this.locked(async () => {
      for (let current = this.directory; ; current = path.dirname(current)) {
        const stat = await fs.promises.lstat(current)
        if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('participant_direction_parent_changed')
        if (path.dirname(current) === current) break
      }
      privateStat(await fs.promises.lstat(this.directory), true)
      privateStat(await fs.promises.lstat(path.join(this.directory, 'records')), true)
      this.directoryReady = true
      return [...await this.pendingIndex()].sort()
    })
  }

  /** Enumerates only unresolved admitted work, never all retained direction history. */
  async pending(): Promise<ParticipantDirectionRecord[]> {
    return this.locked(async () => {
      const current = await this.pendingIndex()
      const pending: ParticipantDirectionRecord[] = []
      const next = new Set(current)
      for (const id of current) {
        const retained = await this.record(id)
        if (retained.state === 'applied' || retained.state === 'not_committed') next.delete(id)
        else pending.push(copy(retained))
      }
      // Recover a crash after immutable settlement but before pending-index removal.
      if (next.size !== current.size) await this.saveIndex(next)
      return pending
    })
  }

  async drain(): Promise<void> { await this.serial }
}
