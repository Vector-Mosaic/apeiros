import { createHash } from 'node:crypto'
import { RH_PROJECT_ID, scientificProject } from './scientific-project.js'

import type {
  CodexAppServerBoundary, ManagedParticipantInputLocator, ManagedParticipantPreparedInput,
} from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantBinding } from './mission-bridge.js'
import type { ExecutiveOrientation } from './mission-host.js'
import {
  participantFormalReviewCollaborationText,
  participantRole1CollaborationText,
  type ParticipantModelPolicy,
} from './participant-model-policy.js'
import type { ParticipantOperationCustody } from './participant-results.js'

/** Behavioral instruction policy; the pinned native V2 exposes no depth cap. */
const ORGANIC_HELPER_MAX_DEPTH = 1

function organicHelperDepthInstructions(shortName: string): string {
  return `Each independently hosted ${shortName} participant is organic depth 0 and may spawn direct organic helpers at depth 1 only. Organic helpers must not spawn or delegate further; ask their parent for any additional help needed. Every delegation must state the child's actual depth and the one-generation limit, including a child without inherited history. Context renewal, compaction, resumption and follow-up do not reset depth. Do not bypass this boundary through another chat, CLI, tool, role label or a new independent assignment created merely to evade it. Independently assigned ${shortName} participants retain their own responsibilities and direct helper families under the existing organization owner. This depth rule does not select a helper headcount or change research-delegation authority. If an over-depth organic helper exists, stop its work immediately. Its parent must interrupt it through the available native helper controls, prevent further delegation and arrange closure through the existing lifecycle owner. If you lack the required control, notify the responsible parent or Host and keep the affected branch stopped. Preserve useful results, attribution and original history; removal from active work is not deletion of research. Return unfinished work to the independent participant or a permitted direct helper. Do not resume or relabel the offending descendant to evade the limit.`
}

export type ParticipantRuntimePolicy = ParticipantModelPolicy & Readonly<{
  /** Existing current policy-bearing Mission identity@revision:payload digest. */
  policyRevision: string
  /** Distinguish returning to the same wording after an intervening revision. */
  assignmentRevision?: string
  allowInternalHelpers: boolean
  assignmentInstructions?: string
  /** Complete effective native developer text, including the canonical role hierarchy. */
  developerInstructions: string
}>

function exactText(value: string, label: string): string {
  if (typeof value !== 'string' || !value || value.trim() !== value) throw new Error(`${label} must be exact nonempty text`)
  return value
}

/** The same current authority text also belongs in fresh fork-none configuration. */
export function participantRuntimeHelperAuthorityText(allowInternalHelpers: boolean, projectId: string = RH_PROJECT_ID): string {
  const { shortName } = scientificProject(projectId)
  if (typeof allowInternalHelpers !== 'boolean') throw new Error('Current helper permission must be explicit')
  return (allowInternalHelpers
    ? `Organic native helpers are available within their parent participant's current assignment, responsibility and permissions. Helpers of Role1 assist with portfolio decisions, synthesis of established results and coordination. Role1 may personally try a brief exploratory derivation or calculation to inform a strategic decision. Delegate sustained investigations to separately assigned researchers or investigation executives. This discretion does not extend Role1's private helpers beyond strategic support. Helpers of research workers may perform ordinary scoped research, analysis, computation and contributions, including formal-attempt execution where the parent's existing permissions allow it, with actual child provenance. They do not acquire an independent scientific identity or grant. Independent organization appointment or succession, authority-changing directions, and independent formal-review or Admission decisions remain with their existing competent parent-originating owners. Continuing research delegates retain independent assignments and recovery through ${shortName} organization tools.`
    : 'This participant\'s existing role does not permit organic native helpers. Its other current permissions and independently managed research delegation rules retain their existing owners.')
    + ' This current selection supersedes any earlier blanket statement that unmanaged native spawning is unavailable; it does not expand the participant\'s scientific or resource authority.'
    + (allowInternalHelpers ? ` Native helpers remain available for every ${shortName} role, including admitted-result closeout. In closeout they may read, check, draft and help complete its exact finalization under the parent's existing permissions. Earlier blanket prohibitions on delegation do not disable those internal assistants or authorize independently assigned work. No new research, succession or public disclosure follows. The parent remains responsible for the integrated result, and the existing Host orchestrator settles the entire family.` : '')
    + (allowInternalHelpers ? ' ' + organicHelperDepthInstructions(shortName) : '')
}

