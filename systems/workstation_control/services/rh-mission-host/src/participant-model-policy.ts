import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import type { MissionHostConfig } from './config.js'
import { participantRuntimeHelperAuthorityText, participantRuntimeAssignmentText } from './participant-runtime-policy.js'

export type ParticipantModelPolicy = Readonly<Pick<MissionHostConfig,
  'expectedModelProvider' | 'expectedModel' | 'reasoningEffort' | 'helperReasoningEffort'>>

/** Derive native continuation instructions without changing the retained opening. */
export function effectiveParticipantModelRequest(
  original: ManagedParticipantRequest,
  policy: ParticipantModelPolicy,
  assignmentInstructions?: string,
): ManagedParticipantRequest {
  const helperReasoningEffort = policy.helperReasoningEffort ?? policy.reasoningEffort
  for (const value of [policy.expectedModelProvider, policy.expectedModel, policy.reasoningEffort, helperReasoningEffort]) {
    if (typeof value !== 'string' || value.length === 0 || value.trim() !== value) {
      throw new Error('Current participant model policy requires exact nonempty selections')
    }
  }
  const clarification = [
    'Current owner-selected model and reasoning policy for this native continuation:',
    JSON.stringify({ provider: policy.expectedModelProvider, model: policy.expectedModel,
      reasoning_effort: policy.reasoningEffort, helper_reasoning_effort: helperReasoningEffort }),
    'The reasoning_effort applies to this independently hosted RH participant. The helper_reasoning_effort applies to its organic native subagents. Continuing research delegates are independently hosted participants, not organic helpers; they retain their own assignments and the participant reasoning setting.',
    participantRuntimeHelperAuthorityText(original.allowInternalHelpers !== false),
    ...(assignmentInstructions ? [participantRuntimeAssignmentText(assignmentInstructions)] : []),
    'This current policy was checked against the current Mission revision and this Host release before runtime admission. It governs this continuation; earlier statements that the model is unchanged describe the earlier opening and do not override this current selection.',
    'The original request and conversation remain retained. This clarification changes no scientific objective, assignment, proof standard, authority, account, budget, concurrency policy, tool grant or other resource selection. It does not authorize resumption or any new effect; current scientific owners and independent operational restrictions still govern.',
  ].join('\n')
  return { ...original, developerInstructions: `${original.developerInstructions}\n\n${clarification}` }
}
