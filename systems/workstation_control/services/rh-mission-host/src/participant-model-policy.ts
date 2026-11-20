import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { RH_PROJECT_ID, scientificProject } from './scientific-project.js'
import type { MissionHostConfig } from './config.js'
import { participantRuntimeHelperAuthorityText, participantRuntimeAssignmentText } from './participant-runtime-policy.js'

export type ParticipantModelPolicy = Readonly<Pick<MissionHostConfig,
  'expectedModelProvider' | 'expectedModel' | 'reasoningEffort' | 'helperReasoningEffort'> & { projectId?: string }>

const POLICY_HEADING = 'Current owner-selected model and reasoning policy for this native continuation:'
const EARLIER_POLICY_HEADING = 'Current owner-selected model policy for this native continuation:'
const POLICY_CUSTODY = 'The original request and conversation remain retained. This clarification changes no scientific objective, assignment, proof standard, authority, account, budget, concurrency policy, tool grant or other resource selection. It does not authorize resumption or any new effect; current scientific owners and independent operational restrictions still govern.'

// Saved requests can already end in the Host's model clarification. It is one
// paragraph: embedded assignment newlines are JSON escaped. Recognize the
// current and first-release header, serialized selection and exact final line
// only at that boundary. Leave the scientific prefix and saved request intact.
function instructionsBeforeModelPolicy(instructions: string): string {
  const boundary = instructions.lastIndexOf('\n\n')
  if (boundary === -1 || !instructions.endsWith('\n' + POLICY_CUSTODY)) return instructions
  const suffix = instructions.slice(boundary + 2)
  return [POLICY_HEADING, EARLIER_POLICY_HEADING].some(heading => suffix.startsWith(heading + '\n{"provider":'))
    ? instructions.slice(0, boundary) : instructions
}

/** Derive native continuation instructions without changing the retained opening. */
export function effectiveParticipantModelRequest(
  original: ManagedParticipantRequest,
  policy: ParticipantModelPolicy,
  assignmentInstructions?: string,
): ManagedParticipantRequest {
  const { shortName } = scientificProject(policy.projectId ?? RH_PROJECT_ID)
  const helperReasoningEffort = policy.helperReasoningEffort ?? policy.reasoningEffort
  for (const value of [policy.expectedModelProvider, policy.expectedModel, policy.reasoningEffort, helperReasoningEffort]) {
    if (typeof value !== 'string' || value.length === 0 || value.trim() !== value) {
      throw new Error('Current participant model policy requires exact nonempty selections')
    }
  }
  const clarification = [
    POLICY_HEADING,
    JSON.stringify({ provider: policy.expectedModelProvider, model: policy.expectedModel,
      reasoning_effort: policy.reasoningEffort, helper_reasoning_effort: helperReasoningEffort }),
    `The reasoning_effort applies to this independently hosted ${shortName} participant. The helper_reasoning_effort applies to its organic native subagents. Continuing research delegates are independently hosted participants, not organic helpers; they retain their own assignments and the participant reasoning setting.`,
    participantRuntimeHelperAuthorityText(original.allowInternalHelpers !== false, policy.projectId),
    ...(assignmentInstructions ? [participantRuntimeAssignmentText(assignmentInstructions, policy.projectId)] : []),
    'This current policy was checked against the current Mission revision and this Host release before runtime admission. It governs this continuation; earlier statements that the model is unchanged describe the earlier opening and do not override this current selection.',
    POLICY_CUSTODY,
  ].join('\n')
  return { ...original, developerInstructions: `${instructionsBeforeModelPolicy(original.developerInstructions)}\n\n${clarification}` }
}
