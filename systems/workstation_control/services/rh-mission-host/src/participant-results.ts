import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { TextDecoder } from 'node:util'

import type { DynamicToolCallResult, DynamicToolContentItem } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { OpeningDeliveryPlan } from './opening-delivery.js'

export const PARTICIPANT_RESULT_PAGE_BYTES = 512 * 1024
const MAGIC = Buffer.from('RHPR0001', 'ascii')
const PREFIX_BYTES = MAGIC.length + 4
const SCHEMA = 'workstation_control.rh_participant_result_custody.v1'
const HANDLE = /^(?:result\.[0-9a-f]{64}|opening-result\.[0-9a-f]{8}-[0-9a-f]{4}-[45][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/
const SHA256 = /^[0-9a-f]{64}$/
const utf8 = new TextDecoder('utf-8', { fatal: true })

// Only these deterministic mistakes identify a page call that cannot advance.
// File, binding and integrity errors must keep their unresolved custody semantics.
const PAGE_REQUEST_ISSUES = {
  participant_page_request_invalid: 'Expected exactly a private handle and a nonnegative integer byte offset.',
  participant_page_offset_invalid: 'This offset is not a page boundary. Do not infer byte offsets from string length.',
  participant_page_already_complete: 'The final next_offset equals total_bytes. There is no page at that offset.',
}

export class ParticipantPageRequestError extends Error {
  constructor(readonly code: keyof typeof PAGE_REQUEST_ISSUES) {
    super(PAGE_REQUEST_ISSUES[code] +
      ' Stop on read_failed or complete=true. Only continue a host_private_json_pages reply with complete=false.' +
      ' In Code Mode use JSON.parse(await tools.rh_mission_page({handle:page.handle,offset:page.next_offset})).' +
      ' To reread, use its handle with offset 0. tools.rh_mission_research_read already assembles pages.')
  }
}

type Page = Readonly<{ offset: number; length: number; sha256: string }>
type ResultOrigin = Readonly<{
  binding: ParticipantBinding
  operationId: string
  handle: string
  payloadSha256: string
}>
type Header = Readonly<{
  schemaVersion: typeof SCHEMA
  handle: string
  binding: ParticipantBinding
  operationId: string
  kind: 'result' | 'opening'
  totalBytes: number
  payloadSha256: string
  pages: readonly Page[]
  original: ResultOrigin
}>
type OpenResult = Readonly<{
  file: fs.promises.FileHandle
  stat: fs.Stats
  header: Header
  bodyOffset: number
  filePath: string
}>

export interface ParticipantResultRelease {
  operationId: string
  payloadSha256: string
}

export interface RetainedParticipantResult extends ParticipantResultRelease {
  handle: string
  totalBytes: number
}

function record(value: unknown): value is JsonObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function exactKeys(value: JsonObject, keys: readonly string[]): boolean {
  return Object.keys(value).sort().join('\0') === [...keys].sort().join('\0')
}

function text(value: unknown, label: string): string {
  if (typeof value !== 'string' || value.length === 0 || value.trim() !== value) {
    throw new Error(`${label} must be one nonempty trimmed string`)
  }
  return value
}

function binding(value: unknown): ParticipantBinding {
  if (!record(value) || !exactKeys(value, ['participantId', 'executionId', 'nativeThreadId'])) {
    throw new Error('Participant result requires an exact authenticated execution binding')
  }
  return {
    participantId: text(value.participantId, 'participantId'),
    executionId: text(value.executionId, 'executionId'),
    nativeThreadId: text(value.nativeThreadId, 'nativeThreadId'),
  }
}

function bindingKey(value: ParticipantBinding): string {
  return JSON.stringify([value.participantId, value.executionId, value.nativeThreadId])
}

function sha256(value: string | Buffer): string {
  return createHash('sha256').update(value).digest('hex')
}

function handle(value: unknown): string {
  const result = text(value, 'result handle')
  if (!HANDLE.test(result)) throw new Error('Unknown participant result handle')
  return result
}

export function resultHandle(owner: ParticipantBinding, operationId: string): string {
  return `result.${sha256(JSON.stringify([bindingKey(owner), operationId]))}`
}

function privateStat(stat: fs.Stats, kind: 'file' | 'directory'): void {
  if (stat.isSymbolicLink() || (kind === 'file' ? !stat.isFile() : !stat.isDirectory()) ||
      (kind === 'file' && stat.nlink !== 1) ||
      (process.platform !== 'win32' && (stat.mode & 0o077) !== 0) ||
      (typeof process.getuid === 'function' && stat.uid !== process.getuid())) {
    throw new Error(`Participant result custody requires a private ordinary ${kind}`)
  }
}

function sameFile(left: fs.Stats, right: fs.Stats): boolean {
  return left.dev === right.dev && left.ino === right.ino && left.size === right.size &&
    left.mtimeMs === right.mtimeMs && left.ctimeMs === right.ctimeMs
}

async function syncDirectory(directory: string): Promise<void> {
  // Production is Linux. Windows does not expose directory fsync through Node;
  // no stronger crash-durability claim is made for that authoring platform.
  if (process.platform === 'win32') return
  const file = await fs.promises.open(directory, fs.constants.O_RDONLY)
  try { await file.sync() } finally { await file.close() }
}

async function readExactly(file: fs.promises.FileHandle, length: number, offset: number): Promise<Buffer> {
  const result = Buffer.alloc(length)
  let received = 0
  while (received < length) {
    const read = await file.read(result, received, length - received, offset + received)
    if (read.bytesRead === 0) throw new Error('Participant result ended before its retained extent')
    received += read.bytesRead
  }
  return result
}

function pagesFor(body: Buffer): Page[] {
  const pages: Page[] = []
  let offset = 0
  while (offset < body.length) {
    let end = Math.min(offset + PARTICIPANT_RESULT_PAGE_BYTES, body.length)
    // Start the next page before any continuation bytes. Each page is therefore
    // independently valid UTF-8 and no replacement character is introduced.
    while (end < body.length && (body[end]! & 0xc0) === 0x80) end -= 1
    if (end <= offset) throw new Error('Participant result cannot advance one UTF-8 page')
    pages.push({ offset, length: end - offset, sha256: sha256(body.subarray(offset, end)) })
    offset = end
  }
  return pages
}

function parseOrigin(value: unknown): ResultOrigin {
  if (!record(value) || !exactKeys(value, ['binding', 'operationId', 'handle', 'payloadSha256']) ||
      typeof value.payloadSha256 !== 'string' || !SHA256.test(value.payloadSha256)) {
    throw new Error('Participant result has invalid original-operation provenance')
  }
  return {
    binding: binding(value.binding), operationId: text(value.operationId, 'original operationId'),
    handle: handle(value.handle), payloadSha256: value.payloadSha256,
  }
}

function parseHeader(value: unknown): Header {
  if (!record(value) || !exactKeys(value, ['schemaVersion', 'handle', 'binding', 'operationId', 'kind',
    'totalBytes', 'payloadSha256', 'pages', 'original']) || value.schemaVersion !== SCHEMA ||
    !['result', 'opening'].includes(String(value.kind)) || !Number.isSafeInteger(value.totalBytes) ||
    (value.totalBytes as number) <= 0 || typeof value.payloadSha256 !== 'string' ||
    !SHA256.test(value.payloadSha256) || !Array.isArray(value.pages) || value.pages.length === 0) {
    throw new Error('Participant result custody header has an invalid closed shape')
  }
  let nextOffset = 0
  const pages = value.pages.map((item: unknown): Page => {
    if (!record(item) || !exactKeys(item, ['offset', 'length', 'sha256']) || item.offset !== nextOffset ||
        !Number.isSafeInteger(item.length) || (item.length as number) <= 0 ||
        (item.length as number) > PARTICIPANT_RESULT_PAGE_BYTES || typeof item.sha256 !== 'string' ||
        !SHA256.test(item.sha256)) {
      throw new Error('Participant result page extents are invalid')
    }
    nextOffset += item.length as number
    return { offset: item.offset as number, length: item.length as number, sha256: item.sha256 }
  })
  if (nextOffset !== value.totalBytes) throw new Error('Participant result page extents do not cover its exact body')
  const original = parseOrigin(value.original)
  if (original.payloadSha256 !== value.payloadSha256) throw new Error('Participant result changed its original content')
  return {
    schemaVersion: SCHEMA, handle: handle(value.handle), binding: binding(value.binding),
    operationId: text(value.operationId, 'operationId'), kind: value.kind as Header['kind'],
    totalBytes: value.totalBytes as number, payloadSha256: value.payloadSha256, pages, original,
  }
}

/**
 * Private response transport, not a scientific archive or an authority ledger.
 * The Host owns this directory under its single runtime-writer lock and supplies
 * authenticated bindings. Current authority is checked by the calling owner.
 * Retirement never sweeps this store: explicit release follows actual custody
 * and outstanding-operation disposition at the Host.
 */
export class ParticipantResultCustody {
  private readonly directory: string
  private readonly tails = new Map<string, Promise<void>>()
  private readonly headers = new Map<string, Readonly<{ stat: fs.Stats; header: Header; bodyOffset: number }>>()

  constructor(directory: string) {
    this.directory = path.resolve(directory)
  }

  private async serialized<T>(key: string, operation: () => Promise<T>): Promise<T> {
    const previous = this.tails.get(key) ?? Promise.resolve()
    let release!: () => void
    const tail = new Promise<void>((resolve) => { release = resolve })
    this.tails.set(key, tail)
    await previous
    try { return await operation() } finally {
      release()
      if (this.tails.get(key) === tail) this.tails.delete(key)
    }
  }

  private async ownerDirectory(owner: ParticipantBinding, create: boolean): Promise<string> {
    if (create) {
      try {
        // The selected Host runtime already exists; this store does not create
        // or relax permissions on its parents.
        await fs.promises.mkdir(this.directory, { mode: 0o700 })
        await syncDirectory(path.dirname(this.directory))
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
      }
    }
    privateStat(await fs.promises.lstat(this.directory), 'directory')
    const directory = path.join(this.directory, sha256(bindingKey(owner)))
    if (create) {
      try {
        await fs.promises.mkdir(directory, { mode: 0o700 })
        await syncDirectory(this.directory)
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
      }
    }
    privateStat(await fs.promises.lstat(directory), 'directory')
    return directory
  }

  private async open(handleValue: string, owner: ParticipantBinding): Promise<OpenResult> {
    const directory = await this.ownerDirectory(owner, false)
    const filePath = path.join(directory, `${handleValue}.json-page`)
    const before = await fs.promises.lstat(filePath)
    privateStat(before, 'file')
    const file = await fs.promises.open(filePath, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
    try {
      const stat = await file.stat()
      privateStat(stat, 'file')
      if (!sameFile(before, stat) || stat.size < PREFIX_BYTES) throw new Error('Participant result identity changed while opening')
      const cached = this.headers.get(filePath)
      if (cached) {
        if (!sameFile(cached.stat, stat)) throw new Error('Participant result identity changed after custody')
        return { file, stat, header: cached.header, bodyOffset: cached.bodyOffset, filePath }
      }
      const prefix = await readExactly(file, PREFIX_BYTES, 0)
      if (!prefix.subarray(0, MAGIC.length).equals(MAGIC)) throw new Error('Unknown participant result custody encoding')
      const headerLength = prefix.readUInt32BE(MAGIC.length)
      if (headerLength === 0 || headerLength > stat.size - PREFIX_BYTES) throw new Error('Participant result header exceeds its retained extent')
      const header = parseHeader(JSON.parse(utf8.decode(await readExactly(file, headerLength, PREFIX_BYTES))))
      if (header.handle !== handleValue || bindingKey(header.binding) !== bindingKey(owner)) {
        throw new Error('Participant result handle belongs to a different original caller')
      }
      const bodyOffset = PREFIX_BYTES + headerLength
      if (stat.size !== bodyOffset + header.totalBytes) throw new Error('Participant result body extent changed')
      this.headers.set(filePath, { stat, header, bodyOffset })
      return { file, stat, header, bodyOffset, filePath }
    } catch (error) {
      await file.close()
      throw error
    }
  }

  private async publish(header: Header, body: Buffer | OpenResult): Promise<void> {
    const directory = await this.ownerDirectory(header.binding, true)
    const filePath = path.join(directory, `${header.handle}.json-page`)
    try {
      const existing = await this.open(header.handle, header.binding)
      try {
        if (JSON.stringify(existing.header) !== JSON.stringify(header)) {
          throw new Error('Original participant result identity was reused for different content or provenance')
        }
      } finally { await existing.file.close() }
      await syncDirectory(directory)
      return
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
    }
    const encodedHeader = Buffer.from(JSON.stringify(header), 'utf8')
    const prefix = Buffer.alloc(PREFIX_BYTES)
    MAGIC.copy(prefix)
    prefix.writeUInt32BE(encodedHeader.length, MAGIC.length)
    const temporary = path.join(directory, `.pending-${header.handle}-${randomUUID()}`)
    const file = await fs.promises.open(temporary, 'wx', 0o600)
    try {
      await file.writeFile(prefix)
      await file.writeFile(encodedHeader)
      if (Buffer.isBuffer(body)) {
        await file.writeFile(body)
      } else {
        const digest = createHash('sha256')
        for (const page of body.header.pages) {
          const bytes = await readExactly(body.file, page.length, body.bodyOffset + page.offset)
          if (sha256(bytes) !== page.sha256) throw new Error('Original participant result changed during authorized access')
          digest.update(bytes)
          await file.writeFile(bytes)
        }
        if (digest.digest('hex') !== header.payloadSha256 || !sameFile(body.stat, await body.file.stat())) {
          throw new Error('Original participant result custody changed during authorized access')
        }
      }
      await file.sync()
      await file.close()
      // Calls for this identity are serialized, and the enclosing Host owns the
      // runtime's sole writer lock. Rename makes header and bytes visible together.
      await fs.promises.rename(temporary, filePath)
      await syncDirectory(directory)
    } finally {
      await file.close().catch(() => undefined)
      // A failed publication may hold the only complete received response.
      // Its exact .pending leaf stays in owner custody for reconciliation; it
      // is not an admitted response and retirement does not sweep it away.
    }
  }

  private header(
    handleValue: string, owner: ParticipantBinding, operationId: string,
    kind: Header['kind'], body: Buffer, original?: ResultOrigin,
  ): Header {
    const payloadSha256 = sha256(body)
    return {
      schemaVersion: SCHEMA, handle: handleValue, binding: owner, operationId, kind,
      totalBytes: body.length, payloadSha256, pages: pagesFor(body),
      original: original ?? { binding: owner, operationId, handle: handleValue, payloadSha256 },
    }
  }

  /** Exact final-response custody used by the original-operation owner before delivery. */
  async retain(value: JsonObject, caller: ParticipantBinding, operationIdValue: string): Promise<RetainedParticipantResult> {
    const owner = binding(caller)
    const operationId = text(operationIdValue, 'operationId')
    if (!record(value)) throw new Error('Participant result must be a JSON object')
    const body = Buffer.from(JSON.stringify(value), 'utf8')
    const name = resultHandle(owner, operationId)
    const header = this.header(name, owner, operationId, 'result', body)
    await this.serialized(`${bindingKey(owner)}\0${name}`, () => this.publish(header, body))
    return { handle: name, operationId, payloadSha256: header.payloadSha256, totalBytes: header.totalBytes }
  }

  /** Stream references from a dedicated custody namespace. A directory entry
   * is never a grant. Check the exact recipient and header, and require the
   * ordinary readComplete check before disclosing any part of the payload.
   * A damaged header leaves a gap without hiding other usable references. */
  async *retainedReferences(caller: ParticipantBinding): AsyncGenerator<RetainedParticipantResult | null> {
    const owner = binding(caller)
    let directory: string
    try { directory = await this.ownerDirectory(owner, false) }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
      throw error
    }
    for await (const entry of await fs.promises.opendir(directory)) {
      const name = /^(result\.[a-f0-9]{64})\.json-page$/.exec(entry.name)?.[1]
      if (!name) continue
      // A concurrently answered question can already have retired this offer.
      let opened: OpenResult
      try { opened = await this.open(name, owner) }
      catch (error) {
        if ((error as NodeJS.ErrnoException).code !== 'ENOENT') yield null
        continue
      }
      const { operationId, payloadSha256, totalBytes } = opened.header
      await opened.file.close()
      yield { handle: name, operationId, payloadSha256, totalBytes }
    }
  }

  /** Read an original full response for owner reconciliation, never a current-state requery. */
  async readComplete(nameValue: string, caller: ParticipantBinding, expectedPayloadSha256: string): Promise<JsonObject> {
    const owner = binding(caller)
    const name = handle(nameValue)
    if (!SHA256.test(expectedPayloadSha256)) throw new Error('Original response read requires its exact payload digest')
    return this.serialized(`${bindingKey(owner)}\0${name}`, async () => {
      const opened = await this.open(name, owner)
      try {
        if (opened.header.payloadSha256 !== expectedPayloadSha256) throw new Error('Original response payload identity differs')
        const chunks: Buffer[] = []
        const digest = createHash('sha256')
        for (const page of opened.header.pages) {
          const bytes = await readExactly(opened.file, page.length, opened.bodyOffset + page.offset)
          if (sha256(bytes) !== page.sha256) throw new Error('Original response page changed after custody')
          chunks.push(bytes)
          digest.update(bytes)
        }
        if (digest.digest('hex') !== expectedPayloadSha256 || !sameFile(opened.stat, await opened.file.stat())) {
          throw new Error('Original response changed after custody')
        }
        const value: unknown = JSON.parse(utf8.decode(Buffer.concat(chunks, opened.header.totalBytes)))
        if (!record(value)) throw new Error('Original participant response is not a JSON object')
        return value
      } finally { await opened.file.close() }
    })
  }

  /** Inline responses retain their original owner recovery; only paging creates transport files. */
  async begin(value: JsonObject, caller: ParticipantBinding, operationIdValue: string): Promise<JsonObject> {
    const reply = await this.prepareReply(value, caller, operationIdValue)
    return typeof reply === 'string' ? value : reply
  }

  /** Reuse the exact inline encoding already needed for the byte limit. */
  private async prepareReply(value: JsonObject, caller: ParticipantBinding, operationIdValue: string): Promise<string | JsonObject> {
    const owner = binding(caller)
    const operationId = text(operationIdValue, 'operationId')
    if (!record(value)) throw new Error('Participant result must be a JSON object')
    const encoded = JSON.stringify(value)
    if (encoded.length <= PARTICIPANT_RESULT_PAGE_BYTES && Buffer.byteLength(encoded, 'utf8') <= PARTICIPANT_RESULT_PAGE_BYTES) return encoded
    const body = Buffer.from(encoded, 'utf8')
    const name = resultHandle(owner, operationId)
    return this.serialized(`${bindingKey(owner)}\0${name}`, async () => {
      await this.publish(this.header(name, owner, operationId, 'result', body), body)
      return this.readPage(name, 0, owner)
    })
  }

  /** Register all selected opening portions before native activation can read them. */
  async registerOpening(
    portions: OpeningDeliveryPlan['portions'], caller: ParticipantBinding, operationIdValue: string,
  ): Promise<void> {
    const owner = binding(caller)
    const operationId = text(operationIdValue, 'operationId')
    for (const portion of portions) {
      const name = handle(portion.handle)
      if (!name.startsWith('opening-result.')) throw new Error('Opening portion has a non-opening handle')
      const body = Buffer.from(text(portion.text, 'opening portion text'), 'utf8')
      // Validate transport syntax only; retain the exact original bytes and all
      // qualifications rather than parsing and resummarizing the mathematics.
      if (!record(JSON.parse(portion.text))) throw new Error('Opening portion is not a JSON object')
      await this.serialized(`${bindingKey(owner)}\0${name}`, () =>
        this.publish(this.header(name, owner, operationId, 'opening', body), body))
    }
  }

  private async readPage(name: string, offset: number, owner: ParticipantBinding): Promise<JsonObject> {
    const opened = await this.open(name, owner)
    try {
      const page = opened.header.pages.find((candidate) => candidate.offset === offset)
      if (!page) throw new ParticipantPageRequestError(offset === opened.header.totalBytes
        ? 'participant_page_already_complete' : 'participant_page_offset_invalid')
      const body = await readExactly(opened.file, page.length, opened.bodyOffset + offset)
      if (sha256(body) !== page.sha256 || !sameFile(opened.stat, await opened.file.stat())) {
        throw new Error('Participant result bytes changed after original custody')
      }
      const content = utf8.decode(body)
      const nextOffset = offset + page.length
      return {
        transport: 'host_private_json_pages', handle: name, encoding: 'utf-8',
        offset, content, next_offset: nextOffset, total_bytes: opened.header.totalBytes,
        complete: nextOffset === opened.header.totalBytes,
        operation_id: opened.header.operationId, payload_sha256: opened.header.payloadSha256,
        original: {
          participant_id: opened.header.original.binding.participantId,
          execution_id: opened.header.original.binding.executionId,
          native_thread_id: opened.header.original.binding.nativeThreadId,
          operation_id: opened.header.original.operationId,
          payload_sha256: opened.header.original.payloadSha256,
        },
      }
    } finally { await opened.file.close() }
  }

  async read(request: unknown, caller: ParticipantBinding): Promise<JsonObject> {
    const owner = binding(caller)
    if (!record(request) || !exactKeys(request, ['handle', 'offset'])) {
      throw new ParticipantPageRequestError('participant_page_request_invalid')
    }
    const { handle: name, offset } = request
    if (typeof name !== 'string' || !HANDLE.test(name) || typeof offset !== 'number' || !Number.isSafeInteger(offset) || offset < 0) {
      throw new ParticipantPageRequestError('participant_page_request_invalid')
    }
    return this.serialized(`${bindingKey(owner)}\0${name}`, () => this.readPage(name, offset, owner))
  }

  /** Native response shape; success remains the original operation's outcome. */
  async project(
    value: JsonObject, success: boolean, caller: ParticipantBinding, operationId: string,
    supplemental: readonly DynamicToolContentItem[] = [],
  ): Promise<DynamicToolCallResult> {
    const reply = await this.prepareReply(value, caller, operationId)
    return { success, contentItems: [{ type: 'inputText', text: typeof reply === 'string' ? reply : JSON.stringify(reply) }, ...supplemental] }
  }

  /**
   * The competent Host owner first authorizes access to this exact historical
   * response. A new private view then retains its bytes and original provenance;
   * it neither transfers the old handle nor reruns a query against current data.
   * This is deliberately not exposed as a model-selectable permission bypass.
   */
  async reissue(
    nameValue: string, sourceCaller: ParticipantBinding, recipientCaller: ParticipantBinding,
    accessOperationIdValue: string,
  ): Promise<JsonObject> {
    const source = binding(sourceCaller)
    const recipient = binding(recipientCaller)
    const name = handle(nameValue)
    const accessOperationId = text(accessOperationIdValue, 'access operationId')
    const recipientHandle = resultHandle(recipient, accessOperationId)
    const keys = [...new Set([
      `${bindingKey(source)}\0${name}`, `${bindingKey(recipient)}\0${recipientHandle}`,
    ])].sort()
    const perform = async (): Promise<JsonObject> => {
      const opened = await this.open(name, source)
      try {
        await this.publish({
          ...opened.header, handle: recipientHandle, binding: recipient,
          operationId: accessOperationId, kind: 'result',
        }, opened)
        return this.readPage(recipientHandle, 0, recipient)
      } finally { await opened.file.close() }
    }
    return this.serialized(keys[0]!, () => keys.length === 1 ? perform() : this.serialized(keys[1]!, perform))
  }

  /**
   * Host-only disposal after needed bytes, pending readers/writers and original
   * outcomes have their actual disposition. This exact comparison is not a
   * substitute for that decision, and retirement alone never calls this method.
   */
  async release(nameValue: string, caller: ParticipantBinding, expected: ParticipantResultRelease): Promise<void> {
    const owner = binding(caller)
    const name = handle(nameValue)
    if (!record(expected) || !exactKeys(expected, ['operationId', 'payloadSha256']) ||
        typeof expected.payloadSha256 !== 'string' || !SHA256.test(expected.payloadSha256)) {
      throw new Error('Participant result release requires its exact operation and payload identity')
    }
    text(expected.operationId, 'release operationId')
    await this.serialized(`${bindingKey(owner)}\0${name}`, async () => {
      let opened: OpenResult
      try { opened = await this.open(name, owner) } catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') return
        throw error
      }
      try {
        if (opened.header.operationId !== expected.operationId || opened.header.payloadSha256 !== expected.payloadSha256 ||
            !sameFile(opened.stat, await fs.promises.lstat(opened.filePath))) {
          throw new Error('Participant result release does not match retained custody')
        }
      } finally { await opened.file.close() }
      await fs.promises.unlink(opened.filePath)
      this.headers.delete(opened.filePath)
      await syncDirectory(path.dirname(opened.filePath))
    })
  }
}

const OPERATION_SCHEMA = 'workstation_control.rh_participant_original_operation.v1'
const COMPLETION_SCHEMA = 'workstation_control.rh_participant_operation_response.v1'

export type NativeOperationSource = Readonly<{ threadId: string; turnId: string; callId: string }>

function nativeOperationSource(value: unknown): NativeOperationSource {
  if (!record(value) || !exactKeys(value, ['threadId', 'turnId', 'callId'])) throw new Error('Invalid original native operation coordinates')
  return { threadId: text(value.threadId, 'threadId'), turnId: text(value.turnId, 'turnId'), callId: text(value.callId, 'callId') }
}

type OperationRecord = Readonly<{
  nativeSource?: NativeOperationSource
  schemaVersion: typeof OPERATION_SCHEMA
  operationId: string
  binding: ParticipantBinding
  requestDigest: string
  request: unknown
}>
type CompletionRecord = Readonly<{
  schemaVersion: typeof COMPLETION_SCHEMA
  operationId: string
  binding: ParticipantBinding
  requestDigest: string
  response: RetainedParticipantResult
  success: boolean
}>

export type ParticipantOperationState = Readonly<{
  state: 'new' | 'pending' | 'completed'
  nativeSource?: NativeOperationSource
  operationId: string
  binding: ParticipantBinding
  requestDigest: string
  request: unknown
  response?: JsonObject
  success?: boolean
}>

export function canonicalJSON(value: unknown, ancestors = new Set<object>()): string {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return JSON.stringify(value)
  if (typeof value === 'number' && Number.isFinite(value)) return JSON.stringify(value)
  if (typeof value !== 'object' || value === null || ancestors.has(value)) {
    throw new Error('Original operation request contains a non-JSON or cyclic value')
  }
  ancestors.add(value)
  try {
    if (Array.isArray(value)) return `[${value.map((item) => canonicalJSON(item, ancestors)).join(',')}]`
    const prototype: unknown = Object.getPrototypeOf(value)
    if (prototype !== Object.prototype && prototype !== null) throw new Error('Original operation request contains a non-JSON object')
    const item = value as JsonObject
    return `{${Object.keys(item).sort().map((key) => `${JSON.stringify(key)}:${canonicalJSON(item[key], ancestors)}`).join(',')}}`
  } finally { ancestors.delete(value) }
}

/**
 * Receipts for original tool invocations, separate from Core's transactional
 * effects journal. An admitted request with no final receipt is pending even
 * if some effects committed. Only an actually received complete owner response
 * is recorded as completed; reconciliation must never manufacture that response.
 */
export class ParticipantOperationCustody {
  private readonly directory: string
  private readonly results: ParticipantResultCustody
  private readonly tails = new Map<string, Promise<void>>()

  constructor(directory: string, results?: ParticipantResultCustody) {
    this.directory = path.resolve(directory)
    this.results = results ?? new ParticipantResultCustody(path.join(this.directory, 'responses'))
  }

  private async serialized<T>(key: string, operation: () => Promise<T>): Promise<T> {
    const previous = this.tails.get(key) ?? Promise.resolve()
    let release!: () => void
    const tail = new Promise<void>((resolve) => { release = resolve })
    this.tails.set(key, tail)
    await previous
    try { return await operation() } finally {
      release()
      if (this.tails.get(key) === tail) this.tails.delete(key)
    }
  }

  private async ownerDirectory(owner: ParticipantBinding, create: boolean): Promise<string> {
    for (const directory of [this.directory, path.join(this.directory, sha256(bindingKey(owner)))]) {
      if (create) {
        try {
          await fs.promises.mkdir(directory, { mode: 0o700 })
          await syncDirectory(path.dirname(directory))
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error
        }
      }
      privateStat(await fs.promises.lstat(directory), 'directory')
    }
    return path.join(this.directory, sha256(bindingKey(owner)))
  }

  private async recordPath(owner: ParticipantBinding, operationId: string, kind: 'request' | 'response', create: boolean): Promise<string> {
    return path.join(await this.ownerDirectory(owner, create), `${sha256(operationId)}.${kind}.json`)
  }

  private async readJSON(filePath: string, seen?: (stat: fs.Stats) => void): Promise<unknown> {
    const before = await fs.promises.lstat(filePath)
    privateStat(before, 'file')
    const file = await fs.promises.open(filePath, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW)
    try {
      const stat = await file.stat()
      if (!sameFile(before, stat)) throw new Error('Original-operation receipt changed while opening')
      const value: unknown = JSON.parse(utf8.decode(await readExactly(file, stat.size, 0)))
      if (!sameFile(stat, await file.stat())) throw new Error('Original-operation receipt changed while reading')
      seen?.(stat)
      return value
    } finally { await file.close() }
  }

  private async publishJSON(filePath: string, value: unknown): Promise<void> {
    const temporary = `${filePath}.pending-${randomUUID()}`
    const file = await fs.promises.open(temporary, 'wx', 0o600)
    try {
      await file.writeFile(canonicalJSON(value), 'utf8')
      await file.sync()
      await file.close()
      await fs.promises.rename(temporary, filePath)
      await syncDirectory(path.dirname(filePath))
    } finally {
      await file.close().catch(() => undefined)
      // An interrupted write remains a clearly uncommitted owner leaf. No
      // request or final response is inferred from a .pending name.
    }
  }

  /** Advisory dating for pre-upgrade settled waits. Only return the timestamp
   * of the very same descriptor checked against the original actor and request.
   * A file mtime is not a control decision or a scientific timestamp. */
  async retainedRequestTime(operationId: string, caller: ParticipantBinding): Promise<string | null> {
    let stamp: string | null = null
    await this.admitted(operationId, binding(caller), stat => { stamp = stat.mtime.toISOString() })
    return stamp
  }

  private async admitted(operationId: string, owner: ParticipantBinding, seen?: (stat: fs.Stats) => void): Promise<OperationRecord> {
    const value = await this.readJSON(await this.recordPath(owner, operationId, 'request', false), seen)
    if (!record(value) || !exactKeys(value, ['schemaVersion', 'operationId', 'binding', 'requestDigest', 'request', ...(Object.hasOwn(value, 'nativeSource') ? ['nativeSource'] : [])]) ||
        value.schemaVersion !== OPERATION_SCHEMA || value.operationId !== operationId ||
        bindingKey(binding(value.binding)) !== bindingKey(owner) || typeof value.requestDigest !== 'string' ||
        value.requestDigest !== sha256(canonicalJSON(value.request))) {
      throw new Error('Original-operation admission does not match its exact request and caller')
    }
    return { schemaVersion: OPERATION_SCHEMA, operationId, binding: owner, requestDigest: value.requestDigest, request: value.request,
      ...(value.nativeSource === undefined ? {} : { nativeSource: nativeOperationSource(value.nativeSource) }) }
  }

  private async admissionIfPresent(operationId: string, owner: ParticipantBinding): Promise<OperationRecord | null> {
    try { return await this.admitted(operationId, owner) }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    try { await fs.promises.lstat(await this.recordPath(owner, operationId, 'response', false)) }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
      throw error
    }
    throw new Error('Original response exists without its admission; reconcile instead of executing again')
  }

  private async completion(admitted: OperationRecord): Promise<CompletionRecord | null> {
    let value: unknown
    try {
      value = await this.readJSON(await this.recordPath(admitted.binding, admitted.operationId, 'response', false))
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
      throw error
    }
    if (!record(value) || !exactKeys(value, ['schemaVersion', 'operationId', 'binding', 'requestDigest', 'response', 'success']) ||
        value.schemaVersion !== COMPLETION_SCHEMA || value.operationId !== admitted.operationId ||
        bindingKey(binding(value.binding)) !== bindingKey(admitted.binding) || value.requestDigest !== admitted.requestDigest ||
        typeof value.success !== 'boolean' || !record(value.response) ||
        !exactKeys(value.response, ['handle', 'operationId', 'payloadSha256', 'totalBytes']) ||
        value.response.operationId !== admitted.operationId || value.response.handle !== resultHandle(admitted.binding, admitted.operationId) ||
        typeof value.response.payloadSha256 !== 'string' || !SHA256.test(value.response.payloadSha256) ||
        !Number.isSafeInteger(value.response.totalBytes) || (value.response.totalBytes as number) <= 0) {
      throw new Error('Original-operation completion does not match its exact admitted request')
    }
    return {
      schemaVersion: COMPLETION_SCHEMA, operationId: admitted.operationId, binding: admitted.binding,
      requestDigest: admitted.requestDigest, success: value.success,
      response: {
        handle: handle(value.response.handle), operationId: admitted.operationId,
        payloadSha256: value.response.payloadSha256, totalBytes: value.response.totalBytes as number,
      },
    }
  }

  private async state(admitted: OperationRecord): Promise<ParticipantOperationState> {
    const completion = await this.completion(admitted)
    if (completion === null) return { ...admitted, state: 'pending' }
    const response = await this.results.readComplete(completion.response.handle, admitted.binding, completion.response.payloadSha256)
    return { ...admitted, state: 'completed', response, success: completion.success }
  }

  /** A durable new admission is the only return that permits first execution. */
  async begin(operationIdValue: string, caller: ParticipantBinding, request: unknown, nativeSource?: NativeOperationSource): Promise<ParticipantOperationState> {
    const owner = binding(caller)
    const operationId = text(operationIdValue, 'operationId')
    const requestJSON = canonicalJSON(request)
    const requestDigest = sha256(requestJSON)
    return this.serialized(`${bindingKey(owner)}\0${operationId}`, async () => {
      let admitted = await this.admissionIfPresent(operationId, owner)
      if (admitted === null) {
        admitted = {
          schemaVersion: OPERATION_SCHEMA, operationId, binding: owner,
          requestDigest, request: JSON.parse(requestJSON) as unknown,
          ...(nativeSource ? { nativeSource: nativeOperationSource(nativeSource) } : {}),
        }
        await this.publishJSON(await this.recordPath(owner, operationId, 'request', true), admitted)
        return { ...admitted, state: 'new' }
      }
      if (admitted.requestDigest !== requestDigest) throw new Error('Original operation identity was reused with a different request')
      return this.state(admitted)
    })
  }

  /** Record only an actual final response, including a truthful error or partial result. */
  async complete(
    operationIdValue: string, caller: ParticipantBinding, request: unknown, response: JsonObject, success = true,
  ): Promise<void> {
    const owner = binding(caller)
    const operationId = text(operationIdValue, 'operationId')
    if (typeof success !== 'boolean') throw new Error('Original response success must be explicit boolean')
    // Reject non-JSON response contents instead of silently dropping them while
    // recording what claims to be the complete original response.
    canonicalJSON(response)
    const receivedResponse = JSON.parse(JSON.stringify(response)) as JsonObject
    const requestDigest = sha256(canonicalJSON(request))
    await this.serialized(`${bindingKey(owner)}\0${operationId}`, async () => {
      const admitted = await this.admitted(operationId, owner)
      if (admitted.requestDigest !== requestDigest) throw new Error('Original response request differs from its admission')
      const prior = await this.completion(admitted)
      if (prior !== null && prior.success !== success) throw new Error('Original response success cannot be changed')
      const retained = await this.results.retain(receivedResponse, owner, operationId)
      if (prior !== null) {
        if (prior.response.payloadSha256 !== retained.payloadSha256 || prior.response.totalBytes !== retained.totalBytes) {
          throw new Error('Original response bytes cannot be changed')
        }
        return
      }
      const completion: CompletionRecord = {
        schemaVersion: COMPLETION_SCHEMA, operationId, binding: owner, requestDigest,
        response: retained, success,
      }
      await this.publishJSON(await this.recordPath(owner, operationId, 'response', false), completion)
    })
  }

  /** Caller authentication is supplied by the Host; absence is not a failure outcome. */
  async read(operationIdValue: string, caller: ParticipantBinding): Promise<ParticipantOperationState> {
    const owner = binding(caller)
    const operationId = text(operationIdValue, 'operationId')
    return this.serialized(`${bindingKey(owner)}\0${operationId}`, async () => this.state(await this.admitted(operationId, owner)))
  }

  /** A missing admission is distinct from a completed operation whose response bytes cannot be read. */
  async readIfAdmitted(operationIdValue: string, caller: ParticipantBinding): Promise<ParticipantOperationState | null> {
    const owner = binding(caller)
    const operationId = text(operationIdValue, 'operationId')
    return this.serialized(`${bindingKey(owner)}\0${operationId}`, async () => {
      const admitted = await this.admissionIfPresent(operationId, owner)
      return admitted === null ? null : this.state(admitted)
    })
  }

  /**
   * Owner-only original-response access after separately authorizing the current
   * recipient. The record keeps its original binding; the recipient does not
   * become its author and does not gain the predecessor's private page handles.
   */
  async readAuthorized(
    operationId: string, originalCaller: ParticipantBinding, authorizedRecipient: ParticipantBinding,
  ): Promise<ParticipantOperationState> {
    binding(authorizedRecipient)
    return this.read(operationId, originalCaller)
  }
}
