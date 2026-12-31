import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual } from 'node:util'

import { role1ResponsibilityId, validateParticipantRecoveryReference, type ParticipantRecoveryReference } from './participant-state.js'
import type { JsonObject, OrganizationReadRequest } from './mission-bridge.js'
import type { Role1ProofNotice } from './participant-proof-attention.js'
import type { CommandObservation } from './participant-command-feedback.js'
import { timeParticipantStage, type ParticipantTimings } from './participant-timing.js'

export interface ParticipantCaller {
  participantId: string
  executionId: string
  nativeThreadId: string
}

/** Retained receipts only. No live continuation choice is inferred from these records. */
export type HandbackSummary = {
  message_id: string; requested_at: string | null; time_basis: string; recorded_at: string
  handling?: { participant_id: string; text: string; recorded_at: string; carry_forward: boolean }
}

export type ParticipantActiveHelperTurn = Readonly<{ turnId: string; custodyId: string }>
type CommandOpportunity = Readonly<{ turnId: string; custodyId: string; current: () => boolean }>
type CommandConditions = Readonly<{ memory: JsonObject; writer: { waiting: number; oldest_ms: number }; sampledAt: string }>

function commandConditions({ memory, writer, sampledAt }: CommandConditions): string {
  const facts = []
  if (memory.state === 'observed') {
    if (typeof memory.availableBytes === 'number' && Number.isSafeInteger(memory.availableBytes) && memory.availableBytes >= 0) {
      facts.push((memory.availableBytes / 2 ** 30).toFixed(1) + ' GiB available including reclaimable pages')
    }
    if (typeof memory.fullStallPercent10s === 'number' && memory.fullStallPercent10s >= 0 && memory.fullStallPercent10s <= 100) {
      facts.push('full memory stalls ' + memory.fullStallPercent10s + '% over 10s')
    }
  }
  facts.push('writes waiting ' + writer.waiting + (writer.waiting ? ' (oldest ' + writer.oldest_ms + ' ms)' : ''))
  return 'Shared guest sample at ' + sampledAt + ' (' + facts.join(', ') + '). '
}

export type ParticipantTarget = { kind: 'participant' | 'responsibility'; id: string }
/** Only a responsibility holder's execution can receive responsibility-addressed input.
 * An assignment still receives its own participant-addressed correspondence. */
export interface ParticipantInputOpportunity {
  executionId: string
  participantId: string
  responsibilityId: string | null
}
export interface ParticipantDeliveryTarget {
  participantId: string
  executionId: string
  nativeThreadId: string
  /** Current Host restrictions, not the model's assertion that it is ready. */
  acceptsInput: boolean
}

export type ParticipantInputOutcome = {
  state: 'accepted' | 'unavailable' | 'uncertain'
  nativeInputId?: string | null
  turnId?: string | null
  nativeTurnId?: string | null
  deliveryId?: string
  reason?: string | null
}

/** Exact native preparation retained before presentation, not another inbox. */
export type ParticipantPreparedInput = { text: string; locator: Record<string, unknown> }

export interface ParticipantPreparationReconciliation {
  state: 'unavailable'
  reason: 'native_prepare_not_admitted'
  recovery: ParticipantRecoveryReference
}

export type LostPresentation = {
  messageId: string; attemptIndex: number; executionId: string; participantId: string; nativeThreadId: string
  deliveryId: string; expectedAttemptSha256: string
}

export interface ParticipantCommunicationOwners {
  /** Host's monotone Core head. Neither message order nor untrusted text supplies the revision. */
  workRevision?(kind: 'assignment' | 'responsibility', id: string): number | undefined
  /** A recorded Mission pause rules out ordinary input, never original receipt reconciliation. */
  ordinaryInputPaused?(): boolean
  /** Only fresh ordinary presentations. Keep pending mail indexed during an interrupted restart. */
  deferOrdinaryInput?(recipient: ParticipantDeliveryTarget): boolean
  /** Only a fresh Host observation can activate a blocked-researcher notice, including after restart. */
  researchBlockCurrent?(executionId: string, operationId: string, recipient?: ParticipantDeliveryTarget): boolean
  /** Authenticate on every request; past authorship does not restore governing powers. */
  authorize(caller: ParticipantCaller, target: ParticipantTarget, effect: 'communicate' | 'inspect' | 'attention',
    includeFormalCorrespondence?: boolean): Promise<void | { formal_correspondence?: unknown; personal_recipient?: unknown }>
  /** Supplemental scientific evidence for a new holder, read under Host authority. */
  formalOutcomes?: {
    role1ResponsibilityId: string
    read(query: NonNullable<OrganizationReadRequest['correspondence']>): Promise<unknown>
  }
  /** Resolves continuing responsibility afresh; exact participants are never aliased to successors. */
  resolve(target: ParticipantTarget): Promise<ParticipantDeliveryTarget | null>
  present(target: ParticipantDeliveryTarget, input: { deliveryId: string; text: string; requireHeld?: true; activeHelperTurn?: ParticipantActiveHelperTurn;
    requireActiveTurn?: CommandOpportunity },
    retainPrepared: (locator: Record<string, unknown>) => Promise<void>): Promise<ParticipantInputOutcome>
  /** Original evidence establishes accepted input or a known pre-admission rejection.
   * Missing evidence stays uncertain and never permits replay. */
  reconcile(target: ParticipantDeliveryTarget, deliveryId: string, prepared?: ParticipantPreparedInput,
    originalActiveHelperTurn?: ParticipantActiveHelperTurn, commandAdvisory?: boolean): Promise<ParticipantInputOutcome>
}

export function participantCanonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(participantCanonical).join(',') + ']'
  if (value !== null && typeof value === 'object') return '{' + Object.entries(value)
    .sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([key, entry]) => JSON.stringify(key) + ':' + participantCanonical(entry)).join(',') + '}'
  const serialized = JSON.stringify(value)
  if (serialized === undefined || (typeof value === 'number' && !Number.isFinite(value))) throw new Error('participant_non_json_value')
  return serialized
}

export function participantDigest(value: unknown): string {
  return createHash('sha256').update(participantCanonical(value)).digest('hex')
}

export function participantMessageId(author: ParticipantCaller, operationId: string): string {
  return participantDigest({ author, operation_id: operationId })
}

function isObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/** Native correlation IDs are out-of-band. Participant-authored text can never confer owner provenance. */
function nativeCommunicationDeliveryId(message: ParticipantCommunication, executionId: string, presentation: string): string {
  const id = participantDigest({ message_id: message.message_id, execution_id: executionId })
  if ('owner' in message.author && !message.held_author) {
    if (message.author.owner !== 'mission_organization') return id
    return `org-notice:${id}:${createHash('sha1').update(presentation).digest('hex')}`
  }
  // The Host selects the kind from the original communication record. The digest
  // lets a request projection detect clipping or other changes to its exact text.
  const kind = message.held_author ? 'stopped-scientific-call' : 'participant-mail'
  return `${kind}:${id}:${createHash('sha256').update(presentation).digest('hex')}`
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('participant_request_invalid')
  return value as Record<string, unknown>
}

function text(value: unknown): string {
  if (typeof value !== 'string' || value.trim().length === 0 || value.includes('\0')) throw new Error('participant_request_invalid')
  return value
}

function exactKeys(value: Record<string, unknown>, allowed: readonly string[], required: readonly string[]): void {
  if (Object.keys(value).some((key) => !allowed.includes(key)) || required.some((key) => !(key in value))) throw new Error('participant_request_invalid')
}

function target(value: unknown): ParticipantTarget {
  const v = record(value)
  exactKeys(v, ['kind', 'id'], ['kind', 'id'])
  if (v.kind !== 'participant' && v.kind !== 'responsibility') throw new Error('participant_target_invalid')
  return { kind: v.kind, id: text(v.id) }
}

/** A send-shape refusal can be issued only before authorizing or saving this attempt. */
export class ParticipantSendRequestError extends Error {}

function sendRequest(request: Record<string, unknown>) {
  const allowed = ['operation', 'operation_id', 'target', 'body', 'attention', 'requested_attention', 'references']
  if (Object.keys(request).some(key => !allowed.includes(key))) {
    throw new ParticipantSendRequestError('Use operation, operation_id, target and body. The optional fields are attention (also accepted as requested_attention) and references.')
  }
  let destination: ParticipantTarget
  try { destination = target(request.target) }
  catch { throw new ParticipantSendRequestError('Set target to an object with kind participant or responsibility and its exact nonempty id.') }
  let operationId: string, body: string
  try { operationId = text(request.operation_id) }
  catch { throw new ParticipantSendRequestError('Supply a nonempty caller-selected operation_id for this message.') }
  try { body = text(request.body) }
  catch { throw new ParticipantSendRequestError('Supply the message body as nonempty text.') }
  const attention = request.attention ?? request.requested_attention ?? 'normal'
  if (request.attention != null && request.requested_attention != null && request.attention !== request.requested_attention) {
    throw new ParticipantSendRequestError('Use one attention value. When both attention and requested_attention are supplied, they must agree.')
  }
  if (attention !== 'normal' && attention !== 'next_input' && attention !== 'report') {
    throw new ParticipantSendRequestError('Set attention to normal, next_input, or report (record only).')
  }
  if (request.references !== undefined && !Array.isArray(request.references)) throw new ParticipantSendRequestError('Supply references as a JSON array, or omit it.')
  return { operationId, destination, body, attention, references: request.references as unknown[] | undefined } as const
}

/** Private Host custody, not a second scientific or responsibility registry. */
export class ParticipantRecordDirectory<T> {
  constructor(readonly directory: string, private readonly prefix: string) {
    if (!path.isAbsolute(directory) || !/^[a-z][a-z-]*$/.test(prefix)) throw new Error('participant_custody_path_invalid')
  }

  private filename(id: string): string {
    if (!/^[a-f0-9]{64}$/.test(id)) throw new Error('participant_custody_id_invalid')
    return path.join(this.directory, `${this.prefix}.${id}.json`)
  }

  private async prepare(): Promise<void> {
    await fs.promises.mkdir(this.directory, { recursive: true, mode: 0o700 })
    await this.verifyDirectory()
  }

  private async verifyDirectory(): Promise<void> {
    let current = this.directory
    while (true) {
      const stat = await fs.promises.lstat(current)
      if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('participant_custody_path_invalid')
      if (current === this.directory && process.platform !== 'win32' && (stat.mode & 0o077) !== 0) throw new Error('participant_custody_path_not_private')
      const parent = path.dirname(current)
      if (parent === current) break
      current = parent
    }
  }

  async load(id: string): Promise<T | null> {
    await this.prepare()
    return this.readRecord(id)
  }

  /** Prepare once before reading a bounded batch with controlled concurrency. */
  async loadMany(ids: readonly string[], concurrency = 24): Promise<Array<{ id: string; value: T | null }>> {
    await this.prepare()
    return this.readRecordsBatch(ids, concurrency)
  }

  /** Verify/prepare once and visit records in exact input order in bounded-memory chunks. */
  async visitMany(
    ids: readonly string[],
    visitor: (id: string, value: T | null) => void | Promise<void>,
    options: { existingOnly?: boolean; concurrency?: number; chunkSize?: number } = {},
  ): Promise<void> {
    if (options.existingOnly) await this.verifyDirectory()
    else await this.prepare()
    if (ids.length === 0) return
    const chunkSize = Math.max(1, Math.trunc(options.chunkSize ?? 256))
    const concurrency = Math.max(1, Math.trunc(options.concurrency ?? 24))
    for (let start = 0; start < ids.length; start += chunkSize) {
      const batch = await this.readRecordsBatch(ids.slice(start, start + chunkSize), concurrency)
      for (const entry of batch) await visitor(entry.id, entry.value)
    }
  }

  /** Stopped inspection must not create or repair the custody directory. */
  async readExisting(id: string): Promise<T | null> {
    await this.verifyDirectory()
    return this.readRecord(id)
  }

