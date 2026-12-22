import { promises as fs } from 'node:fs'
import { hostname } from 'node:os'
import path from 'node:path'
import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { heldMemberClosure } from './participant-stopped-family.js'
import { hasContinuation, stoppedModeMatches } from './participant-stopped-mode.js'
import { isCollectionSettled, type ParticipantExecutionRecord, type ParticipantClosedNativeCustody } from './participant-state.js'

function check(ok: unknown, why: string): asserts ok {
  if (!ok) throw new Error('stopped_recovery_reboot_' + why)
}
function obj(v: unknown): JsonObject {
  check(v !== null && typeof v === 'object' && !Array.isArray(v), 'object_missing')
  return v as JsonObject
}
function rows(v: unknown): JsonObject[] {
  check(Array.isArray(v), 'array_missing')
  return v.map(obj)
}
function time(v: unknown): number {
  check(typeof v === 'string' && Number.isFinite(Date.parse(v)), 'timestamp_invalid')
  return Date.parse(v)
}
const bareId = (s: unknown) => typeof s === 'string' && /^[0-9a-f]{32}$/.test(s)

// The native hold supplies the Session's last command cut. A different kernel
// boot supplies physical extinction. Neither one alone proves both facts.
export function verifyRebootWitness(boot: JsonObject, shutdown: JsonObject,
  binding: {mission_id: string; release_sha: string; workspace_root: string}, pause: string, witnessedAt: string) {
  const exit = obj(boot.journal_main_exit)
  check(boot.schema === 'workstation_control.rh_stopped_guest_reboot.v1' && bareId(boot.machine_id)
    && bareId(boot.old_boot_id) && bareId(boot.new_boot_id) && boot.old_boot_id !== boot.new_boot_id
    && boot.hostname && boot.unit === 'vector-mosaic-rh-mission.service' && boot.service_active === 'inactive'
    && boot.main_pid === 0 && boot.cgroup_empty === true && boot.later_unit_invocations === 0
    && bareId(shutdown.invocation) && typeof shutdown.host_main_pid === 'number' && shutdown.host_main_pid > 1
    && exit._BOOT_ID === boot.old_boot_id && exit._MACHINE_ID === boot.machine_id && exit._PID === '1'
    && exit.UNIT === boot.unit && exit.INVOCATION_ID === shutdown.invocation
    && exit.MESSAGE_ID === '98e322203f7a4ed290d09fe03c09fe15'
    && exit.EXIT_CODE === 'killed' && exit.EXIT_STATUS === '9'
    && shutdown.mission === binding.mission_id && shutdown.release === binding.release_sha && shutdown.workspace === binding.workspace_root
    && shutdown.original_stop === pause && shutdown.ordinary_participant_stop === 'pending' && shutdown.recovery_sources === 'ready'
    && time(witnessedAt) <= time(shutdown.time_utc) && time(shutdown.time_utc) <= Number(exit.__REALTIME_TIMESTAMP)/1000
    && Number(exit.__REALTIME_TIMESTAMP)/1000 < time(boot.new_boot_started_at)
    && time(boot.new_boot_started_at) <= time(boot.observed_at), 'physical_closure_unestablished')
}
export async function verifyCurrentReboot(boot: JsonObject) {
  const current = (await fs.readFile('/proc/sys/kernel/random/boot_id','ascii')).trim().replaceAll('-','')
  const machine = (await fs.readFile('/etc/machine-id','ascii')).trim()
  check(boot.new_boot_id === current && boot.machine_id === machine && boot.hostname === hostname(), 'host_or_boot_changed')
  const sources=rows(boot.native_sources)
  check(sources.length>0 && new Set(sources.map(s=>s.thread_id)).size===sources.length,'native_source_membership_changed')
  for(const source of sources) {
    const filename=String(source.path), stat=await fs.lstat(filename)
    check(await fs.realpath(filename)===filename && stat.isFile() && stat.nlink===1 && stat.dev===source.device
      && stat.ino===source.inode && stat.size===source.bytes && stat.size>0 && path.basename(filename).endsWith('-'+source.thread_id+'.jsonl'),
      'native_source_changed')
  }
}
function assertSameCut(a: JsonObject, b: JsonObject) {
  check(a.executionId === b.executionId && a.threadId === b.threadId && a.mode === b.mode && a.commandCoverage === b.commandCoverage
    && same(a.control,b.control) && same(a.commands,b.commands), 'native_cut_changed')
}

