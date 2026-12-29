import { createHash } from 'node:crypto'
import { constants, promises as fs } from 'node:fs'
import path from 'node:path'
import { TextDecoder } from 'node:util'
import { gunzipSync, gzipSync } from 'node:zlib'

import type { JsonObject } from './mission-bridge.js'
import type { ParticipantExecutionRecord } from './participant-state.js'
import { unassignedRuntimeFailure } from './participant-state.js'
import { isStoppedAuxiliaryReaderRow } from './participant-stopped-readers.js'

type Range = {path:string; start_byte:number; end_byte:number; sha256:string}
export const EXEC_START_REJECTED = 'The exec runtime was replaced. Stored values and running cells were lost. Prior external tool operations may have completed; inspect their results before retrying. You may continue with a fresh exec call.'
export const EXEC_STREAM_CLOSED = 'gRPC code-mode execution outcome failed: code: \'Unknown error\', message: "h2 protocol error: error reading a body from connection", source: hyper::Error(Body, Error { kind: Io(Custom { kind: BrokenPipe, error: "stream closed because of a broken pipe" }) })'
export const EXEC_FAILURE_RUNTIME_SHA256 = '5d4cbb973a737f5fd9e538ed4c80499b0ca36039a07d62cd212eb4cda2a4a50c'
export const EXEC_SESSION_CLOSED = 'gRPC code-mode session closed'
export const SESSION_CLOSED_RUNTIME_SHA256 = '52dbce953570db90c55c2fba765cbe2f63d3e84cb9bff1b1b611a13962d364c7'

export const REPLACED_YIELD_RUNTIME_SHA256 = 'd800233b6722164efddafb81b9fade3563fb8a2c86d2596890c94967efd797f0'
export const INTERRUPTED_UNASSIGNED_RUNTIME_SHA256 = '857b1a56acdb8506e3446d8e5b8b26a9f4bf22aa7ca2a3b125fd1ed44e0d3285'

export type PendingOutputCell = {execution_id:string; native_thread_id:string; custody_id:string; turn_id:string; call_id:string;
  canonical_call:Range; canonical_tail:Range} & (
    {cell_id:string; canonical_yield:Range | null; interrupted_missing_cell?:true; runtime_failure?:never; canonical_failure?:never}
    | {cell_id:string; canonical_yield:Range; runtime_failure:'replaced_after_yield'; canonical_failure:Range; interrupted_missing_cell?:never}
    | ({canonical_yield:null; canonical_failure:Range; interrupted_missing_cell?:never} &
      ({runtime_failure:'start_rejected'; cell_id:null} | {runtime_failure:'interrupted_before_assignment'; cell_id:null}
        | {runtime_failure:'stream_closed'; cell_id:string}
        | {runtime_failure:'session_closed'; cell_id:string; canonical_replacement:Range})))

