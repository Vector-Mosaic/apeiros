import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import type { JsonObject, ParticipantMissionOwnerBridge } from './mission-bridge.js'
import type { ParticipantDirectionRecord } from './participant-directions.js'
import { helperRecoveryText, type InterruptedHelper } from './participant-helper-recovery.js'
import type { ParticipantOperationState } from './participant-results.js'
import { helperRecoveryDeliveryId } from './participant-runtime-policy.js'
import type { ParticipantClosedNativeCustody, ParticipantExecutionRecord, ParticipantParkedHelpers } from './participant-state.js'

type Read = Pick<ParticipantMissionOwnerBridge, 'readOrganization'>
type Original = Pick<ParticipantExecutionRecord, 'executionId' | 'participantId' | 'role' | 'assignmentId'
  | 'responsibilityId' | 'nativeThreadId' | 'launchId' | 'transferOperationId'>
const record = (value: unknown): value is JsonObject => !!value && typeof value === 'object' && !Array.isArray(value)
const text = (v: unknown): v is string => typeof v === 'string' && !!v && v === v.trim()
const positive = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v > 0

type RetiredFamily = Pick<ParticipantExecutionRecord, 'executionId' | 'participantId' | 'nativeThreadId' | 'nativeCustodyId'
  | 'closedNativeCustodies' | 'closedNativeCustodyRecovery' | 'nativeHelpers' | 'lastNativeState' | 'parkedHelperTurns'>
const count = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0
const empty = (v: unknown) => Array.isArray(v) && !v.length

function closedPair(closed: Record<string, ParticipantClosedNativeCustody>, execution: string, thread: string,
  before: string, after: string) {
  const prior = closed[before], current = closed[after]
  const matches = (item: ParticipantClosedNativeCustody, id: string) => item?.custodyId === id
    && item.executionId === execution && item.nativeThreadId === thread && count(item.finalCommandSequence)
    && item.lostSession === undefined && item.unsubmittedInitialTurnSha256 === undefined
  if (!matches(prior, before) || !matches(current, after) || !(Date.parse(prior.closedAt) < Date.parse(current.closedAt))
      || Object.values(closed).some(other => other !== prior && other !== current
        && Date.parse(other.closedAt) >= Date.parse(prior.closedAt))) return null
  return { prior, current }
}

function retiredControl(value: unknown, closed: ParticipantClosedNativeCustody) {
  if (!record(value) || value.threadId !== closed.nativeThreadId || value.executionId !== closed.executionId
      || value.lifecycle !== 'retired' || value.freshness !== 'fresh'
      || (value.commandCoverage !== 'connection_lifetime' && value.commandCoverage !== 'closed_custody')
      || value.activeTurnId !== null || !empty(value.readErrors) || !empty(value.uncertainInputs)
      || value.pendingOwnerOperations !== 0 || !record(value.control)) return null
  const c = value.control
  return c.executionId === closed.executionId && c.custodyId === closed.custodyId && c.held === true
    && c.commandSequence === closed.finalCommandSequence && !c.unsupportedReason
    && c.activeInference === 0 && c.waitingInference === 0 && c.activeOwnerOperations === 0 && c.admittedTools === 0
    && empty(c.unresolvedCodeModeExecutions) ? c : null
}

/** Only the parked family and its immediate recovered incarnation may account
 * for this notice. A parked helper closed with the root. A recovered helper
 * can have its own earlier retirement, before its recovered parent closed. */