  private async readRecordsBatch(ids: readonly string[], concurrency: number): Promise<Array<{ id: string; value: T | null }>> {
    if (ids.length === 0) return []
    const workerCount = Math.min(Math.max(1, Math.trunc(concurrency)), ids.length)
    const results = new Array<{ id: string; value: T | null }>(ids.length)
    let nextIndex = 0
    let failed = false
    await Promise.all(Array.from({ length: workerCount }, async () => {
      while (!failed) {
        const index = nextIndex++
        if (index >= ids.length) return
        const id = ids[index]!
        try {
          results[index] = { id, value: await this.readRecord(id) }
        } catch (error) {
          failed = true
          throw error
        }
      }
    }))
    return results
  }

  private async readRecord(id: string): Promise<T | null> {
    let file: fs.promises.FileHandle
    try { file = await fs.promises.open(this.filename(id), fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0)) }
    catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null; throw error }
    try {
      const before = await file.stat()
      if (!before.isFile() || before.nlink !== 1) throw new Error('participant_custody_file_invalid')
      const raw = await file.readFile('utf8')
      const after = await file.stat()
      if (before.size !== after.size || before.mtimeMs !== after.mtimeMs || Buffer.byteLength(raw) !== before.size) throw new Error('participant_custody_file_changed')
      return JSON.parse(raw) as T
    } finally { await file.close() }
  }

  async save(id: string, value: T): Promise<void> {
    await this.prepare()
    const filename = this.filename(id)
    const temporary = `${filename}.${randomUUID()}.tmp`
    const file = await fs.promises.open(temporary, 'wx', 0o600)
    try { await file.writeFile(JSON.stringify(value) + '\n', 'utf8'); await file.sync() }
    finally { await file.close() }
    await fs.promises.rename(temporary, filename)
    if (process.platform !== 'win32') {
      const directory = await fs.promises.open(this.directory, fs.constants.O_RDONLY | fs.constants.O_DIRECTORY)
      try { await directory.sync() } finally { await directory.close() }
    }
  }

  async ids(): Promise<string[]> {
    await this.prepare()
    return this.readIds()
  }

  async idsExisting(): Promise<string[]> {
    await this.verifyDirectory()
    return this.readIds()
  }

  private async readIds(): Promise<string[]> {
    const matcher = new RegExp(`^${this.prefix}\\.([a-f0-9]{64})\\.json$`)
    return (await fs.promises.readdir(this.directory)).flatMap((name) => {
      const found = matcher.exec(name)
      return found ? [found[1]] : []
    }).sort()
  }
}

export interface ParticipantCommunication {
  schema_version: 1
  message_id: string
  operation_id: string
  body_digest: string
  author: ParticipantCaller | { owner: string; operation_id: string }
  target: ParticipantTarget
  /** A shutdown refusal belongs to its original native author, including a helper branch. */
  held_author?: ParticipantCaller
  /** Link a helper refusal to a deferred notice for its enrolled root; both see their existing original. */
  quota_helper_evidence?: QuotaHelperEvidence
  body: string
  attention: 'normal' | 'next_input' | 'report'
  references: unknown[]
  created_at: string
  /** Core's scope at original authorization. Null means this message has no qualified scope.
   * Older envelopes without a stamp can use Core's exact historical lookup on succession. */
  formal_correspondence?: JsonObject | null
  /** Delivery to the current holder is still due, even if a predecessor accepted it. */
  awaiting_current_recipient?: boolean
  /** A personally named recipient has permanently retired. Preserve any original native attempt for reconciliation. */
  personal_recipient_retired?: true
  deliveries: Array<{
    delivery_id: string
    target: ParticipantDeliveryTarget
    attempted_at: string
    /** Preserve the actual rendering even if later attention notes change. */
    presentation?: string
    native_prepared?: Record<string, unknown>
    /** The exact organic helper opportunity under which the original input was submitted. */
    active_helper_turn?: ParticipantActiveHelperTurn
    outcome: ParticipantInputOutcome
    /** A negative PREPARE settles a refusal. A lost reply stays uncertain,
     * bound to the original message and the physically closed Session. */
    reconciliation?: ParticipantPreparationReconciliation | {
      state: 'uncertain'; reason: 'presentation_unconfirmed_at_physical_session_loss'; recovery: ParticipantRecoveryReference
    }
  }>
  /** Participant-authored handling, never a Host assessment of scientific resolution. */
  attention_notes: Array<{ author: ParticipantCaller; text: string; carry_forward: boolean; recorded_at: string; root_author?: true }>
}

type DirectionSnapshot = { kind: 'assignment' | 'responsibility'; id: string; revision: number; lane: string }
type DirectionReading = { direction_context?: JsonObject }

// A life-cycle or brief revision is a full snapshot. Transfers and compound
// events can have independent effects. Never infer supersession from a
// similar-looking author, body, timestamp or revision of another record.
function directionSnapshot(message: ParticipantCommunication): DirectionSnapshot | undefined {
  const { author, target, references, operation_id } = message
  if (!('owner' in author) || author.owner !== 'mission_organization' || target.kind !== 'participant'
    || message.held_author || message.attention !== 'next_input' || operation_id !== author.operation_id) return
  const ref = references[0]
  if (references.length !== 1 || !isObject(ref) || ref.owner !== author.owner || typeof ref.operation_id !== 'string'
    || !ref.operation_id || operation_id !== ref.operation_id + ':participant:' + target.id) return
  let body: unknown
  try { body = JSON.parse(message.body) } catch { return }
  if (!isObject(body) || body.kind !== 'organization_owner_change' || body.original_operation_id !== ref.operation_id
    || !Array.isArray(body.changes) || body.changes.length !== 1) return
  const row = body.changes[0]
  if (!isObject(row) || !isObject(row.document)) return
  const { record_kind: kind, record_id: id, revision, document } = row
  if ((kind !== 'assignment' && kind !== 'responsibility') || typeof id !== 'string' || !id
    || document.record_kind !== kind || document.record_id !== id
    || typeof revision !== 'number' || !Number.isSafeInteger(revision) || revision < 0
    || (body.operation !== 'set_work_state' && body.operation !== (kind === 'assignment' ? 'revise_assignment' : 'revise_investigation'))) return
  return { kind, id, revision, lane: 'direction:' + target.id }
}

/** The send-time join is Host custody, not additional context for the send/list/read caller. */
function participantMessage(message: ParticipantCommunication, disposition?: unknown): Omit<ParticipantCommunication, 'formal_correspondence'> {
  const { formal_correspondence: _scope, ...visible } = message
  if (message.target.kind === 'participant' && !('owner' in message.author)
      && isObject(disposition) && disposition.reason === 'recipient_retired') {
    // Older records can still carry the last pending flag from before the transfer.
    // A current read must preserve exact native attempts without suggesting a future delivery.
    delete visible.awaiting_current_recipient
    visible.personal_recipient_retired = true
  }
  return visible
}

function deliveryReceipt(message: ParticipantCommunication, disposition: unknown): JsonObject {
  if ('owner' in message.author) return {}
  const selection = isObject(disposition) ? disposition : {}
  if (message.attention === 'report' && !message.deliveries.length && !message.attention_notes.some(note => note.carry_forward)) {
    const receipt: JsonObject = { message_id: message.message_id, operation_id: message.operation_id, target: message.target,
      state: 'recorded_report', meaning: 'Retained for inspection. No input was requested. For attention, send a separate direct message with a new operation_id.' }
    if (message.target.kind === 'participant') {
      if (selection.reason === 'recipient_retired' || message.personal_recipient_retired) receipt.recipient_state = 'recipient_retired'
      else if (selection.reason === 'execution_stopped') receipt.recipient_state = 'execution_stopped'
      if (isObject(selection.alternative)) receipt.alternative = selection.alternative
    }
    return { delivery_receipt: receipt }
  }
  if (message.target.kind !== 'participant') return {}
  const outcomes = message.deliveries.map(participantEffectiveInputOutcome)
  let state = 'awaiting_recipient'
  if (outcomes.some(item => item.state === 'accepted')) state = 'accepted'
  else if (outcomes.some(item => item.state === 'uncertain')) state = 'uncertain'
  else if (selection.reason === 'recipient_retired' || message.personal_recipient_retired) state = 'recipient_retired'
  else if (message.attention_notes.at(-1)?.carry_forward === false) state = 'attention_closed'
  else if (selection.reason === 'execution_stopped') state = 'execution_stopped'
  const receipt: JsonObject = { message_id: message.message_id, operation_id: message.operation_id, target: message.target, state }
  if (state === 'uncertain') receipt.meaning = 'An original presentation is unresolved. Check this receipt before considering another send.'
  if (state === 'recipient_retired' || state === 'execution_stopped') {
    receipt.meaning = state === 'recipient_retired'
      ? 'The named participant retired. This message has no accepted or uncertain delivery and will not reach a successor.'
      : 'The named participant’s execution reported stopped. This message has no accepted or uncertain delivery and remains addressed to that person if their execution resumes.'
    if (isObject(selection.alternative)) {
      receipt.alternative = selection.alternative
      receipt.next_action = 'If the information belongs with this holder, send a separate message to alternative.target with a new operation_id.'
    }
  }
  return { delivery_receipt: receipt }
}

/** A passive Host placement filing is addressed to an exact family
 * member. Validate that choice before storage and on a cold mailbox rebuild.
 * Neither matching words in participant mail nor a different owner event can
 * change the requested attention. */
function balanceReport(message: ParticipantCommunication): boolean {
  const { author, target, references, operation_id } = message
  const ref = references[0]
  if (!('owner' in author) || author.owner !== 'mission_organization' || author.operation_id !== operation_id
      || target.kind !== 'participant' || references.length !== 1 || !isObject(ref) || ref.owner !== author.owner
      || ref.kind !== 'assignment' || typeof ref.operation_id !== 'string'
      || operation_id !== ref.operation_id + ':participant:' + target.id) return false
  let change: unknown
  try { change = JSON.parse(message.body) } catch { return false }
  return isObject(change) && change.kind === 'organization_owner_change' && change.operation === 'balance_supervision'
    && change.original_operation_id === ref.operation_id && change.holder_changed === false
    && typeof change.assignment_id === 'string' && isDeepStrictEqual(change.root_assignment, ref)
}

function assertMessage(value: ParticipantCommunication, id: string): void {
  const handback = isHandback(value)
  if (value.schema_version !== 1 || value.message_id !== id || !Array.isArray(value.deliveries) || !Array.isArray(value.attention_notes)
    || typeof value.body !== 'string' || typeof value.operation_id !== 'string' || !Array.isArray(value.references)
    || !['normal', 'next_input', 'report'].includes(value.attention)
    || (value.attention === 'report' && (('owner' in value.author && !handback && !balanceReport(value))
      || ((value.deliveries.length || value.awaiting_current_recipient) && !value.attention_notes.some(note => note.carry_forward))))
    || participantDigest('owner' in value.author ? value.author : { author: value.author, operation_id: value.operation_id }) !== id
    || participantDigest({ author: value.author, target: value.target, body: value.body, attention: value.attention, references: value.references,
      ...(value.held_author === undefined ? {} : { held_author: value.held_author }),
      ...(value.quota_helper_evidence === undefined ? {} : { quota_helper_evidence: value.quota_helper_evidence }) }) !== value.body_digest) {
    throw new Error('participant_communication_custody_invalid')
  }
  if (handback) assertHandback(value)
  const stoppedCall = 'owner' in value.author && (value.author.owner === STOPPED_CALL_OWNER || naturalRootNotice(value))
  if (value.personal_recipient_retired !== undefined && (value.personal_recipient_retired !== true ||
    value.target.kind !== 'participant' || 'owner' in value.author || value.awaiting_current_recipient)) throw new Error('participant_communication_custody_invalid')
  if (stoppedCall !== (value.held_author !== undefined)) throw new Error('participant_communication_custody_invalid')
  if (value.quota_helper_evidence !== undefined && (!value.held_author || !('owner' in value.author)
      || value.author.owner !== STOPPED_CALL_OWNER || !validQuotaEvidence(value.quota_helper_evidence))) {
    throw new Error('participant_communication_custody_invalid')
  }
  if (value.held_author !== undefined) {
    const recipient = exactRecipient(value.held_author)
    assertStoppedCallReference(value.references)
    if (value.target.kind !== 'participant' || value.target.id !== recipient.participantId ||
        !('owner' in value.author) || value.author.operation_id !== value.operation_id ||
        value.deliveries.some(({ target }) => target.participantId !== recipient.participantId ||
          target.executionId !== recipient.executionId || target.nativeThreadId !== recipient.nativeThreadId)) {
      throw new Error('participant_communication_custody_invalid')
    }
  }
  for (const delivery of value.deliveries) {
    if (delivery.active_helper_turn !== undefined) {
      if (!value.held_author) throw new Error('participant_communication_active_helper_attempt_invalid')
      exactHelperTurn(delivery.active_helper_turn)
    }
    if (delivery.native_prepared !== undefined && (typeof delivery.presentation !== 'string'
      || delivery.native_prepared === null || typeof delivery.native_prepared !== 'object' || Array.isArray(delivery.native_prepared))) {
      throw new Error('participant_communication_prepared_input_invalid')
    }
    if (delivery.reconciliation !== undefined) {
      const reconciliation = record(delivery.reconciliation)
      exactKeys(reconciliation, ['state', 'reason', 'recovery'], ['state', 'reason', 'recovery'])
      const priorLoss = reconciliation.state === 'uncertain' && reconciliation.reason === 'presentation_unconfirmed_at_physical_session_loss'
        && eligibleLostPresentation(value, delivery)
      if ((!priorLoss && (reconciliation.state !== 'unavailable' || reconciliation.reason !== 'native_prepare_not_admitted'))
          || delivery.outcome.state !== 'uncertain' || delivery.native_prepared !== undefined
          || typeof delivery.presentation !== 'string') throw new Error('participant_communication_reconciliation_invalid')
      validateParticipantRecoveryReference(reconciliation.recovery)
    }
  }
}

