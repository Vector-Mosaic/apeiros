import { RH_PROJECT_ID, scientificProject } from './scientific-project.js'
import { participantDigest } from './participant-communications.js'

type Ref = { kind: string; identity: string; revision: number; payload_sha256: string }
type Candidate = { mission_id: string; candidate_id: string; revision: number; digest_sha256: string }
type Assignment = {
  assignment_id: string; assignment_revision: number; role: string; lifecycle: string
  participant_id: string | null; participant_status: string | null; execution_state: string | null
  execution_id: string | null; work_disposition: string; launch_state: string | null; blockers?: string[]
}
type RetainedGrant = (executionId: string) => {
  participantId: string; assignmentId: string | null; formalGrant: Record<string, unknown> | null
} | null

function grantState(row: Assignment, lookup?: RetainedGrant) {
  const execution = row.execution_id && lookup?.(row.execution_id)
  if (!execution || execution.participantId !== row.participant_id || execution.assignmentId !== row.assignment_id) return null
  if (execution.formalGrant === null) return 'No personal grant retained.'
  const binding = execution.formalGrant.participant_binding as Record<string, unknown> | undefined
  if (binding?.assignment_id !== row.assignment_id || binding?.execution_id !== row.execution_id
      || binding?.participant_id !== row.participant_id) return null
  return binding.assignment_revision === row.assignment_revision
    ? 'A personal grant was retained for this assignment revision.'
    : 'The retained personal grant is for a different assignment revision.'
}

type Stage = keyof typeof stages
type OpenA1 = {
  candidate_ref: Candidate; stage: Stage; stage_ref: Ref; claim_disposition: string
  review_disposition: string | null; assignments: Assignment[]
}

export interface Role1ProofNotice {
  operationId: string
  body: string
  references: unknown[]
}

// Only these closed owner codes cross the bridge. Never forward stderr, a
// model-authored string or an arbitrary error object's description.
export const formalCorrections = {
  participant_formal_scope_required: 'Supply formal_scope with role, exact target and Context on every formal assignment or revision. For A1 triage use commission_a1_review.',
  participant_formal_scope_invalid: 'Use the assigned role, target {kind,identity,revision,payload_sha256} and context {id,revision,payload_sha256} with exact positive revisions and lowercase SHA-256 digests.',
  participant_formal_selection_invalid: 'Use the bare candidate_id and revisions as a list of distinct positive integers from list kind=a1_reviews.',
  participant_formal_context_absent: 'The selected Context revision is absent. Keep the entire stored name after context: including any context. prefix. Role1 can commission A1 review directly.',
  participant_formal_context_mismatch: 'The Context digest or Mission differs. Role1 must use one exact Context selector, revision and SHA-256.',
  participant_formal_scientific_context_unavailable: 'The Mission lacks a selected scientific Context. Role1 can use assign_work with an exact Context.',
  participant_formal_direction_conflict: 'The written target conflicts with formal_scope. Role1 must reconcile the exact identity and revision before review.',
  participant_formal_candidate_mismatch: 'The supplied Candidate digest differs. Use the exact revision from list kind=a1_reviews.',
  participant_formal_a1_not_open: 'There is no open A1 at that exact revision in this Mission. Check proof_attention and list kind=a1_reviews.',
  participant_formal_a1_already_triaged: 'Triage is already recorded. Check proof_attention for the next stage.',
  participant_formal_review_assigned: 'An existing reviewer is active, pending or held. Inspect list kind=a1_reviews before replacing work.',
  participant_formal_source_stale: 'An exact scientific source is stale. Report the assignment to Role1 for inspection.',
  participant_formal_case_mismatch: 'Select the full Evidence identity, revision and digest of the frozen Case in this Mission.',
  participant_formal_execution_ended: 'The execution ended. Revising the assignment cannot restart it. Select a fresh eligible reviewer.',
  participant_formal_assignment_stale: 'Read the current assignment and its revision before requesting its grant.',
  participant_formal_role_conflict: 'This reviewer has an independence conflict. Role1 must select an eligible separate reviewer.',
  participant_formal_review_missing: 'The assigned Case needs an independent Review before an admitter can act.',
  participant_formal_review_completed: 'An effective Review is already recorded. Inspect the current Case.',
  participant_formal_author_unknown: 'The assigned Candidate lacks exact authorship for independence checks. Report the blocker to Role1.',
  participant_formal_grant_invalid: 'The retained personal grant differs from the assignment. Report this to Role1 for a fresh eligible execution.',
  candidate_a1_review_candidate_invalid: 'The target does not identify a retained Candidate A1. Role1 should inspect list kind=a1_reviews.',
  candidate_a1_review_already_completed: 'This exact revision already has a triage decision. Check proof_attention.',
  candidate_a1_review_candidate_closed: 'This exact A1 is closed. Check proof_attention.',
} as const

export function formalCorrection(code: unknown): string | null {
  return typeof code === 'string' && Object.hasOwn(formalCorrections, code)
    ? formalCorrections[code as keyof typeof formalCorrections] : null
}

