import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { projectVisibleParticipantItem, type VisibleParticipantItem } from '../../../packages/codex-thread-core/dist/visible-participant-item.js'
import type { ManagedParticipantItemPage, ManagedParticipantItemPageRequest } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { NativeOperationSource, ParticipantOperationState } from './participant-results.js'

interface Principal { participant_id: string | null; execution_id: string | null; native_thread_id: string | null }
export interface A1ScientificSource {
  stage: 'candidate' | 'triage' | 'review' | 'decision'
  candidate_ref: { candidate_id: string; revision: number; payload_sha256: string }
  scientific_ref: { identity: string; revision: number; payload_sha256: string }
  submitter: Principal
  author: Principal | null
  publisher: Principal | null
  author_operation_id: string | null
  project_commit?: number
  recorded_at?: string
}
export type A1VisibleActor = NativeOperationSource & { principal: ParticipantBinding; operationId: string }
type Status = 'completed' | 'interrupted' | 'failed' | 'inProgress' | null
export interface A1ArchiveInputs {
  scientific(operationId: string): Promise<A1ScientificSource[]>
  original(binding: ParticipantBinding, operationId: string): Promise<ParticipantOperationState>
  items(actor: A1VisibleActor, selection: ManagedParticipantItemPageRequest): Promise<ManagedParticipantItemPage>
  turnStatus(actor: A1VisibleActor): Promise<Status>
}
type TextInTurn = VisibleParticipantItem & { position: number }
type Member = {
  role: 'submitting_agent' | 'original_candidate_author' | `original_candidate_author_${number}`
  actor: A1VisibleActor
  turnSealed: boolean
  priorPages: number
  priorCursor: string | null
  lastEarlierSummary: { turnId: string; itemId: string; page: number } | null
  priorStatus: 'pending' | 'through_start_of_selected_turn' | 'selected_turn_missing'
}
type Entry = {
  schema: 'rh.private_a1_visible_account.v1'
  missionId: string
  actor: A1VisibleActor
  scientific: A1ScientificSource | null
  awaitRemainingEffects: boolean
  scientificRecords: Array<{ source: A1ScientificSource; authorLocator: Entry['authorLocator']; authorMember: string | null }>
  authorLocator: 'pending' | 'same_operation' | 'retained' | 'unavailable' | 'separate_candidate_record'
  members: Member[]
  status: 'awaiting_scientific_receipt' | 'collecting' | 'retained' | 'no_a1_effect'
}

const digest = (value: string) => createHash('sha256').update(value).digest('hex')
const map = (value: unknown): JsonObject => value && typeof value === 'object' && !Array.isArray(value) ? value as JsonObject : {}
const missing = (error: unknown) => (error as NodeJS.ErrnoException).code === 'ENOENT'

async function store(directory: string, name: string, value: unknown): Promise<void> {
  const created = await fs.mkdir(directory, { recursive: true, mode: 0o700 })
  if (created) {
    for (let current = directory; ; current = path.dirname(current)) {
      const parent = await fs.open(path.dirname(current), 'r')
      try { await parent.sync() } finally { await parent.close() }
      if (current === created) break
    }
  }
  const temporary = path.join(directory, '.' + randomUUID())
  const handle = await fs.open(temporary, 'wx', 0o600)
  try {
    try { await handle.writeFile(JSON.stringify(value) + '\n'); await handle.sync() } finally { await handle.close() }
    await fs.rename(temporary, path.join(directory, name))
    const dir = await fs.open(directory, 'r')
    try { await dir.sync() } finally { await dir.close() }
  } finally { await fs.rm(temporary, { force: true }) }
}

export function a1ArchiveIntent(tool: string, args: JsonObject, grant: JsonObject | null): boolean {
  if (tool === 'rh_formal_attempt') return true
  if (tool === 'rh_mission') {
    const input = map(args.input)
    if (args.operation === 'record_candidate') return Object.hasOwn(input, 'complete_target_claim')
    return args.operation === 'synthesize' && Array.isArray(input.consequences) && input.consequences.some(consequence =>
      map(consequence).kind === 'candidate' && Object.hasOwn(map(map(consequence).candidate), 'complete_target_claim'))
  }
  if (args.mode !== 'submit') return false
  if (tool === 'rh_mission_a1_review') return true
  return tool === 'rh_mission_admission' && String(map(grant?.case_ref).evidence_id).startsWith('evidence:complete-claim-admission-case:')
}