function eligibleLostPresentation(message: ParticipantCommunication, attempt: ParticipantCommunication['deliveries'][number]) {
  return !('owner' in message.author) && message.target.kind === 'responsibility' && message.formal_correspondence === null
    && message.attention === 'normal' && !message.held_author && message.deliveries.length === 1
    && attempt.native_prepared === undefined && attempt.active_helper_turn === undefined
    && attempt.outcome.state === 'uncertain' && attempt.outcome.reason === 'presentation_outcome_not_yet_reconciled'
    && !!attempt.presentation && attempt.delivery_id === nativeCommunicationDeliveryId(message, attempt.target.executionId, attempt.presentation)
}

export function participantEffectiveInputOutcome(delivery: ParticipantCommunication['deliveries'][number]): ParticipantInputOutcome {
  return delivery.reconciliation ?? delivery.outcome
}

const OPERATOR = 'mission_operator'
const PROOF_OWNER = 'mission_proof_attention'
const RESEARCH_BLOCK_OWNER = 'mission_participant_host'
const HANDBACK_OWNER = 'research_handback'
const COMMAND_FEEDBACK_OWNER = 'mission_command_feedback'
const STOPPED_CALL_OWNER = 'participant_stopped_scientific_call'
const QUOTA_EVIDENCE_OWNER = 'participant_quota_evidence_handoff'
type QuotaHelperEvidence = { evidenceId: string; submissionDigest: string; rootThreadId: string }

function validQuotaEvidence(value: QuotaHelperEvidence): boolean {
  return isObject(value) && Object.keys(value).length === 3 && typeof value.rootThreadId === 'string' && value.rootThreadId.trim().length > 0
    && typeof value.evidenceId === 'string'
    && value.evidenceId.startsWith('evidence:') && value.evidenceId.slice(9).trim().length > 0
    && typeof value.submissionDigest === 'string' && /^[0-9a-f]{64}$/.test(value.submissionDigest)
}

function quotaHandoffMessage(author: ParticipantCaller, evidence: QuotaHelperEvidence, references: unknown[]): OwnerMessageInput {
  const operation_id = participantDigest({ helper: author, ...evidence })
  return { owner: QUOTA_EVIDENCE_OWNER, operation_id, target: { kind: 'participant', id: author.participantId },
    held_author: { ...author, nativeThreadId: evidence.rootThreadId },
    body: 'A helper on your execution submitted an interpretation for ' + JSON.stringify(evidence.evidenceId) +
      '. A quota pause prevented that write. Read the exact original to see the helper’s argument and authorship. Compare it with the current Evidence to determine whether any update is still needed.',
    references }
}
const COMPLETED_TURN_OWNER = 'participant_completed_turn_scientific_call'

function naturalRootNotice(message: ParticipantCommunication): boolean {
  return 'owner' in message.author && (message.author.owner === COMPLETED_TURN_OWNER || message.author.owner === QUOTA_EVIDENCE_OWNER)
}

function exactRecipient(value: ParticipantCaller): ParticipantCaller {
  const caller = record(value)
  const keys = ['participantId', 'executionId', 'nativeThreadId']
  exactKeys(caller, keys, keys)
  return { participantId: text(caller.participantId), executionId: text(caller.executionId), nativeThreadId: text(caller.nativeThreadId) }
}

function exactHelperTurn(value: ParticipantActiveHelperTurn): ParticipantActiveHelperTurn {
  const turn = record(value)
  exactKeys(turn, ['turnId', 'custodyId'], ['turnId', 'custodyId'])
  return { turnId: text(turn.turnId), custodyId: text(turn.custodyId) }
}

function stoppedAuthorKey(author: ParticipantCaller): string {
  return `held-author:${participantDigest(author)}`
}

function assertStoppedCallReference(references: unknown[]): void {
  if (references.length !== 1) throw new Error('participant_stopped_call_reference_invalid')
  const ref = record(references[0])
  exactKeys(ref, ['tool', 'arguments'], ['tool', 'arguments'])
  const args = record(ref.arguments)
  const op = args.operation ?? args.mode
  if (ref.tool === 'rh_mission_page') {
    exactKeys(args, ['handle', 'offset'], ['handle', 'offset'])
    if (typeof args.handle === 'string' && args.handle.length > 0 && Number.isSafeInteger(args.offset) && Number(args.offset) >= 0) return
  }
  if (!((ref.tool === 'rh_mission_organization' && op === 'original_operation') ||
      (ref.tool === 'rh_mission_inspect' && (op === 'content' || op === 'history')))) {
    throw new Error('participant_stopped_call_reference_invalid')
  }
}

type OwnerMessageInput = {
  owner: string; operation_id: string; target: ParticipantTarget; body: string; references?: unknown[]; held_author?: ParticipantCaller
  quota_helper_evidence?: QuotaHelperEvidence
}

function isHandback(message: ParticipantCommunication): boolean {
  return 'owner' in message.author && message.author.owner === HANDBACK_OWNER
}

type HandbackSource = Pick<HandbackSummary, 'requested_at' | 'time_basis'> & {
  assignment_id: string; participant_id: string; operation_id: string
}

/** Verify the historical wire format directly. The original report cannot
 * be filed again, delivered or turned into a fresh request for attention. */
function assertHandback(message: ParticipantCommunication): void {
  const source = record(message.references[1])
  const { requested_at, time_basis } = source
  if (time_basis === 'unknown' ? requested_at !== null : (time_basis !== 'host_decision' && time_basis !== 'request_mtime')
      || typeof requested_at !== 'string' || !Number.isFinite(Date.parse(requested_at))) {
    throw new Error('participant_handback_time_invalid')
  }
  const scope = { assignment_id: text(source.assignment_id), participant_id: text(source.participant_id),
    execution_id: text(source.execution_id), turn_id: text(source.turn_id), operation_id: text(source.operation_id) }
  const operation_id = participantDigest(scope)
  text(message.body)
  if (message.attention !== 'report' || message.operation_id !== operation_id
      || !isDeepStrictEqual(message.author, { owner: HANDBACK_OWNER, operation_id })
      || !isDeepStrictEqual(message.target, { kind: 'participant', id: scope.participant_id })
      || !isDeepStrictEqual(message.references, [{ kind: 'research_handback', assignment_id: scope.assignment_id },
        { kind: 'continuation_wait', ...scope, requested_at, time_basis }])
      || message.deliveries.length || message.awaiting_current_recipient !== undefined) {
    throw new Error('participant_communication_custody_invalid')
  }
  for (const note of message.attention_notes) {
    if (note.root_author !== true || note.carry_forward !== false
        || exactRecipient(note.author).participantId === scope.participant_id) throw new Error('participant_communication_custody_invalid')
    text(note.text)
    text(note.recorded_at)
  }
}

function operatorReceipt(missionId: string, operationId: string, message: ParticipantCommunication) {
  const binding = { mission_id: missionId, responsibility_id: role1ResponsibilityId(missionId), operation_id: operationId }
  if (message.target.kind !== 'responsibility' || message.target.id !== binding.responsibility_id
    || !('owner' in message.author) || message.author.owner !== OPERATOR || message.operation_id !== operationId
    || message.author.operation_id !== operationId) throw new Error('participant_communication_custody_invalid')
  const outcomes = message.deliveries.map(participantEffectiveInputOutcome)
  const accepted = outcomes.some(outcome => outcome.state === 'accepted')
  const uncertain = outcomes.some(outcome => outcome.state === 'uncertain')
  return { ...binding, status: 'found' as const, message_id: message.message_id,
    delivery_state: accepted ? 'accepted' : uncertain ? 'uncertain' : 'pending' }
}

/** The runtime publishes this owner contract rather than guessing operation names. */
export function participantCommunicationUsage(): Record<string, unknown> {
  return {
    target: { kind: ['participant', 'responsibility'], id: 'Exact retained owner identifier; responsibility resolves its current holder.' },
    selector: 'Use operation for every request. The Host also accepts mode with the same operation names.',
    operations: {
      pack_files: { required: ['operation', 'paths'],
        fields: { paths: 'List each required regular file by its path relative to your private workspace, including inputs needed for replay.' },
        example: { operation: 'pack_files', paths: ['check.py', 'data/curve.json'] },
        result: 'One immutable Capture handle and a manifest of file paths, byte lengths, hashes and artifact handles. Send the handle to the intended researcher.' },
      unpack_files: { required: ['operation', 'capture_handle', 'destination'],
        fields: { capture_handle: 'Copy the capture_handle returned by pack_files.',
          destination: 'A new directory relative to your private workspace. An exact repeat verifies the existing files. A different file set is a conflict.' },
        example: { operation: 'unpack_files', capture_handle: 'capture:<returned-id>', destination: 'curve-check' },
        result: 'The verified file manifest and destination. Inspect the files before choosing whether to run them.' },
      send: { required: ['operation', 'operation_id', 'target', 'body'], optional: ['attention', 'requested_attention', 'references'],
        fields: { operation_id: 'Caller-selected original operation identifier; exact replay is safe, changed content conflicts.',
          body: 'Nonempty expressive text.', attention: { values: ['normal', 'next_input', 'report'], default: 'normal',
            meaning: 'Normal requests direct input. For timely attention including corrections or escalation use next_input. Report retains an update for inspection without requesting input.' },
          requested_attention: 'The attention field from a delivered message can be reused under this name. If both names are present, give them the same value.',
          references: 'Optional JSON array of source references.' },
        example: { operation: 'send', operation_id: 'correction-message-1', target: { kind: 'responsibility', id: '<responsibility-id>' },
          body: 'The argument remains conditional on the stated uniformity premise.', attention: 'next_input' } },
      read: { required: ['operation', 'message_id'], optional: ['receipt_only'],
        fields: { receipt_only: 'Set true for the original sender’s compact current receipt for an exact participant, including across investigations.' },
        example: { operation: 'read', message_id: '<returned-message-id>' } },
      list: { required: ['operation', 'target'], optional: ['view', 'reference', 'after', 'limit'],
        fields: { view: 'Omit for complete records in message-id order. Use recent for newest summaries or reports for explicitly filed reports. Read the full text by message_id.',
          reference: 'For recent or reports, select one exact JSON value from references across all pages for this target. Different versions remain distinct.',
          after: 'Use next_cursor unchanged with the same target, view and reference. Refresh the first page for new arrivals.', limit: { default: 50, minimum: 1, maximum: 200 } },
        example: { operation: 'list', target: { kind: 'responsibility', id: '<responsibility-id>' }, view: 'reports', limit: 20 } },
      attention_note: { required: ['operation', 'message_id', 'text', 'carry_forward'], optional: [],
        fields: { text: 'Attributed account of handling, without resolving any scientific question.', carry_forward: 'True requests input for ordinary reports. Historical research_handback records accept only a handling note from the responsible executive root with false. Send actual directions separately.' },
        example: { operation: 'attention_note', message_id: '<returned-message-id>', text: 'The affected consumer is being examined; preserve this unfinished matter.', carry_forward: true } },
    },
    meaning: ['Authenticated caller binding is supplied by the Host, never the request.',
      'Queued or accepted input does not establish reading, resolution or incorporation.',
      'Ask an affected participant or Role1 for attention directly. Do not use report for a decision, correction, objection, or alert. To escalate a report, send separately with a new operation_id.',
      'After a personal send, show delivery_receipt to the worker. A message_id alone establishes retention. Check any explicit alternative before choosing a new addressee.',
      'Communication and attention do not revise scientific records, assignments or execution controls.',
      'Exact-participant addressing does not redirect to a successor. Timely or explicitly carried responsibility matters do.'],
  }
}

