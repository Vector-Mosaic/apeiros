import { promises as fs } from 'node:fs'
import path from 'node:path'
import { isDeepStrictEqual as same } from 'node:util'
import type { ManagedParticipantCommand } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject } from './mission-bridge.js'
import { isCollectionSettled, participantRequestBindingMetadata, type ParticipantClosedNativeCustody,
  type ParticipantExecutionRecord } from './participant-state.js'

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

function withoutObservationTimes(readback: JsonObject): JsonObject {
  const value = structuredClone(readback), member = object(value.participant ?? value)
  delete member.observedAt
  for (const helper of rows(member.internalHelpers)) delete helper.observedAt
  if (value.calculations) delete object(value.calculations).observed_at
  return value
}

function closure(execution: ParticipantExecutionRecord, member: JsonObject, custodyId: string,
  past: Record<string, ParticipantClosedNativeCustody>, closedAt: string): ParticipantClosedNativeCustody {
  const control = object(member.control), threadId = text(member.threadId)
  requireFact(member.executionId === execution.executionId && control.executionId === execution.executionId && control.custodyId === custodyId
    && control.held === true && !control.unsupportedReason && member.freshness === 'fresh' && member.pendingOwnerOperations === 0
    && ['connection_lifetime','closed_custody'].includes(String(member.commandCoverage)) && !member.unsubmittedInitialTurnSha256
    && empty(member.uncertainInputs) && empty(member.readErrors) && empty(control.admittedToolCalls) && empty(control.unresolvedCodeModeExecutions)
    && ['admittedTools','activeInference','activeOwnerOperations'].every(k => control[k] === 0)
    && natural(control.blockedTools) && natural(control.waitingInference) && natural(control.commandSequence), 'member_work_unresolved')
  const prior = new Map<string, ManagedParticipantCommand>()
  for (const original of Object.values(past)) if (original.custodyId !== custodyId) {
    for (const command of original.commands) prior.set(JSON.stringify([command.turnId,command.itemId]), command)
  }
  const commands: ManagedParticipantCommand[] = [], seen = new Set<string>()
  for (const raw of rows(member.commands)) {
    requireFact((raw.status === 'declined' && raw.processId === null) || (['completed','failed'].includes(String(raw.status)) && raw.descendantStatus === 'settled'), 'command_unsettled')
    const key = JSON.stringify([text(raw.turnId),text(raw.itemId)])
    requireFact(!seen.has(key), 'command_duplicate'); seen.add(key)
    if (prior.has(key)) requireFact(same(prior.get(key), raw), 'original_command_changed')
    else commands.push(structuredClone(raw) as unknown as ManagedParticipantCommand)
  }
  requireFact(commands.length === control.commandSequence, 'command_coverage_incomplete')
  return { executionId: execution.executionId, nativeThreadId: threadId, custodyId, commands, finalCommandSequence: control.commandSequence, closedAt }
}

