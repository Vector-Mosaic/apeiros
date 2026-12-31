import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type { CodexAppServerBoundary, ManagedParticipantInputLocator } from '../../../packages/codex-thread-core/dist/index.js'
import type { ParticipantBinding } from './mission-bridge.js'
import { BSD_PROJECT_ID, COLLATZ_PROJECT_ID } from './scientific-project.js'
import type { ParticipantRole } from './participant-state.js'
import { effectiveParticipantModelRequest } from './participant-model-policy.js'
import { helperRecoveryTexts } from './participant-helper-recovery.js'
import { ParticipantOperationCustody } from './participant-results.js'
import { deliverHeldHelperRecovery, deliverParticipantRuntimePolicy, helperRecoveryDeliveryId, participantRuntimeAssignmentText, participantRuntimeHelperAuthorityText,
  participantRuntimePolicyText, type ParticipantRuntimePolicy } from './participant-runtime-policy.js'

const binding: ParticipantBinding = { participantId: 'participant', executionId: 'execution', nativeThreadId: 'native-root' }
const policy: ParticipantRuntimePolicy = { expectedModelProvider: 'openai', expectedModel: 'gpt-6-astra',
  reasoningEffort: 'ultra', helperReasoningEffort: 'ultra', policyRevision: 'mission-revision-1', allowInternalHelpers: true,
  developerInstructions: '  ' + participantRuntimeHelperAuthorityText(true)
    + '\nComplete current common instructions.\nPreserve their exact qualifications.\n\nComplete current role instructions.\n' }
type Boundary = Pick<CodexAppServerBoundary, 'presentParticipantInput' | 'reconcileParticipantInput'>

async function fixture(t: test.TestContext): Promise<ParticipantOperationCustody> {
  const root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-runtime-policy-'))
  t.after(async () => fs.promises.rm(root, { recursive: true, force: true }))
  return new ParticipantOperationCustody(path.join(root, 'operations'))
}

function locator(deliveryId: string, threadId = binding.nativeThreadId): ManagedParticipantInputLocator {
  return { version: 1, threadId, executionId: binding.executionId, custodyId: 'original-custody', deliveryId,
    nativeItemId: 'original-policy-item', sourceName: 'original.jsonl', byteOffset: 123, nextOrdinal: 4, inputKind: 'runtime_policy' }
}