const stages = {
  awaiting_a1_review: 'Commission independent triage of this exact Candidate and begin its private human-facing manuscript in parallel.',
  awaiting_admission_case: 'Independent triage recorded admission_ready. Open the Admission Case for this exact Candidate, then commission independent review of the frozen Case.',
  awaiting_admission_review: 'The Admission Case is open. Commission independent examination of the exact frozen Case.',
  awaiting_admission_decision: 'An independent Admission Review has been recorded. Examine its exact disposition and ensure the next independent decision addresses it.',
  awaiting_external_canonical_rebind: 'The independent admitter authorized the exact delta. Verify the handoff to the separate canonical writer. The scientific record still awaits canonical rebind.',
} as const

const formalRole: Partial<Record<Stage, string>> = {
  awaiting_a1_review: 'candidate_a1_reviewer',
  awaiting_admission_review: 'admission_reviewer',
  awaiting_admission_decision: 'admitter',
}

function isEnded(row: Assignment): boolean {
  return row.work_disposition === 'stop' || ['withdrawn', 'completed'].includes(row.lifecycle)
    || row.participant_status === 'retired' || ['failed', 'cancelled'].includes(row.launch_state ?? '')
    || ['stopped', 'failed'].includes(row.execution_state ?? '')
}

function notice(item: OpenA1, projectId: string, ended: Assignment[] = [], lookup?: RetainedGrant): Role1ProofNotice {
  const target = item.candidate_ref
  const claim = `Candidate ${target.candidate_id} revision ${target.revision} (${target.digest_sha256}), reported ${item.claim_disposition} of ${scientificProject(projectId).shortName}.`
  const references = [target, item.stage_ref]
  const common = 'Read current proof_attention and the actual assignments before acting. Reuse an active writing assignment or start private manuscript work for this revision. Check that each reviewer’s personal grant matches the current exact reference and keep each formal decision independent.'
  let action: string = stages[item.stage]
  if (item.stage === 'awaiting_admission_decision') {
    action += item.review_disposition === 'material_objection'
      ? ' The Review records a material objection. Inspect the objection and any concrete source-backed challenge. A negative decision needs its own mathematical grounds.'
      : ' A favorable Review requires a separate admitter before the exact delta can be authorized.'
  }
  if (ended.length) {
    const endedRefs = ended.map(row => ({ assignment_id: row.assignment_id, assignment_revision: row.assignment_revision,
      participant_id: row.participant_id, execution_id: row.execution_id, execution_state: row.execution_state,
      launch_state: row.launch_state, blockers: row.blockers ?? [], grant_state: grantState(row, lookup) }))
      .sort((a, b) => a.assignment_id.localeCompare(b.assignment_id))
    const details = endedRefs.map(row => {
      const reasons = row.blockers.map(formalCorrection).filter(Boolean)
      return `${row.assignment_id}@${row.assignment_revision} (execution ${row.execution_state}, launch ${row.launch_state}). ${[row.grant_state, ...reasons].filter(Boolean).join(' ')}`
    })
    const recovery = item.stage === 'awaiting_a1_review'
      ? ' Use rh_mission_organization list kind=a1_reviews. Select eligible revisions of one candidate_id with commission_a1_review. Check each independent receipt.'
      : ''
    return { operationId: participantDigest([target, item.stage_ref, item.stage, endedRefs]),
      references: [...references, ...endedRefs],
      body: `${claim} The assigned review work ended without the required recorded disposition. ${details.join(' ')} Revising an assignment cannot restart an ended execution. Inspect the retained work and preserve any substantive unresolved issue.${recovery} ${action} ${common}` }
  }
  return { operationId: participantDigest([target, item.stage_ref, item.stage]), references,
    body: `${claim} ${action} ${common}` }
}

/** Core owns selection and stage inference. A holder already running, launching or
 * deliberately held still owns its assignment. Ordinary participant progress does
 * not create a new stage or a recurring interruption. */
export function role1ProofNotices(missionId: string, values: unknown, projectId: string = RH_PROJECT_ID, lookup?: RetainedGrant): Role1ProofNotice[] {
  if (!Array.isArray(values)) throw new Error('participant_proof_attention_projection_missing')
  return values.flatMap((value: OpenA1) => {
    if (value?.candidate_ref?.mission_id !== missionId || !Object.hasOwn(stages, value.stage)
        || !value.stage_ref?.payload_sha256 || !Array.isArray(value.assignments)) throw new Error('participant_proof_attention_projection_invalid')
    const assigned = value.assignments.filter(row => row.role === formalRole[value.stage]
      || (value.stage === 'awaiting_admission_decision' && value.review_disposition === 'material_objection'
        && row.role === 'admission_reviewer'))
    if (assigned.length && assigned.every(row => row.work_disposition !== 'suspend' && isEnded(row))) {
      return [notice(value, projectId, assigned, lookup)]
    }
    return [notice(value, projectId)]
  })
}
