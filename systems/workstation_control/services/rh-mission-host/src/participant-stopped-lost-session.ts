import { createHash } from 'node:crypto'
import { isDeepStrictEqual as same } from 'node:util'
import type { JsonObject } from './mission-bridge.js'
import { finishedResearchTurn, hasContinuation, stoppedModeMatches } from './participant-stopped-mode.js'
import { isCollectionSettled, role1ResponsibilityId, type ParticipantExecutionRecord, type ParticipantClosedNativeCustody } from './participant-state.js'

function check(value: unknown, cause: string): asserts value {
  if (!value) throw new Error('stopped_recovery_lost_session_' + cause)
}
function obj(value: unknown): JsonObject {
  check(value !== null && typeof value === 'object' && !Array.isArray(value), 'record_missing')
  return value as JsonObject
}
function rows(value: unknown): JsonObject[] {
  check(Array.isArray(value), 'array_missing')
  return value.map(obj)
}
function text(value: unknown): string {
  check(typeof value === 'string' && value.length > 0, 'identifier_missing')
  return value
}
function hash(value: unknown): value is string { return typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) }
function timestamp(value: unknown): number {
  const time = Date.parse(text(value))
  check(Number.isFinite(time), 'time_invalid')
  return time
}
function sameKeys(values: string[], keys: Iterable<string>) {
  return same([...values].sort(),[...keys].sort())
}

