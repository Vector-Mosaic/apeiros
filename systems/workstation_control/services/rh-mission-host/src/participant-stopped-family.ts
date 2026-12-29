import { createHash } from 'node:crypto'
import { constants, promises as fs } from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { isDeepStrictEqual as same } from 'node:util'
import { managedInitialTurnDigest, isNativeArgumentListStartupRefusal, isQualifiedNativeArgumentListStartupRefusal, NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256,
  isQualifiedNativeNulStartupRefusal, isQualifiedNativeNulProducer, NATIVE_NUL_COMMAND_DISPLAY,
  type ManagedParticipantCommand } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject } from './mission-bridge.js'
import { isCollectionSettled, participantRequestBindingMetadata, unassignedRuntimeFailure, type ParticipantClosedNativeCustody, type ParticipantCodeModeRuntimeFailure,
  type ParticipantExecutionRecord } from './participant-state.js'
import { isStoppedAuxiliaryReaderRow } from './participant-stopped-readers.js'
import { finishedResearchTurn, hasContinuation, sameContinuation, stoppedModeMatches } from './participant-stopped-mode.js'

function requireFact(value: unknown, cause: string): asserts value {
  if (!value) throw new Error('stopped_recovery_peer_' + cause)
}
function object(value: unknown): JsonObject {
  requireFact(value && typeof value === 'object' && !Array.isArray(value), 'record_invalid')
  return value as JsonObject
}
function rows(value: unknown): JsonObject[] {
  requireFact(Array.isArray(value), 'array_invalid')
  return value.map(object)
}
function text(value: unknown): string {
  requireFact(typeof value === 'string' && value.length && !value.includes('\0'), 'identity_invalid')
  return value
}
const empty = (value: unknown): boolean => Array.isArray(value) && value.length === 0
const natural = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) >= 0
const time = (value: unknown): number => Date.parse(text(value))

export interface FailedCommandFamily {
  execution_id: string
  native_thread_id: string
  custody_id: string
  turn_id: string
  item_id: string
  canonical_item: { path: string; start_byte: number; end_byte: number; sha256: string }
}

export interface StoppedOutputHelper {
  nativeThreadId: string
  custodyId: string
  cells: {turnId:string; callId:string; cellId:string | null; interruptedMissingCell?:true; runtimeFailure?:ParticipantCodeModeRuntimeFailure}[]
}

export interface ContainedHelperCommand extends FailedCommandFamily {
  process_id: string
}

type CommandTarget = FailedCommandFamily | ContainedHelperCommand

function isHelperCommand(target: CommandTarget): target is ContainedHelperCommand {
  return Object.hasOwn(target, 'process_id')
}

function failedCommandSource(target: CommandTarget, execution: ParticipantExecutionRecord, before: JsonObject, memberRefusal = false) {
  const member = (isHelperCommand(target) || memberRefusal) && target.native_thread_id !== execution.nativeThreadId ? execution.nativeHelpers?.[target.native_thread_id] : execution
  requireFact(member && target.execution_id === execution.executionId && target.native_thread_id === member.nativeThreadId
    && target.custody_id === member.nativeCustodyId && text(target.turn_id) && text(target.item_id)
    && (!isHelperCommand(target) || (target.native_thread_id !== execution.nativeThreadId && text(target.process_id))),
  'failed_command_binding_changed')
  const source = target.canonical_item
  requireFact(path.isAbsolute(text(source.path)) && path.basename(source.path).startsWith('rollout-')
    && source.path.endsWith('-' + target.native_thread_id + '.jsonl') && natural(source.start_byte)
    && natural(source.end_byte) && source.end_byte > source.start_byte
    && source.end_byte - source.start_byte <= 32 * 1024 * 1024 && /^[0-9a-f]{64}$/.test(source.sha256), 'failed_command_range_invalid')
  const owners = rows(before.processes).filter(p => p.workspace_root === execution.workspaceRoot && !isStoppedAuxiliaryReaderRow(p))
  requireFact(owners.length === 1, 'failed_command_process_ambiguous')
  const owner = owners[0]!, files = rows(owner.canonical_fds).filter(f => f.path === source.path)
  requireFact(files.length === 1 && natural(files[0]!.bytes) && source.end_byte <= files[0]!.bytes, 'failed_command_original_unbound')
  const runtime = object(owner.native_runtime)
  const producer = runtime.version === '0.169.0'
    ? memberRefusal || (isHelperCommand(target) ? /^[0-9a-f]{64}$/.test(text(runtime.sha256)) : runtime.sha256 === NATIVE_STARTUP_REFUSAL_EXECUTABLE_SHA256)
    : memberRefusal && isQualifiedNativeNulProducer(runtime.version, runtime.sha256)
  requireFact(producer && runtime.approval_policy === 'never' && runtime.environment === 'local', 'failed_command_native_runtime_changed')
  return {file:files[0]!, runtime, owner}
}

/** The original is private evidence. Preserve its complete bytes for verification on restart. */
export async function readFailedCommandOriginal(target: FailedCommandFamily, execution: ParticipantExecutionRecord, before: JsonObject): Promise<JsonObject> {
  requireFact(!isHelperCommand(target),'failed_command_variant_changed')
  return readCommandOriginal(target, execution, before)
}

export async function readContainedHelperCommandOriginal(target: ContainedHelperCommand,
  execution: ParticipantExecutionRecord, before: JsonObject): Promise<JsonObject> {
  requireFact(isHelperCommand(target),'failed_command_variant_changed')
  return readCommandOriginal(target, execution, before)
}

async function readCommandOriginal(target: CommandTarget, execution: ParticipantExecutionRecord, before: JsonObject): Promise<JsonObject> {
  const {file:fd} = failedCommandSource(target, execution, before)
  const original = {canonical_line: await readBoundNativeRecord(target.canonical_item, fd)}
  verifyFailedCommand(target, execution, before, original)
  return original
}

/** Read the exact original record from the inode opened by the censused native owner. */
export async function readBoundNativeRecord(source: FailedCommandFamily['canonical_item'], fd: JsonObject): Promise<string> {
  requireFact(fd.path === source.path && natural(source.start_byte) && natural(source.end_byte)
    && source.end_byte > source.start_byte && source.end_byte - source.start_byte <= 32 * 1024 * 1024
    && natural(fd.bytes) && source.end_byte <= fd.bytes, 'failed_command_range_invalid')
  requireFact(await fs.realpath(source.path) === source.path, 'failed_command_canonical_path_changed')
  const file = await fs.open(source.path, constants.O_RDONLY | constants.O_NOFOLLOW)
  try {
    const stat = await file.stat()
    requireFact(stat.isFile() && stat.nlink === 1 && stat.dev === fd.device && stat.ino === fd.inode && stat.size >= Number(fd.bytes),
      'failed_command_original_changed')
    const begin = source.start_byte === 0 ? 0 : source.start_byte - 1
    const buffer = Buffer.alloc(source.end_byte - begin)
    let read = 0
    while (read < buffer.length) {
      const { bytesRead } = await file.read(buffer, read, buffer.length - read, begin + read)
      requireFact(bytesRead > 0, 'failed_command_original_truncated')
      read += bytesRead
    }
    requireFact(source.start_byte === 0 || buffer[0] === 10, 'failed_command_range_not_a_record')
    const line = buffer.subarray(source.start_byte - begin)
    requireFact(line.at(-1) === 10 && !line.subarray(0,-1).includes(10)
      && createHash('sha256').update(line).digest('hex') === source.sha256, 'failed_command_original_digest_changed')
    return new TextDecoder('utf-8', {fatal:true}).decode(line)
  } finally { await file.close() }
}

