import type { JsonObject } from './mission-bridge.js'

/** Researcher-supplied design facts travel with the immutable plan. They
 * never enter the command environment, create Core links, certify a proof
 * or grant access to the work of any participant. */
type Count = number | string
interface Pilot {
  units: Count
  elapsedMs: Count
  bytesTouched?: Count
  liveEntries?: Count
  layerBytes?: Count
}
interface Projection {
  unit: string
  targetUnits: Count
  liveEntries?: Count
  minimumEntryBytes?: Count
  overlapBytes?: Count
  residentBytes?: Count
  outputBytes?: Count
  pilots?: Pilot[]
}
export interface CalculationDesign {
  decision?: string
  dependencies?: { id: string; revision: number; payload_sha256: string }[]
  consumers?: string[]
  alternatives?: string[]
  projection?: Projection
}

const invalid = 'calculation_design_invalid'
function check(ok: unknown): asserts ok {
  if (!ok) throw new Error(invalid)
}
function fields(value: unknown, names: string[]): asserts value is JsonObject {
  check(typeof value === 'object' && value !== null && !Array.isArray(value))
  const keys = Object.keys(value)
  check(keys.length && keys.every(key => names.includes(key)))
}
function text(value: unknown): asserts value is string {
  check(typeof value === 'string' && value.trim() && !value.includes('\0'))
}
export function calculationCount(value: unknown): bigint {
  if (typeof value === 'number' && Number.isSafeInteger(value) && value >= 0) return BigInt(value)
  if (typeof value === 'string' && /^(0|[1-9][0-9]{0,255})$/.test(value)) return BigInt(value)
  throw new Error(invalid)
}

function validateProjection(p: unknown): void {
  fields(p, ['unit', 'targetUnits', 'liveEntries', 'minimumEntryBytes', 'overlapBytes', 'residentBytes', 'outputBytes', 'pilots'])
  text(p.unit)
  const units = calculationCount(p.targetUnits)
  check(units > 0n)
  if (p.liveEntries !== undefined) check(calculationCount(p.liveEntries) > 0n)
  if (p.minimumEntryBytes !== undefined) check(p.liveEntries !== undefined && calculationCount(p.minimumEntryBytes) > 0n)
  if (p.overlapBytes !== undefined) check(p.liveEntries !== undefined && calculationCount(p.overlapBytes) >= 0n)
  if (p.residentBytes !== undefined) check(calculationCount(p.residentBytes) <= calculationCount(p.overlapBytes))
  if (p.outputBytes !== undefined) calculationCount(p.outputBytes)
  if (p.pilots === undefined) return
  check(Array.isArray(p.pilots) && p.pilots.length > 0 && p.pilots.length <= 2)
  let previous = 0n
  for (const pilot of p.pilots) {
    fields(pilot, ['units', 'elapsedMs', 'bytesTouched', 'liveEntries', 'layerBytes'])
    const size = calculationCount(pilot.units)
    check(previous < size && size <= units && calculationCount(pilot.elapsedMs) > 0n)
    if (pilot.layerBytes !== undefined || pilot.liveEntries !== undefined) {
      check(p.liveEntries !== undefined && calculationCount(pilot.liveEntries) > 0n && calculationCount(pilot.layerBytes) > 0n)
    }
    if (pilot.bytesTouched !== undefined) calculationCount(pilot.bytesTouched)
    previous = size
  }
}

/** Bound descriptive input as part of the existing plan budget. Preserve
 * numbers vs decimal strings on replay, including large exact counts. */
export function parseCalculationDesign(input: unknown, byteLimit: number): CalculationDesign {
  fields(input, ['decision', 'dependencies', 'consumers', 'alternatives', 'projection'])
  if (input.decision !== undefined) text(input.decision)
  for (const key of ['consumers', 'alternatives']) {
    const values = input[key]
    if (values === undefined) continue
    check(Array.isArray(values))
    for (const value of values) text(value)
  }
  if (input.dependencies !== undefined) {
    check(Array.isArray(input.dependencies))
    for (const ref of input.dependencies) {
      fields(ref, ['id', 'revision', 'payload_sha256'])
      text(ref.id)
      check(Number.isSafeInteger(ref.revision) && Number(ref.revision) > 0)
      check(typeof ref.payload_sha256 === 'string' && /^[0-9a-f]{64}$/.test(ref.payload_sha256))
    }
  }
  if (input.projection !== undefined) validateProjection(input.projection)
  check(Buffer.byteLength(JSON.stringify(input)) <= byteLimit)
  return structuredClone(input) as CalculationDesign
}