/** Keep the actual assignment in native developer configuration, including after context rebuilding. */
export function participantRuntimeAssignmentText(instructions: string, projectId: string = RH_PROJECT_ID): string {
  const { shortName } = scientificProject(projectId)
  return [
    '<rh_current_assignment>',
    `Source: the current authenticated ${shortName} organizational owner. This is the actual assigned purpose, not mathematical evidence or an independent authority grant.`,
    JSON.stringify({ instructions }),
    'Keep this scope in the working context. Organic helpers remain within their responsible parent\'s assignment and permissions, including when their own task is narrower.',
    '</rh_current_assignment>',
  ].join('\n')
}

/** Current developer authority, separate from the immutable scientific opening. */
export function participantRuntimePolicyText(policy: ParticipantRuntimePolicy): string {
  const { shortName } = scientificProject(policy.projectId ?? RH_PROJECT_ID)
  const rootEffort = exactText(policy.reasoningEffort, 'participant reasoning effort')
  const helperEffort = exactText(policy.helperReasoningEffort ?? rootEffort, 'organic helper reasoning effort')
  const supported = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'persistent']
  if (!supported.includes(rootEffort) || !supported.includes(helperEffort)) throw new Error('Unsupported current reasoning policy')
  if (typeof policy.allowInternalHelpers !== 'boolean') throw new Error('Current helper permission must be explicit')
  if (typeof policy.developerInstructions !== 'string' || !policy.developerInstructions.trim()) {
    throw new Error('Complete current participant developer instructions are required')
  }
  // The same complete developer configuration governs new fork-none helpers
  // and held family delivery. Never silently drop its current scope or add a
  // second copy around the canonical role instructions.
  if (!policy.developerInstructions.includes(participantRuntimeHelperAuthorityText(policy.allowInternalHelpers, policy.projectId))) {
    throw new Error('Effective participant instructions lack the current helper authority')
  }
  if (policy.assignmentInstructions && !policy.developerInstructions.includes(participantRuntimeAssignmentText(policy.assignmentInstructions, policy.projectId))) {
    throw new Error('Effective participant instructions lack the current assignment')
  }
  const role1Collaboration = participantRole1CollaborationText(policy)
  const formalReviewCollaboration = participantFormalReviewCollaborationText(policy)
  return [
    '<rh_current_runtime_policy>',
    `Source: ${shortName} Mission Host, applying the current owner-selected Mission execution policy before native admission.`,
    JSON.stringify({ mission_revision: exactText(policy.policyRevision, 'Mission policy-bearing revision'),
      ...(policy.assignmentRevision ? { assignment_revision: exactText(policy.assignmentRevision, 'current assignment revision') } : {}),
      provider: exactText(policy.expectedModelProvider, 'model provider'), model: exactText(policy.expectedModel, 'model'),
      reasoning_effort: rootEffort, helper_reasoning_effort: helperEffort,
      organic_helpers_allowed: policy.allowInternalHelpers, organic_helper_max_depth: ORGANIC_HELPER_MAX_DEPTH,
      organic_helper_depth_enforcement: 'instructions' }),
    `The reasoning_effort applies to every independently hosted ${shortName} participant, including continuing research delegates. The helper_reasoning_effort applies to their direct organic native subagents. Trusted native parentage determines which setting applies. Both selections must be honored exactly; unsupported or mismatched policy fails before inference, without silent fallback.`,
    ...(role1Collaboration ? [role1Collaboration] : []),
    ...(formalReviewCollaboration ? [formalReviewCollaboration] : []),
    '<rh_current_participant_instructions>',
    `Source: ${shortName} Mission Host, supplying the complete effective developer instructions from the selected release for the independently hosted participant responsible for this native family. These current instructions supersede earlier versions; the original request and conversation remain preserved.`,
    'For an organic helper, the role instructions below govern its responsible parent. Assist your own parent-assigned subtask within that scope; you do not become the parent, acquire its appointment or independent formal-review authority, or gain permission to delegate further. Existing parent-only decisions, permissions and the one-generation rule still apply.',
    policy.developerInstructions,
    '</rh_current_participant_instructions>',
    ...(policy.assignmentInstructions ? ['The current authenticated assignment in these instructions governs over earlier assignment descriptions in the conversation.'] : []),
    'This current developer policy governs this continuation and supersedes earlier runtime-setting descriptions, including any earlier blanket statement that unmanaged native spawning is unavailable. The original conversation remains historical evidence. This message changes no scientific objective, assignment, proof standard, current tool grant, account, budget, concurrency selection or independent pause, and supplies no authority to start or resume research.',
    '</rh_current_runtime_policy>',
  ].join('\n')
}

type InputBoundary = Pick<CodexAppServerBoundary, 'presentParticipantInput' | 'reconcileParticipantInput'>

type HeldRecipient = Readonly<{
  boundary: InputBoundary
  operations: ParticipantOperationCustody
  binding: ParticipantBinding
}>