function insideWorkspace(cwd: unknown, root: string): boolean {
  if (cwd === root || cwd === pathToFileURL(root).href) return true
  if (typeof cwd !== 'string') return false
  let actual = cwd
  if (cwd.startsWith('file://')) {
    try { actual = fileURLToPath(cwd) } catch { return false }
  }
  if (!path.isAbsolute(actual) || path.normalize(actual) !== actual) return false
  const rel = path.relative(root, actual)
  return rel.length > 0 && !rel.startsWith('..') && !path.isAbsolute(rel)
}

function verifyFailedCommand(target: CommandTarget, execution: ParticipantExecutionRecord, before: JsonObject, original: JsonObject, memberRefusal = false) {
  const {owner,runtime} = failedCommandSource(target, execution, before, memberRefusal)
  const line = text(original.canonical_line), length = target.canonical_item.end_byte - target.canonical_item.start_byte
  requireFact(Buffer.byteLength(line) === length && line.endsWith('\n') && !line.slice(0,-1).includes('\n')
    && createHash('sha256').update(line).digest('hex') === target.canonical_item.sha256, 'failed_command_original_digest_changed')
  const event = object(JSON.parse(line)), body = object(event.payload), item = object(body.item), duration = object(item.duration)
  requireFact(event.type === 'event_msg' && body.type === 'item_completed' && body.thread_id === target.native_thread_id
    && body.turn_id === target.turn_id && item.type === 'CommandExecution' && item.id === target.item_id
    && (isHelperCommand(target) ? insideWorkspace(item.cwd, execution.workspaceRoot)
      : (item.cwd === execution.workspaceRoot || item.cwd === pathToFileURL(execution.workspaceRoot).href))
    && Array.isArray(item.command) && item.command.length > 0 && item.command.every(value => typeof value === 'string')
    && item.source === 'unified_exec_startup', isHelperCommand(target) ? 'helper_command_canonical_binding_changed' : 'failed_command_not_original_startup_refusal')
  if (isHelperCommand(target)) {
    requireFact(item.process_id === target.process_id && item.status === 'failed' && (item.exit_code === -1 || item.exit_code === 137)
      && natural(duration.secs) && natural(duration.nanos) && duration.nanos < 1_000_000_000
      && natural(body.started_at_ms) && natural(body.completed_at_ms) && body.started_at_ms <= body.completed_at_ms
      && body.completed_at_ms <= time(before.observed_at) && typeof item.aggregated_output === 'string',
      'helper_command_canonical_terminal_changed')
  } else {
    const projection = {type:'commandExecution',id:item.id,source:'unifiedExecStartup',processId:null,
      status:item.status,exitCode:item.exit_code,aggregatedOutput:item.aggregated_output,durationMs:0}
    // A printed diagnostic or a literal backslash escape is insufficient.
    // Require the NUL in the original argv before projecting the native item.
    const qualified = memberRefusal && (runtime.version === '0.169.0'
      ? isQualifiedNativeArgumentListStartupRefusal(text(runtime.sha256),projection)
      : !Object.hasOwn(item,'processId') && item.command.some(arg => arg.includes('\0'))
        && isQualifiedNativeNulStartupRefusal(runtime.version, runtime.sha256, {...projection,command:NATIVE_NUL_COMMAND_DISPLAY}))
    requireFact(!Object.hasOwn(item,'process_id') && same(duration,{secs:0,nanos:0}) && (memberRefusal
      ? qualified && natural(owner.start_unix_ms)
        && natural(body.started_at_ms) && body.started_at_ms === body.completed_at_ms && body.completed_at_ms === time(event.timestamp)
        && owner.start_unix_ms <= body.started_at_ms && body.started_at_ms <= time(before.observed_at)
      : isNativeArgumentListStartupRefusal(projection)), 'failed_command_not_original_startup_refusal')
  }
}

/** Bind each exact failed startup to the producing member in this native process. */
export async function maintenanceRefusalOriginals(targets: FailedCommandFamily[], execution: ParticipantExecutionRecord,
  before: JsonObject, retained?: JsonObject[]) {
  requireFact(retained === undefined || retained.length === targets.length,'startup_refusal_inventory_changed')
  return Promise.all(targets.map(async (target,index) => {
    const {file}=failedCommandSource(target,execution,before,true)
    const original=retained?.[index] ?? {canonical_line:await readBoundNativeRecord(target.canonical_item,file)}
    verifyFailedCommand(target,execution,before,original,true)
    return original
  }))
}

export function pendingRefusalCommands(targets: FailedCommandFamily[]) {
  return targets.map(t=>({nativeThreadId:t.native_thread_id,turnId:t.turn_id,itemId:t.item_id,
    processId:null,status:'failed',exitCode:-1,descendantStatus:'unestablished'}))
}

export function pendingContainedHelperCommand(target: ContainedHelperCommand) {
  return {nativeThreadId:target.native_thread_id,turnId:target.turn_id,itemId:target.item_id,
    processId:target.process_id,status:'failed',exitCode:137,descendantStatus:'unestablished'}
}

/** A read-only poll gets a fresh operation ID even when a settled process has no new state. */
export function withoutTerminalPollId(report: JsonObject): JsonObject {
  const value = structuredClone(report)
  if (value.nativeOutcome) {
    const native = object(value.nativeOutcome), result = native.result ? object(native.result) : null
    const pollId = text(native.operationId)
    if (/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i.test(pollId)
        && native.state === 'completed' && result && result.snapshotMode === 'current' && result.controlApplied === false
        && result.error === null && result.sourceCommandMatches === true && result.exited === true && result.descendantStatus === 'settled') {
      native.operationId = {readOnlyTerminalPoll:true}
    }
  }
  return value
}

function withoutObservationTimes(readback: JsonObject, checkedOutput = false, unavailable: string[] = [], allowFailedPoll = false): JsonObject {
  const value = structuredClone(readback), member = object(value.participant ?? value)
  delete member.observedAt
  for (const helper of rows(member.internalHelpers)) delete helper.observedAt
  if (value.calculations) {
    const calculations = object(value.calculations)
    delete calculations.observed_at
    if (unavailable.length || (allowFailedPoll && Array.isArray(calculations.calculations))) calculations.calculations = rows(calculations.calculations).map(r=>
      unavailable.includes(text(r.calculation_id)) || (allowFailedPoll && r.state === 'failed_without_receipt') ? withoutTerminalPollId(r) : r)
  }
  if (checkedOutput) delete value.nativeOutputs
  return value
}

export function heldMemberClosure(execution: ParticipantExecutionRecord, member: JsonObject, custodyId: string,
  past: Record<string, ParticipantClosedNativeCustody>, closedAt: string, failed?: FailedCommandFamily): ParticipantClosedNativeCustody {
  if (failed) requireFact(!isHelperCommand(failed), 'failed_command_variant_changed')
  return {...memberInventory(execution,member,custodyId,past,failed),closedAt}
}

