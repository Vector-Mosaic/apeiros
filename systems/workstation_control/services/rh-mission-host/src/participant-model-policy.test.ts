import assert from 'node:assert/strict'
import test from 'node:test'
import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { BSD_PROJECT_ID } from './scientific-project.js'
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