export function scaleUp(quantity: bigint, target: bigint, measured: bigint): bigint {
  return (quantity * target + measured - 1n) / measured
}
function observed(n: unknown): bigint | null {
  return typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 ? BigInt(n) : null
}
function resource(value: unknown): JsonObject | null {
  if (value && typeof value === 'object' && (value as JsonObject).state === 'observed') return value as JsonObject
  return null
}
function exceeds(demand: bigint, budget: bigint | null): boolean | null {
  return budget === null ? null : demand > budget
}
function comparePilot(first: Pilot, second: Pilot) {
  // Compare rates by cross-multiplication. A larger run is an independent
  // check of the first pilot's scale assumption, not a timing tolerance.
  const compare = (a: Count, b: Count, sizeA: Count, sizeB: Count) => {
    const left = BigInt(a) * BigInt(sizeB), right = BigInt(b) * BigInt(sizeA)
    return { predictedAtSecond: String(scaleUp(BigInt(a), BigInt(sizeB), BigInt(sizeA))),
      measuredAtSecond: String(b), perUnitChange: right === left ? 'unchanged' : right > left ? 'increased' : 'decreased' }
  }
  return {
    workGrowth: { first: String(first.units), second: String(second.units) },
    elapsedMs: compare(first.elapsedMs, second.elapsedMs, first.units, second.units),
    bytesTouched: first.bytesTouched !== undefined && second.bytesTouched !== undefined
      ? compare(first.bytesTouched, second.bytesTouched, first.units, second.units) : null,
    layerBytes: first.layerBytes !== undefined && second.layerBytes !== undefined
      && first.liveEntries !== undefined && second.liveEntries !== undefined && BigInt(second.liveEntries) > BigInt(first.liveEntries)
      ? compare(first.layerBytes, second.layerBytes, first.liveEntries, second.liveEntries) : null,
  }
}

/** Fresh hardware observations are always separate from supplied bounds
 * and forecasts. Only preview compares additional demand to free space.
 * During the run some of those allocations may already be resident. */