const digest = (value: Buffer) => createHash('sha256').update(value).digest('hex')
function requireFact(value: unknown, name: string): asserts value {
  if (!value) throw new Error('stopped_recovery_pending_output_' + name)
}
function object(value: unknown): JsonObject {
  requireFact(value && typeof value === 'object' && !Array.isArray(value),'record_invalid')
  return value as JsonObject
}
function rows(value: unknown): JsonObject[] {
  requireFact(Array.isArray(value),'list_invalid')
  return value.map(object)
}
function exact(value: JsonObject, names: string[]) {
  return Object.keys(value).sort().join('\0') === names.sort().join('\0')
}
function validText(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.trim() === value && !value.includes('\0')
}
export function parsePendingOutputCells(input: unknown, anchor: string, anchoredCalculation = false): PendingOutputCell[] {
  const cells = rows(input).map(row => {
    const ids = ['execution_id','native_thread_id','custody_id','turn_id','call_id']
    const fields = [...ids,'cell_id','canonical_call','canonical_yield','canonical_tail']
    const hasMissing = Object.hasOwn(row, 'interrupted_missing_cell')
    const failure = Object.hasOwn(row,'runtime_failure')
    const lostYield = row.runtime_failure === 'replaced_after_yield'
    const closedSession = row.runtime_failure === 'session_closed'
    if (failure) fields.push('runtime_failure','canonical_failure')
    else if (hasMissing) fields.push('interrupted_missing_cell')
    if (closedSession) fields.push('canonical_replacement')
    requireFact(exact(row, fields)
      && (!hasMissing || row.interrupted_missing_cell === true)
      && ids.every(k=>validText(row[k]))
      && (failure ? (lostYield ? row.canonical_yield !== null : row.canonical_yield === null) && (
        (unassignedRuntimeFailure(row.runtime_failure) && row.cell_id === null)
        || ((row.runtime_failure === 'stream_closed' || closedSession || lostYield) && validText(row.cell_id) && /^(?:g\d+:)?\d+$/.test(row.cell_id)))
        : validText(row.cell_id)), 'cell_invalid')
    const validateRange = (value: unknown) => {
      const r = object(value)
      requireFact(exact(r,['path','start_byte','end_byte','sha256']) && validText(r.path) && path.isAbsolute(r.path)
        && path.normalize(r.path) === r.path && path.basename(r.path).startsWith('rollout-')
        && r.path.endsWith('-' + row.native_thread_id + '.jsonl') && Number.isSafeInteger(r.start_byte)
        && Number(r.start_byte) >= 0 && Number.isSafeInteger(r.end_byte) && Number(r.end_byte) > Number(r.start_byte)
        && typeof r.sha256 === 'string' && /^[0-9a-f]{64}$/.test(r.sha256), 'range_invalid')
    }
    validateRange(row.canonical_call)
    validateRange(row.canonical_tail)
    if (failure) {
      validateRange(row.canonical_failure)
      if (lostYield) validateRange(row.canonical_yield)
      if (closedSession) validateRange(row.canonical_replacement)
    }
    else if (!(row.interrupted_missing_cell === true && row.canonical_yield === null)) validateRange(row.canonical_yield)
    const cell = row as unknown as PendingOutputCell
    const {canonical_call:call,canonical_tail:tail} = cell
    if (cell.runtime_failure === 'replaced_after_yield') {
      requireFact(cell.canonical_yield.path === tail.path && call.end_byte <= cell.canonical_yield.start_byte
        && cell.canonical_yield.end_byte <= cell.canonical_failure.start_byte, 'range_order_invalid')
    } else if (cell.runtime_failure === 'session_closed') {
      requireFact(cell.canonical_replacement.path === tail.path && cell.canonical_failure.end_byte <= cell.canonical_replacement.start_byte
        && cell.canonical_replacement.end_byte <= tail.end_byte, 'range_order_invalid')
    }
    const output = cell.canonical_failure ?? cell.canonical_yield
    if (output === null) {
      requireFact(cell.interrupted_missing_cell === true && call.path === tail.path
        && call.start_byte === tail.start_byte && call.end_byte <= tail.end_byte, 'range_order_invalid')
    } else {
      requireFact(call.path === tail.path && output.path === tail.path && call.start_byte === tail.start_byte
        && call.end_byte <= output.start_byte && output.end_byte <= tail.end_byte,'range_order_invalid')
    }
    return cell
  })
  const assigned = cells.filter(c=>c.cell_id !== null)
  requireFact((anchoredCalculation || cells.some(c=>c.execution_id === anchor))
    && new Set(cells.map(c=>JSON.stringify([c.native_thread_id,c.call_id]))).size === cells.length
    && new Set(assigned.map(c=>JSON.stringify([c.native_thread_id,c.custody_id,c.cell_id]))).size === assigned.length, 'inventory_invalid')
  for (const cell of cells) if (cell.runtime_failure === 'stream_closed') replacementFor(cell,cells)
  return cells
}

/** A broken transport alone does not establish loss of the runtime. Select
 * the first explicitly supplied replacement on this same member's suffix. */
function replacementFor(cell: PendingOutputCell, cells: readonly PendingOutputCell[]) {
  requireFact(cell.runtime_failure === 'stream_closed','cell_invalid')
  const next = cells.filter(c=>c.runtime_failure === 'start_rejected' && c.execution_id === cell.execution_id
    && c.native_thread_id === cell.native_thread_id && c.custody_id === cell.custody_id
    && c.call_id !== cell.call_id && c.canonical_tail.path === cell.canonical_tail.path
    && c.canonical_tail.end_byte === cell.canonical_tail.end_byte
    && c.canonical_call.start_byte >= cell.canonical_failure.end_byte)
    .sort((a,b)=>a.canonical_call.start_byte-b.canonical_call.start_byte)[0]
  requireFact(next?.runtime_failure === 'start_rejected','replacement_missing')
  return next
}

