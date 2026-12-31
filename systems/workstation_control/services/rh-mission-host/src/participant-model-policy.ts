import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { BSD_PROJECT_ID, RH_PROJECT_ID, scientificProject } from './scientific-project.js'
import { DISCOVERY_REQUEST_GUIDANCE, EXPLORATION_GUIDANCE, discoveryGuidance, discoveryReaderFeatures, workingResearchGuidance } from './research-reader-guidance.js'
import type { MissionHostConfig, Role1CollaborationPolicy } from './config.js'
import type { ParticipantRole } from './participant-state.js'
import { continuingRole } from './participant-continuation.js'
import { continuationGuidance } from './participant-continuation-guidance.js'
import { participantRuntimeHelperAuthorityText, participantRuntimeAssignmentText } from './participant-runtime-policy.js'

export type ParticipantModelPolicy = Readonly<Pick<MissionHostConfig,
  'expectedModelProvider' | 'expectedModel' | 'reasoningEffort' | 'helperReasoningEffort'> & {
  projectId?: string
  role?: ParticipantRole
  researchReadRequestSchema?: MissionHostConfig['researchReadRequestSchema']
  role1Collaboration?: Role1CollaborationPolicy
  /** True when a formal review participant (candidate_a1_reviewer, admitter, or A1 complete-target admission_reviewer) is gated for paired cross-model review. */
  formalReviewPeerGated?: boolean
}>

/** Role1-only paired peer collaboration instructions; returns null in solo mode or for non-Role1 roles. */
export function participantRole1CollaborationText(policy: ParticipantModelPolicy): string | null {
  if (policy.role !== 'role1' || policy.role1Collaboration?.mode !== 'paired') return null
  const collab = policy.role1Collaboration
  return [
    'Role1 paired strategic peer collaboration is ENABLED for this Mission continuation:',
    JSON.stringify({
      mode: collab.mode,
      peer_provider: collab.peer_provider,
      peer_runtime: collab.peer_runtime,
      peer_model: collab.peer_model,
      peer_reasoning_effort: collab.peer_reasoning_effort,
      max_rounds: collab.max_rounds,
      on_peer_unavailable: collab.on_peer_unavailable,
    }),
    'Strategic writes (record_strategy, establishing/revising investigations, launching/revising non-formal-review research assignments, pausing/closing/withdrawing research lines or investigations, and succession) are LOCKED by the Host until a Split -> Merge peer deliberation closes via rh_mission_peer_discuss (or rh_mission_organization with operation="peer_discuss" on a resumed incumbent Role1 thread whose original tool list predates paired mode).',
    'Required Split -> Merge -> Commit flow: call begin with your question and independent draft (withheld from the peer until the first exchange; if a 1A parallel peer auto-split is already running or ready on a major Mission event—visible in orient under role1_paired_collaboration—begin attaches to it directly without a duplicate blind peer pass), complete exchange rounds until the peer emits PEER_VERDICT: CONCUR (or reaches max_rounds with recorded verbatim peer dissent and non-empty unresolved_disagreements), then call close to unlock strategic writes for this commit window (writes automatically re-lock on the next turn after commit). Read-only tools, rote Context/Candidate/Evidence recording, maintenance grants, and formal review administration (admission_reviewer, admitter, candidate_a1_reviewer) remain unlocked. The peer has strictly read-only Store access and no write authority. Role1 remains the sole writer and decision owner; peer agreement is never mathematical proof.',
  ].join('\n')
}

/** Paired cross-model peer verification instructions for gated A1 & pivotal formal reviews; returns null in solo mode, for non-formal roles, or for routine intermediate admission_reviewer assignments. */
export function participantFormalReviewCollaborationText(policy: ParticipantModelPolicy): string | null {
  if (policy.role1Collaboration?.mode !== 'paired') return null
  const role = policy.role
  const eligible =
    role === 'candidate_a1_reviewer' || role === 'admitter'
      ? policy.formalReviewPeerGated !== false
      : role === 'admission_reviewer' && policy.formalReviewPeerGated === true
  if (!eligible) return null
  const collab = policy.role1Collaboration
  return [
    'Cross-model formal review peer deliberation is ENABLED for this A1/pivotal formal review:',
    JSON.stringify({
      mode: collab.mode,
      scope: 'formal_review',
      role,
      peer_provider: collab.peer_provider,
      peer_runtime: collab.peer_runtime,
      peer_model: collab.peer_model,
      peer_reasoning_effort: collab.peer_reasoning_effort,
      max_rounds: collab.max_rounds,
      on_peer_unavailable: 'fail_closed_pause',
    }),
    'Formal submission (mode="submit") is LOCKED by the Host until an independent-first Split -> Merge peer deliberation closes via rh_mission_peer_discuss (or rh_mission_organization with operation="peer_discuss" on a resumed thread whose original tool list predates paired mode). Read-only formal retrieval (mode="usage", mode="retrieve", rh_mission_formal_grant) and shared research reads remain unlocked.',
    'Required Split -> Merge -> Submit flow: independently retrieve and verify the frozen packet and supporting sources first, then call begin with your verification question, exact store_refs, and your own independent draft review/decision (withheld from the isolated read-only Gemini peer until the first exchange). Complete exchange rounds until the peer emits PEER_VERDICT: CONCUR (or reaches max_rounds with recorded verbatim peer dissent and non-empty unresolved_disagreements), then call close to unlock formal submission. If the deliberation closes with unresolved dissent, directly address or explicitly preserve every concrete mathematical objection in your formal submission. The peer runs in an isolated ephemeral read-only session with no Role1 history and cannot unilaterally veto or submit; you retain sole formal adjudication authority, and peer agreement is never mathematical proof.',
  ].join('\n')
}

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

