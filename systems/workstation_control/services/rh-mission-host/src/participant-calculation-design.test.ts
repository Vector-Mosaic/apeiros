import assert from 'node:assert/strict'
import test from 'node:test'

import { calculationDesignAssessment, parseCalculationDesign } from './participant-calculation-design.js'

const storage = {
  sharedMemory: { state: 'observed', availableBytes: 131, totalBytes: 192 },
  workspaceAvailableBytes: 500,
  physical: { state: 'observed', physicalAvailableBytes: 499 },
}
const pilots = [
  { units: 3, elapsedMs: 7, layerBytes: 5, liveEntries: 3, bytesTouched: 41 },
  { units: 5, elapsedMs: 13, layerBytes: 10, liveEntries: 5, bytesTouched: 50 },
]
const projection = {
  unit: 'states', targetUnits: 100, liveEntries: 64, minimumEntryBytes: 2,
  overlapBytes: 13, residentBytes: 9, outputBytes: 500, pilots,
}
const parse = (value: unknown) => parseCalculationDesign(value, 64 * 1024)
const design = parse({ projection })

test('compares a first pilot with a larger one and keeps work, memory, traffic and persistence independent', () => {
  const q = calculationDesignAssessment(design, storage).projection!
  assert.deepEqual(q.firstPilotAtLargerScale?.elapsedMs,
    { predictedAtSecond: '12', measuredAtSecond: '13', perUnitChange: 'increased' })
  assert.equal(q.firstPilotAtLargerScale?.layerBytes?.perUnitChange, 'increased')
  assert.equal(q.firstPilotAtLargerScale?.bytesTouched?.perUnitChange, 'decreased')
  assert.deepEqual(q.output, { bytes: '500', exceedsWorkspaceAvailable: false, exceedsPhysicalAvailable: true })
  assert.equal(q.minimumLayer?.bytes, '128')
  assert.equal(q.minimumLayer?.exceedsGuestTotal, false)
  const [first, second] = q.forecastFromEachPilot
  assert.equal(first.elapsedMs, '234')
  assert.equal(first.bytesTouched, '1367')
  assert.equal(first.layer?.projectedBytes, '107')
  assert.equal(first.layer?.belowDeclaredMinimum, true)
  assert.equal(first.layer?.exceedsObservedAvailable, false)
  assert.equal(second.layer?.belowDeclaredMinimum, false)
  assert.equal(second.layer?.plusDeclaredOverlapBytes, '141')
  assert.equal(second.layer?.additionalBytesAtPreview, '132')
  assert.equal(second.layer?.exceedsObservedAvailable, true)
  assert.equal(q.remainingUnitsAtSample, null)
})

test('a conditional memory obstruction can exceed safe integer range without confusing it with a failed proof', () => {
  const measurement = parse({ projection: {
    unit: 'nodes', targetUnits: '1208925819614629174706176',
    liveEntries: '1208925819614629174706176', minimumEntryBytes: 8,
  } })
  const q = calculationDesignAssessment(measurement, storage).projection!
  assert.equal(q.minimumLayer?.bytes, '9671406556917033397649408')
  assert.equal(q.minimumLayer?.exceedsGuestTotal, true)
  assert.match(q.minimumLayer!.inequality, /1208925819614629174706176 entries/)
  assert.match(q.guidance, /question remains open/)
  assert.deepEqual(q.forecastFromEachPilot, [])
  assert.equal(q.firstPilotAtLargerScale, null)
  assert.equal(q.output, null)
  const missing = calculationDesignAssessment(measurement, { sharedMemory: { state: 'unavailable', totalBytes: 20 } })
  assert.equal(missing.projection?.minimumLayer?.exceedsGuestTotal, null)
  assert.ok(JSON.stringify(missing))
})

test('unknown storage and incomplete or inconsistent pilots stay uncertain', () => {
  const first = { units: 1, elapsedMs: 3 }
  const q = calculationDesignAssessment(parse({ projection: { ...projection, pilots: [first] } }), {}).projection!
  assert.equal(q.output?.exceedsWorkspaceAvailable, null)
  assert.equal(q.output?.exceedsPhysicalAvailable, null)
  assert.equal(q.firstPilotAtLargerScale, null)
  assert.equal(q.forecastFromEachPilot[0].layer, null)
  assert.equal(q.forecastFromEachPilot[0].bytesTouched, null)
  const flat = { ...pilots[1], liveEntries: 3, layerBytes: 11 }
  const b = calculationDesignAssessment(parse({ projection: { ...projection, pilots: [pilots[0], flat] } }), {}).projection!
  assert.equal(b.firstPilotAtLargerScale?.layerBytes, null, 'more work did not test a larger layer')
  assert.equal(b.forecastFromEachPilot[1].layer?.exceedsObservedAvailable, null)
  assert.equal(calculationDesignAssessment(parse({ decision: 'Recover the missed case.' }), {}).projection, null)
})

test('reads compare matched progress with declared work and never count resident job costs twice', () => {
  const reported = { state: 'reported', unit: 'states', total: 100, completed: 75 }
  const read = calculationDesignAssessment(design, storage, reported).projection!
  assert.equal(read.remainingUnitsAtSample, '25')
  assert.equal(read.forecastFromEachPilot[0].remainingAtPilotMs, '59')
  assert.equal(read.forecastFromEachPilot[1].remainingAtPilotMs, '65')
  assert.equal(read.forecastFromEachPilot[1].layer?.additionalBytesAtPreview, null)
  assert.equal(read.forecastFromEachPilot[1].layer?.exceedsObservedAvailable, null)
  assert.equal(read.output?.exceedsPhysicalAvailable, null)
  for (const change of [{ unit: 'rows' }, { total: 107 }, { state: 'binding_mismatch' }, { failureCode: 'check_failed' }]) {
    const status = calculationDesignAssessment(design, storage, { ...reported, ...change }).projection!
    assert.equal(status.forecastFromEachPilot[0].remainingAtPilotMs, null)
  }
})

test('reject malformed, over-budget, lossy and ambiguous input before comparing', () => {
  const bad = (input: unknown) => assert.throws(() => parse(input), /calculation_design_invalid/)
  for (const targetUnits of [0, -1, '1e12', '0xA', 2 ** 53, '0', '1'.repeat(257), 1.2, true]) {
    bad({ projection: { ...projection, targetUnits } })
  }
  for (const change of [
    { extra: true }, { outputBytes: null }, { liveEntries: undefined }, { residentBytes: 14 },
    { pilots: [] }, { pilots: [pilots[0], pilots[0]] }, { pilots: [...pilots, pilots[0]] },
    { pilots: [{ units: 1, elapsedMs: 1, layerBytes: 4 }] }, { pilots: [{ units: 1, elapsedMs: 0 }] },
    { pilots: [{ units: 101, elapsedMs: 3 }] }, { pilots: [{ ...pilots[0], untrusted: true }] },
  ]) bad({ projection: { ...projection, ...change } })
  for (const input of [null, {}, { decision: ' ' }, { decision: 'a'.repeat(65536) }, { consumers: 'all' },
    { consumers: [null] }, { alternatives: [''] }, { dependencies: [{ id: 'A', revision: 1, payload_sha256: '' }] },
    { authority: true }, { projection, launch: true }]) bad(input)
})