test('runtime policy states both selected efforts and inherited helper authority without reclassifying continuing delegates', () => {
  const text = participantRuntimePolicyText(policy)
  assert.match(text, /"reasoning_effort":"ultra","helper_reasoning_effort":"ultra"/)
  assert.match(text, /actual child provenance/)
  assert.match(text, /Continuing research delegates retain independent assignments/)
  assert.match(text, /earlier blanket statement that unmanaged native spawning is unavailable/)
  assert.match(text, /supplies no authority to start or resume research/)
  assert.match(text, /Native helpers remain available for every RH role, including admitted-result closeout/)
  assert.match(text, /existing Host orchestrator settles the entire family/)
  assert.match(text, /"organic_helper_max_depth":1/)
  assert.match(text, /"organic_helper_depth_enforcement":"instructions"/)
  assert.match(text, /organic depth 0.*direct organic helpers at depth 1 only/)
  assert.match(text, /Organic helpers must not spawn or delegate further\. Ask your parent/)
  assert.match(text, /Every delegation must state the child's actual depth/)
  assert.match(text, /compaction, resumption and follow-up do not reset depth/)
  assert.match(text, /does not select a helper headcount/)
  assert.match(text, /over-depth organic helper exists, stop its work immediately/)
  assert.match(text, /keep the affected branch stopped/)
  assert.match(text, /Removal from active work is not deletion of research/)
  assert.match(text, /Do not resume or relabel the offending descendant/)
  assert.ok(text.includes('\n' + policy.developerInstructions + '\n</rh_current_participant_instructions>'),
    'Complete instruction bytes, including leading spaces and the final newline, must survive delivery')
  assert.match(text, /For an organic helper, the role instructions below govern its responsible parent/)
  assert.match(text, /you do not become the parent, acquire its appointment or independent formal-review authority/)
  assert.throws(() => participantRuntimePolicyText({ ...policy, developerInstructions: '' }), /Complete current participant developer instructions are required/)
  const assignmentInstructions = 'Complete only the final Strategy warranted by this exact admitted result.'
  const assignment = participantRuntimeAssignmentText(assignmentInstructions)
  const assigned = participantRuntimePolicyText({ ...policy, assignmentInstructions, developerInstructions: policy.developerInstructions + assignment })
  assert.equal(assigned.split(assignment).length - 1, 1)
  const revision = (n: number) => participantRuntimePolicyText({ ...policy, assignmentInstructions,
    developerInstructions: policy.developerInstructions + assignment, assignmentRevision: 'target@' + n })
  assert.notEqual(revision(1), revision(3), 'a return to the same text after revision still needs a fresh policy delivery')
  assert.equal(assigned.split(participantRuntimeHelperAuthorityText(true)).length - 1, 1)
  assert.throws(() => participantRuntimePolicyText({ ...policy, assignmentInstructions }), /lack the current assignment/)
  const changed = participantRuntimePolicyText({ ...policy, helperReasoningEffort: 'max', policyRevision: 'mission-revision-2' })
  assert.match(changed, /"reasoning_effort":"ultra","helper_reasoning_effort":"max"/)
  assert.notEqual(changed, text)
  const persistent = participantRuntimePolicyText({
    ...policy, expectedModel: 'gpt-6.3-astra', reasoningEffort: 'persistent', helperReasoningEffort: 'persistent',
    policyRevision: 'mission-revision-3',
  })
  assert.match(persistent, /"model":"gpt-6\.3-astra","reasoning_effort":"persistent","helper_reasoning_effort":"persistent"/)
  assert.match(participantRuntimePolicyText({ ...policy, allowInternalHelpers: false,
    developerInstructions: participantRuntimeHelperAuthorityText(false) }), /does not permit organic native helpers/)
  assert.throws(() => participantRuntimePolicyText({ ...policy, allowInternalHelpers: false }), /lack the current helper authority/)
})

test('assignment coordination follows the role after the exact brief and survives renewal', () => {
  const original = {
    executionId: 'retained', mode: 'turn' as const, objective: 'Keep the original question.', dynamicTools: [],
    developerInstructions: 'Preserve actual scope.', initialInput: { deliveryId: 'held', text: 'Original direction' },
    allowInternalHelpers: true, environments: [{ environmentId: 'local', cwd: '/tmp/test-family' }],
  }
  const assignment = 'Coordinate major compute with Role1.\nGive Role1 the specific trial receipt. Preserve credit to the author.'
  for (const role of ['researcher', 'executive', 'role1', 'admission_reviewer', 'helper', 'advisory', 'closeout'] as const) {
    const family = { ...policy, projectId: COLLATZ_PROJECT_ID, role }
    const effective = effectiveParticipantModelRequest(original, family, assignment)
    assert.deepEqual(effective.initialInput, original.initialInput)
    assert.deepEqual(effectiveParticipantModelRequest(effective, family, assignment), effective)
    const held = { ...family, developerInstructions: effective.developerInstructions, assignmentInstructions: assignment }
    const text = participantRuntimePolicyText(held)
    assert.equal(text.split(JSON.stringify({ instructions: assignment })).length, 2)
    assert.equal(text.split('A one-time succession note cannot reopen a settled transfer').length, 2)
    if (role !== 'executive' && role !== 'researcher') {
      assert.doesNotMatch(text, /Effective coordination for this appointment/)
      continue
    }
    assert.equal(text.split('Effective coordination for this appointment.').length, 2)
    assert.match(text, /trial receipt.*\nEffective coordination.*blanket reporting and compute.*No routine Role1 clearance.*specific promises.*trial arrangements.*formal duties and credit.*Only Role1/)
    assert.match(text, role === 'researcher' ? /current supervising executive.*major computation/ : /Direct your own team.*other leads/)
    assert.throws(() => participantRuntimePolicyText({ ...held,
      developerInstructions: effective.developerInstructions.replace('Effective coordination', 'Lost coordination') }), /lack the current assignment/)
  }
})

test('only the actual Role1 family gains a second generation in fresh, retained and held instructions', () => {
  const selected = { ...policy, projectId: COLLATZ_PROJECT_ID, reasoningEffort: 'persistent', helperReasoningEffort: 'persistent' }
  const assignment = 'Help Role1 inspect the current strategy. The assignment name is not a role.'
  const original = effectiveParticipantModelRequest({
    executionId: 'retained', mode: 'turn', objective: assignment, dynamicTools: [],
    developerInstructions: 'Preserve actual scope.', initialInput: { deliveryId: 'held', text: assignment },
    allowInternalHelpers: true, environments: [{ environmentId: 'local', cwd: '/tmp/test-family' }],
  }, selected, assignment)
  const originalText = original.developerInstructions
  const roles: (ParticipantRole | undefined)[] = ['role1', 'executive', 'researcher', 'helper', 'advisory',
    'candidate_a1_reviewer', 'admission_reviewer', 'admitter', 'closeout', undefined]
  for (const role of roles) {
    const family = { ...selected, role }
    const effective = effectiveParticipantModelRequest(original, family, assignment)
    const held = { ...family, developerInstructions: effective.developerInstructions, assignmentInstructions: assignment }
    const current = participantRuntimePolicyText(held)
    assert.match(current, /"organic_helper_depth_enforcement":"instructions"/)
    assert.match(current, /helper_reasoning_effort applies at every organic helper depth/)
    assert.equal(current.includes('"organic_helper_max_depth":2'), role === 'role1')
    assert.equal(current.includes('"organic_helper_max_depth":1'), role !== 'role1')
    assert.throws(() => participantRuntimePolicyText({ ...held, role: role === 'role1' ? 'researcher' : 'role1' }),
      /lack the current helper authority/)
    assert.deepEqual(effectiveParticipantModelRequest(effective, family, assignment), effective)
    for (const text of [effective.developerInstructions, current]) {
      assert.equal(text.split(participantRuntimeHelperAuthorityText(true, selected.projectId, role)).length - 1, 1)
      assert.match(text, /actual depth.*including a child without inherited history/)
      assert.match(text, /compaction, resumption and follow-up do not reset depth/)
      assert.match(text, /actual child provenance/)
      assert.match(text, /including admitted-result closeout/)
      if (role === 'role1') {
        assert.match(text, /Role1 is the independently hosted participant at organic depth 0/)
        assert.match(text, /depth 1 helper.*may itself spawn private helpers at depth 2/)
        assert.match(text, /Helpers at depth 2 must not spawn or delegate further/)
        assert.match(text, /Both generations support Role1 only/)
        assert.doesNotMatch(text, /direct organic helpers at depth 1 only|Organic helpers must not spawn|or gain permission to delegate further/)
      } else {
        assert.match(text, /direct organic helpers at depth 1 only/)
        assert.doesNotMatch(text, /may itself spawn private helpers at depth 2/)
      }
    }
  }
  assert.equal(original.developerInstructions, originalText)
  const disabled = participantRuntimePolicyText({ ...selected, role: 'role1', allowInternalHelpers: false,
    developerInstructions: participantRuntimeHelperAuthorityText(false, selected.projectId, 'role1') })
  assert.match(disabled, /"organic_helpers_allowed":false,"organic_helper_max_depth":0/)
  assert.doesNotMatch(disabled, /may itself spawn/)
})

test('the BSD native helper family receives its actual assignment and its own research subject', () => {
  const projectPolicy = { ...policy, projectId: BSD_PROJECT_ID, expectedModel: 'gpt-6.2-astra' }
  const assignment = 'Check the order of vanishing on this curve.'
  const fresh = effectiveParticipantModelRequest({
    executionId: 'bsd-researcher', mode: 'turn', objective: assignment, dynamicTools: [],
    developerInstructions: 'Compare analytic and algebraic ranks.', initialInput: { deliveryId: 'initial-bsd-researcher', text: assignment },
    allowInternalHelpers: true, environments: [{ environmentId: 'local', cwd: '/tmp/test-bsd' }],
  }, projectPolicy, assignment)
  const held = participantRuntimePolicyText({ ...projectPolicy, developerInstructions: fresh.developerInstructions, assignmentInstructions: assignment })
  for (const text of [fresh.developerInstructions, held]) {
    assert.match(text, /independently hosted BSD participant/)
    assert.match(text, /Helpers of Role1 assist with portfolio decisions, synthesis of established results and coordination/)
    assert.match(text, /Role1 may personally try a brief exploratory derivation or calculation/)
    assert.match(text, /Entrust sustained investigations and local research decisions to investigation executives by default/)
    assert.doesNotMatch(text, /including its first test/)
    assert.match(text, /Helpers of research workers may perform ordinary scoped research, analysis, computation and contributions/)
    assert.match(text, /Native helpers remain available for every BSD role/)
    assert.match(text, /current authenticated BSD organizational owner/)
    assert.match(text, /Check the order of vanishing on this curve/)
    assert.doesNotMatch(text, /\bRH\b|Riemann/)
  }
})

test('runtime policy retains the original preparation before append and reuses it across cold recovery', async t => {
  const operations = await fixture(t)
  let presentations = 0, reconciliations = 0
  let original: ManagedParticipantInputLocator | undefined
  const boundary: Boundary = {
    async presentParticipantInput(threadId, input, options) {
      presentations++
      assert.equal(input.inputKind, 'runtime_policy')
      original = locator(input.deliveryId, threadId)
      await options!.onPrepared!(original)
      const retained = await operations.read(input.deliveryId, binding)
      assert.equal(retained.state, 'completed')
      assert.deepEqual(retained.response, { kind: 'runtime_policy_prepared', locator: original })
      return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: original.nativeItemId, reason: null }
    },
    async reconcileParticipantInput(threadId, deliveryId, cursor, prepared) {
      reconciliations++
      assert.equal(threadId, binding.nativeThreadId)
      assert.deepEqual(prepared, { text: participantRuntimePolicyText(policy), locator: original, inputKind: 'runtime_policy' })
      assert.equal(cursor, null)
      return { result: { state: 'accepted', deliveryId, nativeTurnId: null, nativeInputId: original!.nativeItemId, reason: null }, nextCursor: null }
    },
  }
  await deliverParticipantRuntimePolicy({ boundary, operations, binding, policy })
  await deliverParticipantRuntimePolicy({ boundary, operations, binding, policy })
  assert.equal(presentations, 1)
  assert.equal(reconciliations, 1)
})