function checkCalculation(record: JsonObject, ownerCheck: JsonObject|undefined, execution: ParticipantExecutionRecord) {
  if (record.state === 'stopped') {
    const receipt = obj(record.receipt), target = obj(record.target)
    check(!ownerCheck && target.executionId === execution.executionId && target.participantId === execution.participantId && target.nativeThreadId && target.processId
      && record.calculation_id === receipt.calculationId && receipt.disposition === record.disposition
      && (receipt.disposition === 'completed' || receipt.disposition === 'saved')
      && obj(record.settlement).descendantStatus === 'settled', 'calculation_receipt_changed')
    return
  }
  if (record.state === 'historical_terminal') {
    const target = obj(record.target)
    check(!ownerCheck && record.reason === 'historical_terminal_material_unavailable'
      && obj(record.settlement).descendantStatus === 'settled' && obj(record.nativeOutcome).state === 'completed'
      && target.executionId === execution.executionId && target.participantId === execution.participantId,
      'calculation_historical_terminal_changed')
    return
  }
  if (record.state === 'physically_closed') {
    const settlement = record.settlement !== null && typeof record.settlement === 'object' && !Array.isArray(record.settlement)
      ? record.settlement as JsonObject : null
    const workload = settlement?.workload !== null && typeof settlement?.workload === 'object' && !Array.isArray(settlement?.workload)
      ? settlement.workload as JsonObject : null
    const unboundClosed = record.target === null && record.nativeOutcome === null
      && ['completed', 'unresolved'].includes(String(record.disposition))
    const completedBeforeCrash = record.target !== null && record.nativeOutcome !== null
      && record.disposition === 'completed'
      && settlement?.source === 'authenticated_stopped_service_recovery'
      && settlement?.descendantStatus === 'settled'
      && workload?.outcome === 'completed_by_verified_receipt_before_crash'
    check(!ownerCheck && record.reason === 'original_process_scope_closed_after_host_crash'
      && (unboundClosed || completedBeforeCrash),
      'calculation_physically_closed_changed')
    return
  }
  if (record.state === 'failed_without_receipt') {
    const target = obj(record.target), native = obj(record.nativeOutcome), res = obj(native.result)
    check(!ownerCheck && record.reason === 'calculation_workload_receipt_or_material_missing'
      && obj(record.settlement).descendantStatus === 'settled' && native.state === 'completed'
      && res.exited === true && Number.isSafeInteger(res.exitCode) && Number(res.exitCode) > 0
      && record.receipt === null && target.executionId === execution.executionId && target.participantId === execution.participantId,
      'calculation_failed_without_receipt_changed')
    return
  }
  check(record.state === 'pending' && record.reason === 'original_command_coverage_incomplete'
    && record.disposition === 'unresolved' && record.settlement === null
    && record.nativeOutcome === null && record.receipt === null && same(record.files,[])
    && ownerCheck?.execution_id === execution.executionId && ownerCheck.participant_id === execution.participantId
    && ownerCheck.workspace_root === execution.workspaceRoot && ownerCheck.calculation_id === record.calculation_id
    && hash(ownerCheck.registration_sha256) && obj(ownerCheck.registration).sha256 === ownerCheck.registration_sha256
    && ownerCheck.original_managed_terminal === null, 'calculation_unaccounted')
  const owner = ownerCheck.native_thread_id === execution.nativeThreadId ? execution
    : execution.nativeHelpers?.[text(ownerCheck.native_thread_id)]
  const scope = obj(ownerCheck.launch_scope)
  check(owner && (scope.custodyId===owner.nativeCustodyId || Object.hasOwn(owner.closedNativeCustodies,text(scope.custodyId)))
    && Number.isSafeInteger(scope.afterCommandSequence) && Number(scope.afterCommandSequence)>=0,
  'calculation_owner_changed')
  if (ownerCheck.outcome === 'failed_without_receipt_before_crash') {
    const target = obj(record.target), obs = obj(ownerCheck.original_native_observation)
    const native = obj(obs.nativeOutcome), res = obj(native.result)
    check(record.target !== null && same(record.target, ownerCheck.original_native_target)
      && target.executionId === execution.executionId && target.participantId === execution.participantId
      && target.nativeThreadId === ownerCheck.native_thread_id && typeof target.nativeThreadId === 'string' && target.nativeThreadId.length > 0
      && typeof target.processId === 'string' && target.processId.length > 0
      && typeof target.itemId === 'string' && target.itemId.length > 0
      && typeof target.turnId === 'string' && target.turnId.length > 0
      && ownerCheck.receipt_absent === true && ownerCheck.receipt_sha256 == null
      && obs.state === 'pending' && obs.reason === 'calculation_workload_receipt_or_material_missing'
      && obj(obs.settlement).descendantStatus === 'settled'
      && native.state === 'completed' && native.custodyId === scope.custodyId
      && res.exited === true && Number.isSafeInteger(res.exitCode) && Number(res.exitCode) > 0
      && res.sourceCommandMatches === true && res.controlApplied === false
      && res.itemId === target.itemId && res.turnId === target.turnId && res.processId === target.processId,
      'calculation_failed_before_crash_evidence_missing')
    return
  }
  if (ownerCheck.outcome === 'completed_by_verified_receipt_before_crash') {
    const target = obj(record.target), obs = obj(ownerCheck.original_native_observation)
    const native = obj(obs.nativeOutcome), res = obj(native.result)
    const files = rows(ownerCheck.files)
    check(record.target !== null && same(record.target, ownerCheck.original_native_target)
      && target.executionId === execution.executionId && target.participantId === execution.participantId
      && target.nativeThreadId === ownerCheck.native_thread_id && typeof target.nativeThreadId === 'string' && target.nativeThreadId.length > 0
      && typeof target.processId === 'string' && target.processId.length > 0
      && typeof target.itemId === 'string' && target.itemId.length > 0
      && typeof target.turnId === 'string' && target.turnId.length > 0
      && obs.state === 'pending' && obs.reason === 'calculation_metadata_file_invalid'
      && obs.disposition === 'unresolved' && obs.receipt === null
      && obj(obs.settlement).descendantStatus === 'settled'
      && native.state === 'completed' && native.custodyId === scope.custodyId
      && res.exited === true && res.exitCode === 0
      && res.sourceCommandMatches === true && res.controlApplied === false
      && res.itemId === target.itemId && res.turnId === target.turnId && res.processId === target.processId
      && hash(ownerCheck.receipt_sha256) && obj(ownerCheck.receipt).sha256 === ownerCheck.receipt_sha256
      && ownerCheck.receipt_exit_code === 0
      && Number.isSafeInteger(ownerCheck.total_units) && Number(ownerCheck.total_units) > 0
      && ownerCheck.completed_units === ownerCheck.total_units
      && files.length > 0 && files.every(file => hash(file.sha256) && Number.isSafeInteger(file.bytes) && Number(file.bytes) >= 0),
      'calculation_completed_before_crash_evidence_missing')
    return
  }
  if (ownerCheck.outcome === 'not_launched_before_crash') {
    const obs = obj(ownerCheck.original_native_observation)
    check(record.target === null && ownerCheck.original_native_target === null
      && ownerCheck.receipt_absent === true && ownerCheck.receipt_sha256 == null
      && obs.state === 'not_launched' && obs.reason === 'complete_held_interval_without_launch',
      'calculation_not_launched_evidence_missing')
    return
  }
  check(record.target === null && ownerCheck.original_native_target === null
    && ownerCheck.original_native_observation === null, 'calculation_unaccounted')
  const files = rows(ownerCheck.files)
  check(files.length > 0 && files.every(file=>hash(file.sha256) && Number.isSafeInteger(file.bytes) && Number(file.bytes)>=0),
    'calculation_file_identity_missing')
  if (ownerCheck.outcome === 'completed_by_receipt') {
    check(hash(ownerCheck.receipt_sha256) && obj(ownerCheck.receipt).sha256===ownerCheck.receipt_sha256
      && ownerCheck.receipt_exit_code === 0 && Number.isSafeInteger(ownerCheck.total_units)
      && Number(ownerCheck.total_units)>0 && ownerCheck.completed_units===ownerCheck.total_units, 'calculation_terminal_receipt_missing')
  } else {
    check(ownerCheck.outcome === 'interrupted_with_partial_files' && hash(ownerCheck.progress_sha256)
      && obj(ownerCheck.progress).sha256===ownerCheck.progress_sha256
      && Number.isSafeInteger(ownerCheck.completed_units) && Number.isSafeInteger(ownerCheck.total_units)
      && Number(ownerCheck.completed_units)>=0 && Number(ownerCheck.total_units)>Number(ownerCheck.completed_units)
      && ownerCheck.receipt_sha256 == null, 'calculation_partial_evidence_missing')
  }
}

