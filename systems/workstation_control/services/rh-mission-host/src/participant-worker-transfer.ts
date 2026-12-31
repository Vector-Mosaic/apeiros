import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import type { JsonObject, ParticipantMissionOwnerBridge } from './mission-bridge.js'
import type { ParticipantDirectionRecord } from './participant-directions.js'
import { helperRecoveryText, type InterruptedHelper } from './participant-helper-recovery.js'
import type { ParticipantOperationState } from './participant-results.js'
import { helperRecoveryDeliveryId } from './participant-runtime-policy.js'
import { committedSupervisionGroup } from './participant-supervision.js'
import type { ParticipantClosedNativeCustody, ParticipantExecutionRecord, ParticipantParkedHelpers } from './participant-state.js'

type Read = Pick<ParticipantMissionOwnerBridge, 'readOrganization'>
type ReadDirection = (operationId: string) => Promise<ParticipantDirectionRecord | null>
type Original = Pick<ParticipantExecutionRecord, 'executionId' | 'participantId' | 'role' | 'assignmentId'
  | 'responsibilityId' | 'nativeThreadId' | 'launchId' | 'transferOperationId' | 'transferResponsibilityId'>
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

type Row = NonNullable<ReturnType<typeof exactRow>>

/** Match the stored direction to Core's authenticated operation, then select
 * by the proven root and both exact participants. Never assume the requested
 * successor is in the first family or accept mere co-occurrence in a commit. */
async function directedFamily(owner: Read, mission: string, readDirection: ReadDirection | undefined,
  operation: string, actor: JsonObject | null, receipt: JsonObject, root: string, assignment: string,
  retired: string, successor: string): Promise<JsonObject | null> {
  if (!readDirection || !Array.isArray(receipt.changes)) return null
  const direction = await readDirection(operation).catch(() => null)
  const committed = direction?.original_result
  const expected = actor === null ? 'balance_supervision' : 'transfer_supervision'
  if (!direction || direction.mission_id !== mission || direction.operation_id !== operation
      || direction.state !== 'applied' || !direction.settled_at || !Number.isFinite(Date.parse(direction.settled_at))
      || direction.request.operation !== expected
      || !isDeepStrictEqual(actor, direction.binding === null ? null : { participant_id: direction.binding.participantId,
        native_thread_id: direction.binding.nativeThreadId, execution_id: direction.binding.executionId })
      || committed?.status !== 'completed' || committed.operation_id !== operation
      || committed.operation !== expected || !isDeepStrictEqual(committed.result, receipt.result)
      || !isDeepStrictEqual(committed.changes, receipt.changes)) return null
  let group: ReturnType<typeof committedSupervisionGroup>
  try {
    group = committedSupervisionGroup(operation, receipt.changes,
      { request: direction.request, result: receipt.result, binding: direction.binding }, mission)
  } catch { return null }
  const family = group.families.find(f => f.id === root)
  if (!family || family.assignments.get(assignment)?.current_holder_participant_id !== successor
      || family.participants.get(retired)?.assignment_id !== assignment
      || family.participants.get(successor)?.assignment_id !== assignment) return null
  // The responsibility pins are shared request fields, absent from the
  // assignment handoff. Check their historical revisions, never later heads.
  const verified = await Promise.all([group.source, group.destination].map(async pin => {
    const page = await owner.readOrganization({ mode: 'read', kind: 'responsibility', id: pin.id, revision: pin.revision })
    const row = exactRow(page.records, mission, 'responsibility', pin.id)
    return page.mission_id === mission && page.state === 'present' && row?.revision === pin.revision
      && row.digest === pin.digest && row.doc.lifecycle === 'active' && row.doc.current_holder_participant_id === pin.executive
      && (actor !== null || pin !== group.destination || row.doc.role === 'investigation')
  }))
  return verified.every(Boolean) ? family.receipt : null
}

/** A legitimate regrouping can follow a verified replacement
 * while the guest still awaits that successor's first ordinary reply. Walk
 * back only consecutive, authenticated supervision operations. Every other
 * edit, a missing receipt, a new appointment or a different original
 * executive invalidates this automatic route just as before. */
