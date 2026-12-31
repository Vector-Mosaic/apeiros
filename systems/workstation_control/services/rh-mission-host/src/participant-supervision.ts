import { isDeepStrictEqual } from 'node:util'
import type { JsonObject, ParticipantBinding } from './mission-bridge.js'
import { participantEffectiveInputOutcome, type ParticipantCommunications, type ParticipantTarget } from './participant-communications.js'
import { role1ResponsibilityId } from './participant-state.js'

function object(value: unknown): JsonObject {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Missing committed supervision record')
  return value as JsonObject
}

function text(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) throw new Error('Incomplete committed supervision record')
  return value
}

type SupervisionOperation = 'transfer_supervision' | 'balance_supervision'
type Evidence = { request: unknown; result: unknown; operation?: string; binding?: ParticipantBinding | null }
type Notice = { target: ParticipantTarget; body: JsonObject; references: JsonObject[] }

function supervisionOperation(evidence: Evidence): SupervisionOperation {
  const { operation } = object(evidence.request)
  if ((operation !== 'transfer_supervision' && operation !== 'balance_supervision')
      || (evidence.operation !== undefined && evidence.operation !== operation)
      || (operation === 'balance_supervision') !== (evidence.binding === null)) {
    throw new Error('Invalid supervision operation or authority')
  }
  return operation
}

function positive(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) throw new Error('Invalid supervision revision')
  return value
}

function digest(value: unknown) {
  if (typeof value !== 'string' || !/^[0-9a-f]{64}$/.test(value)) throw new Error('Invalid supervision digest')
  return value
}

/** The Store emits a run of assignment writes then participant writes per
 * requested family. Bind both indexes to the exact writes, including retired
 * members. An operation ID alone does not identify which family moved a worker.
 * Used on the original delivery and independently on cold successor proof. */