/** Each group preserves pending insertion order, including across a recipient's two target kinds. */
class CommunicationIndex {
  private readonly groups = new Map<string, Map<string, number>>()
  private nextOrder = 0

  has(key: string): boolean { return this.groups.has(key) }

  update(key: string, id: string, include: boolean): void {
    let entries = this.groups.get(key)
    if (include) {
      if (!entries) { entries = new Map(); this.groups.set(key, entries) }
      if (!entries.has(id)) entries.set(id, this.nextOrder++)
    } else if (entries?.delete(id) && entries.size === 0) {
      this.groups.delete(key)
    }
  }

  ids(key: string, otherKey?: string): string[] {
    const first = this.groups.get(key)
    const second = otherKey === undefined ? undefined : this.groups.get(otherKey)
    if (!first || !second) return [...((first ?? second)?.keys() ?? [])]
    return [...first, ...second].sort((a, b) => a[1] - b[1]).map(([id]) => id)
  }
}

type MailLocator = { id: string; created: string }
type MailView = 'recent' | 'reports'

function compareMail(a: MailLocator, b: MailLocator): number {
  // Host UTC write times order this view. IDs are the stable tie-breaker,
  // never a claim about causality across concurrent authors.
  if (a.created !== b.created) return a.created < b.created ? -1 : 1
  return a.id === b.id ? 0 : a.id < b.id ? -1 : 1
}

function mailOffset(entries: MailLocator[], item: MailLocator): number {
  let low = 0, high = entries.length
  while (low < high) {
    const mid = low + Math.floor((high - low) / 2)
    if (compareMail(entries[mid], item) < 0) low = mid + 1
    else high = mid
  }
  return low
}

/** One locator per immutable identity, shared across its selected views.
 * Rebuild from checked owner files. Never retain text, authorization or mutable
 * handling in the index. Delivery attempts do not create new messages. */
class TargetMail {
  readonly inventory = new Map<string, MailLocator>()
  private readonly timelines = new Map<string, MailLocator[]>()

  add(message: ParticipantCommunication, rebuilding: boolean): void {
    if (this.inventory.has(message.message_id)) return
    const item = { id: message.message_id, created: message.created_at }
    const references = new Set(message.references.map(participantDigest))
    const insert = (key: string) => {
      let items = this.timelines.get(key)
      if (!items) { items = []; this.timelines.set(key, items) }
      if (rebuilding || !items.length || compareMail(items[items.length - 1], item) < 0) items.push(item)
      else items.splice(mailOffset(items, item), 0, item)
    }
    const include = (view: MailView) => {
      insert(view)
      for (const digest of references) insert(view + ':' + digest)
    }
    include('recent')
    if (message.attention === 'report') include('reports')
    this.inventory.set(item.id, item)
  }

  finishRebuild(): void {
    for (const entries of this.timelines.values()) if (entries.length > 1) entries.sort(compareMail)
  }

  page(view: MailView, reference: unknown, after: string | null, limit: number) {
    const key = reference === undefined ? view : view + ':' + participantDigest(reference)
    const items = this.timelines.get(key) ?? []
    const cursor = (id: string) => 'mail.' + id + '.' + participantDigest({ id, key })
    let end = items.length
    if (after !== null) {
      const id = after.slice(5, 69)
      const marker = this.inventory.get(id)
      if (!marker || cursor(id) !== after) throw new Error('participant_page_cursor_invalid')
      end = mailOffset(items, marker)
      if (items[end]?.id !== id) throw new Error('participant_page_cursor_invalid')
    }
    const start = Math.max(0, end - limit)
    const ids = items.slice(start, end).reverse().map(item => item.id)
    return { ids, next: start > 0 ? cursor(items[start].id) : null }
  }
}

function mailSummary(message: ParticipantCommunication & DirectionReading) {
  const latest = message.deliveries.at(-1)
  // A preview may omit a restriction or qualification. Preserve exact text
  // through the regular read and never turn a preview into an asserted claim.
  const body = message.body.slice(0, 384).replace(/[\ud800-\udbff]$/, '')
  const handling = message.attention_notes.at(-1)
  return {
    message_id: message.message_id, operation_id: message.operation_id, body_digest: message.body_digest,
    author: message.author, target: message.target, created_at: message.created_at, attention: message.attention,
    ...(message.direction_context ? { direction_context: message.direction_context } : {}),
    body_excerpt: body, body_complete: body.length === message.body.length, reference_count: message.references.length,
    attempts: message.deliveries.length, last_attempt: latest ? {
      attempted_at: latest.attempted_at, execution_id: latest.target.executionId, state: participantEffectiveInputOutcome(latest).state,
    } : null,
    awaiting_current_recipient: message.awaiting_current_recipient === true, personal_recipient_retired: message.personal_recipient_retired === true,
    handling_notes: message.attention_notes.length,
    latest_handling: handling ? { author: handling.author, recorded_at: handling.recorded_at, carry_forward: handling.carry_forward } : null,
  }
}

/** Distinct participant authors own disjoint receipts. The native boundary
 * orders presentations on each actual execution, including address aliases. */
export class ParticipantCommunications {
  private queue: Promise<void> = Promise.resolve()
  private readonly lanes = new Map<string, Promise<void>>()
  private readonly active = new Set<Promise<void>>()
  private initializing: Promise<void> | undefined
  private exclusive = 0
  private registeringNotices = 0
  private readonly records: ParticipantRecordDirectory<ParticipantCommunication>
  private initialized = false
  private readonly messagesByTarget = new Map<string, TargetMail>()
  private readonly handbackByOperation = new Map<string, string>()
  private readonly handbacksByAssignment = new Map<string, {
    entries: Map<string, HandbackSummary>; newestFirst?: readonly HandbackSummary[]
  }>()
  private readonly pendingByTarget = new CommunicationIndex()
  private readonly directions = new Map<string, DirectionSnapshot>()
  private readonly uncertainByExecution = new CommunicationIndex()
  private readonly continuingByResponsibility = new CommunicationIndex()
  // Rebuilt from the same checked receipts as continuingByResponsibility. Keep
  // only the last settled address, never message bodies or permission to deliver.
  private readonly acceptedCarried = new Map<string, Pick<ParticipantDeliveryTarget, 'participantId' | 'executionId' | 'nativeThreadId'>>()
  // On startup only the latest committed Core state may reactivate proof notices.
  private readonly currentProofMessages = new Set<string>()
  private readonly pendingProofSets = new Set<string[]>()
  constructor(
    directory: string,
    private readonly owners: ParticipantCommunicationOwners,
    private readonly now: () => string = () => new Date().toISOString(),
  ) { this.records = new ParticipantRecordDirectory(directory, 'communication') }

  private async ensureInitialized(timings?: ParticipantTimings): Promise<void> {
    if (this.initialized) return
    await this.serial(async () => undefined, timings)
  }

  /** Called only within the caller's authorized coverage. Unknown while
   * rebuilding is distinct from a complete view with no handbacks. */
  handbacks(participantId: string, assignmentId: string): readonly HandbackSummary[] | undefined {
    if (!this.initialized) return
    const group = this.handbacksByAssignment.get(text(participantId) + '\0' + text(assignmentId))
    if (!group) return []
    return group.newestFirst ??= Object.freeze([...group.entries.values()].sort((a, b) =>
      compareMail({ id: b.message_id, created: b.recorded_at }, { id: a.message_id, created: a.recorded_at })))
  }

  private rememberHandback(message: ParticipantCommunication): void {
    const source = message.references[1] as HandbackSource
    const prior = this.handbackByOperation.get(source.operation_id)
    if (prior && prior !== message.message_id) throw new Error('participant_communication_operation_conflict')
    this.handbackByOperation.set(source.operation_id, message.message_id)
    const key = source.participant_id + '\0' + source.assignment_id
    let group = this.handbacksByAssignment.get(key)
    if (!group) { group = { entries: new Map() }; this.handbacksByAssignment.set(key, group) }
    const note = message.attention_notes.at(-1)
    const summary: HandbackSummary = Object.freeze({ message_id: message.message_id, recorded_at: message.created_at,
      requested_at: source.requested_at, time_basis: source.time_basis,
      ...(note?.root_author === true ? { handling: Object.freeze({ participant_id: note.author.participantId,
        text: note.text, recorded_at: note.recorded_at, carry_forward: note.carry_forward }) } : {}) })
    if (isDeepStrictEqual(group.entries.get(message.message_id), summary)) return
    group.entries.set(message.message_id, summary)
    delete group.newestFirst
  }

  private async rebuild(): Promise<void> {
    // Reconstruct once from the owner records after restart. Ordinary input
    // opportunities and target listings never rescan every historical correspondence file.
    const ids = await this.records.ids()
    const idSet = new Set(ids)
    const missing = new Map<string, OwnerMessageInput>()
    if (ids.length > 0) {
      await this.records.visitMany(ids, (id, msg) => {
        if (!msg) throw new Error('participant_communication_unavailable')
        assertMessage(msg, id)
        this.remember(msg)
        if (msg.held_author && msg.quota_helper_evidence) {
          const handoff = quotaHandoffMessage(msg.held_author, msg.quota_helper_evidence, msg.references)
          const parentId = participantDigest({ owner: handoff.owner, operation_id: handoff.operation_id })
          if (!idSet.has(parentId)) missing.set(parentId, handoff)
        }
      })
    }
    // Recover an interruption between the private original and its deferred parent notice.
    for (const handoff of missing.values()) await this.recordOwnerMessage(handoff, 'normal')
    for (const targetMail of this.messagesByTarget.values()) targetMail.finishRebuild()
    this.initialized = true
  }

  private ready(): Promise<void> {
    if (this.initialized) return Promise.resolve()
    return this.initializing ??= this.rebuild().finally(() => { this.initializing = undefined })
  }

  // Register the whole operation before yielding. Reserve its receipt identities
  // after the preceding publication/park fence, when the index is authoritative.
  // A single reservation for ALL the keys prevents lock-order cycles. No
  // sender or input opportunity holds a lane while acquiring another.
  private ordered<T>(select: () => string[], work: (keys: ReadonlySet<string>) => Promise<T>,
    timings?: ParticipantTimings): Promise<T> {
    const dequeued = timings?.start('communication_queue')
    const keys = new Set<string>()
    const next = this.queue.then(async () => {
      await this.ready()
      const before = new Set<Promise<void>>()
      for (const key of select()) {
        if (keys.has(key)) continue
        keys.add(key)
        const prior = this.lanes.get(key)
        if (prior) before.add(prior)
        this.lanes.set(key, tail)
      }
      if (before.size) await Promise.all(before)
      dequeued?.()
      return work(keys)
    })
    const settled = () => {
      for (const key of keys) if (this.lanes.get(key) === tail) this.lanes.delete(key)
      this.active.delete(tail)
    }
    const tail: Promise<void> = next.then(settled, settled)
    this.active.add(tail)
    return next
  }

  // Succession, parking and stopped-call
  // custody can affect records not yet visible in the index. Include even
  // work waiting to choose its keys. Later work waits on this fence too.
  private serial<T>(work: () => Promise<T>, timings?: ParticipantTimings): Promise<T> {
    const dequeued = timings?.start('communication_queue')
    const before = this.drain()
    this.active.clear()
    this.exclusive++
    const next = before.then(async () => {
      dequeued?.()
      await this.ready()
      return work()
    })
    const settled = () => { this.exclusive-- }
    this.queue = next.then(settled, settled)
    return next
  }

