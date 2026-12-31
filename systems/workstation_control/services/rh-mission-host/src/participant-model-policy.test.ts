import assert from 'node:assert/strict'
import test from 'node:test'
import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { BSD_PROJECT_ID, COLLATZ_PROJECT_ID } from './scientific-project.js'
import { participantRuntimePolicyText } from './participant-runtime-policy.js'
import { DISCOVERY_REQUEST_GUIDANCE, EXPLORATION_GUIDANCE, discoveryGuidance } from './research-reader-guidance.js'
import {
  effectiveParticipantModelRequest,
  participantFormalReviewCollaborationText,
  participantRole1CollaborationText,
  type ParticipantModelPolicy,
} from './participant-model-policy.js'

const POLICY: ParticipantModelPolicy = {
  expectedModelProvider: 'openai', expectedModel: 'gpt-6-astra', reasoningEffort: 'ultra',
}

function originalRequest(): ManagedParticipantRequest {
  return {
    executionId: 'original-execution', mode: 'goal', objective: 'Preserve the exact unresolved mathematical assignment.',
    developerInstructions: 'Your current account, model and actual available resources are unchanged.',
    initialContextText: 'Original scientific Context, hypotheses and qualifications remain owner data.',
    instructionHierarchy: { authorityRoot: '/release/instructions', targetPath: '/release/instructions/researcher' },
    dynamicTools: [{ type: 'function', name: 'research_read', description: 'Read the exact source.',
      inputSchema: { type: 'object', additionalProperties: false } }],
    environments: [{ environmentId: 'local', cwd: '/goals/original-execution' }],
    selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null },
  }
}

test('current model clarification preserves the retained opening and every noninstruction field', () => {
  const original = originalRequest()
  const bytes = JSON.stringify(original)
  Object.freeze(original)
  const effective = effectiveParticipantModelRequest(original, POLICY)
  assert.notEqual(effective, original)
  assert.equal(JSON.stringify(original), bytes)
  assert.deepEqual({ ...effective, developerInstructions: original.developerInstructions }, original)
  for (const key of ['instructionHierarchy', 'dynamicTools', 'environments', 'selectedCapabilities'] as const) {
    assert.equal(effective[key], original[key])
  }
  assert.ok(effective.developerInstructions.startsWith(original.developerInstructions + '\n\n'))
  assert.match(effective.developerInstructions, /earlier opening and do not override this current selection/)
  assert.match(effective.developerInstructions, /does not authorize resumption or any new effect/)
  assert.ok(effective.developerInstructions.includes(JSON.stringify({ provider: 'openai', model: 'gpt-6-astra',
    reasoning_effort: 'ultra', helper_reasoning_effort: 'ultra' })))
})

test('an explicit helper-only selection is described without rewriting the original research request', () => {
  const original = originalRequest()
  const before = JSON.stringify(original)
  const same = effectiveParticipantModelRequest(original, { ...POLICY, helperReasoningEffort: 'ultra' })
  assert.deepEqual(same, effectiveParticipantModelRequest(original, POLICY))
  const mixed = effectiveParticipantModelRequest(original, { ...POLICY, helperReasoningEffort: 'max' })
  assert.ok(mixed.developerInstructions.includes(JSON.stringify({ provider: 'openai', model: 'gpt-6-astra',
    reasoning_effort: 'ultra', helper_reasoning_effort: 'max' })))
  assert.match(mixed.developerInstructions, /Continuing research delegates are independently hosted participants/)
  assert.deepEqual({ ...mixed, developerInstructions: original.developerInstructions }, original)
  assert.equal(JSON.stringify(original), before)
  assert.notEqual(mixed.developerInstructions, same.developerInstructions)
})