async function supervisionOnly(owner: Read, mission: string, scope: unknown[], transfer: Row, latest: Row,
  replacementCommit: number, retired: string, successor: string,
  readDirection?: ReadDirection): Promise<JsonObject | false> {
  const id = transfer.doc.record_id, original = transfer.doc.responsibility_id
  if (!text(id) || !text(original) || latest.revision <= transfer.revision) return false
  const roots = scope.filter(v => record(v) && v.record_kind === 'assignment' && record(v.document)
    && v.document.parent_assignment_id === null)
  if (roots.length !== 1 || !record(roots[0]) || !text(roots[0].record_id)) return false
  const rootId = roots[0].record_id
  const first = exactRow(roots, mission, 'assignment', rootId)
  if (!first || !record(first.doc.supervision) || !text(latest.doc.responsibility_id)
      || !text(first.doc.supervision.destination_participant_id)
      || exactRow(scope, mission, 'responsibility', latest.doc.responsibility_id)?.doc.current_holder_participant_id
        !== first.doc.supervision.destination_participant_id) return false
  async function earlier(key: string, revision: number) {
    if (key === id && revision === transfer.revision) return transfer
    const page = await owner.readOrganization({ mode: 'read', kind: 'assignment', id: key, revision })
    if (page.mission_id !== mission || page.state !== 'present') return
    const row = exactRow(page.records, mission, 'assignment', key)
    if (row?.revision === revision) return row
  }
  let root = first, child = latest, ceiling = Infinity
  let originalExecutive: string | undefined
  while (child.revision > transfer.revision) {
    const handoff = root.doc.supervision
    if (!record(handoff) || !text(handoff.operation_id) || !text(handoff.source_responsibility_id)
        || !text(handoff.source_participant_id)
        || handoff.source_responsibility_id === handoff.destination_responsibility_id
        || handoff.destination_responsibility_id !== root.doc.responsibility_id
        || root.doc.responsibility_id !== child.doc.responsibility_id
        || root.revision < 2 || handoff.assignment_revision !== root.revision - 1) return false
    const effect = await owner.readOrganization({ mode: 'original_operation', id: handoff.operation_id })
    const command = effect.original_command_result
    const actor = effect.original_binding
    if (actor !== null && (!record(actor) || !text(actor.participant_id))) return false
    const issuer = actor === null ? 'host' : actor.participant_id
    if (effect.state !== 'organization_operation_recorded' || effect.mission_id !== mission
        || effect.operation_id !== handoff.operation_id || !positive(effect.project_commit)
        || effect.project_commit <= replacementCommit || effect.project_commit >= ceiling
        || issuer !== root.doc.last_direction_by
        || !record(command) || command.project_commit !== effect.project_commit
        || !record(command.result) || !record(command.result.organization)) return false
    const receipt = command.result.organization
    if (receipt.mission_id !== mission || !isDeepStrictEqual(receipt.binding, actor)
        || !record(receipt.result) || !Array.isArray(receipt.changes)) return false
    const grouped = Object.hasOwn(receipt.result, 'additional_transfers') || receipt.changes.some(row => record(row)
      && row.record_kind === 'assignment' && record(row.document) && row.document.parent_assignment_id === null
      && row.record_id !== rootId)
    // Null alone is not authority. Require the exact applied private Host
    // direction for every balance, including the single-family case.
    const result: JsonObject | null = grouped || actor === null
      ? await directedFamily(owner, mission, readDirection, handoff.operation_id, actor,
        receipt, rootId, id, retired, successor)
      : receipt.result
    if (!result || result.holder_changed !== false || result.assignment_id !== rootId
        || result.previous_responsibility_id !== handoff.source_responsibility_id
        || result.responsibility_id !== handoff.destination_responsibility_id
        || !isDeepStrictEqual(result.supervision, handoff)
        || !isDeepStrictEqual(exactRow(receipt.changes, mission, 'assignment', rootId), root)
        || !isDeepStrictEqual(exactRow(receipt.changes, mission, 'assignment', id), child)) return false
    const before = await earlier(rootId, root.revision - 1)
    const prior = id === rootId ? before : await earlier(id, child.revision - 1)
    if (!before || !prior || before.digest !== handoff.assignment_payload_digest
        || before.doc.responsibility_id !== handoff.source_responsibility_id
        || prior.doc.responsibility_id !== handoff.source_responsibility_id
        || !isDeepStrictEqual(root.doc, { ...before.doc, responsibility_id: handoff.destination_responsibility_id,
          last_direction_by: issuer, reason: handoff.reason, supervision: handoff })
        || (id !== rootId && !isDeepStrictEqual(child.doc, { ...prior.doc, responsibility_id: handoff.destination_responsibility_id }))) return false
    root = before
    child = prior
    ceiling = effect.project_commit
    originalExecutive = handoff.source_participant_id
  }
  if (!isDeepStrictEqual(child, transfer)) return false
  const source = await owner.readOrganization({ mode: 'read', kind: 'responsibility', id: original })
  const executive = exactRow(source.records, mission, 'responsibility', original)?.doc
  if (source.state !== 'present' || source.mission_id !== mission || executive?.lifecycle !== 'active'
      || executive.current_holder_participant_id !== originalExecutive) return false
  return executive
}

