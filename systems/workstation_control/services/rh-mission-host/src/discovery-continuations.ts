import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import { canonicalJSON, resultHandle, type ParticipantResultCustody } from './participant-results.js'

const grouped = 'inquiry.ref.'
const scoped = 'single.ref.'
const reference = /^(inquiry|single)\.ref\.([A-Za-z0-9_-]{43})$/
const object = (v: unknown): v is JsonObject => v !== null && typeof v === 'object' && !Array.isArray(v)
const retainer = 'mathematical_research.pending_discovery.v1'
const deliveries = ['early', 'progressive', 'complete']
const owner = (r: ParticipantBinding) => JSON.stringify([r.participantId, r.executionId, r.nativeThreadId])
const prefixed = (c: string) => c.startsWith(grouped) || c.startsWith(scoped)

function descriptor(resume: JsonObject, recipient: ParticipantBinding) {
  if (resume.mode !== 'discover' || !deliveries.some(choice => choice === resume.delivery)
      || typeof resume.query !== 'string' || !resume.query || typeof resume.cursor !== 'string'
      || !resume.cursor || prefixed(resume.cursor)) return
  const prefix = resume.cursor.startsWith('inquiry.') ? grouped : scoped
  // The digest identifies the private selector bytes. The request carries
  // neither participant identity nor permission to disclose an old result.
  const data = { schema_version: retainer, owner: owner(recipient), resume: JSON.parse(canonicalJSON(resume)) as JsonObject }
  const digest = createHash('sha256').update(JSON.stringify(data)).digest()
  const cursor = prefix + digest.toString('base64url')
  const selection: JsonObject = { mode: 'discover', purpose: 'Finish bound pages', query: 'Resume',
    delivery: resume.delivery, cursor }
  // Preserve the original scope and method in the incoming call so the
  // independent observer can distinguish a continuation from a fresh search.
  for (const field of ['collection', 'collections', 'corpora', 'matching', 'ranking_depth']) {
    if (Object.hasOwn(resume, field)) selection[field] = resume[field]
  }
  if (!Object.hasOwn(resume, 'matching') && (resume.query.includes('"') ||
      ['text_mode', 'bibliography', 'exclude', 'source_ids'].some(k => Object.hasOwn(resume, k)))) {
    selection.matching = 'text'
  }
  const request = { mode: 'retrieve', selection }
  return { data, cursor, request, payloadSha256: digest.toString('hex') }
}
type Offer = NonNullable<ReturnType<typeof descriptor>>

function offerLink(offer: Offer) {
  const words = String(offer.data.resume.query)
  const query_excerpt = words.length > 160 ? words.slice(0, 160).replace(/[\uD800-\uDBFF]$/, '') + '…' : words
  return { query_excerpt, continue_request: offer.request }
}

// One disposable shortcut cache backed only for unanswered pages by the
// existing private result owner. Nothing in this namespace is a scientific
// write, a result, a running job or a cached disclosure decision.
export class DiscoveryContinuations {
  private readonly references = new Map<string, string>()
  private readonly recent = new Map<string, string>()
  private bytes = 0

  constructor(private readonly byteBudget = 16 * 1024 * 1024, private readonly pending?: ParticipantResultCustody) {}

  private remember(offer: Offer): boolean {
    const { cursor, data } = offer
    const payload = JSON.stringify(data)
    const length = Buffer.byteLength(payload)
    if (length > this.byteBudget) return false
    const cached = this.references.get(cursor)
    if (cached !== undefined) {
      if (cached !== payload) return false
      this.references.delete(cursor)
      this.bytes -= length
    }
    while (this.bytes + length > this.byteBudget) {
      const oldest = this.references.keys().next()
      if (oldest.done) return false
      this.forget(oldest.value)
    }
    this.references.set(cursor, payload)
    this.bytes += length
    return true
  }

  private forget(cursor: string) {
    const found = this.references.get(cursor)
    if (found !== undefined) {
      const participant = JSON.parse(found).owner
      if (this.recent.get(participant) === cursor) this.recent.delete(participant)
      this.bytes -= Buffer.byteLength(found)
      this.references.delete(cursor)
    }
  }