export function heldFamilyAtReboot(execution: ParticipantExecutionRecord, parked: JsonObject, pause: string, shutdown: JsonObject, boot: JsonObject) {
  const native = obj(parked.participant), saved = obj(execution.lastNativeState), latest = obj(saved.participant ?? saved)
  const c = obj(native.control), cuts = obj(parked.calculations), output = obj(parked.nativeOutputs)
  const closedAt = String(boot.new_boot_started_at)
  check(execution.phase === 'suspending' && execution.nativeThreadId && execution.nativeCustodyId
    && !execution.closedNativeCustodies[execution.nativeCustodyId] && parked.execution_id === execution.executionId
    && parked.state === 'parked' && parked.pause_operation_id === pause && native.threadId === execution.nativeThreadId
    && native.lifecycle === 'suspended' && stoppedModeMatches(execution, native, ['paused','usageLimited'])
    && (!hasContinuation(execution) || latest.goalStatus === native.goalStatus)
    && time(native.observedAt) <= time(shutdown.time_utc) && time(latest.observedAt) <= time(boot.observed_at)
    && c.helpersCoverage === 'current_family_incarnation' && Number.isSafeInteger(c.helperGeneration)
    && ['familyAdmittedTools','familyActiveInference','familyActiveOwnerOperations'].every(k => c[k] === 0)
    && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled)
    && output.status === 'ready' && output.execution_id === execution.executionId && same(output.pending,[])
    && same(cuts.unregistered_pending_commands,[]) && same(cuts.unresolved_native_helpers,[])
    && ['ready','pending'].includes(String(cuts.status)), 'family_or_output_unresolved')
  assertSameCut(latest,native)
  const closed = heldMemberClosure(execution,native,execution.nativeCustodyId,execution.closedNativeCustodies,closedAt)
  const helpers: ParticipantClosedNativeCustody[] = [], seen = new Set<string>()
  const nativeHelpers = rows(native.internalHelpers), retainedHelpers = rows(latest.internalHelpers), family = rows(c.helperMembers)
  check(nativeHelpers.length === family.length && retainedHelpers.length === family.length, 'helper_inventory_changed')
  for (const m of family) {
    const id=String(m.threadId), h=execution.nativeHelpers?.[id]
    const n=nativeHelpers.find(x=>x.threadId===id), last=retainedHelpers.find(x=>x.threadId===id)
    check(h && n && last && !seen.has(id) && m.parentThreadId === h.parentThreadId && m.custodyId === h.nativeCustodyId
      && n.internalHelperParentThreadId === h.parentThreadId && n.mode === 'turn' && n.goalStatus === null
      && time(n.observedAt) <= time(shutdown.time_utc) && time(last.observedAt) <= time(boot.observed_at)
      && Object.values(h.nativeCodeModeCollections).every(isCollectionSettled), 'helper_binding_changed')
    assertSameCut(last,n); seen.add(id)
    const result=heldMemberClosure(execution,n,h.nativeCustodyId,h.closedNativeCustodies,closedAt)
    const old=h.closedNativeCustodies[h.nativeCustodyId]
    if (m.closed === true) {
      check(old && n.lifecycle === 'retired' && n.activeTurnId === null && typeof m.retirementOperationId === 'string'
        && m.finalCommandSequence === result.finalCommandSequence && same({...old,closedAt},result),'retired_helper_changed')
    } else {
      const memberControl=obj(n.control)
      check(m.closed === false && !old && ['parking','suspended'].includes(String(n.lifecycle))
        && memberControl.helpersCoverage === c.helpersCoverage && memberControl.helperGeneration === c.helperGeneration
        && same(memberControl.helperMembers,c.helperMembers) && ['familyAdmittedTools','familyActiveInference','familyActiveOwnerOperations','familyWaitingInference'].every(k=>memberControl[k]===c[k]), 'helper_unsettled')
      helpers.push(result)
    }
  }
  for(const [id,h] of Object.entries(execution.nativeHelpers ?? {})) {
    check(seen.has(id) || (h.closedNativeCustodies[h.nativeCustodyId] && Object.values(h.nativeCodeModeCollections).every(isCollectionSettled)), 'unobserved_open_helper')
  }
  const sources=rows(boot.native_sources).filter(s=>s.execution_id===execution.executionId)
  const ids=[...seen,native.threadId].sort()
  check(same(sources.map(s=>s.thread_id).sort(),ids) && sources.every(s=>s.cwd===execution.workspaceRoot),'native_source_binding_changed')
  const pending = rows(cuts.calculations).filter(result=> {
    if (result.state === 'stopped' || result.state === 'not_launched') return false
    check(result.state === 'pending' && result.reason === 'calculation_source_or_stopping_support_unverified'
      && typeof result.calculation_id === 'string' && result.calculation_id.length > 0, 'pending_calculation_unknown')
    return true
  })
  check((pending.length>0) === (cuts.status==='pending') && new Set(pending.map(r=>r.calculation_id)).size===pending.length,'pending_calculation_set_changed')
  return {closed, helpers, pending}
}
