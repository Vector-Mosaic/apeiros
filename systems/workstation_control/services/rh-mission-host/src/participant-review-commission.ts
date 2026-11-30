import type { JsonObject, OrganizationOperationRequest, ParticipantBinding } from './mission-bridge.js'
import type { ParticipantDirectionCustody } from './participant-directions.js'
import type { ParticipantOperationCustody } from './participant-results.js'

export const commissionReviewOperation = 'commission_intermediate_review'
export const commissionReviewGuide = {
  operation: commissionReviewOperation,
  inputs: {
    case: 'The same candidate_ref and intermediate proposal as rh_mission_admission_open.',
    reviewer: 'The assignment_id, responsibility_id, parent_assignment_id, instructions, participant_id, launch_id and boolean routine_succession from assign_work, plus context with its id, revision and payload_sha256. The Host supplies the admission_reviewer role and exact Case target.',
  },
  recovery: 'Repeat the identical commission after an interrupted reply. Keep the Assignment and participant IDs. An opened Case can also be used separately in assign_work. A separate formal grant remains necessary for the reviewer.',
}

function fields(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function exact(value: unknown, keys: string[]): value is JsonObject {
  return fields(value) && Object.keys(value).length === keys.length && keys.every(k => Object.hasOwn(value, k))
}

function nonempty(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0
}

function reference(value: unknown): value is { id: string; revision: number; payload_sha256: string } {
  return exact(value, ['id', 'revision', 'payload_sha256']) && nonempty(value.id) && Number.isSafeInteger(value.revision)
    && Number(value.revision) > 0 && typeof value.payload_sha256 === 'string' && /^[0-9a-f]{64}$/.test(value.payload_sha256)
}

const reviewerStrings = ['assignment_id', 'responsibility_id', 'instructions', 'participant_id', 'launch_id']
function validReviewer(value: unknown): value is JsonObject & {assignment_id: string} {
  return exact(value, [...reviewerStrings, 'parent_assignment_id', 'routine_succession', 'context'])
    && reviewerStrings.every(k => nonempty(value[k])) && (value.parent_assignment_id === null || nonempty(value.parent_assignment_id))
    && typeof value.routine_succession === 'boolean' && reference(value.context) && value.context.id.startsWith('context:')
}

function recoveredOpening(original: JsonObject, binding: ParticipantBinding, operationId: string, missionId: string): JsonObject | null {
  if (original.mission_id !== missionId || original.operation_id !== operationId) throw new Error('Mismatched original Case operation')
  if (original.state === 'no_committed_effects') return null
  const actor = original.original_binding
  if (original.state !== 'effects_recorded' || original.operation !== 'open_commissioned_intermediate_case' || !fields(actor)
      || actor.participant_id !== binding.participantId || actor.execution_id !== binding.executionId || actor.native_thread_id !== binding.nativeThreadId
      || !Array.isArray(original.effects) || original.effects.length !== 1) throw new Error('Original Case operation is unresolved')
  const effect = original.effects[0]?.participant_operation
  const refs = Array.isArray(effect?.owner_references) ? effect.owner_references.filter((row: JsonObject) =>
    row.kind === 'evidence' && typeof row.identity === 'string' && row.identity.startsWith('evidence:intermediate-admission-case:')) : []
  if (refs.length !== 1) throw new Error('Original Case operation lacks one exact Case reference')
  const ref = { id: 'evidence:' + refs[0].identity, revision: refs[0].revision, payload_sha256: refs[0].payload_sha256 }
  if (!reference(ref)) throw new Error('Recovered Case reference is invalid')
  return { status: 'opened', case_ref: ref, recovered_from_operation: operationId }
}

interface CommissionOwners {
  missionId: string
  operationId: (scope: string, component: string) => string
  operations: Pick<ParticipantOperationCustody, 'begin' | 'complete'>
  directions: Pick<ParticipantDirectionCustody, 'read'>
  open: (input: JsonObject, operationId: string) => Promise<JsonObject>
  readOriginal: (operationId: string) => Promise<JsonObject>
  assign: (request: OrganizationOperationRequest) => Promise<JsonObject>
  describeError: (error: unknown) => JsonObject
}

export class ParticipantReviewCommission {
  private readonly pending = new Map<string, Promise<JsonObject>>()

  async run(input: JsonObject, binding: ParticipantBinding, owners: CommissionOwners): Promise<JsonObject> {
    if (!exact(input, ['case', 'reviewer']) || !exact(input.case, ['candidate_ref', 'intermediate']) || !fields(input.case.intermediate)
        || !validReviewer(input.reviewer)) return { status: 'rejected', error: { code: 'review_commission_invalid', outcome: 'not_executed' }, guide: commissionReviewGuide }
    const caseId = owners.operationId(binding.executionId, 'commission-intermediate-review:' + input.reviewer.assignment_id)
    // Bind this selected assignment ID to the whole request before either effect, including across fresh native call IDs.
    const admitted = await owners.operations.begin(caseId, binding, input)
    const active = this.pending.get(caseId)
    if (active) return active
    const sequence = this.perform(input.case, input.reviewer, binding, owners, caseId, admitted, input)
    this.pending.set(caseId, sequence)
    try { return await sequence } finally { this.pending.delete(caseId) }
  }

  private async perform(proposal: JsonObject, reviewer: JsonObject, binding: ParticipantBinding, owners: CommissionOwners,
    caseId: string, admitted: Awaited<ReturnType<ParticipantOperationCustody['begin']>>, input: JsonObject): Promise<JsonObject> {
    let opened = admitted.state === 'completed' ? admitted.response : undefined
    if (!opened) {
      try {
        if (admitted.state === 'pending') opened = recoveredOpening(await owners.readOriginal(caseId), binding, caseId, owners.missionId) ?? undefined
        if (!opened) opened = await owners.open({ commissioned_intermediate_case: proposal }, caseId)
        if (opened.status !== 'opened' || !reference(opened.case_ref)) throw new Error('The Case owner did not return a frozen intermediate Case')
        await owners.operations.complete(caseId, binding, input, opened)
      } catch (error) {
        const detail = owners.describeError(error)
        return { status: detail.outcome === 'case_not_opened' ? 'case_not_opened' : 'case_opening_unconfirmed',
          error: detail, case_operation_id: caseId, assignment_attempted: false,
          recovery: 'For an unconfirmed opening repeat the identical commission. A confirmed refusal needs a corrected proposal.' }
      }
    }
    const caseRef = opened.case_ref
    if (!reference(caseRef) || !caseRef.id.startsWith('evidence:evidence:intermediate-admission-case:')) throw new Error('Invalid intermediate Case receipt')
    const { context, ...selected } = reviewer
    const assignment = { ...selected, role: 'admission_reviewer', formal_scope: { role: 'admission_reviewer', context,
      target: { kind: 'evidence', identity: caseRef.id.slice('evidence:'.length), revision: caseRef.revision, payload_sha256: caseRef.payload_sha256 } } }
    let assignmentOperation = owners.operationId(caseId, 'assign-reviewer')
    try {
      // The existing direction owner distinguishes committed, in-flight and settled-without-effect attempts.
      // Only the last of these permits another attempt with a fresh original ID.
      while (true) {
        let previous
        try { previous = await owners.directions.read(assignmentOperation) }
        catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') break; throw error }
        if (previous.original_result) return { status: 'commissioned', case_ref: caseRef, assignment: previous.original_result }
        if (previous.state !== 'not_committed') return { status: 'case_opened_assignment_pending', case_ref: caseRef,
          assignment_operation_id: assignmentOperation, recovery: 'The assignment is reconciling. Repeat the same commission for its outcome.' }
        assignmentOperation = owners.operationId(assignmentOperation, 'after-confirmed-noncommit')
      }
      const result = await owners.assign({ operation_id: assignmentOperation, operation: 'assign_work', input: assignment })
      if (result.status === 'completed') return { status: 'commissioned', case_ref: caseRef, assignment: result }
      return { status: 'case_opened_assignment_incomplete', case_ref: caseRef, assignment: result, assignment_operation_id: assignmentOperation }
    } catch (error) {
      return { status: 'case_opened_assignment_unconfirmed', case_ref: caseRef, assignment_operation_id: assignmentOperation,
        error: { code: 'review_commission_assignment_unconfirmed', cause: owners.describeError(error) },
        recovery: 'Repeat the same commission to reconcile the assignment. Inspect the selected assignment or the original operation before changing it.',
        assign_work_input: assignment }
    }
  }
}
