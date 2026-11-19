import { createHash } from 'node:crypto'

import type { JsonObject } from './mission-bridge.js'

// Reuse the existing Host inline carrier ceiling; this is not an exact model
// token-fit claim or a scientific preference for a smaller opening account.
const INLINE_BYTES = 512 * 1024
const INITIAL_BYTES = 64 * 1024
const PORTION_BYTES = 32 * 1024
const SCHEMA = 'workstation_control.rh_mission_opening_delivery.v1'
const UUID_NAMESPACE = Buffer.from('6ba7b8109dad11d180b400c04fd430c8', 'hex')
const TREATMENTS_PATH = '/executive_orientation/scientific_context/treatments'

export type OpeningDeliveryPlan = Readonly<{
  initialContextText: string
  portions: ReadonlyArray<Readonly<{ handle: string; text: string }>>
}>

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function bytes(text: string): number {
  return Buffer.byteLength(text, 'utf8')
}

function handleFor(workspaceRoot: string, snapshot: string, part: string): string {
  // RFC 4122 name UUID; opaque transport identity, never a scientific identity.
  const digest = createHash('sha1').update(UUID_NAMESPACE)
    .update(`rh-mission-opening\0${workspaceRoot}\0${snapshot}\0${part}`, 'utf8').digest()
  digest[6] = (digest[6]! & 0x0f) | 0x50
  digest[8] = (digest[8]! & 0x3f) | 0x80
  const value = digest.subarray(0, 16).toString('hex')
  return `opening-result.${value.slice(0, 8)}-${value.slice(8, 12)}-${value.slice(12, 16)}-${value.slice(16, 20)}-${value.slice(20)}`
}

function readCall(handle: string) {
  return { tool: 'rh_mission_page', arguments: { handle, offset: 0 } }
}

/** Exact Mission revision already supplied by an immutable executive opening, in either delivery layout. */
export function openingMissionHandle(initialText?: string | null): string | undefined {
  if (!initialText) return undefined
  const end = initialText.indexOf('\n')
  const heading = initialText.slice(0, end)
  if (heading !== 'Current Executive orientation:' && heading !== 'Current Executive opening delivery:') return undefined
  const next = initialText.indexOf('\n', end + 1)
  try {
    const body: unknown = JSON.parse(initialText.slice(end + 1, next < 0 ? undefined : next))
    if (!isRecord(body)) return undefined
    if (heading === 'Current Executive orientation:') {
      const orientation = body.executive_orientation
      if (isRecord(orientation) && isRecord(orientation.mission) && typeof orientation.mission.handle === 'string') {
        return orientation.mission.handle
      }
    } else if (body.schema_version === SCHEMA && body.kind === 'initial_encounter' &&
        isRecord(body.header_location) && typeof body.header_location.mission_handle === 'string') {
      return body.header_location.mission_handle
    }
  } catch {
    // An unrecognized historical opening cannot establish delivery of the current purpose.
  }
  return undefined
}

/**
 * Divide one already-selected snapshot for transport, without choosing science.
 * The Host registers every returned portion under the actual root/Epoch before
 * injecting initialContextText. Existing private paging owns custody/lifetime.
 * Byte sizes are transport bounds, not a token count or a readiness criterion.
 */
