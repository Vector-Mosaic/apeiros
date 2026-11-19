import assert from 'node:assert/strict'
import test from 'node:test'

import type { JsonObject } from './mission-bridge.js'
import { openingMissionHandle, planOpeningDelivery } from './opening-delivery.js'

function fixture(count = 72): JsonObject {
  return {
    schema_version: 'mathematical_research.executive_orientation.v3',
    mission: { handle: 'mission:rh@3', purpose: 'Establish RH with an independently checkable argument.' },
    current_strategy: { handle: 'strategy:rh@17', integrated_comparison: 'The current choice remains provisional.' },
    scientific_context: {
      state: 'available', binding: 'science', root_reference: { identity: 'science', revision: 7, payload_sha256: 'a'.repeat(64) },
      purpose: 'Accumulate useful mathematics.', question: 'Which conditions actually compose?',
      known_omissions: ['Uniformity remains unresolved.'], restricted_uses: ['Finite cases do not establish RH.'],
      restrictions: ['Retain the positive-gap assumption.'], independence_treatment: { status: 'not_independently_reviewed' },
      treatments: Array.from({ length: count }, (_, index) => ({
        context_reference: { identity: index % 2 ? 'deeper' : 'science', revision: 7 },
        treatment_id: `treatment-${index}`,
        ...(index % 2 ? { context_qualifications: { restrictions: ['Only fixed order.'], known_omissions: ['Endpoint open.'] } } : {}),
        content: {
          question: `Question ${index}`, account: `Qualified mathematics ${index}: δ→0, ζ(s), 🙂. ${'Exact retained argument. '.repeat(400)}`,
          qualifications: ['The constant may depend on the parameter.'],
          sources: [{ reference: { identity: 'unexpanded', revision: 2 }, roles: ['recognition'], selection: null }],
        },
      })),
      source_changes: [
        { qualification: { restriction: 'The correction is conditional.' }, qualification_ref: null },
        { qualification: null, qualification_ref: '#/scientific_context/source_changes/0/qualification' },
      ],
      unavailable: [],
    },
  }
}

function parsed(plan: ReturnType<typeof planOpeningDelivery>) {
  return plan.portions.map(({ handle, text }) => ({ handle, body: JSON.parse(text) }))
}

function initial(plan: ReturnType<typeof planOpeningDelivery>) {
  return JSON.parse(plan.initialContextText.split('\n').slice(1).join('\n'))
}

test('small opening retains the exact established text without transport files', () => {
  const orientation = { mission: { purpose: 'RH' }, scientific_context: { treatments: [] } }
  const continuity = { notices: ['A retained custody notice.'] }
  const plan = planOpeningDelivery(orientation, continuity, '/goal/one')
  assert.equal(plan.initialContextText, `Current Executive orientation:\n${JSON.stringify({ executive_orientation: orientation })}\nCurrent Host continuity:\n${JSON.stringify({ host_continuity: continuity })}`)
  assert.deepEqual(plan.portions, [])
})

test('retained opening identifies the exact Mission revision in either layout, independently of assignment text', () => {
  for (const treatments of [1, 72]) {
    const plan = planOpeningDelivery(fixture(treatments), {}, '/goal/original')
    assert.equal(openingMissionHandle(plan.initialContextText + '\nActual assigned purpose:\n{"instructions":"mission:rh@8"}'), 'mission:rh@3')
  }
  assert.equal(openingMissionHandle('An earlier unstructured opening with mission:rh@3'), undefined)
})

test('a fitting substantial account remains complete inline above the progressive envelope size', () => {
  const orientation = fixture(8)
  const continuity = { notices: ['Retain the full inherited account.'] }
  const expected = `Current Executive orientation:\n${JSON.stringify({ executive_orientation: orientation })}\nCurrent Host continuity:\n${JSON.stringify({ host_continuity: continuity })}`
  assert.ok(Buffer.byteLength(expected) >= 70 * 1024)
  assert.ok(Buffer.byteLength(expected) <= 100 * 1024)
  const plan = planOpeningDelivery(orientation, continuity, '/goal/substantial-inline')
  assert.equal(plan.initialContextText, expected)
  assert.deepEqual(plan.portions, [])
})