function member(role: Member['role'], actor: A1VisibleActor): Member {
  return { role, actor, turnSealed: false, priorPages: 0, priorCursor: null, lastEarlierSummary: null, priorStatus: 'pending' }
}

function asBinding(principal: Principal | null): ParticipantBinding | null {
  return principal?.participant_id && principal.execution_id && principal.native_thread_id ?
    { participantId: principal.participant_id, executionId: principal.execution_id, nativeThreadId: principal.native_thread_id } : null
}

/** One Host owns this runtime. Private files have no model, search, alert or publication surface. */
export class ParticipantA1Archive {
  private readonly pending = new Map<string, Entry>()
  private initialized: Promise<void> | null = null
  private active: Promise<void> | null = null
  private readonly issues = new Map<string, string>()
  constructor(private readonly root: string, private readonly missionId: string, private readonly inputs: A1ArchiveInputs) {}

  private dir(id: string): string { return path.join(this.root, digest(this.missionId + '\0' + id)) }
  private save(entry: Entry): Promise<void> { return store(this.dir(entry.actor.operationId), 'account.json', entry) }

  private async load(): Promise<void> {
    let directories
    try { directories = await fs.readdir(this.root, { withFileTypes: true }) } catch (error) { if (missing(error)) return; throw error }
    for (const directory of directories) {
      if (!directory.isDirectory() || !/^[a-f0-9]{64}$/.test(directory.name)) continue
      let value: Entry
      try { value = JSON.parse(await fs.readFile(path.join(this.root, directory.name, 'account.json'), 'utf8')) } catch (error) {
        if (missing(error)) continue
        throw error
      }
      if (value.schema !== 'rh.private_a1_visible_account.v1' || value.missionId !== this.missionId
        || this.dir(value.actor.operationId) !== path.join(this.root, directory.name)) throw new Error('a1_archive_identity_mismatch')
      if (value.status !== 'retained' && value.status !== 'no_a1_effect') this.pending.set(value.actor.operationId, value)
    }
  }
  private init(): Promise<void> { return this.initialized ??= this.load().catch(error => { this.initialized = null; throw error }) }

  async track(actor: A1VisibleActor): Promise<void> {
    await this.init()
    const dir = this.dir(actor.operationId)
    try {
      const old: Entry = JSON.parse(await fs.readFile(path.join(dir, 'account.json'), 'utf8'))
      if (old.missionId !== this.missionId || old.actor.threadId !== actor.threadId || old.actor.turnId !== actor.turnId
        || old.actor.callId !== actor.callId || old.actor.operationId !== actor.operationId) throw new Error('a1_archive_replay_source_changed')
      return
    } catch (error) { if (!missing(error)) throw error }
    const entry: Entry = { schema: 'rh.private_a1_visible_account.v1', missionId: this.missionId, actor,
      scientific: null, awaitRemainingEffects: false, scientificRecords: [], authorLocator: 'pending', members: [], status: 'awaiting_scientific_receipt' }
    this.pending.set(actor.operationId, entry)
    await this.save(entry)
  }

  issue(id: string, label: string): void {
    if (this.issues.get(id) !== label) process.stderr.write(JSON.stringify({ subsystem: 'private_a1_archive', operation_id: id, issue: label }) + '\n')
    this.issues.set(id, label)
  }
  status(): JsonObject { return { pending: this.pending.size, issues: Object.fromEntries(this.issues) } }

  refresh(): Promise<void> {
    return this.active ??= this.refreshAll().catch(() => this.issue('archive', 'private_archive_unavailable')).finally(() => { this.active = null })
  }
  async finishAvailableHistory(): Promise<void> {
    // A terminal Mission may be the last opportunity to finish scanning preceding
    // turns. Revisit a native turn once and drain only demonstrably advancing pages.
    await this.refresh()
    let progress = true
    while (progress) {
      const pages = new Map([...this.pending].map(([id, entry]) => [id, entry.members.map(m => m.priorPages).join(',')]))
      if (![...this.pending.values()].some(e => e.members.some(m => m.priorStatus === 'pending'))) break
      await this.refresh()
      progress = [...this.pending].some(([id, e]) => pages.get(id) !== e.members.map(m => m.priorPages).join(','))
    }
  }