/** A crashed native Session has lost its private registration counter. Its
 * physical closure can be recorded without ascribing any later maintenance
 * Session's observations or command registrations to the lost Session. */
export function lostSessionFamily(execution: ParticipantExecutionRecord, physical: JsonObject,
  activePauseIds: string[], calculationChecks: JsonObject[] = [], maintenance?: JsonObject,
  scope?: { missionId: string; retained: ParticipantExecutionRecord }) {
  const root = text(execution.nativeThreadId), oldRoot = text(execution.nativeCustodyId)
  const closedAt = text(physical.observed_at), stopTime = timestamp(closedAt)
  check(physical.basis === 'original_service_crash_and_maintenance_scope_closed' && hash(physical.evidence_sha256)
    && text(physical.original_invocation) !== text(physical.maintenance_invocation), 'physical_scope_missing')
  const last = obj(execution.lastNativeState)
  const wrapped = last.participant !== undefined
  const native = wrapped ? obj(last.participant) : last, rc = obj(native.control)
  const preCrashOutputReady = wrapped && last.nativeOutputs !== null && typeof last.nativeOutputs === 'object'
    && !Array.isArray(last.nativeOutputs) && (last.nativeOutputs as JsonObject).status === 'ready'
  const preCrashReadback = !wrapped || (rc.custodyId === oldRoot && (last.state === 'parked' || preCrashOutputReady))
  const failure = obj(execution.failure), originalHelpers = execution.nativeHelpers
  // An Apeiros turn can have ended while its original input queue was
  // draining. Do not turn this observation into an assignment completion.
  const progress = execution.turnProgress
  const crossBoot = physical.source_gap_observed_by === 'kernel_boot_change'
  const sameRoot = crossBoot && !preCrashReadback && hasContinuation(execution)
    && maintenance?.epoch_id === execution.executionId && maintenance.thread_id === root
    && maintenance.maintenance_invocation === physical.maintenance_invocation
    && maintenance.original_invocation === physical.original_invocation
  const draining = failure.phase === 'materialized' && sameRoot && progress?.state === 'draining'
    && progress.reason === 'awaiting_idle_root' && !progress.pending && !!progress.last
    && progress.last.custodyId === oldRoot && progress.last.turnId === obj(native.latestTurn).id
    && obj(native.latestTurn).status === 'completed'
  check(execution.phase === 'suspending' && !execution.pendingStoppedRecovery && !execution.closedNativeCustodies[oldRoot]
    && originalHelpers && Object.values(execution.nativeCodeModeCollections).every(isCollectionSettled)
    && failure.execution_id === execution.executionId && failure.site === 'recover_native_participant' && failure.outcome === 'unresolved'
    && failure.error_class === 'Error' && (draining || ['suspending', 'suspended', 'running', 'completed'].includes(String(failure.phase)))
    && (preCrashReadback
      ? (wrapped
        ? ['parked', 'retained_execution'].includes(String(last.state)) && activePauseIds.includes(text(last.pause_operation_id))
        : last.pause_operation_id === undefined
          && (failure.phase === 'completed' || ['suspended', 'completed'].includes(String(native.lifecycle))))
      : last.state === 'retained_execution' && activePauseIds.includes(text(last.pause_operation_id)))
    && native.threadId === root && stoppedModeMatches(execution, native, ['paused', 'usageLimited', 'complete'])
    && (failure.phase !== 'completed' || !hasContinuation(execution) || finishedResearchTurn(execution, native)),
  'original_binding_changed')
  const source = rows(failure.source_locations)
  check(same(source.map(s=>s.module),['codex-thread-core/boundary','participant-host','participant-host'])
    && source.every(s=>Number.isSafeInteger(s.line) && Number(s.line)>0 && Number.isSafeInteger(s.column) && Number(s.column)>0),
    'recovery_failure_unestablished')
  const oldCustodies = new Set([oldRoot,...Object.keys(execution.closedNativeCustodies)])
  // Only the independent Role1 execution can own a second helper generation.
  // Check both the original sealed request and the retained owner on replay.
  // A maintenance-only discovery can never establish missing original ancestry.
  const branch = new Set<string>()
  for (const child of Object.values(originalHelpers)) {
    if (child.parentThreadId === root) continue
    check(scope && text(scope.missionId) && hasContinuation(execution)
      && [execution, scope.retained].every(owner => owner.role === 'role1' && owner.assignmentId === null
        && owner.responsibilityId === role1ResponsibilityId(scope.missionId) && owner.formalGrant === null
        && owner.request.allowInternalHelpers !== false && owner.request.executionId === execution.executionId
        && owner.executionId === execution.executionId && owner.nativeThreadId === root
        && owner.participantId === execution.participantId), 'private_helper_owner_changed')
    const parent = originalHelpers[child.parentThreadId]
    check(parent && parent.nativeThreadId === child.parentThreadId && parent.parentThreadId === root
      && parent.nativeThreadId !== child.nativeThreadId, 'private_helper_parent_changed')
    for (const prior of [parent, child]) {
      const current = scope.retained.nativeHelpers?.[prior.nativeThreadId]
      const closed = current?.closedNativeCustodies[prior.nativeCustodyId]
      check(current?.nativeThreadId === prior.nativeThreadId && current.parentThreadId === prior.parentThreadId
        && (current.nativeCustodyId === prior.nativeCustodyId || (closed?.executionId === execution.executionId
          && closed.nativeThreadId === prior.nativeThreadId && closed.custodyId === prior.nativeCustodyId)),
      'private_helper_retained_binding_changed')
      branch.add(prior.nativeThreadId)
    }
  }
  const open = new Map<string,string>(), previouslyClosed: string[] = []
  for (const [id,helper] of Object.entries(originalHelpers)) {
    check(helper.nativeThreadId === id && id !== root && (helper.parentThreadId === root || branch.has(id))
      && Object.values(helper.nativeCodeModeCollections).every(isCollectionSettled) && text(helper.nativeCustodyId),
    'original_helper_binding_changed')
    for (const custody of new Set([helper.nativeCustodyId,...Object.keys(helper.closedNativeCustodies)])) {
      check(!branch.size || !oldCustodies.has(custody), 'private_helper_custody_reused')
      oldCustodies.add(custody)
    }
    const closed = helper.closedNativeCustodies[helper.nativeCustodyId]
    if (closed) {
      check(closed.executionId === execution.executionId && closed.nativeThreadId === id && closed.custodyId === helper.nativeCustodyId,
        'historical_helper_binding_changed')
      previouslyClosed.push(id)
    } else open.set(id,helper.nativeCustodyId)
  }

  const evidenceSha256 = physical.evidence_sha256
  function closure(nativeThreadId:string,custodyId:string):ParticipantClosedNativeCustody {
    return {executionId:execution.executionId,nativeThreadId,custodyId,closedAt,finalCommandSequence:null,commands:[],
      lostSession:{basis:'physical_process_exit',evidenceSha256}}
  }

  // Maintenance boot can fail in recover_native_participant before registering
  // activeGoals, leaving the untouched pre-crash lastNativeState intact on disk.
  if (preCrashReadback) {
    check(rc.custodyId === oldRoot && rc.executionId === execution.executionId && native.executionId === execution.executionId
      && timestamp(native.observedAt) <= stopTime && native.freshness === 'fresh' && same(native.readErrors, [])
      && native.commandCoverage !== 'recovered_partial', 'pre_crash_session_unestablished')
    const sourceMembers = rc.helperMembers !== undefined ? rows(rc.helperMembers) : []
    const memberById = new Map(sourceMembers.map(m => [text(m.threadId), m]))
    check(memberById.size === sourceMembers.length && Array.from(open.keys()).every(id => memberById.has(id))
      && !memberById.has(root), 'family_membership_changed')
    for (const [id, custodyId] of open) {
      const identity = memberById.get(id)!
      check(identity.parentThreadId === originalHelpers[id]!.parentThreadId && identity.custodyId === custodyId,
        'pre_crash_helper_changed')
    }
    if (branch.size) {
      const snapshots = rows(native.internalHelpers)
      const byThread = new Map(snapshots.map(snapshot => [text(snapshot.threadId), snapshot]))
      check(rc.helpersCoverage === 'current_family_incarnation' && byThread.size === snapshots.length
        && sameKeys([...byThread.keys()], memberById.keys()), 'family_membership_changed')
      for (const id of branch) {
        const original = originalHelpers[id]!, identity = memberById.get(id), observed = byThread.get(id)
        check(identity && observed && identity.parentThreadId === original.parentThreadId
          && identity.custodyId === original.nativeCustodyId && identity.closed === !open.has(id)
          && observed.internalHelperParentThreadId === original.parentThreadId
          && observed.executionId === execution.executionId && observed.freshness === 'fresh'
          && obj(observed.control).executionId === execution.executionId
          && obj(observed.control).custodyId === original.nativeCustodyId, 'pre_crash_private_helper_changed')
      }
    }
    if (wrapped) {
      const calculations = obj(last.calculations), output = obj(last.nativeOutputs)
      check(output.status === 'ready' && output.execution_id === execution.executionId
        && Array.isArray(output.receipts) && same(output.pending, []), 'output_census_changed')
      check((last.state === 'parked' ? calculations.status === 'ready' && same(calculations.unregistered_pending_commands, [])
          : ['ready', 'pending'].includes(String(calculations.status)) && Array.isArray(calculations.unregistered_pending_commands))
        && calculations.command_coverage !== 'recovered_partial'
        && timestamp(calculations.observed_at) <= stopTime
        && Array.isArray(calculations.unresolved_native_helpers) && same(calculations.unresolved_native_helpers, []),
        'old_calculation_census_changed')
      const checks = new Map(calculationChecks.map(c => [text(c.calculation_id), c]))
      const reports = rows(calculations.calculations), ids = new Set<string>()
      check(checks.size === calculationChecks.length, 'duplicate_calculation_check')
      for (const report of reports) {
        const id = text(report.calculation_id)
        check(!ids.has(id), 'duplicate_calculation')
        ids.add(id); checkCalculation(report, checks.get(id), execution); checks.delete(id)
      }
      check(checks.size === 0, 'extra_calculation_check')
    } else {
      check(last.calculations === undefined && last.nativeOutputs === undefined && calculationChecks.length === 0,
        'pre_crash_direct_readback_changed')
    }
    return {
      closed: closure(root, oldRoot),
      helpers: [...open].map(([thread, id]) => closure(thread, id)),
      proof: {
        basis: 'original_native_sessions_lost_on_process_exit',
        physical_evidence_sha256: evidenceSha256,
        original_invocation: physical.original_invocation,
        maintenance_invocation: physical.maintenance_invocation,
        original_pause_id: wrapped ? last.pause_operation_id : (activePauseIds[0] ?? null),
        previously_closed_helpers: previouslyClosed.sort(),
        maintenance_root_custody_id: null,
        maintenance_members: sourceMembers,
        maintenance_only_threads: [...memberById.keys()].filter(t => !Object.hasOwn(originalHelpers, t)).sort(),
        old_sessions_without_final_command_count: [root, ...open.keys()].sort(),
        calculation_checks: calculationChecks,
        pre_crash_readback_custody_id: oldRoot,
      },
    }
  }

  // Paging retained history can project old terminal items into a partial
  // read. They are never command registrations of the replacement Session.
  const history = rows(native.commands)
  const unknown = rows(obj(last.calculations).unregistered_pending_commands)
  const unresolved = Array.isArray(native.uncertainInputs) ? native.uncertainInputs.map(text) : []
  const evidence = unresolved.map(id => createHash('sha256').update(id).digest('hex')).sort()
  check(same(evidence, maintenance?.uncertain_correspondence ?? []) && (!unresolved.length
    || (sameRoot && unresolved.length === 1 && /^participant-mail:[a-f0-9]{64}:[a-f0-9]{64}$/.test(unresolved[0]!))),
  'prior_correspondence_changed')
  if (history.length) {
    check(sameRoot && maintenance?.inspected_command_history === true
      && history.length > 0 && new Set(history.map(c=>text(c.itemId))).size === history.length
      && same(unknown, history.map(c=>({...c,nativeThreadId:root}))), 'history_inventory_changed')
    const originals = new Map(Object.values(execution.closedNativeCustodies).flatMap(c=>c.commands.map(v=>[v.itemId,v] as const)))
    for (const command of history) {
      const old = originals.get(text(command.itemId))
      check(text(command.turnId) && (command.processId === null ? !!old : text(command.processId)) && command.descendantStatus === 'unestablished'
        && Number.isSafeInteger(command.exitCode)
        && (command.status === 'completed' && command.exitCode === 0 || command.status === 'failed' && command.exitCode !== 0 && !!old)
        && (!old || old.turnId === command.turnId && old.processId === command.processId
          && old.status === command.status && old.exitCode === command.exitCode), 'nonterminal_or_conflicting_history')
    }
  }
  const sourceMembers = rows(rc.helperMembers), snapshots = rows(native.internalHelpers)
  const memberById = new Map(sourceMembers.map(m=>[text(m.threadId),m]))
  check(memberById.size === sourceMembers.length && sameKeys(snapshots.map(m=>text(m.threadId)),memberById.keys())
    && [...open.keys(), ...branch].every(id=>memberById.has(id)) && !memberById.has(root), 'family_membership_changed')
  const maintenanceIds = new Set<string>()
  for (const member of [native,...snapshots]) {
    const c = obj(member.control), thread = text(member.threadId), custody = text(c.custodyId)
    check(!oldCustodies.has(custody) && !maintenanceIds.has(custody) && c.executionId === execution.executionId
      && member.executionId === execution.executionId && member.freshness === 'fresh' && member.lifecycle === 'parking'
      && timestamp(member.observedAt)<=stopTime && obj(member.threadStatus).type === 'idle' && member.activeTurnId===null
      && ['completed','failed','interrupted'].includes(String(obj(member.latestTurn).status))
      && member.pendingOwnerOperations===0 && same(member.uncertainInputs,thread === root ? unresolved : []) && same(member.readErrors,[])
      && c.held===true && !c.unsupportedReason && same(c.admittedToolCalls,[]) && same(c.unresolvedCodeModeExecutions,[])
      && ['admittedTools','activeInference','activeOwnerOperations','waitingInference','blockedTools','familyAdmittedTools',
        'familyActiveInference','familyActiveOwnerOperations','familyWaitingInference'].every(key=>c[key]===0)
      && same(member.commands,thread === root ? history : []) && c.commandSequence===0 && c.helpersCoverage === 'current_family_incarnation'
      && Number.isSafeInteger(rc.helperGeneration) && Number(rc.helperGeneration)>=0 && c.helperGeneration === rc.helperGeneration
      && same(c.helperMembers,sourceMembers), 'maintenance_session_unestablished')
    maintenanceIds.add(custody)
    if (thread === root) check(member.commandCoverage === 'recovered_partial','root_recovered_coverage_changed')
    else {
      const identity = memberById.get(thread)!
      const parent = originalHelpers[thread]?.parentThreadId ?? root
      check(identity.custodyId===custody && identity.parentThreadId===parent && identity.closed===false
        && member.internalHelperParentThreadId===parent && member.mode==='turn' && member.goalStatus===null
        && member.commandCoverage==='connection_lifetime', 'maintenance_helper_changed')
    }
  }
  const calculations = obj(last.calculations), output = obj(last.nativeOutputs)
  check(calculations.status==='pending' && calculations.command_coverage==='recovered_partial'
    && timestamp(calculations.observed_at)<=stopTime && same(calculations.unregistered_pending_commands,history.length ? unknown : [])
    && Array.isArray(calculations.unresolved_native_helpers)
    && sameKeys(calculations.unresolved_native_helpers.map(text),open.keys()), 'old_calculation_census_changed')
  const pending = rows(output.pending)
  check(output.status==='pending' && output.execution_id===execution.executionId && same(output.receipts,[])
    && pending.filter(p=>same(p,{reason:'native_execution_read_not_current'})).length===1
    && pending.length===1+open.size && sameKeys(pending.flatMap(p=>p.native_thread_id === undefined ? [] : [text(p.native_thread_id)]),open.keys())
    && pending.every(p=>same(p,p.native_thread_id === undefined ? {reason:'native_execution_read_not_current'}
      : {reason:'native_execution_read_not_current',native_thread_id:p.native_thread_id})), 'output_census_changed')
  const checks = new Map(calculationChecks.map(c=>[text(c.calculation_id),c]))
  const reports = rows(calculations.calculations), ids = new Set<string>()
  check(checks.size===calculationChecks.length, 'duplicate_calculation_check')
  for (const report of reports) {
    const id = text(report.calculation_id)
    check(!ids.has(id),'duplicate_calculation')
    ids.add(id); checkCalculation(report,checks.get(id),execution); checks.delete(id)
  }
  check(checks.size===0,'extra_calculation_check')
  return {closed:closure(root,oldRoot),helpers:[...open].map(([thread,id])=>closure(thread,id)),
    proof:{basis:'original_native_sessions_lost_on_process_exit',physical_evidence_sha256:evidenceSha256,
      original_invocation:physical.original_invocation,maintenance_invocation:physical.maintenance_invocation,
      original_pause_id:last.pause_operation_id,previously_closed_helpers:previouslyClosed.sort(),
      maintenance_root_custody_id:rc.custodyId,maintenance_members:sourceMembers,
      ...(history.length ? {terminal_history_items:history} : {}),
      ...(unresolved.length ? {uncertain_prior_presentations:unresolved} : {}),
      maintenance_only_threads:[...memberById.keys()].filter(t=>!Object.hasOwn(originalHelpers,t)).sort(),
      old_sessions_without_final_command_count:[root,...open.keys()].sort(),calculation_checks:calculationChecks}}
}