test('Role1 only reuses earlier direct and nested notices at the original admitted cut', async t => {
  const operations = await fixture(t)
  const presented: string[] = [], reconciled: string[] = []
  const direct = { thread_id: 'a', turn_id: 'turn-a' }
  const nested = { thread_id: 'b', turn_id: 'turn-b', parent_thread_id: 'a' }
  const directTexts = helperRecoveryTexts(binding.nativeThreadId, [direct], 'role1')
  const nestedTexts = helperRecoveryTexts(binding.nativeThreadId, [direct, nested], 'role1')
  const lost = new Map([
    ['pre-depth', directTexts[2]!],
    ['prior-direct', directTexts[1]!],
    ['prior-nested', nestedTexts[1]!],
  ])
  const locators = new Map<string, ManagedParticipantInputLocator>()
  const boundary: Boundary = {
    async presentParticipantInput(threadId, input, options) {
      assert.equal(options?.requireHeld, true)
      assert.equal(input.inputKind, undefined)
      const { inputKind: _, ...bare } = locator(input.deliveryId, threadId)
      await options!.onPrepared!(bare)
      locators.set(input.deliveryId, bare)
      presented.push(input.text)
      if (presented.length <= lost.size) throw new Error('lost notice reply')
      return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: bare.nativeItemId, reason: null }
    },
    async reconcileParticipantInput(_threadId, deliveryId, _cursor, prepared) {
      assert.deepEqual(prepared!.locator, locators.get(deliveryId))
      reconciled.push(prepared!.text)
      return { result: { state: 'accepted', deliveryId, nativeTurnId: null, nativeInputId: prepared!.locator.nativeItemId, reason: null },
        nextCursor: null }
    },
  }
  const recipient = { boundary, operations, binding }
  for (const [cut, text] of lost) {
    await assert.rejects(deliverHeldHelperRecovery(recipient, cut, text), /lost notice reply/)
    await deliverHeldHelperRecovery(recipient, cut, ...(cut === 'prior-nested' ? nestedTexts : directTexts))
  }
  const changed = helperRecoveryTexts(binding.nativeThreadId, [direct, { ...nested, parent_thread_id: 'other' }], 'role1')
  await assert.rejects(deliverHeldHelperRecovery(recipient, 'prior-nested', ...changed), /different request/)
  await assert.rejects(deliverHeldHelperRecovery(recipient, 'pre-depth', ...nestedTexts), /different request/)
  await assert.rejects(deliverHeldHelperRecovery(recipient, 'prior-direct', directTexts[0], 'unrelated'), /different request/)
  // Admission can also predate the upgrade without a completed PREPARE.
  const deliveryId = helperRecoveryDeliveryId(binding, 'pending')
  await operations.begin(deliveryId, binding, { operation: 'prepare_helper_recovery_input', deliveryId, text: nestedTexts[1] })
  await deliverHeldHelperRecovery(recipient, 'pending', ...nestedTexts)
  await deliverHeldHelperRecovery(recipient, 'fresh', ...nestedTexts)
  await deliverHeldHelperRecovery(recipient, 'fresh', ...nestedTexts)
  assert.deepEqual(presented, [...lost.values(), nestedTexts[1], nestedTexts[0]])
  assert.deepEqual(reconciled, [...lost.values(), nestedTexts[0]])
})