  private remember(message: ParticipantCommunication): void {
    const handling = message.attention_notes.at(-1)
    const carry = handling?.carry_forward !== false && (handling?.carry_forward === true || message.attention === 'next_input')
    const latest = message.deliveries.at(-1)
    if (message.held_author) {
      const pending = !latest || participantEffectiveInputOutcome(latest).state !== 'accepted'
      const naturalRoot = naturalRootNotice(message)
      this.pendingByTarget.update(stoppedAuthorKey(message.held_author), message.message_id,
        pending)
      if (naturalRoot) this.pendingByTarget.update(`participant:${message.held_author.participantId}`, message.message_id, pending)
      // The original active queue must also be checked during park, before
      // closing its native custody. This index never schedules a presentation.
      this.uncertainByExecution.update(message.held_author.executionId, message.message_id,
        !!latest && (naturalRoot || latest.active_helper_turn !== undefined) && participantEffectiveInputOutcome(latest).state === 'uncertain')
      return
    }
    const targetKey = `${message.target.kind}:${message.target.id}`
    let byTarget = this.messagesByTarget.get(targetKey)
    if (!byTarget) {
      byTarget = new TargetMail()
      this.messagesByTarget.set(targetKey, byTarget)
    }
    byTarget.add(message, !this.initialized)
    if (!this.directions.has(message.message_id)) {
      const snapshot = directionSnapshot(message)
      if (snapshot) this.directions.set(message.message_id, snapshot)
    }
    if (isHandback(message)) {
      this.rememberHandback(message)
      return
    }
    const uncertain = new Set(message.deliveries.filter(delivery => !delivery.reconciliation && delivery.outcome.state === 'uncertain')
      .map(delivery => delivery.target.executionId))
    for (const delivery of message.deliveries) {
      const executionId = delivery.target.executionId
      this.uncertainByExecution.update(executionId, message.message_id, uncertain.has(executionId))
    }
    const current = this.ownerEventCurrent(message)
    const requestsInput = message.attention === 'report' ? handling?.carry_forward === true : handling?.carry_forward !== false
    const pending = uncertain.size > 0
      || (requestsInput && (message.awaiting_current_recipient === true || !latest || participantEffectiveInputOutcome(latest).state !== 'accepted'))
    this.pendingByTarget.update(`${message.target.kind}:${message.target.id}`, message.message_id,
      current && pending && !message.personal_recipient_retired && latest?.reconciliation?.state !== 'uncertain')
    if (message.target.kind === 'responsibility') {
      this.continuingByResponsibility.update(message.target.id, message.message_id, current && (carry || pending))
      if (current && carry && !pending && latest && participantEffectiveInputOutcome(latest).state === 'accepted') {
        const { participantId, executionId, nativeThreadId } = latest.target
        this.acceptedCarried.set(message.message_id, { participantId, executionId, nativeThreadId })
      } else this.acceptedCarried.delete(message.message_id)
    }
  }

  // A newer direction cannot overtake an in-flight old presentation.
  // Reserve only when addressing the same recipient's direction receipts.
  private directionKeys(ids: string[]): string[] {
    const result = [...ids]
    for (const id of ids) {
      const snapshot = this.directions.get(id)
      if (snapshot) result.push(snapshot.lane)
    }
    return result
  }

  private supersedingRevision(snapshot: DirectionSnapshot): number | undefined {
    const head = this.owners.workRevision?.(snapshot.kind, snapshot.id)
    return head !== undefined && Number.isSafeInteger(head) && head > snapshot.revision ? head : undefined
  }

  private visibleMessage(message: ParticipantCommunication, disposition?: unknown): ParticipantCommunication & DirectionReading {
    const visible = participantMessage(message, disposition)
    // An exact read can precede lazy index initialization.
    const snapshot = this.directions.get(message.message_id) ?? directionSnapshot(message)
    if (!snapshot) return visible
    const head = this.owners.workRevision?.(snapshot.kind, snapshot.id)
    if (head === snapshot.revision) return visible
    const superseded = head !== undefined && head > snapshot.revision
    if (superseded) delete visible.awaiting_current_recipient
    return { direction_context: {
      superseded, revision: snapshot.revision, head_revision: head ?? null,
      meaning: (superseded ? 'Historical notice.' : 'Current direction unconfirmed.')
        + ' Read the current record for direction. Preserve surviving commitments and effective holds.',
      read_current: { operation: 'read', input: { kind: snapshot.kind, id: snapshot.id } },
    }, ...visible }
  }

  private ownerEventCurrent(message: ParticipantCommunication, recipient?: ParticipantDeliveryTarget,
    command?: CommandOpportunity): boolean {
    if (!('owner' in message.author)) return true
    const snapshot = this.directions.get(message.message_id)
    if (snapshot && this.supersedingRevision(snapshot) !== undefined) return false
    // Keep original correspondence and uncertain receipts, but never put an
    // old observation in the ordinary mailbox or wake a new holder with it.
    if (message.author.owner === COMMAND_FEEDBACK_OWNER) {
      const ref = message.references[0]
      return !!command && command.current() && isObject(ref) && (!recipient ||
        (recipient.participantId === message.target.id && recipient.executionId === ref.execution_id
          && recipient.nativeThreadId === ref.root_thread_id))
    }
    if (message.author.owner === PROOF_OWNER) return this.currentProofMessages.has(message.message_id)
    if (message.author.owner !== RESEARCH_BLOCK_OWNER) return true
    const source = message.references[0]
    return isObject(source) && typeof source.execution_id === 'string'
      && this.owners.researchBlockCurrent?.(source.execution_id, message.operation_id, recipient) === true
  }

  private async save(message: ParticipantCommunication, timings?: ParticipantTimings): Promise<void> {
    // A failed directory sync can leave a replacement visible. Never reuse a
    // pre-write acceptance after a save with an unknown outcome.
    this.acceptedCarried.delete(message.message_id)
    await timeParticipantStage(timings, 'communication_store', () => this.records.save(message.message_id, message))
    this.remember(message)
  }

  private async load(id: string): Promise<ParticipantCommunication> {
    const value = await this.records.load(id)
    if (!value) throw new Error('participant_communication_unavailable')
    assertMessage(value, id)
    return value
  }

  async execute(input: unknown, caller: ParticipantCaller, timings?: ParticipantTimings,
    internalHelper?: boolean): Promise<Record<string, unknown>> {
    caller = { participantId: text(caller.participantId), executionId: text(caller.executionId), nativeThreadId: text(caller.nativeThreadId) }
    const authorize = (destination: ParticipantTarget, effect: 'communicate' | 'inspect' | 'attention', captureScope?: boolean) =>
      timeParticipantStage(timings, 'communication_authorize', () => this.owners.authorize(caller, destination, effect, captureScope))
    const deliver = (message: ParticipantCommunication) => timeParticipantStage(timings, 'communication_delivery', () =>
      this.deliver(message, undefined, undefined, timings))
    const request = record(input)
    const operation = text(request.operation)
    if (operation === 'send') {
      const { operationId, destination, body, attention, references } = sendRequest(request)
      // Never choose the sender's lane by an unverified destination. A retry
      // can reuse the operation id with a different recipient or body.
      const id = participantMessageId(caller, operationId)
      return this.ordered(() => [`author:${caller.executionId}`, id], async () => {
        const captureScope = destination.kind === 'responsibility'
          && destination.id === this.owners.formalOutcomes?.role1ResponsibilityId
        const authority = await authorize(destination, 'communicate', captureScope)
        const immutable = { author: caller, target: destination, body, attention, references: references ?? [] }
        const existing = await timeParticipantStage(timings, 'communication_store', () => this.records.load(id))
        if (existing) {
          assertMessage(existing, id)
          if (existing.body_digest !== participantDigest(immutable)) throw new Error('participant_communication_operation_conflict')
          await this.recordRetiredRecipient(existing, authority?.personal_recipient, timings)
          return { operation, ...deliveryReceipt(existing, authority?.personal_recipient), communication: participantMessage(existing), replay: true }
        }
        const message: ParticipantCommunication = { schema_version: 1, message_id: id, operation_id: operationId,
          body_digest: participantDigest(immutable), ...immutable, created_at: this.now(), deliveries: [], attention_notes: [] }
        if (captureScope) {
          const scope = authority?.formal_correspondence
          message.formal_correspondence = isObject(scope) ? structuredClone(scope) : null
        }
        if (destination.kind === 'participant' && isObject(authority?.personal_recipient) && authority.personal_recipient.reason === 'recipient_retired') {
          message.personal_recipient_retired = true
        }
        await this.save(message, timings)
        if (attention === 'report') {
          return { operation, ...deliveryReceipt(message, authority?.personal_recipient), communication: participantMessage(message), replay: false }
        }
        await deliver(message)
        // A transfer can commit between authorization and native resolution.
        let disposition = authority?.personal_recipient
        if (destination.kind === 'participant' && !message.personal_recipient_retired &&
            !message.deliveries.some(attempt => participantEffectiveInputOutcome(attempt).state !== 'unavailable')) {
          disposition = (await authorize(destination, 'communicate'))?.personal_recipient
          await this.recordRetiredRecipient(message, disposition, timings)
        }
        return { operation, ...deliveryReceipt(message, disposition), communication: participantMessage(message), replay: false }
      }, timings)
    }
    if (operation === 'read') {
      exactKeys(request, ['operation', 'message_id', 'receipt_only'], ['operation', 'message_id'])
      const message = await timeParticipantStage(timings, 'communication_store', () => this.load(text(request.message_id)))
      if (message.held_author) throw new Error('participant_communication_unavailable')
      if (request.receipt_only !== undefined && typeof request.receipt_only !== 'boolean') throw new Error('participant_request_invalid')
      if (request.receipt_only === true) {
        if (message.target.kind !== 'participant' || !isDeepStrictEqual(caller, message.author)) throw new Error('participant_communication_unavailable')
        const authority = await authorize(message.target, 'communicate')
        return { operation, ...deliveryReceipt(message, authority?.personal_recipient) }
      }
      const authority = await authorize(message.target, 'inspect')
      return { operation, ...deliveryReceipt(message, authority?.personal_recipient), communication: this.visibleMessage(message, authority?.personal_recipient) }
    }
    if (operation === 'list') {
      exactKeys(request, ['operation', 'target', 'after', 'limit', 'view', 'reference'], ['operation', 'target'])
      const destination = target(request.target)
      const authority = await authorize(destination, 'inspect')
      const limit = request.limit ?? 50
      if (!Number.isSafeInteger(limit) || Number(limit) < 1 || Number(limit) > 200) throw new Error('participant_page_limit_invalid')
      const after = request.after === undefined || request.after === null ? null : text(request.after)
      const { view, reference } = request
      if ((view !== undefined && view !== 'recent' && view !== 'reports')
          || (view === undefined && (reference !== undefined || after?.startsWith('mail.')))) throw new Error('participant_request_invalid')
      await this.ensureInitialized(timings)
      const indexed = this.messagesByTarget.get(`${destination.kind}:${destination.id}`)
      if (view !== undefined) {
        const { ids, next } = (indexed ?? new TargetMail()).page(view, reference, after, Number(limit))
        const page = ids.length ? await timeParticipantStage(timings, 'communication_store', () => this.records.loadMany(ids)) : []
        const groups = new Map<string, { reference: unknown; message_ids: string[] }>()
        const selection = reference === undefined ? undefined : participantCanonical(reference)
        const communications = page.map(({ id, value: message }) => {
          if (!message) throw new Error('participant_communication_unavailable')
          assertMessage(message, id)
          if (message.held_author || message.target.kind !== destination.kind || message.target.id !== destination.id
              || (view === 'reports' && message.attention !== 'report')) {
            throw new Error('participant_communication_custody_invalid')
          }
          for (const item of message.references) {
            const key = participantCanonical(item)
            let group = groups.get(key)
            if (!group) { group = { reference: item, message_ids: [] }; groups.set(key, group) }
            if (group.message_ids.at(-1) !== id) group.message_ids.push(id)
          }
          if (selection !== undefined && groups.get(selection)?.message_ids.at(-1) !== id) {
            throw new Error('participant_communication_custody_invalid')
          }
          return mailSummary(this.visibleMessage(message, authority?.personal_recipient))
        })
        return { operation, view, communications, reference_groups: [...groups.values()], next_cursor: next, has_more: next !== null,
          coverage: 'Newest retained messages by creation time and ID. Reference groups show exact supplied values on this page only. Refresh for new arrivals or changed handling. Read each original by message_id before relying on an excerpt. Attempts do not establish reading or action.' }
      }
      const candidateIds = indexed
        ? [...indexed.inventory.keys()].filter(id => after === null || id > after).sort()
        : []
      const pageLimit = Number(limit)
      const messages: ParticipantCommunication[] = []
      let consumed = after
      let hasMore = false
      const batchSize = pageLimit + 1
      for (let offset = 0; offset < candidateIds.length && !hasMore; offset += batchSize) {
        const loaded = await timeParticipantStage(timings, 'communication_store', () =>
          this.records.loadMany(candidateIds.slice(offset, offset + batchSize)))
        for (const { id, value: message } of loaded) {
          if (!message) throw new Error('participant_communication_unavailable')
          assertMessage(message, id)
          if (message.held_author || message.target.kind !== destination.kind || message.target.id !== destination.id) continue
          if (messages.length >= pageLimit) { hasMore = true; break }
          messages.push(this.visibleMessage(message, authority?.personal_recipient)); consumed = id
        }
      }
      return { operation, communications: messages, next_cursor: hasMore ? consumed : null, has_more: hasMore,
        coverage: 'Retained communication inventory in message-id order; this is not a chronological activity cursor.' }
    }
    if (operation === 'attention_note') {
      exactKeys(request, ['operation', 'message_id', 'text', 'carry_forward'], ['operation', 'message_id', 'text', 'carry_forward'])
      if (typeof request.carry_forward !== 'boolean') throw new Error('participant_request_invalid')
      const id = text(request.message_id)
      if (!/^[a-f0-9]{64}$/.test(id)) throw new Error('participant_custody_id_invalid')
      return this.ordered(() => this.directionKeys([id]), async () => {
        const message = await timeParticipantStage(timings, 'communication_store', () => this.load(id))
        if (message.held_author) throw new Error('participant_communication_unavailable')
        await authorize(message.target, 'attention')
        // Native helpers otherwise act under their parent's binding. Only
        // the Host can establish the actual root, never a request field.
        const handback = isHandback(message)
        if (handback && (internalHelper !== false || caller.participantId === message.target.id || request.carry_forward !== false)) {
          throw new Error('participant_handback_requires_supervising_root_note_without_delivery')
        }
        message.attention_notes.push({ author: { ...caller }, text: text(request.text), carry_forward: request.carry_forward as boolean,
          recorded_at: this.now(), ...(handback ? { root_author: true as const } : {}) })
        await this.save(message, timings)
        if (request.carry_forward) await deliver(message)
        return { operation, communication: this.visibleMessage(message), meaning: 'Attributed handling only; no scientific record, assignment or execution changed.' }
      }, timings)
    }
    throw new Error('participant_communication_operation_invalid')
  }