/** Link authenticated Core history, actual direction settlement and current authority.
 * A preparation, a replacement with a similar name, or an arbitrary later holder
 * cannot close a handoff. Only the guest can establish release and a later reply. */
export async function readVerifiedWorkerTransfer(mission: string, owner: Read,
  direction: ParticipantDirectionRecord, old: Original, readDirection?: ReadDirection) {
  const { operation_id: op, request, binding, original_result: committed, settled_at: applied } = direction
  const a = old.assignmentId, r = old.transferResponsibilityId ?? old.responsibilityId, input = request.input
  const current = input.successor_participant_id
  if (!binding || direction.mission_id !== mission || direction.state !== 'applied' || !applied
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
      || start?.purpose !== 'succession' || start.target_kind !== 'assignment' || start.target_id !== a
      || start.state !== 'materialized' || start.participant_id !== current
      || start.execution_id !== enter.execution_id || start.native_thread_id !== enter.native_thread_id) return null

  const authority = await owner.readOrganization({ mode: 'execution_authority', id: current })
  const scope = authority.records
  if (authority.mission_id !== mission || !Array.isArray(scope) || scope.some(row => !record(row)
      || !record(row.document) || (row.record_kind !== 'participant' && row.document.lifecycle !== 'active'))) return null
  const holder = exactRow(scope, mission, 'participant', current)?.doc
  const assigned = exactRow(scope, mission, 'assignment', a)
  if (!assigned || assigned.doc.role !== 'researcher' || assigned.doc.current_holder_participant_id !== current
      || assigned.doc.holder_generation !== result.holder_generation
      || !isDeepStrictEqual(holder, { ...enter, execution_state: 'running', responsibility_id: assigned.doc.responsibility_id })
      || !isDeepStrictEqual(end, { ...exit, execution_state: 'stopped', responsibility_id: assigned.doc.responsibility_id })) return null
  const office = assigned.revision === transfer.revision
    ? isDeepStrictEqual(assigned, transfer) && exactRow(scope, mission, 'responsibility', r)?.doc
    : await supervisionOnly(owner, mission, scope, transfer, assigned, original.project_commit,
      old.participantId, current, readDirection)
  if (!office || !text(office.current_holder_participant_id)) return null
  // The authenticated issuer can be Role1 while this assignment stays
  // under its own executive. Preserve exact historical same-office receipts.
  const supervisor = office.current_holder_participant_id
  if (supervisor !== binding.participantId) {
    const role1 = exactRow(scope, mission, 'responsibility', `${mission}.role1`)?.doc
    if (office.role !== 'investigation' || office.parent_responsibility_id !== `${mission}.role1`
        || role1?.role !== 'role1' || role1.parent_responsibility_id !== null
        || role1.current_holder_participant_id !== binding.participantId) return null
  }
  return { operation_id: op, project_commit: original.project_commit, applied_at: applied,
    executive_participant_id: binding.participantId, assignment_id: a, responsibility_id: r,
    ...(supervisor === binding.participantId ? {} : { supervising_executive_participant_id: supervisor }),
    previous_holder_participant_id: old.participantId, current_holder_participant_id: current,
    previous_generation: prior.doc.holder_generation, holder_generation: result.holder_generation,
    previous_execution_id: old.executionId, current_execution_id: enter.execution_id,
    current_launch_id: enter.launch_id, current_native_thread_id: enter.native_thread_id }
}