  private async refreshAll(): Promise<void> {
    await this.init()
    this.issues.delete('archive')
    for (const [id, entry] of [...this.pending]) {
      try {
        await this.refreshOne(entry)
        this.issues.delete(id)
        if (entry.status === 'retained' || entry.status === 'no_a1_effect') this.pending.delete(id)
      } catch { this.issue(id, 'private_source_or_retention_unavailable_retrying') }
    }
  }

  private async resolveAuthor(entry: Entry, record: Entry['scientificRecords'][number]): Promise<void> {
    const source = record.source
    if (source.stage !== 'candidate') { record.authorLocator = 'separate_candidate_record'; return }
    if (source.author_operation_id === entry.actor.operationId) {
      record.authorLocator = 'same_operation'; record.authorMember = 'submitting_agent'; return
    }
    const author = asBinding(source.author)
    if (!author || !source.author_operation_id) { record.authorLocator = 'unavailable'; return }
    const known = entry.members.find(part => part.actor.operationId === source.author_operation_id)
    if (known) { record.authorLocator = 'retained'; record.authorMember = known.role; return }
    let original
    try { original = await this.inputs.original(author, source.author_operation_id) } catch (error) {
      if (missing(error)) { record.authorLocator = 'unavailable'; return }
      throw error
    }
    const old = map(map(original.request).native_actor)
    const native = original.nativeSource ?? (typeof old.thread_id === 'string' && typeof old.turn_id === 'string' && typeof old.call_id === 'string'
      ? { threadId: old.thread_id, turnId: old.turn_id, callId: old.call_id } : null)
    if (!native) { record.authorLocator = 'unavailable'; return }
    const role = entry.members.length === 1 ? 'original_candidate_author' : `original_candidate_author_${entry.members.length}` as const
    entry.members.push(member(role, { ...native, operationId: source.author_operation_id, principal: author }))
    record.authorMember = role
    record.authorLocator = 'retained'
  }

  private async refreshOne(entry: Entry): Promise<void> {
    if (!entry.scientific || entry.awaitRemainingEffects) {
      const original = await this.inputs.original(entry.actor.principal, entry.actor.operationId)
      const sources = await this.inputs.scientific(entry.actor.operationId)
      if (!sources.length) {
        if (original.state === 'completed') {
          entry.status = 'no_a1_effect'
          await this.save(entry)
        }
        return
      }
      // A live synthesis may commit multiple Candidates. Capture the first
      // immediately, then re-read the exact effect owner after the call or turn settles.
      entry.awaitRemainingEffects = original.state !== 'completed' && map(map(original.request).arguments).operation === 'synthesize'
        && !entry.members.some(m => m.role === 'submitting_agent' && m.turnSealed)
      for (const source of sources) {
        const principal = asBinding(source.submitter)
        if (!principal || Object.entries(principal).some(([k, v]) => entry.actor.principal[k as keyof ParticipantBinding] !== v)) {
          throw new Error('a1_archive_scientific_principal_mismatch')
        }
      }
      for (const source of sources) {
        if (!entry.scientificRecords.some(r => r.source.scientific_ref.identity === source.scientific_ref.identity
          && r.source.scientific_ref.revision === source.scientific_ref.revision && r.source.scientific_ref.payload_sha256 === source.scientific_ref.payload_sha256)) {
          entry.scientificRecords.push({ source, authorLocator: 'pending', authorMember: null })
        }
      }
      entry.scientific = sources[0]
      entry.status = 'collecting'
      if (!entry.members.length) entry.members.push(member('submitting_agent', entry.actor))
    }
    for (const record of entry.scientificRecords) if (record.authorLocator === 'pending') await this.resolveAuthor(entry, record)
    entry.authorLocator = entry.scientificRecords[0].authorLocator
    for (const part of entry.members) {
      const dir = path.join(this.dir(entry.actor.operationId), part.role)
      if (!part.turnSealed) await this.captureTurn(part, dir)
      if (part.priorStatus === 'pending') await this.captureEarlier(part, dir)
    }
    if (!entry.awaitRemainingEffects && entry.members.every(v => v.turnSealed && v.priorStatus !== 'pending')) entry.status = 'retained'
    await this.save(entry)
  }