  private async open(cursor: string, recipient: ParticipantBinding): Promise<Offer | undefined> {
    const encoded = reference.exec(cursor)?.[2]
    if (!encoded) return
    const stored = this.references.get(cursor)
    const data: unknown = stored ? JSON.parse(stored) : await this.pending?.readComplete(
      resultHandle(recipient, cursor), recipient, Buffer.from(encoded, 'base64url').toString('hex'))
    if (!object(data) || data.schema_version !== retainer || data.owner !== owner(recipient) || !object(data.resume)) return
    const offer = descriptor(data.resume, recipient)
    if (!offer || offer.cursor !== cursor || !isDeepStrictEqual(data, offer.data)) return
    this.remember(offer)
    return offer
  }

  // A missing or altered reference never falls through to a fresh query.
  // Core authenticates the original selector, current reader permission and
  // each returned occurrence, even after the Host or reader restarts.
  async expand(request: unknown, recipient: ParticipantBinding): Promise<unknown> {
    if (!object(request) || !object(request.selection)) return request
    const cursor = request.selection.cursor
    if (typeof cursor !== 'string' || !prefixed(cursor)) return request
    const offer = await this.open(cursor, recipient).catch(() => undefined)
    if (!offer || !isDeepStrictEqual(offer.request, request)) return
    return { mode: 'retrieve', selection: offer.data.resume }
  }

  // Surface an earlier link once on the next broad exploration by its own
  // reader, without injecting passages, assumptions or other authors' queries
  // into the new question. No disk or reader calls on this path.
  private earlier(selection: JsonObject | undefined, recipient: ParticipantBinding): JsonObject | undefined {
    if (!selection || selection.mode !== 'discover'
        || ['collection', 'collections', 'cursor', 'corpora', 'source_ids', 'bibliography', 'matching',
          'text_mode', 'exclude'].some(field => Object.hasOwn(selection, field))
        || typeof selection.query !== 'string' || selection.query.includes('"')) return
    const id = owner(recipient)
    const cursor = this.recent.get(id)
    if (!cursor) return
    this.recent.delete(id)
    const stored = this.references.get(cursor)
    if (!stored) return
    const data = JSON.parse(stored)
    if (data.owner !== id || !object(data.resume)) return
    const offer = descriptor(data.resume, recipient)
    if (!offer || offer.cursor !== cursor) return
    return offerLink(offer)
  }

  // Only explicit requests for a directory inspect the thread's retained
  // namespace. Usage shows a bounded preview. Discovery status can reach
  // every remaining link without demanding that earlier ones be followed.
  private async directory(recipient: ParticipantBinding, preview: boolean): Promise<JsonObject> {
    const offers: JsonObject[] = []
    const view = { offers, more: false, retention: 'available' }
    if (!this.pending) return { ...view, retention: 'unconfirmed' }
    try {
      for await (const ref of this.pending.retainedReferences(recipient)) {
        if (preview && offers.length === 6) { view.more = true; break }
        if (!ref) { view.retention = 'unconfirmed'; continue }
        const offer = await this.open(ref.operationId, recipient).catch(() => undefined)
        if (offer && ref.payloadSha256 === offer.payloadSha256 && ref.handle === resultHandle(recipient, offer.cursor)) {
          offers.push(offerLink(offer))
        } else view.retention = 'unconfirmed'
      }
    } catch { view.retention = 'unconfirmed' }
    return view
  }