export function committedSupervisionGroup(operationId: string, changes: unknown[], evidence: Evidence,
  mission?: string, issuer?: string) {
  const request = object(evidence.request), result = object(evidence.result)
  const automatic = supervisionOperation(evidence) === 'balance_supervision'
  const actor = automatic ? 'host' : evidence.binding?.participantId
  if (actor !== undefined) {
    if (issuer !== undefined && issuer !== actor) throw new Error('Inconsistent supervision issuer')
    issuer = text(actor)
  }
  const input = object(request.input)
  // A Host balance always uses the full receipt, even for a single family.
  // Both arrays must be omitted together or present and nonempty together.
  const single = automatic && !Object.hasOwn(input, 'additional_assignments') && !Object.hasOwn(result, 'additional_transfers')
  const { additional_assignments, source_responsibility_id, destination_responsibility_id,
    expected_source_revision, expected_source_payload_digest, expected_destination_revision,
    expected_destination_payload_digest, ...head } = input
  const { additional_transfers, ...first } = result
  const additional = single ? [] : additional_assignments, transfers = single ? [] : additional_transfers
  if (request.operation_id !== operationId || !Array.isArray(additional) || (!single && !additional.length)
      || !Array.isArray(transfers) || transfers.length !== additional.length) {
    throw new Error('Incomplete grouped supervision receipt')
  }
  const source = { id: text(source_responsibility_id), revision: positive(expected_source_revision),
    digest: digest(expected_source_payload_digest), executive: text(first.previous_executive_participant_id) }
  const destination = { id: text(destination_responsibility_id), revision: positive(expected_destination_revision),
    digest: digest(expected_destination_payload_digest), executive: text(first.executive_participant_id) }
  if (source.id === destination.id || source.executive === destination.executive) throw new Error('Invalid supervision route')
  const route = { operation_id: operationId, source_responsibility_id: source.id, destination_responsibility_id: destination.id,
    source_participant_id: source.executive, destination_participant_id: destination.executive }
  const seen = { assignment: new Set<string>(), participant: new Set<string>() }
  let position = 0
  function members(kind: keyof typeof seen, ids: unknown) {
    if (!Array.isArray(ids) || !ids.length) throw new Error('Missing supervision family index')
    const records = new Map<string, JsonObject>()
    for (const item of ids) {
      const id = text(item), row = object(changes[position++]), doc = object(row.document)
      mission ??= text(doc.mission_id)
      if (seen[kind].has(id) || row.record_kind !== kind || row.record_id !== id
          || doc.mission_id !== mission || doc.record_kind !== kind || doc.record_id !== id
          || doc.responsibility_id !== destination.id || positive(row.revision) < 2) {
        throw new Error('Supervision member does not match the committed family index')
      }
      digest(row.payload_digest)
      seen[kind].add(id)
      records.set(id, doc)
    }
    return records
  }
  const families = [head, ...additional].map((item, i) => {
    const selected = object(item), receipt = i === 0 ? first : object(transfers[i - 1])
    const id = text(selected.assignment_id), revision = positive(selected.expected_revision)
    const disposition = { obligations: text(selected.obligations), shared_work: text(selected.shared_work), reason: text(selected.reason) }
    const handoff = { ...route, assignment_revision: revision, assignment_payload_digest: digest(selected.expected_payload_digest),
      ...disposition }
    const { assignment_ids, participant_ids } = receipt
    if (!isDeepStrictEqual(selected, { assignment_id: id, expected_revision: revision,
      expected_payload_digest: handoff.assignment_payload_digest, ...disposition })
        || !isDeepStrictEqual(receipt, { assignment_id: id, assignment_ids, participant_ids,
          previous_responsibility_id: source.id, responsibility_id: destination.id,
          previous_executive_participant_id: source.executive, executive_participant_id: destination.executive,
          holder_changed: false, delivery: 'not_established', supervision: handoff })) {
      throw new Error('Supervision receipt differs from the requested transfer')
    }
    const start = position
    const assignments = members('assignment', assignment_ids), participants = members('participant', participant_ids)
    const root = object(assignments.get(id))
    issuer ??= text(root.last_direction_by)
    if (root.parent_assignment_id !== null || root.role !== 'researcher' || root.lifecycle !== 'active'
        || root.last_direction_by !== issuer || root.reason !== disposition.reason || !isDeepStrictEqual(root.supervision, handoff)) {
      throw new Error('Supervision request does not match the committed root')
    }
    // Walk outward from the selected root once. A cycle disconnected from it,
    // a second root, or a parent in a different transfer leaves an orphan.
    const children = new Map<string, string[]>()
    for (const [key, job] of assignments) {
      if (!['researcher', 'helper', 'advisory'].includes(text(job.role)) || job.formal_scope !== null
          || participants.get(text(job.current_holder_participant_id))?.assignment_id !== key) {
        throw new Error('Invalid supervision assignment or holder')
      }
      if (key === id) continue
      const parent = text(job.parent_assignment_id)
      const list = children.get(parent) ?? []
      list.push(key)
      children.set(parent, list)
    }
    const reachable = [id]
    for (const key of reachable) for (const child of children.get(key) ?? []) reachable.push(child)
    if (reachable.length !== assignments.size) throw new Error('Unproven supervision family ancestry')
    for (const [key, participant] of participants) {
      const job = assignments.get(text(participant.assignment_id))
      if (!job || participant.role !== job.role
          || participant.status !== (job.current_holder_participant_id === key ? 'active' : 'retired')) {
        throw new Error('Invalid supervision participant membership')
      }
    }
    const rows = changes.slice(start, position).map(object)
    if (rows.find(r => r.document === root)?.revision !== revision + 1) throw new Error('Supervision root revision mismatch')
    return { id, rows, assignments, participants, receipt, disposition }
  })
  if (position !== changes.length) throw new Error('Unindexed supervision changes')
  if (automatic && destination.id === role1ResponsibilityId(text(mission))) throw new Error('Host balance requires an investigation')
  return { source, destination, families }
}