export function calculationDesignAssessment(design: CalculationDesign, storage: JsonObject, progress?: JsonObject) {
  const phase = progress === undefined ? 'preview' : 'read'
  const p = design.projection
  if (!p) return { phase, projection: null }
  const memory = resource(storage.sharedMemory)
  const total = observed(memory?.totalBytes)
  const available = phase === 'preview' ? observed(memory?.availableBytes) : null
  const units = BigInt(p.targetUnits)
  const entries = p.liveEntries !== undefined ? BigInt(p.liveEntries) : null
  const overlap = BigInt(p.overlapBytes ?? 0)
  const resident = BigInt(p.residentBytes ?? 0)
  const lower = entries !== null && p.minimumEntryBytes !== undefined ? entries * BigInt(p.minimumEntryBytes) : null
  const pilots = p.pilots ?? []
  const checkScale = pilots.length === 2 ? comparePilot(pilots[0], pilots[1]) : null
  const matchesProgress = progress?.state === 'reported' && p.unit === progress.unit && units === observed(progress.total)
  const observedCompleted = matchesProgress ? observed(progress?.completed) : null
  const nextWork = observedCompleted !== null && observedCompleted <= units ? units - observedCompleted : null
  const forecasts = pilots.map(pilot => {
    const measured = BigInt(pilot.units)
    const layer = entries !== null && pilot.layerBytes !== undefined && pilot.liveEntries !== undefined
      ? scaleUp(BigInt(pilot.layerBytes), entries, BigInt(pilot.liveEntries)) : null
    return {
      pilotUnits: String(measured),
      elapsedMs: String(scaleUp(BigInt(pilot.elapsedMs), units, measured)),
      remainingAtPilotMs: nextWork === null || progress?.failureCode !== undefined ? null
        : String(scaleUp(BigInt(pilot.elapsedMs), nextWork, measured)),
      bytesTouched: pilot.bytesTouched !== undefined ? String(scaleUp(BigInt(pilot.bytesTouched), units, measured)) : null,
      layer: layer === null ? null : {
        projectedBytes: String(layer),
        belowDeclaredMinimum: p.minimumEntryBytes === undefined ? null
          : BigInt(pilot.layerBytes!) < BigInt(pilot.liveEntries!) * BigInt(p.minimumEntryBytes),
        plusDeclaredOverlapBytes: String(layer + overlap),
        exceedsGuestTotal: exceeds(layer + overlap, total),
        additionalBytesAtPreview: phase === 'preview' ? String(layer + overlap - resident) : null,
        exceedsObservedAvailable: exceeds(layer + overlap - resident, available),
      },
    }
  })
  const output = p.outputBytes === undefined ? null : BigInt(p.outputBytes)
  const conditionalMinimumExceedsGuest = lower === null ? null : exceeds(lower, total)
  const projection = {
    unit: p.unit, targetUnits: String(units),
    remainingUnitsAtSample: nextWork === null ? null : String(nextWork),
    matchesReportedDomain: progress?.state === 'reported' ? matchesProgress : null,
    minimumLayer: lower === null ? null : {
      bytes: String(lower), exceedsGuestTotal: conditionalMinimumExceedsGuest,
      inequality: String(entries) + ' entries × ' + String(p.minimumEntryBytes) + ' bytes per entry = '
        + String(lower) + ' bytes required if those entries and that representation must coexist.'
        + (total === null ? '' : ' Observed guest RAM is ' + String(total) + ' bytes.'),
    },
    forecastFromEachPilot: forecasts,
    firstPilotAtLargerScale: checkScale,
    output: output === null ? null : {
      bytes: String(output),
      exceedsWorkspaceAvailable: phase === 'preview' ? exceeds(output, observed(storage.workspaceAvailableBytes)) : null,
      exceedsPhysicalAvailable: phase === 'preview' ? exceeds(output, observed(resource(storage.physical)?.physicalAvailableBytes)) : null,
    },
    basis: 'Forecasts scale time and traffic by work units, layer storage by live entries, all rounded up. Only supplied overlap is added. A pilot is no guarantee. Missing comparisons are unknown.'
      + (phase === 'read' ? ' Forecasts cover the declared domain from the start. Consult progress for remaining time. Recheck additional demand with a fresh preview to avoid counting allocations twice.' : ''),
    guidance: conditionalMinimumExceedsGuest
      ? 'The declared layer alone exceeds observed guest RAM. Check the bound and change that representation before attempting an in-memory run. The question remains open. Pursue a mathematical reduction and a different implementation in parallel where useful.'
      : 'Recheck scaling at larger inputs and account for simultaneous jobs, scratch, copies and persistent output. Review other users before changing a live run.',
  }
  return { phase, projection }
}

export const calculationDesignUsage = {
  scope: 'Optional. For a preview without launch use action=usage with plan={design:{...}}. Keep the same design inside plan for register or launch. Read diagnostics.design beside progress and the original plan. Declarations do not authorize an action, attest a reference or change a running job.',
  fields: 'Any of decision (what the result changes), dependencies (list of {id,revision,payload_sha256} with positive revision and lower-case hex digest), consumers (other users), alternatives (other approaches) and projection. Use text lists for consumers and alternatives. Put the objective in the registration purpose.',
  projection: 'Use unit and targetUnits for the full domain. For a simultaneous layer add liveEntries, minimumEntryBytes if justified, other overlapBytes including scratch and its residentBytes. outputBytes is additional persistent storage. Larger counts must be decimal strings.',
  pilots: 'Optionally add projection.pilots, one or two comparable runs with increasing units up to targetUnits. Supply units and elapsedMs, optionally bytesTouched and the pair liveEntries and layerBytes. Check the prediction against the larger run. Use positive integers for units, times and measured layers.',
  example: { action: 'usage', plan: { design: { projection: {
    unit: 'blocks', targetUnits: 10000, liveEntries: '1000000000000', minimumEntryBytes: 8,
    pilots: [{ units: 2, elapsedMs: 1, liveEntries: 10, layerBytes: 80 }, { units: 8, elapsedMs: 7, liveEntries: 45, layerBytes: 450 }],
  } } } },
}