export function deliverParticipantRuntimePolicy(input: HeldRecipient & Readonly<{
  policy: ParticipantRuntimePolicy
}>): Promise<void> {
  return deliverHeldInput(input, 'runtime_policy', participantRuntimePolicyText(input.policy))
}

/** Carry the changed scientific owner data on its own ordinary input, at its original authority. */
export function deliverCurrentMissionPurpose(input: HeldRecipient, mission: Pick<ExecutiveOrientation['mission'], 'handle' | 'purpose'>): Promise<void> {
  const text = [
    'Current Mission purpose from the Mission Store. Use this revision for the objective, proof standard, non-goals and closeout conditions. The original opening records the purpose at its earlier revision.',
    JSON.stringify({ mission: mission.handle, purpose: mission.purpose }),
  ].join('\n')
  return deliverHeldInput(input, 'mission_purpose', text)
}

export function deliverHeldCalculationUpdate(input: HeldRecipient, text: string): Promise<void> {
  return deliverHeldInput(input, 'calculation_update', text)
}

/** One historical owner input per closed family. Reuse its exact preparation
 * on retry even if the root has already acquired another Session. */
export function deliverHeldHelperRecovery(input: HeldRecipient, rootCustodyId: string, text: string): Promise<void> {
  return deliverHeldInput(input, 'helper_recovery', text, helperRecoveryDeliveryId(input.binding, rootCustodyId))
}

const heldInputs = {
  runtime_policy: ['rh-runtime-policy', 'runtime policy'],
  mission_purpose: ['rh-mission-purpose', 'Mission purpose'],
  calculation_update: ['rh-calculation-update', 'calculation update'],
  helper_recovery: ['rh-helper-recovery', 'helper recovery'],
} as const

function heldDeliveryId(kind: keyof typeof heldInputs, identity: string): string {
  return `${heldInputs[kind][0]}.${createHash('sha256').update(identity).digest('hex')}`
}

export function helperRecoveryDeliveryId(binding: ParticipantBinding, rootCustodyId: string): string {
  return heldDeliveryId('helper_recovery', JSON.stringify([binding.executionId, binding.nativeThreadId, rootCustodyId]))
}

/**
 * Reuse the original-operation owner for PREPARE's actual locator response.
 * APPEND occurs only after that response is durable. Canonical history remains
 * the receipt owner for delivery and current-context application; no notice ledger.
 */
async function deliverHeldInput(input: HeldRecipient, kind: keyof typeof heldInputs, text: string, deliveryId = heldDeliveryId(kind, text)): Promise<void> {
  const policy = kind === 'runtime_policy'
  const inputKind = policy ? { inputKind: 'runtime_policy' as const } : {}
  const [, label] = heldInputs[kind]
  const request = { operation: `prepare_${kind}_input`, ...inputKind, deliveryId, text }
  const original = await input.operations.begin(deliveryId, input.binding, request)
  let locator: ManagedParticipantInputLocator | undefined
  if (original.state === 'completed') {
    if (original.success !== true || original.response?.kind !== `${kind}_prepared` ||
        !original.response.locator || typeof original.response.locator !== 'object' || Array.isArray(original.response.locator)) {
      throw new Error(`Original ${label} preparation is not established: ${deliveryId}`)
    }
    locator = original.response.locator as unknown as ManagedParticipantInputLocator
  } else {
    // A pending PREPARE has not licensed APPEND: the callback below must have
    // durably completed before the boundary can append. Repeating preparation
    // here cannot duplicate a canonical message or inference.
    const result = await input.boundary.presentParticipantInput(input.binding.nativeThreadId,
      { deliveryId, text, ...inputKind }, { requireHeld: true, onPrepared: async prepared => {
        await input.operations.complete(deliveryId, input.binding, request,
          { kind: `${kind}_prepared`, locator: { ...prepared } })
        locator = prepared
      } })
    if (!locator) throw new Error(`Current ${label} was not prepared: ${deliveryId}: ${result.reason ?? result.state}`)
    if (result.state === 'accepted') return
  }
  const prepared: ManagedParticipantPreparedInput = { text, locator, ...inputKind }
  let cursor: string | null = null
  const seen = new Set<string>()
  for (;;) {
    const read = await input.boundary.reconcileParticipantInput(input.binding.nativeThreadId, deliveryId, cursor, prepared)
    if (read.result.state === 'accepted') return
    if (read.nextCursor === null || seen.has(read.nextCursor)) {
      throw new Error(`Current ${label} context application is not established: ${deliveryId}: ${read.result.reason ?? read.result.state}`)
    }
    seen.add(read.nextCursor)
    cursor = read.nextCursor
  }
}