test('lost canonical append acknowledgement reconciles the original locator and blocks on unknown application', async t => {
  const operations = await fixture(t)
  let presentations = 0, scans = 0
  const boundary: Boundary = {
    async presentParticipantInput(threadId, input, options) {
      presentations++
      await options!.onPrepared!(locator(input.deliveryId, threadId))
      return { state: 'uncertain', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: null, reason: 'reply lost' }
    },
    async reconcileParticipantInput(_threadId, deliveryId, cursor, prepared) {
      scans++
      assert.equal(prepared!.inputKind, 'runtime_policy')
      assert.equal(cursor, scans % 2 ? null : 'page-two')
      return { result: { state: 'uncertain', deliveryId, nativeTurnId: null, nativeInputId: null, reason: 'context not applied' },
        nextCursor: scans % 2 ? 'page-two' : null }
    },
  }
  await assert.rejects(deliverParticipantRuntimePolicy({ boundary, operations, binding, policy }), /context application is not established/)
  await assert.rejects(deliverParticipantRuntimePolicy({ boundary, operations, binding, policy }), /context application is not established/)
  assert.equal(presentations, 1, 'uncertain original append was replayed')
  assert.equal(scans, 4)
})

test('helper-only change and later reselection use their actual Mission policy revisions and exact child bindings', async t => {
  const operations = await fixture(t)
  const child = { ...binding, nativeThreadId: 'native-child' }
  const deliveries: string[] = []
  const boundary: Boundary = {
    async presentParticipantInput(threadId, input, options) {
      assert.equal(threadId, child.nativeThreadId)
      deliveries.push(input.deliveryId)
      await options!.onPrepared!(locator(input.deliveryId, threadId))
      return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: 'original-policy-item', reason: null }
    },
    async reconcileParticipantInput() { throw new Error('different policy activations must not reconcile an older selection') },
  }
  for (const selected of [policy, { ...policy, policyRevision: 'mission-revision-2', helperReasoningEffort: 'max' },
    { ...policy, policyRevision: 'mission-revision-3' }]) {
    await deliverParticipantRuntimePolicy({ boundary, operations, binding: child, policy: selected })
  }
  assert.equal(new Set(deliveries).size, 3)
})