  private async captureTurn(part: Member, directory: string): Promise<void> {
    const actor = part.actor
    // Read terminality first. A turn may publish a final message between its tool reply and closure.
    const status = await this.inputs.turnStatus(actor)
    const texts: TextInTurn[] = []
    let callPosition: number | null = null, position = 0, cursor: string | null = null
    const seen = new Set<string>()
    do {
      const page = await this.inputs.items(actor, { turnId: actor.turnId, cursor, limit: 100, sortDirection: 'asc' })
      for (const { turnId, item } of page.data) {
        if (turnId !== actor.turnId) throw new Error('a1_archive_native_turn_changed')
        if (item.id === actor.callId && ['dynamicToolCall', 'mcpToolCall'].includes(String(item.type))) callPosition = position
        const text = projectVisibleParticipantItem(turnId, item)
        if (text) texts.push({ ...text, position })
        position++
      }
      cursor = page.nextCursor
      if (cursor && seen.has(cursor)) throw new Error('a1_archive_native_cursor_repeated')
      if (cursor) seen.add(cursor)
    } while (cursor)
    const sealed = status === 'completed' || status === 'interrupted' || status === 'failed'
    const last = (items: TextInTurn[]) => items.filter(item => item.kind === 'reasoning_summary').at(-1)?.itemId ?? null
    const next = { actor, nativeTurnStatus: status, completeNativeTurn: sealed && position > 0, nativeItemCount: position,
      summaryAvailability: texts.some(t => t.kind === 'reasoning_summary') ? 'visible_summary_retained' : !position && sealed
        ? 'no_native_items_returned' : sealed ? 'no_visible_summary_in_retained_turn' : 'not_yet_observed',
      callPosition, lastVisibleSummaryBeforeCall: callPosition === null ? null : last(texts.filter(t => t.position < callPosition!)),
      lastVisibleSummaryInTurn: last(texts), items: texts }
    // Keep a previously displayed wording if native history subsequently changes.
    // A repeated poll of identical content creates no new copy.
    try {
      const old = JSON.parse(await fs.readFile(path.join(directory, 'turn.json'), 'utf8'))
      if (JSON.stringify(old) === JSON.stringify(next)) { part.turnSealed = sealed; return }
      if (Array.isArray(old.items) && old.items.some((item: TextInTurn) =>
        !texts.some(current => JSON.stringify(current) === JSON.stringify(item)))) {
        await store(directory, 'previous-visible-' + digest(JSON.stringify(old)) + '.json', old)
      }
    } catch (error) { if (!missing(error)) throw error }
    await store(directory, 'turn.json', next)
    part.turnSealed = sealed
  }

  private async captureEarlier(part: Member, directory: string): Promise<void> {
    // One durable page per pass keeps long-lived Role1 histories off the research path.
    const page = await this.inputs.items(part.actor, { cursor: part.priorCursor, limit: 100, sortDirection: 'asc' })
    const first = page.data.findIndex(row => row.turnId === part.actor.turnId)
    const earlier = first === -1 ? page.data : page.data.slice(0, first)
    const items = earlier.flatMap(row => { const v = projectVisibleParticipantItem(row.turnId, row.item); return v ? [v] : [] })
    if (page.nextCursor && page.nextCursor === part.priorCursor) throw new Error('a1_archive_native_cursor_repeated')
    await store(directory, 'earlier-' + String(part.priorPages).padStart(8, '0') + '.json', { page: part.priorPages, items })
    const last = items.filter(item => item.kind === 'reasoning_summary').at(-1)
    if (last) part.lastEarlierSummary = { turnId: last.turnId, itemId: last.itemId, page: part.priorPages }
    part.priorPages++
    part.priorCursor = page.nextCursor
    if (first !== -1) part.priorStatus = 'through_start_of_selected_turn'
    else if (!page.nextCursor) part.priorStatus = 'selected_turn_missing'
  }
}