  // Traverse only scientific answer envelopes. Do not interpret keys inside
  // a passage, source, citation, authored note or arbitrary operation output.
  async project(output: JsonObject, recipient: ParticipantBinding, request?: unknown): Promise<JsonObject> {
    if (output.schema_version !== 'mathematical_research.participant_research_read_result.v1'
        || !object(output.result)) return output
    const answer = output.result
    if (output.mode === 'usage' && this.pending) {
      return { ...output, result: { open_discovery: await this.directory(recipient, true), ...answer } }
    }
    if (output.mode !== 'retrieve') return output
    const selection = object(request) && object(request.selection) ? request.selection : undefined
    if (this.pending && answer.mode === 'discovery_status' && selection?.mode === 'discovery_status'
        && !Object.hasOwn(selection, 'collection') && object(answer.coverage)) {
      return { ...output, result: { ...answer, coverage: { open_discovery: await this.directory(recipient, false), ...answer.coverage } } }
    }
    const comparison = answer.mode === 'compare' && object(answer.coverage) ? answer.coverage : undefined
    const inquiry = comparison ? comparison.discovery : answer
    if (!object(inquiry)) return output
    const earlier = this.pending && !comparison && answer.mode === 'discover' ? this.earlier(selection, recipient) : undefined
    const page = async (value: unknown) => {
      if (!object(value) || value.mode !== 'discover' || !object(value.coverage) || !object(value.coverage.resume)) return value
      const offer = descriptor(value.coverage.resume, recipient)
      if (!offer) return value
      // Only a genuine undelivered page can issue a single-reader shortcut.
      // A successful page's own next_cursor is intentionally separate.
      if (offer.cursor.startsWith(scoped) && (value.coverage.resume.cursor !== value.next_cursor ||
          !(value.state === 'deferred' || (value.state === 'unavailable' && value.coverage.method_state === 'deferred')))) return value
      const cached = this.remember(offer)
      let retained = false
      if (this.pending) {
        try {
          await this.pending.retain(offer.data, recipient, offer.cursor)
          retained = true
        } catch {
          // A reference is optional. The full authenticated selector and all
          // available hits must survive a failed private cache operation.
        }
        if (cached && this.references.has(offer.cursor)) this.recent.set(owner(recipient), offer.cursor)
      }
      if (!cached && !this.pending) return value
      return { ...value, coverage: {
        ...(cached || retained ? { continue_request: offer.request } : {}),
        ...(this.pending ? { continuation_retention: retained ? 'available' : 'unconfirmed' } : {}),
        ...value.coverage,
      } }
    }
    let result: unknown
    if (inquiry.mode === 'discover_batch' && Array.isArray(inquiry.items)) {
      const items = await Promise.all(inquiry.items.map(async item =>
        object(item) ? { ...item, result: await page(item.result) } : item))
      result = { ...inquiry, items }
    } else result = await page(inquiry)
    if (earlier && object(result) && object(result.coverage) &&
        !isDeepStrictEqual(earlier.continue_request, result.coverage.continue_request)) {
      result = { ...result, coverage: { earlier_pending: earlier, ...result.coverage } }
    }
    if (result === inquiry) return output
    return { ...output, result: comparison ? { ...answer, coverage: { ...comparison, discovery: result } } : result }
  }

  // Once the response has itself been projected, an answered page need no
  // longer be advertised. Never retire for a failed dispatch. A narrower
  // pending set must be retained before its predecessor can retire.
  async delivered(request: unknown, output: JsonObject, recipient: ParticipantBinding): Promise<void> {
    if (!this.pending || !object(request) || !object(request.selection) || request.selection.mode !== 'discover'
        || typeof request.selection.cursor !== 'string' || output.mode !== 'retrieve' || !object(output.result)
        || output.result.mode !== 'discover' || !object(output.result.coverage)) return
    const { coverage } = output.result
    const status = object(coverage.page_delivery) ? coverage.page_delivery.state : undefined
    if (status !== 'delivered' && status !== 'empty'
        && !(status === 'pending' && coverage.continuation_retention === 'available'
          && object(coverage.resume) && coverage.resume.cursor !== request.selection.cursor)) return
    // Core authorizes changing only the wait preference on the full
    // selector. A reader who used that route has also answered the exact
    // original page. Do not leave a permanent offer for the previous wait.
    const resumed = request.selection
    const pending = this.pending
    await Promise.all(deliveries.map(async delivery => {
      try {
        const old = descriptor({ ...resumed, delivery }, recipient)
        if (!old) return
        await pending.release(resultHandle(recipient, old.cursor), recipient,
          { operationId: old.cursor, payloadSha256: old.payloadSha256 })
        this.forget(old.cursor)
      } catch {
        // An unconfirmed retirement leaves a repeatable selector, not an
        // accepted result or a reason to drop the answer itself.
      }
    }))
  }
}