export type HeldCommandInventory = Omit<ParticipantClosedNativeCustody,'closedAt'>
function memberInventory(execution: ParticipantExecutionRecord, member: JsonObject, custodyId: string,
  past: Record<string, ParticipantClosedNativeCustody>, failed?: CommandTarget, output?: StoppedOutputHelper,
  refusals: FailedCommandFamily[] = [], verifiedInitial?:string): HeldCommandInventory {
  const control = object(member.control), threadId = text(member.threadId)
  requireFact(member.executionId === execution.executionId && control.executionId === execution.executionId && control.custodyId === custodyId
    && control.held === true && !control.unsupportedReason && member.freshness === 'fresh' && member.pendingOwnerOperations === 0
    && ['connection_lifetime','closed_custody'].includes(String(member.commandCoverage)) && (member.unsubmittedInitialTurnSha256===undefined || (verifiedInitial!==undefined && member.unsubmittedInitialTurnSha256===verifiedInitial))
    && empty(member.uncertainInputs) && empty(member.readErrors) && empty(control.admittedToolCalls)
    && (output ? output.nativeThreadId === threadId && output.custodyId === custodyId && sameCells(control.unresolvedCodeModeExecutions,output.cells)
      : empty(control.unresolvedCodeModeExecutions))
    && ['admittedTools','activeInference','activeOwnerOperations'].every(k => control[k] === 0)
    && natural(control.blockedTools) && natural(control.waitingInference) && natural(control.commandSequence), 'member_work_unresolved')
  const prior = new Map<string, ManagedParticipantCommand>()
  for (const original of Object.values(past)) if (original.custodyId !== custodyId) {
    for (const command of original.commands) prior.set(JSON.stringify([command.turnId,command.itemId]), command)
  }
  const commands: ManagedParticipantCommand[] = [], seen = new Set<string>()
  let confirmed = false
  const foundRefusals = new Set<FailedCommandFamily>()
  for (const raw of rows(member.commands)) {
    const targeted = failed !== undefined && raw.turnId === failed.turn_id && raw.itemId === failed.item_id
    const refusal = refusals.find(t=>t.turn_id===raw.turnId && t.item_id===raw.itemId)
    if (refusal) {
      requireFact(!targeted && refusal.native_thread_id===threadId && refusal.custody_id===custodyId && raw.processId===null
        && raw.status==='failed' && raw.exitCode===-1 && raw.descendantStatus==='unestablished', 'startup_refusal_member_changed')
      foundRefusals.add(refusal)
    } else if (targeted) {
      requireFact(threadId === failed.native_thread_id && custodyId === failed.custody_id && raw.status === 'failed'
        && raw.descendantStatus === 'unestablished' && (isHelperCommand(failed)
          ? raw.exitCode === 137 && raw.processId === failed.process_id : raw.exitCode === -1 && raw.processId === null),
      'failed_command_status_changed')
      confirmed = true
    } else if (raw.processId === null) {
      // Only the native owner or a verified prior closure can have established
      // this settlement. Ordinary recovery never upgrades a pending refusal.
      requireFact(raw.status === 'declined' || (raw.status === 'failed' && raw.exitCode === -1 && raw.descendantStatus === 'settled'), 'command_unsettled')
    } else requireFact(text(raw.processId) && ['completed','failed'].includes(String(raw.status)) && raw.descendantStatus === 'settled', 'command_unsettled')
    const key = JSON.stringify([text(raw.turnId),text(raw.itemId)])
    requireFact(!seen.has(key), 'command_duplicate'); seen.add(key)
    if (prior.has(key)) {
      requireFact(!targeted && !refusal && same(prior.get(key), raw), 'original_command_changed')
    } else {
      if (Object.hasOwn(raw, 'canonicalStartupFailureSha256')) {
        requireFact(!targeted && past[custodyId]?.commands.some(command => same(command, raw)),
          'unsubstantiated_startup_failure_reference')
      }
      const command = structuredClone(raw)
      if (refusal) command.descendantStatus='settled'
      if (targeted) {
        command.descendantStatus = 'settled'
        if (isHelperCommand(failed)) command.canonicalStartupFailureSha256 = failed.canonical_item.sha256
      }
      commands.push(command as unknown as ManagedParticipantCommand)
    }
  }
  // Native increments its Session-local sequence once per (item_id, process_id)
  // registration. A failed or declined attempt with no process has no such slot.
  const registered = commands.filter(command => command.processId !== null)
  const registrations = new Set(registered.map(command => JSON.stringify([command.itemId,command.processId])))
  requireFact(registrations.size === registered.length && registrations.size === control.commandSequence,
    failed ? 'failed_command_registered_coverage_incomplete' : 'command_coverage_incomplete')
  if (failed) requireFact(confirmed, 'failed_command_not_in_current_custody')
  requireFact(foundRefusals.size===refusals.length,'startup_refusal_member_missing')
  return { executionId: execution.executionId, nativeThreadId: threadId, custodyId, commands, finalCommandSequence: control.commandSequence }
}

// Waiting at a held admission boundary is resumable. A registered tool or an
// actively running inference, command, or owner operation cannot be closed here.
export function unstartedPeerFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject, pauseId: string, roleGeneral = false, failedScheduler = false, allowUsageLimited = false):
  { closed: ParticipantClosedNativeCustody; helpers: ParticipantClosedNativeCustody[]; proof: JsonObject } {
  return stoppedFamily(execution, row, before, after, pauseId, roleGeneral, failedScheduler, undefined, undefined, allowUsageLimited)
}

export function failedCommandFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject,
  pauseId: string, target: FailedCommandFamily, original: JsonObject) {
  requireFact(!isHelperCommand(target),'failed_command_variant_changed')
  verifyFailedCommand(target, execution, before, original)
  return stoppedFamily(execution, row, before, after, pauseId, true, false, target)
}

/** The stopped owner's cgroup proof establishes a later boundary independently of both native terminal observations. */
export function containedHelperCommandFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject,
  after: JsonObject, pauseId: string, target: ContainedHelperCommand, original: JsonObject, physicalClosure: JsonObject) {
  requireFact(isHelperCommand(target) && physicalClosure.basis === 'verified_service_cgroup_closure'
    && time(physicalClosure.observed_at) >= time(after.observed_at) && /^[0-9a-f]{64}$/.test(text(physicalClosure.evidence_sha256)),
  'helper_command_physical_closure_missing')
  verifyFailedCommand(target, execution, before, original)
  return stoppedFamily(execution, row, before, after, pauseId, true, false, undefined, {target, physicalClosure})
}

function sameCells(value: unknown, cells: StoppedOutputHelper['cells']): boolean {
  const ids = (items: JsonObject[]) => items.map(item => JSON.stringify([item.turnId,item.callId,item.cellId])).sort()
  return Array.isArray(value) && same(ids(rows(value)),ids(cells))
}