test('new and retained continuing roots receive current controls after an inherited instruction to go idle', () => {
  const stale = 'Stop once the narrow question is settled and wait for a reply.'
  for (const role of ['role1', 'executive', 'researcher'] as const) {
    const policy: ParticipantModelPolicy = { ...POLICY, role, projectId: COLLATZ_PROJECT_ID,
      reasoningEffort: 'persistent', helperReasoningEffort: 'persistent' }
    const original: ManagedParticipantRequest = { ...originalRequest(), mode: 'turn', continuation: { owner: 'apeiros' } }
    const snapshot = JSON.stringify(original)
    const current = effectiveParticipantModelRequest(original, policy, stale)
    const held = participantRuntimePolicyText({ ...policy, allowInternalHelpers: true,
      policyRevision: 'mission-4', developerInstructions: current.developerInstructions, assignmentInstructions: stale })
    for (const text of [held, current.developerInstructions]) {
      assert.ok(text.includes(stale))
      assert.ok(text.indexOf('Disregard any earlier instruction to go idle') > text.indexOf(stale))
      assert.match(text, /Only "status" and "continue" are available/)
      assert.doesNotMatch(text, /"wait"|"finish"|Choose a voluntary wait/)
      assert.match(text, role === 'researcher' ? /Start independent work immediately/ : /Leadership stays on duty/)
    }
    assert.deepEqual(effectiveParticipantModelRequest(current, policy, stale), current)
    assert.equal(JSON.stringify(original), snapshot)
  }
})

test('current inherited configuration clarifies helper authority without rewriting historical instructions', () => {
  const original = originalRequest()
  original.developerInstructions += '\nUnmanaged native spawning is unavailable.'
  const before = JSON.stringify(original)
  const allowed = effectiveParticipantModelRequest(original, POLICY)
  assert.ok(allowed.developerInstructions.startsWith(original.developerInstructions + '\n\n'))
  assert.match(allowed.developerInstructions, /Organic native helpers are available within their parent participant/)
  assert.match(allowed.developerInstructions, /ordinary scoped research, analysis, computation and contributions/)
  assert.match(allowed.developerInstructions, /do not acquire an independent scientific identity or grant/)
  assert.match(allowed.developerInstructions, /supersedes any earlier blanket statement that unmanaged native spawning is unavailable/)
  assert.equal(JSON.stringify(original), before)

  const restricted = { ...original, allowInternalHelpers: false }
  const denied = effectiveParticipantModelRequest(restricted, POLICY)
  assert.match(denied.developerInstructions, /existing role does not permit organic native helpers/)
  assert.doesNotMatch(denied.developerInstructions, /Organic native helpers are available/)
  assert.deepEqual({ ...denied, developerInstructions: original.developerInstructions }, restricted)
})

test('effective continuation is deterministic and reflects an explicit different model without changing the original', () => {
  const original = originalRequest()
  const first = effectiveParticipantModelRequest(original, POLICY)
  assert.deepEqual(effectiveParticipantModelRequest(original, POLICY), first)
  const selected = effectiveParticipantModelRequest(original, { ...POLICY, expectedModel: 'qualified-fixture-model' })
  assert.notEqual(selected.developerInstructions, first.developerInstructions)
  assert.deepEqual({ ...selected, developerInstructions: original.developerInstructions }, original)
  assert.equal(original.developerInstructions, originalRequest().developerInstructions)
})

test('current assignment travels in inherited developer configuration without replacing the retained opening', () => {
  const original = originalRequest()
  const bytes = JSON.stringify(original)
  const assignment = 'Read the exact admitted result, check its causal basis, and complete only its final Strategy closeout.'
  const effective = effectiveParticipantModelRequest({ ...original, allowInternalHelpers: true }, POLICY, assignment)
  assert.ok(effective.developerInstructions.includes(JSON.stringify({ instructions: assignment })))
  assert.match(effective.developerInstructions, /Native helpers remain available for every RH role, including admitted-result closeout/)
  assert.match(effective.developerInstructions, /read, check, draft and help complete its exact finalization/)
  assert.equal(effective.allowInternalHelpers, true)
  assert.equal(JSON.stringify(original), bytes)
  assert.equal(effective.initialContextText, original.initialContextText)
})