// Waiting at a held admission boundary is resumable. A registered tool or an
// actively running inference, command, or owner operation cannot be closed here.
export function unstartedPeerFamily(execution: ParticipantExecutionRecord, row: JsonObject, before: JsonObject, after: JsonObject, pauseId: string, roleGeneral = false, failedScheduler = false):
  { closed: ParticipantClosedNativeCustody; helpers: ParticipantClosedNativeCustody[]; proof: JsonObject } {
  const last = object(row.lastNativeState), native = object(last.participant ?? last)
  const parked = roleGeneral ? last.state === 'parked' : execution.role === 'role1'
  const persisted = object(execution.lastNativeState), root = object(native.control), closeTime = text(after.observed_at)
  for (const key of ['nativeThreadId','nativeCustodyId','participantId','executionId','workspaceRoot','role','assignmentId','responsibilityId',
    'disposition','launchId','dispatchId','dispatchRequest','formalGrant','originalOperationId'] as const) {
    requireFact(same(row[key],execution[key]), 'execution_binding_changed')
  }
  requireFact(same(row.requestBindingMetadata,participantRequestBindingMetadata(execution.request)) && empty(row.pending_native_output_collections)
    && same(withoutObservationTimes(last),withoutObservationTimes(persisted)) && native.threadId === execution.nativeThreadId
    && !execution.closedNativeCustodies[text(execution.nativeCustodyId)] && execution.nativeHelpers !== undefined
    && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled), 'original_binding_changed')
  const pre = time(before.observed_at), post = time(closeTime), persistedTime = time(object(persisted.participant ?? persisted).observedAt)
  requireFact(time(native.observedAt) <= pre && time(native.observedAt) <= persistedTime && persistedTime <= post
    && pre <= post && empty(after.processes), 'observation_time_invalid')
  const completedGoal = failedScheduler && native.mode === 'goal' && native.goalStatus === 'complete' && native.activeTurnId === null
    && object(native.threadStatus).type === 'idle' && object(native.latestTurn).status === 'completed'
    && root.waitingInference === 0 && root.blockedTools === 0 && root.familyWaitingInference === 0
  if (parked) {
    const calculations = object(last.calculations), outputs = object(last.nativeOutputs)
    requireFact(['suspended','suspending'].includes(execution.phase) && ['suspended','suspending'].includes(String(row.phase))
      && native.mode === execution.request.mode && (native.mode === 'goal' ? (native.goalStatus === 'paused' || (failedScheduler && completedGoal))
        : roleGeneral && native.mode === 'turn' && native.goalStatus === null && native.latestTurn !== null && native.latestTurn !== undefined)
      && last.state === 'parked'
      && last.pause_operation_id === pauseId && calculations.status === 'ready' && empty(calculations.unregistered_pending_commands)
      && empty(calculations.unresolved_native_helpers) && outputs.status === 'ready' && outputs.execution_id === execution.executionId
      && empty(outputs.pending), 'original_pause_incomplete')
  } else {
    const terminal = execution.request.mode === 'turn' ? execution.assignmentId && native.goalStatus === null && object(native.latestTurn).status === 'completed'
      : roleGeneral && execution.request.mode === 'goal' && native.goalStatus === 'complete'
    const terminalPhase = (phase: unknown) => phase === 'completed' || (failedScheduler && phase === 'suspending')
    requireFact(terminalPhase(execution.phase) && terminalPhase(row.phase) && native.mode === execution.request.mode && terminal
      && !last.participant && native.activeTurnId === null && object(native.threadStatus).type === 'idle', 'completed_assignment_unestablished')
  }
  requireFact(native.lifecycle === 'suspended' && root.helpersCoverage === 'current_family_incarnation' && natural(root.helperGeneration)
    && ['familyAdmittedTools','familyActiveInference','familyActiveOwnerOperations'].every(key => root[key] === 0)
    && natural(root.familyWaitingInference) && (parked || (root.familyWaitingInference === 0 && root.waitingInference === 0 && root.blockedTools === 0)), 'family_work_unresolved')
  const closed = closure(execution,native,text(execution.nativeCustodyId),execution.closedNativeCustodies,closeTime)
  const helpers: ParticipantClosedNativeCustody[] = [], members = rows(root.helperMembers), snapshots = rows(native.internalHelpers)
  const expectedFiles = new Set([closed.nativeThreadId]), retainedIds = new Set<string>(), currentMembers = new Set<string>()
  for (const member of members) {
    const id = text(member.threadId), helper = execution.nativeHelpers[id], matching = snapshots.filter(h => h.threadId === id)
    requireFact(helper && matching.length === 1 && !currentMembers.has(id) && member.parentThreadId === helper.parentThreadId
      && member.custodyId === helper.nativeCustodyId && matching[0]!.internalHelperParentThreadId === helper.parentThreadId, 'helper_binding_changed')
    currentMembers.add(id)
    const actual = matching[0]!, control = object(actual.control), old = helper.closedNativeCustodies[helper.nativeCustodyId]
    requireFact(actual.mode === 'turn' && actual.goalStatus === null && time(actual.observedAt) <= pre, 'helper_snapshot_invalid')
    const result = closure(execution,actual,helper.nativeCustodyId,helper.closedNativeCustodies,closeTime)
    if (member.closed === true) {
      requireFact(old && actual.lifecycle === 'retired' && actual.activeTurnId === null && control.blockedTools === 0 && control.waitingInference === 0
        && text(member.retirementOperationId) && member.finalCommandSequence === result.finalCommandSequence
        && same({...old,closedAt:closeTime},result), 'retired_helper_original_changed')
    } else {
      const finishedUnderHold = failedScheduler && actual.activeTurnId === null && object(actual.threadStatus).type === 'idle'
        && object(actual.latestTurn).status === 'completed' && control.waitingInference === 0 && control.blockedTools === 0
      requireFact((parked || finishedUnderHold) && member.closed === false && !old && actual.lifecycle === 'parking'
        && control.helpersCoverage === root.helpersCoverage && control.helperGeneration === root.helperGeneration
        && same(control.helperMembers,root.helperMembers) && ['familyAdmittedTools','familyActiveInference','familyActiveOwnerOperations','familyWaitingInference'].every(key => control[key] === root[key]), 'open_helper_not_held')
      helpers.push(result); expectedFiles.add(id)
    }
  }
  requireFact(snapshots.length === members.length, 'helper_inventory_changed')
  for (const id of Object.keys(execution.nativeHelpers)) {
    const helper = execution.nativeHelpers[id]!
    requireFact(Object.values(helper.nativeCodeModeCollections).every(isCollectionSettled) && (currentMembers.has(id)
      || helper.closedNativeCustodies[helper.nativeCustodyId] !== undefined), 'historical_helper_custody_unresolved')
    retainedIds.add(id)
  }
  const processes = rows(before.processes), owners = processes.filter(p => p.workspace_root === execution.workspaceRoot)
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
  return { closed, helpers, proof: { execution_id: execution.executionId, native_thread_id: closed.nativeThreadId, custody_id: closed.custodyId,
    basis: parked ? (native.mode === 'goal' ? 'parked_original_goal' : 'parked_original_turn')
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