function originalOwner(cell: PendingOutputCell, execution: ParticipantExecutionRecord, before: JsonObject) {
  const member = cell.native_thread_id === execution.nativeThreadId ? execution : execution.nativeHelpers?.[cell.native_thread_id]
  const holders = rows(before.processes).filter(proc=>proc.workspace_root === execution.workspaceRoot && !isStoppedAuxiliaryReaderRow(proc))
  requireFact(cell.execution_id === execution.executionId && member && member.nativeCustodyId === cell.custody_id
    && member.nativeThreadId === cell.native_thread_id && holders.length === 1, 'owner_changed')
  if (cell.runtime_failure) {
    const runtime = object(holders[0]!.native_runtime)
    requireFact(runtime.version === '0.177.4' && runtime.sha256 ===
      (cell.runtime_failure === 'interrupted_before_assignment' ? INTERRUPTED_UNASSIGNED_RUNTIME_SHA256
        : cell.runtime_failure === 'replaced_after_yield' ? REPLACED_YIELD_RUNTIME_SHA256
        : cell.runtime_failure === 'session_closed' ? SESSION_CLOSED_RUNTIME_SHA256 : EXEC_FAILURE_RUNTIME_SHA256)
      && runtime.approval_policy === 'never' && runtime.environment === 'local','runtime_unqualified')
  }
  const files = rows(holders[0]!.canonical_fds).filter(fd=>fd.path === cell.canonical_tail.path)
  const original = cell.runtime_failure === 'session_closed' ? cell.canonical_replacement
    : cell.canonical_failure ?? cell.canonical_yield ?? cell.canonical_call
  requireFact(original && Number.isSafeInteger(original.end_byte), 'range_invalid')
  requireFact(files.length === 1 && Number.isSafeInteger(files[0]!.bytes) && original.end_byte <= Number(files[0]!.bytes)
    && Number(files[0]!.bytes) <= cell.canonical_tail.end_byte, 'fd_changed')
  return files[0]!
}

/** Only a stopped service may select an EOF. The private original stays replayable when its live rollout later grows. */
export async function readPendingOutputTail(cell: PendingOutputCell, execution: ParticipantExecutionRecord, before: JsonObject) {
  const fd = originalOwner(cell,execution,before), tail = cell.canonical_tail
  requireFact(await fs.realpath(tail.path) === tail.path, 'path_changed')
  const file = await fs.open(tail.path,constants.O_RDONLY | constants.O_NOFOLLOW)
  try {
    const stat = await file.stat(), begin = Math.max(0,tail.start_byte-1)
    requireFact(stat.isFile() && stat.nlink === 1 && stat.dev === fd.device && stat.ino === fd.inode && stat.size === tail.end_byte,'inode_or_eof_changed')
    const data = Buffer.alloc(stat.size-begin)
    for (let n=0;n<data.length;) {
      const {bytesRead} = await file.read(data,n,data.length-n,begin+n)
      requireFact(bytesRead>0,'tail_truncated')
      n+=bytesRead
    }
    const ended = await file.stat()
    requireFact(stat.size === ended.size && stat.mtimeMs === ended.mtimeMs && stat.ctimeMs === ended.ctimeMs
      && (begin === tail.start_byte || data[0] === 10), 'tail_changed')
    const raw = data.subarray(tail.start_byte-begin)
    requireFact(digest(raw) === tail.sha256,'tail_digest_changed')
    return gzipSync(raw, cell.runtime_failure === 'replaced_after_yield' || cell.runtime_failure === 'session_closed'
      ? {level:1} : {}).toString('base64')
  } finally { await file.close() }
}

function yieldedCell(output: unknown): string | undefined {
  const first = Array.isArray(output) ? output[0] : undefined
  const text = Array.isArray(output) ? (first?.type === 'input_text' ? first.text : undefined) : output
  return typeof text === 'string' ? /^Script running with cell ID (\S+)\nWall time \d+(?:\.\d+)? seconds\nOutput:\n/.exec(text)?.[1] : undefined
}