test('large opening reassembles all exact science and continuity without recursive source expansion', () => {
  const orientation = fixture()
  const before = JSON.stringify(orientation)
  const continuity = { notices: [{ id: 'custody-1', meaning: 'Still unresolved.' }] }
  const plan = planOpeningDelivery(orientation, continuity, '/goal/one')
  const all = parsed(plan)
  const header = all.find(({ body }) => body.kind === 'header')!.body
  const pieces = all.filter(({ body }) => body.kind === 'scientific_treatments')
  const restored = structuredClone(header.executive_orientation)
  restored.scientific_context.treatments = pieces.flatMap(({ body }) => body.treatments)
  assert.deepEqual(restored, orientation)
  assert.deepEqual(header.host_continuity, continuity)
  assert.equal(JSON.stringify(orientation), before)
  assert.ok(pieces.length > 1)
  let offset = 0
  for (const { body } of pieces) {
    assert.equal(body.start_index, offset)
    offset += body.treatments.length
    assert.equal(body.end_index_exclusive, offset)
    assert.deepEqual(body.root_qualifications.restrictions, ['Retain the positive-gap assumption.'])
    assert.equal(body.original_path, '/executive_orientation/scientific_context/treatments')
    assert.equal(body.treatments[0].content.sources[0].reference.identity, 'unexpanded')
    assert.ok(Buffer.byteLength(JSON.stringify(body)) <= 32 * 1024)
  }
  assert.equal(offset, ((orientation.scientific_context as JsonObject).treatments as unknown[]).length)
  assert.equal(header.executive_orientation.scientific_context.source_changes[1].qualification_ref,
    '#/scientific_context/source_changes/0/qualification')
  assert.match(header.reference_meaning, /original meaning/)
  const encounter = initial(plan)
  assert.equal(encounter.complete_orientation_in_this_message, false)
  assert.ok(encounter.header)
  assert.ok(encounter.first_treatment_portion.treatments.length > 0)
  assert.deepEqual(encounter.header.executive_orientation.current_strategy, orientation.current_strategy)
  assert.ok(Buffer.byteLength(plan.initialContextText) <= 64 * 1024)
  for (const descriptor of encounter.treatment_portions) {
    assert.equal(descriptor.read_call.tool, 'rh_mission_page')
    assert.equal(descriptor.read_call.arguments.offset, 0)
    assert.ok(all.some(({ handle }) => handle === descriptor.read_call.arguments.handle))
  }
})

test('handles are stable name UUIDs bound to workspace and exact snapshot', () => {
  const orientation = fixture()
  const a = planOpeningDelivery(orientation, {}, '/goal/one')
  assert.deepEqual(a, planOpeningDelivery(orientation, {}, '/goal/one'))
  const handles = a.portions.map(({ handle }) => handle)
  assert.equal(new Set(handles).size, handles.length)
  assert.ok(handles.every((handle) => /^opening-result\.[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(handle)))
  assert.notDeepEqual(handles, planOpeningDelivery(orientation, {}, '/goal/two').portions.map(({ handle }) => handle))
  assert.notDeepEqual(handles, planOpeningDelivery(orientation, { changed: true }, '/goal/one').portions.map(({ handle }) => handle))
})

test('one huge treatment remains complete in private paging rather than overflowing initial data', () => {
  const orientation = fixture(1)
  const science = orientation.scientific_context as JsonObject
  const treatment = (science.treatments as JsonObject[])[0]!
  ;(treatment.content as JsonObject).account = '数学🙂 exact oversized argument. '.repeat(20_000)
  const plan = planOpeningDelivery(orientation, {}, '/goal/huge-treatment')
  const pieces = parsed(plan).filter(({ body }) => body.kind === 'scientific_treatments')
  assert.equal(pieces.length, 1)
  assert.deepEqual(pieces[0]!.body.treatments, science.treatments)
  assert.ok(Buffer.byteLength(JSON.stringify(pieces[0]!.body)) > 64 * 1024)
  assert.ok(Buffer.byteLength(plan.initialContextText) <= 64 * 1024)
  const encounter = initial(plan)
  assert.ok(encounter.header)
  assert.equal(encounter.first_treatment_portion, undefined)
  assert.equal(encounter.treatment_portions[0].read_call.tool, 'rh_mission_page')
})

test('huge header is explicitly unread with exact retained Strategy, qualifications and source changes', () => {
  const orientation = fixture(1)
  const science = orientation.scientific_context as JsonObject
  science.restrictions = ['An exact, substantial qualification. '.repeat(30_000)]
  const plan = planOpeningDelivery(orientation, { notices: ['Keep this notice.'] }, '/goal/huge-header')
  const encounter = initial(plan)
  assert.ok(Buffer.byteLength(plan.initialContextText) <= 64 * 1024)
  assert.equal(encounter.header, undefined)
  assert.equal(encounter.first_treatment_portion, undefined)
  assert.equal(encounter.header_location.mission_handle, 'mission:rh@3')
  assert.equal(openingMissionHandle(plan.initialContextText), 'mission:rh@3')
  assert.equal(encounter.header_location.strategy_handle, 'strategy:rh@17')
  const all = parsed(plan)
  const header = all.find(({ handle }) => handle === encounter.header_call.arguments.handle)!.body
  assert.deepEqual(header.executive_orientation.current_strategy, orientation.current_strategy)
  assert.deepEqual(header.executive_orientation.scientific_context.restrictions, science.restrictions)
  assert.deepEqual(header.executive_orientation.scientific_context.source_changes, science.source_changes)
  assert.deepEqual(all.find(({ body }) => body.kind === 'scientific_treatments')!.body.root_qualifications.restrictions, science.restrictions)
})

test('large non-scientific header remains exact and does not manufacture a treatment array', () => {
  const orientation = { mission: { handle: 'mission:rh@1', purpose: 'x'.repeat(600_000) } }
  const plan = planOpeningDelivery(orientation, {}, '/goal/header-only')
  const all = parsed(plan)
  const header = all.find(({ body }) => body.kind === 'header')!.body
  assert.deepEqual(header.executive_orientation, orientation)
  assert.equal(header.separated_array, null)
  assert.equal(all.filter(({ body }) => body.kind === 'scientific_treatments').length, 0)
  assert.ok(Buffer.byteLength(plan.initialContextText) <= 64 * 1024)
})