/** Keep the original single-family notice serialization for durable replay. */
function familyNotices(operationId: string, rows: JsonObject[], operation: SupervisionOperation) {
  const roots = rows.filter(row => row.record_kind === 'assignment' && object(row.document).parent_assignment_id === null)
  if (roots.length !== 1) throw new Error('Supervision requires one committed root assignment')
  const row = roots[0]!
  const assignment = object(row.document), handoff = object(assignment.supervision)
  const source = text(handoff.source_responsibility_id), destination = text(handoff.destination_responsibility_id)
  if (handoff.operation_id !== operationId || source === destination || assignment.responsibility_id !== destination
      || assignment.role !== 'researcher' || assignment.lifecycle !== 'active'
      || !Number.isSafeInteger(row.revision) || row.revision !== Number(handoff.assignment_revision) + 1) {
    throw new Error('Supervision notice does not identify the committed assignment')
  }
  const reference = { owner: 'mission_organization', operation_id: operationId, kind: 'assignment',
    id: text(row.record_id), revision: row.revision, payload_digest: text(row.payload_digest) }
  const summary = { kind: 'organization_owner_change', operation,
    original_operation_id: operationId, root_assignment: reference, previous_responsibility_id: source,
    responsibility_id: destination, holder_changed: false,
    meaning: 'Only supervision changed at this revision. Existing work, authorship and independent holds remain. Check current organization authority before acting.' }
  const disposition = { obligations: text(handoff.obligations), shared_work: text(handoff.shared_work), reason: text(handoff.reason) }
  const targets: Notice[] = []
  const assignments = new Map(rows.filter(r => r.record_kind === 'assignment').map(r =>
    [text(r.record_id), object(r.document)] as const))
  const participants = new Set<string>()
  for (const member of rows) {
    if (member.record_kind !== 'participant') continue
    const participant = object(member.document)
    if (participant.status !== 'active') continue
    const id = text(member.record_id), assignmentId = text(participant.assignment_id)
    const own = assignments.get(assignmentId)
    if (!own || own.current_holder_participant_id !== id || participant.responsibility_id !== destination
        || own.responsibility_id !== destination || participants.has(id)) {
      throw new Error('Supervision notice does not bind the assignment holder')
    }
    participants.add(id)
    if (own.lifecycle === 'active') {
      targets.push({ target: { kind: 'participant', id }, body: { ...summary, assignment_id: assignmentId }, references: [reference] })
    }
  }
  if (!participants.has(text(assignment.current_holder_participant_id))) throw new Error('Missing transferred researcher')
  return { summary, reference, disposition, targets }
}

/** Validate all families before any communication. Each supervisor receives
 * one notice with ordered, inspectable references. Automatic placement is
 * metadata for the active holders, available in their own mail alongside
 * current Core authority. A change of supervisor neither steers the
 * researcher's ongoing work nor creates a second continuation. Manual
 * transfers retain direct input. Preserve the original payload on replay. */
export async function deliverSupervision(operationId: string, changes: unknown[],
  communication: Pick<ParticipantCommunications, 'reportOwnerEvent'>, evidence?: Evidence, mission?: string): Promise<JsonObject[]> {
  const operation = evidence ? supervisionOperation(evidence) : 'transfer_supervision'
  const grouped = evidence && (Object.hasOwn(object(evidence.result), 'additional_transfers')
    || Object.hasOwn(object(object(evidence.request).input), 'additional_assignments'))
  const families = evidence && (grouped || operation === 'balance_supervision')
    ? committedSupervisionGroup(operationId, changes, evidence, mission).families.map(f => familyNotices(operationId, f.rows, operation))
    : [familyNotices(operationId, changes.map(object), operation)]
  const { summary, disposition } = families[0]!
  const references = families.map(f => f.reference)
  const executiveBody = (receiving: boolean) => {
    if (!grouped) return receiving ? { ...summary, ...disposition } : summary
    const { root_assignment, ...common } = summary
    return { ...common, transfers: families.map(f => ({ assignment_id: f.reference.id, ...(receiving ? f.disposition : {}) })) }
  }
  const targets: Notice[] = [
    { target: { kind: 'responsibility', id: summary.responsibility_id }, body: executiveBody(true), references },
    { target: { kind: 'responsibility', id: summary.previous_responsibility_id }, body: executiveBody(false), references },
    ...families.flatMap(f => f.targets),
  ]
  return Promise.all(targets.map(async ({ target, body, references }) => {
    const passive = operation === 'balance_supervision' && target.kind === 'participant'
    const notice = await communication.reportOwnerEvent({ owner: 'mission_organization',
      operation_id: operationId + ':' + target.kind + ':' + target.id, target,
      body: JSON.stringify(body), references }, passive ? 'report' : 'next_input')
    const delivery = notice.deliveries.at(-1)
    const state = delivery && !notice.awaiting_current_recipient ? participantEffectiveInputOutcome(delivery).state
      : notice.attention === 'report' && !delivery && !notice.awaiting_current_recipient ? 'recorded_report' : 'pending'
    return { target, message_id: notice.message_id, owner_operation_id: operationId,
      delivery_id: delivery?.delivery_id ?? null, execution_id: delivery?.target.executionId ?? null,
      participant_id: delivery?.target.participantId ?? null, native_thread_id: delivery?.target.nativeThreadId ?? null,
      state }
  }))
}