function abortedByUser(output: unknown): boolean {
  const first = Array.isArray(output) ? output[0] : undefined
  const text = Array.isArray(output)
    ? (output.length === 1 && first !== null && typeof first === 'object' && !Array.isArray(first)
      && Object.keys(first).length === 2 && first.type === 'input_text' ? first.text : undefined)
    : output
  return typeof text === 'string' && /^aborted by user after \d+(?:\.\d+)?s$/.test(text)
}

/** On this producer cancellation can drop the awaiting caller after handoff
 * to the stream driver, before the Session receives a cell ID. The direct
 * abort is evidence about the caller only. Even a fully drained command
 * census cannot certify that the detached program never ran. */
function verifyInterruptedStart(cell: Extract<PendingOutputCell, {runtime_failure:'interrupted_before_assignment'}>,
  raw: Buffer, fd: JsonObject): JsonObject {
  const {canonical_call:call,canonical_failure:failure,canonical_tail:tail} = cell
  const utf8 = new TextDecoder('utf-8',{fatal:true})
  const original = (range:Range) => {
    const line = raw.subarray(range.start_byte-tail.start_byte, range.end_byte-tail.start_byte)
    requireFact(line.at(-1) === 10 && line.indexOf(10) === line.length-1 && digest(line) === range.sha256,'original_changed')
    const event = object(JSON.parse(utf8.decode(line))), payload = object(event.payload)
    requireFact(event.type === 'response_item' && payload.call_id === cell.call_id && validText(payload.id)
      && object(payload.internal_chat_message_metadata_passthrough).turn_id === cell.turn_id, 'original_changed')
    return payload
  }
  const request = original(call), reply = original(failure)
  requireFact(request.type === 'custom_tool_call' && request.name === 'exec' && typeof request.input === 'string'
    && validText(request.input.trim()) && call.end_byte === failure.start_byte, 'call_changed')
  requireFact(reply.type === 'custom_tool_call_output' && reply.name == null && reply.id !== request.id
    && typeof reply.output === 'string' && abortedByUser(reply.output), 'original_changed')
  let aborted = false
  for (let start=failure.end_byte-tail.start_byte;start<raw.length;) {
    const end = raw.indexOf(10,start)+1
    requireFact(end>start, 'line_truncated')
    const event = object(JSON.parse(utf8.decode(raw.subarray(start,end)))), payload = object(event.payload)
    if (event.type === 'event_msg' && payload.type === 'turn_aborted') {
      requireFact(!aborted && payload.reason === 'interrupted' && payload.turn_id === cell.turn_id
        && end + tail.start_byte <= Number(fd.bytes), 'interruption_changed')
      aborted = true
    } else {
      // The native interruption may append accounting and a turn message.
      // No second primary, notification, command, tool call or later turn
      // can establish the fate of an unassigned start.
      requireFact((event.type === 'event_msg' && payload.type === 'token_count')
        || (event.type === 'response_item' && payload.type === 'message' && payload.call_id == null
          && payload.id !== request.id && payload.id !== reply.id), 'interruption_changed')
    }
    start=end
  }
  requireFact(aborted,'original_missing')
  return {basis:'interrupted_unassigned_code_mode_start', runtime_failure:cell.runtime_failure,native_terminal_result:null,
    execution_outcome:'unknown_after_interrupted_start',lower_operation_outcomes:'retained_under_original_owners',
    native_thread_id:cell.native_thread_id,turn_id:cell.turn_id,call_id:cell.call_id,cell_id:null,
    original_call_sha256:call.sha256,original_yield_sha256:null,original_failure_sha256:failure.sha256,
    turn_aborted_interrupted:true,stopped_tail_sha256:tail.sha256,device:fd.device,inode:fd.inode,waits:[]}
}