test('recovery replaces only the saved Host clarification in the effective configuration', () => {
  const original = originalRequest()
  original.developerInstructions += '\n\nCurrent owner-selected model policy for this native continuation:\nA historical source quotation.'
  const oldAssignment = 'Earlier assignment with a paragraph break.\n\nIts original qualifications.'
  const saved = effectiveParticipantModelRequest(original, POLICY, oldAssignment)
  const savedBytes = JSON.stringify(saved)
  const assignment = 'Current assignment.\n\nPreserve exactly its revised qualifications.'
  const selected = { ...POLICY, expectedModel: 'qualified-fixture-model', helperReasoningEffort: 'max' }
  const recovered = effectiveParticipantModelRequest(saved, selected, assignment)
  assert.deepEqual(recovered, effectiveParticipantModelRequest(original, selected, assignment))
  assert.deepEqual(effectiveParticipantModelRequest(recovered, selected, assignment), recovered)
  assert.ok(recovered.developerInstructions.startsWith(original.developerInstructions + '\n\n'))
  assert.equal(recovered.developerInstructions.includes(JSON.stringify({ instructions: oldAssignment })), false)
  assert.equal(JSON.stringify(saved), savedBytes)
})

test('empty or padded policy fields cannot manufacture a current selection', () => {
  for (const field of ['expectedModelProvider', 'expectedModel', 'reasoningEffort', 'helperReasoningEffort'] as const) {
    for (const value of ['', ' padded ']) {
      assert.throws(() => effectiveParticipantModelRequest(originalRequest(), { ...POLICY, [field]: value }),
        /exact nonempty selections/)
    }
  }
})

test('only an earlier BSD reader receives the corrected current target handle on resume', () => {
  const oldReader = { type: 'function' as const, name: 'rh_mission_research_read', description: 'Read scientific records.',
    inputSchema: { items: { description: 'Read canonical:obligations/obligation.stieltjes for its proof requirements at the selected cut.' } } }
  const old = { ...originalRequest(), dynamicTools: [oldReader] }
  const policy = { ...POLICY, projectId: BSD_PROJECT_ID }
  const corrected = effectiveParticipantModelRequest(old, policy)
  assert.strictEqual(corrected.dynamicTools, old.dynamicTools)
  assert.match(corrected.developerInstructions, /Your original reader tool still names a Stieltjes obligation/)
  assert.match(corrected.developerInstructions, /"ids":\["canonical:claims\/claim\.BSD-RANK"\]/)
  assert.deepEqual(effectiveParticipantModelRequest(corrected, policy), corrected)
  assert.doesNotMatch(effectiveParticipantModelRequest(old, POLICY).developerInstructions, /Your original reader/)
  assert.doesNotMatch(effectiveParticipantModelRequest(originalRequest(), policy).developerInstructions, /Your original reader/)
})

test('continuing families learn the installed archive reader without changing tools or the saved opening', () => {
  const schema = (collections: string[]) => ({
    oneOf: [
      { properties: { mode: { const: 'usage' } } },
      { properties: { mode: { const: 'retrieve' }, selection: { oneOf: [
        { properties: { mode: { const: 'discover' }, collection: { type: 'string', enum: collections } } },
      ] } } },
    ],
  })
  const previous = schema(['project', 'shared-library'])
  const installed = schema(['project', 'shared-library', 'mission-archive'])
  const policy = { ...POLICY, projectId: COLLATZ_PROJECT_ID, researchReadRequestSchema: installed }
  const reader = { type: 'function' as const, name: 'rh_mission_research_read',
    description: 'Shared scientific discovery and exact-source reading.', inputSchema: previous }
  const opening = { ...originalRequest(), dynamicTools: [reader] }
  const saved = JSON.stringify(opening)
  const current = effectiveParticipantModelRequest(opening, policy)
  assert.strictEqual(current.dynamicTools, opening.dynamicTools)
  assert.equal(JSON.stringify(opening), saved)
  assert.match(current.developerInstructions, /Within your assignment/)
  const status = current.developerInstructions.match(/text\(await tools\.rh_mission_research_read\((\{.*?\})\)\)/)
  assert.ok(status)
  assert.deepEqual(JSON.parse(status[1]), { mode: 'retrieve', selection: {
    mode: 'discovery_status', purpose: 'Check earlier Mission coverage', collection: 'mission-archive',
  } })
  assert.match(current.developerInstructions, /each relevant discover_batch query/)
  assert.deepEqual(effectiveParticipantModelRequest(current, policy), current)

  const fresh = { ...opening, dynamicTools: [{ ...reader, inputSchema: installed }] }
  const oldRelease = { ...policy, researchReadRequestSchema: previous }
  for (const unchanged of [
    effectiveParticipantModelRequest(fresh, policy),
    effectiveParticipantModelRequest(originalRequest(), policy),
    effectiveParticipantModelRequest(current, oldRelease),
  ]) assert.doesNotMatch(unchanged.developerInstructions, /saved reader schema predates/)
})