function interruptedFamily(old: RetiredFamily, parked: ParticipantParkedHelpers) {
  const root = old.nativeThreadId, current = old.nativeCustodyId, prior = parked.rootCustodyId
  const state = old.lastNativeState
  if (!root || !current || !parked.turns.length || old.parkedHelperTurns || old.closedNativeCustodyRecovery?.[prior]
      || old.closedNativeCustodyRecovery?.[current] || state?.state !== 'retired' || !record(state.participant)) return false
  const pair = closedPair(old.closedNativeCustodies, old.executionId, root, prior, current)
  if (!pair) return false
  const c = retiredControl(state.participant, pair.current)
  const helpers = state.participant.internalHelpers
  if (c?.helpersCoverage !== 'current_family_incarnation' || !Array.isArray(c.helperMembers) || !Array.isArray(helpers)) return false
  const children = new Map(helpers.filter(record).map(h => [h.threadId, h]))
  const members = new Map(c.helperMembers.filter(record).map(m => [m.threadId, m]))
  if (children.size !== helpers.length || members.size !== c.helperMembers.length) return false
  for (const { threadId, custodyId, turnId } of parked.turns) {
    const retained = old.nativeHelpers?.[threadId], child = children.get(threadId), member = members.get(threadId)
    if (retained?.parentThreadId !== root || retained.nativeThreadId !== threadId || threadId === root
        || member?.parentThreadId !== root || member.custodyId !== retained.nativeCustodyId || member.closed !== true
        || child?.internalHelperParentThreadId !== root || child.internalHelperClosed !== true
        || !record(child.latestTurn) || child.latestTurn.id !== turnId || child.latestTurn.status !== 'interrupted') return false
    const sessions = closedPair(retained.closedNativeCustodies, old.executionId, threadId, custodyId, retained.nativeCustodyId)
    if (!sessions || sessions.prior.closedAt !== pair.prior.closedAt || Date.parse(sessions.current.closedAt) > Date.parse(pair.current.closedAt)
        || (member.finalCommandSequence !== undefined && member.finalCommandSequence !== sessions.current.finalCommandSequence)
        || !retiredControl(child, sessions.current)) return false
  }
  return true
}

/** PREPARE is an authenticated original operation, not an append receipt.
 * The guest separately proves delivery in native history at this exact locator. */
export async function readVerifiedHelperRecovery(old: RetiredFamily, parked: ParticipantParkedHelpers,
  readOriginal: (deliveryId: string) => Promise<ParticipantOperationState | null>) {
  if (!old.nativeThreadId || !interruptedFamily(old, parked)) return null
  const owner = { participantId: old.participantId, executionId: old.executionId, nativeThreadId: old.nativeThreadId }
  const deliveryId = helperRecoveryDeliveryId(owner, parked.rootCustodyId)
  const original = await readOriginal(deliveryId)
  if (original?.state !== 'completed' || original.success !== true || original.nativeSource !== undefined
      || original.operationId !== deliveryId || !isDeepStrictEqual(original.binding, owner)
      || !record(original.request) || !text(original.request.text)
      || original.response?.kind !== 'helper_recovery_prepared' || !record(original.response.locator)) return null
  const locator = original.response.locator
  if (Object.keys(original.response).length !== 2 || Object.keys(locator).length !== 9 || locator.version !== 1
      || locator.deliveryId !== deliveryId || locator.threadId !== owner.nativeThreadId || locator.executionId !== owner.executionId
      || locator.custodyId !== old.nativeCustodyId || !count(locator.byteOffset) || !count(locator.nextOrdinal)
      || !text(locator.sourceName) || /[/\\\0]/.test(locator.sourceName) || ['.', '..'].includes(locator.sourceName)
      || !text(locator.nativeItemId)
      || !/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(locator.nativeItemId)) return null

  // Operational state omits agent paths. Only borrow them from the original
  // authenticated request, then compare the entire rendered notice byte for byte.
  const body = original.request.text
  let payload: unknown
  try { payload = JSON.parse(body.split('\n', 2)[1]!) } catch { return null }
  if (!record(payload) || !Array.isArray(payload.interrupted_helpers) || payload.interrupted_helpers.length !== parked.turns.length) return null
  const turns: InterruptedHelper[] = []
  for (const [i, turn] of parked.turns.entries()) {
    const item = payload.interrupted_helpers[i]
    if (!record(item) || (item.agent_path !== undefined && !text(item.agent_path))) return null
    turns.push({ thread_id: turn.threadId, turn_id: turn.turnId, ...(item.agent_path ? { agent_path: item.agent_path } : {}) })
  }
  if (!isDeepStrictEqual(original.request, { operation: 'prepare_helper_recovery_input', deliveryId,
    text: helperRecoveryText(owner.nativeThreadId, turns) })) return null
  return { locator, text_sha256: createHash('sha256').update(body).digest('hex') }
}

