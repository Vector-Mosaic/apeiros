import assert from 'node:assert/strict'
import test from 'node:test'
import type { AgentCommunicationsNotification, MissionNotificationSink } from './agent-communications.js'
import type { JsonObject } from './mission-bridge.js'
import { BSD_PROJECT_ID, RH_PROJECT_ID } from './scientific-project.js'
import { ParticipantNotifications } from './participant-notifications.js'

function fixture(projectId: string = RH_PROJECT_ID) {
  const notices: AgentCommunicationsNotification[] = []
  const diagnostics: Readonly<Record<string, unknown>>[] = []
  const sink: MissionNotificationSink = {
    admit(value) { notices.push(structuredClone(value)); return { operationId: value.operationId, disposition: 'admitted' } },
  }
  return { notices, diagnostics, notifications: new ParticipantNotifications('mission', sink, value => diagnostics.push(value), projectId) }
}

function owner(kind: string, identity: string, summary: JsonObject): JsonObject {
  return { reference: { kind, identity, revision: 3, payload_sha256: 'a'.repeat(64) }, summary }
}

function scientificState(continuation = 'continue'): JsonObject {
  return {
    schema_version: 'mathematical_research.mission_host_current_state.v2',
    mission: owner('mission', 'mission', { lifecycle: 'active', effective: true }),
    strategy: owner('strategy', 'strategy', { mission_continuation: continuation }),
    open_candidate_a1: [], admitted_result: null,
  }
}

function openCandidate(): JsonObject {
  return {
    candidate_ref: { kind: 'candidate', identity: 'candidate-one', revision: 2, payload_sha256: 'b'.repeat(64) },
    retrieval_handle: 'candidate:candidate-one@2', classification: 'purported_complete_rh_proof_or_disproof',
    disposition: 'proof', hold_lifecycle: 'open',
  }
}

function admittedResult(): JsonObject {
  return { target: 'riemann_hypothesis', disposition: 'proved', theorem_or_counterexample_claim: 'PRIVATE MATHEMATICAL BODY',
    candidate_ref: { mission_id: 'mission', candidate_id: 'candidate:candidate-one', revision: 2, digest_sha256: 'b'.repeat(64) },
    admission_decision_ref: { decision_id: 'evidence:admission-one', digest_sha256: 'c'.repeat(64) } }
}

test('actual OPEN A1 semantic result and reconstructed inventory have one exact stable notice', () => {
  const h = fixture()
  h.notifications.observeSemanticResult({ operation: 'record_candidate', status: 'completed', result: { open_candidate_a1: openCandidate() } })
  const state = scientificState()
  state.open_candidate_a1 = [{ ...openCandidate(), canonical_effect: 'none', mathematical_effect: 'none' }]
  h.notifications.observeScientificState(state)
  assert.equal(h.notices.length, 1)
  assert.equal(h.notices[0]!.reason, 'critical')
  assert.equal(h.notices[0]!.title, 'RH Candidate A1 requires review')
  assert.match(h.notices[0]!.summary, /independent reconstruction and adversarial falsification are required/)
  assert.match(h.notices[0]!.summary, /candidate:candidate-one@2/)
  assert.equal(h.diagnostics[0]!.provider_effect_submitted, false)
})

test('ordinary research and native-looking completion do not become Mission completion notices', () => {
  const h = fixture()
  h.notifications.observeSemanticResult({ operation: 'record_context', status: 'completed', result: { mathematical_claim: 'PRIVATE BODY' } })
  h.notifications.observeScientificState(scientificState())
  h.notifications.semanticStop(scientificState())
  h.notifications.semanticStop(scientificState('pause'))
  assert.equal(h.notices.length, 0)
})

test('closeout needs the actual canonical admitted result, not Strategy intent alone', () => {
  const h = fixture()
  const state = scientificState('closeout')
  h.notifications.semanticStop(state)
  assert.equal(h.notices.length, 0)
  assert.equal(h.diagnostics[0]!.event, 'notification_projection_failed')
  state.admitted_result = admittedResult()
  h.notifications.semanticStop(state)
  h.notifications.semanticStop(state)
  assert.equal(h.notices.length, 1)
  assert.equal(h.notices[0]!.reason, 'completed')
  assert.match(h.notices[0]!.summary, /already-committed admitted result/)
  assert.doesNotMatch(h.notices[0]!.summary, /PRIVATE|checkpoint|Epoch/)
})

