import assert from 'node:assert/strict'
import test from 'node:test'
import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { effectiveParticipantModelRequest, type ParticipantModelPolicy } from './participant-model-policy.js'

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
  assert.ok(effective.developerInstructions.includes(JSON.stringify({ provider: 'openai', model: 'gpt-6-astra', reasoning_effort: 'ultra' })))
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

test('empty or padded policy fields cannot manufacture a current selection', () => {
  for (const field of ['expectedModelProvider', 'expectedModel', 'reasoningEffort'] as const) {
    for (const value of ['', ' padded ']) {
      assert.throws(() => effectiveParticipantModelRequest(originalRequest(), { ...POLICY, [field]: value }),
        /exact nonempty selections/)
    }
  }
})
