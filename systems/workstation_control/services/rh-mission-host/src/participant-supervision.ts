import type { JsonObject } from './mission-bridge.js'
import { participantEffectiveInputOutcome, type ParticipantCommunications, type ParticipantTarget } from './participant-communications.js'

function object(value: unknown): JsonObject {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Missing committed supervision record')
  return value as JsonObject
}

function text(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) throw new Error('Incomplete committed supervision record')
  return value
}

/** Select from the actual committed family, not a preflight estimate or a later
 * census. The communication owner resolves addresses against current authority,
 * retains undelivered notices, and deduplicates the same original operation on
 * recovery. Only the receiving responsibility needs the full disposition.
 * Even the largest ordinary family costs one pass over the changed records. */
export async function deliverSupervision(operationId: string, changes: unknown[],
  communication: Pick<ParticipantCommunications, 'reportOwnerEvent'>): Promise<JsonObject[]> {
  const rows = changes.map(object)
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
  const summary = { kind: 'organization_owner_change', operation: 'transfer_supervision',
    original_operation_id: operationId, root_assignment: reference, previous_responsibility_id: source,
    responsibility_id: destination, holder_changed: false,
    meaning: 'Only supervision changed at this revision. Existing work, authorship and independent holds remain. Check current organization authority before acting.' }
  const targets: { target: ParticipantTarget; body: JsonObject }[] = [
    { target: { kind: 'responsibility', id: destination }, body: { ...summary,
      obligations: text(handoff.obligations), shared_work: text(handoff.shared_work), reason: text(handoff.reason) } },
    { target: { kind: 'responsibility', id: source }, body: summary },
  ]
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
      targets.push({ target: { kind: 'participant', id }, body: { ...summary, assignment_id: assignmentId } })
    }
  }
  if (!participants.has(text(assignment.current_holder_participant_id))) throw new Error('Missing transferred researcher')
  return Promise.all(targets.map(async ({ target, body }) => {
    const notice = await communication.reportOwnerEvent({ owner: 'mission_organization',
      operation_id: operationId + ':' + target.kind + ':' + target.id, target,
      body: JSON.stringify(body), references: [reference] })
    const delivery = notice.deliveries.at(-1)
    return { target, message_id: notice.message_id, owner_operation_id: operationId,
      delivery_id: delivery?.delivery_id ?? null, execution_id: delivery?.target.executionId ?? null,
      participant_id: delivery?.target.participantId ?? null, native_thread_id: delivery?.target.nativeThreadId ?? null,
      state: delivery && !notice.awaiting_current_recipient ? participantEffectiveInputOutcome(delivery).state : 'pending' }
  }))
}