// Native thread/resume retains the opening tool descriptions. Code Mode passes
// the supplied JSON to the current reader, which enforces the installed contract.
// Drop each correction when no continuing family retains that earlier opening.
function retainedReaderCorrection(request: ManagedParticipantRequest, policy: ParticipantModelPolicy): string[] {
  const reader = request.dynamicTools?.find(tool => tool.name === 'rh_mission_research_read')
  if (!reader) return []
  const corrections: string[] = []
  if (policy.projectId === BSD_PROJECT_ID && JSON.stringify(reader.inputSchema).includes('Read canonical:obligations/obligation.stieltjes for its proof requirements')) {
    corrections.push('Your original reader tool still names a Stieltjes obligation under ids. That obligation belongs to another project. For the current BSD rank conjecture, use rh_mission_research_read with {"mode":"retrieve","selection":{"mode":"read","purpose":"Read the current BSD rank statement","ids":["canonical:claims/claim.BSD-RANK"]}}. Use canonical_items to find separately reviewed intermediate claims.')
  }
  const retained = discoveryReaderFeatures(reader.inputSchema)
  const installed = discoveryReaderFeatures(policy.researchReadRequestSchema)
  if (installed.grouped && !retained.grouped) {
    corrections.push('Your saved rh_mission_research_read description and schema predate grouped Discovery. Within your assignment, Code Mode accepts the installed options directly. '
      + discoveryGuidance(policy.researchReadRequestSchema, true)
      + ' Check full sources before reliance. Your existing independence requirements still apply.')
  } else if (installed.grouped) {
    // A retained tool may advertise the old text default even with a
    // grouped schema. Keep the opening intact and correct only stale parts.
    if (!reader.description.includes(EXPLORATION_GUIDANCE)) {
      corrections.push('Current Discovery behavior supersedes the saved reader defaults. ' + EXPLORATION_GUIDANCE)
    }
    if (!reader.description.includes(DISCOVERY_REQUEST_GUIDANCE)) corrections.push(DISCOVERY_REQUEST_GUIDANCE)
  } else if (retained.collections.includes('shared-library') && !retained.collections.includes('mission-archive')
      && installed.collections.includes('mission-archive')) {
    corrections.push('Your saved reader schema predates collection="mission-archive". Within your assignment, Code Mode can check available coverage with text(await tools.rh_mission_research_read({"mode":"retrieve","selection":{"mode":"discovery_status","purpose":"Check earlier Mission coverage","collection":"mission-archive"}})). Set collection on discover or each relevant discover_batch query. Keep the returned selections intact for source reads and continuations. Earlier work carries no current authority.')
  }
  // A pre-grouped reader already received the full current guidance above.
  if (!(installed.grouped && !retained.grouped)) {
    const working = workingResearchGuidance(policy.researchReadRequestSchema, reader.inputSchema)
    if (working) corrections.push(working)
  }
  return corrections
}

/** Derive native continuation instructions without changing the retained opening. */
export function effectiveParticipantModelRequest(
  original: ManagedParticipantRequest,
  policy: ParticipantModelPolicy,
  assignmentInstructions?: string,
): ManagedParticipantRequest {
  const projectId = policy.projectId ?? RH_PROJECT_ID
  const { shortName } = scientificProject(projectId)
  const helperReasoningEffort = policy.helperReasoningEffort ?? policy.reasoningEffort
  for (const value of [policy.expectedModelProvider, policy.expectedModel, policy.reasoningEffort, helperReasoningEffort]) {
    if (typeof value !== 'string' || value.length === 0 || value.trim() !== value) {
      throw new Error('Current participant model policy requires exact nonempty selections')
    }
  }
  const role1Collaboration = participantRole1CollaborationText(policy)
  const formalReviewCollaboration = participantFormalReviewCollaborationText(policy)
  if (original.continuation && (!continuingRole(policy.role) || policy.expectedModelProvider !== 'openai'
      || original.mode !== 'turn' || policy.reasoningEffort !== 'persistent' || helperReasoningEffort !== 'persistent')) {
    throw new Error('Apeiros continuation requires a continuing root with Persistent reasoning for both root and helpers')
  }
  const clarification = [
    POLICY_HEADING,
    JSON.stringify({ provider: policy.expectedModelProvider, model: policy.expectedModel,
      reasoning_effort: policy.reasoningEffort, helper_reasoning_effort: helperReasoningEffort }),
    `The reasoning_effort applies to this independently hosted ${shortName} participant. The helper_reasoning_effort applies to its organic native subagents. Continuing research delegates are independently hosted participants, not organic helpers; they retain their own assignments and the participant reasoning setting.`,
    ...retainedReaderCorrection(original, policy),
    participantRuntimeHelperAuthorityText(original.allowInternalHelpers !== false, policy.projectId, policy.role),
    ...(role1Collaboration ? [role1Collaboration] : []),
    ...(formalReviewCollaboration ? [formalReviewCollaboration] : []),
    ...(assignmentInstructions ? [participantRuntimeAssignmentText(assignmentInstructions, policy.projectId, policy.role)] : []),
    // State the current continuation controls after any older assignment wording.
    ...(original.continuation && continuingRole(policy.role) ? [continuationGuidance(policy.role)] : []),
    'This current policy was checked against the current Mission revision and this Host release before runtime admission. It governs this continuation; earlier statements that the model is unchanged describe the earlier opening and do not override this current selection.',
    POLICY_CUSTODY,
  ].join('\n')
  return { ...original, developerInstructions: `${instructionsBeforeModelPolicy(original.developerInstructions)}\n\n${clarification}` }
}