  private async recordRetiredRecipient(message: ParticipantCommunication, disposition: unknown, timings?: ParticipantTimings): Promise<void> {
    if (message.target.kind !== 'participant' || message.personal_recipient_retired || !isObject(disposition)
      || disposition.reason !== 'recipient_retired') return
    message.personal_recipient_retired = true
    delete message.awaiting_current_recipient
    await this.save(message, timings)
  }

  /** Only actual owner events chosen by the Host call this, not every tool completion. */
  async reportOwnerEvent(input: { owner: string; operation_id: string; target: ParticipantTarget; body: string; references?: unknown[] },
    attention: 'next_input' | 'report' = 'next_input'): Promise<ParticipantCommunication> {
    input = structuredClone(input)
    if (input.owner === HANDBACK_OWNER) throw new Error('participant_handback_owner_reserved')
    const id = participantDigest({ owner: text(input.owner), operation_id: text(input.operation_id) })
    const keys = input.owner === 'mission_organization' && input.target.kind === 'participant'
      ? [id, 'direction:' + input.target.id] : [id]
    return this.ordered(() => keys, () => this.recordOwnerMessage(input, attention))
  }

  async reportCommandFeedback(observation: CommandObservation, turnId: string, current: () => boolean,
    observedMs: number, conditions?: CommandConditions): Promise<boolean> {
    const { command, custodyId, rootThreadId, rootCustodyId, assignmentId } = observation
    const ref = { kind: 'unregistered_command_observation', assignment_id: assignmentId, execution_id: command.executionId,
      participant_id: command.participantId, root_thread_id: rootThreadId, root_custody_id: rootCustodyId,
      native_thread_id: command.nativeThreadId, custody_id: custodyId, turn_id: command.turnId,
      item_id: command.itemId, process_id: command.processId }
    const owner = COMMAND_FEEDBACK_OWNER
    const operation_id = participantDigest(ref)
    const id = participantDigest({ owner, operation_id })
    return this.ordered(() => [id], async () => {
      if (!current() || this.owners.ordinaryInputPaused?.()) return false
      const message = await this.recordOwnerMessage({ owner, operation_id, references: [ref],
        target: { kind: 'participant', id: command.participantId },
        body: 'The Host saw this unregistered command running at checks at least ' + Math.floor(observedMs / 60_000) + ' minutes apart. ' +
          (conditions ? commandConditions(conditions) : '') +
          'Its own cost, progress and time left are unknown. It may have finished or saved progress itself. ' +
          'An account switch can lose in-memory work without a checkpoint. The Host took no action. ' +
          'Inspect the original with rh_mission_calculation list using the referenced execution and native thread. ' +
          'Preserve results and avoid duplicate work. Consider the cheapest case, actual work count, measured cost and recovery before scaling.' },
      'next_input', { turnId, custodyId: rootCustodyId, current })
      return message.deliveries.some(d => participantEffectiveInputOutcome(d).state !== 'unavailable')
        || message.attention_notes.at(-1)?.carry_forward === false
    })
  }

  async reportResearchBlock(block: {
    operationId: string; responsibilityId: string; assignmentId: string; participantId: string
    executionId: string; turnId: string; status: 'failed' | 'interrupted'
  } & ({ deliveryId: string; launchId?: never } | { launchId: string; deliveryId?: never })): Promise<void> {
    const cause = block.status === 'failed' ? 'failed without a qualified automatic continuation'
      : 'was interrupted and the Host could not establish a safe next turn'
    await this.reportOwnerEvent({ owner: RESEARCH_BLOCK_OWNER, operation_id: block.operationId,
      target: { kind: 'responsibility', id: block.responsibilityId },
      body: `The Mission Host confirmed an execution block for researcher ${block.participantId} on assignment ${block.assignmentId}. ` +
        `The native turn ${cause}. The assignment remains active. This notice changes no assignment or hold.`,
      references: [{ kind: 'researcher_execution_block', execution_id: block.executionId, participant_id: block.participantId,
        assignment_id: block.assignmentId, turn_id: block.turnId,
        ...(block.launchId ? { succession_launch_id: block.launchId } : { last_delivery_id: block.deliveryId }) }] })
  }

  /** Record the original refusal even while stopping; queuing and replay never invoke native input. */
  async queueStoppedScientificCall(input: { recipient: ParticipantCaller; operationId: string; body: string; references: unknown[];
    completedRootTurn?: true; quotaHelperEvidence?: QuotaHelperEvidence }): Promise<void> {
    const recipient = exactRecipient(input.recipient)
    if (!Array.isArray(input.references)) throw new Error('participant_request_invalid')
    assertStoppedCallReference(input.references)
    const evidence = input.quotaHelperEvidence
    if (evidence !== undefined && (input.completedRootTurn || !validQuotaEvidence(evidence)
        || evidence.rootThreadId === recipient.nativeThreadId)) throw new Error('participant_request_invalid')
    // A registration (including its parent handoff) can add a previously
    // absent notice. Publish the fence before joining the shared queue.
    this.registeringNotices++
    try {
      await this.serial(async () => {
        await this.recordOwnerMessage({ owner: input.completedRootTurn ? COMPLETED_TURN_OWNER : STOPPED_CALL_OWNER, operation_id: input.operationId,
          target: { kind: 'participant', id: recipient.participantId }, held_author: recipient,
          body: input.body, references: structuredClone(input.references), ...(evidence ? { quota_helper_evidence: evidence } : {}) }, 'normal')
        if (evidence) {
          try { await this.recordOwnerMessage(quotaHandoffMessage(recipient, evidence, input.references), 'normal') }
          catch (error) { this.initialized = false; throw error }
        }
      })
    } finally { this.registeringNotices-- }
  }

  private noAuthorNotices(key: string): boolean {
    return this.initialized && this.registeringNotices === 0 && !this.pendingByTarget.has(key)
  }

  /** Presence only. No native input or message-body read is needed on a warm index. */
  async hasPendingStoppedScientificCalls(recipient: ParticipantCaller): Promise<boolean> {
    const key = stoppedAuthorKey(exactRecipient(recipient))
    if (this.noAuthorNotices(key)) return false
    if (this.initialized && !this.exclusive) return this.pendingByTarget.has(key)
    return this.serial(async () => this.pendingByTarget.has(key))
  }

  /** The Host supplies a held member or the original helper's organically active turn. */
  async deliverStoppedScientificCalls(recipient: ParticipantCaller, activeHelperTurn?: ParticipantActiveHelperTurn): Promise<void> {
    const author = exactRecipient(recipient)
    const opportunity = { author, activeHelperTurn: activeHelperTurn === undefined ? undefined : exactHelperTurn(activeHelperTurn) }
    const key = stoppedAuthorKey(author)
    if (this.noAuthorNotices(key)) return
    // Registration (including a recovered parent notice) remains a fence.
    // Once registered, read only the exact author's records. A normal
    // opportunity for that same original must share their delivery order.
    await this.ordered(() => this.pendingByTarget.ids(key), async selected => {
      for (const id of this.pendingByTarget.ids(key)) {
        if (selected.has(id)) await this.deliver(await this.load(id), undefined, opportunity)
      }
    })
  }

  /** Preserve prior receipts for inspection and uncertain-input reconciliation.
   * Only an actionable stage in the current shared Store follows the responsibility. */
  async reconcileProofAttention(missionId: string, notices: Role1ProofNotice[]): Promise<void> {
    const recipient: ParticipantTarget = { kind: 'responsibility', id: role1ResponsibilityId(missionId) }
    const wanted = new Map(notices.map(notice => [participantDigest({ owner: PROOF_OWNER, operation_id: notice.operationId }), notice]))
    // The scheduler revisits the same actionable proofs while a case is open.
    // Only membership changes retire/reactivate records. Pending notices and
    // input opportunities for the same proof still share the exact receipt.
    if (this.initialized && !this.exclusive && !this.pendingProofSets.size &&
        !this.currentProofMessages.size && !wanted.size) return
    const apply = async () => {
      for (const id of this.currentProofMessages) {
        if (wanted.has(id)) continue
        this.currentProofMessages.delete(id)
        this.acceptedCarried.delete(id)
        this.pendingByTarget.update(`responsibility:${recipient.id}`, id, false)
        this.continuingByResponsibility.update(recipient.id, id, false)
      }
      const pending = new Set(this.pendingByTarget.ids(`responsibility:${recipient.id}`))
      for (const [id, notice] of wanted) {
        if (this.currentProofMessages.has(id)) {
          if (!pending.has(id)) continue
          const message = await this.load(id)
          const last = message.deliveries.at(-1)
          if (message.awaiting_current_recipient || !last || participantEffectiveInputOutcome(last).state === 'uncertain') {
            await this.deliver(message)
          }
          continue
        }
        this.currentProofMessages.add(id)
        try {
          await this.recordOwnerMessage({ owner: PROOF_OWNER, operation_id: notice.operationId, target: recipient,
            body: notice.body, references: notice.references }, 'next_input')
        } catch (error) {
          this.currentProofMessages.delete(id)
          throw error
        }
      }
    }
    // Reserve the membership change and all receipts that can be retired or
    // reactivated together. Earlier requests may still be awaiting a lane and
    // not yet visible in currentProofMessages. Neither a new case nor its
    // withdrawal should fence an unrelated investigator or reviewer.
    const incoming = [...wanted.keys()]
    this.pendingProofSets.add(incoming)
    try {
      await this.ordered(() => ['proof-membership', ...this.currentProofMessages,
        ...[...this.pendingProofSets].flat()], apply)
    } finally { this.pendingProofSets.delete(incoming) }
  }