function checkOutputMembers(execution: ParticipantExecutionRecord, row: JsonObject, outputs: StoppedOutputHelper[]) {
  const pendingOwners = new Map<string,{nativeThreadId:string; selected:StoppedOutputHelper['cells'][number]; pollId:string | null}>()
  const members = new Set<string>()
  for (const output of outputs) {
    const root = output.nativeThreadId === execution.nativeThreadId
    const member = root ? execution : execution.nativeHelpers?.[output.nativeThreadId]
    const assigned = output.cells.flatMap(cell => cell.cellId === null ? [] : [cell.cellId])
    if (output.cells.some(cell => cell.runtimeFailure === 'interrupted_before_assignment')) {
      requireFact(!root && outputs.length === 1 && output.cells.length === 1, 'output_target_invalid')
    }
    requireFact(member && member.nativeCustodyId === output.custodyId && !members.has(output.nativeThreadId) && output.cells.length > 0
      && new Set(output.cells.map(cell=>cell.callId)).size === output.cells.length
      && new Set(assigned).size === assigned.length
      && output.cells.every(cell=>(unassignedRuntimeFailure(cell.runtimeFailure) ? cell.cellId === null : text(cell.cellId))
        && text(cell.callId) && text(cell.turnId)
        && (cell.runtimeFailure === undefined || (!cell.interruptedMissingCell &&
          (unassignedRuntimeFailure(cell.runtimeFailure) || cell.runtimeFailure === 'stream_closed'
            || cell.runtimeFailure === 'session_closed' || cell.runtimeFailure === 'replaced_after_yield')))
        && (cell.interruptedMissingCell === undefined || cell.interruptedMissingCell === true)), 'output_target_invalid')
    members.add(output.nativeThreadId)
    const heads = Object.entries(member.nativeCodeModeCollections).filter(([,head])=>!isCollectionSettled(head))
    requireFact(heads.every(([,head])=>head.custodyId === member.nativeCustodyId)
      && sameCells(heads.map(([,head])=>({...head})),output.cells), 'output_head_binding_changed')
    const keys = heads.map(([key])=>key).sort()
    const matched = root ? [row] : rows(row.native_helpers).filter(helper=>helper.nativeThreadId===output.nativeThreadId)
    requireFact(matched.length===1 && matched[0]!.nativeCustodyId===member.nativeCustodyId
      && Array.isArray(matched[0]!.pending_native_output_collections)
      && same([...matched[0]!.pending_native_output_collections].sort(),keys), 'output_head_binding_changed')
    for (const [key, head] of heads) {
      const selected = output.cells.find(cell => cell.turnId === head.turnId && cell.callId === head.callId && cell.cellId === head.cellId)
      requireFact(selected && !pendingOwners.has(key), 'output_head_binding_changed')
      pendingOwners.set(key, { nativeThreadId: output.nativeThreadId, selected, pollId: head.pendingOperationId })
    }
  }
  for (const last of [object(row.lastNativeState),object(execution.lastNativeState)]) {
    const result = object(last.nativeOutputs), pending = rows(result.pending)
    requireFact(result.execution_id===execution.executionId && result.status==='pending'
      && same(pending.map(p=>p.collection_key).sort(),[...pendingOwners.keys()].sort())
      && pending.every(p=>{
        const owner = pendingOwners.get(text(p.collection_key))
        if (!owner || (owner.nativeThreadId === execution.nativeThreadId ? Object.hasOwn(p,'native_thread_id') : p.native_thread_id !== owner.nativeThreadId)) return false
        if (unassignedRuntimeFailure(owner.selected.runtimeFailure)) {
          return p.reason === 'native_cell_identity_unestablished' && !Object.hasOwn(p,'operation_id') && owner.pollId === null
        }
        if (owner.selected.runtimeFailure === 'stream_closed' || owner.selected.runtimeFailure === 'session_closed'
            || owner.selected.runtimeFailure === 'replaced_after_yield') {
          return p.reason === 'native_collection_not_resolved' && owner.pollId !== null && p.operation_id === owner.pollId
        }
        return p.reason===(owner.selected.interruptedMissingCell ? 'native_collection_not_resolved' : 'native_cell_continues_after_retained_output') && text(p.operation_id)
      }), 'output_park_obligation_changed')
  }
}

function failedOutputTurn(member: JsonObject, output: StoppedOutputHelper, quota: boolean, allowInterruptedMissingCell = false) {
  const turn = object(member.latestTurn), control = object(member.control)
  if (output.cells.some(cell => cell.runtimeFailure === 'interrupted_before_assignment')) {
    // Only the interrupted helper's original turn can witness this gap. Other
    // commands on the same turn still require the complete Session census.
    const [cell] = output.cells
    return quota && allowInterruptedMissingCell && output.cells.length === 1 && cell?.turnId === turn.id
      && member.activeTurnId === null && object(member.threadStatus).type === 'idle' && turn.status === 'interrupted'
      && control.waitingInference === 0 && control.blockedTools === 0
      && rows(member.commands).every(command => command.itemId !== cell!.callId && command.descendantStatus === 'settled')
  }
  // A direct runtime error or replacement was delivered. Later turns can have run on
  // the replacement runtime. Authenticate the old turn from its original tail,
  // and the current, drained gate independently from its held native census.
  if (output.cells.some(cell => cell.runtimeFailure !== undefined)) {
    if (!quota || !output.cells.every(cell => cell.runtimeFailure !== undefined)
        || !natural(control.blockedTools) || !text(turn.id)) return false
    const status = object(member.threadStatus).type
    if (status === 'active') return turn.status === 'inProgress' && member.activeTurnId === turn.id
      && control.waitingInference === 1 && empty(object(member.threadStatus).activeFlags)
    return member.activeTurnId === null && control.waitingInference === 0
      && ((status === 'idle' && turn.status === 'completed')
        || (status === 'systemError' && turn.status === 'failed' && turn.quotaFailure === true))
  }
  if (allowInterruptedMissingCell && output.cells.every(cell => cell.interruptedMissingCell === true)) {
    return member.activeTurnId === null && object(member.threadStatus).type === 'idle' && turn.status === 'interrupted'
      && output.cells.every(cell => cell.turnId === turn.id)
      && control.waitingInference === 0 && (quota ? natural(control.blockedTools) : control.blockedTools === 0)
  }
  return output.cells.every(cell => cell.interruptedMissingCell !== true)
    && member.activeTurnId === null && object(member.threadStatus).type === 'systemError' && turn.status === 'failed'
    && (!quota || turn.quotaFailure === true) && output.cells.every(cell=>cell.turnId===turn.id)
    && control.waitingInference === 0 && (quota ? natural(control.blockedTools) : control.blockedTools === 0)
}

/** Physical closure of the original family. A helper's two assigned cells remain
 * material obligations until the independent output owner authenticates each result. */
export function stoppedOutputFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject,
  pauseId: string, physicalClosure: JsonObject, allowed?: StoppedOutputHelper, operatorStopId?: string) {
  requireFact(physicalClosure.basis === 'verified_service_cgroup_closure' && time(physicalClosure.observed_at) >= time(after.observed_at)
    && /^[a-f0-9]{64}$/.test(text(physicalClosure.evidence_sha256)), 'output_physical_scope_missing')
  if (allowed) {
    requireFact(allowed.nativeThreadId !== execution.nativeThreadId && allowed.cells.length === 2, 'output_target_invalid')
    checkOutputMembers(execution,row,[allowed])
  }
  return stoppedFamily(execution,row,before,after,pauseId,true,false,undefined,undefined,true,
    {physicalClosure,outputs:allowed ? [allowed] : [],operatorStopId})
}

