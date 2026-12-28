import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { resolveGoalEpochInstructions } from '../../../packages/codex-thread-core/dist/index.js'
import type { ManagedParticipantRequest } from '../../../packages/codex-thread-core/dist/index.js'
import { researchFamilyRuntime, readMissionHostConfig } from './config.js'
import { effectiveParticipantInstructions, resolveParticipantInstructions } from './participant-instructions.js'
import { effectiveParticipantModelRequest } from './participant-model-policy.js'
import { participantRuntimePolicyText } from './participant-runtime-policy.js'
import { ParticipantNotifications } from './participant-notifications.js'
import { BSD_PROJECT_ID, COLLATZ_PROJECT_ID, RH_PROJECT_ID, projectGuidePath, scientificProject } from './scientific-project.js'

const dist = path.dirname(fileURLToPath(import.meta.url))
const root = fs.realpathSync(path.resolve(dist, '../../../../..'))
const mission = 'mission.collatz.autonomous.1'
const foreignTarget = /claim\.BSD-RANK|Birch and Swinnerton|claim\.T-001|Riemann Hypothesis|obligation\.stieltjes/i

test('the Collatz dispatcher is scoped to the selected Mission and project together', () => {
  const options = (missionId: string, projectId = COLLATZ_PROJECT_ID) => researchFamilyRuntime({ missionId, projectId })
  assert.deepEqual(options(mission), { instructions: 'host', eventThreads: 2 })
  assert.equal(options('mission.collatz.autonomous.2'), undefined)
  for (const project of [RH_PROJECT_ID, BSD_PROJECT_ID]) assert.equal(options(mission, project), undefined)
})

test('Collatz selection rejects another Mission or an omitted selector before reading a release', () => {
  assert.throws(() => readMissionHostConfig(mission), /scientific project launch binding/)
  assert.throws(() => readMissionHostConfig(mission, { projectId: BSD_PROJECT_ID }), /scientific project launch binding/)
  for (const identity of ['mission.bsd.autonomous.1', 'mission.rh.autonomous.6']) {
    assert.throws(() => readMissionHostConfig(identity, { projectId: COLLATZ_PROJECT_ID }), /scientific project launch binding/)
  }
})

test('every Collatz role receives its project guide once through fresh and retained policy delivery', () => {
  const projectId = COLLATZ_PROJECT_ID
  const guide = fs.readFileSync(path.join(root, projectGuidePath(projectId)!), 'utf8')
  assert.match(guide, /claim\.COLLATZ/)
  for (const role of ['role1', 'executive', 'researcher', 'helper', 'advisory', 'candidate_a1_reviewer',
    'admission_reviewer', 'admitter', 'closeout'] as const) {
    const opening = resolveParticipantInstructions(root, role, projectId)
    const request: ManagedParticipantRequest = {
      executionId: 'fixture-' + role, mode: 'goal', objective: 'Examine the selected question.', dynamicTools: [],
      instructionHierarchy: opening.instructionHierarchy,
      developerInstructions: [...opening.roleInstructions, 'Authenticated assignment.'].join('\n'),
    }
    assert.equal(effectiveParticipantInstructions(request, role, root, projectId), request)
    for (const wrong of [BSD_PROJECT_ID, RH_PROJECT_ID]) {
      assert.throws(() => effectiveParticipantInstructions(request, role, root, wrong), { code: 'retained_role_layout_mismatch' })
    }
    const policy = { projectId, role, expectedModelProvider: 'openai', expectedModel: 'gpt-6.3-astra',
      reasoningEffort: 'persistent', helperReasoningEffort: 'persistent', role1Collaboration: { mode: 'solo' } } as const
    const effective = effectiveParticipantModelRequest(request, policy)
    const { developerInstructions } = resolveGoalEpochInstructions(effective, [root])
    const runtime = participantRuntimePolicyText({ ...policy, allowInternalHelpers: true,
      policyRevision: mission + '@1', developerInstructions })
    for (const body of [developerInstructions, runtime]) {
      assert.equal(body.split(guide).length, 2, role)
      assert.doesNotMatch(body, foreignTarget)
      assert.doesNotMatch(body, /paired strategic peer collaboration is ENABLED/)
    }
  }
})

test('all seven generated Collatz carriers contain the actual brief and preserve the original editions', () => {
  const names = ['rh_role1', 'rh_investigation', 'rh_researcher', 'rh_helper', 'rh_historical', 'rh_restricted_review', 'fallback']
  const read = (edition: string, name: string) => {
    const text = fs.readFileSync(path.join(dist, 'agent-roles', edition, name + '.toml'), 'utf8')
    assert.match(text, /^developer_instructions = ".+"\n$/)
    return JSON.parse(text.slice('developer_instructions = '.length)) as string
  }
  const brief = fs.readFileSync(path.join(root, projectGuidePath(COLLATZ_PROJECT_ID)!), 'utf8').replace(/\r\n?/g, '\n')
  for (const name of names) {
    const carrier = read('collatz', name)
    assert.ok(carrier.startsWith('Selected scientific project: Collatz conjecture.'))
    assert.equal(carrier.split(brief).length, 2)
    assert.doesNotMatch(carrier, foreignTarget)
    for (const old of ['', 'birch_swinnerton_dyer']) assert.doesNotMatch(read(old, name), /claim\.COLLATZ/)
  }
})

test('Collatz proof attention and completion notices remain scoped to the new Mission', () => {
  const notices: string[] = []
  const notifications = new ParticipantNotifications(mission, {
    admit(item) {
      notices.push(item.title)
      return { operationId: item.operationId, disposition: 'admitted' }
    },
  }, undefined, COLLATZ_PROJECT_ID)
  const reference = (kind: string, identity: string) => ({ kind, identity, revision: 1, payload_sha256: 'a'.repeat(64) })
  notifications.observeSemanticResult({ operation: 'record_candidate', status: 'completed',
    result: { open_candidate_a1: { candidate_ref: reference('candidate', 'candidate-one'),
      retrieval_handle: 'candidate:candidate-one@1', classification: 'purported_complete_target_proof_or_disproof',
      disposition: 'proof', hold_lifecycle: 'open' } } })
  const state = {
    schema_version: 'mathematical_research.mission_host_current_state.v2',
    mission: { reference: reference('mission', mission), summary: { lifecycle: 'active', effective: true } },
    strategy: { reference: reference('strategy', 'strategy.collatz.primary.1'), summary: { mission_continuation: 'closeout' } },
    open_candidate_a1: [],
  }
  const admitted = { disposition: 'proved', theorem_or_counterexample_claim: 'Synthetic notice test only.',
    candidate_ref: { mission_id: mission, candidate_id: 'candidate:candidate-one', revision: 1, digest_sha256: 'a'.repeat(64) },
    admission_decision_ref: { decision_id: 'evidence:admission-one', digest_sha256: 'c'.repeat(64) } }
  for (const other of [RH_PROJECT_ID, BSD_PROJECT_ID]) {
    notifications.semanticStop({ ...state, admitted_result: { ...admitted, target: scientificProject(other).completeTarget } })
  }
  assert.deepEqual(notices, ['Collatz Candidate A1 requires review'])
  notifications.semanticStop({ ...state, admitted_result: { ...admitted, target: 'collatz' } })
  assert.deepEqual(notices, ['Collatz Candidate A1 requires review', 'Collatz Mission requested completion'])
})
