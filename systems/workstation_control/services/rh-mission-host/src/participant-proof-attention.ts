import { RH_PROJECT_ID, scientificProject } from './scientific-project.js'
import { participantDigest } from './participant-communications.js'

type Ref = { kind: string; identity: string; revision: number; payload_sha256: string }
type Candidate = { mission_id: string; candidate_id: string; revision: number; digest_sha256: string }
type Assignment = {
  assignment_id: string; assignment_revision: number; role: string; lifecycle: string
  participant_id: string | null; participant_status: string | null; execution_state: string | null
  execution_id: string | null; work_disposition: string; launch_state: string | null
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

function notice(item: OpenA1, projectId: string, ended: Assignment[] = []): Role1ProofNotice {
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
    const endedRefs = ended.map(row => ({ assignment_id: row.assignment_id,
      participant_id: row.participant_id, execution_id: row.execution_id }))
      .sort((a, b) => a.assignment_id.localeCompare(b.assignment_id))
    return { operationId: participantDigest([target, item.stage_ref, item.stage, endedRefs]),
      references: [...references, ...endedRefs],
      body: `${claim} The assigned review work ended without the required recorded disposition. Inspect the retained work and preserve any substantive unresolved issue. ${action} ${common}` }
  }
  return { operationId: participantDigest([target, item.stage_ref, item.stage]), references,
    body: `${claim} ${action} ${common}` }
}

/** Core owns selection and stage inference. A holder already running, launching or
 * deliberately held still owns its assignment. Ordinary participant progress does
 * not create a new stage or a recurring interruption. */
export function role1ProofNotices(missionId: string, values: unknown, projectId: string = RH_PROJECT_ID): Role1ProofNotice[] {
  if (!Array.isArray(values)) throw new Error('participant_proof_attention_projection_missing')
  return values.flatMap((value: OpenA1) => {
    if (value?.candidate_ref?.mission_id !== missionId || !Object.hasOwn(stages, value.stage)
        || !value.stage_ref?.payload_sha256 || !Array.isArray(value.assignments)) throw new Error('participant_proof_attention_projection_invalid')
    const assigned = value.assignments.filter(row => row.role === formalRole[value.stage]
      || (value.stage === 'awaiting_admission_decision' && value.review_disposition === 'material_objection'
        && row.role === 'admission_reviewer'))
    if (assigned.length && assigned.every(row => row.work_disposition !== 'suspend' && isEnded(row))) {
      return [notice(value, projectId, assigned)]
    }
    return [notice(value, projectId)]
  })
}