test('held families learn missing research reads once while retaining their actual opening and authorities', () => {
  const schema = (grouped: boolean, ...modes: string[]) => ({ oneOf: [
    { properties: { mode: { const: 'retrieve' }, selection: { oneOf: [
      { properties: { mode: { const: 'discover' }, ...(grouped ? { collections: {}, delivery: {} } : {}) } },
      ...modes.map(mode => ({ properties: { mode: { const: mode } } })),
    ] } } },
  ] })
  const current = schema(true, 'compare', 'contributions')
  const policy = { ...POLICY, projectId: COLLATZ_PROJECT_ID, researchReadRequestSchema: current }
  for (const [grouped, modes] of [[false, []], [true, []], [true, ['compare']], [true, ['compare', 'contributions']]] as const) {
    const inputSchema = schema(grouped, ...modes)
    const opening = { ...originalRequest(), dynamicTools: [{ type: 'function' as const, name: 'rh_mission_research_read',
      inputSchema, description: discoveryGuidance(inputSchema, true) }] }
    const before = structuredClone(opening)
    const assignment = 'Keep the original question and correction.'
    const resumed = effectiveParticipantModelRequest(opening, policy, assignment)
    const held = participantRuntimePolicyText({ ...policy, developerInstructions: resumed.developerInstructions,
      assignmentInstructions: assignment, policyRevision: 'revision', allowInternalHelpers: true })
    assert.deepEqual(opening, before)
    assert.strictEqual(resumed.dynamicTools, opening.dynamicTools)
    assert.deepEqual(effectiveParticipantModelRequest(resumed, policy, assignment), resumed)
    for (const text of [resumed.developerInstructions, held]) {
      assert.ok(text.includes(assignment))
      for (const mode of ['compare', 'contributions']) {
        const example = '"selection":{"mode":"' + mode + '"'
        assert.equal(text.split(example).length - 1, modes.some(m => m === mode) ? 0 : 1)
        assert.equal((opening.dynamicTools[0].description + text).split(example).length - 1, 1)
      }
    }
    const previous = effectiveParticipantModelRequest(opening, { ...policy, researchReadRequestSchema: schema(true) })
    assert.doesNotMatch(previous.developerInstructions, /"mode":"(compare|contributions)"/)
  }
})

test('Discovery guidance supplies copyable retrievals with one purpose and batch parameters inside selection', () => {
  const examples = DISCOVERY_REQUEST_GUIDANCE.match(/\{"mode":"retrieve","selection":\{.*?\}\}(?=\.)/g)
  assert.ok(examples)
  assert.deepEqual(examples.map(text => JSON.parse(text)), [
    { mode: 'retrieve', selection: { mode: 'discover', purpose: 'Find a transferable argument',
      query: 'A bound holds separately for each parameter. What makes the error uniform as the parameter grows?' } },
    { mode: 'retrieve', selection: { mode: 'discover_batch', purpose: 'Compare approaches',
      queries: [{ query: 'uniform error bound' }, { query: 'Can one prove cancellation for dependent observations with known marginals?' }] } },
  ])
  assert.match(DISCOVERY_REQUEST_GUIDANCE, /delivery on selection, matching and scope on each query/)
  assert.match(DISCOVERY_REQUEST_GUIDANCE, /hit\.read unchanged as selection under mode="retrieve"/)
})