function checkPendingFamilyOutputs(execution:ParticipantExecutionRecord,row:JsonObject,outputs:StoppedOutputHelper[]) {
  if (outputs.length) checkOutputMembers(execution,row,outputs)
  const selected = new Set(outputs.map(output=>output.nativeThreadId))
  const helpers = rows(row.native_helpers)
  requireFact(same(helpers.map(helper=>text(helper.nativeThreadId)).sort(),Object.keys(execution.nativeHelpers ?? {}).sort())
    && helpers.every(helper=>selected.has(text(helper.nativeThreadId)) || empty(helper.pending_native_output_collections)),
  'output_helper_inventory_changed')
}

/** A held family may have outstanding cells in its root and any current helper.
 * Their original output and effects remain independently owned by the collection verifier. */
export function stoppedPendingOutputFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject,
  pauseId: string, physicalClosure: JsonObject, operatorStopId: string, outputs: StoppedOutputHelper[], unavailableCalculations: string[] = [],
  alternatePauseId?: string, refusals: FailedCommandFamily[] = [], unsubmittedInitialTurnSha256?:string, verifiedPrior=false,
  contained?: { target: ContainedHelperCommand; original: JsonObject }) {
  requireFact(physicalClosure.basis === 'verified_service_cgroup_closure' && time(physicalClosure.observed_at) >= time(after.observed_at)
    && /^[a-f0-9]{64}$/.test(text(physicalClosure.evidence_sha256)) && text(operatorStopId), 'output_physical_scope_missing')
  if (contained) {
    requireFact(isHelperCommand(contained.target), 'failed_command_variant_changed')
    verifyFailedCommand(contained.target, execution, before, contained.original)
  }
  checkPendingFamilyOutputs(execution,row,outputs)
  return stoppedFamily(execution,row,before,after,pauseId,true,false,undefined,
    contained ? { target: contained.target, physicalClosure } : undefined, true,
    {physicalClosure,outputs,operatorStopId,quotaOutput:true,unavailableCalculations,alternatePauseId,refusals,unsubmittedInitialTurnSha256,verifiedPrior})
}

/** The canonical startup owner authenticates the original failed terminal separately.
 * This receipt establishes when the whole service's descendants were physically absent. */
export function stoppedStartupFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject,
  pauseId: string, physicalClosure: JsonObject, operatorStopId: string, target?: FailedCommandFamily) {
  requireFact(physicalClosure.basis === 'verified_service_cgroup_closure' && time(physicalClosure.observed_at) >= time(after.observed_at)
    && /^[a-f0-9]{64}$/.test(text(physicalClosure.evidence_sha256)) && text(operatorStopId), 'startup_physical_scope_missing')
  if (target) requireFact(!isHelperCommand(target) && target.execution_id === execution.executionId
    && target.native_thread_id === execution.nativeThreadId && target.custody_id === execution.nativeCustodyId,
  'startup_command_owner_changed')
  return stoppedFamily(execution,row,before,after,pauseId,true,false,target,undefined,true,{physicalClosure,operatorStopId,startupClosure:true})
}

/** A shutdown pass first marks the index as suspending. Until it records another
 * native observation, the exact completed snapshot still belongs to the held family. */
export function retainedCompletedFamily(execution: ParticipantExecutionRecord, row: JsonObject,verifiedPrior=false): boolean {
  const held = object(row.lastNativeState)
  return row.phase === 'completed' && held.participant === undefined && held.calculations === undefined
    && (execution.phase === 'completed' || (execution.phase === 'suspending' && (same(held,execution.lastNativeState) ||
      (verifiedPrior && Array.isArray(held.internalHelpers) && !!execution.lastNativeState && Array.isArray(execution.lastNativeState.internalHelpers)
        && same(withoutObservationTimes(held),withoutObservationTimes(execution.lastNativeState))))))
}

type ServiceStop = {physicalClosure?:JsonObject; outputs?:StoppedOutputHelper[]; operatorStopId?:string; startupClosure?:boolean;
  quotaOutput?:boolean; unavailableCalculations?:string[]; alternatePauseId?:string; refusals?:FailedCommandFamily[]; unsubmittedInitialTurnSha256?:string; verifiedPrior?:boolean}

function stoppedFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject,
  pauseId: string, roleGeneral: boolean, failedScheduler: boolean, failed?: FailedCommandFamily,
  contained?: {target: ContainedHelperCommand; physicalClosure: JsonObject}, allowUsageLimited = false, serviceStop?: ServiceStop) {
  const closeTime=text(serviceStop?.physicalClosure?.observed_at ?? contained?.physicalClosure.observed_at ?? after.observed_at)
  const result=inspectFamily(execution,row,before,after,pauseId,roleGeneral,failedScheduler,failed,contained,allowUsageLimited,serviceStop)
  return {closed:{...result.root,closedAt:closeTime},helpers:result.helpers.map(h=>({...h,closedAt:closeTime})),proof:result.proof}
}

export function inspectMaintenanceFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, pauseId: string,
  operatorStopId: string, pendingCalculations: string[], refusals: FailedCommandFamily[], alternatePauseId?: string, liveReadAt?: string, unsubmittedInitialTurnSha256?:string, verifiedPrior=false,
  outputs: StoppedOutputHelper[] = [], contained?: { target: ContainedHelperCommand; original: JsonObject }) {
  if (contained) {
    requireFact(isHelperCommand(contained.target), 'failed_command_variant_changed')
    verifyFailedCommand(contained.target, execution, before, contained.original)
  }
  checkPendingFamilyOutputs(execution,row,outputs)
  return inspectFamily(execution,row,before,undefined,pauseId,true,false,undefined,
    contained ? { target: contained.target, physicalClosure: { basis: 'verified_service_cgroup_closure', observed_at: liveReadAt ?? text(before.observed_at), evidence_sha256: '0'.repeat(64) } } : undefined,
    true, {outputs,operatorStopId,quotaOutput:true,unavailableCalculations:pendingCalculations,alternatePauseId,refusals,unsubmittedInitialTurnSha256,verifiedPrior},liveReadAt)
}

function inspectFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject | undefined,
  pauseId: string, roleGeneral: boolean, failedScheduler: boolean, failed?: FailedCommandFamily,
  contained?: {target: ContainedHelperCommand; physicalClosure: JsonObject}, allowUsageLimited = false, serviceStop?: ServiceStop, liveReadAt?:string) {
  const last = object(row.lastNativeState), native = object(last.participant ?? last)
  const physicalStartup = failed !== undefined && serviceStop?.startupClosure === true
  const outputsByThread = new Map(serviceStop?.outputs?.map(output=>[output.nativeThreadId,output]))
  const rootOutput = outputsByThread.get(text(execution.nativeThreadId))
  const hasOutput = outputsByThread.size > 0
  const unavailable = serviceStop?.unavailableCalculations ?? []
  const hasUnavailable = unavailable.length > 0
  const refusals=serviceStop?.refusals ?? [], hasRefusal=refusals.length>0
  const parked = hasRefusal || hasOutput || contained !== undefined || failed !== undefined || (roleGeneral ? last.state === 'parked' : execution.role === 'role1')
  const persisted = object(execution.lastNativeState), root = object(native.control)
  for (const key of ['nativeThreadId','nativeCustodyId','participantId','executionId','workspaceRoot','role','assignmentId','responsibilityId',
    'disposition','launchId','dispatchId','dispatchRequest','formalGrant','originalOperationId'] as const) {
    requireFact(same(row[key],execution[key]), 'execution_binding_changed')
  }
  const allowFailedPoll = Boolean(serviceStop?.quotaOutput)
  const originalCut = withoutObservationTimes(last,hasOutput,unavailable,allowFailedPoll), retainedCut = withoutObservationTimes(persisted,hasOutput,unavailable,allowFailedPoll)
  // A later pass of this same operator stop can record a family already parked
  // by quota. Bind both original identities and compare all other custody facts.
  const repeatedStop = serviceStop?.operatorStopId && (last.state === 'parked' || ((contained !== undefined || physicalStartup || (serviceStop.quotaOutput && (hasOutput || hasRefusal))) && last.state === 'retained_execution')) && persisted.state === last.state
    && last.pause_operation_id === pauseId && persisted.pause_operation_id !== pauseId
    && (persisted.pause_operation_id === serviceStop.operatorStopId ||
      (pauseId === serviceStop.operatorStopId && !!serviceStop.alternatePauseId && persisted.pause_operation_id === serviceStop.alternatePauseId))
  if (repeatedStop) retainedCut.pause_operation_id = originalCut.pause_operation_id
  requireFact(same(row.requestBindingMetadata,participantRequestBindingMetadata(execution.request))
    && sameContinuation(execution, row)
    && (rootOutput || empty(row.pending_native_output_collections))
    && same(originalCut,retainedCut) && native.threadId === execution.nativeThreadId
    && !execution.closedNativeCustodies[text(execution.nativeCustodyId)] && execution.nativeHelpers !== undefined
    && (rootOutput || Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled)), 'original_binding_changed')
  const direct=serviceStop?.quotaOutput ? native.unsubmittedInitialTurnSha256 : undefined
  const unsubmitted=serviceStop?.unsubmittedInitialTurnSha256 ?? (direct===undefined ? undefined : text(direct))
  if (unsubmitted !== undefined) {
    const input=execution.request.initialInput, previous=Object.values(execution.closedNativeCustodies)
    requireFact(serviceStop?.quotaOutput && !failed && !contained && !hasRefusal && !hasUnavailable && !hasOutput
      && execution.request.mode==='turn' && execution.role!=='role1' && !!execution.assignmentId && !!input
      && unsubmitted===managedInitialTurnDigest(input) && !execution.unstartedTurnFailure && !execution.pendingStoppedRecovery
      && (direct===undefined ? !previous.length : (direct===unsubmitted && previous.every(p=>p.custodyId!==execution.nativeCustodyId
        && p.unsubmittedInitialTurnSha256===direct && p.finalCommandSequence===0 && !p.commands.length && !p.lostSession)))
      && !Object.keys(execution.nativeHelpers ?? {}).length
      && !Object.keys(execution.nativeCodeModeCollections).length && execution.failure===null && last.state==='parked'
      && native.latestTurn===null && native.activeTurnId===null && native.goalStatus===null && object(native.threadStatus).type==='idle'
      && native.lifecycle==='suspended' && (native.commandCoverage==='connection_lifetime' ||
        (direct===unsubmitted && previous.length>0 && native.commandCoverage==='closed_custody')) && empty(native.commands) && empty(native.internalHelpers)
      && empty(root.helperMembers) && natural(root.helperGeneration) && root.commandSequence===0 && root.blockedTools===0 && root.waitingInference===0
      && root.familyWaitingInference===0 && empty(object(last.calculations).calculations)
      && empty(object(last.nativeOutputs).receipts),'unsubmitted_turn_binding_changed')
  }
  const pre = time(before.observed_at), post = after ? time(after.observed_at) : liveReadAt ? time(liveReadAt) : pre, persistedTime = time(object(persisted.participant ?? persisted).observedAt)
  requireFact(time(native.observedAt) <= pre && time(native.observedAt) <= persistedTime && persistedTime <= post
    && pre <= post && (!after || empty(after.processes)), 'observation_time_invalid')
  const completedGoal = failedScheduler && native.mode === 'goal' && native.goalStatus === 'complete' && native.activeTurnId === null
    && object(native.threadStatus).type === 'idle' && object(native.latestTurn).status === 'completed'
    && root.waitingInference === 0 && root.blockedTools === 0 && root.familyWaitingInference === 0
  if (parked) {
    const calculations = object(last.calculations), outputs = object(last.nativeOutputs)
    if (serviceStop?.quotaOutput) {
      const reports = rows(calculations.calculations)
      requireFact(calculations.command_coverage === native.commandCoverage
        && new Set(reports.map(report=>text(report.calculation_id))).size === reports.length
        && same(reports.filter(report=>report.state === 'pending').map(report=>text(report.calculation_id)).sort(),[...unavailable].sort())
        && reports.every(report=>report.state === 'pending' || ['stopped','historical_terminal','physically_closed','not_launched','failed_without_receipt'].includes(String(report.state))),
      'original_calculation_obligation_changed')
    }
    if (contained) {
      const target = contained.target
      const pending = rows(calculations.unregistered_pending_commands)
      const expected = [pendingContainedHelperCommand(target), ...pendingRefusalCommands(refusals)]
      requireFact(execution.phase === 'suspending' && row.phase === 'suspending' && last.state === 'retained_execution'
        && native.mode === 'goal' && (native.goalStatus === 'paused' || native.goalStatus === 'usageLimited')
        && native.activeTurnId === null && object(native.threadStatus).type === 'systemError'
        && object(native.latestTurn).status === 'failed' && calculations.status === 'pending'
        && calculations.command_coverage === native.commandCoverage
        && (serviceStop?.quotaOutput || empty(calculations.calculations))
        && pending.length === expected.length && expected.every(w => pending.filter(p => same(p, w)).length === 1),
      'helper_command_pending_set_changed')
    } else if (physicalStartup && failed) {
      const registered = rows(calculations.calculations)
      requireFact(execution.phase === 'suspending' && row.phase === 'suspending' && last.state === 'retained_execution'
        && native.mode === 'goal' && native.goalStatus === 'usageLimited' && native.activeTurnId === null
        && object(native.threadStatus).type === 'systemError' && object(native.latestTurn).status === 'failed'
        && object(native.latestTurn).id === failed.turn_id && object(native.latestTurn).quotaFailure === true
        && root.waitingInference === 0 && root.familyWaitingInference === 0 && natural(root.blockedTools)
        && calculations.status === 'pending' && calculations.command_coverage === native.commandCoverage
        && new Set(registered.map(report=>text(report.calculation_id))).size === registered.length
        && registered.every(report => report.state === 'stopped'
          ? ['completed','saved'].includes(String(report.disposition)) && object(report.settlement).descendantStatus === 'settled'
            && object(report.receipt).disposition === report.disposition && object(report.target).executionId === execution.executionId
          : report.state === 'not_launched' && report.disposition === 'unresolved' && report.reason === 'complete_held_interval_without_launch'
            && report.target === null && report.settlement === null && report.nativeOutcome === null && report.receipt === null)
        && same(calculations.unregistered_pending_commands,[{nativeThreadId:failed.native_thread_id,turnId:failed.turn_id,itemId:failed.item_id,
          processId:null,status:'failed',exitCode:-1,descendantStatus:'unestablished'}]), 'startup_command_pending_set_changed')
    } else if (failed) {
      requireFact(execution.phase === 'suspending' && row.phase === 'suspending' && last.state === 'retained_execution'
        && execution.role !== 'role1' && !!execution.assignmentId && native.mode === 'turn' && native.activeTurnId === null
        && object(native.threadStatus).type === 'idle'
        && object(native.latestTurn).status === 'completed' && object(native.latestTurn).id === failed.turn_id
        && native.goalStatus === null && root.familyWaitingInference === 0
        && root.waitingInference === 0 && root.blockedTools === 0 && calculations.status === 'pending'
        && calculations.command_coverage === native.commandCoverage
        && rows(calculations.calculations).every(result => result.state === 'stopped' || result.state === 'not_launched')
        && same(calculations.unregistered_pending_commands, [{ nativeThreadId: failed.native_thread_id, turnId: failed.turn_id,
          itemId: failed.item_id, processId: null, status: 'failed', exitCode: -1, descendantStatus: 'unestablished' }]),
      'failed_command_pending_set_changed')
    } else {
      const pending = rows(calculations.unregistered_pending_commands)
      const expected = pendingRefusalCommands(refusals)
      requireFact(last.state === (hasOutput || hasRefusal ? 'retained_execution' : 'parked')
        && calculations.status === (hasUnavailable || hasRefusal ? 'pending' : 'ready')
        && pending.length===expected.length && expected.every(w=>pending.filter(p=>same(p,w)).length===1), 'original_pause_incomplete')
    }
    const legacyGoals = ['paused']
    if (contained || allowUsageLimited) legacyGoals.push('usageLimited')
    if (completedGoal) legacyGoals.push('complete')
    requireFact(['suspended','suspending'].includes(execution.phase) && ['suspended','suspending'].includes(String(row.phase))
      && stoppedModeMatches(execution, native, legacyGoals)
      && (native.mode === 'goal' || ((roleGeneral || (execution.role === 'role1' && hasContinuation(execution)))
        && (unsubmitted !== undefined || (native.latestTurn !== null && native.latestTurn !== undefined))))
      && last.pause_operation_id === pauseId
      && empty(calculations.unresolved_native_helpers) && outputs.execution_id === execution.executionId
      && (hasOutput ? outputs.status === 'pending' : outputs.status === 'ready' && empty(outputs.pending)), 'original_pause_incomplete')
  } else {
    const terminal = hasContinuation(execution)
      ? roleGeneral && finishedResearchTurn(execution, native, row)
      : native.mode === 'turn' ? execution.assignmentId && object(native.latestTurn).status === 'completed' : roleGeneral
    const terminalPhase = (phase: unknown) => phase === 'completed' || ((failedScheduler || serviceStop) && phase === 'suspending')
    requireFact(terminalPhase(execution.phase) && terminalPhase(row.phase)
      && stoppedModeMatches(execution, native, ['complete']) && terminal
      && !last.participant && native.activeTurnId === null && object(native.threadStatus).type === 'idle', 'completed_assignment_unestablished')
  }
  // The native producer increments blockedTools only on rejecting a call under
  // hold, before admission. This cumulative count can survive a completed Goal.
  const terminalTools = root.blockedTools === 0 || ((serviceStop?.startupClosure || serviceStop?.quotaOutput) && natural(root.blockedTools))
  requireFact(native.lifecycle === (failed || contained || hasOutput || hasRefusal ? 'parking' : 'suspended') && root.helpersCoverage === 'current_family_incarnation' && natural(root.helperGeneration)
    && ['familyAdmittedTools','familyActiveInference','familyActiveOwnerOperations'].every(key => root[key] === 0)
    && natural(root.familyWaitingInference) && (parked || (root.familyWaitingInference === 0 && root.waitingInference === 0 && terminalTools)), 'family_work_unresolved')
  if (rootOutput) requireFact(failedOutputTurn(native,rootOutput,true), 'output_root_not_held')
  const closed = memberInventory(execution,native,text(execution.nativeCustodyId),execution.closedNativeCustodies,failed,rootOutput,
    refusals.filter(r=>r.native_thread_id===execution.nativeThreadId),unsubmitted)
  let containedOriginal: JsonObject | undefined
  const stoppedCompletedFamily = serviceStop !== undefined && retainedCompletedFamily(execution,row,serviceStop.verifiedPrior)
  const helpers: HeldCommandInventory[] = [], members = rows(root.helperMembers), snapshots = rows(native.internalHelpers)
  if (serviceStop?.outputs?.some(group => group.cells.some(cell => cell.runtimeFailure !== undefined))) {
    const waiting = [native,...snapshots].map(m=>object(m.control).waitingInference)
    requireFact(serviceStop.quotaOutput && waiting.every(natural)
      && waiting.reduce((sum,n) => sum+n,0) === root.familyWaitingInference,'family_waiting_changed')
    if (serviceStop.outputs.some(group => group.cells.some(cell => cell.runtimeFailure === 'interrupted_before_assignment'))) {
      const turn = object(native.latestTurn)
      requireFact(!contained && !failed && !hasUnavailable && !hasRefusal && !rootOutput
        && native.mode === 'turn' && object(native.threadStatus).type === 'active'
        && turn.status === 'inProgress' && text(turn.id) === native.activeTurnId
        && root.waitingInference === 1 && root.blockedTools === 0, 'output_root_not_held')
    }
  }
  const expectedFiles = new Set([closed.nativeThreadId]), retainedIds = new Set<string>(), currentMembers = new Set<string>()
  for (const member of members) {
    const id = text(member.threadId), helper = execution.nativeHelpers[id], matching = snapshots.filter(h => h.threadId === id)
    requireFact(helper && matching.length === 1 && !currentMembers.has(id) && member.parentThreadId === helper.parentThreadId
      && member.custodyId === helper.nativeCustodyId && matching[0]!.internalHelperParentThreadId === helper.parentThreadId, 'helper_binding_changed')
    currentMembers.add(id)
    const actual = matching[0]!, control = object(actual.control), old = helper.closedNativeCustodies[helper.nativeCustodyId]
    requireFact(actual.mode === 'turn' && actual.goalStatus === null && time(actual.observedAt) <= pre, 'helper_snapshot_invalid')
    const target = contained?.target.native_thread_id === id ? contained.target : undefined
    if (target) {
      const helperTerminal = (object(actual.threadStatus).type === 'systemError' && object(actual.latestTurn).status === 'failed')
        || (object(actual.threadStatus).type === 'idle' && object(actual.latestTurn).status === 'completed')
      requireFact(member.closed === false && !old && actual.activeTurnId === null && helperTerminal
        && control.waitingInference === 0 && control.blockedTools === 0,
      'helper_command_owner_state_changed')
      const original = rows(actual.commands).filter(command => command.itemId === target.item_id && command.turnId === target.turn_id)
      requireFact(original.length === 1, 'helper_command_original_missing')
      containedOriginal = structuredClone(original[0]!)
    }
    const cells = outputsByThread.get(id)
    if (cells) requireFact(member.closed === false && !old && actual.threadId === id && failedOutputTurn(actual,cells,!!serviceStop?.quotaOutput,!!serviceStop?.quotaOutput),
      'output_helper_not_held')
    const memberRefusals=refusals.filter(r=>r.native_thread_id===id)
    requireFact(!memberRefusals.length || (!old && member.closed===false),'startup_refusal_owner_not_current')
    const result = memberInventory(execution,actual,helper.nativeCustodyId,helper.closedNativeCustodies,target,cells,memberRefusals)
    if (member.closed === true) {
      requireFact(old && actual.lifecycle === 'retired' && actual.activeTurnId === null && control.blockedTools === 0 && control.waitingInference === 0
        && text(member.retirementOperationId) && member.finalCommandSequence === result.finalCommandSequence
        && same(old,{...result,closedAt:old.closedAt}), 'retired_helper_original_changed')
    } else {
      // Host records drained completion before it closes the family's native Sessions.
      const finishedUnderHold = (failedScheduler || (stoppedCompletedFamily && control.helperRetirementEligible !== false))
        && actual.activeTurnId === null && object(actual.threadStatus).type === 'idle'
        && object(actual.latestTurn).status === 'completed' && control.waitingInference === 0 && control.blockedTools === 0
      // A later native census projects the parked root's settled lifecycle onto each open helper.
      const parkedWithRoot = last.state === 'parked' && native.lifecycle === 'suspended' && actual.lifecycle === 'suspended'
      requireFact((parked || finishedUnderHold) && member.closed === false && !old && (actual.lifecycle === 'parking' || parkedWithRoot)
        && control.helpersCoverage === root.helpersCoverage && control.helperGeneration === root.helperGeneration
        && same(control.helperMembers,root.helperMembers) && ['familyAdmittedTools','familyActiveInference','familyActiveOwnerOperations','familyWaitingInference'].every(key => control[key] === root[key]), 'open_helper_not_held')
      helpers.push(result); expectedFiles.add(id)
    }
  }
  requireFact(refusals.every(r=>r.native_thread_id===execution.nativeThreadId || currentMembers.has(r.native_thread_id)),'startup_refusal_owner_missing')
  if (contained) requireFact(containedOriginal, 'helper_command_owner_missing')
  for (const id of outputsByThread.keys()) {
    requireFact(id === execution.nativeThreadId || currentMembers.has(id), 'output_helper_missing')
  }
  requireFact(snapshots.length === members.length, 'helper_inventory_changed')
  for (const id of Object.keys(execution.nativeHelpers)) {
    const helper = execution.nativeHelpers[id]!
    requireFact((outputsByThread.has(id) || Object.values(helper.nativeCodeModeCollections).every(isCollectionSettled)) && (currentMembers.has(id)
      || helper.closedNativeCustodies[helper.nativeCustodyId] !== undefined), 'historical_helper_custody_unresolved')
    retainedIds.add(id)
  }
  const processes = rows(before.processes), owners = processes.filter(p => p.workspace_root === execution.workspaceRoot && !isStoppedAuxiliaryReaderRow(p))
  requireFact(owners.length === 1, 'process_owner_ambiguous')
  const owner = owners[0]!, files = rows(owner.canonical_fds), mainPid = Number(object(before.unit).MainPID)
  requireFact(natural(owner.pid) && owner.pid > 1 && natural(owner.start_ticks) && owner.start_ticks > 0 && owner.ppid === mainPid
    && files.length === expectedFiles.size, 'native_process_binding_changed')
  for (const id of new Set([...retainedIds,closed.nativeThreadId])) {
    const suffix = '-' + id + '.jsonl', matches = processes.flatMap(p => rows(p.canonical_fds).filter(f => text(f.path).endsWith(suffix)).map(f => ({p,f})))
    if (!expectedFiles.has(id)) requireFact(matches.length === 0, 'closed_helper_still_open')
    else {
      requireFact(matches.length === 1 && matches[0]!.p === owner, 'canonical_fd_ambiguous')
      const f = matches[0]!.f, file = text(f.path)
      requireFact(path.isAbsolute(file) && path.basename(file).startsWith('rollout-') && natural(f.fd) && natural(f.device) && natural(f.inode)
        && f.inode > 0 && natural(f.bytes) && f.bytes > 0, 'canonical_file_identity_invalid')
    }
  }
  return { root:unsubmitted === undefined ? closed : {...closed,unsubmittedInitialTurnSha256:unsubmitted}, helpers, proof: { execution_id: execution.executionId, native_thread_id: closed.nativeThreadId, custody_id: closed.custodyId,
    ...(serviceStop ? {open_native_threads:[...expectedFiles].sort(),physical_closure:serviceStop.physicalClosure,
      ...(hasOutput && serviceStop.quotaOutput ? {pending_output_members:serviceStop.outputs} : {}),
      ...(hasOutput && !serviceStop.quotaOutput ? {pending_output_helper:serviceStop.outputs![0]} : {}),
      ...(repeatedStop ? {original_family_pause:pauseId,repeated_operator_stop:serviceStop.operatorStopId,
        ...(serviceStop.alternatePauseId ? {persisted_family_pause:persisted.pause_operation_id} : {})} : {})} : {}),
    ...((serviceStop?.startupClosure || serviceStop?.quotaOutput) ? {held_blocked_tool_count:root.blockedTools} : {}),
    ...(physicalStartup && failed ? {original_command:rows(native.commands).find(c=>c.turnId===failed.turn_id && c.itemId===failed.item_id)} : {}),
    ...(contained ? {original_command: containedOriginal, physical_closure: contained.physicalClosure} : {}),
    basis: unsubmitted !== undefined ? 'parked_before_original_turn_submission' : hasRefusal ? 'held_native_startup_refusals' : physicalStartup ? 'failed_startup_with_later_service_closure' : hasOutput ? (serviceStop?.quotaOutput ? 'held_member_outputs_at_service_closure' : 'held_helper_outputs_at_service_closure') : contained ? 'held_failed_helper_command_with_later_physical_closure' : failed ? 'held_failed_native_command_startup'
      : parked ? (native.mode === 'goal' ? 'parked_original_goal' : 'parked_original_turn')
      : (native.mode === 'goal' ? 'completed_original_goal' : 'completed_scientific_turn'), process_id: owner.pid, start_ticks: owner.start_ticks,
    original_canonical_files: files, helper_generation: root.helperGeneration, closed_helper_threads: helpers.map(h => h.nativeThreadId) } }
}

export async function verifyPeerNativeFiles(proof: JsonObject): Promise<void> {
  for (const file of rows(proof.original_canonical_files)) {
    const name = text(file.path), stat = await fs.lstat(name)
    requireFact(await fs.realpath(name) === name && stat.isFile() && stat.nlink === 1
      && stat.dev === file.device && stat.ino === file.inode && stat.size >= Number(file.bytes), 'canonical_original_changed')
  }
}