function exactRow(rows: unknown, mission: string, kind: string, id: string) {
  if (!Array.isArray(rows)) return
  const matches = rows.filter(v => record(v) && v.record_kind === kind && v.record_id === id)
  const row: unknown = matches[0]
  if (matches.length !== 1 || !record(row) || !positive(row.revision) || !text(row.payload_digest)
      || !record(row.document) || row.document.record_kind !== kind || row.document.record_id !== id
      || row.document.mission_id !== mission) return
  return { revision: row.revision, digest: row.payload_digest, doc: row.document }
}

/** Link authenticated Core history, actual direction settlement and current authority.
 * A preparation, a replacement with a similar name, or an arbitrary later holder
 * cannot close a handoff. Only the guest can establish release and a later reply. */
export async function readVerifiedWorkerTransfer(mission: string, owner: Read,
  direction: ParticipantDirectionRecord, old: Original) {
  const { operation_id: op, request, binding, original_result: committed, settled_at: applied } = direction
  const a = old.assignmentId, r = old.responsibilityId, input = request.input
  const current = input.successor_participant_id
  if (direction.mission_id !== mission || direction.state !== 'applied' || !applied
      || !Number.isFinite(Date.parse(applied)) || op !== old.transferOperationId || request.operation_id !== op
      || request.operation !== 'transfer_responsibility' || old.role !== 'researcher'
      || !a || !old.nativeThreadId || input.target_kind !== 'assignment' || input.target_id !== a
      || input.expected_holder_participant_id !== old.participantId || !positive(input.expected_revision)
      || !text(current) || current === old.participantId || committed?.status !== 'completed'
      || committed.operation_id !== op || committed.operation !== request.operation) return null

  const original = await owner.readOrganization({ mode: 'original_operation', id: op })
  const actor = { participant_id: binding.participantId, native_thread_id: binding.nativeThreadId,
    execution_id: binding.executionId }
  const command = original.original_command_result
  if (original.state !== 'organization_operation_recorded' || original.mission_id !== mission
      || original.operation_id !== op || !positive(original.project_commit)
      || !isDeepStrictEqual(original.original_binding, actor)
      || !record(command) || command.project_commit !== original.project_commit
      || !record(command.result) || !record(command.result.organization)) return null
  const receipt = command.result.organization
  const result = receipt.result
  const changes = receipt.changes
  if (receipt.mission_id !== mission || !isDeepStrictEqual(receipt.binding, actor)
      || !isDeepStrictEqual(committed.result, result) || !isDeepStrictEqual(committed.changes, changes)
      || !record(result) || result.target_kind !== 'assignment' || result.target_id !== a
      || result.previous_holder_participant_id !== old.participantId || result.current_holder_participant_id !== current
      || result.assignments_reissued !== false || !positive(result.holder_generation)
      || !Array.isArray(changes) || changes.length !== 3) return null
  const transfer = exactRow(changes, mission, 'assignment', a)
  const exit = exactRow(changes, mission, 'participant', old.participantId)?.doc
  const enter = exactRow(changes, mission, 'participant', current)?.doc
  if (!transfer || transfer.revision !== input.expected_revision + 1
      || transfer.doc.current_holder_participant_id !== current || transfer.doc.holder_generation !== result.holder_generation
      || transfer.doc.responsibility_id !== r || transfer.doc.role !== 'researcher' || transfer.doc.lifecycle !== 'active'
      || exit?.status !== 'retired' || exit.execution_id !== old.executionId || exit.native_thread_id !== old.nativeThreadId
      || exit.launch_id !== old.launchId || enter?.status !== 'active'
      || ![enter, exit].every(x => x.assignment_id === a && x.responsibility_id === r && x.role === 'researcher')
      || !text(enter.launch_id) || enter.launch_id === old.launchId
      || !text(enter.execution_id) || enter.execution_id === old.executionId
      || !text(enter.native_thread_id) || enter.native_thread_id === old.nativeThreadId) return null

  const appliedTo = direction.application?.dispositions
  if (!Array.isArray(appliedTo)) return null
  const was = appliedTo.filter(v => record(v) && v.execution_id === old.executionId)
  const now = appliedTo.filter(v => record(v) && v.execution_id === enter.execution_id)
  if (was.length !== 1 || now.length !== 1 || was[0].disposition !== 'stop' || now[0].disposition !== 'continue'
      || now[0].arrival?.state !== 'accepted') return null

  // A new assignment with a reused name, an unrelated launch or a later
  // generation is insufficient. Read the immutable prior revision and
  // current materialization, then take one current read of both ancestries.
  const [before, retired, launch] = await Promise.all([
    owner.readOrganization({ mode: 'read', kind: 'assignment', id: a, revision: input.expected_revision }),
    owner.readOrganization({ mode: 'read', kind: 'participant', id: old.participantId }),
    owner.readOrganization({ mode: 'read', kind: 'launch', id: enter.launch_id }),
  ])
  if ([before, retired, launch].some(page => page.mission_id !== mission || page.state !== 'present')) return null
  const prior = exactRow(before.records, mission, 'assignment', a)
  const end = exactRow(retired.records, mission, 'participant', old.participantId)?.doc
  const start = exactRow(launch.records, mission, 'launch', enter.launch_id)?.doc
  if (!prior || prior.revision !== input.expected_revision || prior.digest !== input.expected_payload_digest
      || !positive(prior.doc.holder_generation) || prior.doc.holder_generation + 1 !== result.holder_generation
      || prior.doc.current_holder_participant_id !== old.participantId
      || !isDeepStrictEqual({ ...prior.doc, current_holder_participant_id: current,
        holder_generation: result.holder_generation }, transfer.doc)
      || !isDeepStrictEqual(end, { ...exit, execution_state: 'stopped' })
      || start?.purpose !== 'succession' || start.target_kind !== 'assignment' || start.target_id !== a
      || start.state !== 'materialized' || start.participant_id !== current
      || start.execution_id !== enter.execution_id || start.native_thread_id !== enter.native_thread_id) return null

  const authority = await owner.readOrganization({ mode: 'execution_authority', id: current })
  const scope = authority.records
  if (authority.mission_id !== mission || !Array.isArray(scope) || scope.some(row => !record(row)
      || !record(row.document) || (row.record_kind !== 'participant' && row.document.lifecycle !== 'active'))) return null
  const holder = exactRow(scope, mission, 'participant', current)?.doc
  const assigned = exactRow(scope, mission, 'assignment', a)
  const executive = exactRow(scope, mission, 'responsibility', r)?.doc
  if (!isDeepStrictEqual(holder, { ...enter, execution_state: 'running' })
      || !assigned || assigned.revision !== transfer.revision || assigned.digest !== transfer.digest
      || !isDeepStrictEqual(assigned.doc, transfer.doc) || assigned.doc.role !== 'researcher'
      || assigned.doc.responsibility_id !== r || assigned.doc.current_holder_participant_id !== current
      || assigned.doc.holder_generation !== result.holder_generation
      || executive?.current_holder_participant_id !== binding.participantId) return null
  return { operation_id: op, project_commit: original.project_commit, applied_at: applied,
    executive_participant_id: binding.participantId, assignment_id: a, responsibility_id: r,
    previous_holder_participant_id: old.participantId, current_holder_participant_id: current,
    previous_generation: prior.doc.holder_generation, holder_generation: result.holder_generation,
    previous_execution_id: old.executionId, current_execution_id: enter.execution_id,
    current_launch_id: enter.launch_id, current_native_thread_id: enter.native_thread_id }
}