  /** The private control socket supplies the operator identity. A routine request follows
   * the responsibility until first delivery, including while its previous holder is paused. */
  async sendRole1Request(missionId: string, operationId: string, body: string, references: unknown[]) {
    const message = await this.sendOwnerMessage({ owner: OPERATOR, operation_id: operationId,
      target: { kind: 'responsibility', id: role1ResponsibilityId(missionId) }, body, references }, 'normal')
    return operatorReceipt(missionId, operationId, message)
  }

  async readRole1Request(missionId: string, operationId: string) {
    const id = participantDigest({ owner: OPERATOR, operation_id: operationId })
    let message: ParticipantCommunication | null
    try { message = await this.records.readExisting(id) }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error; message = null }
    if (!message) return { mission_id: missionId, responsibility_id: role1ResponsibilityId(missionId),
      operation_id: operationId, status: 'not_found' as const }
    assertMessage(message, id)
    return operatorReceipt(missionId, operationId, message)
  }

  /** Finish any presentations accepted before the runtime closed operator admission. */
  drain(): Promise<void> {
    return this.active.size ? Promise.all([this.queue, ...this.active]).then(() => undefined) : this.queue
  }

  private async sendOwnerMessage(input: OwnerMessageInput,
    attention: 'normal' | 'next_input'): Promise<ParticipantCommunication> {
    const id = participantDigest({ owner: text(input.owner), operation_id: text(input.operation_id) })
    return this.ordered(() => [id], () => this.recordOwnerMessage(input, attention))
  }

  private async recordOwnerMessage(input: OwnerMessageInput,
    attention: ParticipantCommunication['attention'], command?: CommandOpportunity): Promise<ParticipantCommunication> {
    const author = { owner: text(input.owner), operation_id: text(input.operation_id) }
    const id = participantDigest(author)
    const immutable = { author, target: target(input.target), body: text(input.body), attention, references: input.references ?? [],
      ...(input.held_author ? { held_author: input.held_author } : {}),
      ...(input.quota_helper_evidence ? { quota_helper_evidence: input.quota_helper_evidence } : {}) }
    const presentNow = !input.held_author && attention !== 'report'
    const existing = await this.records.load(id)
    if (existing) {
      assertMessage(existing, id)
      // A later software release can improve the framing for future proof
      // notices. This exact event keeps its original wording and receipt.
      // Identical helper retries retain distinct original-call receipts. The root already has
      // its pointer to the first exact submission for this author and semantic request.
      const retained = input.owner === PROOF_OWNER || input.owner === RESEARCH_BLOCK_OWNER || input.owner === COMMAND_FEEDBACK_OWNER
        ? { ...immutable, body: existing.body }
        : input.owner === QUOTA_EVIDENCE_OWNER ? { ...immutable, references: existing.references } : immutable
      if (existing.body_digest !== participantDigest(retained)) throw new Error('participant_communication_operation_conflict')
      this.remember(existing)
      if (presentNow) await this.deliver(existing, undefined, undefined, undefined, command)
      return existing
    }
    const message: ParticipantCommunication = { schema_version: 1, message_id: id, operation_id: input.operation_id,
      body_digest: participantDigest(immutable), ...immutable, created_at: this.now(), deliveries: [], attention_notes: [] }
    if (attention === 'report') assertMessage(message, id)
    await this.save(message)
    if (presentNow) await this.deliver(message, undefined, undefined, undefined, command)
    return message
  }

  private isFormalHandoff(message: ParticipantCommunication, recipient: ParticipantDeliveryTarget): boolean {
    const owner = this.owners.formalOutcomes
    if (!owner || 'owner' in message.author || message.target.kind !== 'responsibility'
        || message.target.id !== owner.role1ResponsibilityId || message.formal_correspondence === null) return false
    const scope = message.formal_correspondence
    if (scope !== undefined) return typeof scope.addressed_holder_id === 'string'
      && scope.addressed_holder_id !== recipient.participantId
    // A legacy envelope needs a previous addressee to establish this is a handoff.
    // An execution restart of the same participant does not establish succession.
    return message.deliveries.some(attempt => attempt.target.participantId !== recipient.participantId)
  }

  private async subsequentFormalOutcome(message: ParticipantCommunication, recipient: ParticipantDeliveryTarget): Promise<JsonObject | null> {
    if ('owner' in message.author || !this.owners.formalOutcomes) return null
    const scope = message.formal_correspondence
    try {
      const outcome = await this.owners.formalOutcomes.read({
        sender: { participant_id: message.author.participantId, execution_id: message.author.executionId,
          native_thread_id: message.author.nativeThreadId },
        sent_at: message.created_at, ...(scope ? { scope } : {}),
      })
      if (!isObject(outcome) || typeof outcome.addressed_holder_id !== 'string' || !outcome.addressed_holder_id
          || outcome.addressed_holder_id === recipient.participantId
          || (scope && scope.addressed_holder_id !== outcome.addressed_holder_id)
          || !['triage', 'review', 'decision'].includes(String(outcome.kind)) || typeof outcome.disposition !== 'string'
          || typeof outcome.record_handle !== 'string' || !outcome.record_handle.startsWith('evidence:')
          || (outcome.kind === 'triage' ? outcome.case_handle !== null : typeof outcome.case_handle !== 'string')
          || typeof outcome.candidate_handle !== 'string' || !outcome.candidate_handle.startsWith('candidate:')
          || !Array.isArray(outcome.objections) || !Array.isArray(outcome.subsequent_records)) return null
      return { meaning: 'Later formal record for the sender’s original assignment. Other matters in the original message retain their own status.',
        ...outcome }
    } catch {
      // Optional historical evidence cannot block presentation of the original.
      return null
    }
  }

  private async deliver(message: ParticipantCommunication, opportunityExecutionId?: string,
    authorOpportunity?: { author: ParticipantCaller; activeHelperTurn?: ParticipantActiveHelperTurn }, timings?: ParticipantTimings,
    command?: CommandOpportunity): Promise<void> {
    const snapshot = this.directions.get(message.message_id)
    const directionChanged = () => snapshot !== undefined && this.owners.workRevision?.(snapshot.kind, snapshot.id) !== snapshot.revision
    if (directionChanged()) {
      // Retain the original and its receipt. Drop only fresh presentation
      // eligibility. Any uncertain attempt keeps its reconciliation entry.
      this.remember(message)
      return
    }
    if (isHandback(message) || !this.ownerEventCurrent(message, undefined, command) || message.personal_recipient_retired) return
    if (command && message.deliveries.some(d => participantEffectiveInputOutcome(d).state !== 'unavailable')) return
    if (message.attention === 'report' && message.attention_notes.at(-1)?.carry_forward !== true) return
    // This is a historical ambiguity. Keep it visible on the original,
    // without treating it as an in-flight request of a new Session.
    if (message.deliveries.some(d => d.reconciliation?.state === 'uncertain')) return
    const activeOriginal = !authorOpportunity && naturalRootNotice(message)
    if (!activeOriginal && !isDeepStrictEqual(message.held_author, authorOpportunity?.author)) return
    const recipient = authorOpportunity ? { ...authorOpportunity.author, acceptsInput: true } :
      await timeParticipantStage(timings, 'delivery_resolve', () => this.owners.resolve(message.target))
    if (activeOriginal && (!recipient || recipient.participantId !== message.held_author!.participantId
      || recipient.executionId !== message.held_author!.executionId || recipient.nativeThreadId !== message.held_author!.nativeThreadId)) return
    if (opportunityExecutionId !== undefined && recipient?.executionId !== opportunityExecutionId) return
    if (!authorOpportunity && message.attention_notes.at(-1)?.carry_forward === false) return
    const prior = recipient ? message.deliveries.filter((item) => item.target.executionId === recipient.executionId).at(-1) : undefined
    const researchBlock = 'owner' in message.author && message.author.owner === RESEARCH_BLOCK_OWNER
    if (researchBlock && message.deliveries.some(item => item !== prior && participantEffectiveInputOutcome(item).state === 'uncertain')) return
    if (prior && participantEffectiveInputOutcome(prior).state === 'accepted') {
      if (message.awaiting_current_recipient) { delete message.awaiting_current_recipient; await this.save(message, timings) }
      return
    }
    // Ordinary correspondence remains inspectable, but is not a perpetual succession
    // interruption. Explicit timely matters or a participant's carry-forward note
    // stay eligible until their handling changes; no mandatory acknowledgement.
    if (!prior && message.attention === 'normal' && message.attention_notes.at(-1)?.carry_forward !== true) {
      if (message.deliveries.some(item => participantEffectiveInputOutcome(item).state === 'accepted')) {
        if (message.awaiting_current_recipient) { delete message.awaiting_current_recipient; await this.save(message, timings) }
        return
      }
      // A different holder cannot settle whether the original operator request already reached Role1.
      if ('owner' in message.author && message.author.owner === OPERATOR
        && message.deliveries.some(item => participantEffectiveInputOutcome(item).state === 'uncertain')) return
    }
    if (!recipient || !recipient.acceptsInput) {
      if (!message.awaiting_current_recipient) { message.awaiting_current_recipient = true; await this.save(message, timings) }
      return
    }
    if (prior && participantEffectiveInputOutcome(prior).state === 'uncertain') {
      if (opportunityExecutionId !== undefined) return
      const outcome = await timeParticipantStage(timings, 'delivery_reconcile', () => this.owners.reconcile(prior.target, prior.delivery_id,
        prior.native_prepared === undefined ? undefined : { text: prior.presentation!, locator: prior.native_prepared }, prior.active_helper_turn))
      // Persist a known rejection before any future presentation. An author
      // might have just this one delivery opportunity. Missing evidence
      // never establishes non-submission.
      if (outcome.state !== 'uncertain') {
        prior.outcome = outcome
        if (outcome.state === 'accepted') delete message.awaiting_current_recipient
        await this.save(message, timings)
      }
      if (!authorOpportunity || outcome.state !== 'unavailable') return
    }
    // Held-author input has its own admission. Do not touch that traffic or
    // reconciliation of prior attempts. An interrupted turn cannot be woken
    // by ordinary mail, but even trying can cancel its only authorized restart.
    const defer = () => !authorOpportunity && this.owners.deferOrdinaryInput?.(recipient)
    if (defer()) {
      if (!message.awaiting_current_recipient) { message.awaiting_current_recipient = true; await this.save(message, timings) }
      return
    }
    // Fingerprinted IDs include a kind before the first colon; legacy IDs are bare
    // digests. A retry with a tagged ID must reuse the bytes it authenticated.
    const changed = () => snapshot ? directionChanged()
      : (researchBlock || command) && (!this.ownerEventCurrent(message, recipient, command) || this.owners.ordinaryInputPaused?.())
    if (changed()) {
      if (snapshot) this.remember(message)
      return
    }
    const formalHandoff = this.isFormalHandoff(message, recipient)
    const established = formalHandoff || prior?.delivery_id.includes(':') ? prior?.presentation : undefined
    const formalOutcome = formalHandoff && established === undefined ? await this.subsequentFormalOutcome(message, recipient) : null
    const presentation = established ?? JSON.stringify(message.held_author ? { kind: 'stopped_scientific_call', body: message.body,
      original_read: message.references[0] } : { kind: 'participant_communication', message_id: message.message_id,
      author: message.author, target: message.target, body: message.body, references: message.references,
      requested_attention: message.attention, prior_attention: message.attention_notes,
      ...(formalOutcome ? { subsequent_formal_outcome: formalOutcome } : {}),
      meaning: 'Attributed communication, not mathematical certification or a change of governing assignment.' })
    const deliveryId = prior?.delivery_id ?? nativeCommunicationDeliveryId(message, recipient.executionId, presentation)
    const attempt: ParticipantCommunication['deliveries'][number] = { delivery_id: deliveryId, target: recipient, attempted_at: this.now(), presentation,
      ...(authorOpportunity?.activeHelperTurn ? { active_helper_turn: authorOpportunity.activeHelperTurn } : {}),
      outcome: { state: 'uncertain' as const, reason: 'presentation_outcome_not_yet_reconciled' } as ParticipantInputOutcome }
    // Intent is durable before the native mutation. A crash after submission must not duplicate input.
    message.deliveries.push(attempt)
    await this.save(message, timings)
    const admission = authorOpportunity?.activeHelperTurn ? { activeHelperTurn: authorOpportunity.activeHelperTurn }
      : authorOpportunity ? { requireHeld: true as const } : command ? { requireActiveTurn: command } : {}
    try {
      // A hold, assignment change or transfer can win during the durable intent write.
      if (changed()) {
        attempt.outcome = { state: 'unavailable', reason: snapshot ? 'direction_not_current_before_presentation'
          : command ? 'command_or_recipient_changed' : 'research_block_or_recipient_changed' }
      } else if (defer()) {
        // Admission can start while we persist the delivery intent. No native
        // submission occurred. Preserve this ID and presentation for retry.
        attempt.outcome = { state: 'unavailable', reason: 'recipient_resuming_interrupted_turn' }
      } else attempt.outcome = await timeParticipantStage(timings, 'delivery_present', () =>
        this.owners.present(recipient, { deliveryId, text: presentation, ...admission }, locator =>
          timeParticipantStage(timings, 'delivery_prepare', async () => {
            record(locator)
            if (attempt.native_prepared !== undefined && participantCanonical(attempt.native_prepared) !== participantCanonical(locator)) {
              throw new Error('participant_communication_prepared_input_changed')
            }
            attempt.native_prepared = structuredClone(locator)
            await this.save(message, timings)
          })))
    }
    catch { attempt.outcome = { state: 'uncertain', reason: 'presentation_reply_unavailable' } }
    if (attempt.outcome.state === 'accepted') delete message.awaiting_current_recipient
    await this.save(message, timings)
  }

  /** Settles only previously attempted original input, including an old holder's
   * attempt after responsibility moved. Pause and attention disposition cannot
   * erase that outcome or require fresh cognitive presentation to recover it. */
  async reconcileExecutionDeliveries(executionId: string): Promise<void> {
    await this.serial(() => this.reconcileOriginals(executionId))
  }

  private async reconcileOriginals(executionId: string, selected?: ReadonlySet<string>): Promise<void> {
    for (const id of this.uncertainByExecution.ids(executionId)) {
      if (selected && !selected.has(id)) continue
      const message = await this.load(id)
      let changed = false
      for (const attempt of message.deliveries) {
        if (attempt.target.executionId !== executionId || attempt.reconciliation || attempt.outcome.state !== 'uncertain') continue
        if (message.held_author && (attempt !== message.deliveries.at(-1) || (!naturalRootNotice(message) && !attempt.active_helper_turn))) continue
        const result = await this.owners.reconcile(attempt.target, attempt.delivery_id,
          attempt.native_prepared === undefined ? undefined : { text: attempt.presentation!, locator: attempt.native_prepared }, attempt.active_helper_turn,
          'owner' in message.author && message.author.owner === COMMAND_FEEDBACK_OWNER)
        if (result.state !== 'uncertain') { attempt.outcome = result; changed = true }
      }
      if (changed) await this.save(message)
    }
  }

  /** Never infer rejection or acceptance from power loss. Validate the sole
   * normal, unprepared attempt against its original target and rendering. */
  async preserveLostPresentation(input: LostPresentation, mode: 'inspect' | 'apply' | 'read', recovery?: ParticipantRecoveryReference) {
    if (mode !== 'inspect') validateParticipantRecoveryReference(recovery)
    const verify = async () => {
      const message = await this.records.readExisting(input.messageId)
      if (!message) throw new Error('participant_lost_presentation_missing')
      assertMessage(message, input.messageId)
      const attempt = message.deliveries[input.attemptIndex]
      if (!attempt || input.attemptIndex !== 0 || !eligibleLostPresentation(message, attempt)
        || attempt.target.executionId !== input.executionId || attempt.target.nativeThreadId !== input.nativeThreadId
        || attempt.target.participantId !== input.participantId || attempt.delivery_id !== input.deliveryId) {
        throw new Error('participant_lost_presentation_changed')
      }
      const {reconciliation, ...original} = attempt
      if (participantDigest(original) !== input.expectedAttemptSha256) throw new Error('participant_lost_presentation_changed')
      if (mode === 'inspect') return
      const expected = {state:'uncertain' as const, reason:'presentation_unconfirmed_at_physical_session_loss' as const, recovery:recovery!}
      if (mode === 'apply' && !reconciliation) {
        attempt.reconciliation = expected
        await this.save(message)
      } else if (!isDeepStrictEqual(reconciliation,expected)) throw new Error('participant_lost_presentation_receipt_changed')
    }
    // Cold verification needs only this immutable delivery, never an inbox rebuild.
    if (mode === 'apply') await this.serial(verify)
    else await verify()
  }

  /** Called only by the stopped recovery owner after joining the actual negative PREPARE response.
   * This records its disposition, never presents it or rewrites the original attempt. */
  async reconcileStoppedPreparation(input: { messageId: string; deliveryId: string; attemptIndex: number;
    expectedAttemptSha256: string; executionId: string; nativeThreadId: string; presentationSha256: string;
    recovery: ParticipantRecoveryReference }): Promise<void> {
    input = structuredClone(input)
    validateParticipantRecoveryReference(input.recovery)
    if (!Number.isSafeInteger(input.attemptIndex) || input.attemptIndex < 0
        || !/^[a-f0-9]{64}$/.test(input.expectedAttemptSha256) || !/^[a-f0-9]{64}$/.test(input.presentationSha256)) {
      throw new Error('participant_communication_recovery_request_invalid')
    }
    const recovery = structuredClone(input.recovery)
    await this.serial(async () => {
      const message = await this.load(input.messageId)
      const attempt = message.deliveries[input.attemptIndex]
      if (!attempt || attempt.delivery_id !== input.deliveryId || attempt.target.executionId !== input.executionId
          || attempt.target.nativeThreadId !== input.nativeThreadId || attempt.outcome.state !== 'uncertain'
          || attempt.native_prepared !== undefined || typeof attempt.presentation !== 'string'
          || createHash('sha256').update(attempt.presentation).digest('hex') !== input.presentationSha256) {
        throw new Error('participant_communication_recovery_attempt_changed')
      }
      const { reconciliation: _reconciliation, ...original } = attempt
      if (participantDigest(original) !== input.expectedAttemptSha256) throw new Error('participant_communication_recovery_attempt_changed')
      const resolution: ParticipantPreparationReconciliation = { state: 'unavailable', reason: 'native_prepare_not_admitted', recovery }
      if (attempt.reconciliation !== undefined) {
        if (!isDeepStrictEqual(attempt.reconciliation, resolution)) throw new Error('participant_communication_recovery_conflict')
        return
      }
      attempt.reconciliation = resolution
      assertMessage(message, input.messageId)
      await this.save(message)
    })
  }

  /** Exact internal owner read, without directory creation, queue initialization or delivery. */
  async readStoppedPreparation(messageId: string, deliveryId: string, attemptIndex: number): Promise<ParticipantCommunication['deliveries'][number]> {
    if (!Number.isSafeInteger(attemptIndex) || attemptIndex < 0) throw new Error('participant_communication_recovery_request_invalid')
    const message = await this.records.readExisting(messageId)
    if (!message) throw new Error('participant_communication_unavailable')
    assertMessage(message, messageId)
    const attempt = message.deliveries[attemptIndex]
    if (!attempt || attempt.delivery_id !== deliveryId) throw new Error('participant_communication_recovery_attempt_changed')
    return structuredClone(attempt)
  }

  /** Enumerate exact retained attempts for one stopped execution, including earlier attempts
   * needed to disambiguate a native request. The runtime lease excludes concurrent writers. */
  async readStoppedExecutionPreparations(executionId: string): Promise<Array<{ messageId: string; deliveryId: string;
    attemptIndex: number; attempt: ParticipantCommunication['deliveries'][number] }>> {
    return this.readStoppedPreparationsFor(new Set([text(executionId)]))
  }

  /** Inspect independently held families in one pass over the shared delivery records. */
  async readStoppedPreparationsFor(executionIds: ReadonlySet<string>): Promise<Array<{ messageId: string; deliveryId: string;
    attemptIndex: number; attempt: ParticipantCommunication['deliveries'][number] }>> {
    const attempts: Array<{ messageId: string; deliveryId: string; attemptIndex: number;
      attempt: ParticipantCommunication['deliveries'][number] }> = []
    const ids = await this.records.idsExisting()
    if (ids.length === 0) return attempts
    await this.records.visitMany(ids, (messageId, message) => {
      if (!message) throw new Error('participant_communication_changed_during_stopped_read')
      assertMessage(message, messageId)
      for (const [attemptIndex, attempt] of message.deliveries.entries()) {
        if (executionIds.has(attempt.target.executionId)) attempts.push({ messageId, deliveryId: attempt.delivery_id,
          attemptIndex, attempt: structuredClone(attempt) })
      }
    }, { existingOnly: true })
    return attempts
  }

  async onParticipantInputOpportunity(opportunity: ParticipantInputOpportunity): Promise<void> {
    const direct = `participant:${opportunity.participantId}`
    const responsibility = opportunity.responsibilityId === null ? undefined : `responsibility:${opportunity.responsibilityId}`
    // A new send publishes to the index before its first live address lookup.
    // No absent entry needs a second delivery here. A queued lifecycle change
    // may still create one, so never skip its ordered reconciliation.
    if (this.initialized && !this.exclusive && !this.uncertainByExecution.has(opportunity.executionId) &&
        !this.pendingByTarget.has(direct) && (!responsibility || !this.pendingByTarget.has(responsibility))) return
    await this.ordered(() => this.directionKeys([
      ...this.uncertainByExecution.ids(opportunity.executionId),
      ...this.pendingByTarget.ids(direct, responsibility),
    ]), async selected => {
      // Recheck after any in-flight presentation has settled. A new receipt
      // outside this selection makes its own first live lookup.
      if (!selected.size) return
      await this.reconcileOriginals(opportunity.executionId, selected)
      for (const id of this.pendingByTarget.ids(direct, responsibility)) {
        if (!selected.has(id)) continue
        // A queued opportunity can outlive its turn and cross a pause.
        // Keep its pending entries for the next real input opportunity.
        if (this.owners.ordinaryInputPaused?.()) break
        await this.deliver(await this.load(id), opportunity.executionId)
      }
    })
  }

  async onResponsibilityChanged(responsibilityId: string): Promise<void> {
    await this.serial(async () => {
      // A new maintenance scope and a cold start both republish a responsibility.
      // A single live address can rule out repeat work for prior acceptances,
      // including while input is held. Actual deliveries still resolve afresh.
      let observed: ParticipantDeliveryTarget | null | undefined
      for (const id of this.continuingByResponsibility.ids(responsibilityId)) {
        const accepted = this.acceptedCarried.get(id)
        if (accepted) {
          if (observed === undefined) {
            try { observed = await this.owners.resolve({ kind: 'responsibility', id: responsibilityId }) }
            catch { observed = null } // Preserve the normal durable pending path on an unavailable read.
          }
          if (observed && observed.participantId === accepted.participantId
              && observed.executionId === accepted.executionId && observed.nativeThreadId === accepted.nativeThreadId) continue
        }
        const message = await this.load(id)
        if (message.target.kind === 'responsibility' && message.target.id === responsibilityId) {
          if (!this.ownerEventCurrent(message)) { this.remember(message); continue }
          // Preserve the pending transition before resolution. A temporarily
          // absent/restricted successor or failed owner read must not lose it.
          if (!message.awaiting_current_recipient) { message.awaiting_current_recipient = true; await this.save(message) }
          await this.deliver(message)
        }
      }
    })
  }
}