test('continuing workers and their helpers receive current grouped Discovery scope once with no tool or assignment change', () => {
  const schema = (names: string[], grouped = false) => ({ oneOf: [
    { properties: { mode: { const: 'retrieve' }, selection: { oneOf: [
      { properties: { mode: { const: 'discover' }, collection: { enum: names },
        ...(grouped ? { collections: { type: 'array', items: { enum: names } }, delivery: { enum: ['early', 'complete'] } } : {}) } },
    ] } } },
  ] })
  const choices = ['project', 'shared-library', 'mission-archive']
  const installed = schema(choices, true)
  const policy = { ...POLICY, projectId: COLLATZ_PROJECT_ID, researchReadRequestSchema: installed }
  const reader = { type: 'function' as const, name: 'rh_mission_research_read', description: 'Opening reader.' }
  const opening = (inputSchema: Record<string, unknown>, description = reader.description) => ({
    ...originalRequest(), dynamicTools: [{ ...reader, inputSchema, description }],
  })
  const assignment = 'Formulate this independently of inherited research.'
  const heldInstructions = (request: ManagedParticipantRequest) => participantRuntimePolicyText({ ...policy,
    developerInstructions: request.developerInstructions, assignmentInstructions: assignment,
    policyRevision: 'revision', allowInternalHelpers: true })
  for (const saved of [schema(choices.slice(0, 2)), schema(choices)]) {
    const original = opening(saved)
    const snapshot = JSON.stringify(original)
    const current = effectiveParticipantModelRequest(original, policy, assignment)
    for (const text of [current.developerInstructions, heldInstructions(current)]) {
      assert.equal(text.split(DISCOVERY_REQUEST_GUIDANCE).length - 1, 1)
      assert.equal(text.split('predate grouped Discovery').length - 1, 1)
      assert.doesNotMatch(text, /saved reader schema predates collection=/)
      assert.match(text, /tools\.rh_mission_research_read\(\{"mode":"usage"\}\)\)\.result\.collections/)
      assert.match(text, /each discover_batch query search all applicable enrolled collections/)
      assert.match(text, /shared-library.*mission-archive/)
      assert.match(text, /corpora=\["external"\].*without inherited research/)
      assert.match(text, /source_ids.*project/)
      assert.match(text, /coverage\.collections.*item_offset.*item_count/)
      assert.match(text, /coverage\.resume unchanged as selection.*method\.selection, cursor:method\.next_cursor/)
      assert.match(text, /delivery="early".*delivery="complete".*outer batch/)
      assert.ok(text.includes(assignment))
    }
    assert.strictEqual(original.dynamicTools, current.dynamicTools)
    assert.equal(JSON.stringify(original), snapshot)
    assert.deepEqual(effectiveParticipantModelRequest(current, policy, assignment), current)
  }
  // The first grouped release and fresh tools have exactly the same schema.
  // Only the original description tells us whether the example is visible.
  const fresh = discoveryGuidance(installed, true)
  assert.match(fresh, /ranking_depth="preview"/)
  assert.match(fresh, /result\.coverage\.continue_request unchanged to tools\.rh_mission_research_read.*keeps the delivery choice.*coverage\.resume unchanged as selection/)
  assert.match(fresh, /set only delivery on that full selection.*Avoid polling/)
  assert.match(fresh, /method\.selection, cursor:method\.next_cursor/)
  const earlier = fresh.replace(DISCOVERY_REQUEST_GUIDANCE, '').trim()
  const stale = earlier.replace(EXPLORATION_GUIDANCE, 'Indexed text is the default.')
  for (const description of [stale, earlier, fresh]) {
    const original = opening(installed, description)
    const snapshot = JSON.stringify(original)
    const current = effectiveParticipantModelRequest(original, policy, assignment)
    for (const text of [current.developerInstructions, heldInstructions(current)]) {
      assert.doesNotMatch(text, /predate grouped Discovery|each discover_batch query search all applicable/)
      assert.equal(text.split(DISCOVERY_REQUEST_GUIDANCE).length - 1, description === fresh ? 0 : 1)
      assert.equal((description + text).split(EXPLORATION_GUIDANCE).length - 1, 1)
      assert.match(description + text, /Progressive delivery is the default even for one collection and continuations.*coverage\.resume/)
      assert.equal(text.includes("supersedes the saved reader defaults"), description === stale)
      assert.equal((description + text).split(DISCOVERY_REQUEST_GUIDANCE).length - 1, 1)
      assert.ok(text.includes(assignment))
    }
    assert.strictEqual(current.dynamicTools, original.dynamicTools)
    assert.equal(JSON.stringify(original), snapshot)
    assert.deepEqual(effectiveParticipantModelRequest(current, policy, assignment), current)
  }
  assert.ok(!effectiveParticipantModelRequest(originalRequest(), policy).developerInstructions.includes(DISCOVERY_REQUEST_GUIDANCE))
})