test('another Mission admitted result cannot authorize this Mission completion notice', () => {
  const h = fixture()
  const state = scientificState('closeout')
  const admitted = admittedResult()
  ;(admitted.candidate_ref as JsonObject).mission_id = 'another-mission'
  state.admitted_result = admitted
  h.notifications.semanticStop(state)
  assert.equal(h.notices.length, 0)
  assert.equal(h.diagnostics[0]!.event, 'notification_projection_failed')
})

test('actual ineffective Mission stop remains critical without scientific checkpoint coupling', () => {
  const h = fixture()
  const state = scientificState()
  state.mission = owner('mission', 'mission', { lifecycle: 'held', effective: false })
  h.notifications.semanticStop(state)
  assert.equal(h.notices.length, 1)
  assert.equal(h.notices[0]!.title, 'RH Mission stopped abnormally')
  assert.match(h.notices[0]!.summary, /held and ineffective/)
  assert.doesNotMatch(h.notices[0]!.summary, /checkpoint|Epoch/)
})

test('quota notice preserves the exact pause identity and selected same-account recovery meaning', () => {
  const h = fixture()
  h.notifications.usageSuspended('pause-one')
  h.notifications.usageSuspended('pause-one')
  assert.equal(h.notices.length, 1)
  assert.equal(h.notices[0]!.reason, 'critical')
  assert.match(h.notices[0]!.summary, /without abandoning/)
  assert.match(h.notices[0]!.summary, /same selected account/)
  assert.match(h.notices[0]!.summary, /deliberate pause remains effective/)
  assert.doesNotMatch(h.notices[0]!.summary, /explicit resume.*needed|Executive Epoch/)
})

test('outbox and diagnostic failures never escape into committed scientific operations', () => {
  const emitted: Readonly<Record<string, unknown>>[] = []
  const sink: MissionNotificationSink = { admit() { throw new Error('SECRET PROVIDER BODY') } }
  const notifications = new ParticipantNotifications('mission', sink, fields => { emitted.push(fields); throw new Error('private log failure') })
  assert.doesNotThrow(() => notifications.usageSuspended('pause-one'))
  assert.doesNotThrow(() => notifications.observeSemanticResult({ operation: 'record_candidate', status: 'completed', result: { open_candidate_a1: {} } }))
  assert.doesNotMatch(JSON.stringify(emitted), /SECRET|private log failure/)
  assert.deepEqual(emitted.map(value => value.event), ['notification_outbox_admission_failed', 'notification_projection_failed'])
})

test('Host failure notification includes no exception body, stack or arbitrary exception class', () => {
  const h = fixture()
  const error = new Error('SECRET PROVIDER BODY')
  error.name = 'PrivateFailureClass'
  h.notifications.hostFailure('failure-one', error)
  h.notifications.hostFailure('failure-one', error)
  assert.equal(h.notices.length, 1)
  assert.equal(h.notices[0]!.reason, 'critical')
  assert.doesNotMatch(JSON.stringify(h.notices), /SECRET|PrivateFailureClass|stack/)
})

test('unconfigured notification capability remains dormant', () => {
  const diagnostics: unknown[] = []
  const notifications = new ParticipantNotifications('mission', null, value => diagnostics.push(value))
  assert.doesNotThrow(() => notifications.observeScientificState({}))
  notifications.hostFailure('failure-one', new Error('private'))
  notifications.usageSuspended('pause-one')
  assert.deepEqual(diagnostics, [])
})

test('BSD A1 and final notices bind to the selected target through admission and omit private mathematics', () => {
  const h = fixture(BSD_PROJECT_ID)
  const candidate = { ...openCandidate(), classification: 'purported_complete_target_proof_or_disproof' }
  h.notifications.observeSemanticResult({ operation: 'record_candidate', status: 'completed', result: { open_candidate_a1: candidate } })
  const closed = scientificState('closeout')
  closed.admitted_result = admittedResult()
  h.notifications.semanticStop(closed)
  assert.equal(h.notices.length, 1, 'RH admission cannot close a BSD investigation')
  closed.admitted_result = { ...admittedResult(), target: 'birch_swinnerton_dyer' }
  h.notifications.semanticStop(closed)
  assert.deepEqual(h.notices.map(item => item.title), ['BSD Candidate A1 requires review', 'BSD Mission requested completion'])
  assert.doesNotMatch(JSON.stringify(h.notices), /PRIVATE MATHEMATICAL BODY/)
})
