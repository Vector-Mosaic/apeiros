import type { ManagedParticipantCommandOperation } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import type { CalculationOwners, CalculationRecord, CalculationTarget } from './participant-calculations.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

export type OwnedInterrupt = Extract<ManagedParticipantCommandOperation, { action: 'interruptOwned' }>

export interface OwnedSelector {
  execution_id: string
  native_thread_id: string
  custody_id: string
  item_id: string
  process_id: string
  calculation_id?: string
}

/** Use the open plan slot already installed on continuing threads. An ordinary
 * interrupt (without this exact plan) remains the independent held control. */
export function ownedSelector(input: JsonObject): OwnedSelector | null {
  const plan = input.plan
  const required = ['execution_id', 'native_thread_id', 'custody_id', 'item_id', 'process_id']
  if (input.action !== 'interrupt' || !plan || typeof plan !== 'object' || Array.isArray(plan)
      || Object.keys(plan).length !== 1 || (plan as JsonObject).interruptOwned !== true
      || Object.keys(input).some(k => ![...required, 'action', 'plan', 'calculation_id'].includes(k))) return null
  if (Object.hasOwn(input, 'calculation_id')) required.push('calculation_id')
  if (!required.every(k => {
    const value = input[k]
    return typeof value === 'string' && value.trim() && !value.includes('\0')
  })) return null
  return Object.fromEntries(required.map(k => [k, input[k]])) as unknown as OwnedSelector
}

/** An explicit, source-bound trial on the launcher's own command. A plain
 * family interrupt (even on the same target) cannot qualify a workload. */
export function trialSelector(input: JsonObject): OwnedSelector | null {
  const { plan, source_command, ...target } = input
  if (plan === null || typeof plan !== 'object' || Array.isArray(plan)
      || Object.keys(plan).length !== 2 || (plan as JsonObject).interruptOwned !== true || (plan as JsonObject).trialOwned !== true
      || Object.hasOwn(input, 'calculation_id') || typeof source_command !== 'string'
      || !source_command.startsWith("exec env RH_CALCULATION_STATE='") || source_command.includes('\0')) return null
  return ownedSelector({ ...target, plan: { interruptOwned: true } })
}

export function ownedRefusal(operationId: string, reason: string): JsonObject {
  return { status: 'rejected', state: 'rejected', operationId, reason, error: { code: reason, outcome: 'not_executed' },
    meaning: 'No command was signalled by this request. List the current member and check registration, other users and pending operations before acting.' }
}

export function ownedFollowup(ids: OwnedSelector, operationId: string): JsonObject {
  const { calculation_id, ...target } = ids
  return {
    original: { action: 'readOperation', ...target, original_operation_id: operationId },
    poll: { action: 'poll', ...target },
    ...(calculation_id ? { registration: { action: 'read', execution_id: ids.execution_id, calculation_id } } : {}),
    meaning: 'An interrupt request does not establish exit. Read the original operation if uncertain. Poll until exit and settled descendants. Preserve partial output, check any registered receipt and continue the mathematical question as warranted.' }
}

/** Navigation only. A retained thread can be closed by the time it is read.
 * The selected member must pass fresh custody checks and Core authorization. */
export function memberCommandReads(execution: ParticipantExecutionRecord): JsonObject[] {
  const reads: JsonObject[] = []
  for (const member of [execution, ...Object.values(execution.nativeHelpers ?? {})]) {
    const { nativeThreadId, nativeCustodyId } = member
    if (!nativeThreadId || !nativeCustodyId || member.closedNativeCustodies[nativeCustodyId]) continue
    reads.push({ action: 'list', execution_id: execution.executionId, native_thread_id: nativeThreadId, custody_id: nativeCustodyId })
  }
  return reads
}

export interface CommandRegistration {
  record: CalculationRecord | null
  issue: string | null
}

function unavailable(record: CalculationRecord): string | null {
  if (record.stop || record.retainedTerminal) return 'calculation_stop_or_exit_already_recorded'
  if (record.plan.design?.consumers?.length) return 'calculation_shared_work_requires_direction'
  if (record.admission.state !== 'supported' || record.plan.stop.action !== 'interrupt') return 'calculation_requires_registered_stop'
  return null
}

/** A registration can still be unbound after native launch. Check the
 * authenticated source interval before describing a command as ordinary.
 * Incomplete coverage never licenses an unregistered interruption. */
export async function memberRegistrations(owners: Pick<CalculationOwners, 'findOriginal'>,
  records: CalculationRecord[], member: ParticipantBinding, custodyId: string,
  commands: readonly CalculationTarget[]): Promise<Map<string, CommandRegistration>> {
  const matches = new Map<string, CommandRegistration>()
  const uncertain = 'calculation_registration_scope_uncertain'
  for (const command of commands) {
    if (command.executionId !== member.executionId || command.participantId !== member.participantId
        || command.nativeThreadId !== member.nativeThreadId || matches.has(command.itemId)) throw new Error('calculation_command_identity_ambiguous')
    matches.set(command.itemId, { record: null, issue: null })
  }
  for (const record of records) {
    if (record.registeredBy.nativeThreadId !== member.nativeThreadId) continue
    if (record.registeredBy.executionId !== member.executionId || record.registeredBy.participantId !== member.participantId) {
      throw new Error('calculation_registration_member_mismatch')
    }
    let match = record.target
    let scope = record.launchScope
    if (!match) {
      const found = await owners.findOriginal(member, record.plan, scope)
      if (!found.fresh || !found.complete || found.matches.length > 1) {
        for (const row of matches.values()) row.issue = uncertain
        break
      }
      if (!found.matches.length) continue
      const original = found.matches[0]!
      if (original.sourceCommandMatches !== true || original.command !== record.plan.command || original.cwd !== record.plan.cwd) {
        for (const row of matches.values()) row.issue = uncertain
        break
      }
      match = original.target
      scope = found.scopeUpdate?.scope ?? scope
    }
    const row = matches.get(match.itemId)
    if (!row) continue
    const actual = commands.find(c => c.itemId === match!.itemId)!
    if (row.record || scope.custodyId !== custodyId || match.executionId !== member.executionId ||
        match.nativeThreadId !== member.nativeThreadId || match.participantId !== member.participantId ||
        actual.turnId !== match.turnId || actual.processId !== match.processId) {
      row.issue = uncertain
      continue
    }
    row.record = record
    row.issue ??= unavailable(record)
  }
  return matches
}

export function ownedCommandRow(ids: OwnedSelector, row: CommandRegistration, launcher: boolean,
  canAct: boolean): JsonObject {
  const plan = row.record?.plan
  const registration = plan ? { registration: { calculation_id: plan.calculationId, purpose: plan.purpose,
    decision: plan.design?.decision ?? null, declared_consumers: plan.design?.consumers ?? [],
    dependencies: plan.design?.dependencies ?? [], read: { action: 'read', execution_id: ids.execution_id, calculation_id: plan.calculationId } } } : {}
  if (row.issue) return { ...registration, interruption_unavailable: row.issue }
  if (!canAct) return registration
  const sessionId = Number(ids.process_id)
  return {
    ...registration,
    interrupt_owned: { tool: 'rh_mission_calculation', arguments: { action: 'interrupt', plan: { interruptOwned: true },
      ...ids, ...(plan ? { calculation_id: plan.calculationId } : {}) } },
    ...(launcher && !plan && Number.isSafeInteger(sessionId) && String(sessionId) === ids.process_id
      ? { owner_tty_interrupt: { tool: 'write_stdin', arguments: { session_id: sessionId, chars: '\u0003' } } } : {}),
  }
}