/** Only the reader is resolved. Preserve lower operations in their original raw transcript and under their own owners. */
export function verifyPendingOutputTail(cell: PendingOutputCell, execution: ParticipantExecutionRecord, before: JsonObject,
  encoded: string, selectedCells: readonly PendingOutputCell[] = []): JsonObject {
  const fd = originalOwner(cell,execution,before)
  const {canonical_tail:tail,canonical_call:call,canonical_yield:yielded} = cell
  const replacement = cell.runtime_failure === 'stream_closed' ? replacementFor(cell,selectedCells) : undefined
  if (Object.hasOwn(cell,'runtime_failure') || Object.hasOwn(cell,'canonical_failure')) {
    parsePendingOutputCells(replacement ? [cell,replacement] : [cell],cell.execution_id)
  } else if (yielded === null) requireFact(cell.interrupted_missing_cell === true, 'cell_invalid')
  const raw = gunzipSync(Buffer.from(encoded,'base64'),{maxOutputLength:tail.end_byte-tail.start_byte})
  requireFact(raw.length === tail.end_byte-tail.start_byte && digest(raw) === tail.sha256 && raw.at(-1) === 10,'tail_digest_changed')
  if (cell.runtime_failure === 'interrupted_before_assignment') {
    requireFact(cell.native_thread_id !== execution.nativeThreadId, 'owner_changed')
    return verifyInterruptedStart(cell, raw, fd)
  }
  if (replacement) {
    // Recheck the selected later receipt in this exact original, including
    // its complete suffix, without reopening a now-growing live rollout.
    originalOwner(replacement,execution,before)
    const suffix = replacement.canonical_tail
    requireFact(digest(raw.subarray(suffix.start_byte-tail.start_byte)) === suffix.sha256,'replacement_changed')
  }
  const utf8 = new TextDecoder('utf-8',{fatal:true}), waits = new Map<string,{turn:unknown; response?:string}>()
  const outputIds = new Set<string>(), opened = new Set<string>(), failures = new Set<string>()
  const requests = new Map<string,{turn:unknown; at:number; exec:boolean; seen:boolean}>()
  let loss: JsonObject | undefined
  let yieldedOnce = false, abortedTurn = false
  let abortedCallOutput: string | null = null
  for (let start=0;start<raw.length;) {
    const end = raw.indexOf(10,start)+1
    requireFact(end>start,'line_truncated')
    const line = raw.subarray(start,end), event = object(JSON.parse(utf8.decode(line))), v = object(event.payload)
    if (event.type === 'event_msg' && v.type === 'turn_aborted' && v.reason === 'interrupted' && v.turn_id === cell.turn_id) {
      abortedTurn = true
    } else if (event.type === 'response_item') {
      const turn = (v.internal_chat_message_metadata_passthrough as JsonObject | undefined)?.turn_id
      const at = start + tail.start_byte, ident = v.call_id
      if ((cell.runtime_failure === 'replaced_after_yield' || cell.runtime_failure === 'session_closed') && validText(ident)) {
        // The session-closed producer reports loss on a subsequent exec without
        // leaving a second collection head. A previously yielded cell can also
        // see a replacement notice on a wait for a different cell.
        if ((v.type === 'custom_tool_call' && v.name === 'exec')
            || (v.type === 'function_call' && v.name === 'wait')) {
          requireFact(!requests.has(ident), 'request_reused')
          if (cell.runtime_failure === 'session_closed' && v.name === 'exec') {
            requireFact(typeof v.input === 'string' && v.input.length, 'call_changed')
          }
          requests.set(ident, {turn, at, exec:v.name === 'exec', seen:false})
        } else if (v.type === 'custom_tool_call_output' && v.name == null || v.type === 'function_call_output') {
          const request = requests.get(ident)
          if (request) {
            requireFact(!request.seen, 'primary_repeated')
            request.seen = true
          }
          const failure = cell.runtime_failure === 'session_closed' ? cell.canonical_replacement : cell.canonical_failure
          if (at === failure.start_byte) {
            requireFact(request && (cell.runtime_failure === 'session_closed'
              ? request.exec && failures.has(cell.call_id) && request.at >= cell.canonical_failure.end_byte
              : yieldedOnce && request.at >= cell.canonical_yield.end_byte)
              && ident !== cell.call_id && validText(turn) && request.turn === turn
              && v.type === (request.exec ? 'custom_tool_call_output' : 'function_call_output')
              && v.name == null && v.output === EXEC_START_REJECTED
              && end + tail.start_byte === failure.end_byte && digest(line) === failure.sha256
              && (v.id == null || validText(v.id) && !outputIds.has(v.id)), 'replacement_changed')
            if (validText(v.id)) outputIds.add(v.id)
            loss = {replacement_call_id:ident, replacement_turn_id:turn, replacement_tool:request.exec?'exec':'wait'}
          }
        }
      }
      const target = ident === cell.call_id ? cell : replacement && ident === replacement.call_id ? replacement : undefined
      if (target && v.type === 'custom_tool_call_output' && v.name === 'exec') {
        // Code Mode injects notify(text) as a named output. Its primary tool result is unnamed.
        requireFact(opened.has(target.call_id) && turn === target.turn_id && validText(v.id) && !outputIds.has(v.id)
          && typeof v.output === 'string' && v.output.trim().length > 0, 'notification_invalid')
        outputIds.add(v.id)
      } else if (target) {
        if (v.type === 'custom_tool_call') {
          const origin = target.canonical_call
          requireFact(at === origin.start_byte && end + tail.start_byte === origin.end_byte && digest(line) === origin.sha256
            && turn === target.turn_id, 'original_changed')
          requireFact(!opened.has(target.call_id) && !yieldedOnce && abortedCallOutput === null && v.name === 'exec'
            && typeof v.input === 'string' && v.input.length,'call_changed')
          opened.add(target.call_id)
        } else if (target.runtime_failure && target.runtime_failure !== 'replaced_after_yield') {
          // Only the native unframed primary is evidence. Script output has
          // a frame, and notify(text) is a distinct named item above.
          const failure = target.canonical_failure
          requireFact(at === failure.start_byte && end + tail.start_byte === failure.end_byte && digest(line) === failure.sha256
            && turn === target.turn_id,'original_changed')
          requireFact(opened.has(target.call_id) && !failures.has(target.call_id)
            && v.type === 'custom_tool_call_output' && v.name == null
            && v.output === (target.runtime_failure === 'start_rejected' ? EXEC_START_REJECTED
              : target.runtime_failure === 'session_closed' ? EXEC_SESSION_CLOSED : EXEC_STREAM_CLOSED)
            && (v.id == null || (validText(v.id) && !outputIds.has(v.id))), 'failure_changed')
          if (typeof v.id === 'string') outputIds.add(v.id)
          failures.add(target.call_id)
        } else if (yielded !== null) {
          requireFact(at === yielded.start_byte && end + tail.start_byte === yielded.end_byte && digest(line) === yielded.sha256
            && turn === cell.turn_id, 'original_changed')
          requireFact(opened.has(cell.call_id) && !yieldedOnce && v.type === 'custom_tool_call_output' && v.name == null
            && yieldedCell(v.output) === cell.cell_id && (v.id == null || (validText(v.id) && !outputIds.has(v.id))), 'yield_changed')
          if (typeof v.id === 'string') outputIds.add(v.id)
          yieldedOnce = true
        } else {
          requireFact(cell.interrupted_missing_cell === true && opened.has(cell.call_id) && !yieldedOnce && abortedCallOutput === null
            && turn === cell.turn_id && v.type === 'custom_tool_call_output' && v.name == null
            && abortedByUser(v.output) && (v.id == null || (validText(v.id) && !outputIds.has(v.id))), 'yield_changed')
          if (typeof v.id === 'string') outputIds.add(v.id)
          abortedCallOutput = digest(line)
        }
      } else if ((v.type === 'custom_tool_call_output'
        || ((cell.runtime_failure === 'stream_closed' || cell.runtime_failure === 'session_closed') && v.type === 'function_call_output'))
        && yieldedCell(v.output) === cell.cell_id) {
        throw new Error('stopped_recovery_pending_output_cell_reused')
      } else if (v.type === 'function_call' && v.name === 'wait') {
        const args = object(JSON.parse(String(v.arguments)))
        if (args.cell_id === cell.cell_id) {
          requireFact(yieldedOnce && validText(ident) && validText(turn) && !waits.has(ident), 'wait_changed')
          waits.set(ident,{turn})
        }
      } else if (v.type === 'function_call_output' && typeof ident === 'string' && waits.has(ident)) {
        const wait = waits.get(ident)!
        const lostWait = cell.runtime_failure === 'replaced_after_yield' && v.name == null
          && (v.output === EXEC_START_REJECTED || v.output === 'gRPC code-mode session closed'
            || v.output === 'gRPC code-mode host timed out waiting for wait response'
            || v.output === 'cell belongs to a stale code-mode host generation')
        const matched = yieldedCell(v.output) === cell.cell_id || lostWait || (cell.interrupted_missing_cell === true && abortedByUser(v.output))
        requireFact(!wait.response && turn === wait.turn && matched, 'wait_not_yielded')
        wait.response = digest(line)
      }
    }
    start=end
  }
  if (cell.runtime_failure === 'replaced_after_yield') {
    requireFact(opened.has(cell.call_id) && yieldedOnce && loss, 'replacement_missing')
    return {basis:'native_code_mode_runtime_failure',runtime_failure:cell.runtime_failure,native_terminal_result:null,
      execution_outcome:'unknown_after_runtime_failure',lower_operation_outcomes:'retained_under_original_owners',
      native_thread_id:cell.native_thread_id,turn_id:cell.turn_id,call_id:cell.call_id,cell_id:cell.cell_id,
      original_call_sha256:call.sha256,original_yield_sha256:cell.canonical_yield.sha256,
      ...loss,replacement_failure_sha256:cell.canonical_failure.sha256,
      stopped_tail_sha256:tail.sha256,device:fd.device,inode:fd.inode,
      waits:[...waits].map(([id,w])=>({call_id:id,turn_id:w.turn,response_sha256:w.response ?? null}))}
  }
  if (cell.runtime_failure) {
    requireFact(failures.has(cell.call_id) && (!replacement || failures.has(replacement.call_id)), 'original_missing')
    if (cell.runtime_failure === 'session_closed') requireFact(loss, 'replacement_missing')
    return {basis:'native_code_mode_runtime_failure',runtime_failure:cell.runtime_failure,native_terminal_result:null,
      execution_outcome:'unknown_after_runtime_failure',lower_operation_outcomes:'retained_under_original_owners',
      native_thread_id:cell.native_thread_id,turn_id:cell.turn_id,call_id:cell.call_id,cell_id:cell.cell_id,
      original_call_sha256:call.sha256,original_yield_sha256:null,original_failure_sha256:cell.canonical_failure.sha256,
      ...(cell.runtime_failure === 'session_closed' ? {...loss,replacement_failure_sha256:cell.canonical_replacement.sha256} : {}),
      ...(replacement ? {replacement_call_id:replacement.call_id,replacement_turn_id:replacement.turn_id,
        replacement_failure_sha256:replacement.canonical_failure.sha256} : {}),
      stopped_tail_sha256:tail.sha256,device:fd.device,inode:fd.inode,waits:[]}
  }
  if (cell.interrupted_missing_cell === true) {
    requireFact(opened.has(cell.call_id) && abortedTurn && (yielded !== null ? yieldedOnce : abortedCallOutput !== null), 'original_missing')
    return {basis:'interrupted_turn_missing_code_mode_cell',native_terminal_result:null,execution_outcome:'unknown_after_last_yield',
      lower_operation_outcomes:'retained_under_original_owners',native_thread_id:cell.native_thread_id,turn_id:cell.turn_id,call_id:cell.call_id,
      cell_id:cell.cell_id,original_call_sha256:call.sha256,original_yield_sha256:yielded ? yielded.sha256 : null,
      ...(abortedCallOutput ? {original_aborted_call_output_sha256:abortedCallOutput} : {}),
      turn_aborted_interrupted:true,stopped_tail_sha256:tail.sha256,
      device:fd.device,inode:fd.inode,waits:[...waits].map(([id,w])=>({call_id:id,turn_id:w.turn,response_sha256:w.response ?? null}))}
  }
  requireFact(opened.has(cell.call_id) && yieldedOnce,'original_missing')
  return {basis:'physically_interrupted_native_collection',native_terminal_result:null,execution_outcome:'unknown_after_last_yield',
    lower_operation_outcomes:'retained_under_original_owners',native_thread_id:cell.native_thread_id,turn_id:cell.turn_id,call_id:cell.call_id,
    cell_id:cell.cell_id,original_call_sha256:call.sha256,original_yield_sha256:yielded!.sha256,stopped_tail_sha256:tail.sha256,
    device:fd.device,inode:fd.inode,waits:[...waits].map(([id,w])=>({call_id:id,turn_id:w.turn,response_sha256:w.response ?? null}))}
}
