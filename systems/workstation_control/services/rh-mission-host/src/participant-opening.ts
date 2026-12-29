import { resolveGoalEpochInstructions, type ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import type { JsonObject } from './mission-bridge.js'
import type { MissionHostSnapshot } from './mission-host.js'
import { planOpeningDelivery } from './opening-delivery.js'
import { participantDigest } from './participant-communications.js'
import type { ParticipantRole } from './participant-state.js'

export const PREVIEW_EXECUTION = '00000000-0000-4000-8000-000000000000'
export type OpeningRecord = { record_id: string; document: JsonObject; revision: number }
export type ProspectiveOpening = { launch: OpeningRecord; participant: JsonObject; target: OpeningRecord; sourceProjectCommit: number }

function object(value: unknown): value is JsonObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/** Only the authenticated Core preflight can propose the three new records.
 * Never install prospective rows in the live organization or mint a launch. */
export function prospectiveOpening(proposal: JsonObject, missionId: string, operationId: string,
  operation: 'assign_work' | 'establish_investigation', input: JsonObject): ProspectiveOpening {
  const changes = proposal.proposed_changes
  if (proposal.mission_id !== missionId || proposal.operation_id !== operationId || proposal.operation !== operation
      || proposal.state !== 'proposed_only' || proposal.permission_effect !== 'none' || proposal.commit_requires_fresh_authority !== true
      || !Number.isSafeInteger(proposal.source_project_commit) || !Array.isArray(changes) || changes.length !== 3) {
    throw new Error('Opening preview has no matching Core preflight')
  }
  function proposed(kind: string, id: unknown): OpeningRecord {
    const row = (changes as unknown[]).find(change => object(change) && change.record_kind === kind)
    if (!object(row) || typeof id !== 'string' || row.record_id !== id || row.expected_revision !== null
        || row.expected_payload_digest !== null || !object(row.document) || row.document.record_id !== id
        || row.document.record_kind !== kind || row.document.mission_id !== missionId) throw new Error('Invalid prospective opening document')
    return { record_id: id, revision: 1, document: row.document }
  }
  const investigation = operation === 'establish_investigation'
  const targetKind = investigation ? 'responsibility' : 'assignment'
  const target = proposed(targetKind, investigation ? input.investigation_id : input.assignment_id)
  const launch = proposed('launch', input.launch_id)
  const participant = proposed('participant', input.participant_id).document
  if (launch.document.target_kind !== targetKind || launch.document.target_id !== target.record_id
      || launch.document.participant_id !== participant.record_id || launch.document.purpose !== 'initial'
      || participant.role !== (investigation ? 'executive' : 'researcher') || participant.launch_id !== launch.record_id
      || participant.assignment_id !== (investigation ? null : target.record_id)
      || participant.responsibility_id !== (investigation ? target.record_id : input.responsibility_id)
      || target.document.current_holder_participant_id !== participant.record_id) throw new Error('Unbound opening preflight')
  return { launch, participant, target, sourceProjectCommit: Number(proposal.source_project_commit) }
}

/** The full current account stays available immediately through the normal
 * participant-authorized reader. Never extract a supposedly neutral summary
 * from the Strategy, the scientific Context or their recommended calls. */
function firstAccount(orientation: MissionHostSnapshot['executive_orientation'], executive: boolean): JsonObject {
  const { handle, lifecycle, effective, autonomous, purpose } = orientation.mission
  return {
    schema_version: 'workstation_control.rh_formulation_opening.v1',
    target: orientation.target,
    mission: { handle, lifecycle, effective, autonomous, purpose },
    ...(executive ? {
      mission_continuation: orientation.current_strategy.mission_continuation,
      continuity: orientation.continuity,
      proof_attention: orientation.proof_attention,
      formal_sessions: orientation.formal_attention.map(({ session_handle, session_state }) => ({ session_handle, session_state })),
      deferred: ['current_strategy', 'scientific_context', 'formal_request_details', 'recommended_calls'],
    } : {}),
    formulation: 'You can compare now or develop your own question first. If a fresh view matters, preserve your initial mathematical statement and the inputs already available to you before comparing. Keep that version distinct from later revisions.',
    compare: { tool: 'rh_mission', arguments: { operation: 'orient', input: {} },
      result: 'result.orientation.scientific_inheritance',
      follow_up: 'Compare the arguments, including any common assumption behind apparent agreement. When interpreting preserved material, optional source_comparisons can relate initial_formulation, inherited_inputs and shared_mechanism to an exact source. Disagreement can remain open.' },
    meaning: 'The comparison call supplies the current full account. Use it before assuming inherited obligations or relying on previous work. Check applicable corrections and exact sources. Messages, corrections, proof duties and shared access continue throughout. No independence is presumed.',
  }
}

type RenderInput = {
  role: ParticipantRole
  launch: OpeningRecord
  target: OpeningRecord
  authorizedContext: unknown
  snapshot: MissionHostSnapshot
  continuity: JsonObject
  assignment: JsonObject
  instruction: string
  request: ManagedParticipantRequest
  workspaceRoot: string
  repoRoot: string
  proposal?: ProspectiveOpening
}

/** Both preview and delivery pass through this renderer. The digest covers
 * the semantic inputs to the transport, excluding the generated execution
 * identity, private page addresses, changing journal cut and digest itself. */
export function renderParticipantOpening(input: RenderInput) {
  const { launch, target, role, snapshot, request, proposal, instruction } = input
  const executive = role === 'role1' || role === 'executive'
  const requested = launch.document.initial_context ?? 'inherited'
  const expected = launch.document.opening_preview_sha256
  const explicit = requested === 'formulate_first' || launch.document.initial_context === 'inherited' || expected !== undefined
  const deferred = requested === 'formulate_first' && (proposal !== undefined || input.authorizedContext === 'formulate_first')
    && (role === 'executive' || role === 'researcher') && launch.document.purpose === 'initial' && target.revision === 1
    && target.document.lifecycle === 'active' && target.document.current_holder_participant_id === launch.document.participant_id
  const effective = deferred ? 'formulate_first' : 'inherited'
  const first = deferred ? firstAccount(snapshot.executive_orientation, executive) : null
  const orientation = executive ? (first ?? snapshot.executive_orientation as unknown as JsonObject) : null
  const assignment = executive ? null : { ...input.assignment, ...(first ? { first_formulation: first } : {}) }
  const { execution_id, ...stable } = input.continuity
  const commit = snapshot.current_state.observed_project_commit
  const resolved = proposal || expected !== undefined
    ? resolveGoalEpochInstructions(request, [input.repoRoot]).developerInstructions : undefined
  const rendered = resolved === undefined ? undefined : participantDigest({
    role, requested, effective, continuity: stable, target_revision: target.revision, orientation, assignment,
    instruction, objective: request.objective, instructions: resolved, tools: request.dynamicTools ?? [],
    ...(request.continuation ? { continuation: request.continuation, initial_input: request.initialInput?.text } : {}),
  })
  // Record the actual delivery, including the ordinary default. This is
  // only an envelope fact. Never reconstruct an older or retained opening
  // from today's defaults, or include this bookkeeping in the preview digest.
  const continuity = { ...input.continuity,
    initial_context_origin: launch.document.initial_context === undefined ? 'default' : 'explicit',
    requested_initial_context: requested, initial_context: effective, target_revision: target.revision,
    observed_project_commit: commit,
    ...(requested !== effective ? { opening_change: 'Current authorization or inherited duties require the ordinary opening.' } : {}),
    ...(expected === undefined ? {} : { opening_preview_sha256: expected, opening_rendered_sha256: rendered,
      opening_preview_match: expected === rendered,
      ...(expected !== rendered ? { preview_change: 'The opening differs from the supplied preview. The actual current delivery applies.' } : {}) }),
  }
  const delivery = orientation
    ? planOpeningDelivery(orientation, continuity, input.workspaceRoot)
    : { initialContextText: JSON.stringify({ participant_continuity: continuity, ...assignment }), portions: [] }
  // A large private header can stay unread. Keep the actual election and any
  // changed basis visible on the root even in the descriptor-only layout.
  const notice = delivery.portions.length && (explicit || proposal)
    ? `\nOpening selection:\n${JSON.stringify({ requested_initial_context: requested, initial_context: effective,
      ...(first ? { formulation: first.formulation, compare: first.compare } : {}),
      ...(expected === undefined ? {} : { opening_preview_match: expected === rendered }) })}` : ''
  const initialContextText = executive
    ? `${delivery.initialContextText}${notice}\nActual assigned purpose:\n${JSON.stringify({ instructions: instruction })}` : delivery.initialContextText
  const preview = proposal ? {
    initial_context: effective, opening_preview_sha256: rendered, organization_project_commit: proposal.sourceProjectCommit,
    observed_project_commit: commit, execution_id_placeholder: execution_id,
    request: { objective: request.objective, initial_context_text: initialContextText,
      ...(request.continuation ? { continuation: request.continuation, initial_input: request.initialInput?.text } : {}),
      developer_instructions: resolved, dynamic_tools: request.dynamicTools ?? [], opening_portions: delivery.portions },
    coverage: 'This is the proposed new root with a fresh private workspace. No prior native thread, helper history or files are attached. Later messages, file transfers, reads, helper results and changes to the mandate or authority are outside this preview. The execution ID and any page handles are illustrative and cannot be used to read live material.',
    ...(first ? { commissioning: 'For a fresh attempt at a missing step, state the question and necessary constraints without suggesting a method or answer. If you supply a countermodel or prior argument, distinguish that starting point from what the investigator develops. Share optional comparisons later when useful.' } : {}),
    use: 'Inspect the wording and names. Include required corrections and duties. Submit the original creation separately, optionally copying opening_preview_sha256 into its input to compare against the actual opening. Current authority and current material always govern.',
  } : undefined
  return { request: { ...request, initialContextText }, portions: [...delivery.portions], preview }
}
