import { createHash } from 'node:crypto'

import type { CodexExecutionObservation } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantDeliveryTarget, ParticipantInputOutcome } from './participant-communications.js'
import type { ParticipantExecutionRecord } from './participant-state.js'

type BoundParticipant = Pick<ParticipantExecutionRecord, 'nativeThreadId' | 'executionId' | 'participantId' | 'launchId'>
export type OpeningParticipant = BoundParticipant & Pick<ParticipantExecutionRecord, 'openingPortions'> &
  { request: Pick<ParticipantExecutionRecord['request'], 'initialContextText'> }

function digest(text: string): string {
  return createHash('sha256').update(text).digest('hex')
}

function policy(value: unknown): 'inherited' | 'formulate_first' | 'unknown' {
  return value === 'inherited' || value === 'formulate_first' ? value : 'unknown'
}

function revision(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null
}

// Read only the Host-owned envelope. Do not search for labels in an assignment,
// an authored treatment or a one-time note. Portioned headers can be available
// privately without having been injected into the root's initial context.
function openingFacts(owner: OpeningParticipant, text: string | null | undefined) {
  if (!text) return null
  try {
    const [heading, body, marker, metadata] = text.split('\n', 4)
    let continuity
    let carrier: 'inline' | 'descriptor' | 'header' | 'first_portion' | 'assignment'
    if (heading === 'Current Executive orientation:' && marker === 'Current Host continuity:') {
      carrier = 'inline'
      continuity = JSON.parse(metadata).host_continuity
    } else if (heading === 'Current Executive opening delivery:') {
      const initial = JSON.parse(body)
      const header = initial.header ?? JSON.parse(owner.openingPortions[0].text)
      if (initial.kind !== 'initial_encounter' || header.kind !== 'header' ||
          initial.schema_version !== 'workstation_control.rh_mission_opening_delivery.v1' ||
          header.snapshot_sha256 !== initial.snapshot_sha256) return null
      carrier = !initial.header ? 'descriptor' : initial.first_treatment_portion ? 'first_portion' : 'header'
      continuity = header.host_continuity
    } else {
      carrier = 'assignment'
      continuity = JSON.parse(heading).participant_continuity
    }
    if (continuity?.schema_version !== 'workstation_control.rh_participant_continuity.v1' ||
        continuity.execution_id !== owner.executionId || continuity.participant_id !== owner.participantId ||
        continuity.launch_id !== owner.launchId) return null
    const purpose: unknown = continuity.launch_purpose
    const origin: unknown = continuity.initial_context_origin
    return { carrier, requested: policy(continuity.requested_initial_context),
      launch_purpose: purpose === 'initial' || purpose === 'succession' ? purpose : 'unknown',
      selection_origin: origin === 'explicit' || origin === 'default' ? origin : 'unknown',
      initial: policy(continuity.initial_context), target_revision: revision(continuity.target_revision),
      preview_match: typeof continuity.opening_preview_match === 'boolean' ? continuity.opening_preview_match : null,
      project_commit: revision(continuity.observed_project_commit) } as const
  } catch { return null }
}

type OpeningFacts = NonNullable<ReturnType<typeof openingFacts>>
export type RetainedOpening = OpeningFacts & { readonly portions: number }

// The Host shares frozen request payloads across control revisions. Parse even
// a large private header only once. Never cache authority or any authored text.
const retained = new WeakMap<OpeningParticipant['request'], {
  participantId: string; executionId: string; launchId: string
  portions: WeakRef<OpeningParticipant['openingPortions']>; facts: RetainedOpening | null
}>()

/** Inspect the envelope kept for this exact execution. A retained request can
 * predate activation. It excludes one-time notes and proves no receipt, read
 * or fresh exposure on resume. Successful starts have separate observations. */
export function retainedOpening(owner: OpeningParticipant): RetainedOpening | null {
  if (!owner.nativeThreadId) return null
  const { request, participantId, executionId, launchId, openingPortions: portions } = owner
  const cached = retained.get(request)
  if (cached && cached.participantId === participantId && cached.executionId === executionId &&
      cached.launchId === launchId && cached.portions.deref() === portions) return cached.facts
  const parsed = openingFacts(owner, request.initialContextText)
  const facts = parsed && Object.freeze({ ...parsed, portions: portions.length })
  if (Object.isFrozen(request) && Object.isFrozen(portions)) {
    retained.set(request, { participantId, executionId, launchId, portions: new WeakRef(portions), facts })
  }
  return facts
}

function receipt(owner: BoundParticipant, threadId: string, action: 'opening' | 'correspondence',
  status: string, reference: string, data: Record<string, unknown>): CodexExecutionObservation {
  return {
    phase: 'processed', kind: 'work', source_method: 'rh_mission/participant_exposure',
    received_at: new Date().toISOString(), source_time: null, caused_by: null,
    identity: { root_thread_id: owner.nativeThreadId, thread_id: threadId, parent_thread_id: null,
      turn_id: null, item_id: null, operation_id: reference },
    summary: 'Participant delivery receipt', details: { action, status },
    contents: [{ field: 'result', text: JSON.stringify({ participant_sha256: digest(owner.participantId), ...data }),
      complete: true, update_mode: 'snapshot',
      content_key: `participant-exposure:${owner.executionId}:${action}:${reference}:${status}` }],
  }
}

/** Only after successful startup. Retained resume may reuse its original session
 * without injecting anything. Never turn an opening policy into a freshness claim. */
export function openingObservation(owner: OpeningParticipant, resumed: boolean, override?: string | null) {
  if (!owner.nativeThreadId) return null
  const text = override === undefined ? owner.request.initialContextText : override
  const facts = openingFacts(owner, text)
  return receipt(owner, owner.nativeThreadId, 'opening', resumed ? 'continuation' : 'initial', digest(owner.launchId), {
    ...(facts ?? { carrier: 'unknown', requested: 'unknown', initial: 'unknown' }),
    portions: owner.openingPortions.length, initial_sha256: !resumed && text ? digest(text) : null,
  })
}

/** The native input receipt identifies the recipient. A stored outbound
 * message, helper's own work or a sender's report cannot substitute for it. */
export function correspondenceObservation(owner: BoundParticipant | null | undefined,
  target: ParticipantDeliveryTarget, deliveryId: string, outcome: ParticipantInputOutcome, reconciled: boolean) {
  if (!owner?.nativeThreadId || owner.executionId !== target.executionId ||
      owner.participantId !== target.participantId || outcome.deliveryId && outcome.deliveryId !== deliveryId) return null
  const channel = deliveryId.startsWith('participant-mail:') ? 'mail'
    : deliveryId.startsWith('org-notice:') ? 'organization'
    : deliveryId.startsWith('stopped-scientific-call:') ? 'submission_notice' : 'notice'
  return receipt(owner, target.nativeThreadId, 'correspondence', outcome.state, digest(deliveryId), { channel, reconciled })
}
