import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'

const prefix = 'inquiry.ref.'
const object = (v: unknown): v is JsonObject => v !== null && typeof v === 'object' && !Array.isArray(v)

// A short-lived spelling of an already issued, signed Core selection. No
// result bytes, capabilities, open handles or inferred permissions are cached.
// The complete selection remains in the reply across eviction or Host restart.
export class DiscoveryContinuations {
  private readonly references = new Map<string, string>()
  private bytes = 0

  constructor(private readonly byteBudget = 16 * 1024 * 1024) {}

  private offer(resume: JsonObject, recipient: ParticipantBinding): JsonObject | undefined {
    if (resume.mode !== 'discover' || resume.delivery !== 'complete' || typeof resume.query !== 'string' ||
        typeof resume.cursor !== 'string' || !resume.cursor.startsWith('inquiry.') || resume.cursor.startsWith(prefix)) return
    // Re-projecting an identical page for the same operation must preserve
    // its private custody bytes. The digest alone grants no access.
    const cursor = prefix + createHash('sha256').update(JSON.stringify([recipient, resume])).digest('base64url')
    // Preserve the scope and effective method in the ordinary reader call
    // so observation never mistakes a continuation for a new broad search.
    const selection: JsonObject = { mode: 'discover', purpose: 'Finish bound pages', query: 'Resume',
      delivery: 'complete', cursor }
    for (const field of ['collections', 'corpora', 'matching', 'ranking_depth']) {
      if (Object.hasOwn(resume, field)) selection[field] = resume[field]
    }
    if (!Object.hasOwn(resume, 'matching') && (resume.query.includes('"') ||
        ['text_mode', 'bibliography', 'exclude', 'source_ids'].some(k => Object.hasOwn(resume, k)))) {
      selection.matching = 'text'
    }
    const request = { mode: 'retrieve', selection }
    const payload = JSON.stringify({ recipient, request, resume })
    const length = Buffer.byteLength(payload)
    if (length > this.byteBudget) return
    const cached = this.references.get(cursor)
    if (cached !== undefined) {
      if (cached !== payload) return
      this.references.delete(cursor)
      this.bytes -= length
    }
    while (this.bytes + length > this.byteBudget) {
      const oldest = this.references.keys().next()
      if (oldest.done) return
      this.bytes -= Buffer.byteLength(this.references.get(oldest.value)!)
      this.references.delete(oldest.value)
    }
    this.references.set(cursor, payload)
    this.bytes += length
    return request
  }

  // Only traverse the reader's own answer envelopes. In particular never
  // interpret matching keys inside a passage, cited source or authored note.
  project(output: JsonObject, recipient: ParticipantBinding): JsonObject {
    if (output.schema_version !== 'mathematical_research.participant_research_read_result.v1' ||
        output.mode !== 'retrieve' || !object(output.result)) return output
    const answer = output.result
    const comparison = answer.mode === 'compare' && object(answer.coverage) ? answer.coverage : undefined
    const inquiry = comparison ? comparison.discovery : answer
    if (!object(inquiry)) return output
    const page = (value: unknown) => {
      if (!object(value) || value.mode !== 'discover' || !object(value.coverage) || !object(value.coverage.resume)) return value
      const request = this.offer(value.coverage.resume, recipient)
      if (!request) return value
      return { ...value, coverage: { continue_request: request, ...value.coverage } }
    }
    let result: unknown
    if (inquiry.mode === 'discover_batch' && Array.isArray(inquiry.items)) {
      const items = inquiry.items.map(item => object(item) ? { ...item, result: page(item.result) } : item)
      result = { ...inquiry, items }
    } else result = page(inquiry)
    if (result === inquiry) return output
    return { ...output, result: comparison ? { ...answer, coverage: { ...comparison, discovery: result } } : result }
  }

  // A missing or altered reference can never fall through to a fresh query.
  // Only the complete original request reaches Core, with current authority.
  expand(request: unknown, recipient: ParticipantBinding): unknown {
    if (!object(request) || !object(request.selection)) return request
    const cursor = request.selection.cursor
    if (typeof cursor !== 'string' || !cursor.startsWith(prefix)) return request
    const payload = this.references.get(cursor)
    if (!payload) return undefined
    const entry = JSON.parse(payload)
    if (!isDeepStrictEqual(entry.recipient, recipient) || !isDeepStrictEqual(entry.request, request)) return undefined
    this.references.delete(cursor)
    this.references.set(cursor, payload)
    return { mode: 'retrieve', selection: entry.resume }
  }
}