export function planOpeningDelivery(
  orientation: JsonObject,
  continuity: JsonObject,
  workspaceRoot: string,
): OpeningDeliveryPlan {
  const original = { executive_orientation: orientation, host_continuity: continuity }
  const legacy = `Current Executive orientation:\n${JSON.stringify({ executive_orientation: orientation })}\nCurrent Host continuity:\n${JSON.stringify({ host_continuity: continuity })}`
  if (bytes(legacy) <= INLINE_BYTES) return { initialContextText: legacy, portions: [] }

  const snapshot = createHash('sha256').update(JSON.stringify(original), 'utf8').digest('hex')
  const headerHandle = handleFor(workspaceRoot, snapshot, 'header')
  const manifestHandle = handleFor(workspaceRoot, snapshot, 'manifest')
  const science = isRecord(orientation.scientific_context) ? orientation.scientific_context : null
  const treatments = science && Array.isArray(science.treatments) ? science.treatments : []
  // Preserve every header value. Only this explicit array is supplied separately.
  const scientificHeader = science ? { ...science } : null
  if (scientificHeader && Array.isArray(scientificHeader.treatments)) delete scientificHeader.treatments
  const headerOrientation = scientificHeader
    ? { ...orientation, scientific_context: scientificHeader }
    : { ...orientation }
  const rootQualifications: JsonObject = {}
  if (science) {
    for (const field of ['binding', 'root_reference', 'purpose', 'question', 'known_omissions',
      'restricted_uses', 'restrictions', 'independence_treatment']) {
      if (Object.hasOwn(science, field)) rootQualifications[field] = science[field]
    }
  }
  const common = {
    schema_version: SCHEMA,
    transport: 'host_private_opening_portions',
    snapshot_sha256: snapshot,
    reference_meaning: 'Original orientation-relative qualification_ref paths retain their original meaning. Resolve them against the complete executive_orientation assembled from this same snapshot header and treatments, not against a portion wrapper or a newer orientation.',
  }
  const header = {
    ...common,
    kind: 'header',
    executive_orientation: headerOrientation,
    host_continuity: continuity,
    separated_array: science && Array.isArray(science.treatments)
      ? { original_path: TREATMENTS_PATH, total_items: treatments.length }
      : null,
    treatment_manifest_call: readCall(manifestHandle),
  }
  const portions: Array<{ handle: string; text: string }> = [
    { handle: headerHandle, text: JSON.stringify(header) },
  ]
  const descriptors: JsonObject[] = []
  const treatmentPortions: JsonObject[] = []
  const treatmentPart = (items: unknown[], start: number): JsonObject => ({
    ...common,
    kind: 'scientific_treatments',
    original_path: TREATMENTS_PATH,
    start_index: start,
    end_index_exclusive: start + items.length,
    total_items: treatments.length,
    root_qualifications: rootQualifications,
    header_call: readCall(headerHandle),
    source_changes_location: {
      header_call: readCall(headerHandle),
      original_path: '/executive_orientation/scientific_context/source_changes',
    },
    treatments: items,
  })
  const retain = (items: unknown[], start: number): void => {
    const part = treatmentPart(items, start)
    const text = JSON.stringify(part)
    const handle = handleFor(workspaceRoot, snapshot, `treatments:${start}:${start + items.length}`)
    portions.push({ handle, text })
    treatmentPortions.push(part)
    descriptors.push({
      original_path: TREATMENTS_PATH,
      start_index: start,
      end_index_exclusive: start + items.length,
      utf8_bytes: bytes(text),
      read_call: readCall(handle),
    })
  }
  let current: unknown[] = []
  let start = 0
  for (const treatment of treatments) {
    const next = [...current, treatment]
    if (current.length > 0 && bytes(JSON.stringify(treatmentPart(next, start))) > PORTION_BYTES) {
      retain(current, start)
      start += current.length
      current = []
    }
    current.push(treatment)
  }
  if (current.length > 0) retain(current, start)
  // An indivisible large treatment or enclosing qualification stays complete in
  // its private JSON file. The existing UTF-8 pager delivers it over several
  // calls, truthfully incomplete until its final page; it is never shortened.
  const manifest = {
    ...common,
    kind: 'manifest',
    header_call: readCall(headerHandle),
    total_treatments: treatments.length,
    portions: descriptors,
    meaning: 'Every portion is available now. Positions describe transport, not priority, scientific completeness, comprehension or permission to commit. Portion calls return this exact selected snapshot; deliberate current-source reads are separate.',
  }
  portions.push({ handle: manifestHandle, text: JSON.stringify(manifest) })

  const initial: JsonObject = {
    ...common,
    kind: 'initial_encounter',
    delivery: 'selected_account_in_portions',
    complete_orientation_in_this_message: false,
    header_call: readCall(headerHandle),
    manifest_call: readCall(manifestHandle),
    total_treatments: treatments.length,
    meaning: 'This is transport of the complete selected account, not a shorter scientific replacement. Content absent from this message remains available through the exact calls. Do not treat a descriptor, unrequested portion or partial JSON page as the mathematics itself. Use needed portions and wider research sources with the scientific opening instructions; no all-portions-read readiness gate is imposed.',
  }
  const render = () => `Current Executive opening delivery:\n${JSON.stringify(initial)}`
  // A huge header is also deliverable. Retain only small factual selectors here;
  // its complete Strategy, purpose, restrictions and source changes stay at the
  // exact header call. No prose summary or presumed scientific understanding.
  const locator: JsonObject = {}
  for (const [key, value] of [
    ['mission_handle', isRecord(orientation.mission) ? orientation.mission.handle : undefined],
    ['strategy_handle', isRecord(orientation.current_strategy) ? orientation.current_strategy.handle : undefined],
    ['scientific_context_state', science?.state],
  ] as const) {
    if (typeof value === 'string' && bytes(value) <= 4096) locator[key] = value
  }
  initial.header_location = locator
  initial.header = header
  if (bytes(render()) > INITIAL_BYTES) delete initial.header
  if (initial.header !== undefined && treatmentPortions.length > 0) {
    initial.first_treatment_portion = treatmentPortions[0]
    if (bytes(render()) > INITIAL_BYTES) delete initial.first_treatment_portion
  }
  initial.treatment_portions = descriptors
  if (bytes(render()) > INITIAL_BYTES) delete initial.treatment_portions
  return { initialContextText: render(), portions }
}