test('instruction-only changes reach each recipient at the same Mission revision and reconcile their own original receipts', async t => {
  const operations = await fixture(t)
  const child = { ...binding, nativeThreadId: 'native-child' }
  const deliveries: Array<{ threadId: string; deliveryId: string; text: string }> = []
  const reconciled: Array<{ threadId: string; deliveryId: string }> = []
  const changed = { ...policy, developerInstructions: policy.developerInstructions.replaceAll('Complete current', 'Complete updated') }
  const boundary: Boundary = {
    async presentParticipantInput(threadId, input, options) {
      deliveries.push({ threadId, deliveryId: input.deliveryId, text: input.text })
      const original = locator(input.deliveryId, threadId)
      await options!.onPrepared!(original)
      return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: original.nativeItemId, reason: null }
    },
    async reconcileParticipantInput(threadId, deliveryId, cursor, prepared) {
      reconciled.push({ threadId, deliveryId })
      assert.equal(cursor, null)
      assert.deepEqual(prepared, { text: participantRuntimePolicyText(changed), locator: locator(deliveryId, threadId), inputKind: 'runtime_policy' })
      return { result: { state: 'accepted', deliveryId, nativeTurnId: null, nativeInputId: prepared!.locator.nativeItemId, reason: null }, nextCursor: null }
    },
  }
  for (const selected of [policy, changed, changed]) {
    for (const recipient of [binding, child]) {
      await deliverParticipantRuntimePolicy({ boundary, operations, binding: recipient, policy: selected })
    }
  }
  assert.equal(deliveries.length, 4, 'Unchanged delivery must reconcile, not prepare another append')
  assert.deepEqual(deliveries.map(value => value.threadId), ['native-root', 'native-child', 'native-root', 'native-child'])
  assert.equal(deliveries[0]!.deliveryId, deliveries[1]!.deliveryId)
  assert.equal(deliveries[2]!.deliveryId, deliveries[3]!.deliveryId)
  assert.notEqual(deliveries[0]!.deliveryId, deliveries[2]!.deliveryId)
  assert.ok(deliveries.slice(2).every(value => value.text.includes(changed.developerInstructions)))
  assert.deepEqual(reconciled, deliveries.slice(2).map(({ threadId, deliveryId }) => ({ threadId, deliveryId })))
  for (const recipient of [binding, child]) {
    const original = await operations.read(deliveries[0]!.deliveryId, recipient)
    assert.equal(original.state, 'completed')
    assert.deepEqual(original.response, { kind: 'runtime_policy_prepared', locator: locator(deliveries[0]!.deliveryId, recipient.nativeThreadId) })
  }
})
