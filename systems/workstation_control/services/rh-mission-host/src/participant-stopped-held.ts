import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { heldMemberClosure } from './participant-stopped-family.js'
import { finishedResearchTurn, hasContinuation, stoppedModeMatches } from './participant-stopped-mode.js'
import { isCollectionSettled, type ParticipantClosedNativeCustody, type ParticipantExecutionRecord } from './participant-state.js'

function check(value: unknown, cause: string): asserts value {
  if (!value) throw new Error('stopped_recovery_held_restart_' + cause)
}
function object(value: unknown): JsonObject {
  check(value !== null && typeof value === 'object' && !Array.isArray(value), 'object_missing')
  return value as JsonObject
}
function rows(value: unknown): JsonObject[] {
  check(Array.isArray(value), 'inventory_missing')
  return value.map(object)
}
function time(value: unknown): number {
  check(typeof value === 'string' && Number.isFinite(Date.parse(value)), 'time_invalid')
  return Date.parse(value)
}
function idle(member: JsonObject) {
  // Retired helper readback uses the retained native 'idle' value.
  const status = member.threadStatus
  return member.activeTurnId === null && (status === 'idle' || object(status).type === 'idle')
    && ['completed', 'failed', 'interrupted'].includes(String(object(member.latestTurn).status))
}

/** Close just the current zero-command Session. Restored commands can appear in
 * its readback, but every such command must belong to an unchanged prior closure. */
export function heldRestartFamily(execution: ParticipantExecutionRecord, before: JsonObject, after: JsonObject,
  physicalClosure: JsonObject) {
  const rootId = execution.nativeThreadId, custody = execution.nativeCustodyId
  const record = object(execution.lastNativeState), native = object(record.participant ?? record), control = object(native.control)
  const closedAt = physicalClosure.observed_at, processes = rows(before.processes)
  const suffix = '-' + rootId + '.jsonl'
  const holders = processes.filter(p => rows(p.canonical_fds).some(f => typeof f.path === 'string' && f.path.endsWith(suffix)))
  check(holders.length === 1 && holders[0]!.workspace_root === execution.workspaceRoot, 'native_process_unbound')
  const owner = holders[0]!, start = owner.start_unix_ms
  check(physicalClosure.basis === 'verified_service_cgroup_closure' && typeof closedAt === 'string'
    && typeof physicalClosure.evidence_sha256 === 'string' && /^[a-f0-9]{64}$/.test(physicalClosure.evidence_sha256)
    && time(before.observed_at) <= time(after.observed_at) && time(after.observed_at) <= time(closedAt)
    && typeof start === 'number' && Number.isSafeInteger(start) && start > 0 && start <= time(before.observed_at)
    && same(after.processes, []), 'physical_closure_changed')
  const inLifetime = (member: JsonObject) => time(member.observedAt) >= start && time(member.observedAt) <= time(closedAt)
  check(rootId && custody && native.threadId === rootId && inLifetime(native)
    && ['suspended', 'suspending', 'completed'].includes(execution.phase)
    && ['parking', 'suspended'].includes(String(native.lifecycle)) && idle(native)
    && stoppedModeMatches(execution, native, ['paused', 'usageLimited', 'complete'])
    && (execution.phase !== 'completed' || !hasContinuation(execution) || finishedResearchTurn(execution, native))
    && !execution.closedNativeCustodies[custody] && !execution.pendingStoppedRecovery
    && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled)
    && execution.nativeHelpers !== undefined, 'root_binding_changed')
  check(native.commandCoverage === 'connection_lifetime' && control.commandSequence === 0
    && control.helpersCoverage === 'current_family_incarnation' && Number.isSafeInteger(control.helperGeneration) && Number(control.helperGeneration) >= 0
    && ['familyAdmittedTools', 'familyActiveInference', 'familyWaitingInference', 'familyActiveOwnerOperations', 'blockedTools', 'waitingInference']
      .every(key => control[key] === 0), 'current_family_work')
  const closed = heldMemberClosure(execution, native, custody, execution.closedNativeCustodies, closedAt)
  check(closed.commands.length === 0, 'unattributed_current_command')

  const members = rows(control.helperMembers), snapshots = rows(native.internalHelpers)
  const byThread = new Map(snapshots.map(helper => [helper.threadId, helper]))
  check(byThread.size === snapshots.length && snapshots.length === members.length, 'helper_inventory_changed')
  const helpers: ParticipantClosedNativeCustody[] = []
  for (const member of members) {
    const id = member.threadId
    check(typeof id === 'string' && id !== rootId && member.closed === true && typeof member.retirementOperationId === 'string'
      && member.retirementOperationId.length > 0, 'helper_not_retired')
    const actual = byThread.get(id), helper = execution.nativeHelpers[id]
    check(actual && helper && helper.nativeThreadId === id && member.parentThreadId === helper.parentThreadId
      && actual.internalHelperParentThreadId === helper.parentThreadId && member.custodyId === helper.nativeCustodyId
      && actual.mode === 'turn' && actual.goalStatus === null && actual.lifecycle === 'retired' && idle(actual) && inLifetime(actual)
      && actual.commandCoverage === 'closed_custody', 'helper_binding_changed')
    byThread.delete(id)
    const helperControl = object(actual.control)
    check(member.finalCommandSequence === helperControl.commandSequence && helperControl.waitingInference === 0 && helperControl.blockedTools === 0,
      'retired_helper_cut_changed')
    const previous = helper.closedNativeCustodies[helper.nativeCustodyId]
    const final = heldMemberClosure(execution, actual, helper.nativeCustodyId, helper.closedNativeCustodies, closedAt)
    if (previous) {
      check(same({ ...previous, closedAt }, final), 'retired_helper_original_changed')
    } else {
      check(final.commands.length === 0 && final.finalCommandSequence === 0, 'uncertified_retired_helper_commands')
      helpers.push(final)
    }
  }
  const verified = new Set(helpers.map(helper => helper.nativeThreadId))
  for (const [id, helper] of Object.entries(execution.nativeHelpers)) {
    const prior = helper.closedNativeCustodies[helper.nativeCustodyId]
    check(helper.nativeThreadId === id && Object.values(helper.nativeCodeModeCollections).every(isCollectionSettled)
      && (verified.has(id) || (prior && prior.executionId === execution.executionId && prior.nativeThreadId === id
        && prior.custodyId === helper.nativeCustodyId)), 'unsettled_retained_helper')
  }
  return { closed, helpers, proof: { basis: 'held_restart_current_native_session', execution_id: execution.executionId,
    native_thread_id: rootId, custody_id: custody, observed_at: native.observedAt, helper_generation: control.helperGeneration,
    retired_member_threads: members.map(member => String(member.threadId)).sort(), open_native_threads: [rootId],
    original_canonical_files: rows(owner.canonical_fds) } }
}