test('formal-review paired collaboration policy applies only to gated A1 and pivotal formal review roles in paired mode', () => {
  const paired = {
    mode: 'paired' as const,
    peer_provider: 'antigravity' as const,
    peer_runtime: 'agy_acp' as const,
    peer_model: 'gemini-4-neon',
    peer_reasoning_effort: 'xhigh',
    max_rounds: 3,
    on_peer_unavailable: 'degrade_to_solo_with_notice' as const,
  }
  const solo = { mode: 'solo' as const }

  // Solo mode produces zero formal-review collaboration text.
  for (const role of ['candidate_a1_reviewer', 'admitter', 'admission_reviewer'] as const) {
    assert.equal(
      participantFormalReviewCollaborationText({ ...POLICY, role, role1Collaboration: solo, formalReviewPeerGated: true }),
      null,
    )
  }

  // Non-formal roles and routine intermediate admission_reviewer produce zero formal-review text in paired mode.
  assert.equal(participantFormalReviewCollaborationText({ ...POLICY, role: 'role1', role1Collaboration: paired }), null)
  assert.equal(participantFormalReviewCollaborationText({ ...POLICY, role: 'researcher', role1Collaboration: paired }), null)
  assert.equal(participantFormalReviewCollaborationText({ ...POLICY, role: 'admission_reviewer', role1Collaboration: paired }), null)
  assert.equal(
    participantFormalReviewCollaborationText({ ...POLICY, role: 'admission_reviewer', role1Collaboration: paired, formalReviewPeerGated: false }),
    null,
  )

  // Gated formal review roles receive concise adversarial formal-review paired guidance (NOT Role1 strategic text).
  for (const [role, gated] of [
    ['candidate_a1_reviewer', true],
    ['admitter', true],
    ['admission_reviewer', true],
  ] as const) {
    const p: ParticipantModelPolicy = { ...POLICY, role, role1Collaboration: paired, formalReviewPeerGated: gated }
    assert.equal(participantRole1CollaborationText(p), null)
    const text = participantFormalReviewCollaborationText(p)
    assert.ok(text, `expected formal review collaboration text for ${role}`)
    assert.match(text, /rh_mission_peer_discuss/)
    assert.match(text, /operation="peer_discuss"/)
    assert.match(text, /fail_closed_pause/)
    assert.match(text, /isolated ephemeral read-only session with no Role1 history/)
    assert.match(text, /peer agreement is never mathematical proof/)
    assert.doesNotMatch(text, /record_strategy/)

    const effective = effectiveParticipantModelRequest(originalRequest(), p)
    assert.ok(effective.developerInstructions.includes(text))
  }

  // Routine intermediate admission_reviewer gets identical developerInstructions to solo mode.
  const intermediatePaired = effectiveParticipantModelRequest(originalRequest(), {
    ...POLICY,
    role: 'admission_reviewer',
    role1Collaboration: paired,
    formalReviewPeerGated: false,
  })
  const intermediateSolo = effectiveParticipantModelRequest(originalRequest(), {
    ...POLICY,
    role: 'admission_reviewer',
    role1Collaboration: solo,
  })
  assert.equal(intermediatePaired.developerInstructions, intermediateSolo.developerInstructions)
})
