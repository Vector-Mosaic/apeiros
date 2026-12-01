import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createHash } from 'node:crypto'
import test from 'node:test'
import { ManagedParticipantRecoveryPreflightError, projectNativeObservation, resolveGoalEpochInstructions } from '../../../packages/codex-thread-core/dist/index.js'
import type { ManagedParticipantRequest, ManagedParticipantState, GoalEpochOperationContext,
  GoalEpochNativeMaterialObservation, GoalEpochNativeMaterialCustodyOutcome, DynamicToolCall, DynamicToolCallResult } from '../../../packages/codex-thread-core/dist/index.js'
import { readMissionHostConfig, type MissionHostConfig } from './config.js'
import { BSD_PROJECT_ID, RH_PROJECT_ID, scientificProject } from './scientific-project.js'
import type { JsonObject, ParticipantMissionOwnerBridge } from './mission-bridge.js'
import { MissionBridgeError, PythonMissionBridge } from './mission-bridge.js'
import { ParticipantA1Archive, type A1ArchiveInputs } from './participant-a1-archive.js'
import { ParticipantMissionHost, participantGoalObjective, type ParticipantBoundaryCallbacks, type ParticipantNativeExecution, type ParticipantOperationalControl, type ParticipantToolOwners } from './participant-host.js'
import { ParticipantStateStore, participantRequestBindingMetadata, type ParticipantExecutionRecord, type ParticipantClosedNativeCustody,
  type ParticipantCodeModeCollection, type ParticipantRecoveryReference } from './participant-state.js'
import { ParticipantOperationCustody, ParticipantResultCustody, PARTICIPANT_RESULT_PAGE_BYTES } from './participant-results.js'
import { ParticipantCommunications, ParticipantRecordDirectory, participantDigest,
  type ParticipantCommunication, type ParticipantCommunicationOwners } from './participant-communications.js'
import { ParticipantAdmissionDeniedError, ParticipantControl } from './participant-control.js'
import { MissionExecutionObserver } from './execution-observer.js'
import { LocalParticipantObservationReader } from './participant-inspection.js'
import { effectiveParticipantInstructions, participantInstructionLayout, resolveParticipantInstructions } from './participant-instructions.js'
import { effectiveParticipantModelRequest } from './participant-model-policy.js'
import { planOpeningDelivery } from './opening-delivery.js'
import { ParticipantCalculations, type CalculationOwners } from './participant-calculations.js'
import { createParticipantCalculationStop, createParticipantRuntime } from './participant-runtime.js'
import type { ParticipantDirectionCustody, ParticipantDirectionRecord } from './participant-directions.js'

type Row = { record_kind: string; record_id: string; revision: number; payload_digest: string; document: JsonObject }
const row = (kind: string, id: string, document: JsonObject): Row => ({ record_kind: kind, record_id: id, revision: 1, payload_digest: 'a'.repeat(64), document: { record_id: id, ...document } })

function currentMissionSnapshot(): JsonObject {
  const purpose = { objective: 'Exact fixture mathematical objective', proof_standard: 'Preserve proof qualifications.',
    non_goals: [], closeout_conditions: { strategy_mission_continuation: 'closeout', semantic_effect: 'Record the exact final Strategy.' } }
  const executionPolicy = { provider: 'openai', model: 'gpt-6-astra', reasoning_effort: 'ultra', model_fallback: false,
    baseline_capabilities: ['rh_mission', 'shell', 'web_search', 'native_delegation'],
    selected_capabilities: { local_roots: [], mcp_servers: [], apps: [], browser: null },
    network: { public_egress: true, secretless: true, credential_inheritance: false,
      denied_destinations: ['loopback', 'private_internal', 'link_local', 'cloud_metadata'] },
    filesystem: { release_access: 'read_only', goal_workspace: 'fresh_private_writable', protected_credentials_access: 'denied' },
    automatic_installation: false }
  const strategy = { mission_continuation: 'continue', integrated_comparison: 'Retain the exact fixture comparison.', formal_requests: [] }
  return {
    schema_version: 'mathematical_research.mission_host_snapshot.v4',
    authorization_cut: { project_commit: 7, current_root_digest: 'a'.repeat(64), transition_head_digest: null, canonical_authority_digest: 'c'.repeat(64) },
    current_state: {
      schema_version: 'mathematical_research.mission_host_current_state.v2', project_id: 'project.riemann_hypothesis', mission_id: 'mission', observed_project_commit: 7,
      mission: { reference: { kind: 'mission', identity: 'mission', revision: 1, payload_sha256: 'a'.repeat(64) },
        summary: { lifecycle: 'active', effective: true, autonomous: true, fence_reason: null, fenced_at: null,
          strategy_ids: ['strategy.fixture'], purpose, execution_policy: executionPolicy, scientific_context_id: null } },
      strategy: { reference: { kind: 'strategy', identity: 'strategy.fixture', revision: 1, payload_sha256: 'd'.repeat(64) }, summary: strategy },
      checkpoint: null, latest_executive_epoch: null, open_candidate_a1: [], admitted_result: null,
      canonical_authority: { source_commit: 'a'.repeat(40), canonical_state_sha256: 'b'.repeat(64), canonical_authority_digest: 'c'.repeat(64) },
    },
    executive_orientation: {
      schema_version: 'mathematical_research.executive_orientation.v3',
      target: { target: 'riemann_hypothesis', statement: 'Every nontrivial zero of the Riemann zeta function has real part one half.', canonical_status: 'open' },
      mission: { handle: 'mission:mission@1', lifecycle: 'active', effective: true, autonomous: true, purpose, scientific_context_id: null },
      current_strategy: { handle: 'strategy:strategy.fixture@1', ...strategy, causal_inputs: [], serious_opportunities: [], selected_bets: [], attention_actions: [],
        context_treatment: [], creativity_treatment: [], reconsideration_conditions: [], reversal_conditions: [], revival_conditions: [], owner_refs: [] },
      scientific_context: { state: 'unbound', binding: null, root_reference: null, purpose: null, question: null,
        known_omissions: [], restricted_uses: [], restrictions: [], independence_treatment: null, treatments: [], source_changes: [], unavailable: [] },
      continuity: { checkpoint: null, mission_relation_to_checkpoint: 'no_checkpoint', strategy_relation_to_checkpoint: 'no_checkpoint',
        mission_strategy_changes_since_checkpoint: { state: 'no_checkpoint', counts_by_kind: {}, retrieve_call: null },
        checkpoint_attention: { unresolved_pointer_count: 0, retrieve_call: null } },
      proof_attention: { open_candidate_a1: [], admitted_result: null }, formal_attention: [],
      retrieval: { usage_call: { operation: 'usage', input: { for_operation: 'retrieve' } }, available_modes: ['read'], recommended_calls: [] },
    },
  }
}

function nativeState(id: string, request: ManagedParticipantRequest): ManagedParticipantState {
  const threadId = `thread-${id}`
  return { threadId, executionId: id, mode: request.mode, goal: { threadId, objective: request.objective,
    status: 'active', tokensUsed: 0, timeUsedSeconds: 0, createdAt: 1, updatedAt: 1 }, threadStatus: 'idle', activeTurnId: null, latestTurn: null,
    descendants: [], nativeMaterialObservations: [], freshness: 'fresh', observedAt: '2026-10-29T00:00:00Z', readErrors: [], lifecycle: 'active', commands: [], commandCoverage: 'connection_lifetime',
    pendingOwnerOperations: 0, uncertainInputs: [], control: { executionId: id, custodyId: `custody-${id}`, held: false, admittedTools: 0, admittedToolCalls: [], unresolvedCodeModeExecutions: [], commandSequence: 0, activeInference: 0, activeOwnerOperations: 0, blockedTools: 0, waitingInference: 0 } } as ManagedParticipantState
}

async function harness(admit: ParticipantOperationalControl['admit'] = async callback => callback(),
  settle: ParticipantOperationalControl['settle'] = async callback => callback(), blocked: () => boolean = () => false,
  calculationStop?: (host: ParticipantMissionHost, directory: string) => ParticipantToolOwners['stopCalculations'],
  quotaOnlyBlocked: () => boolean = () => false) {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'rh-participant-coordinator-'))
  const config = { runtimeDir: directory, statePath: path.join(directory, 'legacy.json'), goalsRoot: path.join(directory, 'goals'),
    repoRoot: path.join(directory, 'release'), projectId: 'project.riemann_hypothesis', missionId: 'mission', pollIntervalMs: 10,
    expectedModelProvider: 'openai', expectedModel: 'gpt-6-astra', reasoningEffort: 'ultra' } as MissionHostConfig
  config.admissionRequestSchema = { oneOf: [{ type: 'object', properties: { mode: { const: 'usage' } }, required: ['mode'], additionalProperties: false }] }
  const operations = ['retrieve', 'record_context', 'interpret_material', 'checkpoint']
  config.missionModelProjection = {
    semanticRequestSchemaVersion: 'mathematical_research.mission_semantic_request.v1',
    inputSchema: { type: 'object', properties: { operation: { enum: ['usage', ...operations] }, input: { type: 'object' } }, required: ['operation', 'input'], additionalProperties: false },
    usageIndex: { status: 'ok', semantic_operation_count: operations.length,
      operations: operations.map(operation => ({ operation, usage_call: { operation: 'usage', input: { for_operation: operation } } })) },
    operationGuides: Object.fromEntries(operations.map(operation => [operation, { status: 'ok', operation,
      input_schema: { type: 'object', properties: { exact_owner_field: { const: operation } } },
      examples: [{ call: { operation, input: { exact_owner_field: operation } } }] }])),
  }
  await fs.promises.mkdir(config.goalsRoot)
  const instructionRoot = path.join(config.repoRoot, 'docs', 'systems', 'mathematical_research', 'Instructions')
  for (const name of ['AGENTS.md', 'executive/AGENTS.md', 'executive/role1/AGENTS.md', 'executive/investigation/AGENTS.md',
    'Researcher.md', 'Helper.md', 'Restricted_Review.md', 'Grounding_Discovery_And_Capabilities.md', 'Admitted_Result_Closeout.md']) {
    const filename = path.join(instructionRoot, name)
    await fs.promises.mkdir(path.dirname(filename), { recursive: true })
    await fs.promises.writeFile(filename, 'Canonical fixture source: ' + name)
  }
  const store = new ParticipantStateStore(path.join(directory, 'participants.json'), 'mission')
  await store.load()
  const rows = new Map<string, Row>()
  const callbacks = new Map<string, ParticipantBoundaryCallbacks>()
  const live = new Map<string, ManagedParticipantState>()
  const calls: Array<{ operation: string; execution: string }> = []
  const stoppedNotices: Array<Parameters<ParticipantToolOwners['queueStoppedScientificCall']>[0]> = []
  const heldAuthors: Array<Parameters<ParticipantToolOwners['deliverStoppedScientificCalls']>[0]> = []
  const plannedPauses = new Set<string>()
  const nativeRequests: Array<{ operation: 'start' | 'recover' | 'resume' | 'find'; request: ManagedParticipantRequest }> = []
  const directionDeliveries = new Map<string, JsonObject>()
  const bound = new Set<string>()
  const restoredCustodies = new Map<string, Array<{ threadId: string; closed: ParticipantClosedNativeCustody[]; priorCustodyId: string | null }>>()
  const nativeFaults = new Map<string, { beforeRecoveryBinding?: Error; afterRecoveryBinding?: Error; stop?: Error;
    beforeNativeStart?: () => Promise<void> }>()
  let semanticCalls = 0
  let semanticFailure = false
  const bridge = {
    hostSnapshot: async () => currentMissionSnapshot(),
    admitParticipantRuntime: async () => ({ status: 'admitted', mission_id: 'mission', writer_epoch: 2,
      writer_owner: 'mission-runtime:mission', writer_creation_basis: 'same-principal-continuation',
      project_commit: 7, current_root_digest: 'a'.repeat(64), canonical_authority_digest: 'b'.repeat(64) }),
    readOrganization: async (request: { mode: string; kind?: string; id?: string }) => request.mode === 'mission_execution' ? { mission_id: 'mission', effective: true, lifecycle: 'active', mission_continuation: 'continue', admitted_result: null, open_a1: [], proof_progress_key: 'empty' } : ({ mission_id: 'mission', records: request.mode === 'read'
      ? [rows.get(`${request.kind}:${request.id}`)!] : [...rows.values()], next_after: null }),
    executeOrganizationOperation: async (request: { operation: string; input: JsonObject; operation_id: string }) => {
      calls.push({ operation: request.operation, execution: String(request.input.execution_id ?? '') })
      if (request.operation === 'report_execution') {
        const previous = rows.get(`participant:${request.input.participant_id}`)!
        const changed = { ...previous, revision: previous.revision + 1,
          document: { ...previous.document, execution_state: request.input.execution_state } }
        rows.set(`participant:${request.input.participant_id}`, changed)
        return { status: 'completed', operation_id: request.operation_id, result: {}, changes: [changed] }
      }
      return { status: 'completed', operation_id: request.operation_id, result: request.operation === 'bind_materialization' ? { disposition: 'continue' } : {}, changes: [] }
    },
    executeParticipantSemanticOperation: async () => { semanticCalls++; if (semanticFailure) throw new Error('lost response after committed original effect'); return { status: 'completed', error: null, result: { saved: true } } },
    originalParticipantOperation: async (operationId: string) => ({ state: 'effects_recorded', operation_id: operationId, effects: [{ command_id: 'original-command' }], final_response: 'unavailable' }),
    close: async () => undefined,
  } as unknown as ParticipantMissionOwnerBridge
  const native = (id: string, callback: ParticipantBoundaryCallbacks): ParticipantNativeExecution => ({
    start: async () => { await nativeFaults.get(id)?.beforeNativeStart?.(); calls.push({ operation: 'start-native', execution: id }) },
    stop: async () => {
      calls.push({ operation: 'stop-native', execution: id })
      const failure = nativeFaults.get(id)?.stop
      if (failure) throw failure
      bound.delete(id)
    },
    waitForFatalBoundaryFence: async () => undefined,
    reconcileStoppedParticipantGoalObjective: async (threadId: string, original: ManagedParticipantRequest, replacement: string) => {
      calls.push({ operation: 'reconcile-stopped-original-goal', execution: id })
      const previous = live.get(id)!
      assert.equal(previous.threadId, threadId)
      assert.equal(previous.goal!.status, 'paused')
      assert.ok([original.objective, replacement].includes(previous.goal!.objective))
      const goal = { ...previous.goal!, objective: replacement }
      live.set(id, { ...previous, goal })
      return goal
    },
    restoreClosedManagedCustody: (threadId: string, closed: readonly ParticipantClosedNativeCustody[], priorCustodyId: string | null = null) => {
      const original = restoredCustodies.get(id) ?? []
      original.push({ threadId, closed: structuredClone([...closed]), priorCustodyId })
      restoredCustodies.set(id, original)
    },
    startManagedParticipant: async (request: ManagedParticipantRequest) => {
      nativeRequests.push({ operation: 'start', request: structuredClone(request) })
      assert.equal(request.executionId, id)
      live.set(id, nativeState(id, request))
      bound.add(id)
      const identity = { threadId: `thread-${id}`, executionId: id, mode: request.mode }
      const activation = await callback.onManagedParticipantIdentityMaterialized({ ...identity, custodyId: `custody-${id}`, workspaceRoot: request.environments![0]!.cwd, activation: 'initial', objective: request.objective })
      if (activation?.deferInitialActivation) {
        const current = live.get(id)!
        const input = activation.initialInput ?? request.initialInput
        live.set(id, { ...current, goal: null, lifecycle: 'parking', control: { ...current.control!, held: true },
          ...(input ? { unsubmittedInitialTurnSha256: createHash('sha256').update(JSON.stringify([input.deliveryId, input.text])).digest('hex') } : {}) })
        calls.push({ operation: 'defer-first-activation', execution: id })
        return identity
      }
      if (activation && activation.objective !== undefined) {
        const current = live.get(id)!
        live.set(id, { ...current, goal: { ...current.goal!, objective: activation.objective } })
      }
      calls.push({ operation: 'activate', execution: id })
      return identity
    },
    recoverManagedParticipant: async (threadId: string, request: ManagedParticipantRequest) => {
      nativeRequests.push({ operation: 'recover', request: structuredClone(request) })
      calls.push({ operation: 'recover-native', execution: id })
      const before = nativeFaults.get(id)?.beforeRecoveryBinding
      if (before) throw before
      bound.add(id)
      await callback.onManagedParticipantIdentityMaterialized({ threadId, executionId: id, custodyId: `custody-${id}`, mode: request.mode, workspaceRoot: request.environments![0]!.cwd, activation: 'recover', objective: request.objective,
        nativeGoalState: live.get(id)!.goal === null ? 'absent' : 'present' })
      const after = nativeFaults.get(id)?.afterRecoveryBinding
      if (after) throw after
      const previous = live.get(id)!
      live.set(id, { ...previous, lifecycle: 'parking', control: { ...previous.control!, held: true } })
      return live.get(id)!
    },
    resumeManagedParticipant: async (threadId: string, request: ManagedParticipantRequest) => {
      nativeRequests.push({ operation: 'resume', request: structuredClone(request) })
      bound.add(id)
      await callback.onManagedParticipantIdentityMaterialized({ threadId, executionId: id, custodyId: `custody-${id}`, mode: request.mode, workspaceRoot: request.environments![0]!.cwd, activation: 'resume', objective: request.objective })
      const previous = live.get(id)!
      live.set(id, { ...previous, goal: request.mode === 'goal' ? { ...(previous.goal ?? nativeState(id, request).goal!), objective: request.objective, status: 'active' } : null,
        lifecycle: 'active', control: { ...previous.control!, held: false } })
      calls.push({ operation: 'activate', execution: id })
      return { threadId, executionId: id, mode: request.mode }
    },
    findMaterializedManagedParticipant: async (request: ManagedParticipantRequest) => {
      nativeRequests.push({ operation: 'find', request: structuredClone(request) })
      return null
    },
    readManagedParticipantState: async () => {
      assert.equal(bound.has(id), true, 'native read requires this boundary to own the managed participant')
      const previous = live.get(id)!
      live.set(id, { ...previous, control: { ...previous.control!, commandSequence: previous.commands.length } })
      return live.get(id)!
    },
    holdManagedParticipant: async () => {
      calls.push({ operation: 'hold-native', execution: id })
      assert.equal(bound.has(id), true, 'native hold cannot park an unbound recovery boundary')
      const previous = live.get(id)!
      live.set(id, { ...previous, control: { ...previous.control!, held: true } })
      return live.get(id)!.control!
    },
    releaseManagedParticipant: async () => {
      calls.push({ operation: 'release-native', execution: id })
      const previous = live.get(id)!
      live.set(id, { ...previous, control: { ...previous.control!, held: false } })
      return live.get(id)!.control!
    },
    parkManagedParticipant: async () => {
      calls.push({ operation: 'park-native', execution: id })
      assert.equal(bound.has(id), true, 'native park requires materialization in this boundary')
      live.set(id, { ...live.get(id)!, lifecycle: 'suspended' })
      return { state: 'parked', participant: live.get(id)! }
    },
    retireManagedParticipant: async () => { calls.push({ operation: 'retire', execution: id }); return { state: live.get(id)!.commands.length ? 'retained_execution' : 'retired', participant: live.get(id)!, stopResult: null } },
  } as unknown as ParticipantNativeExecution)
  function createHost(responsibilityChanged: ParticipantToolOwners['responsibilityChanged'] = async () => undefined,
    formal: ParticipantToolOwners['formal'] = async () => ({}),
    communicate: ParticipantToolOwners['communicate'] = async () => ({}), a1ArchiveHistory?: ParticipantToolOwners['a1ArchiveHistory']) {
    const host = new ParticipantMissionHost(config, bridge, { create(workspace, callback) {
      const id = path.basename(workspace).replace(/^participant-/, '')
      callbacks.set(id, callback)
      return native(id, callback)
    } }, null, store)
    const stopCalculations = calculationStop?.(host, directory)
    host.installOwners({ a1ArchiveHistory, inspect: async () => ({}), communicate, formal, formalTools: () => [], excludedFormalToolNames: () => [], proofAttention: async () => undefined,
      queueStoppedScientificCall: async notice => { stoppedNotices.push(notice) },
      hasPendingStoppedScientificCalls: async () => false,
      deliverStoppedScientificCalls: async author => { heldAuthors.push(author) },
      inputOpportunity: async () => undefined, reconcileInput: async executionId => { calls.push({ operation: 'reconcile-input', execution: executionId }) }, responsibilityChanged, organizationChanged: async () => [...directionDeliveries.values()], calculation: async () => ({}),
      stopCalculations: async (executionId, pauseId, closedCustodyId, quotaOnly) => {
        calls.push({ operation: 'stop-calculations', execution: executionId })
        return stopCalculations ? stopCalculations(executionId, pauseId, closedCustodyId, quotaOnly) : { status: 'ready' }
      }, calculationMaterials: async () => [] },
    { admit, settle, blocked, quotaOnlyBlocked, pauseOperationIdentity: async () => 'fixture-original-pause', isPlannedPause: id => plannedPauses.has(id),
      quotaSuspended: async () => undefined, changed: () => undefined })
    return host
  }
  const host = createHost()

  async function add(id: string, responsibility: string, role: ParticipantExecutionRecord['role'], assignmentId: string | null = null) {
    const workspaceRoot = path.join(config.goalsRoot, id)
    await fs.promises.mkdir(workspaceRoot)
    const participantId = `participant-${id}`
    if (!rows.has(`responsibility:${responsibility}`)) rows.set(`responsibility:${responsibility}`, row('responsibility', responsibility, {
      role: role === 'role1' ? 'role1' : 'investigation', mandate: 'Exact continuing fixture purpose', parent_responsibility_id: null, lifecycle: 'active', current_holder_participant_id: participantId,
    }))
    if (assignmentId) rows.set(`assignment:${assignmentId}`, row('assignment', assignmentId, { instructions: 'Exact continuing fixture purpose', lifecycle: 'active', parent_assignment_id: null, current_holder_participant_id: participantId, responsibility_id: responsibility }))
    rows.set(`participant:${participantId}`, row('participant', participantId, { role, status: 'active', responsibility_id: responsibility, assignment_id: assignmentId }))
    rows.set(`launch:launch-${id}`, row('launch', `launch-${id}`, {
      state: 'materialized', purpose: 'initial', participant_id: participantId, execution_id: id, native_thread_id: `thread-${id}`,
      target_kind: assignmentId ? 'assignment' : 'responsibility', target_id: assignmentId ?? responsibility,
    }))
    const request: ManagedParticipantRequest = { executionId: id, mode: 'goal', objective: 'Exact continuing fixture purpose', developerInstructions: 'Fixture only',
      instructionHierarchy: participantInstructionLayout(config.repoRoot, role).instructionHierarchy,
      dynamicTools: [], environments: [{ environmentId: 'local', cwd: workspaceRoot }] }
    const record: ParticipantExecutionRecord = { participantId, executionId: id, nativeThreadId: `thread-${id}`, nativeCustodyId: null, nativeCodeModeCollections: {}, closedNativeCustodies: {}, launchId: `launch-${id}`, dispatchId: `dispatch-${id}`,
      responsibilityId: responsibility, assignmentId, role, workspaceRoot, phase: 'suspended', request, originalOperationId: `dispatch-${id}`, dispatchRequest: {}, formalGrant: null,
      observationIncarnations: [], openingPortions: [], disposition: 'continue', failure: null, lastNativeState: null, createdAt: '2026-10-29T00:00:00Z', updatedAt: '2026-10-29T00:00:00Z' }
    await store.update(state => { state.executions[id] = record })
    live.set(id, nativeState(id, request))
  }
  async function waitFor(predicate: () => boolean) {
    const deadline = Date.now() + 3000
    while (!predicate()) { if (Date.now() >= deadline) throw new Error('fixture state did not arrive'); await new Promise(resolve => setTimeout(resolve, 5)) }
  }
  return { directory, config, store, rows, callbacks, live, calls, stoppedNotices, heldAuthors, plannedPauses, native, nativeRequests, bound, nativeFaults, directionDeliveries, restoredCustodies, bridge, host, createHost, add, waitFor,
    get semanticCalls() { return semanticCalls }, loseSemanticReply() { semanticFailure = true },
    async cleanup() { await fs.promises.rm(directory, { recursive: true, force: true }) } }
}

test('only the addressed successor receives its one-time note in the native opening, including after a dispatch retry', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  const note = 'The retained argument uses an independent pair of bounds.\nSee the original calculation for both hypotheses.'
  const mandate = 'Pursue the exact scientific purpose within the current responsibility.'
  const launches = [
    { id: 'incumbent', target: 'mission.role1', role: 'role1', purpose: 'initial' },
    { id: 'successor', target: 'mission.role1', role: 'role1', purpose: 'succession' },
    { id: 'other', target: 'investigation', role: 'executive', purpose: 'succession' },
  ]
  for (const { id, target, role, purpose } of launches) {
    if (!h.rows.has(`responsibility:${target}`)) h.rows.set(`responsibility:${target}`, row('responsibility', target, {
      role: role === 'role1' ? 'role1' : 'investigation', mandate, lifecycle: 'active',
      parent_responsibility_id: null, current_holder_participant_id: `participant-${id}`,
    }))
    h.rows.set(`participant:participant-${id}`, row('participant', `participant-${id}`, {
      role, status: purpose === 'succession' ? 'preparing' : 'active', responsibility_id: target, assignment_id: null,
    }))
    h.rows.set(`launch:${id}`, row('launch', id, { state: 'authorized', participant_id: `participant-${id}`,
      target_kind: 'responsibility', target_id: target, purpose, ...(id === 'successor' ? { opening_note: note } : {}) }))
  }
  const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
  h.bridge.executeOrganizationOperation = async (...args) => args[0].operation === 'authorize_dispatch'
    ? { status: 'completed', operation_id: args[0].operation_id, result: { disposition: 'dispatch' }, changes: [] }
    : execute(...args)
  await h.host.initialize()
  const overrides = new Map<string, string | null | undefined>()
  const owner = h.host as unknown as {
    launch(record: Row): Promise<void>
    boundaryFactory: { create(workspace: string, callbacks: ParticipantBoundaryCallbacks): ParticipantNativeExecution }
  }
  const create = owner.boundaryFactory.create.bind(owner.boundaryFactory)
  owner.boundaryFactory.create = (workspace, callbacks) => create(workspace, {
    ...callbacks, onManagedParticipantIdentityMaterialized: async identity => {
      const content = await callbacks.onManagedParticipantIdentityMaterialized(identity)
      assert.equal(identity.activation, 'initial')
      assert.equal(overrides.has(identity.executionId), false)
      overrides.set(identity.executionId, content?.initialContextText)
      return content
    },
  })
  for (const { id, target } of launches) {
    const launch = h.rows.get(`launch:${id}`)!
    await owner.launch(launch)
    await owner.launch(launch)
    const execution = h.host.executions().find(item => item.launchId === id)!
    const starts = h.nativeRequests.filter(item => item.operation === 'start' && item.request.executionId === execution.executionId)
    assert.equal(starts.length, 1)
    const ordinary = starts[0]!.request
    assert.equal(JSON.stringify(ordinary).includes(note.split('\n')[0]!), false)
    assert.equal(overrides.has(execution.executionId), true)
    const effectiveOpening = overrides.get(execution.executionId) ?? ordinary.initialContextText
    assert.equal(effectiveOpening!.split(note).length - 1, id === 'successor' ? 1 : 0)
    if (id === 'successor') assert.ok(effectiveOpening!.endsWith('\nOne-time succession note:\n' + note))
    assert.equal(h.rows.get(`responsibility:${target}`)!.document.mandate, mandate)
    assert.equal(execution.request.initialContextText, ordinary.initialContextText)
  }
})

test('a quota-held researcher keeps its local process through reset and checkpoints it for independent maintenance', async t => {
  let restriction: 'none' | 'quota' | 'maintenance' = 'none'
  const target = { executionId: 'root', nativeThreadId: 'thread-root', custodyId: 'custody-root',
    turnId: 'original-turn', itemId: 'original-command', processId: '75' }
  let liveProcess = true
  let checkpoints = 0
  const h = await harness(undefined, undefined, () => restriction !== 'none', () => async (_execution, _pause, _closed, quotaOnly) => {
    if (liveProcess && quotaOnly) return { status: 'continuing_local', continuing_targets: [target],
      calculations: [{ calculation_id: 'finite-example', state: 'continuing', target }] }
    if (liveProcess) { checkpoints++; liveProcess = false }
    return { status: 'ready' }
  }, () => restriction === 'quota')
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  const owner = h.host as unknown as {
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean): Promise<void>
    reconcileExecution(execution: ParticipantExecutionRecord): Promise<void>
    deliverQuotaCalculationUpdates(execution: ParticipantExecutionRecord, thread: string, boundary: ParticipantNativeExecution): Promise<void>
    toolOwners: ParticipantToolOwners
  }
  const original = () => h.host.lookupExecution('root')!
  await owner.startExecution(original(), true)
  const boundary = h.host.boundaryForExecution('root')!
  const park = boundary.parkManagedParticipant.bind(boundary)
  boundary.parkManagedParticipant = async (id, reason, pause, commands) => {
    if (commands?.length) {
      assert.equal(reason, 'usage_limited')
      assert.deepEqual(commands, [target])
      return { state: 'inference_held_with_local_compute', participant: { ...h.live.get('root')!, lifecycle: 'parking' } }
    }
    return park(id, reason, pause)
  }
  restriction = 'quota'
  h.host.setQuotaParkingActive(true)
  assert.equal((await h.host.pause('usage_limited', 'quota')).status, 'inference_held')
  assert.equal((await h.host.pause('usage_limited', 'same-outage-second-notice')).status, 'inference_held')
  assert.equal(checkpoints, 0)
  assert.equal(original().phase, 'suspending')
  assert.equal(original().lastNativeState?.state, 'inference_held_with_local_compute')
  await owner.reconcileExecution(original())
  assert.equal(liveProcess, true)
  assert.equal((await h.host.prepareResume()).status, 'ready')
  owner.toolOwners.calculation = async () => ({ state: 'pending', reason: 'registered_local_calculation_running' })
  let update: string | undefined
  boundary.presentParticipantInput = async (threadId, input, options) => {
    update = input.text
    await options!.onPrepared!({ version: 1, threadId, executionId: 'root', custodyId: 'custody-root',
      deliveryId: input.deliveryId, nativeItemId: 'ongoing-calculation', sourceName: 'fixture.jsonl', byteOffset: 1, nextOrdinal: 1 })
    return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: 'ongoing-calculation', reason: null }
  }
  await owner.deliverQuotaCalculationUpdates(original(), target.nativeThreadId, boundary)
  assert.match(update!, /still running at the latest read/)
  restriction = 'none'
  h.host.setQuotaParkingActive(false)
  await owner.reconcileExecution(original())
  assert.equal(original().phase, 'running')
  assert.equal(h.host.boundaryForExecution('root'), boundary)
  assert.equal(liveProcess, true)
  restriction = 'quota'
  h.host.setQuotaParkingActive(true)
  assert.equal((await h.host.pause('usage_limited', 'later-quota')).status, 'inference_held')
  restriction = 'maintenance'
  h.host.setQuotaParkingActive(false)
  assert.equal((await h.host.pause('operator_stop', 'backup')).status, 'stopped')
  assert.equal(original().phase, 'suspended')
  assert.equal(checkpoints, 1)
})

test('quota passes reuse closed workers only within one outage and recheck changed or unresolved originals', async t => {
  let quota = true
  let unresolved = true
  const h = await harness(undefined, undefined, () => true, (host, directory) => {
    const readClosed = createParticipantCalculationStop(host, new ParticipantCalculations({
      missionId: 'mission', directory: path.join(directory, 'calculations'),
      owners: new Proxy({} as CalculationOwners, { get: () => () => assert.fail('a closed execution has no live command owner') }),
    }))
    return async (...args) => {
      if (args[0] === 'unresolved' && args[1] === 'first denial') throw new Error('calculation owner unavailable')
      if (unresolved && args[0] === 'unresolved') return { status: 'pending', reason: 'closed_original_execution_custody_unavailable' }
      return readClosed(...args)
    }
  }, () => quota)
  t.after(() => h.cleanup())
  const ids = ['unchanged', 'changed', 'unresolved']
  for (const id of ids) await retainClosedSuspendedExecution(h, id)
  await h.store.update(state => {
    for (const id of ids) state.executions[id]!.phase = 'completed'
  })
  await h.host.initialize()
  h.host.setQuotaParkingActive(true)
  async function pass(label: string, reason: 'usage_limited' | 'operator_stop', expected: string[]) {
    const before = h.calls.length
    const result = await h.host.pause(reason, label)
    const visited = h.calls.slice(before).filter(call => call.operation === 'stop-calculations').map(call => call.execution)
    assert.deepEqual(visited.sort(), [...expected].sort(), label)
    return result
  }
  const first = await pass('first denial', 'usage_limited', ids)
  assert.equal(first.status, 'pending')
  assert.ok((first.participants as JsonObject[]).find(row => row.execution_id === 'unresolved')?.failure)
  await h.store.update(state => {
    const worker = state.executions.changed!
    const original = worker.closedNativeCustodies[worker.nativeCustodyId!]!
    worker.nativeCustodyId = 'next-closed-custody'
    worker.closedNativeCustodies = { ...worker.closedNativeCustodies, [worker.nativeCustodyId]: {
      ...original, custodyId: worker.nativeCustodyId, closedAt: '2026-10-29T00:02:00Z',
    } }
  })
  const second = await pass('later denial', 'usage_limited', ['changed', 'unresolved'])
  assert.equal(second.status, 'pending')
  assert.equal((second.participants as JsonObject[]).find(row => row.execution_id === 'unchanged')!.verified_by_pause_operation_id, 'first denial')
  assert.deepEqual((second.participants as JsonObject[]).filter(row => row.status === 'pending').map(row => row.execution_id).sort(),
    ['unresolved'])
  unresolved = false
  assert.equal((await pass('late settlement', 'usage_limited', ['unresolved'])).status, 'stopped')
  h.host.setQuotaParkingActive(false)
  h.host.setQuotaParkingActive(true)
  assert.equal((await pass('distinct outage', 'usage_limited', ids)).status, 'stopped')
  quota = false
  h.host.setQuotaParkingActive(false)
  assert.equal((await pass('maintenance', 'operator_stop', ids)).status, 'stopped')
})

test('quota passes reuse a held native worker after a fresh read and detect an intervening command', async t => {
  let quota = false
  let pending = false
  const h = await harness(undefined, undefined, () => quota, () => async () => ({
    status: pending ? 'pending' : 'ready', calculations: [], unregistered_pending_commands: pending ? ['local-work'] : [],
  }), () => quota)
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  const owner = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
  await owner.startExecution(h.host.lookupExecution('root')!, true)
  const boundary = h.host.boundaryForExecution('root')!
  const read = boundary.readManagedParticipantState.bind(boundary)
  let observations = 0
  boundary.readManagedParticipantState = async (...args) => { observations++; return read(...args) }
  const fullStops = () => h.calls.filter(call => call.operation === 'stop-calculations').length
  quota = true
  const denied = h.live.get('root')!
  h.live.set('root', { ...denied, goal: { ...denied.goal!, status: 'usageLimited' } })
  h.host.setQuotaParkingActive(true)
  assert.equal((await h.host.pause('usage_limited', 'first')).status, 'stopped')
  const stops = fullStops()
  const reads = observations
  h.live.set('root', { ...h.live.get('root')!, observedAt: '2026-10-29T00:00:01Z' })
  assert.equal((await h.host.pause('usage_limited', 'second')).status, 'stopped')
  assert.equal(fullStops(), stops)
  assert.ok(observations > reads, 'the live native session was freshly inspected')
  pending = true
  h.live.set('root', { ...h.live.get('root')!, commands: [{ itemId: 'local-work', turnId: 'prior',
    processId: '123', status: 'inProgress', exitCode: null, descendantStatus: 'unestablished' }] })
  assert.equal((await h.host.pause('usage_limited', 'after-command')).status, 'pending')
  assert.equal(fullStops(), stops + 1)
})

test('a command that exited without verified output permits quota recovery and identifies the original result to its author', async t => {
  let quota = false
  const target = { executionId: 'root', nativeThreadId: 'thread-root', custodyId: 'custody-root',
    turnId: 'original-turn', itemId: 'original-command', processId: '75' }
  const h = await harness(undefined, undefined, () => true, () => async (_execution, _pause, _closed, quotaOnly) =>
    quotaOnly ? { status: 'local_terminal_unverified', unverified_terminals: [{ calculationId: 'example', ...target }],
      calculations: [{ calculation_id: 'example', target, state: 'pending' }] } : { status: 'pending' }, () => quota)
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  const original = () => h.host.lookupExecution('root')!
  const owner = h.host as unknown as {
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
    deliverQuotaCalculationUpdates(execution: ParticipantExecutionRecord, thread: string, boundary: ParticipantNativeExecution): Promise<void>
    toolOwners: ParticipantToolOwners
  }
  await owner.startExecution(original(), true, true)
  quota = true
  assert.equal((await h.host.pause('usage_limited', 'quota')).status, 'inference_held')
  assert.equal(original().phase, 'suspending')
  assert.equal(original().lastNativeState?.state, 'inference_held_with_unverified_result')
  assert.equal((await h.host.prepareResume()).status, 'ready')
  const boundary = h.host.boundaryForExecution('root')!
  const messages: string[] = []
  owner.toolOwners.calculation = async () => ({ state: 'exited_without_verified_result' })
  boundary.presentParticipantInput = async (threadId, input, options) => {
    messages.push(input.text)
    await options!.onPrepared!({ version: 1, threadId, executionId: 'root', custodyId: 'custody-root',
      deliveryId: input.deliveryId, nativeItemId: 'quota-notice', sourceName: 'fixture.jsonl', byteOffset: 1, nextOrdinal: 1 })
    return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: 'original-turn', nativeInputId: 'quota-notice', reason: null }
  }
  boundary.reconcileParticipantInput = async (_thread, id) => ({ nextCursor: null,
    result: { state: 'accepted', deliveryId: id, nativeTurnId: 'original-turn', nativeInputId: 'quota-notice', reason: null } })
  await owner.deliverQuotaCalculationUpdates(original(), 'unrelated-thread', boundary)
  await owner.deliverQuotaCalculationUpdates(original(), target.nativeThreadId, boundary)
  await owner.deliverQuotaCalculationUpdates(original(), target.nativeThreadId, boundary)
  assert.equal(messages.length, 1)
  assert.match(messages[0]!, /exited without a verified result/)
  assert.match(messages[0]!, /"calculation_id":"example"/)
  quota = false
  assert.equal((await h.host.pause('operator_stop', 'maintenance')).status, 'pending')
  assert.equal((await h.host.prepareResume()).status, 'pending')
})

test('live allowance selects the attached participant connection and never materializes a parked family', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  assert.equal(h.host.attachedAccountBoundary(), null)
  await h.host.initialize()
  assert.equal(h.host.attachedAccountBoundary(), null)
  const owner = h.host as unknown as { startExecution(execution: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
  await owner.startExecution(h.host.lookupExecution('root')!, true)
  const serving = h.host.boundaryForExecution('root')
  assert.ok(serving)
  assert.equal(h.host.attachedAccountBoundary(), serving)
})

test('participant startup and recovery give the native boundary the exclusions for its own role and execution', async t => {
  const h = await harness()
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
  t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
  const grant = 'rh_mission_formal_grant', open = 'rh_mission_admission_open'
  const triage = 'rh_mission_a1_review', admission = 'rh_mission_admission'
  const attempt = 'rh_formal_attempt', calculation = 'rh_mission_calculation'
  const ordinary = [grant, open, triage, admission]
  const excluded = {
    role1: [triage, admission],
    executive: ordinary, researcher: ordinary, helper: ordinary, advisory: ordinary,
    candidate_a1_reviewer: [attempt, open, admission],
    admission_reviewer: [attempt, open, triage], admitter: [attempt, open, triage],
    closeout: [attempt, calculation, grant, open, triage, admission],
  } satisfies Record<ParticipantExecutionRecord['role'], string[]>
  const executions = [
    ...Object.keys(excluded).map(role => ({ role: role as ParticipantExecutionRecord['role'], recovery: true })),
    { role: 'researcher' as const, recovery: false },
  ]
  const expected = new Map<string, string[]>()
  for (const { role, recovery } of executions) {
    const id = role + (recovery ? '-return' : '-new')
    expected.set(id, excluded[role])
    const responsibility = role === 'role1' ? h.config.missionId + '.role1' : 'responsibility-' + role
    await h.add(id, responsibility, role, role === 'role1' || role === 'executive' ? null : 'assignment-' + id)
    if (!recovery) await h.store.update(state => {
      state.executions[id]!.phase = 'dispatch_authorized'
      state.executions[id]!.nativeThreadId = null
    })
  }
  // Stop at native process construction. The fixture tests the actual Host owner and
  // factory arguments; the boundary suite checks the resulting child process environment.
  const boundaryReached = new Error('captured participant boundary request')
  const observed = new Set<string>()
  const snapshot = currentMissionSnapshot()
  ;(snapshot.current_state as JsonObject).project_id = BSD_PROJECT_ID
  ;(snapshot.executive_orientation as JsonObject).target = { target: scientificProject(BSD_PROJECT_ID).completeTarget,
    statement: 'For every elliptic curve over the rationals, the arithmetic and analytic ranks agree.', canonical_status: 'open' }
  h.bridge.hostSnapshot = async () => snapshot
  const config = { ...h.config, projectId: BSD_PROJECT_ID, pythonPath: 'python3', codexHome: h.directory,
    missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
  runtime = await createParticipantRuntime(config, h.bridge, { create(workspace, _callbacks, selection) {
    const id = path.basename(workspace)
    assert.ok(selection)
    assert.equal(selection.executionId, id)
    assert.deepEqual([...selection.tools].sort(), [...expected.get(id)!].sort())
    observed.add(id)
    throw boundaryReached
  } })
  const owner = runtime.host as unknown as {
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
  }
  for (const [id] of expected) {
    await assert.rejects(owner.startExecution(runtime.host.lookupExecution(id)!, id.endsWith('-return'), true),
      (error: unknown) => error === boundaryReached)
  }
  assert.deepEqual(observed, new Set(expected.keys()))
})

test('cold and in-place bounded resume start only the unfinished interrupted turn and reconcile uncertain delivery without replay', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  const ids = ['cold', 'held', 'uncertain', 'partial', 'active', 'finished', 'quota', 'other-failure', 'quota-busy']
  for (const id of ids) {
    await h.add(id, 'mission.role1', 'admission_reviewer', 'assignment-' + id)
    await h.store.update(state => {
      const execution = state.executions[id]!
      execution.request = { ...execution.request, mode: 'turn', initialInput: { deliveryId: 'initial-' + id, text: 'Review the exact claim.' } }
    })
    const quotaFailure = id === 'quota' || id === 'quota-busy'
    const status = quotaFailure || id === 'other-failure' ? 'failed' : id === 'finished' ? 'completed' : id === 'active' ? 'inProgress' : 'interrupted'
    h.live.set(id, { ...h.live.get(id)!, mode: 'turn', goal: null,
      pendingOwnerOperations: id === 'quota-busy' ? 1 : 0,
      activeTurnId: status === 'inProgress' ? 'original-turn' : null, latestTurn: { id: 'original-turn', status, ...(quotaFailure ? { quotaFailure: true } : {}) } })
  }
  const owner = h.host as unknown as {
    boundaryFactory: { create(workspace: string, callback: ParticipantBoundaryCallbacks): ParticipantNativeExecution }
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert?: boolean): Promise<void>
    resumeExistingExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<void>
    reconcileExecution(execution: ParticipantExecutionRecord): Promise<void>
  }
  const create = owner.boundaryFactory.create.bind(owner.boundaryFactory)
  const starts: string[] = [], reconciled: string[] = []
  owner.boundaryFactory.create = (workspace, callback) => {
    const native = create(workspace, callback)
    const read = native.readManagedParticipantState.bind(native)
    const resume = native.resumeManagedParticipant.bind(native)
    let partial = false
    native.resumeManagedParticipant = async (...args) => {
      const identity = await resume(...args)
      partial = identity.executionId === 'partial'
      return identity
    }
    native.readManagedParticipantState = async (...args) => {
      const actual = await read(...args)
      if (partial && actual.lifecycle === 'active' && actual.latestTurn?.status === 'interrupted') {
        partial = false
        return { ...actual, control: null, freshness: 'partial', readErrors: [{ source: 'control', reason: 'fixture' }] }
      }
      return actual
    }
    native.presentParticipantInput = async (threadId, input, options) => {
      const id = threadId.slice('thread-'.length)
      assert.equal(options?.afterInterruptedTurn?.turnId, 'original-turn')
      assert.equal(options?.afterInterruptedTurn?.custodyId, 'custody-' + id)
      assert.equal(options?.afterInterruptedTurn?.quotaFailure, id === 'quota' ? true : undefined)
      if (id === 'quota') assert.match(input.text, /original operation ID/)
      assert.notEqual(input.deliveryId, 'initial-' + id)
      assert.notEqual(input.text, 'Review the exact claim.')
      const result = { deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: null, reason: null }
      if (!await options!.afterInterruptedTurn!.admit()) return { ...result, state: 'unavailable' }
      starts.push(id)
      if (id === 'uncertain') return { ...result, state: 'uncertain' }
      h.live.set(id, { ...h.live.get(id)!, activeTurnId: 'next-turn', latestTurn: { id: 'next-turn', status: 'inProgress' } })
      return { ...result, nativeTurnId: 'next-turn', state: 'accepted' }
    }
    native.reconcileParticipantInput = async (thread, deliveryId) => {
      reconciled.push(thread)
      return { result: { deliveryId, state: 'uncertain', nativeTurnId: null, nativeInputId: null, reason: null }, nextCursor: null }
    }
    return native
  }
  await h.host.initialize()
  for (const id of ids) {
    const held = id === 'held' || id === 'uncertain' || id === 'partial'
    await owner.startExecution(h.host.lookupExecution(id)!, true, held)
    if (held) {
      assert.ok(!starts.includes(id))
      const resume = () => owner.resumeExistingExecution(h.host.lookupExecution(id)!, h.host.boundaryForExecution(id)!)
      await Promise.all([resume(), resume()])
      if (id === 'uncertain') await resume()
      if (id === 'partial') {
        assert.equal(h.host.lookupExecution(id)!.phase, 'unknown')
        assert.ok(!starts.includes(id))
        await owner.reconcileExecution(h.host.lookupExecution(id)!)
      }
    }
    const execution = h.host.lookupExecution(id)!
    assert.equal(execution.phase, id === 'finished' ? 'completed' : ['uncertain', 'other-failure', 'quota-busy'].includes(id) ? 'unknown' : 'running')
    assert.equal(execution.nativeThreadId, 'thread-' + id)
    if (id === 'uncertain') assert.equal(execution.failure?.reason, 'native_turn_not_active_after_release')
  }
  assert.deepEqual(starts, ['cold', 'held', 'uncertain', 'partial', 'quota'])
  assert.deepEqual(reconciled, ['thread-uncertain', 'thread-uncertain'])
})

test('cold organization reconciles an offline holder change once; repeated or stale reads never enqueue correspondence', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  const target = { kind: 'responsibility' as const, id: 'mission.role1' }
  const key = `responsibility:${target.id}`
  const holder = (id: string) => ({ participantId: id, executionId: `execution-${id}`, nativeThreadId: `thread-${id}` })
  let available = true
  const deliveries: string[] = []
  const owners: ParticipantCommunicationOwners = {
    authorize: async () => undefined,
    resolve: async () => ({ ...holder(String(h.rows.get(key)!.document.current_holder_participant_id)), acceptsInput: available }),
    present: async recipient => { deliveries.push(recipient.participantId); return { state: 'accepted' } },
    reconcile: async () => { throw new Error('An accepted original cannot need reconciliation') },
  }
  const directory = path.join(h.directory, 'participant-communications')
  const before = row('responsibility', target.id, { current_holder_participant_id: 'before' })
  h.rows.set(key, before)
  const old = new ParticipantCommunications(directory, owners)
  await old.execute({ operation: 'send', operation_id: 'original', target, attention: 'next_input', body: 'Carry the corrected bound.' }, holder('author'))
  assert.deepEqual(deliveries, ['before'])

  const after = { ...before, revision: 2, payload_digest: 'b'.repeat(64), document: { current_holder_participant_id: 'after' } }
  h.rows.set(key, after)
  available = false
  const recovered = new ParticipantCommunications(directory, owners)
  const notified: string[] = []
  const host = h.createHost(async id => { notified.push(id); await recovered.onResponsibilityChanged(id) })
  await host.initialize()
  const opportunity = { ...holder('after'), responsibilityId: target.id }
  await recovered.onParticipantInputOpportunity(opportunity)
  assert.deepEqual(deliveries, ['before'], 'the unavailable successor must wait')
  available = true
  await recovered.onParticipantInputOpportunity(opportunity)
  assert.deepEqual(deliveries, ['before', 'after'], 'cold reconciliation preserved the original message for the new holder')
  const read = () => host.freshOrganization({ mode: 'read', ...target })
  await Promise.all(Array.from({ length: 81 }, read))
  await host.prepareResume()
  assert.deepEqual(notified, [target.id])

  h.rows.set(key, { ...after, revision: 3, payload_digest: 'c'.repeat(64), document: { current_holder_participant_id: 'third' } })
  await host.prepareResume()
  await read()
  await recovered.reconcileExecutionDeliveries(opportunity.executionId)
  assert.deepEqual(deliveries, ['before', 'after', 'third'])
  h.rows.set(key, after)
  await host.prepareResume()
  await read()
  assert.deepEqual(notified, [target.id, target.id], 'a stale reload cannot regress the cached responsibility')
  h.rows.set(key, { ...after, revision: 3, payload_digest: 'd'.repeat(64) })
  await assert.rejects(read(), /Organization revision changed content/)
  await assert.rejects(host.prepareResume(), /Organization revision changed content/)
})

test('participant research and root retrieve deliver attributed page images outside text paging', async () => {
  const h = await harness()
  try {
    await h.add('root', 'mission.role1', 'role1')
    const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/oAAAAABJRU5ErkJggg=='
    const page_images = { schema_version: 'mathematical_research.page_images.v1', items: [{ source_id: 'source.fixture',
      source_sha256: 'a'.repeat(64), page_number: 3, context_id: 'rd1:fixture:page3', mime_type: 'image/png',
      sha256: createHash('sha256').update(Buffer.from(png, 'base64')).digest('hex'), bytes: Buffer.from(png, 'base64').length, data_base64: png }] }
    const phrase = 'ζ(s) has a "qualified" bound.\n'
    const sourceText = phrase.repeat(Math.ceil(2 * PARTICIPANT_RESULT_PAGE_BYTES / Buffer.byteLength(phrase)))
    const selected = { mode: 'source_read', source_binding: { project_commit: 42 },
      items: [{ text: sourceText }], next_cursor: null }
    h.bridge.executeParticipantResearchRead = async () => ({ schema_version: 'mathematical_research.participant_research_read_result.v1',
      mode: 'retrieve', mission_id: 'mission', participant_id: 'participant-root', execution_id: 'root', native_thread_id: 'thread-root',
      project_commit_cut: 42, result: selected, page_images })
    h.bridge.executeParticipantSemanticOperation = async () => ({ schema_version: 'mathematical_research.mission_semantic_result.v1',
      operation: 'retrieve', status: 'completed', error: null, result: selected, page_images })
    const owner = h.host as unknown as { tool(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
      parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
      executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    for (const tool of ['rh_mission_research_read', 'rh_mission']) {
      const response = await owner.tool('root', { threadId: 'thread-root', turnId: 'turn', callId: tool, tool, namespace: null,
        arguments: tool === 'rh_mission' ? { operation: 'retrieve', input: selected } : { mode: 'retrieve', selection: selected } }, context)
      assert.equal(response.success, true)
      assert.deepEqual(response.contentItems[2], { type: 'inputImage', imageUrl: `data:image/png;base64,${png}` })
      const caption = response.contentItems[1]!
      assert.equal(caption.type, 'inputText')
      if (caption.type !== 'inputText') throw new Error('missing page attribution')
      assert.equal(JSON.parse(caption.text).page_image.context_id, 'rd1:fixture:page3')
      assert.doesNotMatch(response.contentItems[0]!.text, /data_base64/)
      const first = JSON.parse(response.contentItems[0]!.text)
      assert.equal(first.transport, 'host_private_json_pages')
      assert.equal(first.offset, 0)
      assert.ok(first.total_bytes > 2 * PARTICIPANT_RESULT_PAGE_BYTES)
      let page = first
      let metadata = first.content
      while (!page.complete) {
        const offset = page.next_offset
        const continuation = await owner.tool('root', { threadId: 'thread-root', turnId: 'turn', callId: `${tool}-${offset}`,
          tool: tool === 'rh_mission' ? 'rh_mission_page' : 'rh_mission_research_read_page', namespace: null,
          arguments: { handle: first.handle, offset } }, context)
        assert.equal(continuation.success, true)
        assert.equal(continuation.contentItems.length, 1)
        page = JSON.parse(continuation.contentItems[0]!.text)
        assert.equal(page.handle, first.handle)
        assert.equal(page.offset, offset)
        assert.equal(page.next_offset - offset, Buffer.byteLength(page.content))
        assert.ok(page.next_offset > offset)
        metadata += page.content
      }
      assert.equal(Buffer.byteLength(metadata), first.total_bytes)
      assert.equal(createHash('sha256').update(metadata).digest('hex'), first.payload_sha256)
      assert.deepEqual(JSON.parse(metadata).result, selected)
    }
  } finally { await h.cleanup() }
})

test('selected native command discovery checks permission and current member custody before exposing exact controls', async t => {
  const h = await harness()
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
  t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
  await h.add('owner', 'investigation', 'researcher', 'assignment.owner')
  await h.add('leader', 'mission.role1', 'role1')
  await h.add('outside', 'other', 'researcher', 'assignment.outside')
  const helper = 'thread-helper', custody = 'helper-custody'
  await h.store.update(state => { state.executions.owner!.nativeCustodyId = 'custody-owner' })
  const family = { executionId: 'owner', rootNativeThreadId: 'thread-owner', rootCustodyId: 'custody-owner' }
  await h.store.reconcileNativeHelpers({ ...family, members: [{ threadId: helper, parentThreadId: 'thread-owner', custodyId: 'old-custody' }] })
  await h.store.recordClosedNativeHelpers({ ...family, closed: [{ executionId: 'owner', nativeThreadId: helper,
    custodyId: 'old-custody', closedAt: new Date().toISOString(), finalCommandSequence: 1,
    commands: [{ turnId: 'old-turn', itemId: 'old-item', processId: '8888', exitCode: 0, status: 'completed', descendantStatus: 'settled' }] }] })
  const root = h.live.get('owner')!
  const command = { itemId: 'original-item', turnId: 'launch-turn', processId: '28874', status: 'inProgress', exitCode: null,
    descendantStatus: 'unestablished' as const, privateOutput: 'secret output' }
  let state: ManagedParticipantState = { ...root, threadId: helper, internalHelperParentThreadId: 'thread-owner',
    control: { ...root.control!, custodyId: custody }, commands: [command,
      { ...command, itemId: 'completed', processId: '41', status: 'completed', exitCode: 0 }] }
  let ownerReads = 0, familyReads = 0
  const readOrganization = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (request, caller, signal) => {
    if (request.mode !== 'authorize_execution_control') return readOrganization(request, caller, signal)
    assert.equal(request.id, 'participant-owner')
    assert.ok(['poll', 'write', 'interrupt', 'terminate'].includes(String(request.action)))
    if (!caller || !['participant-owner', 'participant-leader'].includes(caller.participantId)) throw new Error('outside authority')
    return { mission_id: 'mission', authorization: { target_participant_id: 'participant-owner', target_execution_id: 'owner',
      target_native_thread_id: 'thread-owner', action: request.action } }
  }
  const config = { ...h.config, pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
  runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No native launch needed') } })
  let nativeInterrupts = 0
  const boundary = { readManagedParticipantState: async (thread: string) => {
    ownerReads++
    if (thread === 'thread-owner') {
      familyReads++
      return { ...root, internalHelpers: [state], control: { ...root.control!, helpersCoverage: 'current_family_incarnation',
        helperMembers: [{ threadId: helper, parentThreadId: thread, custodyId: custody }] } }
    }
    assert.equal(thread, helper)
    return state
  }, controlManagedCommand: async (thread, operation) => {
    assert.equal(thread, helper)
    assert.equal(operation.action, 'interrupt')
    assert.equal(operation.custodyId, custody)
    nativeInterrupts++
    return { executionId: 'owner', custodyId: custody, operationId: operation.operationId, state: 'completed', reason: null, result: null }
  } } as ParticipantNativeExecution
  runtime.host.boundaryForExecution = id => id === 'owner' ? boundary : null
  const host = runtime.host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  let serial = 0
  async function list(id: string, input: JsonObject, execution: JsonObject = { execution_id: 'owner' }) {
    const thread = id === 'owner' ? helper : 'thread-' + id
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-' + id, callerThreadId: thread, turnId: 'turn',
      parentThreadId: id === 'owner' ? 'thread-owner' : null, depth: id === 'owner' ? 1 : 0, internalHelper: id === 'owner',
      status: 'active', executionId: id, grantId: null, assignmentId: null, mode: 'goal' } as GoalEpochOperationContext
    const result = await host.tool(id, { callId: 'lookup-' + serial++, tool: 'rh_mission_calculation', threadId: thread,
      turnId: 'turn', namespace: null, arguments: { action: 'list', ...execution, ...input } }, context)
    return { success: result.success, body: JSON.parse(result.contentItems[0]!.text) }
  }
  const missing = await list('owner', { page_size: 6 }, {})
  assert.equal(missing.success, false)
  assert.equal(missing.body.status, 'read_failed')
  assert.deepEqual(missing.body.error, { code: 'participant_calculation_execution_id_required', field: 'execution_id' })
  assert.deepEqual(missing.body.correction.list_call, { tool: 'rh_mission_calculation', arguments: { action: 'list', execution_id: 'owner' } })
  assert.match(missing.body.correction.message, /code_mode_list/)
  assert.equal((await list('owner', missing.body.correction.list_call.arguments)).success, true)
  assert.deepEqual((await list('owner', {})).body.calculations, [])
  const selector = { native_thread_id: helper }
  const scoped = await list('outside', { ...selector, process_id: '28874', custody_id: custody, page_size: 6 })
  assert.deepEqual(scoped.body.error, { code: 'participant_calculation_fields_invalid', field: 'page_size' })
  assert.deepEqual(scoped.body.correction.list_call.arguments, { action: 'list', execution_id: 'owner', ...selector, process_id: '28874', custody_id: custody })
  assert.equal((await list('outside', scoped.body.correction.list_call.arguments)).success, false)
  const noMember = await list('owner', { process_id: '28874' })
  assert.equal(noMember.body.error.field, 'native_thread_id')
  assert.deepEqual(noMember.body.correction.usage_call.arguments, { action: 'usage' })
  const denied = await list('outside', selector)
  assert.equal(denied.success, false)
  assert.equal(denied.body.commands, undefined)
  assert.equal(ownerReads, 0)
  const ids = { execution_id: 'owner', native_thread_id: helper, item_id: command.itemId, process_id: '28874', custody_id: custody }
  assert.equal(runtime.host.lookupExecution('owner')!.nativeHelpers![helper]!.nativeCustodyId, 'old-custody')
  for (const id of ['owner', 'leader']) {
    const result = await list(id, selector)
    assert.equal(result.body.status, 'available')
    const control = id === 'owner' ? { owner_tty_interrupt: { tool: 'write_stdin', arguments: { session_id: 28874, chars: '\u0003' } } }
      : { interrupt: { tool: 'rh_mission_calculation', arguments: { action: 'interrupt', ...ids } } }
    assert.deepEqual(result.body.commands, [{ ...ids, turn_id: command.turnId, ...control }])
    assert.doesNotMatch(JSON.stringify(result), /secret output|completed/)
  }
  assert.equal(familyReads, 1)
  assert.equal(runtime.host.lookupExecution('owner')!.nativeHelpers![helper]!.nativeCustodyId, custody)
  await runtime.control.snapshot()
  const admissions = t.mock.method(runtime.control, 'admit')
  for (const action of ['write', 'interrupt', 'terminate']) {
    const selfControl = await list('owner', { ...ids, action, ...(action === 'write' ? { chars: 'x' } : {}) })
    assert.equal(selfControl.body.reason, 'same_family_command_control_requires_independent_caller')
    assert.equal(selfControl.body.error.outcome, 'not_executed')
  }
  assert.equal(admissions.mock.callCount(), 0)
  assert.equal(nativeInterrupts, 0)
  const blocked = t.mock.method(runtime.control, 'activationBlocked', () => true)
  await list('owner', { ...ids, action: 'terminate' })
  assert.equal(admissions.mock.callCount(), 1)
  blocked.mock.restore()
  state = { ...state, control: { ...state.control!, held: false } }
  const activeTarget = await list('leader', { ...ids, action: 'interrupt' })
  assert.equal(activeTarget.body.reason, 'target_command_family_requires_held_settled_admission')
  assert.equal(activeTarget.body.error.outcome, 'not_executed')
  state = { ...state, control: { ...state.control!, held: true, familyAdmittedTools: 0, admittedTools: 0 } }
  const independent = await list('leader', { ...ids, action: 'interrupt' })
  assert.equal(independent.body.state, 'completed')
  assert.equal(admissions.mock.callCount(), 3)
  assert.equal(nativeInterrupts, 1)
  assert.deepEqual((await list('owner', { ...selector, process_id: '41' })).body.commands, [])
  const previousReads = ownerReads
  const old = await list('owner', { ...selector, custody_id: 'old-custody' })
  assert.equal(old.body.status, 'unavailable')
  assert.equal(old.body.commands, undefined)
  assert.equal(ownerReads, previousReads)
  state = { ...state, commandCoverage: 'closed_custody', commands: [...state.commands, { ...command, turnId: 'old-turn', itemId: 'old-item', processId: '8888' }] }
  assert.deepEqual((await list('owner', selector)).body.commands.map((row: JsonObject) => row.item_id), [command.itemId])
  state = { ...state, control: { ...state.control!, custodyId: 'replacement-custody' } }
  assert.equal((await list('owner', selector)).body.status, 'unavailable')
  state = { ...state, control: { ...state.control!, custodyId: custody }, commandCoverage: 'recovered_partial' }
  assert.equal((await list('owner', selector)).body.status, 'unavailable')
  state = { ...state, commandCoverage: 'connection_lifetime', internalHelperClosed: true, lifecycle: 'retired' }
  assert.equal((await list('owner', selector)).body.status, 'unavailable')
})

test('calculation output listing corrects a thread selector and keeps root and helper snapshots available as evidence', async t => {
  const h = await harness()
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
  t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
  const principal = { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' }
  const helper = { ...principal, nativeThreadId: 'thread-helper' }
  await h.add('root', 'mission.role1', 'role1')
  await h.store.update(state => { state.executions.root!.nativeCustodyId = 'custody-root' })
  await h.store.reconcileNativeHelpers({ executionId: 'root', rootNativeThreadId: principal.nativeThreadId,
    rootCustodyId: 'custody-root', members: [{ threadId: helper.nativeThreadId, parentThreadId: principal.nativeThreadId, custodyId: 'custody-helper' }] })
  const pages = new ParticipantResultCustody(path.join(h.directory, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(h.directory, 'participant-operations'), pages)
  const hash = (value: string) => createHash('sha256').update(value).digest('hex')
  for (const member of [principal, helper]) {
    const name = member === principal ? 'root' : 'helper'
    const key = hash(JSON.stringify(['custody-' + name, 'turn-' + name, 'call-' + name, 'cell-' + name]))
    const id = hash('root\0host-code-mode:' + key + ':0')
    const request = { tool: 'host_code_mode_collection', arguments: { collection_key: key, ordinal: 0 } }
    await operations.begin(id, member, request)
    await operations.complete(id, member, request, { status: 'collected', output: name + ' exact result' }, true)
    await h.store.update(state => {
      const root = state.executions.root!
      const target = member === principal ? root : root.nativeHelpers![member.nativeThreadId]!
      target.nativeCodeModeCollections[key] = { custodyId: 'custody-' + name, turnId: 'turn-' + name,
        callId: 'call-' + name, cellId: 'cell-' + name, ordinal: 0, collected: true,
        pendingOperationId: null, lastRetainedOperationId: id }
    })
  }
  const readOrg = h.bridge.readOrganization.bind(h.bridge)
  let failRead = false
  let denyInspection = false
  const privateMarker = 'private calculation owner diagnostic'
  h.bridge.readOrganization = async (request, ...args) => {
    if (denyInspection && request.mode === 'inspect') {
      throw new MissionBridgeError(privateMarker, 1, [{ code: 'permission_denied' }])
    }
    if (request.mode !== 'authorize_execution_control') return readOrg(request, ...args)
    assert.deepEqual(args[0], principal)
    if (failRead) throw new Error(privateMarker)
    return { mission_id: 'mission', authorization: { target_participant_id: principal.participantId, target_execution_id: 'root',
      target_native_thread_id: principal.nativeThreadId, action: request.action } }
  }
  const config = { ...h.config, pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
  runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No native launch needed to list retained output') } })
  const owner = runtime.host as unknown as { tool(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const context = { signal: new AbortController().signal, rootThreadId: principal.nativeThreadId, callerThreadId: helper.nativeThreadId,
    parentThreadId: principal.nativeThreadId, depth: 1, turnId: 'turn', status: 'active', internalHelper: true,
    grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const invoke = async (id: string, args: JsonObject, tool = 'rh_mission_calculation') => {
    const result = await owner.tool('root', { threadId: helper.nativeThreadId, turnId: 'turn', callId: id,
      tool, namespace: null, arguments: args }, context)
    return { success: result.success, body: JSON.parse(result.contentItems[0]!.text) }
  }
  const valid = { action: 'code_mode_list', execution_id: 'root', page_size: 20 }
  const wrong = { ...valid, native_thread_id: helper.nativeThreadId }
  const rejected = await invoke('wrong-selector', wrong)
  assert.equal(rejected.success, false)
  assert.equal(rejected.body.status, 'read_failed')
  assert.equal(rejected.body.error.code, 'participant_calculation_fields_invalid')
  assert.deepEqual(rejected.body.correction.call, { tool: 'rh_mission_calculation', arguments: valid })
  assert.match(rejected.body.correction.meaning, /native_thread_id/)
  assert.match(rejected.body.correction.meaning, /next_after/)
  const helperOperationId = (callId: string) => hash(['root', helper.nativeThreadId, callId].join('\0'))
  const failed = await operations.read(helperOperationId('wrong-selector'), principal)
  assert.equal(failed.success, false)
  assert.deepEqual(failed.response, rejected.body)
  assert.deepEqual(failed.request, { tool: 'rh_mission_calculation', arguments: wrong, native_actor: {
    root_thread_id: principal.nativeThreadId, parent_thread_id: principal.nativeThreadId, thread_id: helper.nativeThreadId,
    turn_id: 'turn', call_id: 'wrong-selector' } })
  assert.deepEqual(await invoke('wrong-selector', wrong), rejected)
  const listed = await invoke('fixed-list', rejected.body.correction.call.arguments)
  assert.equal(listed.success, true)
  assert.deepEqual(listed.body.collections.map((item: JsonObject) => item.native_thread_id).sort(), [helper.nativeThreadId, principal.nativeThreadId])
  const listId = helperOperationId('fixed-list')
  assert.deepEqual(listed.body.custody_reference, { reference: 'participant-operation:root#' + listId,
    identity: 'sha256:' + (await operations.read(listId, principal)).requestDigest })
  const retained = await runtime.host.readCalculationDemonstration('root', listId, principal)
  assert.deepEqual(retained.response, listed.body)
  assert.deepEqual(await invoke('fixed-list', valid), listed)
  const original = await invoke('read-original-list', { operation: 'original_operation', input: { operation_id: listId } }, 'rh_mission_organization')
  assert.deepEqual(original.body.original_response, listed.body)
  const first = await invoke('first-page', { ...valid, page_size: 1 })
  const last = await invoke('last-page', { ...valid, page_size: 1, after: first.body.next_after })
  assert.equal(first.body.next_after, first.body.collections[0].collection_key)
  assert.equal(last.body.next_after, null)
  assert.deepEqual([...first.body.collections, ...last.body.collections], listed.body.collections)
  const helperHead = listed.body.collections.find((item: JsonObject) => item.native_thread_id === helper.nativeThreadId)
  assert.match(listed.body.receipt_selection, /collection_key.*ordinal/)
  const rowSelection = { action: 'code_mode_receipt', execution_id: listed.body.execution_id, collection_key: helperHead.collection_key }
  const erroneous = { ...rowSelection, native_thread_id: helperHead.native_thread_id }
  const missingOrdinal = await invoke('receipt-without-ordinal', erroneous)
  assert.equal(missingOrdinal.success, false)
  assert.equal(missingOrdinal.body.error.code, 'participant_native_output_ordinal_invalid')
  assert.deepEqual(missingOrdinal.body.correction.call, { tool: 'rh_mission_calculation', arguments: { action: 'code_mode_list', execution_id: 'root' } })
  assert.deepEqual(await invoke('receipt-without-ordinal', erroneous), missingOrdinal)
  const retryList = await invoke('choose-receipt', missingOrdinal.body.correction.call.arguments)
  const row = retryList.body.collections.find((item: JsonObject) => item.collection_key === rowSelection.collection_key)
  const selection = { ...rowSelection, ordinal: row.ordinal }
  const extraThread = await invoke('receipt-with-thread', { ...erroneous, ordinal: row.ordinal })
  assert.equal(extraThread.success, false)
  assert.equal(extraThread.body.error.code, 'participant_calculation_fields_invalid')
  assert.deepEqual(extraThread.body.correction.call, { tool: 'rh_mission_calculation', arguments: selection })
  const wrongKey = await invoke('receipt-with-custody-id', { ...erroneous, collection_key: row.custodyId, ordinal: row.ordinal })
  assert.equal(wrongKey.success, false)
  assert.equal(wrongKey.body.error.code, 'participant_native_output_collection_key_invalid')
  assert.deepEqual(wrongKey.body.correction.call, missingOrdinal.body.correction.call)
  const receipt = await invoke('helper-output', extraThread.body.correction.call.arguments)
  assert.equal(receipt.success, true)
  assert.equal(receipt.body.original.response.output, 'helper exact result')
  denyInspection = true
  const denied = await invoke('denied-receipt', selection)
  assert.equal(denied.success, false)
  assert.equal(denied.body.status, 'read_failed')
  assert.equal(denied.body.original, undefined)
  assert.equal(denied.body.correction, undefined)
  assert.equal(JSON.stringify(denied.body).includes(privateMarker), false)
  denyInspection = false
  failRead = true
  const unavailable = await invoke('unavailable-list', valid)
  assert.equal(unavailable.success, false)
  assert.equal(unavailable.body.status, 'read_failed')
  assert.equal(JSON.stringify(unavailable.body).includes(privateMarker), false)
  failRead = false
  let collections = 0
  runtime.host.collectNativeCodeMode = async () => { collections++; throw new Error('lost collection reply') }
  const collect = { action: 'code_mode_collect', execution_id: 'root' }
  const uncertain = await invoke('collect-once', collect)
  assert.equal(uncertain.success, false)
  assert.equal(uncertain.body.status, 'not_confirmed')
  assert.deepEqual(await invoke('collect-once', collect), uncertain)
  assert.equal(collections, 1)
})

test('concurrent formal issuers preserve one personal grant and revalidate the retained receipt with Core', async t => {
  const h = await harness()
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
  t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
  await h.add('root', 'mission.role1', 'role1')
  await h.add('review', 'mission.role1', 'admission_reviewer', 'review-case')
  const reviewer = { participantId: 'participant-review', executionId: 'review', nativeThreadId: 'thread-review' }
  const role1 = { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' }
  const request = { participant_id: reviewer.participantId, assignment_revision: 1 }
  const target = { participant_id: reviewer.participantId, execution_id: reviewer.executionId, native_thread_id: reviewer.nativeThreadId }
  let fresh = 0, confirmations = 0, failConfirmation = false
  let releaseFirst!: () => void
  const bothIssued = new Promise<void>(resolve => { releaseFirst = resolve })
  h.bridge.issueParticipantFormalGrant = async (fields, caller, _signal, retained) => {
    assert.deepEqual(fields, request)
    assert.ok(caller.participantId === reviewer.participantId || caller.participantId === role1.participantId)
    if (retained !== undefined) {
      confirmations++
      if (failConfirmation) throw new Error('unconfirmed private owner response')
      return retained
    }
    const cut = 1087 + ++fresh
    if (fresh === 1) await bothIssued
    if (fresh === 2) releaseFirst()
    return { participant_binding: target, project_commit_cut: cut, grant_id: 'origin-' + cut }
  }
  const config = { ...h.config, pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
  runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No native launch needed') } })
  const { toolOwners } = runtime.host as unknown as { toolOwners: ParticipantToolOwners }
  const resolve = (caller: typeof reviewer, op: string) =>
    toolOwners.formal('rh_mission_formal_grant', request, caller, new AbortController().signal, op)
  const [self, parent] = await Promise.all([resolve(reviewer, 'self'), resolve(role1, 'parent')])
  const retained = runtime.host.lookupExecution(reviewer.executionId)!.formalGrant
  assert.deepEqual(self, retained)
  assert.deepEqual(parent, retained)
  assert.equal(fresh, 2)
  assert.equal(confirmations, 1)
  assert.deepEqual(await resolve(reviewer, 'self-again'), retained)
  assert.equal(confirmations, 2)
  failConfirmation = true
  await assert.rejects(resolve(role1, 'later-parent'), /unconfirmed private owner response/)
  assert.deepEqual(runtime.host.lookupExecution(reviewer.executionId)!.formalGrant, retained)
  assert.equal(runtime.host.lookupExecution(role1.executionId)!.formalGrant, null)
})

test('an assigned root opens its first formal page in one call; a helper cannot acquire the grant', async t => {
  for (const role of ['admission_reviewer', 'admitter', 'candidate_a1_reviewer'] as const) await t.test(role, async t => {
    const h = await harness()
    let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
    t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
    await h.add('worker', 'mission.role1', role, 'case-assignment')
    const assignment = h.rows.get('assignment:case-assignment')!
    assignment.revision = 7
    const target = role === 'candidate_a1_reviewer'
      ? { kind: 'candidate', identity: 'claimed-result' }
      : { kind: 'evidence', identity: 'evidence:intermediate-admission-case:' + 'd'.repeat(64) }
    assignment.document.formal_scope = { role, target: { ...target, revision: 1, payload_sha256: 'a'.repeat(64) },
      context: { id: 'context:admission-context', revision: 1, payload_sha256: 'b'.repeat(64) } }
    const principal = { participantId: 'participant-worker', executionId: 'worker', nativeThreadId: 'thread-worker' }
    const grant = { participant_binding: { participant_id: principal.participantId, execution_id: principal.executionId,
      native_thread_id: principal.nativeThreadId }, assignment: { revision: assignment.revision } }
    const calls: string[] = []
    h.bridge.issueParticipantFormalGrant = async (args, caller) => {
      assert.deepEqual(args, { participant_id: principal.participantId, assignment_revision: 7 })
      assert.deepEqual(caller, principal)
      calls.push('grant')
      return grant
    }
    let loseFirstRead = role === 'admitter'
    h.bridge.executeParticipantFormal = async (request, actualGrant, caller) => {
      assert.deepEqual(request, { mode: 'retrieve', page_size: 1 })
      assert.deepEqual(actualGrant, grant)
      assert.deepEqual(caller, principal)
      calls.push('retrieve')
      if (loseFirstRead) {
        loseFirstRead = false
        throw new Error('temporarily unavailable after grant')
      }
      return { mode: 'retrieve', items: [{ role: 'frozen_candidate' }], next_cursor: 'next', formal_guidance: { role } }
    }
    const config = { ...h.config, pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
    runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No native launch needed') } })
    const owner = runtime.host as unknown as {
      applyOrganizationRows(rows: Row[]): void
      constructRequest(launch: Row, id: string, root: string): Promise<{ request: ManagedParticipantRequest }>
      tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult>
    }
    owner.applyOrganizationRows([...h.rows.values()])
    const { request } = await owner.constructRequest(h.rows.get('launch:launch-worker')!, principal.executionId, h.directory)
    const opening = JSON.parse(request.initialContextText!)
    assert.deepEqual(opening.assignment, assignment.document)
    assert.equal(opening.target_retrieval_handle, `${target.kind}:${target.identity}@1`)
    const tool = role === 'candidate_a1_reviewer' ? 'rh_mission_a1_review' : 'rh_mission_admission'
    assert.match(request.dynamicTools!.find(spec => spec.name === tool)!.description, /mode=retrieve,page_size=1/)
    const first = opening.first_formal_call
    assert.deepEqual(first, { tool, arguments: { mode: 'retrieve', page_size: 1 } })
    const context = { rootThreadId: principal.nativeThreadId, callerThreadId: principal.nativeThreadId, parentThreadId: null, depth: 0,
      turnId: 'turn', signal: new AbortController().signal, assignmentId: assignment.record_id,
      executionId: principal.executionId, mode: 'turn', status: 'active' } as GoalEpochOperationContext
    const { toolOwners } = runtime.host as unknown as { toolOwners: ParticipantToolOwners }
    const helperBefore = await toolOwners.formal(tool, first.arguments, principal, context.signal, 'helper-read', 'helper-thread')
    assert.equal((helperBefore.error as JsonObject).code, 'participant_runtime_formal_grant_required')
    assert.deepEqual(calls, [])
    const read = (callId: string) => owner.tool(principal.executionId, { threadId: principal.nativeThreadId, turnId: 'turn',
      callId, namespace: null, tool: first.tool, arguments: first.arguments }, context)
    if (loseFirstRead) {
      const lost = await read('lost-read')
      assert.equal(lost.success, false)
      assert.equal(JSON.parse(lost.contentItems[0]!.text).status, 'read_failed')
      assert.deepEqual(runtime.host.lookupExecution(principal.executionId)?.formalGrant, grant)
    }
    const response = await read('first')
    assert.equal(response.success, true, response.contentItems[0]?.text)
    assert.deepEqual(JSON.parse(response.contentItems[0]!.text).formal_guidance, { role })
    const expected = role === 'admitter' ? ['grant', 'retrieve', 'retrieve'] : ['grant', 'retrieve']
    assert.deepEqual(calls, expected)
    const helperAfter = await toolOwners.formal(tool, first.arguments, principal, context.signal, 'next-read', 'helper-thread')
    assert.equal(helperAfter.next_cursor, 'next')
    assert.deepEqual(calls, [...expected, 'retrieve'])
    const code = role === 'candidate_a1_reviewer' ? 'candidate_a1_review_cursor_invalid' : 'admission_cursor_invalid'
    let failure = new MissionBridgeError('private diagnostic', 1, [{ code, message: 'private diagnostic' }],
      null, undefined, { action: 'execute_participant_formal' })
    h.bridge.executeParticipantFormal = async () => { throw failure }
    const failedPage = async (callId: string) => {
      const reply = await owner.tool(principal.executionId, { threadId: principal.nativeThreadId, turnId: 'turn', callId,
        namespace: null, tool, arguments: { mode: 'retrieve', page_size: 3, cursor: 'a'.repeat(64) } }, context)
      assert.equal(reply.success, false)
      assert.doesNotMatch(reply.contentItems[0]!.text, /private diagnostic/)
      return JSON.parse(reply.contentItems[0]!.text)
    }
    const denied = await failedPage('wrong-page-size')
    assert.equal(denied.status, 'read_failed')
    assert.equal(denied.error.code, code)
    assert.match(denied.correction.message, /continue_packet/)
    assert.deepEqual(denied.correction.reopen_call, first)
    failure = new MissionBridgeError('private diagnostic', 1, [{ code }], 'SIGTERM', undefined, { action: 'execute_participant_formal' })
    const interrupted = await failedPage('interrupted-page-read')
    assert.equal(interrupted.error.outcome, 'unresolved')
    assert.equal(interrupted.correction, undefined)
  })
})

test('formal submission before its personal grant is recoverable; a lost reply after dispatch stays uncertain', async t => {
  const h = await harness()
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
  t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
  await h.add('admitter', 'mission.role1', 'admitter', 'mixed-moment')
  const principal = { participantId: 'participant-admitter', executionId: 'admitter', nativeThreadId: 'thread-admitter' }
  const context = { signal: new AbortController().signal, rootThreadId: principal.nativeThreadId, callerThreadId: principal.nativeThreadId,
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'active', grantId: null, assignmentId: 'mixed-moment',
    executionId: principal.executionId, mode: 'goal' } as GoalEpochOperationContext
  const grant = { participant_binding: { participant_id: principal.participantId, execution_id: principal.executionId,
    native_thread_id: principal.nativeThreadId }, assignment: { revision: 1 } }
  const formalRequest = { mode: 'submit', disposition: 'authorize_exact_delta', decision_basis: 'Exact fixed-triple statement.',
    limitations: ['Fixed triple only.'], non_inferences: ['No simultaneous bound over all triples.'] }
  const committed: string[] = []
  h.bridge.issueParticipantFormalGrant = async (request, caller) => {
    assert.deepEqual(request, { participant_id: principal.participantId, assignment_revision: 1 })
    assert.deepEqual(caller, principal)
    return grant
  }
  h.bridge.executeParticipantFormal = async (request, actualGrant, caller, _signal, id) => {
    assert.deepEqual(request, formalRequest)
    assert.deepEqual(actualGrant, grant)
    assert.deepEqual(caller, principal)
    committed.push(id!)
    throw new Error('private detail from lost reply')
  }
  h.bridge.originalParticipantOperation = async id => {
    assert.deepEqual(committed, [id])
    return { state: 'effects_recorded', operation_id: id, effects: [{ command_id: 'formal-decision' }] }
  }
  const config = { ...h.config, pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
  runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No native launch needed') } })
  const owner = runtime.host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const call = async (callId: string, tool: string, args: JsonObject) => {
    const response = await owner.tool(principal.executionId, { callId, tool, threadId: principal.nativeThreadId, turnId: 'turn',
      namespace: null, arguments: args }, context)
    return { success: response.success, body: JSON.parse(response.contentItems[0]!.text) }
  }
  const usage = await call('usage', 'rh_mission_admission', { mode: 'usage' })
  assert.equal(usage.body.status, 'read_failed')
  assert.equal(usage.body.error.code, 'participant_runtime_formal_grant_required')
  assert.equal(usage.body.owner_read, undefined)
  const rejected = await call('early-submit', 'rh_mission_admission', formalRequest)
  assert.equal(rejected.success, false)
  assert.equal(rejected.body.status, 'rejected')
  assert.deepEqual(rejected.body.error, { code: 'participant_runtime_formal_grant_required', outcome: 'not_executed' })
  assert.equal(rejected.body.participant_id, principal.participantId)
  assert.equal(rejected.body.assignment_id, 'mixed-moment')
  assert.match(rejected.body.meaning, /rh_mission_formal_grant/)
  const recovered = await call('recover-rejected', rejected.body.owner_read.tool, rejected.body.owner_read.arguments)
  assert.deepEqual(recovered.body.original_request, { tool: 'rh_mission_admission', arguments: formalRequest })
  assert.deepEqual(recovered.body.original_response, rejected.body)
  assert.deepEqual(committed, [])

  assert.equal((await call('grant', 'rh_mission_formal_grant', { participant_id: principal.participantId, assignment_revision: 1 })).success, true)
  assert.deepEqual(await call('early-submit', 'rh_mission_admission', formalRequest), rejected)
  const uncertain = await call('new-submit', 'rh_mission_admission', formalRequest)
  assert.equal(uncertain.success, false)
  assert.equal(uncertain.body.status, 'not_confirmed')
  assert.equal(uncertain.body.error.outcome, 'unresolved')
  assert.deepEqual(committed, [uncertain.body.operation_id])
  const checked = await call('recover-dispatched', uncertain.body.owner_read.tool, uncertain.body.owner_read.arguments)
  assert.equal(checked.body.state, 'effects_recorded')
  assert.deepEqual(checked.body.effects, [{ command_id: 'formal-decision' }])
  assert.deepEqual(await call('new-submit', 'rh_mission_admission', formalRequest), uncertain)
  assert.equal(committed.length, 1)
})

test('intermediate Admission returns the field correction while uncertain formal submissions remain unresolved', async t => {
  for (const role of ['admission_reviewer', 'admitter'] as const) await t.test(role, async t => {
    const h = await harness()
    await h.add('worker', 'mission.role1', role, 'local-lemma')
    const issue = { code: 'intermediate_admission_terminal_field' }
    const command = { action: 'execute_participant_formal' }
    let failure = new MissionBridgeError('private diagnostic', 1, [issue], null, undefined, command)
    let attempts = 0
    const host = h.createHost(undefined, async () => { attempts++; throw failure })
    t.after(async () => { try { await host.close() } finally { await h.cleanup() } })
    const owner = host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-worker', callerThreadId: 'thread-worker',
      parentThreadId: null, depth: 0, turnId: 'turn', status: 'active', grantId: null, assignmentId: 'local-lemma',
      executionId: 'worker', mode: 'turn' } as GoalEpochOperationContext
    const args: JsonObject = role === 'admission_reviewer'
      ? { mode: 'submit', disposition: 'no_material_objection', review_finding: 'Checked the sum.',
        reconstruction: { hypotheses: 'a = 1', derivation: 'a + 1 = 2', conclusion: 'The sum is two.' } }
      : { mode: 'submit', disposition: 'authorize_exact_delta', decision_basis: 'Checked the sum.', verified_reconstruction: 'a'.repeat(64) }
    const call = async (callId: string, tool = 'rh_mission_admission', input = args) => {
      const result = await owner.tool('worker', { threadId: 'thread-worker', turnId: 'turn', callId, tool, namespace: null, arguments: input }, context)
      return { success: result.success, body: JSON.parse(result.contentItems[0]!.text) }
    }
    const denied = await call('submit')
    assert.equal(denied.success, false)
    assert.equal(denied.body.status, 'rejected')
    assert.deepEqual(denied.body.error, { ...issue, outcome: 'not_executed' })
    assert.match(denied.body.meaning, role === 'admission_reviewer' ? /review_finding/ : /decision_basis/)
    const read = await call('read', denied.body.owner_read.tool, denied.body.owner_read.arguments)
    assert.deepEqual(read.body.original_response, denied.body)
    assert.deepEqual(read.body.original_request, { tool: 'rh_mission_admission', arguments: args })
    assert.deepEqual(await call('submit'), denied)
    assert.equal(attempts, 1)
    for (const [id, error] of [
      ['interrupted', new MissionBridgeError('private diagnostic', 1, [issue], 'SIGTERM', undefined, command)],
      ['different-case-error', new MissionBridgeError('private diagnostic', 1, [{ code: 'admission_reconstruction_invalid' }], null, undefined, command)],
    ] as const) {
      failure = error
      const uncertain = await call(id)
      assert.equal(uncertain.body.status, 'not_confirmed')
      assert.equal(uncertain.body.error.outcome, 'unresolved')
      assert.doesNotMatch(JSON.stringify(uncertain), /private diagnostic/)
    }
  })
})

test('Role1 receives exact launch-pending and signed Decision grant refusals while interrupted issuance stays uncertain', async t => {
  const h = await harness()
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
  t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
  await h.add('root', 'mission.role1', 'role1')
  const handle = 'evidence:evidence:intermediate-admission-decision:' + 'a'.repeat(64) + '@1'
  const issue = { code: 'participant_formal_case_decided', decision_handle: handle, message: 'private diagnostic' }
  const command = { action: 'issue_participant_formal_grant' }
  let failure = new MissionBridgeError('private message', 1, [issue], null, undefined, command)
  let attempts = 0
  h.bridge.issueParticipantFormalGrant = async () => { attempts++; throw failure }
  const config = { ...h.config, pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
  runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No native launch needed') } })
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'active', grantId: null, assignmentId: null,
    executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const owner = runtime.host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const args = { participant_id: 'participant-admitter', assignment_revision: 1 }
  const call = async (callId: string, tool = 'rh_mission_formal_grant', input: JsonObject = args) => {
    const result = await owner.tool('root', { callId, tool, threadId: 'thread-root', turnId: 'turn', namespace: null, arguments: input }, context)
    return { success: result.success, body: JSON.parse(result.contentItems[0]!.text) }
  }
  const refused = await call('closed')
  assert.equal(refused.success, false)
  assert.equal(refused.body.status, 'rejected')
  assert.deepEqual(refused.body.error, { code: 'participant_formal_case_decided', outcome: 'grant_not_issued' })
  assert.deepEqual(refused.body.decision_read, { tool: 'rh_mission_research_read', arguments: {
    mode: 'retrieve', selection: { mode: 'read', purpose: 'Read the signed Decision on this exact Case.', ids: [handle] } } })
  assert.doesNotMatch(JSON.stringify(refused), /private/)
  const original = await call('read-original', 'rh_mission_organization', { operation: 'original_operation',
    input: { operation_id: refused.body.operation_id } })
  assert.deepEqual(original.body.original_response, refused.body)
  assert.deepEqual(original.body.original_request, { tool: 'rh_mission_formal_grant', arguments: args })
  assert.deepEqual(await call('closed'), refused)
  assert.equal(attempts, 1)
  const pendingIssue = { code: 'participant_formal_grant_launch_pending', outcome: 'grant_not_issued' }
  failure = new MissionBridgeError('private launch diagnostic', 1, [{ ...pendingIssue, message: 'private actor' }], null, undefined, command)
  const pending = await call('pending')
  assert.equal(pending.success, false)
  assert.equal(pending.body.status, 'rejected')
  assert.deepEqual(pending.body.error, pendingIssue)
  assert.match(pending.body.meaning, /worker can resolve its own personal grant at startup/)
  assert.equal(pending.body.owner_read, undefined)
  assert.doesNotMatch(JSON.stringify(pending), /private/)
  const pendingOriginal = await call('read-pending', 'rh_mission_organization', { operation: 'original_operation',
    input: { operation_id: pending.body.operation_id } })
  assert.deepEqual(pendingOriginal.body.original_response, pending.body)
  assert.deepEqual(pendingOriginal.body.original_request, { tool: 'rh_mission_formal_grant', arguments: args })
  assert.deepEqual(await call('pending'), pending)
  assert.equal(attempts, 2)
  const own = await call('own-pending', 'rh_mission_formal_grant', { ...args, participant_id: 'participant-root' })
  assert.equal(own.body.status, 'not_confirmed')
  const reviewHandle = 'evidence:evidence:intermediate-admission-review:' + 'b'.repeat(64) + '@1'
  const noAdmitter = { code: 'participant_formal_second_judgment_unneeded', outcome: 'grant_not_issued' }
  for (const review_handle of [undefined, reviewHandle]) {
    failure = new MissionBridgeError('private diagnostic', 1, [{ ...noAdmitter, review_handle }], null, undefined, command)
    const id = review_handle ? 'published' : 'not-escalated'
    const result = await call(id)
    assert.equal(result.body.status, 'rejected')
    assert.deepEqual(result.body.error, noAdmitter)
    assert.deepEqual(result.body.review_read?.arguments.selection.ids, review_handle ? [review_handle] : undefined)
    assert.deepEqual(await call(id), result)
  }
  for (const [name, error] of [
    ['malformed-review-handle', new MissionBridgeError('private', 1, [{ ...noAdmitter, review_handle: handle }], null, undefined, command)],
    ['interrupted-before-binding', new MissionBridgeError('private', 1, [pendingIssue], 'SIGTERM', undefined, command)],
    ['incomplete-pending', new MissionBridgeError('private', 1, [{ code: pendingIssue.code }], null, undefined, command)],
    ['generic', new MissionBridgeError('private', 2, [{ code: 'invalid_invocation' }], null, undefined, command)],
    ['interrupted', new MissionBridgeError('private', 1, [issue], 'SIGTERM', undefined, command)],
    ['other-action', new MissionBridgeError('private', 1, [issue], null, undefined, { action: 'execute_participant_formal' })],
    ['missing-reply', new MissionBridgeError('private', 1, [], null, undefined, command)],
    ['mixed', new MissionBridgeError('private', 1, [issue, { code: 'another_issue' }], null, undefined, command)],
    ['malformed-handle', new MissionBridgeError('private', 1, [{ ...issue, decision_handle: 'private path' }], null, undefined, command)],
  ] as const) {
    failure = error
    const uncertain = await call(name)
    assert.equal(uncertain.body.status, 'not_confirmed', name)
    assert.equal(uncertain.body.error.outcome, 'unresolved', name)
    assert.equal(uncertain.body.owner_read.arguments.input.operation_id, uncertain.body.operation_id, name)
    assert.equal(uncertain.body.decision_read, undefined, name)
    assert.doesNotMatch(JSON.stringify(uncertain), /private/)
  }
})

test('organic helper contributions use current parent authority and retain the actual native actor', async t => {
  const h = await harness()
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.store.update(state => { state.executions.root!.nativeCustodyId = 'root-custody' })
    await h.store.reconcileNativeHelpers({ executionId: 'root', rootNativeThreadId: 'thread-root', rootCustodyId: 'root-custody',
      members: [{ threadId: 'native-helper', parentThreadId: 'thread-root', custodyId: 'helper-custody' }] })
    const cursor = h.store.snapshot().queryCursorKey
    const fullRoster = t.mock.method(h.store, 'snapshot')
    const calls: unknown[][] = []
    h.bridge.executeParticipantSemanticOperation = async (...args) => { calls.push(args); return { status: 'recorded', operation_id: args[6] } }
    const owner = h.host as unknown as { tool(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult>;
      operations: { read(operationId: string, caller: unknown): Promise<{ request: JsonObject }> } }
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'native-helper',
      parentThreadId: 'thread-root', depth: 1, turnId: 'helper-turn', status: 'active', grantId: null,
      assignmentId: null, executionId: 'root', mode: 'goal', internalHelper: true } as GoalEpochOperationContext
    const call = { threadId: 'native-helper', turnId: 'helper-turn', callId: 'contribute', tool: 'rh_mission', namespace: null,
      arguments: { operation: 'record_context', input: { fixture: 'parent-owned contribution' } } }
    const saved = await owner.tool('root', call, context)
    assert.equal(saved.success, true)
    assert.deepEqual(calls[0]![1], { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' })
    assert.deepEqual(calls[0]![3], { cursor_mac_key: cursor })
    const operationId = String(JSON.parse(saved.contentItems[0]!.text).operation_id)
    const retained = await owner.operations.read(operationId, calls[0]![1])
    assert.deepEqual(retained.request.native_actor, { root_thread_id: 'thread-root', parent_thread_id: 'thread-root',
      thread_id: 'native-helper', turn_id: 'helper-turn', call_id: 'contribute' })
    const blocked = await owner.tool('root', { ...call, callId: 'appoint', tool: 'rh_mission_organization',
      arguments: { operation: 'appoint_successor', input: {} } }, context)
    assert.equal(blocked.success, false)
    assert.match(blocked.contentItems[0]!.text, /parent_participant_action_required/)
    assert.equal(calls.length, 1)
    await assert.rejects(owner.tool('root', call, { ...context, internalHelper: undefined }), /authenticated/)
    await assert.rejects(owner.tool('root', call, { ...context, parentThreadId: 'former-parent' }), /exact parent custody/)
    await assert.rejects(owner.tool('root', call, { ...context, turnId: 'former-turn' }), /authenticated/)
    assert.deepEqual(await owner.tool('root', call, context), saved)
    assert.equal(calls.length, 1)
    assert.equal(fullRoster.mock.callCount(), 0)
  } finally { await h.cleanup() }
})

test('participant capture translates native lineage and returns the actual verified Core custody reference', async () => {
  const h = await harness()
  try {
    await h.add('root', 'mission.role1', 'role1')
    const owner = h.host as unknown as { capture(executionId: string, observation: GoalEpochNativeMaterialObservation,
      context: GoalEpochOperationContext): Promise<GoalEpochNativeMaterialCustodyOutcome> }
    const calls: unknown[][] = []
    let receipt: JsonObject = { material_id: 'capture:retained-native', revision: 1,
      custody_status: 'store_cas_verified', canonical_effect: 'none' }
    h.bridge.captureParticipantMaterialObservation = async (...args) => { calls.push(args); return receipt }
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root',
      callerThreadId: 'thread-helper', parentThreadId: 'thread-root', depth: 1,
      turnId: 'helper-turn', status: 'active', grantId: null, assignmentId: null,
      executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const observation: GoalEpochNativeMaterialObservation = { observationId: 'helper-output',
      materialKind: 'output', content: 'Conditional helper result', rootThreadId: 'thread-root',
      parentThreadId: 'thread-root', childThreadId: 'thread-helper' }
    assert.deepEqual(await owner.capture('root', observation, context), {
      status: 'captured', observationId: 'helper-output', captureRef: { materialId: 'capture:retained-native', revision: 1 },
    })
    assert.deepEqual(calls, [[{
      observation_id: 'helper-output', material_kind: 'output', content: 'Conditional helper result',
      native_lineage: { root_thread_id: 'thread-root', parent_thread_id: 'thread-root', child_thread_id: 'thread-helper' },
    }, { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' }]])
    for (const changed of [
      { ...observation, rootThreadId: 'foreign-root' },
      { ...observation, childThreadId: 'foreign-child' },
      { ...observation, parentThreadId: 'foreign-parent' },
    ]) await assert.rejects(owner.capture('root', changed, context), /exact execution custody or native lineage/)
    assert.equal(calls.length, 1)
    const rootObservation = { ...observation, observationId: 'root-output', childThreadId: 'thread-root' }
    assert.equal((await owner.capture('root', rootObservation, { ...context, callerThreadId: 'thread-root',
      parentThreadId: null, depth: 0, status: 'root' })).observationId, 'root-output')
    receipt = { ...receipt, custody_status: 'unverified' }
    await assert.rejects(owner.capture('root', observation, context), /no verified custody receipt/)
    assert.equal(h.store.snapshot().materialCustodyFailures.length, 1)
  } finally { await h.cleanup() }
})

test('completed parent cognition does not mark its live or uncollected native helper family completed', async () => {
  const h = await harness()
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.host.initialize()
    const owner = h.host as unknown as { recordNativeCompletion(execution: ParticipantExecutionRecord,
      actual: ManagedParticipantState): Promise<boolean> }
    const original = h.live.get('root')!
    const helper: ManagedParticipantState = { ...structuredClone(original), threadId: 'thread-helper', mode: 'turn', goal: null,
      internalHelperParentThreadId: 'thread-root', latestTurn: { id: 'helper-turn', status: 'completed' },
      control: { ...original.control!, custodyId: 'custody-helper' } }
    const completed: ManagedParticipantState = { ...structuredClone(original), goal: { ...original.goal!, status: 'complete' },
      internalHelpers: [helper], control: { ...original.control!, helpersCoverage: 'current_family_incarnation', helperGeneration: 1,
        helperMembers: [{ threadId: helper.threadId, parentThreadId: 'thread-root', custodyId: 'custody-helper' }],
        familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } }
    const variants: ManagedParticipantState[] = [
      { ...completed, control: { ...completed.control!, familyActiveInference: 1 } },
      { ...completed, control: { ...completed.control!, familyWaitingInference: 1 } },
      { ...completed, internalHelpers: undefined },
      { ...completed, internalHelpers: [{ ...helper, pendingOwnerOperations: 1 }] },
      { ...completed, internalHelpers: [{ ...helper, control: { ...helper.control!, helperRetirementEligible: false } }] },
      { ...completed, internalHelpers: [{ ...helper, activeTurnId: 'helper-live-turn' }] },
      { ...completed, internalHelpers: [{ ...helper, commandCoverage: 'recovered_partial' }] },
      { ...completed, internalHelpers: [{ ...helper, commands: [{ itemId: 'helper-command', turnId: 'helper-turn',
        processId: 'helper-process', status: 'inProgress', exitCode: null, descendantStatus: 'unestablished' }] }] },
    ]
    for (const actual of variants) {
      assert.equal(await owner.recordNativeCompletion(h.host.lookupExecution('root')!, actual), false)
      assert.notEqual(h.host.lookupExecution('root')!.phase, 'completed')
    }
    const pending: ParticipantExecutionRecord = { ...h.host.lookupExecution('root')!, nativeHelpers: {
      'thread-helper': { nativeThreadId: 'thread-helper', parentThreadId: 'thread-root', nativeCustodyId: 'custody-helper',
        closedNativeCustodies: {}, nativeCodeModeCollections: { retained: { custodyId: 'custody-helper',
          turnId: 'helper-turn', callId: 'helper-cell-call', cellId: 'helper-cell', ordinal: 0,
          pendingOperationId: null, lastRetainedOperationId: null, collected: false } } },
    } }
    assert.equal(await owner.recordNativeCompletion(pending, completed), false)
    assert.equal(await owner.recordNativeCompletion(h.host.lookupExecution('root')!, completed), true)
    assert.equal(h.host.lookupExecution('root')!.phase, 'completed')
  } finally { await h.cleanup() }
})

test('a held restart recovers legacy terminal work once and resumes only continuing research', async t => {
  let blocked = true
  const h = await harness(async action => action(), async action => action(), () => blocked)
  t.after(() => h.cleanup())
  await retainClosedSuspendedExecution(h, 'goal')
  await h.add('turn', 'mission.role1', 'helper', 'assignment-turn')
  await h.add('continuing', 'mission.role1', 'researcher', 'assignment-continuing')
  // Earlier Hosts parked even completed cognition. Preserve the exact original
  // closure and let this Host ask native once whether its retained goal is done.
  await h.store.update(state => {
    const previous = state.executions.goal!.lastNativeState!.participant as JsonObject
    previous.goalStatus = 'complete'
    previous.latestTurn = { id: 'goal-final', status: 'completed' }
    const turn = state.executions.turn!
    state.executions.turn = { ...turn, request: { ...turn.request, mode: 'turn',
      initialInput: { deliveryId: 'initial-turn', text: 'Check the finite case.' } } }
  })
  const goal = h.live.get('goal')!
  h.live.set('goal', { ...goal, goal: { ...goal.goal!, status: 'complete' },
    latestTurn: { id: 'goal-final', status: 'completed' } })
  h.live.set('turn', { ...h.live.get('turn')!, mode: 'turn', goal: null,
    latestTurn: { id: 'helper-final', status: 'completed' } })

  const reconcile = (host: ParticipantMissionHost, id: string): Promise<void> =>
    (host as unknown as { reconcileExecution(execution: ParticipantExecutionRecord): Promise<void> })
      .reconcileExecution(host.lookupExecution(id)!)
  const count = (operation: string, id: string) => h.calls.filter(call => call.operation === operation && call.execution === id).length
  await h.host.initialize()
  for (const id of ['goal', 'turn', 'continuing']) await reconcile(h.host, id)
  assert.equal((await h.host.pause('operator_stop', 'first-pause')).status, 'stopped')
  const parked = h.store.snapshot().executions
  const atNativePark = new Set<string>()
  let release!: () => void
  const wait = new Promise<void>(resolve => { release = resolve })
  for (const id of ['goal', 'turn', 'continuing']) {
    const boundary = h.host.boundaryForExecution(id)!
    const park = boundary.parkManagedParticipant.bind(boundary)
    boundary.parkManagedParticipant = async (...args) => {
      atNativePark.add(id)
      await wait
      return park(...args)
    }
    const actual = h.live.get(id)!
    h.live.set(id, { ...actual, observedAt: new Date(Date.parse(actual.observedAt) + 1000).toISOString() })
  }
  const shutdown = h.host.pause('operator_stop', 'service-shutdown')
  try {
    await h.waitFor(() => atNativePark.size === 3)
    // A process cutoff here must retain each completed peer's actual disposition.
    const disk = await new ParticipantStateStore(h.store.filename, 'mission').load()
    for (const id of ['goal', 'turn']) {
      assert.equal(disk.executions[id]!.phase, 'completed')
      assert.equal(parked[id]!.lastNativeState!.lifecycle, 'suspended')
      assert.deepEqual(disk.executions[id]!.lastNativeState, parked[id]!.lastNativeState)
    }
    assert.equal(disk.executions.continuing!.phase, 'suspending')
  } finally {
    release()
    assert.equal((await shutdown).status, 'stopped')
  }
  for (const id of ['goal', 'turn']) assert.deepEqual(h.host.lookupExecution(id)!.lastNativeState, parked[id]!.lastNativeState)
  await h.host.close()
  for (const id of ['goal', 'turn']) {
    const execution = h.host.lookupExecution(id)!
    assert.equal(execution.phase, 'completed')
    assert.equal(count('recover-native', id), 1)
    assert.equal(count('activate', id), 0)
    assert.equal(count('stop-native', id), 1)
    assert.ok(count('stop-calculations', id) >= 1)
    assert.equal(execution.closedNativeCustodies[execution.nativeCustodyId!]!.nativeThreadId, execution.nativeThreadId)
  }
  assert.equal(h.host.lookupExecution('continuing')!.phase, 'suspended')

  const restart = h.createHost()
  await restart.initialize()
  for (const id of ['goal', 'turn', 'continuing']) await reconcile(restart, id)
  assert.equal((await restart.pause('operator_stop', 'second-pause')).status, 'stopped')
  blocked = false
  for (const id of ['goal', 'turn', 'continuing']) await reconcile(restart, id)
  for (const id of ['goal', 'turn']) {
    assert.equal(restart.lookupExecution(id)!.phase, 'completed')
    assert.equal(restart.boundaryForExecution(id), null)
    assert.equal(count('start-native', id), 1)
    assert.equal(count('activate', id), 0)
  }
  assert.equal(restart.lookupExecution('continuing')!.phase, 'running')
  assert.equal(count('activate', 'continuing'), 1)

  const assignment = h.rows.get('assignment:assignment-turn')!
  assignment.revision++
  assignment.document.lifecycle = 'completed'
  await restart.freshOrganization({ mode: 'list' })
  await reconcile(restart, 'turn')
  if (restart.lookupExecution('turn')!.phase !== 'retired') await reconcile(restart, 'turn')
  assert.equal(restart.lookupExecution('turn')!.phase, 'retired')
  assert.equal(count('retire', 'turn'), 1)
  blocked = true
  await restart.pause('operator_stop', 'fixture-close')
  await restart.close()
})

test('live reconciliation closes only drained held completions and joins a concurrent pause', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('working', 'mission.role1', 'role1')
  for (const id of ['held', 'calculating', 'unheld']) {
    await h.add(id, 'mission.role1', 'researcher', 'assignment-' + id)
    const actual = h.live.get(id)!
    h.live.set(id, { ...actual, goal: { ...actual.goal!, status: 'complete' } })
  }
  const owner = h.host as unknown as {
    toolOwners: ParticipantToolOwners
    reconcileExecution(execution: ParticipantExecutionRecord): Promise<void>
  }
  owner.toolOwners.calculationMaterials = async id => id === 'calculating'
    ? [{ calculation_id: 'ongoing-calculation', state: 'running' }] : []
  const reconcile = (id: string) => owner.reconcileExecution(h.host.lookupExecution(id)!)
  await h.host.initialize()
  for (const id of ['working', 'held', 'calculating', 'unheld']) await reconcile(id)
  const unheld = h.live.get('unheld')!
  h.live.set('unheld', { ...unheld, control: { ...unheld.control!, held: false } })
  for (const id of ['working', 'calculating', 'unheld']) {
    await reconcile(id)
    assert.ok(h.host.boundaryForExecution(id))
  }
  assert.equal(h.host.lookupExecution('working')!.phase, 'running')
  assert.equal(h.calls.some(call => call.operation === 'stop-native'), false)

  const boundary = h.host.boundaryForExecution('held')!
  let enterFence = false
  let releaseFence!: () => void
  const fence = new Promise<void>(resolve => { releaseFence = resolve })
  boundary.waitForFatalBoundaryFence = async () => { enterFence = true; await fence }
  const releasing = reconcile('held')
  try {
    await h.waitFor(() => enterFence)
    assert.equal(h.host.lookupExecution('held')!.phase, 'completed')
    const pausing = h.host.pause('operator_stop', 'pause-during-live-release')
    releaseFence()
    await releasing
    assert.equal((await pausing).status, 'stopped')
  } finally { releaseFence() }
  const closed = h.host.lookupExecution('held')!
  assert.equal(closed.phase, 'completed')
  assert.equal(closed.closedNativeCustodies[closed.nativeCustodyId!]!.nativeThreadId, 'thread-held')
  assert.equal(h.host.boundaryForExecution('held'), null)
  assert.deepEqual(h.calls.filter(call => call.execution === 'held' &&
    ['start-native', 'stop-native', 'activate', 'park-native'].includes(call.operation)).map(call => call.operation), ['start-native', 'stop-native'])
  await h.host.close()
})

test('Host schedules interrupted and failed helpers through existing retirement only after active family work settles', async context => {
  for (const status of ['interrupted', 'failed'] as const) await context.test(status, async () => {
    const h = await harness()
    try {
      await h.add('root', 'mission.role1', 'role1')
      await h.host.initialize()
      const owner = h.host as unknown as {
        startExecution(execution: ParticipantExecutionRecord, recovery: boolean): Promise<void>
        reconcileExecution(execution: ParticipantExecutionRecord): Promise<void>
        nativeChanged: Set<string>
        helperRetirement: { reconcile(executionId: string): Promise<JsonObject> }
      }
      await owner.startExecution(h.host.lookupExecution('root')!, true)
      const original = h.live.get('root')!
      const helper: ManagedParticipantState = { ...structuredClone(original), threadId: 'thread-helper', mode: 'turn', goal: null,
        internalHelperParentThreadId: 'thread-root', latestTurn: { id: 'helper-turn', status },
        control: { ...original.control!, custodyId: 'custody-helper' } }
      const settled: ManagedParticipantState = { ...original, internalHelpers: [helper], control: { ...original.control!,
        helpersCoverage: 'current_family_incarnation', helperGeneration: 1,
        helperMembers: [{ threadId: helper.threadId, parentThreadId: 'thread-root', custodyId: 'custody-helper' }],
        familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } }
      const native = h.host.boundaryForExecution('root')!
      native.retireManagedHelper = async () => { throw new Error('Host must use the existing retirement owner') }
      const retirements: string[] = []
      owner.helperRetirement.reconcile = async executionId => {
        retirements.push(executionId)
        await native.holdManagedParticipant('thread-root')
        return { status: 'pending', releaseBlocked: true, reason: 'original_helper_output_pending' }
      }
      for (const active of [
        { ...settled, internalHelpers: [{ ...helper, activeTurnId: 'helper-still-active' }] },
        { ...settled, control: { ...settled.control!, familyAdmittedTools: 1 } },
        { ...settled, control: { ...settled.control!, familyActiveInference: 1 } },
        { ...settled, control: { ...settled.control!, familyActiveOwnerOperations: 1 } },
      ]) {
        h.live.set('root', active)
        owner.nativeChanged.add('root')
        await owner.reconcileExecution(h.host.lookupExecution('root')!)
        assert.deepEqual(retirements, [], 'active family work entered retirement')
      }
      h.live.set('root', settled)
      owner.nativeChanged.add('root')
      await owner.reconcileExecution(h.host.lookupExecution('root')!)
      assert.deepEqual(retirements, ['root'])
      assert.equal(h.live.get('root')!.control!.held, true)
      assert.equal(h.calls.some(call => call.operation === 'release-native'), false)
      assert.equal(h.host.lookupExecution('root')!.lastNativeState?.helper_retirement !== undefined, true)
    } finally { await h.cleanup() }
  })
})

test('Host settles a silently drained helper family and releases only its own unrestricted hold', async context => {
  for (const scenario of ['continue', 'pause during read', 'direction during read', 'previously held'] as const) {
    await context.test(scenario, async () => {
      let paused = false
      const h = await harness(undefined, undefined, () => paused)
      try {
        await h.add('root', 'investigation-A', 'executive')
        await h.add('director', 'mission.role1', 'role1')
        await h.host.initialize()
        const owner = h.host as unknown as {
          startExecution(execution: ParticipantExecutionRecord, recovery: boolean): Promise<void>
          reconcileExecution(execution: ParticipantExecutionRecord): Promise<void>
          directions: ParticipantDirectionCustody
          pendingDirections: Map<string, ParticipantDirectionRecord>
        }
        const execution = () => h.host.lookupExecution('root')!
        await owner.startExecution(execution(), true)
        const native = h.host.boundaryForExecution('root')!
        const root = h.live.get('root')!
        let held = scenario === 'previously held', firstHold = true, activeInference = 0, waitingInference = 0
        let retirementId: string | null = null, releases = 0
        const helperState = (): ManagedParticipantState => ({ ...root, threadId: 'thread-helper', mode: 'turn',
          goal: null, activeTurnId: null, internalHelperParentThreadId: root.threadId,
          internalHelperClosed: retirementId !== null, latestTurn: { id: 'helper-turn', status: 'completed' },
          control: { ...root.control!, held, custodyId: 'custody-helper' } })
        const rootState = (): ManagedParticipantState => ({ ...root, internalHelpers: [helperState()],
          control: { ...root.control!, held, helpersCoverage: 'current_family_incarnation', helperGeneration: retirementId ? 2 : 1,
            helperMembers: [{ threadId: 'thread-helper', parentThreadId: root.threadId, custodyId: 'custody-helper',
              ...(retirementId ? { closed: true, retirementOperationId: retirementId, finalCommandSequence: 0 } : {}) }],
            activeInference, waitingInference, familyActiveInference: activeInference, familyWaitingInference: waitingInference,
            familyActiveOwnerOperations: 0, familyAdmittedTools: 0 } })
        const target = { operation_id: 'direction-arriving-during-retirement', operation: 'revise_investigation',
          input: { investigation_id: 'investigation-A', expected_revision: 1, expected_payload_digest: 'a'.repeat(64),
            mandate: 'Review the changed premise.', reason: 'A new restriction affects the current investigation.' } }
        let appliedRestriction = false
        native.readManagedParticipantState = async threadId => {
          if (threadId === 'thread-helper') return helperState()
          assert.equal(threadId, root.threadId)
          const snapshot = rootState()
          // The last native read is asynchronous. A valid snapshot of held family
          // custody can return after an independent restriction takes effect.
          if (!appliedRestriction && execution().nativeHelpers?.['thread-helper']?.closedNativeCustodies['custody-helper']) {
            if (scenario === 'pause during read') {
              await Promise.resolve()
              paused = true
              appliedRestriction = true
            } else if (scenario === 'direction during read') {
              await owner.directions.admit(target, { participantId: 'participant-director', executionId: 'director', nativeThreadId: 'thread-director' })
              const direction = await owner.directions.planned(target.operation_id, { execution_ids: ['root'],
                preflight: { affected_targets: [{ kind: 'responsibility', id: 'investigation-A' }] } })
              owner.pendingDirections.set(direction.operation_id, direction)
              appliedRestriction = true
            }
          }
          return snapshot
        }
        native.holdManagedParticipant = async () => {
          // Inference was admitted between the initial family read and this hold.
          if (firstHold && !held) activeInference = 1
          held = true
          firstHold = false
          return rootState().control!
        }
        native.retireManagedHelper = async (threadId, request) => {
          assert.equal(threadId, root.threadId)
          assert.equal(held, true)
          assert.equal(activeInference, 0)
          assert.equal(retirementId, null, 'native retirement repeated')
          assert.equal(request.helperThreadId, 'thread-helper')
          assert.equal(request.expectedCustodyId, 'custody-helper')
          retirementId = request.operationId
          return { operationId: retirementId, threadId: request.helperThreadId, parentThreadId: threadId,
            custodyId: request.expectedCustodyId, finalCommandSequence: 0, closed: true, state: 'closed' }
        }
        native.readManagedHelperRetirement = async () => { throw new Error('the original native receipt was acknowledged') }
        native.releaseManagedParticipant = async () => {
          assert.equal(held, true)
          releases++
          held = false
          waitingInference = 0
          return rootState().control!
        }
        const reconcile = () => owner.reconcileExecution(execution())
        // One real callback schedules examination. Subsequent calls are the same
        // reconciliation invoked by ordinary Host ticks without any native event.
        h.callbacks.get('root')!.onParticipantInputOpportunity({ threadId: root.threadId, executionId: 'root', mode: 'goal' })
        await reconcile()
        if (scenario !== 'previously held') {
          assert.equal(held, true)
          assert.equal(activeInference, 1)
          await reconcile()
          assert.equal(retirementId, null)
          assert.equal(releases, 0)
          activeInference = 0
          waitingInference = 1
          await reconcile()
        }
        assert.ok(execution().nativeHelpers?.['thread-helper']?.closedNativeCustodies['custody-helper'],
          'ordinary Host reconciliation must finish the original helper closure after the family drains')
        assert.equal(appliedRestriction, scenario === 'pause during read' || scenario === 'direction during read')
        if (scenario === 'continue') await reconcile()
        assert.equal(releases, scenario === 'continue' ? 1 : 0)
        assert.equal(held, scenario !== 'continue')
      } finally { await h.cleanup() }
    })
  }
})

test('Host release delivers complete current instructions and assignment to the held family and blocks unconfirmed application', async () => {
  const h = await harness()
  try {
    await h.add('root', 'mission.role1', 'role1')
    const previousRoot = path.join(h.directory, 'previous-release')
    await fs.promises.cp(h.config.repoRoot, previousRoot, { recursive: true })
    await h.store.update(state => {
      state.executions.root!.request = effectiveParticipantModelRequest({ ...state.executions.root!.request,
        instructionHierarchy: participantInstructionLayout(previousRoot, 'role1').instructionHierarchy,
        initialContextText: 'Current Executive orientation:\n{"executive_orientation":{"mission":{"handle":"mission:mission@0","purpose":{"proof_standard":"Original scientific proof standard."}}}}\nCurrent Host continuity:\n{}',
      }, h.config, 'Earlier assignment retained in the original developer prefix')
    })
    const savedRequest = structuredClone(h.store.snapshot().executions.root!.request)
    const instructionRoot = path.join(h.config.repoRoot, 'docs', 'systems', 'mathematical_research', 'Instructions')
    const currentSources = {
      'AGENTS.md': '# Complete current common instructions\nPreserve the actual purpose and all qualifications.\n',
      'executive/AGENTS.md': '# Complete current executive instructions\nRetain exact conditions and unfinished consequences.\n',
      'executive/role1/AGENTS.md': '# Complete current Role1 instructions\nAssess the combined reach of the developing mathematics.\n',
    }
    for (const [name, content] of Object.entries(currentSources)) {
      await fs.promises.writeFile(path.join(instructionRoot, name), content)
    }
    await h.host.initialize()
    const recovery = h.host as unknown as {
      startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
    }
    await recovery.startExecution(h.store.snapshot().executions.root!, true, true)
    const responsibility = h.rows.get('responsibility:mission.role1')!
    const currentAssignment = 'Revised current responsibility, with its exact present qualifications.'
    h.rows.set('responsibility:mission.role1', { ...responsibility, revision: responsibility.revision + 1,
      document: { ...responsibility.document, mandate: currentAssignment } })
    await h.host.freshOrganization({ mode: 'read', kind: 'responsibility', id: 'mission.role1' })
    // The callback must derive the current body even without the recovery flag
    // that nativeRequest uses to distinguish an already-retained request.
    const policyOwner = h.host as unknown as { boundAssignmentInstructions: Map<string, string> }
    policyOwner.boundAssignmentInstructions.delete('root')
    const original = h.live.get('root')!
    const helper: ManagedParticipantState = { ...structuredClone(original), threadId: 'thread-helper', mode: 'turn', goal: null,
      internalHelperParentThreadId: 'thread-root', control: { ...original.control!, custodyId: 'custody-helper', held: true } }
    h.live.set('root', { ...original, internalHelpers: [helper], control: { ...original.control!, held: true,
      helpersCoverage: 'current_family_incarnation', helperGeneration: 1,
      helperMembers: [{ threadId: helper.threadId, parentThreadId: 'thread-root', custodyId: 'custody-helper' }],
      familyAdmittedTools: 0, familyActiveInference: 0, familyWaitingInference: 0, familyActiveOwnerOperations: 0 } })
    const delivered: Array<{ threadId: string; text: string; kind: string | undefined }> = []
    const native = h.host.boundaryForExecution('root')!
    let uncertainHelper = false
    native.presentParticipantInput = async (threadId, input, options) => {
      assert.equal(h.live.get('root')!.control!.held, true)
      delivered.push({ threadId, text: input.text, kind: input.inputKind })
      await options!.onPrepared!({ version: 1, threadId, executionId: 'root', custodyId: threadId === 'thread-root' ? 'custody-root' : 'custody-helper',
        deliveryId: input.deliveryId, nativeItemId: `${input.deliveryId}-${threadId}`, sourceName: `${threadId}.jsonl`, byteOffset: 1,
        nextOrdinal: 1, ...(input.inputKind ? { inputKind: input.inputKind } : {}) })
      return uncertainHelper && threadId === 'thread-helper'
        ? { state: 'uncertain', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: null, reason: 'Canonical receipt retained, current helper context unconfirmed' }
        : { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: `${input.deliveryId}-${threadId}`, reason: null }
    }
    await h.callbacks.get('root')!.onManagedParticipantBeforeRelease({ threadId: 'thread-root', executionId: 'root', mode: 'goal', custodyId: 'custody-root' })
    assert.deepEqual(h.heldAuthors.map(author => author.nativeThreadId), ['thread-root', 'thread-helper'])
    assert.deepEqual(delivered.map(value => [value.threadId, value.kind]), [
      ['thread-root', undefined], ['thread-root', 'runtime_policy'], ['thread-helper', 'runtime_policy'],
    ])
    const purpose = JSON.parse(delivered[0]!.text.split('\n')[1]!)
    const orientation = currentMissionSnapshot().executive_orientation as JsonObject
    assert.deepEqual(purpose, { mission: 'mission:mission@1', purpose: (orientation.mission as JsonObject).purpose })
    const expected = resolveGoalEpochInstructions(effectiveParticipantModelRequest({
      ...effectiveParticipantInstructions(savedRequest, 'role1', h.config.repoRoot), allowInternalHelpers: true,
    }, h.config, currentAssignment), [h.config.repoRoot]).developerInstructions
    for (const value of delivered.slice(1)) {
      assert.ok(!value.text.includes('Exact fixture mathematical objective'))
      assert.ok(value.text.includes(`mission@1:${'a'.repeat(64)}`))
      assert.ok(value.text.includes('"helper_reasoning_effort":"ultra"'))
      assert.ok(value.text.includes(expected), 'The complete effective native instruction text must reach each family member')
      for (const content of Object.values(currentSources)) assert.ok(value.text.includes(content))
      assert.equal(value.text.split('<rh_current_assignment>').length - 1, 1)
      assert.ok(value.text.includes(JSON.stringify({ instructions: currentAssignment })))
      assert.ok(!value.text.includes('Earlier assignment retained in the original developer prefix'))
      assert.equal(value.text.split('Organic native helpers are available within their parent participant').length - 1, 1)
      assert.match(value.text, /current authenticated assignment.*governs over earlier assignment descriptions/)
      assert.match(value.text, /For an organic helper, the role instructions below govern its responsible parent/)
      assert.match(value.text, /within their responsible parent's assignment and permissions/)
    }
    assert.deepEqual(h.host.lookupExecution('root')!.request, savedRequest)
    assert.ok(delivered.every(value => !value.text.includes(savedRequest.initialContextText!)), 'Instruction delivery must not replay the scientific opening')
    // An instruction-only update creates a new delivery even though the Mission
    // reference is unchanged. A receipt without helper-context application must
    // reject the pre-release callback, preserving the existing family hold.
    await fs.promises.writeFile(path.join(instructionRoot, 'executive/role1/AGENTS.md'), currentSources['executive/role1/AGENTS.md'] + 'Preserve this additional complete qualification.\n')
    uncertainHelper = true
    native.reconcileParticipantInput = async (threadId, deliveryId, _cursor, prepared) => {
      if (deliveryId.startsWith('rh-mission-purpose.')) {
        assert.equal(threadId, 'thread-root')
        assert.equal(prepared!.text, delivered[0]!.text)
        assert.equal(prepared!.inputKind, undefined)
        return { result: { state: 'accepted', deliveryId, nativeTurnId: null, nativeInputId: prepared!.locator.nativeItemId, reason: null }, nextCursor: null }
      }
      assert.equal(threadId, 'thread-helper')
      assert.ok(prepared!.text.includes('Preserve this additional complete qualification.\n'))
      return { result: { state: 'uncertain', deliveryId, nativeTurnId: null, nativeInputId: null, reason: 'Current context application unconfirmed' }, nextCursor: null }
    }
    await assert.rejects(h.callbacks.get('root')!.onManagedParticipantBeforeRelease({
      threadId: 'thread-root', executionId: 'root', mode: 'goal', custodyId: 'custody-root',
    }), /Current runtime policy context application is not established/)
    assert.equal(h.live.get('root')!.control!.held, true)
    assert.equal(h.live.get('root')!.internalHelpers![0]!.control!.held, true)
    assert.deepEqual(h.host.lookupExecution('root')!.request, savedRequest)
    assert.equal(h.calls.some(call => call.operation === 'release-native'), false)
  } finally { await h.cleanup() }
})

test('failed recovery and status retain native helper output and closure responsibilities', async () => {
  const h = await harness()
  try {
    const root = await retainClosedSuspendedExecution(h, 'root')
    await h.store.reconcileNativeHelpers({ executionId: 'root', rootNativeThreadId: root.nativeThreadId!,
      rootCustodyId: root.nativeCustodyId!, members: [{ threadId: 'thread-helper', parentThreadId: root.nativeThreadId!, custodyId: 'custody-helper' }] })
    const pending: ParticipantCodeModeCollection = { custodyId: 'custody-helper', turnId: 'helper-turn',
      callId: 'helper-cell-call', cellId: 'helper-cell', ordinal: 0, pendingOperationId: null,
      lastRetainedOperationId: null, collected: false }
    const key = createHash('sha256').update(JSON.stringify([pending.custodyId, pending.turnId, pending.callId, pending.cellId])).digest('hex')
    await h.store.update(state => { state.executions.root!.nativeHelpers!['thread-helper']!.nativeCodeModeCollections[key] = pending })
    const owner = h.host as unknown as { recoveryPreflightFailures: Map<string, {
      nativeThreadId: string | null; nativeCustodyId: string | null; boundaryClosed: boolean; originalCustodyParked: boolean }>
      pauseFailedRecovery(execution: ParticipantExecutionRecord, pauseId: string): Promise<JsonObject> }
    owner.recoveryPreflightFailures.set('root', { nativeThreadId: root.nativeThreadId, nativeCustodyId: root.nativeCustodyId,
      boundaryClosed: true, originalCustodyParked: true })
    const paused = await owner.pauseFailedRecovery(h.host.lookupExecution('root')!, 'original-pause')
    assert.equal(paused.status, 'pending')
    assert.equal(paused.native_output_settled, false)
    assert.equal(paused.native_output_collected, false)
    assert.equal(paused.original_native_helper_custody_closed, false)
    assert.equal(h.host.lookupExecution('root')!.phase, 'unknown')
    const status = await h.host.readStatus()
    const execution = (status.executions as JsonObject[]).find(row => row.executionId === 'root')!
    assert.equal(execution.nativeHelpers, undefined, 'status must not spill full nested custody payloads')
    assert.deepEqual(execution.pending_native_output_collections, [])
    assert.deepEqual(execution.native_helpers, [{ nativeThreadId: 'thread-helper', parentThreadId: root.nativeThreadId,
      nativeCustodyId: 'custody-helper', closed_native_sessions: 0, historical_closed_commands: 0,
      retained_native_output_collections: 1, pending_native_output_collections: [key] }])
    assert.equal(h.calls.some(call => call.operation === 'stop-calculations'), true)
  } finally { await h.cleanup() }
})

test('native Goal carrier preserves short Unicode purposes and names the full oversized scientific assignment', () => {
  const atLimit = '𝜁'.repeat(4000)
  assert.equal(participantGoalObjective(atLimit, 'mission', 'responsibility', 'assignment'), atLimit)
  const purpose = 'Full mathematical assumptions and qualifications. '.repeat(120)
  assert.ok(Array.from(purpose).length > 5607)
  const objective = participantGoalObjective(purpose, 'mission', 'responsibility', 'assignment')
  assert.ok(Array.from(objective).length <= 4000)
  assert.match(objective, /complete assigned mathematical purpose supplied verbatim/)
  assert.match(objective, /Canonical assignment: assignment/)
  assert.match(objective, /Canonical responsibility: responsibility/)
  assert.ok(objective.includes(createHash('sha256').update(purpose).digest('hex')))
  assert.equal(participantGoalObjective('Exact existing Role1 purpose', 'mission', 'responsibility', null), 'Exact existing Role1 purpose')
})

test('held recovery repairs only an absent oversized Goal carrier and preserves full assignment plus existing Role1', async () => {
  let restricted = true
  const h = await harness(async callback => callback(), async callback => callback(), () => restricted)
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('researcher', 'mission.role1', 'researcher', 'assignment-long')
    const purpose = 'Preserve every conditional hypothesis and original source. '.repeat(110)
    const context = `Retained exact source account.\nActual assigned purpose:\n${JSON.stringify({ instructions: purpose })}`
    await h.store.update(state => {
      state.executions.researcher!.request = { ...state.executions.researcher!.request, objective: purpose, initialContextText: context }
    })
    h.live.set('researcher', { ...h.live.get('researcher')!, goal: null })
    const rootOriginal = structuredClone(h.store.snapshot().executions.root!.request)
    const researcherOriginal = structuredClone(h.store.snapshot().executions.researcher!)
    await h.host.initialize()
    const owner = h.host as unknown as {
      startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
      resumeExistingExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<void>
      boundaries: Map<string, ParticipantNativeExecution>
    }
    await owner.startExecution(h.host.lookupExecution('root')!, true, true)
    await owner.startExecution(h.host.lookupExecution('researcher')!, true, true)
    const repaired = h.host.lookupExecution('researcher')!
    assert.equal(repaired.nativeThreadId, researcherOriginal.nativeThreadId)
    assert.equal(repaired.executionId, researcherOriginal.executionId)
    assert.equal(repaired.assignmentId, 'assignment-long')
    assert.equal(repaired.request.initialContextText, context)
    assert.deepEqual({ ...repaired.request, objective: purpose }, researcherOriginal.request)
    assert.ok(Array.from(repaired.request.objective).length <= 4000)
    assert.deepEqual(h.host.lookupExecution('root')!.request, rootOriginal)
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    assert.equal(h.live.get('researcher')!.goal, null)
    await owner.resumeExistingExecution(repaired, owner.boundaries.get('researcher')!)
    assert.equal(h.calls.some(call => call.operation === 'activate'), false, 'carrier repair does not release an operational pause')
    restricted = false
    await owner.resumeExistingExecution(repaired, owner.boundaries.get('researcher')!)
    assert.equal(h.live.get('researcher')!.goal?.objective, repaired.request.objective)
    assert.equal(h.host.lookupExecution('researcher')!.phase, 'running')
    assert.equal(h.calls.filter(call => call.operation === 'activate').length, 1)
    await h.host.pause('operator_stop', 'test-complete')
    await h.host.close()
  } finally { await h.cleanup() }
})

test('absent Goal repair refuses missing original scientific context', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    await h.add('researcher', 'mission.role1', 'researcher', 'assignment-long')
    await h.store.update(state => { state.executions.researcher!.request = { ...state.executions.researcher!.request, objective: 'x'.repeat(5607), initialContextText: 'Incomplete summary only.' } })
    h.live.set('researcher', { ...h.live.get('researcher')!, goal: null })
    await h.host.initialize()
    const original = structuredClone(h.host.lookupExecution('researcher')!.request)
    const owner = h.host as unknown as { materialized(id: string, identity: unknown): Promise<unknown> }
    await assert.rejects(owner.materialized('researcher', { threadId: 'thread-researcher', executionId: 'researcher',
      mode: 'goal', activation: 'recover', objective: original.objective, nativeGoalState: 'absent' }), /complete original assigned purpose/)
    assert.deepEqual(h.host.lookupExecution('researcher')!.request, original)
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
  } finally { await h.cleanup() }
})

test('current policy validation precedes runtime admission and organization recovery without resuming paused work', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  let releaseAdmission!: () => void
  const admissionGate = new Promise<void>(resolve => { releaseAdmission = resolve })
  const originalAdmission = h.bridge.admitParticipantRuntime.bind(h.bridge)
  const originalRead = h.bridge.readOrganization.bind(h.bridge)
  const originalSnapshot = h.bridge.hostSnapshot.bind(h.bridge)
  const events: string[] = []
  let initializing: Promise<void> | null = null
  h.bridge.hostSnapshot = async (...args) => { events.push('policy-read'); return originalSnapshot(...args) }
  h.bridge.admitParticipantRuntime = async () => {
    events.push('admission-enter')
    await admissionGate
    events.push('admission-complete')
    return originalAdmission()
  }
  h.bridge.readOrganization = async (...args) => { events.push(args[0].mode === 'mission_execution' ? 'mission-read' : 'organization-read'); return originalRead(...args) }
  try {
    await h.add('root', 'mission.role1', 'role1')
    const retained = h.store.snapshot()
    initializing = h.host.initialize()
    await h.waitFor(() => events.includes('admission-enter'))
    assert.deepEqual(events, ['policy-read', 'mission-read', 'admission-enter'])
    assert.equal(h.callbacks.size, 0)
    assert.deepEqual(h.calls, [])
    releaseAdmission()
    await initializing
    await h.host.initialize()
    assert.deepEqual(events, ['policy-read', 'mission-read', 'admission-enter', 'admission-complete', 'organization-read'])
    assert.deepEqual(h.store.snapshot(), retained)
    const successor = h.createHost()
    await successor.initialize()
    assert.deepEqual(events, ['policy-read', 'mission-read', 'admission-enter', 'admission-complete', 'organization-read',
      'policy-read', 'mission-read', 'admission-enter', 'admission-complete', 'organization-read'])
    assert.deepEqual(h.store.snapshot(), retained)
    assert.deepEqual(h.calls, [])
    assert.equal(h.callbacks.size, 0)
  } finally { releaseAdmission(); await initializing?.catch(() => undefined); await h.cleanup() }
})

test('retained Mission policy mismatch refuses admission and native recovery without rewriting requests', async () => {
  for (const field of ['provider', 'model', 'reasoning_effort'] as const) {
    const h = await harness()
    let admissions = 0
    const originalAdmission = h.bridge.admitParticipantRuntime.bind(h.bridge)
    h.bridge.admitParticipantRuntime = async (...args) => { admissions++; return originalAdmission(...args) }
    h.bridge.hostSnapshot = async () => {
      const snapshot = currentMissionSnapshot()
      const state = snapshot.current_state as JsonObject
      const summary = (state.mission as JsonObject).summary as JsonObject
      ;(summary.execution_policy as JsonObject)[field] = 'different-selection'
      return snapshot
    }
    try {
      await h.add('root', 'mission.role1', 'role1')
      const retained = h.store.snapshot()
      await assert.rejects(h.host.initialize(), /execution policy is incompatible/)
      assert.equal(admissions, 0)
      assert.equal(h.callbacks.size, 0)
      assert.deepEqual(h.nativeRequests, [])
      assert.deepEqual(h.calls, [])
      assert.deepEqual(h.store.snapshot(), retained)
    } finally { await h.cleanup() }
  }
})

test('cold recovery and later same-boundary resume use one current-policy clarification without changing retained requests', async () => {
  let blocked = true
  const h = await harness(async callback => callback(), async callback => callback(), () => blocked)
  const privateHost = h.host as unknown as {
    boundaries: Map<string, ParticipantNativeExecution>
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
    resumeExistingExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<void>
  }
  try {
    await h.add('root', 'mission.role1', 'researcher', 'original-assignment')
    const original = structuredClone(h.store.snapshot().executions.root!.request)
    await h.host.initialize()
    await privateHost.startExecution(h.store.snapshot().executions.root!, true, true)
    assert.deepEqual(h.nativeRequests.map(item => item.operation), ['recover'])
    assert.deepEqual(h.nativeRequests[0]!.request, effectiveParticipantModelRequest({ ...original, allowInternalHelpers: true }, h.config, original.objective))
    assert.deepEqual(h.store.snapshot().executions.root!.request, original)
    const assignment = h.rows.get('assignment:original-assignment')!
    h.rows.set('assignment:original-assignment', { ...assignment, revision: assignment.revision + 1,
      document: { ...assignment.document, instructions: 'Revised direction for the original assignment on this same family.' } })
    await h.host.freshOrganization({ mode: 'read', kind: 'assignment', id: 'original-assignment' })
    blocked = false
    await privateHost.resumeExistingExecution(h.store.snapshot().executions.root!, privateHost.boundaries.get('root')!)
    assert.deepEqual(h.nativeRequests.map(item => item.operation), ['recover', 'resume'])
    assert.deepEqual(h.nativeRequests[1]!.request, h.nativeRequests[0]!.request)
    assert.deepEqual(h.store.snapshot().executions.root!.request, original)
  } finally { await h.cleanup() }
})

test('fresh starts and uncertain lookup retain original history while applying the current helper selection', async () => {
  for (const recoverUncertain of [false, true]) for (const historicalHelpersDisabled of [false, true]) {
    const h = await harness()
    const privateHost = h.host as unknown as {
      boundaries: Map<string, ParticipantNativeExecution>
      startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
      resumeExistingExecution(execution: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<void>
    }
    try {
      await h.add('root', 'mission.role1', 'role1')
      await h.store.update(state => {
        state.executions.root = { ...state.executions.root!, nativeThreadId: null, phase: 'dispatch_authorized',
          request: { ...state.executions.root!.request, ...(historicalHelpersDisabled ? { allowInternalHelpers: false } : {}),
            developerInstructions: 'Historical opening: unmanaged native spawning is unavailable.' } }
      })
      const original = structuredClone(h.store.snapshot().executions.root!.request)
      const current = recoverUncertain || historicalHelpersDisabled
        ? effectiveParticipantModelRequest({ ...original, allowInternalHelpers: true }, h.config, original.objective) : original
      h.rows.get('responsibility:mission.role1')!.document.mandate = original.objective
      await h.host.initialize()
      await privateHost.startExecution(h.store.snapshot().executions.root!, recoverUncertain, false)
      assert.deepEqual(h.nativeRequests.map(item => item.operation), recoverUncertain ? ['find', 'start'] : ['start'])
      assert.ok(h.nativeRequests.every(item => JSON.stringify(item.request) === JSON.stringify(item.operation === 'find' ? original : current)))
      if (recoverUncertain) {
        const started = h.nativeRequests.find(item => item.operation === 'start')!.request
        assert.equal(started.allowInternalHelpers, true)
        assert.match(started.developerInstructions, /Organic native helpers are available/)
        assert.ok(started.developerInstructions.includes(JSON.stringify({ instructions: original.objective })))
      }
      const previous = h.live.get('root')!
      h.live.set('root', { ...previous, lifecycle: 'parking', goal: { ...previous.goal!, status: 'paused' }, control: { ...previous.control!, held: true } })
      await privateHost.resumeExistingExecution(h.store.snapshot().executions.root!, privateHost.boundaries.get('root')!)
      assert.ok(h.nativeRequests.every(item => JSON.stringify(item.request) === JSON.stringify(item.operation === 'find' ? original : current)))
      assert.deepEqual(h.store.snapshot().executions.root!.request, original)
    } finally { await h.cleanup() }
  }
})

test('failed runtime admission stops before bootstrap, recovery or native launch and preserves the original bootstrap identity', async () => {
  const h = await harness()
  const failure = new Error('actual writer admission failed')
  let admissions = 0
  let reads = 0
  const read = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.admitParticipantRuntime = async () => { admissions++; throw failure }
  h.bridge.readOrganization = async (...args) => {
    if (args[0].mode === 'mission_execution') return read(...args)
    reads++; throw new Error('must not reach organization read')
  }
  try {
    const retained = h.store.snapshot()
    await assert.rejects(h.host.initialize(), error => error === failure)
    assert.equal(admissions, 1)
    assert.equal(reads, 0)
    assert.deepEqual(h.calls, [])
    assert.equal(h.callbacks.size, 0)
    assert.deepEqual(h.store.snapshot(), retained)
  } finally { await h.cleanup() }
})

test('runtime admission must acknowledge the selected Mission before startup continues', async () => {
  const h = await harness()
  const read = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.admitParticipantRuntime = async () => ({ status: 'admitted', mission_id: 'another-mission' })
  h.bridge.readOrganization = async (...args) => {
    if (args[0].mode === 'mission_execution') return read(...args)
    throw new Error('must not reach organization read')
  }
  try {
    await assert.rejects(h.host.initialize(), /did not acknowledge the selected Mission/)
    assert.deepEqual(h.calls, [])
    assert.equal(h.callbacks.size, 0)
  } finally { await h.cleanup() }
})

test('investigation retirement preserves independent researcher execution and retains its own outstanding command', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('executive', 'investigation-A', 'executive')
    await h.add('researcher', 'investigation-A', 'researcher', 'assignment-A')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.calls.filter(call => call.operation === 'activate').length === 3)
    h.live.set('executive', { ...h.live.get('executive')!, commands: [{ itemId: 'calculation', turnId: 'old-turn', processId: 'original-process', status: 'inProgress', exitCode: null, descendantStatus: 'unestablished' }] })
    const old = h.rows.get('participant:participant-executive')!
    old.revision++
    old.document.status = 'retired'
    await h.host.freshOrganization({ mode: 'list' })
    await h.waitFor(() => h.host.lookupExecution('executive')?.phase === 'execution_custody')
    assert.equal(h.host.lookupExecution('researcher')!.phase, 'running')
    assert.equal(h.calls.some(call => call.execution === 'researcher' && ['retire', 'stop-native'].includes(call.operation)), false)
    assert.equal(h.calls.some(call => call.execution === 'executive' && call.operation === 'stop-native'), false)
    h.live.set('executive', { ...h.live.get('executive')!, commands: [] })
    h.host.wake()
    await h.waitFor(() => h.host.lookupExecution('executive')?.phase === 'retired')
    assert.equal(h.host.lookupExecution('researcher')!.phase, 'running')
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})

test('an executive with a partial post-resume read becomes running on a fresh read of its original active custody', async () => {
  const h = await harness()
  const controller = new AbortController()
  const factory = (h.host as unknown as { boundaryFactory: {
    create(workspace: string, callbacks: ParticipantBoundaryCallbacks): ParticipantNativeExecution
  } }).boundaryFactory
  const create = factory.create.bind(factory)
  let readback: 'partial' | 'held' | 'mismatched' | 'paused' | 'running' = 'partial'
  let observed = ''
  factory.create = (workspace, callbacks) => {
    const native = create(workspace, callbacks)
    return { ...native, readManagedParticipantState: async (threadId, signal) => {
      const state = await native.readManagedParticipantState(threadId, signal)
      if (state.executionId !== 'executive' || state.lifecycle !== 'active'
          || !h.calls.some(call => call.execution === 'executive' && call.operation === 'activate')) return state
      observed = readback
      if (readback === 'partial') return { ...state, freshness: 'partial', readErrors: [
        { source: 'thread', reason: 'active managed thread and latest turn read do not establish one current turn' },
      ] }
      if (readback === 'held') return { ...state, control: { ...state.control!, held: true } }
      if (readback === 'mismatched') return { ...state, control: { ...state.control!, custodyId: 'different-session' } }
      if (readback === 'paused') return { ...state, goal: { ...state.goal!, status: 'paused' } }
      return state
    } }
  }
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('executive', 'investigation-A', 'executive')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('executive')?.phase === 'unknown')
    assert.equal(h.host.lookupExecution('executive')!.lastNativeState?.freshness, 'partial')
    const original = h.nativeRequests.filter(call => call.request.executionId === 'executive').map(call => call.operation)
    for (const unavailable of ['held', 'mismatched', 'paused'] as const) {
      readback = unavailable
      await h.waitFor(() => observed === unavailable)
      assert.equal(h.host.lookupExecution('executive')!.phase, 'unknown')
    }
    readback = 'running'
    await h.waitFor(() => h.rows.get('participant:participant-executive')?.document.execution_state === 'running')
    const settled = h.host.lookupExecution('executive')!
    assert.equal(settled.phase, 'running')
    assert.equal(settled.nativeThreadId, 'thread-executive')
    assert.equal(settled.nativeCustodyId, 'custody-executive')
    assert.equal(settled.lastNativeState?.freshness, 'fresh')
    assert.deepEqual(h.nativeRequests.filter(call => call.request.executionId === 'executive').map(call => call.operation), original)
    assert.equal(h.calls.filter(call => call.execution === 'executive' && call.operation === 'activate').length, 1)
  } finally { controller.abort(); await running?.catch(() => undefined); await h.host.close(); await h.cleanup() }
})

test('a transferred bounded successor reports only its existing active native turn on ordinary scheduling', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  const ids = ['active', 'preparing', 'finished', 'interrupted', 'held', 'partial', 'wrong-thread', 'wrong-execution', 'wrong-custody']
  for (const id of ids) {
    await h.add(id, 'mission.role1', 'admitter', 'case-' + id)
    Object.assign(h.rows.get('participant:participant-' + id)!.document, { status: 'preparing', execution_state: 'not_started' })
    h.rows.get('assignment:case-' + id)!.document.current_holder_participant_id = 'predecessor-' + id
    await h.store.update(state => {
      const execution = state.executions[id]!
      execution.request = { ...execution.request, mode: 'turn', initialInput: { deliveryId: 'initial-' + id, text: 'Decide this exact case.' } }
    })
    h.live.set(id, { ...h.live.get(id)!, mode: 'turn', goal: null, activeTurnId: 'original-turn', latestTurn: { id: 'original-turn', status: 'inProgress' } })
  }
  const owner = h.host as unknown as {
    boundaryFactory: { create(workspace: string, callback: ParticipantBoundaryCallbacks): ParticipantNativeExecution }
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean): Promise<void>
    work: Map<string, Promise<void>>
  }
  const create = owner.boundaryFactory.create.bind(owner.boundaryFactory)
  owner.boundaryFactory.create = (workspace, callback) => {
    const native = create(workspace, callback)
    native.presentParticipantInput = async () => assert.fail('ownership transfer submitted an additional native input')
    return native
  }
  await h.host.initialize()
  for (const execution of h.host.executions()) {
    await owner.startExecution(execution, true)
    assert.equal(h.host.lookupExecution(execution.executionId)!.phase, 'materialized')
  }
  assert.equal(h.calls.some(call => call.operation === 'report_execution'), false)
  const requests = [...h.nativeRequests]
  const nativeChanges = h.calls.length
  const original = new Map(h.live)
  for (const id of ids.filter(id => id !== 'preparing')) {
    const participant = h.rows.get('participant:participant-' + id)!, assignment = h.rows.get('assignment:case-' + id)!
    h.rows.set('participant:participant-' + id, { ...participant, revision: 2, document: { ...participant.document, status: 'active' } })
    h.rows.set('assignment:case-' + id, { ...assignment, revision: 2, document: { ...assignment.document, current_holder_participant_id: 'participant-' + id } })
    const state = original.get(id)!
    if (id === 'finished' || id === 'interrupted') h.live.set(id, { ...state, activeTurnId: null, latestTurn: { id: 'original-turn', status: id === 'finished' ? 'completed' : 'interrupted' } })
    if (id === 'held') h.live.set(id, { ...state, control: { ...state.control!, held: true } })
    if (id === 'partial') h.live.set(id, { ...state, freshness: 'partial', readErrors: [{ source: 'thread', reason: 'incomplete' }] })
    if (id === 'wrong-thread') h.live.set(id, { ...state, threadId: 'another-thread' })
    if (id === 'wrong-execution') h.live.set(id, { ...state, executionId: 'another-execution' })
    if (id === 'wrong-custody') h.live.set(id, { ...state, control: { ...state.control!, custodyId: 'another-session' } })
  }
  await h.host.freshOrganization({ mode: 'list' })
  const read = h.bridge.readOrganization.bind(h.bridge)
  const reports: Array<{ id: string; state: unknown }> = []
  const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
  h.bridge.executeOrganizationOperation = async (request, ...rest) => {
    if (request.operation === 'report_execution') reports.push({ id: String(request.input.execution_id), state: request.input.execution_state })
    return execute(request, ...rest)
  }
  let polls = 0
  h.bridge.readOrganization = async (...args) => {
    const response = await read(...args)
    if (args[0].mode !== 'mission_execution') return response
    await Promise.all([...owner.work.values()])
    if (++polls < 3) return response
    assert.deepEqual(reports.filter(report => report.state === 'running'), [{ id: 'active', state: 'running' }])
    for (const id of ids) assert.equal(h.host.lookupExecution(id)!.phase === 'running', id === 'active', id)
    assert.deepEqual(h.nativeRequests, requests)
    assert.equal(h.calls.slice(nativeChanges).some(call => ['activate', 'release-native'].includes(call.operation)), false)
    // Return the real binding after the injected partial and mismatched reads
    // so orderly service shutdown can park the actual family.
    for (const id of ['partial', 'wrong-thread', 'wrong-execution', 'wrong-custody']) h.live.set(id, original.get(id)!)
    return { ...response, effective: false }
  }
  assert.equal((await h.host.run()).status, 'mission_stopped')
  await h.host.close()
})

test('a scientific write drains across a pause and a later refusal preserves the exact unexecuted request', async t => {
  let control!: ParticipantControl
  let admissionOpen = true
  const h = await harness(action => control.admit(action), action => control.settle(action))
  const originalCoreRead = h.bridge.originalParticipantOperation
  const controlBinding = { mission_id: 'mission', release_sha: 'a'.repeat(40), workspace_root: h.directory }
  const events: string[] = []
  control = new ParticipantControl({ directory: path.join(h.directory, 'control'), binding: controlBinding,
    accountBinding: 'fixture-account', owners: {
      canReleaseAdmission: () => admissionOpen,
      stop: async pause => {
        events.push('stop')
        // Keep the native callback attached to exercise a call arriving after the real admission fence.
        if (pause.operation_id !== 'park-native-at-test-end') return { state: 'completed', result: {} }
        const result = await h.host.pause('operator_stop', pause.operation_id)
        return { state: result.status === 'stopped' ? 'completed' : 'pending', result }
      },
      prepareResume: async () => ({ ready: true, result: {} }),
      prepareRecoverySource: async () => { throw new Error('unexpected recovery source') },
      reconcileOperation: async () => { throw new Error('unexpected reconciliation') },
      readCapacity: async () => { throw new Error('unexpected capacity read') },
      readAllowance: async () => { throw new Error('unexpected allowance read') },
    } })
  let finishFirst!: () => void
  const firstWrite = new Promise<void>(resolve => { finishFirst = resolve })
  t.after(async () => {
    finishFirst()
    admissionOpen = true
    h.bridge.originalParticipantOperation = originalCoreRead
    try {
      const parked = await control.execute({ operation: 'pause', operation_id: 'park-native-at-test-end',
        binding: controlBinding, input: { reason: 'operator', detail: 'Park the fixture native participant.' } })
      assert.equal(parked.state, 'completed', JSON.stringify(parked.result))
      await h.host.close()
    } finally { await control.close(); await h.cleanup() }
  })
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  const runtime = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
  await runtime.startExecution(h.host.lookupExecution('root')!, true)
  const callback = h.callbacks.get('root')!
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
    executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const write = (callId: string, subject: string) => ({
    threadId: 'thread-root', turnId: 'turn', callId, namespace: null, tool: 'rh_mission',
    arguments: { operation: 'record_context', input: { context_id: 'context:' + subject, subject,
      question: 'Do the certified bounds on these two ranks overlap?',
      material: [{ id: 'mission:mission', why: 'The exact rank equality being investigated.' }],
      known_omissions: ['The upper bound for the analytic rank still needs independent certification.'] } },
  })
  const saved: string[] = []
  h.bridge.executeParticipantSemanticOperation = async (_request, _binding, _signal, _query, _options, _actor, operationId) => {
    assert.ok(operationId)
    saved.push(operationId)
    if (saved.length === 1) await firstWrite
    events.push('saved')
    return { status: 'completed', error: null, result: { saved: true } }
  }
  h.bridge.originalParticipantOperation = async () => { assert.fail('An exact Host refusal is recoverable without Core') }
  const first = write('accepted-before-pause', 'first-curve')
  const admitted = callback.onDynamicToolCall(first, context)
  await h.waitFor(() => saved.length === 1)
  const pause = control.execute({ operation: 'pause', operation_id: 'pause-before-next-write', binding: controlBinding,
    input: { reason: 'operator', detail: 'Pause before the next scientific write.' } })
  finishFirst()
  assert.equal((await admitted).success, true)
  assert.equal((await pause).state, 'completed')
  assert.deepEqual(events, ['saved', 'stop'])
  assert.equal((await callback.onDynamicToolCall(first, context)).success, true)
  const verifyRefusal = async (attempt: ReturnType<typeof write>, code: string) => {
    const denied = await callback.onDynamicToolCall(attempt, context)
    const response = JSON.parse(denied.contentItems[0]!.text)
    assert.equal(denied.success, false)
    assert.equal(response.status, 'rejected')
    assert.deepEqual(response.error, { code, outcome: 'not_executed' })
    const operationId = response.operation_id
    assert.equal(typeof operationId, 'string')
    assert.deepEqual(response.owner_read, { tool: 'rh_mission_organization',
      arguments: { operation: 'original_operation', input: { operation_id: operationId } } })
    const read = await callback.onDynamicToolCall({ ...attempt, callId: 'read-' + attempt.callId,
      ...response.owner_read }, context)
    assert.equal(read.success, true)
    const original = JSON.parse(read.contentItems[0]!.text)
    assert.deepEqual(original.original_request, { tool: attempt.tool, arguments: attempt.arguments })
    assert.deepEqual(original.original_response, response)
    assert.equal(original.original_success, false)
    assert.deepEqual(await callback.onDynamicToolCall(attempt, context), denied)
    return operationId
  }
  const second = write('closed-by-pause', 'second-curve')
  const rejectedId = await verifyRefusal(second, 'participant_execution_paused')
  assert.deepEqual(h.stoppedNotices.map(({ operationId, recipient, references }) => [operationId, recipient, references]),
    [[rejectedId, { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' },
      [{ tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: rejectedId } } }]]])
  assert.equal(saved.length, 1)

  assert.equal((await control.execute({ operation: 'resume', operation_id: 'resume-exact-pause', binding: controlBinding,
    input: { pause_operation_ids: ['pause-before-next-write'] } })).state, 'completed')
  assert.equal((await callback.onDynamicToolCall(second, context)).success, false)
  const retried = await callback.onDynamicToolCall({ ...second, callId: 'fresh-after-resume' }, context)
  assert.equal(retried.success, true)
  admissionOpen = false
  await verifyRefusal(write('closed-by-lifecycle', 'third-curve'), 'participant_control_admission_closed')
  assert.equal(saved.length, 2)
  assert.equal(new Set(saved).size, 2)
  assert.equal(saved.includes(rejectedId), false)

  admissionOpen = true
  let nestedRequests = 0
  h.bridge.executeParticipantSemanticOperation = async () => {
    nestedRequests++
    throw new ParticipantAdmissionDeniedError('participant_execution_paused')
  }
  const nested = await callback.onDynamicToolCall(write('already-dispatched', 'fourth-curve'), context)
  assert.equal(nestedRequests, 1)
  assert.equal(nested.success, false)
  assert.equal(JSON.parse(nested.contentItems[0]!.text).status, 'not_confirmed')
  assert.equal(h.stoppedNotices.length, 1, 'lifecycle shutdown and an already-dispatched error cannot queue another author notice')
})

test('a queued scientific submission at planned park gives only its original author a readable request', async t => {
  const h = await harness()
  const observer = new MissionExecutionObserver({ ...h.config, releaseSha: 'a'.repeat(40) }, { limits: { diskReserveBytes: 0 } })
  t.after(async () => { await observer.close(); await h.cleanup() })
  const repo = fileURLToPath(new URL('../../../../../', import.meta.url))
  const reader = new LocalParticipantObservationReader({ python: 'python3', sourceRoot: repo, runtimeDir: h.directory })
  await h.add('root', 'mission.role1', 'role1')
  await h.add('review', 'mission.role1', 'candidate_a1_reviewer', 'independent-review')
  await h.host.initialize()
  for (const id of ['root', 'review']) {
    await (h.host as unknown as { startExecution(e: ParticipantExecutionRecord, recover: boolean): Promise<void> })
      .startExecution(h.host.lookupExecution(id)!, true)
  }
  const sender = (id: string) => ({
    signal: new AbortController().signal, rootThreadId: 'thread-' + id, callerThreadId: 'thread-' + id,
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: id, mode: 'goal',
  } as GoalEpochOperationContext)
  const call = { threadId: 'thread-root', turnId: 'turn', callId: 'original-scientific-call', tool: 'rh_mission', namespace: null,
    arguments: { operation: 'record_context', input: { question: 'Which primes can contribute to the independent local conditions?' } } }
  const draft = projectNativeObservation({ method: 'item/tool/call', params: call }, { rootThreadId: call.threadId,
    parentThreadId: null, depth: 0, receiptId: 'original-receipt', receivedAt: new Date().toISOString() }).find(row => row.kind === 'tool')!
  const position = observer.observe({ ...draft, phase: 'received', caused_by: null }, 'root', true)
  assert.ok(position)
  const cut = { pauseId: 'park-selected', argumentsPosition: { ...position, contentKey: draft.contents[0]!.content_key } }
  const root = h.callbacks.get('root')!
  const response = await root.onManagedToolParkedBeforeDispatch!(call, sender('root'), cut)
  const result = JSON.parse(response!.contentItems[0]!.text)
  assert.equal(result.dispatch_state, 'not_started')
  assert.equal(h.semanticCalls, 0)
  assert.deepEqual(h.stoppedNotices[0]!.recipient, { participantId: 'participant-root', executionId: 'root', nativeThreadId: call.threadId })
  assert.deepEqual(h.stoppedNotices[0]!.references, [result.original_arguments_read])
  await observer.flush()
  const { target, incarnation, execution_id, ...read } = result.original_arguments_read.arguments
  assert.deepEqual(target, { kind: 'participant', id: 'participant-root' })
  const exact = await reader.read({ selection: { mission_id: 'mission', root_thread_id: call.threadId, epoch_id: execution_id, incarnation },
    authorizedThreadIds: [call.threadId] }, read)
  assert.deepEqual(JSON.parse(String((exact.page as JsonObject).text)), call.arguments)

  const review = h.callbacks.get('review')!
  const formal = { ...call, callId: 'independent-review', threadId: 'thread-review', tool: 'rh_mission_a1_review',
    arguments: { mode: 'submit', review: 'Private staged review statement' } }
  const fallback = await review.onManagedToolParkedBeforeDispatch!(formal, sender('review'), { ...cut, argumentsPosition: null })
  const page = JSON.parse(fallback!.contentItems[0]!.text).original_arguments_read
  assert.equal(page.tool, 'rh_mission_page')
  const original = await review.onDynamicToolCall({ ...formal, ...page, callId: 'read-private-page' }, sender('review'))
  assert.deepEqual(JSON.parse(JSON.parse(original.contentItems[0]!.text).content), { tool: formal.tool, arguments: formal.arguments })
  assert.equal((await root.onDynamicToolCall({ ...call, ...page, callId: 'read-another-page' }, sender('root'))).success, false)
  assert.deepEqual(h.stoppedNotices.at(-1)!.recipient, { participantId: 'participant-review', executionId: 'review', nativeThreadId: formal.threadId })
  assert.equal(JSON.stringify(h.stoppedNotices).includes(formal.arguments.review), false)

  for (const read of [{ tool: 'rh_mission', arguments: { operation: 'retrieve', input: {} } },
    { tool: 'rh_mission_organization', arguments: { operation: 'read', input: {} } },
    { tool: 'rh_mission_a1_review', arguments: { mode: 'retrieve' } },
    { tool: 'rh_mission_calculation', arguments: { action: 'read' } }]) {
    assert.equal(await root.onManagedToolParkedBeforeDispatch!({ ...call, ...read }, sender('root'), cut), null)
  }
  assert.equal(h.stoppedNotices.length, 2)
  await root.onManagedToolParkedBeforeDispatch!({ ...call, tool: 'rh_mission_organization',
    callId: 'independent-assignment', arguments: { operation: 'assign_work', input: {} } }, sender('root'), cut)
  assert.equal(h.stoppedNotices.length, 3)
  const native = h.host.boundaryForExecution('root')!
  const park = native.parkManagedParticipant.bind(native)
  const nativePauseIds: Array<string | undefined> = []
  native.parkManagedParticipant = async (thread, reason, planned) => {
    nativePauseIds.push(planned)
    return park(thread, reason, planned)
  }
  h.plannedPauses.add('operator-maintenance')
  await h.host.pause('operator_stop', 'operator-maintenance')
  await h.host.pause('operator_stop', 'separate-disposition')
  await h.host.pause('usage_limited', 'account-restriction')
  assert.deepEqual(nativePauseIds, ['operator-maintenance', undefined, undefined])
})

test('completed root turn preserves its scientific arguments in author-only pages beyond observer retention', async t => {
  const h = await harness()
  t.after(h.cleanup)
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  await (h.host as unknown as { startExecution(e: ParticipantExecutionRecord, recover: boolean): Promise<void> })
    .startExecution(h.host.lookupExecution('root')!, true)
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root',
    mode: 'goal' } as GoalEpochOperationContext
  const callback = h.callbacks.get('root')!
  const filing = { threadId: 'thread-root', turnId: 'turn', callId: 'filing', tool: 'rh_mission', namespace: null,
    arguments: { operation: 'record_context', input: { question: 'An exact original question.' } } }
  const completed = { pauseId: null, argumentsPosition: { incarnation: 'expired-observer', sequence: 11, contentKey: 'original' } }
  const refused = await callback.onManagedToolParkedBeforeDispatch!(filing, context, completed)
  const receipt = JSON.parse(refused!.contentItems[0]!.text)
  assert.equal(receipt.reason, 'root_turn_completed_before_dispatch')
  assert.equal(receipt.notice_delivery, 'queued_for_original_author')
  assert.equal(receipt.dispatch_state, 'not_started')
  assert.equal(h.semanticCalls, 0)
  assert.equal(h.stoppedNotices[0]!.completedRootTurn, true)
  const read = receipt.original_arguments_read
  assert.equal(read.tool, 'rh_mission_page')
  const page = await callback.onDynamicToolCall({ ...filing, ...read, callId: 'read-retained' }, context)
  assert.deepEqual(JSON.parse(JSON.parse(page.contentItems[0]!.text).content), { tool: filing.tool, arguments: filing.arguments })
  assert.equal(await callback.onManagedToolParkedBeforeDispatch!({ ...filing, arguments: { operation: 'retrieve', input: {} } }, context, completed), null)
  assert.equal(await callback.onManagedToolParkedBeforeDispatch!({ ...filing, tool: 'rh_mission_organization',
    arguments: { operation: 'assign_work', input: {} } }, context, completed), null)
  assert.equal(h.stoppedNotices.length, 1)
})

test('an organically reopened helper receives its private notice on its current turn and fresh custody', async t => {
  let paused = false
  const h = await harness(undefined, undefined, () => paused)
  t.after(h.cleanup)
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  const owner = h.host as unknown as {
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
    deliverActiveHelperNotices(event: { executionId: string; rootThreadId: string; parentThreadId: string; threadId: string; turnId: string }, participantId: string): Promise<void>
    toolOwners: ParticipantToolOwners
  }
  await owner.startExecution(h.store.snapshot().executions.root!, true, true)
  const root = h.live.get('root')!, parent = root.threadId, helper = 'thread-helper', old = 'old-helper-session'
  const author = { executionId: 'root', participantId: 'participant-root', nativeThreadId: helper }
  const event = { executionId: 'root', rootThreadId: parent, parentThreadId: parent, threadId: helper, turnId: 'new-helper-turn' }
  const custody = { executionId: 'root', rootNativeThreadId: parent, rootCustodyId: root.control!.custodyId }
  await h.store.reconcileNativeHelpers({ ...custody, members: [{ threadId: helper, parentThreadId: parent, custodyId: old }] })
  await h.store.recordClosedNativeHelpers({ ...custody, closed: [{ executionId: 'root', nativeThreadId: helper,
    custodyId: old, closedAt: new Date().toISOString(), finalCommandSequence: 0, commands: [] }] })
  let pending = true
  const attempts: unknown[] = []
  owner.toolOwners.hasPendingStoppedScientificCalls = async target => pending && target.nativeThreadId === helper
  owner.toolOwners.deliverStoppedScientificCalls = async (target, active) => { attempts.push([target, active]); pending = false }
  const census = (custodyId: string, closed: boolean): void => {
    const member = { threadId: helper, parentThreadId: parent, custodyId, closed }
    const child = { ...root, threadId: helper, mode: 'turn' as const, goal: null, internalHelperClosed: closed,
      internalHelperParentThreadId: parent, activeTurnId: closed ? null : event.turnId,
      control: { ...root.control!, held: false, custodyId } }
    h.live.set('root', { ...root, control: { ...root.control!, held: false, helpersCoverage: 'current_family_incarnation',
      helperGeneration: closed ? 1 : 2, helperMembers: [member] }, internalHelpers: [child] })
  }
  census(old, true)
  await owner.deliverActiveHelperNotices(event, author.participantId)
  assert.deepEqual(attempts, [])
  census('new-helper-session', false)
  for (const wrong of [{ threadId: parent }, { parentThreadId: 'different-parent' }, { threadId: 'sibling' }, { turnId: 'expired-turn' }]) {
    await owner.deliverActiveHelperNotices({ ...event, ...wrong }, author.participantId)
  }
  paused = true
  await owner.deliverActiveHelperNotices(event, author.participantId)
  assert.deepEqual(attempts, [])
  paused = false
  const priorActions = h.calls.length
  h.callbacks.get('root')!.onManagedHelperInputOpportunity!(event)
  await h.waitFor(() => attempts.length > 0)
  await owner.deliverActiveHelperNotices(event, author.participantId)
  assert.deepEqual(attempts, [[author, { custodyId: 'new-helper-session', turnId: event.turnId }]])
  assert.ok(h.store.snapshot().executions.root!.nativeHelpers![helper]!.closedNativeCustodies[old])
  assert.deepEqual(h.calls.slice(priorActions), [], 'a notice cannot start, stop, hold or release research')
})

test('a nested helper can submit under its participant only after the current native family confirms the caller', async t => {
  for (const scenario of ['confirmed', 'foreign execution', 'foreign root custody', 'changed parent', 'closed helper', 'held family', 'unavailable'] as const) {
    await t.test(scenario, async t => {
      const h = await harness()
      t.after(h.cleanup)
      await h.add('root', 'mission.role1', 'role1')
      await h.host.initialize()
      const host = h.host as unknown as { startExecution(execution: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
      await host.startExecution(h.store.snapshot().executions.root!, true)
      const callback = h.callbacks.get('root')!
      const boundary = h.host.boundaryForExecution('root')!
      const { threadId: root, control } = h.live.get('root')!
      assert.ok(control)
      const parent = { threadId: 'helper-parent', parentThreadId: root, custodyId: 'session-parent' }
      const child = { threadId: 'helper-nested', parentThreadId: parent.threadId, custodyId: 'session-nested' }
      const context = { signal: new AbortController().signal, rootThreadId: root, callerThreadId: child.threadId,
        parentThreadId: parent.threadId, depth: 2, internalHelper: true, turnId: 'nested-turn', status: 'active', grantId: null,
        assignmentId: null, executionId: 'root', mode: 'goal' } as const satisfies GoalEpochOperationContext
      const call = { threadId: child.threadId, turnId: context.turnId, callId: 'nested-filing', namespace: null, tool: 'rh_mission',
        arguments: { operation: 'record_context', input: { summary: 'Retain the nested helper’s calculation.' } } } satisfies DynamicToolCall
      const principal = { participantId: 'participant-root', executionId: 'root', nativeThreadId: root }
      const submit = h.bridge.executeParticipantSemanticOperation.bind(h.bridge)
      h.bridge.executeParticipantSemanticOperation = (...args) => {
        assert.deepEqual(args[1], principal)
        return submit(...args)
      }
      let reads = 0
      boundary.readManagedHelperMembership = async (rootThreadId, signal) => {
        assert.equal(rootThreadId, root)
        assert.equal(signal.aborted, false)
        reads++
        if (scenario === 'unavailable' || (scenario === 'confirmed' && reads === 1)) return null
        return { ...control, held: scenario === 'held family', executionId: scenario === 'foreign execution' ? 'other' : control.executionId,
          custodyId: scenario === 'foreign root custody' ? 'other-root-custody' : control.custodyId,
          helpersCoverage: 'current_family_incarnation', helperGeneration: 2,
          helperMembers: [parent, { ...child, parentThreadId: scenario === 'changed parent' ? root : parent.threadId,
            closed: scenario === 'closed helper' }] }
      }
      const prepare = callback.prepareManagedHelperTool!
      const invoke = async () => (await prepare(call, context)) ?? callback.onDynamicToolCall(call, context)
      assert.equal(h.host.lookupExecution('root')!.nativeHelpers?.[child.threadId], undefined)
      if (scenario === 'confirmed') {
        assert.equal((await invoke()).success, true)
        assert.equal(reads, 2)
        const retained = h.host.lookupExecution('root')!.nativeHelpers!
        assert.equal(retained[parent.threadId]!.parentThreadId, root)
        assert.equal(retained[child.threadId]!.parentThreadId, parent.threadId)
        assert.equal(retained[child.threadId]!.nativeCustodyId, child.custodyId)
        assert.equal(prepare(call, context), null, 'retained membership is immediately available')
        assert.equal((await invoke()).success, true)
        assert.equal(reads, 2)
        assert.equal(h.semanticCalls, 1)
        const operations = new ParticipantOperationCustody(path.join(h.directory, 'participant-operations'),
          new ParticipantResultCustody(path.join(h.directory, 'participant-results')))
        const operationId = createHash('sha256').update(['root', child.threadId, call.callId].join('\0')).digest('hex')
        const original = await operations.read(operationId, principal)
        assert.deepEqual((original.request as JsonObject).native_actor, { root_thread_id: root, parent_thread_id: parent.threadId,
          thread_id: child.threadId, turn_id: context.turnId, call_id: call.callId })
      } else if (scenario === 'unavailable' || scenario === 'closed helper' || scenario === 'held family') {
        const outcome = await invoke()
        assert.equal(outcome.success, false)
        const refusal = JSON.parse(outcome.contentItems[0]!.text)
        assert.equal(refusal.status, 'not_executed')
        assert.equal(refusal.dispatch_state, 'not_started')
        assert.equal(refusal.reason, { unavailable: 'helper_membership_unavailable', 'closed helper': 'helper_session_ended',
          'held family': 'participant_held_before_dispatch' }[scenario])
        assert.deepEqual([refusal.thread_id, refusal.turn_id, refusal.call_id], [child.threadId, context.turnId, call.callId])
        if (scenario === 'unavailable') assert.equal(reads, 3)
        assert.equal(h.semanticCalls, 0)
      } else {
        await assert.rejects(invoke, /execution|custody|parent|family/i)
        assert.equal(h.semanticCalls, 0)
      }
    })
  }
})

test('a surviving internal helper gets its own Host gate refusal and exact original read', async t => {
  const h = await harness(async () => { throw new ParticipantAdmissionDeniedError('participant_execution_paused', 'operator-pause') })
  t.after(h.cleanup)
  await h.add('root', 'mission.role1', 'role1')
  await h.store.update(state => { state.executions.root!.nativeCustodyId = 'root-custody' })
  await h.store.reconcileNativeHelpers({ executionId: 'root', rootNativeThreadId: 'thread-root', rootCustodyId: 'root-custody',
    members: [{ threadId: 'thread-helper', parentThreadId: 'thread-root', custodyId: 'helper-custody' }] })
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-helper',
    parentThreadId: 'thread-root', internalHelper: true, depth: 1, turnId: 'helper-turn', status: 'active',
    grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const owner = h.host as unknown as { tool(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const call = { threadId: 'thread-helper', turnId: 'helper-turn', callId: 'helper-original', tool: 'rh_mission', namespace: null,
    arguments: { operation: 'record_context', input: { subject: 'independent local conditions' } } }
  const denial = JSON.parse((await owner.tool('root', call, context)).contentItems[0]!.text)
  assert.equal(denial.error.outcome, 'not_executed')
  assert.deepEqual(h.stoppedNotices.map(n => n.recipient), [{ participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-helper' }])
  const read = await owner.tool('root', { ...call, ...denial.owner_read, callId: 'read-original' }, context)
  const original = JSON.parse(read.contentItems[0]!.text).original_request
  assert.deepEqual(original.arguments, call.arguments)
  assert.equal(original.native_actor.thread_id, 'thread-helper')
  assert.equal(h.semanticCalls, 0)
})

test('a parked outgoing message returns the original idempotent send only to its sender', async t => {
  const h = await harness()
  t.after(h.cleanup)
  await h.add('root', 'mission.role1', 'role1')
  const owner = h.host as unknown as {
    parkedSubmission(e: string, call: DynamicToolCall, ctx: GoalEpochOperationContext, event: { pauseId: string; argumentsPosition: null }): Promise<DynamicToolCallResult | null>
    tool(e: string, call: DynamicToolCall, ctx: GoalEpochOperationContext): Promise<DynamicToolCallResult>
    toolOwners: ParticipantToolOwners
  }
  owner.toolOwners.communicate = async () => assert.fail('Recovery must not send the original to its addressee')
  const ctx = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
    executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const args = { operation: 'send', operation_id: 'bsd-quadratic-genus-fixed-arbitrary-curve-1',
    target: { kind: 'participant', id: 'participant-investigation' }, body: 'Please check this local restriction.' }
  const call = { threadId: 'thread-root', turnId: 'turn', callId: 'message-1', tool: 'rh_mission_message', namespace: null, arguments: args }
  const park = { pauseId: 'operational-park', argumentsPosition: null }
  const result = await owner.parkedSubmission('root', call, ctx, park)
  const read = JSON.parse(result!.contentItems[0]!.text).original_arguments_read
  const original = await owner.tool('root', { ...call, ...read, callId: 'read-my-submitted-message' }, ctx)
  assert.deepEqual(JSON.parse(JSON.parse(original.contentItems[0]!.text).content), { tool: call.tool, arguments: args })
  assert.deepEqual(h.stoppedNotices.map(n => n.recipient.nativeThreadId), ['thread-root'])
  assert.match(h.stoppedNotices[0]!.body, /same message operation_id/)
  assert.equal(JSON.stringify(h.stoppedNotices).includes(args.body), false)
  const { operation, ...unchanged } = args
  assert.ok(await owner.parkedSubmission('root', { ...call, callId: 'mode-envelope', arguments: { mode: operation, ...unchanged } }, ctx, park))
  for (const message of [{ operation: 'read' }, { mode: 'list' }, { operation: 'read', mode: 'send' }, { operation: 'send', mode: 'read' }]) {
    assert.equal(await owner.parkedSubmission('root', { ...call, arguments: { ...unchanged, ...message } }, ctx, park), null)
  }
  assert.equal(h.stoppedNotices.length, 2)
})

test('a personal grant request closed before dispatch goes only to its requester and never issues a grant', async t => {
  let paused = true, grants = 0
  const h = await harness(async action => {
    if (paused) throw new ParticipantAdmissionDeniedError('participant_execution_paused', 'operational-park')
    return action()
  })
  t.after(h.cleanup)
  await h.add('root', 'mission.role1', 'role1')
  await h.add('review', 'mission.role1', 'candidate_a1_reviewer', 'assignment-review')
  const owner = h.host as unknown as {
    parkedSubmission(e: string, call: DynamicToolCall, ctx: GoalEpochOperationContext, event: { pauseId: string; argumentsPosition: null }): Promise<DynamicToolCallResult | null>
    tool(e: string, call: DynamicToolCall, ctx: GoalEpochOperationContext): Promise<DynamicToolCallResult>
    toolOwners: ParticipantToolOwners
  }
  owner.toolOwners.formal = async () => { grants++; throw new ParticipantAdmissionDeniedError('participant_execution_paused', 'operational-park') }
  const principal = (id: string) => ({ rootThreadId: 'thread-' + id, callerThreadId: 'thread-' + id, signal: new AbortController().signal,
    parentThreadId: null, depth: 0, turnId: 'grant-turn', status: 'root', grantId: null,
    assignmentId: null, executionId: id, mode: 'goal' } as GoalEpochOperationContext)
  const call = { threadId: 'thread-root', turnId: 'grant-turn', callId: 'request-grant', tool: 'rh_mission_formal_grant',
    namespace: null, arguments: { participant_id: 'participant-review', assignment_revision: 1 } }
  const park = { pauseId: 'operational-park', argumentsPosition: null }
  await owner.parkedSubmission('root', call, principal('root'), park)
  const reviewer = { ...call, callId: 'own-grant', threadId: 'thread-review' }
  await owner.parkedSubmission('review', reviewer, principal('review'), park)
  assert.equal(await owner.parkedSubmission('review', { ...reviewer, arguments: { ...call.arguments, participant_id: 'another-reviewer' } },
    principal('review'), park), null)
  assert.deepEqual(h.stoppedNotices.map(n => n.recipient.nativeThreadId), ['thread-root', 'thread-review'])
  const denied = await owner.tool('root', { ...call, callId: 'arrived-at-host' }, principal('root'))
  const refusal = JSON.parse(denied.contentItems[0]!.text)
  assert.equal(refusal.error.outcome, 'not_executed')
  const original = await owner.tool('root', { ...call, ...refusal.owner_read, callId: 'read-my-refusal' }, principal('root'))
  assert.deepEqual(JSON.parse(original.contentItems[0]!.text).original_request, { tool: call.tool, arguments: call.arguments })
  assert.equal(h.stoppedNotices.at(-1)!.recipient.participantId, 'participant-root')
  assert.equal(grants, 0)
  paused = false
  const ambiguous = await owner.tool('root', { ...call, callId: 'already-dispatched' }, principal('root'))
  assert.equal(JSON.parse(ambiguous.contentItems[0]!.text).status, 'not_confirmed')
  assert.equal(grants, 1)
  assert.equal(h.stoppedNotices.length, 3)
})

test('original scientific submission read returns the exact native author’s request alongside Core effects', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  await h.add('other', 'mission.other', 'executive')
  await h.store.update(state => { state.executions.root!.nativeCustodyId = 'root-custody' })
  const parents = new Map([['helper-writer', 'thread-root'], ['helper-sibling', 'thread-root'], ['nested-helper', 'helper-writer']])
  await h.store.reconcileNativeHelpers({ executionId: 'root', rootNativeThreadId: 'thread-root', rootCustodyId: 'root-custody',
    members: Array.from(parents, ([threadId, parentThreadId]) => ({ threadId, parentThreadId, custodyId: 'custody-' + threadId })) })
  const owner = h.host as unknown as { operations: ParticipantOperationCustody; tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const invoke = async (thread: string, callId: string, tool: string, args: JsonObject) => {
    const parent = parents.get(thread) ?? null
    const helper = parent !== null
    const id = thread === 'thread-other' ? 'other' : 'root'
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-' + id, callerThreadId: thread,
      parentThreadId: parent, depth: parent === 'helper-writer' ? 2 : Number(helper), internalHelper: helper, turnId: 'turn',
      status: helper ? 'active' : 'root', grantId: null, assignmentId: null, executionId: id, mode: 'goal' } as GoalEpochOperationContext
    const reply = await owner.tool(id, { threadId: thread, turnId: 'turn', callId, tool, namespace: null, arguments: args }, context)
    return JSON.parse(reply.contentItems[0]!.text)
  }
  const candidate = { operation: 'record_candidate', input: { candidate_id: 'private-filing', exact_statement: 'exact private calculation' } }
  const evidence = { operation: 'interpret_material', input: { evidence_id: 'evidence:private-filing', capture_scopes: [{
    adopted_root_material: { channel: 'shell', content: 'exact private calculation' }, exact_scope: 'the displayed sum', coverage: 'complete_artifact',
  }], interpretation: 'The total is zero.', scope: 'The finite sum.', strength: 'exact_finite_identity',
    limitations: ['Other sums are unchecked.'], significance: 'This sum cancels.' } }
  const read = (thread: string, id: string, input: JsonObject = {}) => invoke(thread, 'read-' + id, 'rh_mission_organization',
    { operation: 'original_operation', input: { operation_id: id, ...input } })
  let attempts = 0
  h.bridge.executeParticipantSemanticOperation = async () => { attempts++; throw Error('lost scientific reply') }
  const receipts = new Map<string, JsonObject>()
  h.bridge.originalParticipantOperation = async id => {
    const receipt = receipts.get(id)
    if (!receipt) throw Error('Core did not authorize reconciliation')
    return receipt
  }
  const binding = { participant_id: 'participant-root', execution_id: 'root', native_thread_id: 'thread-root' }
  const partial = { effects: [{ command_id: 'first-effect' }], units: [
    { unit_id: 'first', disposition: 'committed_effects_recorded' }, { unit_id: 'second', disposition: 'no_committed_effect_recorded' }] }
  const empty = { effects: [], units: [] }
  for (const { thread, filing, effects, units } of [
    { thread: 'thread-root', filing: candidate, ...empty }, { thread: 'helper-writer', filing: candidate, ...partial },
    { thread: 'thread-root', filing: evidence, ...empty }, { thread: 'nested-helper', filing: evidence, ...partial },
  ]) {
    const failure = await invoke(thread, filing.operation, 'rh_mission', filing)
    assert.equal(failure.status, 'not_confirmed')
    const id = failure.operation_id
    const receipt = { operation_id: id, state: effects.length ? 'effects_recorded' : 'no_committed_effects',
      original_binding: effects.length ? binding : null, effects, units, may_reexecute_original_request: false }
    receipts.set(id, receipt)
    const recovered = await read(thread, id)
    assert.deepEqual(recovered.effects, effects)
    assert.deepEqual(recovered.units, units)
    assert.equal(recovered.state, receipt.state)
    assert.equal(recovered.may_reexecute_original_request, false)
    assert.equal(recovered.original_submission?.status, 'host_retained_submission_outcome_unconfirmed')
    assert.deepEqual(recovered.original_submission.request.arguments, filing)
    assert.equal(recovered.original_submission.request.tool, 'rh_mission')
    if (thread !== 'thread-root') assert.equal(recovered.original_submission.request.native_actor.thread_id, thread)
    assert.deepEqual(recovered.original_submission.custody_reference, recovered.custody_reference)
    assert.match(recovered.custody_reference.identity, /^sha256:[a-f0-9]{64}$/)
    for (const other of ['thread-root', ...parents.keys(), 'thread-other'].filter(other => other !== thread)) {
      const observed = await read(other, id)
      assert.equal(observed.original_submission, undefined)
      assert.doesNotMatch(JSON.stringify(observed), /exact private calculation/)
    }
    const selectedExecution = await read(thread, id, { source_execution_id: 'root' })
    assert.equal(selectedExecution.original_submission, undefined)
    assert.deepEqual(await invoke(thread, filing.operation, 'rh_mission', filing), failure)
    receipts.delete(id)
    assert.equal((await read(thread, id)).original_submission, undefined)
  }
  const unbound = await invoke('thread-root', 'old-note', 'rh_mission', { operation: 'record_context', input: { exact: 'private note' } })
  receipts.set(unbound.operation_id, { operation_id: unbound.operation_id, state: 'no_committed_effects', original_binding: null, effects: [] })
  const note = await read('thread-root', unbound.operation_id)
  assert.equal(note.state, 'no_committed_effects')
  assert.equal(note.original_submission, undefined)
  const historicalId = createHash('sha256').update('root\0historical-evidence').digest('hex')
  const root = { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' }
  const historical = { tool: 'rh_mission', arguments: evidence }
  await owner.operations.begin(historicalId, root, historical)
  await owner.operations.complete(historicalId, root, historical, { status: 'not_confirmed', operation_id: historicalId }, false)
  receipts.set(historicalId, { operation_id: historicalId, state: 'no_committed_effects', original_binding: null, effects: [] })
  assert.equal((await invoke('thread-root', 'historical-evidence', 'rh_mission', evidence)).status, 'not_confirmed')
  assert.equal((await read('thread-root', historicalId)).original_submission, undefined)
  assert.equal(attempts, 5)
})

test('a lost scientific reply retains the original operation and never repeats its effect', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('root')?.phase === 'running')
    const callback = h.callbacks.get('root')!
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const call = { threadId: 'thread-root', turnId: 'turn', callId: 'save-one', tool: 'rh_mission', namespace: null,
      arguments: { operation: 'record_context', input: { fixture: 'exact effect request' } } }
    h.loseSemanticReply()
    const first = await callback.onDynamicToolCall(call, context)
    const repeat = await callback.onDynamicToolCall(call, context)
    assert.equal(first.success, false)
    assert.equal(repeat.success, false)
    assert.equal(h.semanticCalls, 1)
    assert.match(repeat.contentItems[0]!.text, /not_confirmed/)
    const id = (JSON.parse(first.contentItems[0]!.text) as { operation_id: string }).operation_id
    assert.deepEqual(JSON.parse(first.contentItems[0]!.text).owner_read,
      { tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: id } } })
    const recovered = await callback.onDynamicToolCall({ ...call, callId: 'read-original', tool: 'rh_mission_organization', arguments: { operation: 'original_operation', input: { operation_id: id } } }, context)
    assert.match(recovered.contentItems[0]!.text, /effects_recorded/)
    assert.match(recovered.contentItems[0]!.text, /unavailable/)
    assert.equal(h.semanticCalls, 1)
    await assert.rejects(callback.onDynamicToolCall({ ...call, callId: 'forged' }, { ...context, executionId: 'other-execution' } as GoalEpochOperationContext), /authenticated/)
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})

test('organization succession field refusal precedes dispatch and preserves uncertain outcomes', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  const controller = new AbortController()
  const running = h.host.run(controller.signal)
  try {
    await h.waitFor(() => h.host.lookupExecution('root')?.phase === 'running')
    const callback = h.callbacks.get('root')!
    const context: GoalEpochOperationContext = { signal: controller.signal, rootThreadId: 'thread-root',
      callerThreadId: 'thread-root', parentThreadId: null, depth: 0, turnId: 'turn', status: 'root',
      grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' }
    const invoke = async (callId: string, operation: string, input: JsonObject) => {
      const result = await callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId,
        tool: 'rh_mission_organization', namespace: null, arguments: { operation, input } }, context)
      return JSON.parse(result.contentItems[0]!.text)
    }
    const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
    h.bridge.originalOrganizationInvocation = async () => ({ state: 'unknown', evidence: { reason: 'original reply lost' } })
    let dispatches = 0
    h.bridge.executeOrganizationOperation = async (...args) => {
      const outcome = await execute(...args)
      if (args[0].operation === 'establish_investigation') {
        dispatches++
        throw new Error('lost organization reply after dispatch')
      }
      return outcome
    }
    const investigation = { investigation_id: 'investigation', mandate: 'Try the construction',
      participant_id: 'research-executive', launch_id: 'launch-research-executive', maintenance_scopes: [] }
    const bad = await invoke('invalid', 'establish_investigation', { ...investigation, routine_succession: 'manual' })
    assert.equal(bad.error.outcome, 'not_executed')
    assert.equal(bad.correction.location, '$.input.routine_succession')
    assert.equal(dispatches, 0)
    const valid = { ...investigation, routine_succession: false }
    const unknown = await invoke('valid', 'establish_investigation', valid)
    assert.equal(unknown.status, 'not_confirmed')
    assert.equal(unknown.correction, undefined)
    assert.equal(unknown.owner_read.arguments.input.operation_id, unknown.operation_id)
    assert.deepEqual(await invoke('valid', 'establish_investigation', valid), unknown)
    assert.equal(dispatches, 1)
  } finally { controller.abort(); await running }
})

test('participant usage guides use the independent lane and authenticate the actual caller', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  const controller = new AbortController()
  const running = h.host.run(controller.signal)
  try {
    await h.waitFor(() => h.host.lookupExecution('root')?.phase === 'running')
    const callback = h.callbacks.get('root')!
    const context = { signal: controller.signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
      parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
      executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const call = (tool: string, operation: string, input: JsonObject) => ({
      threadId: 'thread-root', turnId: 'turn', callId: `guide-${tool}-${operation}-${String(input.for_operation ?? 'index')}`,
      namespace: null, tool, arguments: { operation, input },
    })
    const fromCore = { operation: 'assign_work', optional_inputs: ['formal_scope'] }
    const unavailable = { status: 'error', error: { code: 'mission_usage_target_unavailable' } }
    const originalRead = h.bridge.readOrganization.bind(h.bridge)
    const requests: Array<string | undefined> = []
    h.bridge.readOrganization = async (request, binding, signal) => {
      if (request.mode !== 'usage') return originalRead(request, binding, signal)
      assert.deepEqual(binding, { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' })
      requests.push(request.for_operation)
      if (request.for_operation === undefined) return { operations: { assign_work: ['assignment_id'] } }
      return request.for_operation === 'assign_work' ? fromCore : unavailable
    }
    const organization = call('rh_mission_organization', 'usage', {})
    const mission = call('rh_mission', 'usage', { for_operation: 'interpret_material' })
    for (const guide of [organization, mission, call('rh_mission', 'usage', {})]) {
      assert.equal(callback.isIndependentDynamicToolRead(guide, context), true)
      assert.equal((await callback.onDynamicToolCall(guide, context)).success, true)
    }
    const orgInput = (input: JsonObject) => call('rh_mission_organization', 'usage', input)
    for (const [operation, expected] of [
      ['assign_work', fromCore], ['unknown', unavailable], ['open_intermediate_admission_case', unavailable],
    ] as const) {
      const selected = orgInput({ for_operation: operation })
      assert.equal(callback.isIndependentDynamicToolRead(selected, context), true)
      const response = await callback.onDynamicToolCall(selected, context)
      assert.deepEqual(JSON.parse(response.contentItems[0]!.text), expected)
      assert.equal(response.success, operation === 'assign_work')
      assert.equal(requests.at(-1), operation)
    }
    const recovery = await callback.onDynamicToolCall(orgInput({ for_operation: 'original_operation' }), context)
    assert.equal(JSON.parse(recovery.contentItems[0]!.text).arguments.operation, 'original_operation')
    assert.equal(requests.at(-1), undefined, 'Host recovery guidance authenticates through current Core usage')
    const malformed = orgInput({ for_operation: 'assign_work', extra: true })
    const invalid = await callback.onDynamicToolCall(malformed, context)
    assert.equal(invalid.success, false)
    assert.equal(JSON.parse(invalid.contentItems[0]!.text).error.code, 'mission_usage_request_invalid')
    assert.equal(requests.at(-1), undefined)
    for (const ordered of [
      malformed,
      call('rh_mission_organization', 'assign_work', {}), call('rh_mission', 'interpret_material', {}),
      call('rh_mission', 'usage', { extra: true }),
    ]) assert.equal(callback.isIndependentDynamicToolRead(ordered, context), false)
    await assert.rejects(callback.onDynamicToolCall(organization, { ...context, executionId: 'wrong' }), /authenticated/)
  } finally {
    controller.abort()
    await running
    await h.host.close()
  }
})

test('retained Role1 opens an intermediate Case through the same formal owner with original-operation custody', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  const seen: Array<Parameters<ParticipantToolOwners['formal']>> = []
  const host = h.createHost(undefined, async (...args) => {
    seen.push(args)
    return { case_ref: { identity: 'case-1' }, operation_id: args[4] }
  })
  await h.add('root', 'mission.role1', 'role1')
  const legacy = { type: 'object', properties: { candidate_ref: { type: 'object' } },
    required: ['candidate_ref'], additionalProperties: false }
  h.config.admissionCaseInputSchema = legacy
  h.config.participantAdmissionCaseInputSchema = { oneOf: [
    { ...legacy, properties: { ...legacy.properties, intermediate: { type: 'object' } } },
    { ...legacy, properties: { case_ref: { type: 'object' }, second_judgment_reason: { type: 'string' } }, required: ['case_ref', 'second_judgment_reason'] },
  ] }
  await h.store.update(state => {
    const record = state.executions.root!
    record.request = { ...record.request, dynamicTools: [{ name: 'rh_mission_admission_open', type: 'function',
      description: 'Open the exact complete-claim case', inputSchema: structuredClone(legacy) }] }
  })
  const controller = new AbortController()
  const running = host.run(controller.signal)
  try {
    await h.waitFor(() => host.lookupExecution('root')?.phase === 'running')
    const callback = h.callbacks.get('root')!
    const context = { signal: controller.signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const call = (callId: string, operation: string, input: JsonObject) => ({
      threadId: 'thread-root', turnId: 'turn', callId, namespace: null, tool: 'rh_mission_organization', arguments: { operation, input } })
    const usage = await callback.onDynamicToolCall(call('usage', 'usage', {}), context)
    const guide = JSON.parse(usage.contentItems[0]!.text).intermediate_admission_case
    assert.equal(guide.operation, 'open_intermediate_admission_case')
    assert.deepEqual(guide.input_schema.required, ['candidate_ref', 'intermediate'])
    const targeted = await callback.onDynamicToolCall(call('targeted-usage', 'usage', { for_operation: guide.operation }), context)
    assert.equal(targeted.success, true)
    assert.deepEqual(JSON.parse(targeted.contentItems[0]!.text), guide)
    const input = { candidate_ref: { id: 'candidate:lemma', revision: 1, payload_sha256: 'a'.repeat(64) },
      intermediate: { claim_id: 'claim.lemma', expected_head: null, dependencies: [], change_basis: 'Proved the exact bounded implication.' } }
    const open = call('open', guide.operation, input)
    const opened = await callback.onDynamicToolCall(open, context)
    assert.equal(opened.success, true)
    const result = JSON.parse(opened.contentItems[0]!.text)
    assert.deepEqual(seen[0], ['rh_mission_admission_open', input, {
      participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' }, controller.signal, result.operation_id])
    const repeated = await callback.onDynamicToolCall(open, context)
    assert.deepEqual(JSON.parse(repeated.contentItems[0]!.text), result)
    const read = await callback.onDynamicToolCall(call('read', 'original_operation', { operation_id: result.operation_id }), context)
    assert.deepEqual(JSON.parse(read.contentItems[0]!.text).original_response, result)
    const terminal = await callback.onDynamicToolCall(call('terminal', guide.operation, { candidate_ref: input.candidate_ref }), context)
    assert.equal(JSON.parse(terminal.contentItems[0]!.text).error.code, 'mission_operation_not_allowed')
    const helper = await callback.onDynamicToolCall({ ...open, callId: 'helper', threadId: 'child' }, {
      ...context, callerThreadId: 'child', parentThreadId: context.rootThreadId, depth: 1, internalHelper: true } as GoalEpochOperationContext)
    assert.equal(JSON.parse(helper.contentItems[0]!.text).error.code, 'parent_participant_action_required')
    assert.equal(seen.length, 1)
    assert.equal(h.calls.some(entry => entry.operation === guide.operation), false)
  } finally { controller.abort(); await running; await host.close() }
})

test('retained BSD Role1 and reviewer can send an exact pivotal request through their own formal tools', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  h.config.projectId = 'project.birch_swinnerton_dyer'
  const oldOpen = { type: 'object', properties: { candidate_ref: {}, intermediate: {} }, required: ['candidate_ref'] }
  const escalation = { type: 'object', properties: { case_ref: {}, second_judgment_reason: {} }, required: ['case_ref', 'second_judgment_reason'] }
  h.config.participantAdmissionCaseInputSchema = { oneOf: [oldOpen, escalation] }
  const oldReview = { properties: { mode: { const: 'submit' }, review_finding: {} }, required: ['mode', 'review_finding'] }
  const currentReview = { ...oldReview, properties: { ...oldReview.properties, second_judgment_reason: { type: 'string' } } }
  h.config.admissionRequestSchema = { oneOf: [currentReview] }
  await h.add('root', 'mission.role1', 'role1')
  await h.add('review', 'mission.role1', 'admission_reviewer', 'assignment.review')
  await h.store.update(state => {
    const root = state.executions.root!
    const review = state.executions.review!
    root.request = { ...root.request, dynamicTools: [{ type: 'function', name: 'rh_mission_admission_open', description: '', inputSchema: oldOpen }] }
    review.request = { ...review.request, dynamicTools: [{ type: 'function', name: 'rh_mission_admission', description: '', inputSchema: { oneOf: [oldReview] } }] }
  })
  const seen: Array<Parameters<ParticipantToolOwners['formal']>> = []
  const host = h.createHost(undefined, async (...args) => {
    seen.push(args)
    return { canonical_effect: 'none', operation_id: args[4] }
  })
  const owner = host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  async function call(id: string, callId: string, operation: string, input: JsonObject) {
    const threadId = 'thread-' + id
    const context = { signal: AbortSignal.timeout(5000), rootThreadId: threadId, callerThreadId: threadId, parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: id, mode: 'goal' } as GoalEpochOperationContext
    const result = await owner.tool(id, { threadId, turnId: 'turn', callId, namespace: null,
      tool: 'rh_mission_organization', arguments: { operation, input } }, context)
    return JSON.parse(result.contentItems[0]!.text)
  }
  const role1Op = 'open_intermediate_admission_case', reviewOp = 'submit_intermediate_review'
  const issue = 'Determine whether the exact normalization remains valid after taking the quotient.'
  const openInput = { case_ref: { id: 'evidence:intermediate-admission-case:' + 'a'.repeat(64), revision: 1, payload_sha256: 'b'.repeat(64) }, second_judgment_reason: issue }
  const reviewInput = { mode: 'submit', disposition: 'no_material_objection', review_finding: 'The exact lemma follows under its hypotheses.', second_judgment_reason: issue }
  assert.deepEqual((await call('root', 'usage', 'usage', { for_operation: role1Op })).input_schema.oneOf[1], escalation)
  assert.deepEqual((await call('review', 'usage', 'usage', { for_operation: reviewOp })).input_schema.required, ['mode', 'review_finding', 'second_judgment_reason'])
  const root = await call('root', 'request', role1Op, openInput)
  const review = await call('review', 'request', reviewOp, reviewInput)
  assert.equal(root.canonical_effect, 'none')
  assert.equal(review.canonical_effect, 'none')
  assert.deepEqual(await call('review', 'request', reviewOp, reviewInput), review)
  assert.equal((await call('review', 'wrong', role1Op, openInput)).error.code, 'mission_operation_not_allowed')
  assert.equal((await call('root', 'wrong', reviewOp, reviewInput)).error.code, 'mission_operation_not_allowed')
  assert.deepEqual(seen.map(([tool, input, caller, , operationId]) => [tool, input, caller.executionId, operationId]), [
    ['rh_mission_admission_open', openInput, 'root', root.operation_id], ['rh_mission_admission', reviewInput, 'review', review.operation_id],
  ])
  const reviewHandle = 'evidence:evidence:intermediate-admission-review:' + 'a'.repeat(64) + '@1'
  const originalRead = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (request, binding, signal) => {
    if (request.mode !== 'prepare_operation') return originalRead(request, binding, signal)
    return { mission_id: 'mission', state: 'not_prepared', operation: request.request!.operation, operation_id: request.request!.operation_id,
      error: { code: 'participant_formal_second_judgment_unneeded', outcome: 'not_executed', review_handle: reviewHandle } }
  }
  const assignment = { assignment_id: 'ordinary-admitter', role: 'admitter' }
  const declined = await call('root', 'ordinary', 'assign_work', assignment)
  assert.deepEqual(declined.error, { code: 'participant_formal_second_judgment_unneeded', outcome: 'not_executed' })
  assert.deepEqual(declined.review_read.arguments.selection.ids, [reviewHandle])
  assert.deepEqual(await call('root', 'ordinary', 'assign_work', assignment), declined)
  assert.equal(h.calls.some(entry => entry.operation === 'assign_work'), false)
})

test('intermediate Admission reports a confirmed Candidate kind refusal on the direct and retained Role1 openers', async t => {
  for (const retained of [false, true]) await t.test(retained ? 'retained organization opener' : 'native direct opener', async t => {
    const h = await harness()
    let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
    t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
    await h.add('root', 'mission.role1', 'role1')
    const legacy = { type: 'object', properties: { candidate_ref: { type: 'object' } },
      required: ['candidate_ref'], additionalProperties: false }
    const modern = { oneOf: [
      { ...legacy, properties: { ...legacy.properties, intermediate: { type: 'object' } } },
      { ...legacy, properties: { case_ref: { type: 'object' }, second_judgment_reason: { type: 'string' } }, required: ['case_ref', 'second_judgment_reason'] },
    ] }
    await h.store.update(state => {
      const record = state.executions.root!
      record.request = { ...record.request, dynamicTools: [{ type: 'function', name: 'rh_mission_admission_open',
        description: 'Case opener', inputSchema: retained ? legacy : modern }] }
    })
    const input = { candidate_ref: { id: 'candidate:construction', revision: 1, payload_sha256: 'a'.repeat(64) },
      intermediate: { claim_id: 'claim.local', expected_head: null, dependencies: [], change_basis: 'Check the exact implication.' } }
    const qualified = { ...input, candidate_ref: { ...input.candidate_ref, id: 'candidate:derived-lemma' } }
    const route = retained ? 'rh_mission_organization' : 'rh_mission_admission_open'
    const routeArgs = (request: JsonObject) => retained ? { operation: 'open_intermediate_admission_case', input: request } : request
    const issue = { code: 'intermediate_admission_candidate_kind_ineligible', outcome: 'case_not_opened',
      candidate_kind: 'construction', eligible_candidate_kinds: ['lemma', 'mathematical_statement'] }
    const command = { action: 'open_participant_admission_case' }
    let failure = new MissionBridgeError('private detail', 1, [{ ...issue, message: 'private explanation' }], null, undefined, command)
    let attempts = 0
    h.bridge.openParticipantAdmissionCase = async (request, caller, _signal, operationId) => {
      attempts++
      assert.deepEqual(caller, { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' })
      if ((request as typeof input).candidate_ref.id === qualified.candidate_ref.id) return { case_ref: { id: 'case:lemma' }, operation_id: operationId }
      throw failure
    }
    const config = { ...h.config, admissionCaseInputSchema: legacy, participantAdmissionCaseInputSchema: modern,
      pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
    runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No native launch needed') } })
    const owner = runtime.host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'active', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const call = async (callId: string, tool: string, args: JsonObject) => {
      const result = await owner.tool('root', { callId, tool, threadId: 'thread-root', turnId: 'turn', namespace: null, arguments: args }, context)
      return { success: result.success, body: JSON.parse(result.contentItems[0]!.text) }
    }
    const denied = await call('open', route, routeArgs(input))
    assert.equal(denied.success, false)
    assert.equal(denied.body.status, 'rejected')
    assert.deepEqual(denied.body.error, issue)
    assert.equal(denied.body.correction.usage_call.arguments.input.for_operation, 'record_candidate')
    assert.match(denied.body.meaning, /new linked Candidate ID/)
    assert.doesNotMatch(JSON.stringify(denied), /private/)
    const read = await call('read', denied.body.owner_read.tool, denied.body.owner_read.arguments)
    assert.deepEqual(read.body.original_request, { tool: route, arguments: routeArgs(input) })
    assert.deepEqual(read.body.original_response, denied.body)
    assert.deepEqual(await call('open', route, routeArgs(input)), denied)
    assert.equal(attempts, 1)
    assert.equal((await call('linked', route, routeArgs(qualified))).body.case_ref.id, 'case:lemma')
    for (const [name, error] of [
      ['interrupted', new MissionBridgeError('private', 1, [issue], 'SIGTERM', undefined, command)],
      ['other-action', new MissionBridgeError('private', 1, [issue], null, undefined, { action: 'execute_participant_formal' })],
      ['generic', new MissionBridgeError('private', 1, [{ code: 'invalid_invocation' }], null, undefined, command)],
      ['malformed', new MissionBridgeError('private', 1, [{ ...issue, eligible_candidate_kinds: ['lemma', 'private'] }], null, undefined, command)],
    ] as const) {
      failure = error
      const unresolved = await call(name, route, routeArgs(input))
      assert.equal(unresolved.body.status, 'not_confirmed', name)
      assert.equal(unresolved.body.error.outcome, 'unresolved', name)
      assert.doesNotMatch(JSON.stringify(unresolved), /private/)
    }
  })
})

test('participant scientific usage serves exact owner guides without dispatching a semantic operation', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    const packageRoot = fileURLToPath(new URL('../../../../../systems/mathematical_research/packages/research_core/', import.meta.url))
    const emitted = spawnSync('python3', ['-B', '-c', [
      'import json',
      'from research_core.mission_operation_contract import project_model_operations',
      'from research_core.research_model import deep_thaw',
      "guide = project_model_operations(('interpret_material',), project_id='project.birch_swinnerton_dyer')['usage']['operation_guides']['interpret_material']",
      'print(json.dumps(deep_thaw(guide)))',
    ].join('\n')], { cwd: packageRoot, encoding: 'utf8' })
    assert.equal(emitted.status, 0, emitted.stderr)
    const sourceGuide = JSON.parse(emitted.stdout)
    Object.assign(h.config.missionModelProjection.operationGuides.interpret_material!, sourceGuide)
    await h.add('root', 'mission.role1', 'role1')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('root')?.phase === 'running')
    const callback = h.callbacks.get('root')!
    const context = { signal: controller.signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const projection = structuredClone(h.config.missionModelProjection)
    const originalRead = h.bridge.readOrganization.bind(h.bridge)
    let authorityReads = 0
    h.bridge.readOrganization = async (...args) => {
      if (args[0].mode === 'usage') {
        authorityReads++
        assert.deepEqual(args[1], { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' })
        assert.equal(args[2], controller.signal)
      }
      return originalRead(...args)
    }
    let serial = 0
    const call = async (input: JsonObject) => callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn',
      callId: `usage-${serial++}`, tool: 'rh_mission', namespace: null, arguments: { operation: 'usage', input } }, context)
    const index = await call({})
    assert.equal(index.success, true)
    const indexBody = JSON.parse(index.contentItems[0]!.text)
    assert.deepEqual(indexBody, { ...projection.usageIndex, semantic_operation_count: 3,
      operations: (projection.usageIndex.operations as JsonObject[]).filter(item => item.operation !== 'checkpoint') })
    for (const operation of ['retrieve', 'record_context']) {
      const guide = await call({ for_operation: operation })
      assert.equal(guide.success, true)
      assert.deepEqual(JSON.parse(guide.contentItems[0]!.text), projection.operationGuides[operation])
    }
    const evidenceGuide = await call({ for_operation: 'interpret_material' })
    assert.equal(evidenceGuide.success, true)
    const evidence = JSON.parse(evidenceGuide.contentItems[0]!.text)
    const scopes = evidence.input_schema.oneOf[0].properties.capture_scopes.items.oneOf
    assert.deepEqual(scopes[0], sourceGuide.input_schema.oneOf[0].properties.capture_scopes.items.oneOf[0])
    assert.deepEqual(Object.keys(scopes[1].properties.adopted_root_material.properties).sort(), ['channel', 'content'])
    assert.equal(scopes[1].properties.adopted_root_material.additionalProperties, false)
    assert.match(JSON.stringify(sourceGuide.input_schema), /"native_lineage"/)
    assert.doesNotMatch(JSON.stringify(evidence.input_schema), /"native_lineage"/)
    const selection = evidence.source_selection.returned_helper_output
    assert.equal(selection.tool, 'rh_mission_research_read')
    assert.deepEqual(selection.arguments, { mode: 'retrieve', selection: { mode: 'search',
      query: '<exact helper thread ID>', kinds: ['capture'], purpose: 'Find the returned helper output used in this Evidence.' } })
    assert.match(selection.next, /artifact ordinal/)
    assert.deepEqual(evidence.examples.at(-1).call.input.capture_scopes[0].adopted_root_material,
      { channel: 'shell', content: 'det([[1, 2], [2, 4]]) = 0' })
    const attempted = structuredClone(evidence.examples.at(-1).call)
    attempted.input.capture_scopes[0].adopted_root_material.native_lineage = {
      material_kind: 'output', parent_thread_id: 'parent', child_thread_id: 'child',
    }
    h.bridge.validateSemanticRequest = async (_request, _signal, participant) => {
      assert.equal(participant, true)
      throw new MissionBridgeError('private diagnostic', 1, [{ code: 'mission_operation_request_invalid',
        location: '$.input.capture_scopes[0].adopted_root_material.native_lineage', message: 'private text' }], null,
        undefined, { action: 'validate_semantic_request' })
    }
    const rejected = await callback.preflightDynamicToolCall!({ threadId: 'thread-root', turnId: 'turn',
      callId: 'synthetic-lineage', tool: 'rh_mission', namespace: null, arguments: attempted }, context)
    assert.equal(rejected?.success, false)
    const refusal = JSON.parse(rejected!.contentItems[0]!.text)
    assert.equal(refusal.error.outcome, 'not_executed')
    assert.deepEqual(refusal.correction.allowed_fields, ['channel', 'content'])
    assert.deepEqual(refusal.correction.source_selection, evidence.source_selection)
    assert.doesNotMatch(rejected!.contentItems[0]!.text, /private diagnostic|private text/)
    for (const input of [{ for_operation: 'unknown' }, { for_operation: '__proto__' }, { for_operation: 'toString' },
      { for_operation: 1 }, { for_operation: 'retrieve', extra: true }, { extra: true }]) {
      const invalid = await call(input)
      const body = JSON.parse(invalid.contentItems[0]!.text)
      assert.equal(invalid.success, false)
      assert.equal(body.error.code, 'mission_usage_request_invalid')
      assert.deepEqual(body.correction.allowed_semantic_operations, ['retrieve', 'record_context', 'interpret_material'])
      assert.equal(body.owner_read, undefined)
    }
    const checkpoint = await call({ for_operation: 'checkpoint' })
    assert.equal(checkpoint.success, false)
    assert.equal(JSON.parse(checkpoint.contentItems[0]!.text).error.code, 'mission_operation_not_allowed')
    assert.deepEqual(JSON.parse(checkpoint.contentItems[0]!.text).correction.usage_call,
      { tool: 'rh_mission_organization', arguments: { operation: 'usage', input: {} } })
    assert.equal(authorityReads, serial)
    assert.equal(h.semanticCalls, 0)
    assert.deepEqual(h.config.missionModelProjection, projection, 'participant exclusion must not mutate the legacy owner projection')
    const organizationUsage = await callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'organization-usage',
      tool: 'rh_mission_organization', namespace: null, arguments: { operation: 'usage', input: {} } }, context)
    assert.equal(organizationUsage.success, true)
    assert.deepEqual(JSON.parse(organizationUsage.contentItems[0]!.text).original_operation_read.arguments,
      { operation: 'original_operation', input: { operation_id: '<exact original operation_id>' } })
    controller.abort(); await running; running = null; await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})

test('managed participant validates before writer admission and preserves original outcomes on replay', async t => {
  let holdWriter = false, paused = false, waiting = false
  let releaseWriter!: () => void
  const heldWriter = new Promise<void>(resolve => { releaseWriter = resolve })
  const h = await harness(async action => {
    if (holdWriter) { waiting = true; await heldWriter }
    return action()
  }, undefined, () => paused)
  t.after(async () => { releaseWriter(); await h.cleanup() })
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  const execution = h.host.lookupExecution('root')!
  type Dispatch = { callbacks(record: ParticipantExecutionRecord): ParticipantBoundaryCallbacks }
  const callback = (h.host as unknown as Dispatch).callbacks(execution)
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
    executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const call = (callId: string, operation = 'record_candidate'): DynamicToolCall => ({
    threadId: 'thread-root', turnId: 'turn', callId, namespace: null, tool: 'rh_mission',
    arguments: { operation, input: { candidate_id: 'bad!' } },
  })
  const issue = { code: 'mission_operation_request_invalid', location: '$.input.candidate_id', message: 'private submitted value' }
  const refused = () => new MissionBridgeError('private diagnostic', 1, [issue], null, undefined, { action: 'validate_semantic_request' })
  let validate: () => Promise<void> = async () => undefined
  let validations = 0
  h.bridge.validateSemanticRequest = async (_request, signal, participant) => {
    assert.equal(participant, true)
    assert.equal(signal, context.signal)
    validations++
    await validate()
  }
  const early = (id: string, operation?: string) => callback.preflightDynamicToolCall!(call(id, operation), context)
  const dispatch = (id: string) => callback.onDynamicToolCall(call(id), context)
  assert.equal(await early('ordinary', 'record_context'), null)
  assert.equal(validations, 0)
  assert.equal(await early('saved'), null)
  assert.equal((await dispatch('saved')).success, true)
  holdWriter = true
  const held = dispatch('other-writer')
  await h.waitFor(() => waiting)
  validate = async () => { throw refused() }
  let rejection: DynamicToolCallResult
  try {
    rejection = (await early('bad'))!
    const result = JSON.parse(rejection.contentItems[0]!.text)
    const id = createHash('sha256').update('root\0bad').digest('hex')
    assert.equal(result.operation_id, id)
    assert.equal(result.status, 'rejected')
    assert.deepEqual(result.error, { code: 'mission_operation_request_invalid', outcome: 'not_executed' })
    assert.doesNotMatch(rejection.contentItems[0]!.text, /private diagnostic|private submitted value/)
    assert.equal((await early('evidence', 'interpret_material'))?.success, false)
    const recovered = await callback.onDynamicToolCall({ ...call('read'), tool: 'rh_mission_organization',
      arguments: { operation: 'original_operation', input: { operation_id: id } } }, context)
    const original = JSON.parse(recovered.contentItems[0]!.text)
    assert.deepEqual(original.original_request, { tool: 'rh_mission', arguments: call('bad').arguments })
    assert.deepEqual(original.original_response, result)
    assert.equal(await early('saved'), null, 'the earlier success always wins')
    assert.equal(await early('other-writer'), null, 'prior pending intent cannot be completed by an early validator')
    assert.equal(h.semanticCalls, 1, 'invalid calls did not enter scientific execution')
  } finally { holdWriter = false; releaseWriter(); await held }
  const reopened = (h.createHost() as unknown as Dispatch).callbacks(execution)
  assert.deepEqual(await reopened.preflightDynamicToolCall!(call('bad'), context), rejection!)
  assert.equal((await dispatch('saved')).success, true)
  assert.equal(h.semanticCalls, 2)
  h.loseSemanticReply()
  const lost = await dispatch('lost')
  assert.equal(JSON.parse(lost.contentItems[0]!.text).status, 'not_confirmed')
  assert.equal(await early('lost'), null)
  assert.deepEqual(await dispatch('lost'), lost)
  assert.equal(h.semanticCalls, 3)
  for (const uncertain of [new Error('validator offline'),
    new MissionBridgeError('interrupted', null, [issue], 'SIGTERM', undefined, { action: 'validate_semantic_request' }),
    new MissionBridgeError('mixed', 1, [issue, issue], null, undefined, { action: 'validate_semantic_request' }),
    new MissionBridgeError('wrong action', 1, [issue], null, undefined, { action: 'read_organization' })]) {
    validate = async () => { throw uncertain }
    assert.equal(await early('uncertain'), null)
  }
  validate = async () => { paused = true; throw refused() }
  assert.equal(await early('parked'), null, 'a pause while validation runs leaves the original on the ordered park path')
  const prePauseCount = validations
  assert.equal(await early('already-parked'), null)
  assert.equal(validations, prePauseCount)
})

test('unconfirmed participant writes retain closed operator diagnostics separately from original responses', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  const reports: JsonObject[] = []
  t.mock.method(process.stderr, 'write', (chunk: string | Uint8Array) => {
    const record = JSON.parse(Buffer.from(chunk).toString('utf8'))
    if (record.event === 'rh_mission.participant_write_unconfirmed') reports.push(record)
    return true
  })
  h.config.missionModelProjection = { ...h.config.missionModelProjection,
    operationGuides: { ...h.config.missionModelProjection.operationGuides, record_candidate: { operation: 'record_candidate' } } }
  const busy = { stage: 'owner_execution', sqlite_errorcode: 517, sqlite_errorname: 'SQLITE_BUSY_SNAPSHOT' } as const
  const command = { action: 'execute_participant_semantic_operation', owner_failure_diagnostic: busy }
  let failure = new MissionBridgeError('private owner message', 1, [{ code: 'mission_operation_unavailable', message: 'private SQL' },
    { code: 'private_code' }], null, { exitCode: 1, terminationSignal: null, stderrTail: 'private stderr', stderrTruncated: false,
    responseError: null }, command)
  let calls = 0
  h.bridge.executeParticipantSemanticOperation = async () => { calls++; throw failure }
  const owner = h.host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
    executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const call = (id: string, operation: string) => owner.tool('root', {
    threadId: 'thread-root', turnId: 'turn', callId: id, tool: 'rh_mission', namespace: null,
    arguments: { operation, input: { material: 'private research' } },
  }, context)
  const failed = await call('busy', 'record_candidate')
  const result = JSON.parse(failed.contentItems[0]!.text)
  assert.equal(result.status, 'not_confirmed')
  assert.deepEqual(result.error, { error_class: 'MissionBridgeError', outcome: 'unresolved' })
  assert.equal(result.owner_read.arguments.input.operation_id, result.operation_id)
  const report = reports[0]!
  assert.equal(report.operation_id, result.operation_id)
  assert.equal(report.semantic_operation, 'record_candidate')
  assert.equal(report.tool, 'rh_mission')
  assert.deepEqual(report.owner_codes, ['mission_operation_unavailable'])
  assert.deepEqual(report.owner_command, command)
  assert.equal(report.exit_code, 1)
  assert.equal(report.host_response_saved, false)
  assert.equal(report.outcome, 'unresolved')
  assert.deepEqual(await call('busy', 'record_candidate'), failed)
  assert.equal(calls, 1)
  assert.equal(reports.length, 1)
  failure = new MissionBridgeError('private', 1, [], null, { exitCode: 1, terminationSignal: null,
    responseError: 'private response failure', stderrTail: 'private stderr', stderrTruncated: true })
  const unknown = await call('lost', 'private_operation')
  assert.equal(JSON.parse(unknown.contentItems[0]!.text).status, 'not_confirmed')
  assert.equal(reports[1]!.response_error, 'other')
  assert.equal(reports[1]!.semantic_operation, undefined)
  assert.equal(reports[1]!.owner_command, undefined)
  assert.doesNotMatch(JSON.stringify(reports), /private/)
  assert.doesNotMatch(failed.contentItems[0]!.text, /SQLITE|owner_command|owner_execution|private/)
})

test('participant shape failures distinguish verified pre-dispatch rejection from uncertain effects', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  const guide = h.config.missionModelProjection.operationGuides.interpret_material!
  guide.input_schema = { oneOf: [{ properties: {
    capture_scopes: { type: 'array', items: { type: 'object', required: ['coverage'] } },
    limitations: { type: 'array' },
  } }] }
  h.config.missionModelProjection.operationGuides.record_context!.input_schema = {
    type: 'object', properties: { material: { type: 'array', items: {
      type: 'object', additionalProperties: false, properties: { id: { type: 'string' }, why: { type: 'string' } },
    } } },
  }
  const originalSemantic = h.bridge.executeParticipantSemanticOperation.bind(h.bridge)
  let location = '$.input.capture_scopes[0]'
  h.bridge.executeParticipantSemanticOperation = async () => {
    throw new MissionBridgeError('private provider detail', 1, [{ code: 'mission_operation_request_invalid',
      location, message: 'private input value' }])
  }
  const owner = h.host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
    executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const call = (tool: string, callId: string, args: JsonObject) => owner.tool('root',
    { threadId: 'thread-root', turnId: 'turn', callId, tool, namespace: null, arguments: args }, context)
  const args = { operation: 'interpret_material', input: { capture_scopes: [{}], limitations: 'private value' } }
  const first = await call('rh_mission', 'bad-item', args)
  assert.equal(first.success, false)
  const failed = JSON.parse(first.contentItems[0]!.text)
  assert.equal(failed.status, 'not_confirmed')
  assert.deepEqual(failed.correction, { usage_call: { tool: 'rh_mission', arguments: { operation: 'usage', input: { for_operation: 'interpret_material' } } },
    location, field_constraints: [{ type: 'object', required: ['coverage'], missing_required_fields: ['coverage'] }] })
  assert.doesNotMatch(first.contentItems[0]!.text, /private/)
  const recovered = await call(failed.owner_read.tool, 'recover', failed.owner_read.arguments)
  const original = JSON.parse(recovered.contentItems[0]!.text)
  assert.deepEqual(original.original_response, failed)
  assert.equal(original.state, 'effects_recorded')
  location = '$.input.limitations'
  const scalar = await call('rh_mission', 'bad-type', args)
  assert.deepEqual(JSON.parse(scalar.contentItems[0]!.text).correction.field_constraints, [{ type: 'array' }])
  location = '$.input.private'
  const hidden = await call('rh_mission', 'unknown-field', args)
  assert.doesNotMatch(hidden.contentItems[0]!.text, /private/)
  assert.equal(JSON.parse(hidden.contentItems[0]!.text).correction.enclosing_location, '$.input')

  const material = { id: 'evidence:rank-calculation', why: 'It certifies the lower bound.' }
  const note = { operation: 'record_context', input: { material: [{ ...material, revision: 1 }] } }
  const issue = { code: 'mission_operation_request_invalid', dispatch_state: 'not_started',
    location: '$.input.material[0].revision', message: 'private raw owner message' }
  const command = { action: 'execute_participant_semantic_operation' }
  const shapeFailure = new MissionBridgeError('private owner details', 1, [issue], null, undefined, command)
  let failure = shapeFailure
  h.bridge.executeParticipantSemanticOperation = async () => { throw failure }
  const rejected = await call('rh_mission', 'invalid-context', note)
  const body = JSON.parse(rejected.contentItems[0]!.text)
  assert.equal(rejected.success, false)
  assert.equal(body.status, 'rejected')
  assert.deepEqual(body.error, { code: 'mission_operation_request_invalid', outcome: 'not_executed' })
  assert.equal(body.correction.enclosing_location, '$.input.material[0]')
  assert.deepEqual(body.correction.allowed_fields, ['id', 'why'])
  assert.equal(body.owner_read, undefined)
  assert.doesNotMatch(rejected.contentItems[0]!.text, /private/)
  assert.deepEqual(await call('rh_mission', 'invalid-context', note), rejected)

  for (const [name, uncertain] of [
    ['interrupted', new MissionBridgeError('signal', null, [issue], 'SIGTERM', undefined, command)],
    ['mixed', new MissionBridgeError('mixed results', 1, [issue, { code: 'another_error' }], null, undefined, command)],
    ['other-action', new MissionBridgeError('another action', 1, [issue], null, undefined, { action: 'read_organization' })],
    ['missing-response', new MissionBridgeError('missing owner reply', 1, [], null, undefined, command)],
  ] as const) {
    failure = uncertain
    const ambiguous = JSON.parse((await call('rh_mission', name, note)).contentItems[0]!.text)
    assert.equal(ambiguous.status, 'not_confirmed', name)
    assert.equal(ambiguous.error.outcome, 'unresolved', name)
    assert.equal(ambiguous.owner_read.arguments.input.operation_id, ambiguous.operation_id, name)
  }
  h.bridge.executeParticipantSemanticOperation = originalSemantic
  assert.equal((await call('rh_mission', 'corrected-context', { ...note, input: { material: [material] } })).success, true)
})

test('message selectors deliver one real correspondence and classify mode reads without mutating receipts', async t => {
  const h = await harness()
  let authorizations = 0
  const owner = new ParticipantCommunications(path.join(h.directory, 'test-communications'), {
    authorize: async () => { authorizations++ }, resolve: async () => null,
    present: async () => { throw new Error('No present recipient') },
    reconcile: async () => { throw new Error('No pending delivery') },
  })
  let ownerCalls = 0
  const host = h.createHost(undefined, undefined, async (request, caller) => {
    ownerCalls++
    const input = request as JsonObject
    if (input.mode !== undefined || input.operation === 'usage') throw new Error('test usage failure')
    const result = await owner.execute(input, caller)
    if (input.operation_id === 'lost-notice' && result.replay === false) throw new Error('lost reply after saving')
    return result
  })
  const controller = new AbortController()
  await h.add('root', 'mission.role1', 'role1')
  const running = host.run(controller.signal)
  t.after(async () => { controller.abort(); await running; await host.close(); await h.cleanup() })
  await h.waitFor(() => host.lookupExecution('root')?.phase === 'running')
  const context = { signal: controller.signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
    depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  const callback = h.callbacks.get('root')!
  const call = async (callId: string, args: JsonObject) => {
    const result = await callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId,
      tool: 'rh_mission_message', namespace: null, arguments: args }, context)
    return JSON.parse(result.contentItems[0]!.text)
  }
  const message = { operation_id: 'original-note', target: { kind: 'responsibility', id: 'mission.role1' }, body: 'The bound is uniform.', references: [] }
  const malformed = { operation: 'send', ...message, attention: 'next_input', requested_attention: 'normal' }
  const rejected = await call('conflicting-attention', malformed)
  assert.deepEqual(rejected.error, { code: 'participant_message_send_invalid', outcome: 'not_executed' })
  assert.match(rejected.correction.message, /must agree/)
  assert.equal(authorizations, 0)
  const original = await callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'read-original-refusal',
    namespace: null, ...rejected.owner_read }, context)
  const stored = JSON.parse(original.contentItems[0]!.text)
  assert.deepEqual(stored.original_response, rejected)
  assert.deepEqual(stored.original_request.arguments, malformed)
  // The delivered attention spelling and normal send spelling represent the same immutable message.
  const first = await call('send-with-operation', { operation: 'send', ...message, requested_attention: 'normal' })
  assert.equal(first.replay, false)
  assert.equal(first.communication.attention, 'normal')
  const replay = await call('send-with-mode', { mode: 'send', ...message, attention: 'normal' })
  assert.equal(replay.replay, true)
  assert.equal(first.communication.message_id, replay.communication.message_id)
  const equal = await call('same-attention-two-keys', { operation: 'send', ...message, attention: 'normal', requested_attention: 'normal' })
  assert.equal(equal.communication.message_id, first.communication.message_id)
  assert.equal(equal.replay, true)
  for (const operation of ['usage', 'read', 'list']) {
    const failed = await call('mode-' + operation, { mode: operation })
    assert.equal(failed.status, 'read_failed')
    assert.equal(failed.owner_read, undefined)
  }
  const lost = { ...message, operation_id: 'lost-notice' }
  const uncertain = await call('lost-owner-reply', { mode: 'send', ...lost, requested_attention: 'normal' })
  assert.equal(uncertain.status, 'not_confirmed')
  assert.equal(uncertain.owner_read.tool, 'rh_mission_message')
  const recovered = await call('read-actual-correspondence', uncertain.owner_read.arguments)
  assert.equal(recovered.communication.operation_id, lost.operation_id)
  assert.equal(recovered.communication.body, lost.body)
  const recoveredReplay = await call('exact-replay', { operation: 'send', ...lost, attention: 'normal' })
  assert.equal(recoveredReplay.replay, true)
  assert.equal(recoveredReplay.communication.message_id, recovered.communication.message_id)
  const calls = ownerCalls
  const conflict = await call('conflicting-selectors', { operation: 'read', mode: 'send', ...message })
  assert.equal(conflict.status, 'rejected')
  assert.equal(ownerCalls, calls)
})

test('participant read failures retain safe owner codes without inventing a mutating receipt or leaking diagnostics', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('root')?.phase === 'running')
    const callback = h.callbacks.get('root')!
    const context = { signal: controller.signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const originalRead = h.bridge.readOrganization.bind(h.bridge)
    h.bridge.readOrganization = async (...args) => {
      if (args[0].mode === 'usage') throw new MissionBridgeError('private provider detail', 1,
        [{ code: 'mission_organization_permission_denied', message: 'private owner detail' },
          { code: 'private_unrecognized_code', location: '/private/path' }], null,
        { exitCode: 1, terminationSignal: null, stderrTail: 'private stderr', stderrTruncated: false, responseError: 'private response' })
      return originalRead(...args)
    }
    const response = await callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'denied-usage',
      tool: 'rh_mission', namespace: null, arguments: { operation: 'usage', input: {} } }, context)
    const encoded = response.contentItems[0]!.text
    const body = JSON.parse(encoded)
    assert.equal(response.success, false)
    assert.equal(body.status, 'read_failed')
    assert.deepEqual(body.error, { error_class: 'MissionBridgeError', outcome: 'unresolved', owner_codes: ['mission_organization_permission_denied'] })
    assert.equal(body.owner_read, undefined)
    assert.doesNotMatch(encoded, /private|not_confirmed|original_operation/)
    assert.equal(h.semanticCalls, 0)
    const malformed = await callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'bad-usage-shape',
      tool: 'rh_mission', namespace: null, arguments: { operation: 'usage', input: {}, authority: 'forged' } }, context)
    assert.equal(malformed.success, false)
    assert.equal(JSON.parse(malformed.contentItems[0]!.text).status, 'read_failed')
    const checkpoint = await callback.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'forbidden-checkpoint',
      tool: 'rh_mission', namespace: null, arguments: { operation: 'checkpoint', input: {} } }, context)
    assert.equal(checkpoint.success, false)
    assert.equal(JSON.parse(checkpoint.contentItems[0]!.text).error.code, 'mission_operation_not_allowed')
    assert.equal(h.semanticCalls, 0)
    controller.abort(); await running; running = null; await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})


test('research read failures show the selected public fields only for a rejected request shape', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  const enumItems = { type: 'array', items: { type: 'string', enum: ['internal', 'external'] } }
  h.config.researchReadRequestSchema = { oneOf: [
    { properties: { mode: { const: 'usage' }, topics: {} } },
    { properties: { mode: { const: 'retrieve' }, selection: { oneOf: [
      { properties: { mode: { const: 'discover' }, purpose: {}, query: {}, corpora: enumItems, source_ids: {} } },
      { properties: { mode: { const: 'history_inventory' }, source_families: {} } },
    ] } } },
  ] }
  await h.add('root', 'mission.role1', 'role1')
  const owner = h.host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
  const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null,
    executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
  let failure = new MissionBridgeError('private exception', 1, [])
  let calls = 0
  const cursor = h.store.snapshot().queryCursorKey
  const fullRoster = t.mock.method(h.store, 'snapshot')
  h.bridge.executeParticipantResearchRead = async (_request, _binding, _signal, query) => {
    assert.deepEqual(query, { cursor_mac_key: cursor })
    calls++
    throw failure
  }
  const read = async (selection: JsonObject) => {
    const result = await owner.tool('root', { threadId: 'thread-root', turnId: 'turn', callId: 'read-' + calls,
      tool: 'rh_mission_research_read', namespace: null, arguments: { mode: 'retrieve', selection } }, context)
    assert.equal(result.success, false)
    const body = JSON.parse(result.contentItems[0]!.text)
    assert.equal(body.status, 'read_failed')
    assert.equal(body.owner_read, undefined)
    assert.doesNotMatch(result.contentItems[0]!.text, /private|source_families/)
    return body
  }
  const selected = { mode: 'discover', purpose: 'private purpose', query: 'private query' }
  const rejected = (location: string) => ({ code: 'research_read_request_invalid', location, message: 'private message' })
  failure = new MissionBridgeError('private exception', 1, [rejected('$.selection.source_families')])
  const invalid = await read({ ...selected, source_families: ['private family'] })
  assert.deepEqual(invalid.error, { code: 'research_read_request_invalid' })
  assert.deepEqual(invalid.correction, { usage_call: { tool: 'rh_mission_research_read', arguments: { mode: 'usage' } },
    enclosing_location: '$.selection', mode: 'discover', allowed_fields: ['mode', 'purpose', 'query', 'corpora', 'source_ids'] })
  failure = new MissionBridgeError('private exception', 1, [rejected('$.selection.corpora[0]')])
  const invalidCorpus = await read({ ...selected, corpora: ['private corpus'] })
  assert.equal(invalidCorpus.correction.location, '$.selection.corpora[0]')
  assert.deepEqual(invalidCorpus.correction.field_constraints, [{ type: 'string', enum: ['internal', 'external'] }])
  for (const errors of [
    [{ code: 'mission_operation_unavailable', message: 'private detail' }],
    [{ code: 'mission_organization_permission_denied', message: 'private detail' }],
    [rejected('$.selection'), { code: 'private_unknown_failure' }],
  ]) {
    failure = new MissionBridgeError('private exception', 1, errors)
    const denied = await read(selected)
    assert.equal(denied.correction, undefined)
    assert.equal(denied.error.outcome, 'unresolved')
  }
  assert.equal(calls, 5)
  assert.equal(h.semanticCalls, 0)
  assert.equal(fullRoster.mock.callCount(), 0)
})

test('concurrent launch and recovery reserve one actual native materialization', async () => {
  const h = await harness()
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.host.initialize()
    const record = h.host.lookupExecution('root')!
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
    await Promise.all([privateHost.startExecution(record, true), privateHost.startExecution(record, true)])
    assert.equal(h.calls.filter(call => call.operation === 'activate' && call.execution === 'root').length, 1)
    await h.host.pause('operator_stop')
    await h.host.close()
  } finally { await h.cleanup() }
})

test('queued prepared-dispatch reconciliation preserves the actual materialized running execution', async () => {
  const deferred = () => {
    let resolve!: () => void
    const promise = new Promise<void>(accept => { resolve = accept })
    return { promise, resolve }
  }
  const firstDispatch = deferred(), secondAdmission = deferred()
  let admissionTail = Promise.resolve()
  let admissions = 0
  let secondFinished = false
  const h = await harness(<T>(action: () => Promise<T>): Promise<T> => {
    const ordinal = ++admissions
    const pending = admissionTail.then(async () => {
      if (ordinal === 2) await secondAdmission.promise
      try { return await action() }
      finally { if (ordinal === 2) secondFinished = true }
    })
    admissionTail = pending.then(() => undefined, () => undefined)
    return pending
  })
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    h.rows.set('responsibility:mission.role1', row('responsibility', 'mission.role1', {
      role: 'role1', parent_responsibility_id: null, lifecycle: 'active', current_holder_participant_id: 'participant-root',
      mandate: 'Retained actual dispatch fixture purpose',
    }))
    h.rows.set('participant:participant-root', row('participant', 'participant-root', {
      role: 'role1', status: 'active', responsibility_id: 'mission.role1', assignment_id: null,
    }))
    h.rows.set('launch:launch-root', row('launch', 'launch-root', {
      state: 'authorized', participant_id: 'participant-root', target_kind: 'responsibility', target_id: 'mission.role1',
    }))
    // Only the scientific request body is supplied by the fixture. The actual
    // run loop, persisted dispatch, admission, native binding and phase changes run.
    const requestFixture = h.host as unknown as { constructRequest(launch: Row, executionId: string, workspaceRoot: string): Promise<{
      request: ManagedParticipantRequest; role: 'role1'; responsibilityId: string; assignmentId: null; portions: []
    }> }
    requestFixture.constructRequest = async (_launch, executionId, workspaceRoot) => ({
      role: 'role1', responsibilityId: 'mission.role1', assignmentId: null, portions: [],
      request: { executionId, mode: 'goal', objective: 'Retained actual dispatch fixture purpose', developerInstructions: 'Fixture only',
        instructionHierarchy: participantInstructionLayout(h.config.repoRoot, 'role1').instructionHierarchy,
        dynamicTools: [], environments: [{ environmentId: 'local', cwd: workspaceRoot }] },
    })
    const originals = new Map<string, JsonObject>()
    let dispatchEffects = 0, dispatchOriginalReads = 0
    const readOrganization = h.bridge.readOrganization.bind(h.bridge)
    h.bridge.readOrganization = async (request, binding, signal) => {
      if (request.mode === 'original_operation' && h.host.executions().some(item => item.originalOperationId === request.id)) {
        dispatchOriginalReads++
        return originals.get(request.id!) ?? { state: 'not_recorded' }
      }
      return readOrganization(request, binding, signal)
    }
    const executeOrganization = h.bridge.executeOrganizationOperation.bind(h.bridge)
    h.bridge.executeOrganizationOperation = async (request, binding, hostAction, signal) => {
      if (request.operation !== 'authorize_dispatch') return executeOrganization(request, binding, hostAction, signal)
      dispatchEffects++
      await firstDispatch.promise
      const receipt = { result: { disposition: 'dispatch' }, changes: [] }
      originals.set(request.operation_id, { state: 'organization_operation_recorded',
        original_command_result: { result: { organization: receipt } } })
      return { status: 'completed', operation_id: request.operation_id, ...receipt }
    }
    running = h.host.run(controller.signal)
    void running.catch(() => undefined)
    await h.waitFor(() => admissions === 2)
    const prepared = h.host.executions()[0]!
    assert.equal(prepared.phase, 'dispatch_prepared')
    assert.equal(prepared.nativeThreadId, null)
    assert.equal(dispatchEffects, 1)
    firstDispatch.resolve()
    await h.waitFor(() => h.host.lookupExecution(prepared.executionId)?.phase === 'running')
    const materialized = h.host.lookupExecution(prepared.executionId)!
    assert.equal(secondFinished, false, 'the stale reconciliation is still queued behind its admission barrier')
    assert.equal(materialized.nativeThreadId, `thread-${prepared.executionId}`)
    assert.equal(materialized.nativeCustodyId, `custody-${prepared.executionId}`)
    secondAdmission.resolve()
    await h.waitFor(() => secondFinished)
    const settled = h.host.lookupExecution(prepared.executionId)!
    assert.equal(settled.phase, 'running', 'an older queued dispatch must not overwrite actual materialization')
    assert.equal(settled.nativeThreadId, materialized.nativeThreadId)
    assert.equal(settled.nativeCustodyId, materialized.nativeCustodyId)
    assert.equal(settled.originalOperationId, prepared.originalOperationId)
    assert.deepEqual(settled.dispatchRequest, prepared.dispatchRequest)
    assert.ok(originals.has(settled.originalOperationId), 'retain the same actual owner authorization receipt')
    assert.equal(dispatchOriginalReads, 1, 'a settled dispatch needs no new original-operation reconciliation')
    assert.equal(dispatchEffects, 1)
    assert.equal(h.calls.filter(call => call.operation === 'activate').length, 1)
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally {
    firstDispatch.resolve()
    secondAdmission.resolve()
    controller.abort()
    await running?.catch(() => undefined)
    await h.cleanup()
  }
})

async function directionScenario(completed: boolean, withHelper = false) {
  const h = await harness()
  const owner = h.host as unknown as {
    directions: ParticipantDirectionCustody
    pendingDirections: Map<string, ParticipantDirectionRecord>
    startExecution(execution: ParticipantExecutionRecord, recovery: boolean): Promise<void>
    recordNativeCompletion(execution: ParticipantExecutionRecord, actual: ManagedParticipantState): Promise<boolean>
    holdDirection(record: ParticipantDirectionRecord): Promise<void>
    applyDirection(record: ParticipantDirectionRecord): Promise<void>
    directionBlocks(execution: ParticipantExecutionRecord): boolean
    row(kind: string, id: string): Row
    constructRequest(launch: Row, executionId: string, workspaceRoot: string): Promise<{
      request: ManagedParticipantRequest; role: 'researcher'; responsibilityId: string; assignmentId: string; portions: []
    }>
  }
  await h.add('root', 'mission.role1', 'role1')
  await h.add('predecessor', 'investigation-A', 'researcher', 'assignment-A')
  await h.add('successor', 'investigation-A', 'researcher', 'assignment-A')
  const assignment = h.rows.get('assignment:assignment-A')!
  assignment.document.current_holder_participant_id = 'participant-predecessor'
  assignment.document.instructions = 'Exact continuing fixture purpose'
  h.rows.get('participant:participant-successor')!.document.status = 'preparing'
  h.rows.set('launch:launch-successor', row('launch', 'launch-successor', {
    state: 'authorized', participant_id: 'participant-successor', target_kind: 'assignment', target_id: 'assignment-A', purpose: 'succession',
  }))
  await h.store.update(state => {
    state.executions.successor = { ...state.executions.successor!, nativeThreadId: null, phase: 'dispatch_authorized', disposition: 'prepare' }
  })
  if (withHelper) {
    await h.add('helper', 'investigation-A', 'helper', 'assignment-H')
    h.rows.get('assignment:assignment-H')!.document.parent_assignment_id = 'assignment-A'
  }
  // Supply only the scientific snapshot construction. The actual direction,
  // authority refresh, materialization callback and admission fence run below.
  owner.constructRequest = async (_launch, executionId, workspaceRoot) => {
    const current = owner.row('assignment', 'assignment-A').document
    return { role: 'researcher', responsibilityId: 'investigation-A', assignmentId: 'assignment-A', portions: [],
      request: { ...h.host.lookupExecution(executionId)!.request, objective: String(current.instructions),
        initialContextText: JSON.stringify({ assignment: current }), environments: [{ environmentId: 'local', cwd: workspaceRoot }] } }
  }
  await h.host.initialize()
  await owner.startExecution(h.host.lookupExecution('predecessor')!, true)
  if (withHelper) await owner.startExecution(h.host.lookupExecution('helper')!, true)
  if (completed) {
    const native = h.live.get('predecessor')!
    h.live.set('predecessor', { ...native, goal: { ...native.goal!, status: 'complete' } })
    assert.equal(await owner.recordNativeCompletion(h.host.lookupExecution('predecessor')!, h.live.get('predecessor')!), true)
    assert.equal(h.host.lookupExecution('predecessor')!.phase, 'completed')
    assert.ok(h.host.boundaryForExecution('predecessor'), 'completion retains the actual boundary')
  }
  const request = { operation_id: 'original-assignment-revision', operation: 'revise_assignment', input: {
    assignment_id: 'assignment-A', expected_revision: assignment.revision, instructions: 'Revised purpose with its current qualifications',
  } }
  await owner.directions.admit(request, { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' })
  await owner.directions.planned(request.operation_id, { preflight: { affected_targets: [{ kind: 'assignment', id: 'assignment-A' }] },
    execution_ids: ['predecessor'] })
  const changed = { ...assignment, revision: 2, payload_digest: 'b'.repeat(64), document: { ...assignment.document, instructions: request.input.instructions } }
  h.rows.set('assignment:assignment-A', changed)
  const original = { status: 'completed', operation_id: request.operation_id, operation: request.operation, result: {}, changes: [changed] }
  const record = await owner.directions.committed(request.operation_id, original)
  owner.pendingDirections.set(record.operation_id, record)
  const pending = { execution_id: 'predecessor', state: 'pending', message_id: 'original-predecessor-notice', delivery_id: null, delivery: null }
  h.directionDeliveries.set('predecessor', pending)
  if (withHelper) h.directionDeliveries.set('helper', { execution_id: 'helper', state: 'pending', message_id: 'original-helper-notice', delivery: null })
  await owner.holdDirection(record)
  return { h, owner, record, original, pending, revisedPurpose: request.input.instructions }
}

test('completed predecessor direction settles truthfully and releases an authorized successor under the revised assignment', async () => {
  const { h, owner, record, original, pending, revisedPurpose } = await directionScenario(true)
  try {
    const oldRequest = structuredClone(h.host.lookupExecution('predecessor')!.request)
    assert.equal(owner.directionBlocks(h.host.lookupExecution('successor')!), true)
    await owner.startExecution(h.host.lookupExecution('successor')!, false)
    assert.equal(h.host.boundaryForExecution('successor'), null)
    const before = h.calls.length
    await owner.applyDirection(record)
    const settled = await owner.directions.read(record.operation_id)
    assert.equal(settled.state, 'applied')
    assert.deepEqual(settled.original_result, original)
    assert.deepEqual(settled.application!.deliveries, [pending])
    const completedDisposition = (settled.application!.dispositions as JsonObject[]).find(value => value.execution_id === 'predecessor')!
    assert.equal(completedDisposition.admission, 'completed_execution')
    assert.deepEqual(completedDisposition.arrival, pending)
    assert.deepEqual(h.directionDeliveries.get('predecessor'), pending, 'retain the undelivered notice without claiming acceptance')
    assert.equal(owner.directionBlocks(h.host.lookupExecution('successor')!), false)
    assert.equal((await owner.directions.pending()).length, 0)
    await owner.startExecution(h.host.lookupExecution('successor')!, false)
    assert.equal(h.host.lookupExecution('successor')!.phase, 'running')
    assert.equal(h.host.lookupExecution('successor')!.request.objective, revisedPurpose)
    assert.equal(JSON.parse(h.host.lookupExecution('successor')!.request.initialContextText!).assignment.instructions, revisedPurpose)
    assert.equal(h.live.get('successor')!.goal!.objective, revisedPurpose)
    assert.equal(h.host.lookupExecution('predecessor')!.phase, 'completed')
    assert.deepEqual(h.host.lookupExecution('predecessor')!.request, oldRequest)
    assert.equal(h.calls.slice(before).some(call => call.execution === 'predecessor'), false, 'no old native release, restart or new scientific effect')
    assert.equal(h.calls.filter(call => call.operation === 'revise_assignment').length, 0, 'reconcile the original committed direction without replay')
    assert.equal(h.rows.get('assignment:assignment-A')!.document.lifecycle, 'active')
    assert.equal(h.rows.get('assignment:assignment-A')!.document.current_holder_participant_id, 'participant-predecessor')
  } finally { await h.host.pause('operator_stop', 'direction-test-complete'); await h.host.close(); await h.cleanup() }
})

test('running participant direction keeps the successor fenced until actual accepted delivery', async () => {
  const { h, owner, record, pending } = await directionScenario(false)
  try {
    await owner.applyDirection(record)
    assert.equal((await owner.directions.read(record.operation_id)).state, 'committed')
    assert.equal(owner.directionBlocks(h.host.lookupExecution('successor')!), true)
    assert.equal(h.live.get('predecessor')!.control!.held, true)
    await owner.startExecution(h.host.lookupExecution('successor')!, false)
    assert.equal(h.host.boundaryForExecution('successor'), null)
    assert.equal(h.calls.some(call => call.operation === 'release-native'), false)
    h.directionDeliveries.set('predecessor', { ...pending, state: 'accepted', delivery_id: 'actual-predecessor-arrival' })
    await owner.applyDirection(record)
    assert.equal((await owner.directions.read(record.operation_id)).state, 'applied')
    assert.equal(owner.directionBlocks(h.host.lookupExecution('successor')!), false)
    assert.equal(h.live.get('predecessor')!.control!.held, false)
    assert.equal(h.host.lookupExecution('predecessor')!.phase, 'running')
  } finally { await h.host.pause('operator_stop', 'direction-test-complete'); await h.host.close(); await h.cleanup() }
})

test('completed predecessor does not bypass its active helper pending direction or uncertain native state', async () => {
  const { h, owner, record, pending } = await directionScenario(true, true)
  try {
    await owner.applyDirection(record)
    assert.equal((await owner.directions.read(record.operation_id)).state, 'committed')
    assert.equal(owner.directionBlocks(h.host.lookupExecution('successor')!), true)
    assert.equal(h.live.get('helper')!.control!.held, true)
    assert.equal(h.calls.some(call => call.operation === 'release-native'), false)
    h.directionDeliveries.set('helper', { ...h.directionDeliveries.get('helper')!, state: 'accepted', delivery_id: 'actual-helper-arrival' })
    h.live.set('helper', { ...h.live.get('helper')!, freshness: 'partial' })
    await owner.applyDirection(record)
    assert.equal((await owner.directions.read(record.operation_id)).state, 'committed')
    assert.equal(owner.directionBlocks(h.host.lookupExecution('successor')!), true)
    h.live.set('helper', { ...h.live.get('helper')!, freshness: 'fresh' })
    await owner.applyDirection(record)
    assert.equal((await owner.directions.read(record.operation_id)).state, 'applied')
    assert.equal(owner.directionBlocks(h.host.lookupExecution('successor')!), false)
    assert.equal(h.live.get('helper')!.control!.held, false)
    assert.deepEqual(h.directionDeliveries.get('predecessor'), pending)
    assert.equal(h.calls.some(call => call.operation === 'release-native' && call.execution === 'predecessor'), false)
    assert.equal(h.host.lookupExecution('helper')!.phase, 'running')
  } finally { await h.host.pause('operator_stop', 'direction-test-complete'); await h.host.close(); await h.cleanup() }
})

test('an ancestor assignment suspension reaches an independently hosted helper', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('researcher', 'investigation-A', 'researcher', 'assignment-A')
    await h.add('helper', 'investigation-A', 'helper', 'assignment-H')
    h.rows.get('assignment:assignment-H')!.document.parent_assignment_id = 'assignment-A'
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('helper')?.phase === 'running')
    const parent = h.rows.get('assignment:assignment-A')!
    parent.revision++
    parent.document.lifecycle = 'suspended'
    await h.host.freshOrganization({ mode: 'read', kind: 'assignment', id: 'assignment-A' })
    await h.waitFor(() => h.host.lookupExecution('helper')?.phase === 'suspended')
    assert.equal(h.host.lookupExecution('helper')!.disposition, 'suspend')
    assert.equal(h.host.lookupExecution('root')!.phase, 'running')
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})

test('overlapping stop reports share admitted Core writes and cannot revive a later suspended execution', async () => {
  let control!: ParticipantControl
  let blocked = false
  const h = await harness(action => control.admit(action), action => control.settle(action), () => blocked)
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  let releaseWrite!: () => void
  const finishWrite = new Promise<void>(resolve => { releaseWrite = resolve })
  let writeEntered = false, writerActive = false
  const reports: string[] = []
  control = new ParticipantControl({ directory: path.join(h.directory, 'control'),
    binding: { mission_id: 'mission', release_sha: 'a'.repeat(40), workspace_root: h.directory }, accountBinding: 'fixture-account',
    owners: { stop: async () => ({ state: 'completed', result: {} }), prepareResume: async () => ({ ready: true, result: {} }),
      prepareRecoverySource: async () => ({ state: 'completed', result: {} }), reconcileOperation: async () => ({ state: 'unknown', result: {} }),
      readCapacity: async () => { throw new Error('capacity is outside this fixture') },
      readAllowance: async () => { throw new Error('allowance is outside this fixture') } } })
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('executive', 'investigation-A', 'executive')
    running = h.host.run(controller.signal)
    void running.catch(() => undefined)
    await h.waitFor(() => h.host.executions().every(item => item.phase === 'running'))
    const oldRunning = h.host.lookupExecution('root')!
    const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
    h.bridge.executeOrganizationOperation = async (request, binding, hostAction, signal) => {
      assert.equal(writerActive, false, 'an internal report must not collide with another Core write')
      writerActive = true
      try {
        await new Promise(resolve => setImmediate(resolve))
        const result = await execute(request, binding, hostAction, signal)
        if (request.operation === 'report_execution') reports.push(String(request.input.execution_id))
        return result
      } finally { writerActive = false }
    }
    h.bridge.executeParticipantSemanticOperation = async () => {
      assert.equal(writerActive, false)
      writerActive = true; writeEntered = true
      try { await finishWrite; return { status: 'completed', error: null, result: { saved: true } } }
      finally { writerActive = false }
    }
    const context = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as GoalEpochOperationContext
    const save = h.callbacks.get('root')!.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'write-crossing-stop', tool: 'rh_mission', namespace: null,
      arguments: { operation: 'record_context', input: { fixture: 'already admitted write' } } }, context)
    await h.waitFor(() => writeEntered)
    blocked = true
    const firstPause = h.host.pause('operator_stop', 'same-stop')
    const secondPause = h.host.pause('operator_stop', 'same-stop')
    h.host.wake()
    await h.waitFor(() => h.host.executions().every(item => item.phase === 'suspended'))
    await h.host.freshOrganization({ mode: 'read', kind: 'participant', id: 'participant-root' })
    assert.deepEqual(reports, [], 'read access and native parking do not bypass the pending Core write')
    releaseWrite()
    assert.equal((await save).success, true)
    assert.equal((await firstPause).status, 'stopped')
    assert.equal((await secondPause).status, 'stopped')
    assert.deepEqual([...reports].sort(), ['executive', 'root'], 'each actual settled state is reported once across callers')
    const privateHost = h.host as unknown as { reportExecution(record: ParticipantExecutionRecord, state: 'running'): Promise<void> }
    await privateHost.reportExecution(oldRunning, 'running')
    assert.deepEqual([...reports].sort(), ['executive', 'root'])
    assert.equal(h.rows.get('participant:participant-root')!.document.execution_state, 'suspended')
    controller.abort()
    await running; running = null
    await h.host.close()
  } finally {
    releaseWrite(); blocked = true; controller.abort()
    await running?.catch(() => undefined)
    await control.close()
    await h.cleanup()
  }
})

test('a missing stop-report reply recovers its original report without repeating the effect', async () => {
  let tail = Promise.resolve()
  const serialize = <T>(action: () => Promise<T>): Promise<T> => {
    const pending = tail.then(action)
    tail = pending.then(() => undefined, () => undefined)
    return pending
  }
  const h = await harness(serialize, serialize)
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.host.initialize()
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
    await privateHost.startExecution(h.host.lookupExecution('root')!, true)
    const originals = new Map<string, JsonObject>()
    const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
    const read = h.bridge.readOrganization.bind(h.bridge)
    let effects = 0
    h.bridge.executeOrganizationOperation = async (request, binding, hostAction, signal) => {
      const response = await execute(request, binding, hostAction, signal)
      if (request.operation === 'report_execution' && request.input.execution_state === 'suspended') {
        effects++
        originals.set(request.operation_id, { state: 'organization_operation_recorded', original_command_result: {
          result: { organization: { result: response.result, changes: response.changes } },
        } })
        const error = new Error(`PRIVATE_LOST_REPLY\n    at PRIVATE_FAKE (${new URL('./participant-host.js', import.meta.url).href}:999999:99999)`)
        error.name = 'PRIVATE_PROVIDER_CLASS'
        throw error
      }
      return response
    }
    h.bridge.readOrganization = async (request, binding, signal) => {
      if (request.mode === 'original_operation' && originals.has(request.id!)) return originals.get(request.id!)!
      return read(request, binding, signal)
    }
    await assert.rejects(h.host.pause('operator_stop', 'original-stop'), error => {
      const detail = h.host.describeFailure(error)
      assert.equal(detail.execution_id, 'root')
      assert.equal(detail.phase, 'suspended')
      assert.equal(detail.site, 'report_suspended')
      assert.equal(detail.error_class, 'Error')
      // The mocked reply can have only the test frame across the serialized
      // Promise boundary. The original participant and site remain available.
      const locations = (detail.source_locations ?? []) as JsonObject[]
      assert.ok(locations.length <= 3)
      assert.ok(locations.every(row => Object.keys(row).sort().join(',') === 'column,line,module' && row.module === 'participant-host'))
      assert.doesNotMatch(JSON.stringify(detail), /PRIVATE_|999999|file:\/\//)
      return true
    })
    assert.equal(effects, 1)
    assert.equal((await h.host.pause('operator_stop', 'original-stop')).status, 'stopped')
    assert.equal(effects, 1)
    assert.equal(originals.size, 1)
    assert.equal(h.rows.get('participant:participant-root')!.document.execution_state, 'suspended')
    await h.host.close()
  } finally { await h.cleanup() }
})

const executionPollUnavailable = [{ code: 'mission_operation_unavailable', message: 'private owner detail' }]
const executionPollCommand = { action: 'read_organization', mode: 'mission_execution',
  owner_failure_diagnostic: { stage: 'owner_open', sqlite_errorcode: 5, sqlite_errorname: 'SQLITE_BUSY' } } as const

test('a busy running report lookup keeps the confirmed native Goal and reconciles its original report on the ordinary poll', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('worker', 'mission.role1', 'researcher', 'assignment')
  const participant = 'participant:participant-worker'
  h.rows.get(participant)!.document.execution_state = 'suspended'
  await h.host.initialize()
  const reportReads: string[] = []
  const reports: string[] = []
  let busy = true
  const read = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (...args) => {
    const request = args[0]
    if (request.mode === 'original_operation' && h.host.lookupExecution('worker')!.phase === 'running') {
      reportReads.push(request.id!)
      if (busy) throw new MissionBridgeError('busy', 1, executionPollUnavailable, null, undefined, {
        action: 'read_organization', mode: 'original_operation',
        owner_failure_diagnostic: { stage: 'owner_open', sqlite_errorcode: 261, sqlite_errorname: 'SQLITE_BUSY_RECOVERY' },
      })
    }
    return read(...args)
  }
  const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
  h.bridge.executeOrganizationOperation = async (...args) => {
    if (args[0].operation === 'report_execution' && args[0].input.execution_state === 'running') reports.push(args[0].operation_id)
    return execute(...args)
  }
  const controller = new AbortController()
  const running = h.host.run(controller.signal)
  try {
    await h.waitFor(() => reportReads.length >= 2)
    assert.equal(h.host.lookupExecution('worker')!.phase, 'running')
    assert.equal(h.live.get('worker')!.goal?.status, 'active')
    assert.equal(h.rows.get(participant)!.document.execution_state, 'suspended')
    assert.equal(reports.length, 0)
    busy = false
    h.host.wake()
    await h.waitFor(() => h.rows.get(participant)!.document.execution_state === 'running')
    assert.deepEqual(reports, [reportReads[0]])
    assert.equal(new Set(reportReads).size, 1)
    assert.deepEqual(h.nativeRequests.map(value => value.operation), ['recover', 'resume'])
  } finally {
    controller.abort()
    await running
    await h.host.close()
  }
})

test('ordinary scheduling reports a closed unstarted turn once without reopening its native thread or changing its assignment', async t => {
  const h = await harness(async () => { throw new Error('research admission is held') }, async settle => settle(), () => true)
  t.after(() => h.cleanup())
  const id = 'interrupted-admitter', assignment = 'admit-existing-case', custodyId = 'original-custody'
  await h.add(id, 'mission.role1', 'admitter', assignment)
  await h.add('other-failure', 'mission.role1', 'researcher', 'other-assignment')
  const participant = h.rows.get(`participant:participant-${id}`)!
  participant.document.execution_state = 'suspended'
  await h.store.update(state => {
    const execution = state.executions[id]!
    execution.request = { ...execution.request, mode: 'turn', initialInput: { deliveryId: 'initial-admission', text: 'Evaluate this existing case.' } }
    execution.nativeCustodyId = custodyId
    execution.phase = 'suspending'
    state.executions['other-failure']!.phase = 'failed'
  })
  await h.host.initialize()
  // Exercise the scheduler from the stopped owner's published state. The
  // stopped-owner tests exercise validation of the original evidence on restart.
  const recovery = { operationId: 'stopped-original', requestDigest: 'a'.repeat(64), evidence: {
    handle: 'original-evidence', operationId: 'stopped-original:evidence', payloadSha256: 'b'.repeat(64), totalBytes: 100 } }
  await h.store.reconcileStoppedNativeCustody({ executionId: id, nativeThreadId: `thread-${id}`, custodyId, recovery, unstartedTurn: true,
    closed: { executionId: id, nativeThreadId: `thread-${id}`, custodyId, closedAt: '2026-11-23T14:00:00Z', finalCommandSequence: 0, commands: [] } })
  const read = h.bridge.readOrganization.bind(h.bridge)
  let polls = 0
  h.bridge.readOrganization = async (...args) => {
    const value = await read(...args)
    if (args[0].mode === 'mission_execution' && ++polls === 4) return { ...value, effective: false }
    return value
  }
  assert.equal((await h.host.run()).status, 'mission_stopped')
  await h.host.close()
  assert.deepEqual(h.calls.filter(call => call.operation === 'report_execution'), [{ operation: 'report_execution', execution: id }])
  assert.equal(h.rows.get(`participant:participant-${id}`)!.document.execution_state, 'failed')
  assert.equal(h.rows.get(`assignment:${assignment}`)!.document.current_holder_participant_id, `participant-${id}`)
  assert.deepEqual(h.nativeRequests, [])
})

test('ordinary Mission scheduling recovers committed A1 progression with no finder or reviewer follow-up call', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.host.initialize()
  const read = h.bridge.readOrganization.bind(h.bridge)
  const active = await read({ mode: 'mission_execution' })
  const candidate_ref = { mission_id: 'mission', candidate_id: 'proof', revision: 1, digest_sha256: 'a'.repeat(64) }
  const opened = { candidate_ref, claim_disposition: 'proof', stage: 'awaiting_a1_review', review_disposition: null, assignments: [],
    stage_ref: { kind: 'candidate', identity: 'proof', revision: 1, payload_sha256: candidate_ref.digest_sha256 } }
  const reviewed = { ...opened, stage: 'awaiting_admission_case',
    stage_ref: { kind: 'evidence', identity: 'triage', revision: 1, payload_sha256: 'b'.repeat(64) } }
  const received: string[] = []
  const owner = h.host as unknown as { requireTools(): ParticipantToolOwners }
  let release: (() => void) | undefined
  owner.requireTools().proofAttention = async notices => {
    if (!notices.length) return
    received.push(notices[0]!.body)
    if (received.length === 1) await new Promise<void>(resolve => { release = resolve })
  }
  let polls = 0
  h.bridge.readOrganization = async (...args) => {
    if (args[0].mode !== 'mission_execution') return read(...args)
    polls++
    if (polls === 1) {
      assert.equal(args[0].known_proof_progress, undefined)
      return { ...active, proof_progress_key: 'open', open_a1: [opened] }
    }
    if (polls === 2) {
      assert.equal(args[0].known_proof_progress, 'open')
      assert.ok(release, 'ordinary scheduling continued during the first presentation')
      release()
      return { ...active, proof_progress_key: 'open', open_a1: null }
    }
    if (polls === 3) return { ...active, proof_progress_key: 'ready', open_a1: [reviewed] }
    assert.equal(args[0].known_proof_progress, 'ready')
    return { ...active, effective: false }
  }
  await h.host.run()
  await h.host.close()
  assert.ok(received.some(body => body.includes('independent triage')))
  assert.ok(received.some(body => body.includes('Open the Admission Case')))
  assert.equal(h.nativeRequests.length, 0)
})

test('a busy Mission execution poll defers scheduling until a fresh read and honors the subsequent Mission fence', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.host.initialize()
  const trace: string[] = []
  const read = h.bridge.readOrganization.bind(h.bridge)
  const active = await read({ mode: 'mission_execution' })
  const fenced = { ...active, effective: false, lifecycle: 'fenced' }
  let polls = 0
  h.bridge.readOrganization = async (...args) => {
    if (args[0].mode !== 'mission_execution') return read(...args)
    polls++
    if (polls === 1) {
      trace.push('busy')
      setImmediate(() => trace.push('yielded'))
      throw new MissionBridgeError('unavailable', 1, executionPollUnavailable, null, undefined, executionPollCommand)
    }
    trace.push(polls === 2 ? 'active' : 'fenced')
    return polls === 2 ? active : fenced
  }
  const owner = h.host as unknown as { requireControl(): ParticipantOperationalControl }
  owner.requireControl().refreshCapacity = async () => { trace.push('schedule') }
  assert.deepEqual(await h.host.run(), { status: 'mission_stopped', owner: fenced })
  assert.deepEqual(trace, ['busy', 'yielded', 'active', 'schedule', 'fenced'])
  assert.equal(h.nativeRequests.length, 0)
  await h.host.close()
})

test('an operator stop during a busy Mission poll takes effect before another scheduling read', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.host.initialize()
  const controller = new AbortController()
  let polls = 0
  h.bridge.readOrganization = async () => {
    assert.equal(++polls, 1)
    setImmediate(() => controller.abort())
    throw new MissionBridgeError('unavailable', 1, executionPollUnavailable, null, undefined, executionPollCommand)
  }
  assert.deepEqual(await h.host.run(controller.signal), { status: 'operator_stopped' })
  assert.equal(polls, 1)
  assert.equal(h.nativeRequests.length, 0)
  await h.host.close()
})

test('an unclassified Mission poll error preserves the original failure without retrying', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.host.initialize()
  for (const error of [
    new MissionBridgeError('unavailable', 1, executionPollUnavailable),
    new MissionBridgeError('unavailable', 1, [{ code: 'workspace_error' }], null, undefined, executionPollCommand),
    new MissionBridgeError('unavailable', 1, [...executionPollUnavailable, { code: 'workspace_error' }], null, undefined, executionPollCommand),
    new MissionBridgeError('unavailable', null, executionPollUnavailable, 'SIGTERM', undefined, executionPollCommand),
    new MissionBridgeError('unavailable', 1, executionPollUnavailable, null, undefined, { ...executionPollCommand, mode: 'list' }),
  ]) {
    let calls = 0
    h.bridge.readOrganization = async () => { assert.equal(++calls, 1); throw error }
    await assert.rejects(h.host.run(), err => err === error)
    assert.equal(calls, 1)
  }
  assert.equal(h.nativeRequests.length, 0)
  await h.host.close()
})

test('a fault thrown by the installed Host projects its actual module and numeric position', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  assert.throws(() => h.host.nativeCodeModeCollections('missing-execution'), error => {
    const locations = h.host.describeFailure(error).source_locations as JsonObject[]
    assert.ok(locations.length >= 1 && locations.length <= 3)
    const first = locations[0]!
    assert.deepEqual(Object.keys(first).sort(), ['column', 'line', 'module'])
    assert.equal(first.module, 'participant-host')
    for (const coordinate of [first.line, first.column]) assert.ok(typeof coordinate === 'number' && coordinate > 0 && Number.isSafeInteger(coordinate))
    return true
  })
})

test('a successor receives the retained original response under fresh owner authorization', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: Promise<unknown> | null = null
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.add('successor', 'mission.role1', 'role1')
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('successor')?.phase === 'running')
    const context = (id: string) => ({ signal: new AbortController().signal, rootThreadId: `thread-${id}`, callerThreadId: `thread-${id}`,
      parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: id, mode: 'goal' }) as GoalEpochOperationContext
    const first = await h.callbacks.get('root')!.onDynamicToolCall({ threadId: 'thread-root', turnId: 'turn', callId: 'save', tool: 'rh_mission', namespace: null,
      arguments: { operation: 'record_context', input: { fixture: 'original saved response' } } }, context('root'))
    assert.equal(first.success, true)
    const operationId = (await import('node:crypto')).createHash('sha256').update(`root${String.fromCharCode(0)}save`).digest('hex')
    h.bridge.originalParticipantOperation = async () => ({ operation_id: operationId, state: 'effects_recorded', original_binding: {
      participant_id: 'participant-root', execution_id: 'root', native_thread_id: 'thread-root',
    } })
    const recovered = await h.callbacks.get('successor')!.onDynamicToolCall({ threadId: 'thread-successor', turnId: 'turn', callId: 'recover', tool: 'rh_mission_organization', namespace: null,
      arguments: { operation: 'original_operation', input: { operation_id: operationId } } }, context('successor'))
    assert.equal(recovered.success, true)
    assert.match(recovered.contentItems[0]!.text, /exact_host_retained_response/)
    assert.match(recovered.contentItems[0]!.text, /"saved":true/)
    assert.equal(h.semanticCalls, 1)
    controller.abort()
    await running
    running = null
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})


async function retainClosedSuspendedExecution(h: Awaited<ReturnType<typeof harness>>, id: string): Promise<ParticipantExecutionRecord> {
  await h.add(id, 'mission.role1', 'role1')
  await h.store.update(state => {
    const execution = state.executions[id]!
    const custodyId = 'closed-original-' + id
    const previous = nativeState(id, execution.request)
    const participant = { threadId: previous.threadId, executionId: id, mode: previous.mode,
      freshness: 'fresh', observedAt: previous.observedAt, readErrors: [], lifecycle: 'suspended',
      threadStatus: previous.threadStatus, activeTurnId: null, latestTurn: null, goalStatus: 'usageLimited',
      pendingOwnerOperations: 0, uncertainInputs: [], commands: [], commandCoverage: 'connection_lifetime',
      control: { ...previous.control!, custodyId, held: true } }
    execution.nativeCustodyId = custodyId
    execution.closedNativeCustodies = { [custodyId]: { custodyId, executionId: id,
      nativeThreadId: execution.nativeThreadId!, closedAt: '2026-10-29T00:01:00Z', finalCommandSequence: 0, commands: [] } }
    execution.lastNativeState = { state: 'parked', participant, calculations: { status: 'ready' },
      nativeOutputs: { status: 'ready' }, pause_operation_id: 'original-closed-pause' }
  })
  return structuredClone(h.store.snapshot().executions[id]!)
}

const incidentPause = 'feedface-f582-460a-a4c0-a470e95cf2a2'

test('current Mission mandate reaches the original closed Role1 Goal before its first resumed admission', async () => {
  const h = await harness()
  const controller = new AbortController()
  let running: ReturnType<ParticipantMissionHost['run']> | undefined
  try {
    const original = await retainClosedSuspendedExecution(h, 'root')
    const previous = original.request.objective
    const current = 'Direct research under the current owner-selected Mission purpose.'
    const key = 'responsibility:mission.role1'
    const before = h.rows.get(key)!
    const after = { ...before, revision: before.revision + 1, payload_digest: 'b'.repeat(64),
      document: { ...before.document, mandate: current } }
    const native = h.live.get('root')!
    h.live.set('root', { ...native, goal: { ...native.goal!, status: 'paused' } })
    const normalAdmission = h.bridge.admitParticipantRuntime.bind(h.bridge)
    h.bridge.admitParticipantRuntime = async () => ({ ...await normalAdmission(), role1_mandate_transition: {
      responsibility_id: 'mission.role1', original: previous, current,
      expected: { expected_revision: before.revision, expected_payload_digest: before.payload_digest } } })
    const execute = h.bridge.executeOrganizationOperation.bind(h.bridge)
    h.bridge.executeOrganizationOperation = async (request, ...args) => {
      if (request.operation !== 'reconcile_role1_mandate') return execute(request, ...args)
      assert.equal(args[1], true)
      h.rows.set(key, after)
      return { status: 'completed', operation_id: request.operation_id, result: {}, changes: [after] }
    }
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('root')?.phase === 'running')
    assert.deepEqual(h.nativeRequests.filter(call => call.request.executionId === 'root').map(call =>
      [call.operation, call.request.objective]), [['recover', current], ['resume', current]])
    assert.equal(h.live.get('root')!.goal!.objective, current)
    assert.equal(h.host.lookupExecution('root')!.nativeThreadId, original.nativeThreadId)
    assert.deepEqual(h.host.lookupExecution('root')!.dispatchRequest, original.dispatchRequest)
    assert.equal(h.calls.filter(call => call.operation === 'reconcile-stopped-original-goal').length, 1)
  } finally { controller.abort(); await running; await h.host.close(); await h.cleanup() }
})
const incidentCollectionKey = '90224276f4d2ca97e7cd5a0d9602e62173ced7177c8d4d45a46dd2e9a9f2a668'
const incidentPoll = 'e2a0b5cbdf02678754590cca32bfed5cb602062b5423d58cbc54c562f266a1a6'

/** The two retained operational envelopes from stop-status04. Scientific inputs
 * are fixture text; parked/uncertain/pending facts retain their actual shapes. */
async function retainColdHistoricalExecution(h: Awaited<ReturnType<typeof harness>>, kind: 'input' | 'output') {
  const input = kind === 'input'
  const id = input ? 'feedface-8c9a-42a6-b1dc-782dfcb0b137' : 'feedface-2e9e-4855-b1bf-ebdb583c39ee'
  const threadId = input ? 'feedface-f20f-704b-8f4e-edc225725627' : 'feedface-7e58-7af8-a847-ed1d2fc56dc6'
  const turnId = input ? 'feedface-9b19-7281-85e0-6f3d080a2e44' : 'feedface-cf10-790c-92f5-d79bb40f792a'
  const custodyId = input ? 'feedface-9551-4aed-b1e3-4dafa33b6686' : 'feedface-1428-4019-ab4b-825cbd7ea4ae'
  await h.add(id, 'mission.role1', 'researcher', 'fixture-assignment-' + kind)
  const commands = (input ? [
    ['exec-feedface-85e7-4c49-a9d7-e7e2461de026', '66450'],
    ['exec-feedface-ff7f-46fb-9d39-d09711c013ae', '29795'],
  ] : [['exec-feedface-513d-4836-a74f-08458a4ee104', '38401']]).map(([itemId, processId]) => ({
    itemId: itemId!, processId: processId!, turnId, status: 'completed' as const, exitCode: 0, descendantStatus: 'settled' as const,
  }))
  const uncertainInputs = input ? [
    '1dc2b8bdcbb792aeaa30adef911c9265bff56368a947f17daa30fb6d1d47a136',
    '714303c845c81f40c86f1516620d098569e70829771a49110e0521bafc9b835f',
  ] : []
  const head: ParticipantCodeModeCollection = { custodyId, turnId, callId: 'call_cace63ee502e43f0b4d85df6f2e06823', cellId: '18',
    ordinal: 0, pendingOperationId: incidentPoll, lastRetainedOperationId: null, collected: false }
  const participant = { activeTurnId: turnId, commandCoverage: 'connection_lifetime', commands,
    control: { activeInference: 0, activeOwnerOperations: 0, admittedToolCalls: [], admittedTools: 0, blockedTools: 1,
      commandSequence: commands.length, custodyId, executionId: id, held: true, unresolvedCodeModeExecutions: [], waitingInference: 1 },
    executionId: id, freshness: 'fresh', goalStatus: 'paused', latestTurn: { id: turnId, status: 'inProgress' },
    lifecycle: input ? 'parking' : 'suspended', mode: 'goal', observedAt: input ? '2026-11-03T00:19:03.316Z' : '2026-11-03T00:19:03.329Z',
    pendingOwnerOperations: 0, readErrors: [], threadId, threadStatus: { activeFlags: [], type: 'active' }, uncertainInputs }
  await h.store.update(state => {
    const execution = state.executions[id]!
    execution.phase = 'suspending'
    execution.nativeThreadId = threadId
    execution.nativeCustodyId = custodyId
    execution.nativeCodeModeCollections = input ? {} : { [incidentCollectionKey]: head }
    execution.lastNativeState = { calculations: { calculations: [], command_coverage: 'connection_lifetime',
      observed_at: input ? '2026-11-03T00:19:03.306Z' : '2026-11-03T00:19:03.311Z', status: 'ready', unregistered_pending_commands: [] },
    nativeOutputs: { execution_id: id, pending: input ? [] : [{ collection_key: incidentCollectionKey,
      operation_id: incidentPoll, reason: 'original_collection_outcome_unknown' }], receipts: [], status: input ? 'ready' : 'pending' },
    participant, pause_operation_id: incidentPause, state: input ? 'retained_execution' : 'parked' }
  })
  const original = structuredClone(h.store.snapshot().executions[id]!)
  const live = nativeState(id, original.request)
  h.live.set(id, { ...live, threadId, goal: { ...live.goal!, threadId, status: 'paused' },
    activeTurnId: turnId, latestTurn: { id: turnId, status: 'inProgress' } as ManagedParticipantState['latestTurn'],
    lifecycle: 'parking', control: { ...live.control!, held: true, blockedTools: 1, waitingInference: 1 } })
  return { original, commands, inputDeliveryIds: uncertainInputs, head: input ? null : head }
}

/** Seed the already-verified owner boundary, using real private result,
 * operation, communication and split-state stores. The stopped-owner suite
 * separately qualifies canonical/process proof construction. */
async function publishColdRecoveryFixture(h: Awaited<ReturnType<typeof harness>>,
  values: Array<Awaited<ReturnType<typeof retainColdHistoricalExecution>>>, completeMaster = true, misbindHeldSnapshot = false) {
  const results = new ParticipantResultCustody(path.join(h.directory, 'participant-results'))
  const operations = new ParticipantOperationCustody(path.join(h.directory, 'participant-operations'), results)
  const noEffects = async (): Promise<never> => { throw new Error('cold Host fixture cannot perform native or scientific work') }
  const communicationOwners: ParticipantCommunicationOwners = { authorize: noEffects, resolve: noEffects, present: noEffects, reconcile: noEffects }
  const communications = new ParticipantCommunications(path.join(h.directory, 'participant-communications'), communicationOwners)
  const records = new ParticipantRecordDirectory<ParticipantCommunication>(path.join(h.directory, 'participant-communications'), 'communication')
  const hash = (value: string) => createHash('sha256').update(value).digest('hex')
  const owner = (execution: ParticipantExecutionRecord) => ({ participantId: execution.participantId,
    executionId: execution.executionId, nativeThreadId: execution.nativeThreadId! })
  const anchor = owner(values[0]!.original)
  const evidenceRef = { path: path.join(h.directory, 'fixture-already-retained-evidence.json'), sha256: hash('fixture retained evidence') }
  const inputOriginals = new Map<string, Array<{ messageId: string; attempt: ParticipantCommunication['deliveries'][number] }>>()
  for (const value of values) {
    const retained: Array<{ messageId: string; attempt: ParticipantCommunication['deliveries'][number] }> = []
    for (const [index, deliveryId] of value.inputDeliveryIds.entries()) {
      const author = { owner: 'fixture-owner', operation_id: 'fixture-original-message-' + index }
      const messageId = participantDigest(author)
      const body = 'Fixture correction remains due; this is not scientific certification.'
      const target = { kind: 'participant' as const, id: value.original.participantId }
      const attention = 'next_input' as const
      const references: unknown[] = []
      const attempt: ParticipantCommunication['deliveries'][number] = { delivery_id: deliveryId,
        target: { ...owner(value.original), acceptsInput: true }, attempted_at: `2026-11-02T23:26:${index === 0 ? '00' : '32'}.000Z`,
        presentation: body, outcome: { state: 'uncertain', reason: 'presentation_reply_unavailable' } }
      const message: ParticipantCommunication = { schema_version: 1, message_id: messageId, operation_id: author.operation_id,
        body_digest: participantDigest({ author, target, body, attention, references }), author, target, body, attention, references,
        created_at: attempt.attempted_at, awaiting_current_recipient: true, deliveries: [attempt], attention_notes: [] }
      await records.save(messageId, message)
      retained.push({ messageId, attempt })
    }
    inputOriginals.set(value.original.executionId, retained)
    if (value.head) {
      await operations.begin(incidentPoll, owner(value.original), { tool: 'host_code_mode_collection',
        source: { kind: 'host_native_execution_observation', execution_id: value.original.executionId,
          native_thread_id: value.original.nativeThreadId, custody_id: value.original.nativeCustodyId },
        operation: { operationId: incidentPoll, action: 'poll', custodyId: value.head.custodyId,
          turnId: value.head.turnId, callId: value.head.callId, cellId: value.head.cellId } })
    }
  }
  const initialIndex = await h.store.readStoppedRecoveryState()
  const masterId = 'fixture-stopped-recovery'
  const originalPause = { operation_id: incidentPause, revision: 12, state_sha256: hash('fixture original pause state'), operation_sha256: hash('fixture original pause operation') }
  const pauseProof = { ...originalPause, state: 'pending' }
  const masterRequest = { schema_version: 'workstation_control.rh_stopped_participant_recovery_request.v1',
    operation_id: masterId, mission_id: 'mission', release_sha: 'a'.repeat(40), workspace_root: h.config.repoRoot,
    runtime_dir: h.directory, participant_index_sha256: initialIndex.participantIndexSha256, anchor_execution_id: anchor.executionId,
    original_pause: originalPause, evidence: { status: evidenceRef, processes_before: evidenceRef, processes_after: evidenceRef, observations: evidenceRef },
    input_reconciliations: values.flatMap(value => inputOriginals.get(value.original.executionId)!.map(({ messageId, attempt }, index) => ({
      executionId: value.original.executionId, messageId, deliveryId: attempt.delivery_id, attemptIndex: 0,
      expectedAttemptSha256: participantDigest(attempt), presentationSha256: hash(attempt.presentation!),
      rejection: { requestSequence: index === 0 ? 43406 : 43487, responseSequence: index === 0 ? 43407 : 43488, error: evidenceRef },
    }))), collection_reconciliations: values.flatMap(value => value.head ? [{ executionId: value.original.executionId,
      collectionKey: incidentCollectionKey, expectedHead: value.head, rejection: { requestSequence: 63266, responseSequence: 63267, error: evidenceRef }, terminal: evidenceRef }] : []) }
  const master = await operations.begin(masterId, anchor, masterRequest)
  const retained = new Map<string, ParticipantRecoveryReference>()
  for (const value of values) {
    const execution = value.original, caller = owner(execution), childId = masterId + ':execution:' + execution.executionId
    const childRequest = { schema_version: 'workstation_control.rh_stopped_participant_execution_request.v1', operation_id: childId,
      master_operation_id: masterId, master_request_digest: master.requestDigest, master_binding: anchor, mission_id: 'mission',
      execution_id: execution.executionId, native_thread_id: execution.nativeThreadId, native_custody_id: execution.nativeCustodyId,
      baseline: execution }
    const child = await operations.begin(childId, caller, childRequest)
    const closed: ParticipantClosedNativeCustody = { custodyId: execution.nativeCustodyId!, executionId: execution.executionId,
      nativeThreadId: execution.nativeThreadId!, closedAt: '2026-11-03T00:32:00.000Z', finalCommandSequence: value.commands.length,
      commands: value.commands }
    const inputs = inputOriginals.get(execution.executionId)!
    const terminalResultSha256 = hash('fixture exact canonical terminal response')
    const originalPoll = value.head ? await operations.read(incidentPoll, caller) : null
    const originals: JsonObject[] = [
      ...inputs.map(({ messageId, attempt }) => ({ kind: 'prepare_not_admitted', message_id: messageId, delivery_id: attempt.delivery_id,
        attempt_index: 0, attempt, negative: { fixture: 'exact PREPARE rejection was retained by the stopped owner' } })),
      ...(value.head ? [{ kind: 'collection_not_admitted_terminal_preserved', collection_key: incidentCollectionKey,
        original_operation: originalPoll, terminal: { terminal_output: { sha256: terminalResultSha256 } } }] : []),
      { kind: 'external_physical_closure', closed, held_native_snapshot: execution.lastNativeState!.participant,
        held_status_execution: { ...execution, ...(misbindHeldSnapshot ? { nativeThreadId: 'another-retained-native-thread' } : {}),
          requestBindingMetadata: participantRequestBindingMetadata(execution.request) },
        before: { fixture: 'held native identities' }, after: { fixture: 'exact process closure' } },
    ]
    const proof = await results.retain({ schema_version: 'workstation_control.rh_stopped_participant_recovery_evidence.v1',
      master_operation_id: masterId, master_request_digest: master.requestDigest, execution_id: execution.executionId,
      original_pause: pauseProof, originals }, caller, childId + ':evidence')
    const recovery: ParticipantRecoveryReference = { operationId: childId, requestDigest: child.requestDigest, evidence: proof }
    retained.set(execution.executionId, recovery)
    await h.store.markStoppedRecoveryPending(execution.executionId, recovery)
    for (const { messageId, attempt } of inputs) await communications.reconcileStoppedPreparation({ messageId,
      deliveryId: attempt.delivery_id, attemptIndex: 0, executionId: execution.executionId, nativeThreadId: execution.nativeThreadId!,
      expectedAttemptSha256: participantDigest(attempt), presentationSha256: hash(attempt.presentation!), recovery })
    if (value.head) await h.store.reconcileStoppedCollection({ executionId: execution.executionId, collectionKey: incidentCollectionKey,
      expectedHead: value.head, resolution: { kind: 'not_admitted_terminal_preserved', originalOperationId: incidentPoll, terminalResultSha256, recovery } })
    await h.store.reconcileStoppedNativeCustody({ executionId: execution.executionId, nativeThreadId: execution.nativeThreadId!,
      custodyId: execution.nativeCustodyId!, closed, recovery })
    await operations.complete(childId, caller, childRequest, { schema_version: 'workstation_control.rh_stopped_participant_execution_receipt.v1',
      operation_id: childId, request_digest: child.requestDigest, master_operation_id: masterId, master_request_digest: master.requestDigest,
      execution_id: execution.executionId, native_thread_id: execution.nativeThreadId, native_custody_id: execution.nativeCustodyId,
      recovery, closed, input_delivery_ids: value.inputDeliveryIds, collection_keys: value.head ? [incidentCollectionKey] : [], participant_quiescence: null })
    await h.store.clearStoppedRecoveryPending(execution.executionId, recovery)
  }
  const current = await h.store.readStoppedRecoveryState()
  const masterReceipt = { schema_version: 'workstation_control.rh_stopped_participant_recovery_receipt.v1', operation_id: masterId,
    mission_id: 'mission', release_sha: masterRequest.release_sha, workspace_root: h.config.repoRoot, runtime_dir: h.directory,
    request_digest: master.requestDigest, participant_quiescence: null, original_pause: pauseProof,
    initial_index_sha256: initialIndex.participantIndexSha256, resulting_index_sha256: current.participantIndexSha256,
    execution_ids: Object.keys(current.state.executions).sort(), recovered_execution_ids: values.map(value => value.original.executionId).sort() }
  if (completeMaster) await operations.complete(masterId, anchor, masterRequest, masterReceipt)
  return { operations, results, communications, records, references: retained, masterRequest, masterReceipt, anchor, inputOriginals,
    completeMaster: () => operations.complete(masterId, anchor, masterRequest, masterReceipt) }
}

test('an unfinished stopped-recovery publication prevents Host and native admission without rewriting historical uncertainty', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const input = await retainColdHistoricalExecution(h, 'input')
    const reference: ParticipantRecoveryReference = { operationId: 'unfinished-cold-recovery', requestDigest: 'a'.repeat(64),
      evidence: { handle: 'result.' + 'b'.repeat(64), operationId: 'unfinished-cold-recovery:evidence', payloadSha256: 'c'.repeat(64), totalBytes: 100 } }
    await h.store.markStoppedRecoveryPending(input.original.executionId, reference)
    let admissions = 0
    h.bridge.admitParticipantRuntime = async () => { admissions++; throw new Error('runtime admission must not happen') }
    await assert.rejects(h.host.initialize(), /stopped_recovery_application_pending/)
    assert.equal(admissions, 0)
    assert.deepEqual(h.calls, [])
    assert.deepEqual(h.store.snapshot().executions[input.original.executionId]!.lastNativeState, input.original.lastNativeState)
    assert.deepEqual(h.store.snapshot().executions[input.original.executionId]!.request, input.original.request)
    assert.deepEqual((await new ParticipantStateStore(h.store.filename, 'mission').load()).executions[input.original.executionId]!.pendingStoppedRecovery, reference)
  } finally { await h.cleanup() }
})

test('a stopped-recovery fence appearing after initialization still prevents a new native process', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const input = await retainColdHistoricalExecution(h, 'input')
    await h.host.initialize()
    const reference: ParticipantRecoveryReference = { operationId: 'later-cold-recovery', requestDigest: 'a'.repeat(64),
      evidence: { handle: 'result.' + 'b'.repeat(64), operationId: 'later-cold-recovery:evidence', payloadSha256: 'c'.repeat(64), totalBytes: 100 } }
    await h.store.markStoppedRecoveryPending(input.original.executionId, reference)
    const owner = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    await assert.rejects(owner.startExecution(input.original, true, true), /stopped_recovery_application_pending/)
    assert.deepEqual(h.calls, [])
    assert.equal(h.host.boundaryForExecution(input.original.executionId), null)
    assert.deepEqual(h.store.snapshot().executions[input.original.executionId]!.lastNativeState, input.original.lastNativeState)
  } finally { await h.cleanup() }
})

test('completed cold recovery retains historical input and output uncertainty until fresh held recovery and separate resume', async () => {
  let restricted = true
  const h = await harness(async callback => callback(), async callback => callback(), () => restricted)
  try {
    const inputs = await retainColdHistoricalExecution(h, 'input')
    const output = await retainColdHistoricalExecution(h, 'output')
    const values = [inputs, output]
    const evidence = await publishColdRecoveryFixture(h, values)
    const originalPoll = await evidence.operations.read(incidentPoll, { participantId: output.original.participantId,
      executionId: output.original.executionId, nativeThreadId: output.original.nativeThreadId! })
    assert.equal(originalPoll.state, 'pending')
    await h.host.initialize()
    assert.equal(h.calls.length, 0, 'initialization of complete cold custody does not start research')
    const owner = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
      resumeExistingExecution(record: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<void> }
    for (const value of values) {
      const id = value.original.executionId
      assert.deepEqual(h.host.lookupExecution(id)!.lastNativeState, value.original.lastNativeState,
        'external physical closure never substitutes a synthetic parked or ready snapshot')
      await owner.startExecution(h.host.lookupExecution(id)!, true, true)
      const execution = h.host.lookupExecution(id)!
      assert.equal(execution.nativeThreadId, value.original.nativeThreadId)
      assert.notEqual(execution.nativeCustodyId, value.original.nativeCustodyId, 'the fresh Session has distinct custody')
      assert.deepEqual(execution.request, value.original.request)
      assert.equal(execution.originalOperationId, value.original.originalOperationId)
      assert.equal(execution.phase, 'suspending')
      assert.equal(h.live.get(id)!.goal?.status, 'paused')
      assert.equal(h.live.get(id)!.control!.held, true)
      const restored = h.restoredCustodies.get(id)!
      assert.equal(restored.length, 1)
      assert.equal(restored[0]!.threadId, value.original.nativeThreadId)
      assert.equal(restored[0]!.priorCustodyId, value.original.nativeCustodyId)
      assert.deepEqual(restored[0]!.closed[0]!.commands, value.commands)
      await owner.resumeExistingExecution(execution, h.host.boundaryForExecution(id)!)
    }
    assert.equal(h.calls.some(call => ['activate', 'release-native'].includes(call.operation)), false)
    assert.equal((await h.host.pause('operator_stop', incidentPause)).status, 'stopped', 'the original pause is completed by its ordinary live owner')
    for (const value of values) {
      const reference = evidence.references.get(value.original.executionId)!
      const proof = await evidence.results.readComplete(reference.evidence.handle, { participantId: value.original.participantId,
        executionId: value.original.executionId, nativeThreadId: value.original.nativeThreadId! }, reference.evidence.payloadSha256)
      const closure = (proof.originals as JsonObject[]).find(original => original.kind === 'external_physical_closure')!
      assert.deepEqual(closure.held_native_snapshot, value.original.lastNativeState!.participant,
        'the retained original evidence survives later genuine readbacks')
    }
    const head = h.host.lookupExecution(output.original.executionId)!.nativeCodeModeCollections[incidentCollectionKey]!
    assert.equal(head.collected, false)
    assert.equal(head.pendingOperationId, incidentPoll)
    assert.equal(head.resolution?.kind, 'not_admitted_terminal_preserved')
    assert.deepEqual(await evidence.operations.read(incidentPoll, { participantId: output.original.participantId,
      executionId: output.original.executionId, nativeThreadId: output.original.nativeThreadId! }), originalPoll)
    assert.equal((await h.host.prepareResume()).status, 'ready')
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    restricted = false
    for (const value of values) await owner.resumeExistingExecution(h.host.lookupExecution(value.original.executionId)!,
      h.host.boundaryForExecution(value.original.executionId)!)
    assert.equal(h.calls.filter(call => call.operation === 'activate').length, 2)
    for (const value of values) assert.equal(h.host.lookupExecution(value.original.executionId)!.phase, 'running')
    restricted = true
    await h.host.pause('operator_stop', 'fixture-close-after-separate-resume')
    await h.host.close()
  } finally { await h.cleanup() }
})

test('cold closure preserves the exact 042 and 63c1 unfinished envelopes through a new preflight failure', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const values = [await retainColdHistoricalExecution(h, 'input'), await retainColdHistoricalExecution(h, 'output')]
    await publishColdRecoveryFixture(h, values)
    for (const value of values) h.nativeFaults.set(value.original.executionId, {
      beforeRecoveryBinding: new ManagedParticipantRecoveryPreflightError(new Error('fixture fresh Goal lookup unavailable')) })
    await h.host.initialize()
    const owner = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    for (const value of values) {
      await owner.startExecution(h.host.lookupExecution(value.original.executionId)!, true, true)
      const retained = h.host.lookupExecution(value.original.executionId)!
      assert.equal(retained.phase, 'suspended', 'physical closure does not depend on pretending the old pause finished')
      assert.equal(retained.nativeCustodyId, value.original.nativeCustodyId)
      assert.deepEqual(retained.lastNativeState, value.original.lastNativeState)
      assert.deepEqual(retained.request, value.original.request)
    }
    assert.equal(h.calls.some(call => ['activate', 'hold-native', 'park-native', 'bind_materialization'].includes(call.operation)), false)
    const paused = await h.host.pause('operator_stop', incidentPause)
    assert.equal(paused.status, 'stopped')
    const output = (paused.participants as JsonObject[]).find(value => value.execution_id === values[1]!.original.executionId)!
    assert.equal(output.native_output_settled, true)
    assert.equal(output.native_output_collected, false, 'separate preservation never becomes an old poll acknowledgement')
    assert.equal((await h.host.prepareResume()).status, 'pending', 'failed fresh preflight is still a visible recovery requirement')
    for (const value of values) assert.deepEqual(h.host.lookupExecution(value.original.executionId)!.lastNativeState, value.original.lastNativeState)
    await h.host.close()
  } finally { await h.cleanup() }
})

test('completed child closures cannot admit native recovery before the master result is durably complete', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const output = await retainColdHistoricalExecution(h, 'output')
    const proof = await publishColdRecoveryFixture(h, [output], false)
    let admissions = 0
    const admit = h.bridge.admitParticipantRuntime.bind(h.bridge)
    h.bridge.admitParticipantRuntime = async (...args) => { admissions++; return admit(...args) }
    await assert.rejects(h.host.initialize(), /stopped_recovery_master_receipt_incomplete/)
    assert.equal(admissions, 0)
    assert.deepEqual(h.calls, [])
    assert.deepEqual(h.host.lookupExecution(output.original.executionId)!.lastNativeState, output.original.lastNativeState)
    await proof.completeMaster()
    await h.host.initialize()
    assert.equal(admissions, 1)
    assert.deepEqual(h.calls, [])
  } finally { await h.cleanup() }
})

test('a completed recovery receipt with a forged held thread binding cannot admit the Host', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const output = await retainColdHistoricalExecution(h, 'output')
    await publishColdRecoveryFixture(h, [output], true, true)
    let admissions = 0
    h.bridge.admitParticipantRuntime = async () => { admissions++; throw new Error('forged custody cannot reach runtime admission') }
    await assert.rejects(h.host.initialize(), /stopped_recovery_participant_binding_changed/)
    assert.equal(admissions, 0)
    assert.deepEqual(h.calls, [])
    assert.deepEqual(h.host.lookupExecution(output.original.executionId)!.lastNativeState, output.original.lastNativeState)
  } finally { await h.cleanup() }
})

test('cold recovery derives current instructions while keeping the original request, proof and purpose', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const output = await retainColdHistoricalExecution(h, 'output')
    const previousRoot = path.join(h.directory, 'previous-release')
    await fs.promises.cp(h.config.repoRoot, previousRoot, { recursive: true })
    const originalScientificInstructions = output.original.request.developerInstructions
    const previousInstructions = resolveParticipantInstructions(previousRoot, output.original.role)
    const selectedInstructions = resolveParticipantInstructions(h.config.repoRoot, output.original.role)
    await h.store.update(state => { state.executions[output.original.executionId]!.request = {
      ...state.executions[output.original.executionId]!.request,
      developerInstructions: [...previousInstructions.roleInstructions, originalScientificInstructions].join('\n'),
      instructionHierarchy: previousInstructions.instructionHierarchy } })
    output.original = structuredClone(h.store.snapshot().executions[output.original.executionId]!)
    const proof = await publishColdRecoveryFixture(h, [output])
    await h.host.initialize()
    const owner = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    await owner.startExecution(h.host.lookupExecution(output.original.executionId)!, true, true)
    const retained = h.host.lookupExecution(output.original.executionId)!
    assert.equal(retained.failure, null)
    assert.deepEqual(retained.request, output.original.request)
    const effective = h.nativeRequests.find(row => row.operation === 'recover')!.request
    assert.deepEqual(effective.instructionHierarchy, selectedInstructions.instructionHierarchy)
    assert.match(effective.developerInstructions, /direct organic helpers at depth 1 only/)
    assert.equal(effective.objective, output.original.request.objective)
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    const reference = proof.references.get(output.original.executionId)!
    const original = await proof.operations.read(reference.operationId, { participantId: output.original.participantId,
      executionId: output.original.executionId, nativeThreadId: output.original.nativeThreadId! })
    assert.deepEqual((original.request as { baseline: ParticipantExecutionRecord }).baseline.request, output.original.request)
    await h.host.pause('operator_stop', incidentPause)
    await h.host.close()
  } finally { await h.cleanup() }
})

test('retained recovery preserves original request before native startup without rebuilding science', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    await retainClosedSuspendedExecution(h, 'root')
    const previousRoot = path.join(h.directory, 'previous-release')
    await fs.promises.cp(h.config.repoRoot, previousRoot, { recursive: true })
    const opening = planOpeningDelivery({ scientific_context: { treatments: [{
      text: 'Original unseen scientific portion'.padEnd(512 * 1024 + 1, '.'),
    }] } }, { fixture: 'Original private scientific opening; never reconstruct or reinject.' },
    h.host.lookupExecution('root')!.workspaceRoot)
    assert.ok(opening.portions.length > 0, 'Fixture must preserve actual privately paged opening portions')
    await h.store.update(state => {
      const retained = state.executions.root!
      retained.request = { ...retained.request,
        instructionHierarchy: participantInstructionLayout(previousRoot, 'role1').instructionHierarchy,
        initialContextText: opening.initialContextText,
        selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null } }
      retained.openingPortions = opening.portions.map(portion => ({ ...portion }))
    })
    const original = h.host.lookupExecution('root')!
    let persistedBeforeNativeStart = false
    h.nativeFaults.set('root', { beforeNativeStart: async () => {
      const disk = await new ParticipantStateStore(h.store.filename, 'mission').load()
      assert.deepEqual(disk.executions.root!.request, original.request)
      assert.deepEqual(disk.executions.root!.openingPortions, original.openingPortions)
      assert.deepEqual(disk.executions.root!.closedNativeCustodies, original.closedNativeCustodies)
      persistedBeforeNativeStart = true
    } })
    const privateHost = h.host as unknown as {
      startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
      constructRequest(): Promise<never>
    }
    privateHost.constructRequest = async () => { throw new Error('Recovery cannot rebuild the scientific opening') }
    await h.host.initialize()
    await privateHost.startExecution(original, true, true)
    assert.equal(persistedBeforeNativeStart, true)
    const retained = h.host.lookupExecution('root')!
    assert.equal(retained.failure, null, JSON.stringify(retained.failure))
    assert.equal(retained.nativeThreadId, original.nativeThreadId)
    assert.equal(retained.request.objective, original.request.objective)
    assert.equal(retained.request.initialContextText, original.request.initialContextText)
    assert.deepEqual(retained.request.selectedCapabilities, original.request.selectedCapabilities)
    assert.deepEqual(retained.openingPortions, original.openingPortions)
    assert.deepEqual(retained.closedNativeCustodies, original.closedNativeCustodies)
    assert.equal(h.calls.filter(call => call.operation === 'recover-native').length, 1)
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    assert.equal(retained.phase, 'suspending')
    assert.equal(h.live.get('root')!.control!.held, true)
    const status = await h.host.readStatus()
    const metadata = (status.executions as Array<JsonObject>)[0]!.requestBindingMetadata as JsonObject
    assert.deepEqual(metadata.instructionHierarchy, { ...retained.request.instructionHierarchy, instructionFileName: 'AGENTS.md' })
    assert.equal(JSON.stringify(metadata).includes('Original private scientific opening'), false)
    assert.equal(JSON.stringify(metadata).includes('Original unseen scientific portion'), false)
    assert.equal((await h.host.pause('operator_stop', 'release-rebind-fixture-close')).status, 'stopped')
    assert.equal(h.host.lookupExecution('root')!.phase, 'suspended')
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    await h.host.close()
  } finally { await h.cleanup() }
})

test('missing original instruction sources fail visibly before native startup and do not retry during pause', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    await retainClosedSuspendedExecution(h, 'root')
    const previousRoot = path.join(h.directory, 'previous-release')
    await fs.promises.cp(h.config.repoRoot, previousRoot, { recursive: true })
    const hierarchy = participantInstructionLayout(previousRoot, 'role1').instructionHierarchy
    await fs.promises.unlink(path.join(hierarchy.authorityRoot, 'AGENTS.md'))
    await h.store.update(state => { state.executions.root!.request = { ...state.executions.root!.request, instructionHierarchy: hierarchy } })
    const original = h.host.lookupExecution('root')!
    await h.host.initialize()
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    await privateHost.startExecution(original, true, true)
    assert.equal(h.calls.some(call => ['start-native', 'recover-native', 'activate', 'hold-native', 'park-native'].includes(call.operation)), false)
    assert.equal(h.calls.filter(call => call.operation === 'stop-native').length, 1)
    const retained = h.host.lookupExecution('root')!
    assert.equal(retained.failure?.stage, 'request_binding')
    assert.equal(retained.failure?.recovery_code, 'instruction_source_invalid')
    assert.equal(retained.failure?.native_submission_started, false)
    assert.equal(retained.failure?.recovery_required, true)
    assert.deepEqual(retained.request, original.request)
    assert.deepEqual(retained.closedNativeCustodies, original.closedNativeCustodies)
    assert.equal((await h.host.pause('operator_stop', 'incompatible-source-pause')).status, 'stopped')
    await privateHost.startExecution(retained, true, true)
    assert.equal(h.calls.filter(call => call.operation === 'stop-native').length, 1)
    assert.equal(h.calls.some(call => call.operation === 'start-native'), false)
    await h.host.close()
  } finally { await h.cleanup() }
})

test('failed preflight preserves exact parked custody despite a stale suspending phase and does not retry during pause', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true,
    (host, directory) => createParticipantCalculationStop(host, new ParticipantCalculations({
      missionId: 'mission', directory: path.join(directory, 'actual-calculations'),
      // The empty durable owner must be enumerated; no native owner may be used
      // after this preflight has physically closed its unbound boundary.
      owners: new Proxy({} as CalculationOwners, { get: () => () => { throw new Error('closed native owner must not be called') } }),
    })))
  try {
    await retainClosedSuspendedExecution(h, 'root')
    await h.store.update(state => { state.executions.root!.phase = 'suspending' })
    const original = structuredClone(h.store.snapshot().executions.root!)
    h.nativeFaults.set('root', { beforeRecoveryBinding: new ManagedParticipantRecoveryPreflightError(new Error('original Goal lookup unavailable')) })
    await h.host.initialize()
    const privateHost = h.host as unknown as {
      startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
      reconcileExecution(record: ParticipantExecutionRecord): Promise<void>
    }
    await privateHost.startExecution(original, true, true)
    assert.equal(h.calls.filter(call => call.operation === 'recover-native').length, 1)
    assert.equal(h.calls.filter(call => call.operation === 'stop-native').length, 1)
    assert.equal(h.calls.some(call => ['activate', 'hold-native', 'park-native', 'bind_materialization'].includes(call.operation)), false)
    const retained = h.host.lookupExecution('root')!
    assert.equal(retained.phase, 'suspended')
    assert.equal(retained.nativeThreadId, original.nativeThreadId)
    assert.equal(retained.nativeCustodyId, original.nativeCustodyId)
    assert.deepEqual(retained.request, original.request)
    assert.deepEqual(retained.closedNativeCustodies, original.closedNativeCustodies)
    assert.notEqual(retained.failure, null)
    assert.deepEqual(await h.host.prepareResume(), { status: 'pending', unresolved_execution_ids: ['root'] })

    assert.equal((await h.host.pause('operator_stop', 'repair-stop')).status, 'stopped')
    await privateHost.reconcileExecution(h.host.lookupExecution('root')!)
    await privateHost.startExecution(h.host.lookupExecution('root')!, true, true)
    assert.equal((await h.host.pause('operator_stop', 'repair-stop')).status, 'stopped')
    assert.equal(h.calls.filter(call => call.operation === 'recover-native').length, 1, 'pause and reconciliation cannot spin on the retained failed preflight')
    assert.equal(h.calls.some(call => call.operation === 'reconcile-input' && call.execution === 'root'), true)
    assert.equal(h.calls.some(call => call.operation === 'stop-calculations' && call.execution === 'root'), true)
    await h.host.close()
    assert.equal(h.calls.filter(call => call.operation === 'stop-native').length, 1)
    assert.deepEqual(h.host.lookupExecution('root')!.closedNativeCustodies, original.closedNativeCustodies)
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
  } finally { await h.cleanup() }
})

test('a closed Session without the original parked readback does not establish settled recovery', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    await retainClosedSuspendedExecution(h, 'root')
    await h.store.update(state => { state.executions.root!.lastNativeState = null })
    const original = structuredClone(h.store.snapshot().executions.root!)
    h.nativeFaults.set('root', { beforeRecoveryBinding: new ManagedParticipantRecoveryPreflightError(new Error('Goal lookup unavailable')) })
    await h.host.initialize()
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    await privateHost.startExecution(original, true, true)
    assert.equal(h.host.lookupExecution('root')!.phase, 'unknown')
    assert.equal((await h.host.pause('operator_stop', 'repair-stop')).status, 'pending')
    assert.equal((await h.host.prepareResume()).status, 'pending')
    assert.deepEqual(h.host.lookupExecution('root')!.closedNativeCustodies, original.closedNativeCustodies)
    assert.equal(h.calls.some(call => ['activate', 'hold-native', 'park-native', 'bind_materialization'].includes(call.operation)), false)
  } finally { await h.cleanup() }
})

test('a typed preflight failure without exact prior closed custody remains unresolved', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    await h.add('root', 'mission.role1', 'role1')
    const original = structuredClone(h.store.snapshot().executions.root!)
    h.nativeFaults.set('root', { beforeRecoveryBinding: new ManagedParticipantRecoveryPreflightError(new Error('Goal lookup unavailable')) })
    await h.host.initialize()
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    await privateHost.startExecution(original, true, true).catch(() => undefined)
    const retained = h.host.lookupExecution('root')!
    assert.equal(retained.phase, 'unknown')
    assert.equal(retained.nativeThreadId, original.nativeThreadId)
    assert.deepEqual(retained.closedNativeCustodies, {})
    assert.notEqual(retained.failure, null)
    assert.equal((await h.host.prepareResume()).status, 'pending')
    assert.equal(h.calls.some(call => ['activate', 'hold-native', 'park-native', 'bind_materialization'].includes(call.operation)), false)
  } finally { await h.cleanup() }
})

test('a failure after native recovery binds custody cannot use preflight-only cleanup', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const original = await retainClosedSuspendedExecution(h, 'root')
    const privateError = new Error('PRIVATE_NATIVE_REPLY')
    privateError.name = 'PRIVATE_NATIVE_CLASS'
    h.nativeFaults.set('root', { afterRecoveryBinding: privateError })
    await h.host.initialize()
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    await privateHost.startExecution(original, true, true).catch(() => undefined)
    const retained = h.host.lookupExecution('root')!
    assert.equal(retained.phase, 'unknown')
    assert.equal(retained.nativeCustodyId, 'custody-root')
    assert.equal(h.bound.has('root'), true)
    assert.equal(retained.failure?.site, 'recover_native_participant')
    assert.equal(retained.failure?.execution_id, 'root')
    assert.deepEqual(retained.failure, h.host.describeFailure(privateError))
    assert.doesNotMatch(JSON.stringify(retained.failure), /PRIVATE_/)
    assert.equal(h.calls.some(call => call.operation === 'stop-native' || call.operation === 'activate'), false)
    assert.deepEqual(retained.closedNativeCustodies, original.closedNativeCustodies)
    assert.equal((await h.host.prepareResume()).status, 'pending')
  } finally { await h.cleanup() }
})

test('failed cleanup of an unbound recovery cannot publish successful closure', async () => {
  const h = await harness(async callback => callback(), async callback => callback(), () => true)
  try {
    const original = await retainClosedSuspendedExecution(h, 'root')
    h.nativeFaults.set('root', {
      beforeRecoveryBinding: new ManagedParticipantRecoveryPreflightError(new Error('Goal preflight failed')),
      stop: new Error('native process close not established'),
    })
    await h.host.initialize()
    const privateHost = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void> }
    await privateHost.startExecution(original, true, true).catch(() => undefined)
    const retained = h.host.lookupExecution('root')!
    assert.equal(retained.phase, 'unknown')
    assert.notEqual(retained.failure, null)
    assert.equal(h.calls.filter(call => call.operation === 'stop-native').length, 1)
    assert.deepEqual(retained.closedNativeCustodies, original.closedNativeCustodies)
    assert.equal((await h.host.prepareResume()).status, 'pending')
    assert.equal(h.calls.some(call => call.operation === 'activate' || call.operation === 'park-native'), false)
  } finally { await h.cleanup() }
})


test('an incomplete stopping pass revisits the native family once on the next pass', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('active', 'mission.role1', 'role1')
  await h.add('cold', 'mission.role1', 'researcher', 'assignment-cold')
  await h.host.initialize()
  const owner = h.host as unknown as {
    startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void>
    requireControl(): ParticipantOperationalControl
  }
  await owner.startExecution(h.host.lookupExecution('active')!, true)
  const active = h.host.boundaryForExecution('active')!
  const park = active.parkManagedParticipant.bind(active)
  let parkCalls = 0
  active.parkManagedParticipant = async (thread, reason) => {
    parkCalls++
    if (parkCalls === 1) {
      const actual = h.live.get('active')!
      return { state: 'retained_execution', participant: { ...actual, lifecycle: 'parking',
        control: { ...actual.control!, activeInference: 1 } } }
    }
    return park(thread, reason)
  }
  let capacityChecks = 0
  owner.requireControl().refreshCapacity = async () => { capacityChecks++ }
  const outcomes: unknown[] = []
  const pause = h.host.pause.bind(h.host)
  h.host.pause = async (...args) => {
    const result = await pause(...args)
    outcomes.push(result.status)
    return result
  }
  const stopping = new AbortController()
  stopping.abort()
  assert.equal((await h.host.run(stopping.signal)).status, 'operator_stopped')
  assert.deepEqual(outcomes, ['pending', 'stopped'])
  assert.equal(capacityChecks, 1)
  assert.equal(h.calls.filter(call => call.operation === 'recover-native' && call.execution === 'cold').length, 1)
  assert.equal(h.calls.some(call => call.operation === 'activate' && call.execution === 'cold'), false)

  const checkedAtClose = new Set<string>()
  for (const id of ['active', 'cold']) {
    const boundary = h.host.boundaryForExecution(id)!
    const read = boundary.readManagedParticipantState.bind(boundary)
    boundary.readManagedParticipantState = async (...args) => {
      checkedAtClose.add(id)
      return read(...args)
    }
  }
  await h.host.close()
  assert.equal(parkCalls, outcomes.length)
  assert.deepEqual([...checkedAtClose].sort(), ['active', 'cold'])
  for (const id of checkedAtClose) {
    const retained = h.host.lookupExecution(id)!
    assert.equal(retained.phase, 'suspended')
    assert.equal(retained.closedNativeCustodies[retained.nativeCustodyId!]!.nativeThreadId, retained.nativeThreadId)
  }
})

test('stop during initial bounded binding defers the first turn and persists the exact unsubmitted assignment at close', async t => {
  let stopped = false
  const h = await harness(async callback => callback(), async callback => callback(), () => stopped)
  t.after(() => h.cleanup())
  const id = 'admitter'
  const initialInput = { deliveryId: 'initial-' + id, text: 'Check the inference in this assigned review.' }
  await h.add(id, 'mission.role1', 'admission_reviewer', 'assignment-admitter')
  await h.store.update(state => {
    const execution = state.executions[id]!
    execution.phase = 'dispatch_authorized'
    execution.nativeThreadId = null
    execution.request = { ...execution.request, mode: 'turn', initialInput }
  })
  await h.host.initialize()
  const apply = h.bridge.executeOrganizationOperation.bind(h.bridge)
  h.bridge.executeOrganizationOperation = async (...args) => {
    const result = await apply(...args)
    if (args[0].operation === 'bind_materialization') stopped = true
    return result
  }
  const owner = h.host as unknown as { startExecution(record: ParticipantExecutionRecord, recovery: boolean): Promise<void> }
  await owner.startExecution(h.host.lookupExecution(id)!, false)
  assert.equal(stopped, true)
  assert.equal(h.calls.filter(item => item.operation === 'defer-first-activation' && item.execution === id).length, 1)
  assert.equal(h.calls.some(item => item.operation === 'activate'), false)
  assert.equal((await h.host.pause('operator_stop', 'pause-during-first-binding')).status, 'stopped')
  const digest = createHash('sha256').update(JSON.stringify([initialInput.deliveryId, initialInput.text])).digest('hex')
  const held = h.store.snapshot().executions[id]!.lastNativeState!.participant as JsonObject
  assert.equal(held.unsubmittedInitialTurnSha256, digest)
  await h.host.close()

  const reopened = new ParticipantStateStore(path.join(h.directory, 'participants.json'), 'mission')
  await reopened.load()
  const execution = reopened.snapshot().executions[id]!
  const closed = execution.closedNativeCustodies[`custody-${id}`]!
  assert.equal(execution.phase, 'suspended')
  assert.equal(execution.nativeThreadId, `thread-${id}`)
  assert.equal(closed.nativeThreadId, execution.nativeThreadId)
  assert.equal(closed.finalCommandSequence, 0)
  assert.deepEqual(closed.commands, [])
  assert.equal(closed.unsubmittedInitialTurnSha256, digest)
})

test('pause parks a bound activation before awaiting its suppressed first turn', async () => {
  let paused = false
  const h = await harness(async callback => callback(), async callback => callback(), () => paused)
  let releaseFirstTurn!: () => void
  const firstTurn = new Promise<void>(resolve => { releaseFirstTurn = resolve })
  let starting: Promise<void> | null = null
  let pausing: Promise<JsonObject> | null = null
  const privateHost = h.host as unknown as {
    boundaryFactory: { create(workspace: string, callbacks: ParticipantBoundaryCallbacks): ParticipantNativeExecution }
    startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
  }
  const create = privateHost.boundaryFactory.create.bind(privateHost.boundaryFactory)
  privateHost.boundaryFactory.create = (workspace, callbacks) => {
    const native = create(workspace, callbacks)
    return { ...native,
      startManagedParticipant: async (request, signal) => {
        const identity = await native.startManagedParticipant(request, signal)
        // Actual boundary startup may await firstTurn or managed.inactive after
        // activation. This fixture suppresses firstTurn; only parking releases it.
        await firstTurn
        return identity
      },
      parkManagedParticipant: async (threadId, reason) => {
        const previous = h.live.get('root')!
        h.live.set('root', { ...previous, lifecycle: 'suspended',
          goal: previous.goal === null ? null : { ...previous.goal, status: 'paused' },
          control: { ...previous.control!, held: true } })
        const result = await native.parkManagedParticipant(threadId, reason)
        releaseFirstTurn()
        return result
      },
    }
  }
  try {
    await h.add('root', 'mission.role1', 'role1')
    await h.store.update(state => {
      const execution = state.executions.root!
      execution.phase = 'dispatch_authorized'
      execution.nativeThreadId = null
      execution.nativeCustodyId = null
    })
    h.rows.get('responsibility:mission.role1')!.document.mandate = h.store.snapshot().executions.root!.request.objective
    await h.host.initialize()
    starting = privateHost.startExecution(h.host.lookupExecution('root')!, false, false)
    void starting.catch(() => undefined)
    await h.waitFor(() => h.calls.some(call => call.operation === 'activate'))
    paused = true
    pausing = h.host.pause('operator_stop', 'pause-during-initial-activation')
    void pausing.catch(() => undefined)
    // With the regression, pause awaits startup and never reaches this park.
    await h.waitFor(() => h.calls.some(call => call.operation === 'park-native'))
    assert.equal((await pausing).status, 'stopped')
    await starting
    assert.equal(h.host.lookupExecution('root')!.phase, 'suspended')
    assert.equal(h.calls.filter(call => call.operation === 'activate').length, 1)
    await h.host.close()
  } finally {
    releaseFirstTurn()
    await starting?.catch(() => undefined)
    await pausing?.catch(() => undefined)
    await h.cleanup()
  }
})

test('pause waits for fresh recovery binding rather than using retained historical identities', async () => {
  let paused = false
  const h = await harness(async callback => callback(), async callback => callback(), () => paused)
  let releaseBinding!: () => void
  const binding = new Promise<void>(resolve => { releaseBinding = resolve })
  let enteredRecovery = false
  let starting: Promise<void> | null = null
  let pausing: Promise<JsonObject> | null = null
  const privateHost = h.host as unknown as {
    boundaryFactory: { create(workspace: string, callbacks: ParticipantBoundaryCallbacks): ParticipantNativeExecution }
    startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
  }
  const create = privateHost.boundaryFactory.create.bind(privateHost.boundaryFactory)
  privateHost.boundaryFactory.create = (workspace, callbacks) => {
    const native = create(workspace, callbacks)
    return { ...native, recoverManagedParticipant: async (threadId, request, signal) => {
      enteredRecovery = true
      await binding
      return native.recoverManagedParticipant(threadId, request, signal)
    } }
  }
  try {
    const original = await retainClosedSuspendedExecution(h, 'root')
    await h.host.initialize()
    starting = privateHost.startExecution(original, true, false)
    void starting.catch(() => undefined)
    await h.waitFor(() => enteredRecovery)
    paused = true
    pausing = h.host.pause('operator_stop', 'pause-during-recovery-preflight')
    void pausing.catch(() => undefined)
    await new Promise<void>(resolve => setImmediate(resolve))
    assert.equal(h.bound.has('root'), false)
    assert.equal(h.calls.some(call => ['hold-native', 'park-native'].includes(call.operation)), false)
    assert.equal(h.host.lookupExecution('root')!.nativeCustodyId, original.nativeCustodyId)
    releaseBinding()
    assert.equal((await pausing).status, 'stopped')
    await starting
    assert.equal(h.host.lookupExecution('root')!.nativeCustodyId, 'custody-root')
    assert.equal(h.calls.some(call => call.operation === 'park-native'), true)
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    await h.host.close()
  } finally {
    releaseBinding()
    await starting?.catch(() => undefined)
    await pausing?.catch(() => undefined)
    await h.cleanup()
  }
})


test('pause reconciles a recovery phase published after the participant was already parked', async () => {
  let paused = false
  const h = await harness(async callback => callback(), async callback => callback(), () => paused)
  let releaseRecovery!: () => void
  const recoveryReturn = new Promise<void>(resolve => { releaseRecovery = resolve })
  let recoveredBinding = false
  let starting: Promise<void> | null = null
  let pausing: Promise<JsonObject> | null = null
  const privateHost = h.host as unknown as {
    boundaryFactory: { create(workspace: string, callbacks: ParticipantBoundaryCallbacks): ParticipantNativeExecution }
    startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
  }
  const create = privateHost.boundaryFactory.create.bind(privateHost.boundaryFactory)
  privateHost.boundaryFactory.create = (workspace, callbacks) => {
    const native = create(workspace, callbacks)
    return { ...native, recoverManagedParticipant: async (threadId, request, signal) => {
      const recovered = await native.recoverManagedParticipant(threadId, request, signal)
      recoveredBinding = true
      // Materialization is complete, but the recovery operation's final reply
      // arrives only after pause has already recorded settled suspended custody.
      await recoveryReturn
      return recovered
    } }
  }
  try {
    const original = await retainClosedSuspendedExecution(h, 'root')
    await h.host.initialize()
    starting = privateHost.startExecution(original, true, false)
    void starting.catch(() => undefined)
    await h.waitFor(() => recoveredBinding)
    paused = true
    pausing = h.host.pause('operator_stop', 'pause-crossing-recovery-reply')
    void pausing.catch(() => undefined)
    await h.waitFor(() => h.calls.some(call => call.operation === 'park-native')
      && h.host.lookupExecution('root')!.phase === 'suspended')
    releaseRecovery()
    assert.equal((await pausing).status, 'stopped')
    await starting
    assert.equal(h.host.lookupExecution('root')!.phase, 'suspended')
    assert.equal(h.host.lookupExecution('root')!.nativeThreadId, original.nativeThreadId)
    assert.equal(h.host.lookupExecution('root')!.nativeCustodyId, 'custody-root')
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    assert.equal(h.calls.filter(call => call.operation === 'park-native').length, 2,
      'one final owner reconciliation is needed after the late startup phase')
    await h.host.close()
  } finally {
    releaseRecovery()
    await starting?.catch(() => undefined)
    await pausing?.catch(() => undefined)
    await h.cleanup()
  }
})


test('pause reconciles late materialization from an already-bound in-place resume', async () => {
  let paused = true
  const h = await harness(async callback => callback(), async callback => callback(), () => paused)
  let releaseRead!: () => void
  const nativeRead = new Promise<void>(resolve => { releaseRead = resolve })
  let delayNextRead = false
  let enteredRead = false
  let resuming: Promise<void> | null = null
  let pausing: Promise<JsonObject> | null = null
  const privateHost = h.host as unknown as {
    boundaryFactory: { create(workspace: string, callbacks: ParticipantBoundaryCallbacks): ParticipantNativeExecution }
    startExecution(record: ParticipantExecutionRecord, recovery: boolean, inert: boolean): Promise<void>
    resumeExistingExecution(record: ParticipantExecutionRecord, boundary: ParticipantNativeExecution): Promise<void>
  }
  const create = privateHost.boundaryFactory.create.bind(privateHost.boundaryFactory)
  privateHost.boundaryFactory.create = (workspace, callbacks) => {
    const native = create(workspace, callbacks)
    return { ...native, readManagedParticipantState: async (threadId, signal) => {
      if (delayNextRead) {
        delayNextRead = false
        enteredRead = true
        await nativeRead
      }
      return native.readManagedParticipantState(threadId, signal)
    } }
  }
  try {
    const original = await retainClosedSuspendedExecution(h, 'root')
    await h.host.initialize()
    await privateHost.startExecution(original, true, true)
    assert.equal((await h.host.pause('operator_stop', 'initial-held-recovery')).status, 'stopped')
    const priorParks = h.calls.filter(call => call.operation === 'park-native').length
    paused = false
    delayNextRead = true
    resuming = privateHost.resumeExistingExecution(h.host.lookupExecution('root')!, h.host.boundaryForExecution('root')!)
    void resuming.catch(() => undefined)
    await h.waitFor(() => enteredRead)
    paused = true
    pausing = h.host.pause('operator_stop', 'pause-crossing-in-place-resume')
    void pausing.catch(() => undefined)
    await h.waitFor(() => h.calls.filter(call => call.operation === 'park-native').length > priorParks
      && h.host.lookupExecution('root')!.phase === 'suspended')
    // The late callback first records materialization, then correctly rejects
    // activation under the new restriction. That phase still needs settlement.
    releaseRead()
    assert.equal((await pausing).status, 'stopped')
    await assert.rejects(resuming, /Participant materialized under a later execution restriction/)
    assert.equal(h.host.lookupExecution('root')!.phase, 'suspended')
    assert.equal(h.calls.some(call => call.operation === 'activate'), false)
    assert.equal(h.calls.filter(call => call.operation === 'park-native').length, priorParks + 2)
    await h.host.close()
  } finally {
    releaseRead()
    await resuming?.catch(() => undefined)
    await pausing?.catch(() => undefined)
    await h.cleanup()
  }
})

function closeoutProjection(): MissionHostConfig['missionModelProjection'] {
  const operations = ['record_strategy', 'checkpoint']
  return {
    semanticRequestSchemaVersion: 'mathematical_research.mission_semantic_request.v1',
    inputSchema: { type: 'object', properties: { operation: { enum: ['usage', ...operations] }, input: { type: 'object' } }, required: ['operation', 'input'], additionalProperties: false },
    usageIndex: { status: 'ok', semantic_operation_count: 2, operations: operations.map(operation => ({ operation })) },
    operationGuides: { record_strategy: { status: 'ok', operation: 'record_strategy', input_schema: { type: 'object', properties: { mission_continuation: { const: 'closeout' } } } },
      checkpoint: { status: 'ok', operation: 'checkpoint' } },
  }
}

test('explicit postrebind start establishes only the exact end-stage assignment without native creation', async () => {
  const h = await harness()
  const digest = 'c'.repeat(64)
  const admitted = { target: 'riemann_hypothesis', disposition: 'proved' }
  const read = h.bridge.readOrganization.bind(h.bridge)
  const admissions: unknown[] = []
  h.rows.set('responsibility:mission.role1', row('responsibility', 'mission.role1', { lifecycle: 'active', current_holder_participant_id: 'original-role1' }))
  h.bridge.readOrganization = async (...args) => args[0].mode === 'mission_execution'
    ? { mission_id: 'mission', effective: true, lifecycle: 'active', mission_continuation: 'continue', admitted_result: admitted, admitted_result_digest: digest, closeout_terminal: false, open_a1: [], proof_progress_key: 'empty' }
    : read(...args)
  h.bridge.admitParticipantRuntime = async (_signal, options) => {
    admissions.push(options)
    return { status: 'admitted', mission_id: 'mission', runtime_kind: 'closeout', admitted_result_digest: digest }
  }
  const original = h.bridge.executeOrganizationOperation.bind(h.bridge)
  h.bridge.executeOrganizationOperation = async (...args) => {
    const request = args[0]
    assert.equal(request.operation, 'establish_closeout')
    assert.equal(args[1], undefined)
    assert.equal(args[2], true)
    assert.equal(request.input.admitted_result_digest, digest)
    const assignment = row('assignment', `mission.closeout.${digest}`, { role: 'closeout', current_holder_participant_id: request.input.participant_id,
      responsibility_id: 'mission.role1', parent_assignment_id: null, lifecycle: 'active', routine_succession: false })
    h.rows.set(`assignment:${assignment.record_id}`, assignment)
    return { ...await original(...args), changes: [assignment] }
  }
  try {
    await h.host.initialize()
    assert.deepEqual(admissions, [{ closeout: true, admitted_result_digest: digest }])
    assert.deepEqual(h.calls.map(call => call.operation), ['establish_closeout'])
    assert.equal(h.callbacks.size, 0)
    await h.createHost().initialize()
    assert.equal(h.calls.length, 1, 'restart reads the already-established assignment instead of creating a successor')
    assert.equal(h.rows.get('responsibility:mission.role1')!.document.current_holder_participant_id, 'original-role1')
  } finally { await h.cleanup() }
})

test('end-stage Host exposes final Strategy and refuses ordinary tools while old research stays parked', async () => {
  const h = await harness()
  const digest = 'd'.repeat(64)
  let terminal = false
  const controller = new AbortController()
  let running: ReturnType<ParticipantMissionHost['run']> | null = null
  h.config.closeoutMissionModelProjection = closeoutProjection()
  const read = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (...args) => args[0].mode === 'mission_execution'
    ? { mission_id: 'mission', effective: true, lifecycle: 'active', mission_continuation: terminal ? 'closeout' : 'continue',
      admitted_result: { disposition: 'proved' }, admitted_result_digest: digest, closeout_terminal: terminal }
    : read(...args)
  h.bridge.admitParticipantRuntime = async () => ({ status: 'admitted', mission_id: 'mission', runtime_kind: 'closeout', admitted_result_digest: digest })
  const semantic = h.bridge.executeParticipantSemanticOperation.bind(h.bridge)
  h.bridge.executeParticipantSemanticOperation = async (...args) => { const result = await semantic(...args); terminal = true; return result }
  try {
    await h.add('old-research', 'mission.role1', 'role1')
    await h.add('final', 'mission.role1', 'closeout', `mission.closeout.${digest}`)
    const assignment = h.rows.get(`assignment:mission.closeout.${digest}`)!
    assignment.document.instructions = 'Read and check the exact admitted result, then complete only its final Strategy closeout.'
    await h.store.update(state => {
      state.executions.final!.request = { ...state.executions.final!.request, allowInternalHelpers: false,
        developerInstructions: 'Historical closeout opening: no delegation.' }
    })
    const original = structuredClone(h.store.snapshot().executions.final!.request)
    running = h.host.run(controller.signal)
    await h.waitFor(() => h.host.lookupExecution('final')?.phase === 'running')
    assert.equal(h.calls.some(call => call.operation === 'activate' && call.execution === 'old-research'), false)
    const continued = h.nativeRequests.filter(item => item.request.executionId === 'final')
    assert.deepEqual(continued.map(item => item.operation), ['recover', 'resume'])
    for (const { request } of continued) {
      assert.equal(request.allowInternalHelpers, true)
      assert.ok(request.developerInstructions.includes(JSON.stringify({ instructions: assignment.document.instructions })))
      assert.match(request.developerInstructions, /Native helpers remain available for every RH role, including admitted-result closeout/)
      assert.match(request.developerInstructions, /No new research, succession or public disclosure follows/)
    }
    assert.deepEqual(h.store.snapshot().executions.final!.request, original)
    const requestOwner = h.host as unknown as { constructRequest(launch: Row, executionId: string, workspaceRoot: string): Promise<{ request: ManagedParticipantRequest }> }
    const fresh = await requestOwner.constructRequest(row('launch', 'fresh-closeout-launch', {
      participant_id: 'participant-final', target_kind: 'assignment', target_id: assignment.record_id, purpose: 'initial',
    }), 'fresh-closeout', h.store.snapshot().executions.final!.workspaceRoot)
    assert.equal(fresh.request.allowInternalHelpers, true)
    assert.deepEqual(JSON.parse(fresh.request.initialContextText!).assignment, assignment.document)
    assert.ok(fresh.request.developerInstructions.includes(JSON.stringify({ instructions: assignment.document.instructions })))
    assert.match(fresh.request.developerInstructions, /No independently assigned work, continuing research, Epoch checkpoint, successor or public disclosure is authorized/)
    const callback = h.callbacks.get('final')!
    const context = { signal: controller.signal, rootThreadId: 'thread-final', callerThreadId: 'thread-final', parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'final', mode: 'goal' } as GoalEpochOperationContext
    let sequence = 0
    const call = (tool: string, args: JsonObject) => callback.onDynamicToolCall({ threadId: 'thread-final', turnId: 'turn',
      callId: `closeout-${sequence++}`, tool, namespace: null, arguments: args }, context)
    const usage = await call('rh_mission', { operation: 'usage', input: {} })
    assert.equal(usage.success, true)
    assert.deepEqual(JSON.parse(usage.contentItems[0]!.text).operations, [{ operation: 'record_strategy' }])
    const guide = await call('rh_mission', { operation: 'usage', input: { for_operation: 'record_strategy' } })
    assert.equal(JSON.parse(guide.contentItems[0]!.text).input_schema.properties.mission_continuation.const, 'closeout')
    for (const [tool, args] of [
      ['rh_mission', { operation: 'checkpoint', input: {} }],
      ['rh_mission', { operation: 'record_candidate', input: {} }],
      ['rh_mission_organization', { operation: 'assign_work', input: {} }],
      ['rh_mission_calculation', { action: 'write' }], ['rh_mission_admission', { mode: 'submit' }],
    ] as Array<[string, JsonObject]>) assert.equal((await call(tool, args)).success, false)
    assert.equal(h.semanticCalls, 0)
    assert.equal((await call('rh_mission', { operation: 'record_strategy', input: { mission_continuation: 'closeout' } })).success, true)
    assert.equal((await running).status, 'mission_stopped')
    running = null
    assert.equal(h.semanticCalls, 1)
    assert.equal(h.calls.some(call => call.operation === 'activate' && call.execution === 'old-research'), false)
    await h.host.close()
  } finally { controller.abort(); await running?.catch(() => undefined); await h.cleanup() }
})

test('restart after final Strategy drains original custody without another turn, assignment or Strategy', async () => {
  const h = await harness()
  const digest = 'e'.repeat(64)
  const read = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (...args) => args[0].mode === 'mission_execution'
    ? { mission_id: 'mission', effective: true, lifecycle: 'active', mission_continuation: 'closeout',
      admitted_result: { disposition: 'disproved' }, admitted_result_digest: digest, closeout_terminal: true }
    : read(...args)
  h.bridge.admitParticipantRuntime = async (_signal, options) => {
    assert.deepEqual(options, { closeout: true, admitted_result_digest: digest })
    return { status: 'admitted', mission_id: 'mission', runtime_kind: 'terminal_custody', admitted_result_digest: digest }
  }
  try {
    await h.add('final', 'mission.role1', 'closeout', `mission.closeout.${digest}`)
    const result = await h.host.run()
    assert.equal(result.status, 'mission_stopped')
    assert.equal(h.semanticCalls, 0)
    assert.equal(h.calls.some(call => ['activate', 'establish_closeout', 'authorize_dispatch', 'bootstrap'].includes(call.operation)), false)
    assert.ok(h.calls.some(call => call.operation === 'start-native'), 'existing native root is recovered only for containment')
    await h.host.close()
  } finally { await h.cleanup() }
})

test('a live participant filing reaches the private historical account through the normal dynamic tool without another scientific call', async t => {
  const h = await harness()
  const principal = { participant_id: 'participant-root', execution_id: 'root', native_thread_id: 'thread-root' }
  const ref = { candidate_id: 'C-proof', revision: 1, payload_sha256: 'a'.repeat(64) }
  const observe = h.bridge.readOrganization.bind(h.bridge)
  const id = createHash('sha256').update('root\0file-proof').digest('hex')
  h.bridge.readOrganization = (request, binding, signal) => request.mode === 'a1_visible_source'
    ? Promise.resolve({ mission_id: 'mission', operation_id: id, sources: h.semanticCalls ? [{ stage: 'candidate', candidate_ref: ref,
      scientific_ref: { identity: 'C-proof', revision: 1, payload_sha256: ref.payload_sha256 }, submitter: principal,
      author: principal, publisher: principal, author_operation_id: id }] : [] })
    : observe(request, binding, signal)
  const host = h.createHost(undefined, undefined, undefined, {
    turnStatus: async () => 'completed',
    items: async actor => ({ data: [{ turnId: actor.turnId, item: { type: 'reasoning', id: 'summary', summary: ['A visible remark.'] } },
      { turnId: actor.turnId, item: { type: 'dynamicToolCall', id: actor.callId } }], nextCursor: null, backwardsCursor: null }),
  })
  const controller = new AbortController()
  await h.add('root', 'mission.role1', 'role1')
  const running = host.run(controller.signal)
  t.after(async () => { controller.abort(); await running; await host.close(); await h.cleanup() })
  await h.waitFor(() => host.lookupExecution('root')?.phase === 'running')
  const context: GoalEpochOperationContext = { signal: controller.signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' }
  const call = { threadId: 'thread-root', turnId: 'turn', callId: 'file-proof', namespace: null, tool: 'rh_mission',
    arguments: { operation: 'record_candidate', input: { complete_target_claim: { disposition: 'proof' } } } }
  const callback = h.callbacks.get('root')!
  assert.equal((await callback.onDynamicToolCall(call, context)).success, true)
  assert.equal((await callback.onDynamicToolCall(call, context)).success, true)
  const account = path.join(h.directory, 'private-a1-history', createHash('sha256').update('mission\0' + id).digest('hex'), 'account.json')
  await h.waitFor(() => fs.existsSync(account) && JSON.parse(fs.readFileSync(account, 'utf8')).status === 'retained')
  assert.equal(h.semanticCalls, 1)
  const turn = JSON.parse(await fs.promises.readFile(path.join(path.dirname(account), 'submitting_agent', 'turn.json'), 'utf8'))
  assert.equal(turn.lastVisibleSummaryBeforeCall, 'summary')
})

test('final closeout drains advancing private history with active lifecycle and resumes an unavailable page on cold terminal restart', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  const digest = 'e'.repeat(64)
  const read = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (...args) => args[0].mode === 'mission_execution'
    ? { mission_id: 'mission', effective: true, lifecycle: 'active', mission_continuation: 'closeout',
      admitted_result: { disposition: 'disproved' }, admitted_result_digest: digest, closeout_terminal: true }
    : read(...args)
  h.bridge.admitParticipantRuntime = async () => ({ status: 'admitted', mission_id: 'mission',
    runtime_kind: 'terminal_custody', admitted_result_digest: digest })

  const root = path.join(h.directory, 'private-a1-history')
  const principal = { participantId: 'p', executionId: 'research', nativeThreadId: 'native-research' }
  const actor = { operationId: 'synthetic-filing', principal, threadId: principal.nativeThreadId, turnId: 'filing', callId: 'call' }
  const writer = { participant_id: principal.participantId, execution_id: principal.executionId, native_thread_id: principal.nativeThreadId }
  const account = path.join(root, createHash('sha256').update('mission\0' + actor.operationId).digest('hex'), 'account.json')
  const state = async () => JSON.parse(await fs.promises.readFile(account, 'utf8'))
  const cursors: number[] = []
  let unavailableAt: number | null = 5
  const inputs: A1ArchiveInputs = {
    original: async () => ({ state: 'completed', operationId: actor.operationId, binding: principal, requestDigest: digest, request: {} }),
    scientific: async () => [{ stage: 'candidate', candidate_ref: { candidate_id: 'synthetic', revision: 1, payload_sha256: digest },
      scientific_ref: { identity: 'synthetic', revision: 1, payload_sha256: digest }, author_operation_id: actor.operationId,
      author: writer, submitter: writer, publisher: writer }],
    turnStatus: async () => 'completed',
    items: async (_, selection) => {
      const index = Number(selection.cursor ?? 0)
      if (!selection.turnId) {
        cursors.push(index)
        if (index === unavailableAt) throw new Error('synthetic historical source temporarily unavailable')
      }
      const reached = Boolean(selection.turnId) || index === 11
      return { data: [{ turnId: reached ? 'filing' : 'earlier', item: { id: reached ? 'call' : 'page-' + index,
        type: reached ? 'dynamicToolCall' : 'agentMessage', text: 'public staging history ' + index } }],
      nextCursor: reached ? null : String(index + 1), backwardsCursor: null }
    },
  }
  const source = new ParticipantA1Archive(root, 'mission', inputs)
  await source.track(actor); await source.refresh()
  assert.equal((await state()).members[0].priorPages, 1)
  await h.add('final', 'mission.role1', 'closeout', `mission.closeout.${digest}`)
  const first = h.createHost(undefined, undefined, undefined, inputs)
  assert.equal((await first.run()).status, 'mission_stopped')
  assert.equal((await state()).members[0].priorPages, 5)
  assert.equal((await state()).status, 'collecting')
  await first.close()
  const beforeRestart = cursors.length
  unavailableAt = null
  const restart = h.createHost(undefined, undefined, undefined, inputs)
  assert.equal((await restart.run()).status, 'mission_stopped')
  assert.equal(cursors[beforeRestart], 5)
  assert.equal((await state()).members[0].priorPages, 12)
  assert.equal((await state()).status, 'retained')
  assert.equal(h.semanticCalls, 0)
  assert.equal(h.calls.some(call => ['activate', 'establish_closeout', 'authorize_dispatch', 'bootstrap'].includes(call.operation)), false)
  await restart.close()
})

// Exercise the production Host, Core bridge and native Store without calling a model.
test('installed BSD release delivers a fresh Role1 and its independent research assignments', {
  skip: !process.env.BSD_TEST_RELEASE_ROOT && 'Select the installed staging release with BSD_TEST_RELEASE_ROOT.',
  timeout: 300_000,
}, async t => {
  const scenario = {
    projectId: BSD_PROJECT_ID, missionId: 'mission.example.bsd.fixture1', fixtureId: 'bsd',
    release: process.env.BSD_TEST_RELEASE_ROOT, selectedStore: process.env.BSD_TEST_EXISTING_STAGING_STORE,
    claim: 'claim.BSD-RANK', opening: /rank form of the Birch and Swinnerton-Dyer conjecture/,
    assignment: 'Independently inspect the exact BSD rank target for elliptic curves over the rationals.',
    expectedClaim: /elliptic/i, otherProject: /Riemann Hypothesis|complete RH claim|claim\.T-001|obligation\.stieltjes/i,
    candidate: 'torsion-rank', statement: 'Tensoring the torsion subgroup with the rationals gives zero.',
    mechanism: 'For each torsion point P of order n, P tensor q equals nP tensor (q/n), which is zero.',
    limit: 'This identity does not prove equality with analytic rank.',
  } as const
  const { projectId, missionId, fixtureId } = scenario
  const release = await fs.promises.realpath(scenario.release!)
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), fixtureId + '-host-'))
  const selectedStore = scenario.selectedStore
  const workspace = selectedStore ? await fs.promises.realpath(selectedStore) : path.join(directory, 'mission')
  if (selectedStore) assert.ok(workspace.startsWith('/example/research-state/research-staging/engineering/'), 'existing integration Store must be on staging')
  const runtimeDir = path.join(directory, 'runtime')
  const codexHome = path.join(directory, 'empty-codex-home')
  const goalsRoot = path.join(directory, 'goals')
  const genesis = path.join(directory, 'genesis.json')
  t.after(() => fs.promises.rm(directory, { recursive: true, force: true }))
  await Promise.all([runtimeDir, codexHome, goalsRoot].map(folder => fs.promises.mkdir(folder, { mode: 0o700 })))
  const pythonPath = '/usr/bin/python3'
  const lockPath = path.join(directory, 'runtime.lock')
  if (!selectedStore) {
    await fs.promises.writeFile(genesis, JSON.stringify({ schema_version: 'mathematical_research.mission_owner_genesis_request.v1',
      mission_id: missionId, workspace_root: workspace, source_commit: path.basename(release) }))
    const output = spawnSync(pythonPath, ['-B', path.join(release, 'scripts/tools/rh_mission.py'),
      'owner-genesis', '--workspace-root', workspace, '--project-id', projectId, '--mission-id', missionId, '--request', genesis, '--json'],
      { cwd: release, encoding: 'utf8' })
    assert.equal(output.status, 0, output.stdout + output.stderr)
    assert.ok(output.stdout.includes(missionId))
  }
  const paths = { repoRoot: release, missionWorkspaceRoot: workspace, runtimeDir, codexHome, goalsRoot, pythonPath, lockPath }
  assert.throws(() => readMissionHostConfig(missionId, { ...paths, projectId: RH_PROJECT_ID }), /scientific project/)
  const config = readMissionHostConfig(missionId, { ...paths, projectId })
  config.pollIntervalMs = 30
  assert.equal(config.expectedModel, 'gpt-6.2-astra')
  assert.equal(config.reasoningEffort, 'ultra')
  assert.equal(config.helperReasoningEffort, 'ultra')
  assert.equal(path.basename(config.missionModelProjectionPath), scientificProject(projectId).projectionName)
  const bridge = new PythonMissionBridge(config)
  const h = await harness()
  t.after(() => h.cleanup())
  const presented = new Map<string, string>()
  const runtime = await createParticipantRuntime(config, bridge, { create: (workspaceRoot, callbacks) => {
    const executionId = path.basename(workspaceRoot).replace(/^participant-/, '')
    const boundary = h.native(executionId, callbacks)
    boundary.presentParticipantInput = async (threadId, input, options) => {
      assert.equal(threadId, 'thread-' + executionId)
      const key = threadId + ':' + input.deliveryId
      const item = input.deliveryId + '-staging'
      await options?.onPrepared?.({ version: 1, threadId, executionId, custodyId: 'custody-' + executionId,
        deliveryId: input.deliveryId, nativeItemId: item, sourceName: threadId + '.jsonl',
        byteOffset: 1, nextOrdinal: presented.size + 1 })
      presented.set(key, item)
      return { state: 'accepted', deliveryId: input.deliveryId, nativeTurnId: null, nativeInputId: item, reason: null }
    }
    boundary.reconcileParticipantInput = async (threadId, deliveryId) => {
      const item = presented.get(threadId + ':' + deliveryId) ?? null
      return { result: { state: item ? 'accepted' : 'uncertain', deliveryId, nativeTurnId: null,
        nativeInputId: item, reason: item ? null : 'no_observed_receipt' }, nextCursor: null }
    }
    const start = boundary.startManagedParticipant.bind(boundary)
    boundary.startManagedParticipant = request => {
      // Inspection connections can share the workspace but do not own a root execution.
      h.callbacks.set(executionId, callbacks)
      return start(request)
    }
    return boundary
  } })
  const controller = new AbortController()
  const running = runtime.host.run(controller.signal)
  // Propagate an early system failure even while waiting for a particular materialization.
  const until = async <T>(read: () => T | undefined): Promise<T> => {
    const deadline = Date.now() + 20_000
    while (true) {
      const found = read()
      if (found !== undefined) return found
      if (Date.now() > deadline) throw new Error('No expected native request. Host state: ' + JSON.stringify(await runtime.host.readStatus()))
      await Promise.race([new Promise(resolve => setTimeout(resolve, 25)), running.then(() => { throw new Error('Research stopped before request delivery') })])
    }
  }
  const active = (role: string) => runtime.host.executions().find(item => item.role === role && item.phase === 'running')
  try {
    const role1 = await until(() => active('role1'))
    const invoke = async (execution: ParticipantExecutionRecord, name: string, id: string, args: JsonObject, success = true) => {
      const threadId = execution.nativeThreadId!
      const turnId = 'staging-' + id
      const context: GoalEpochOperationContext = {
        signal: controller.signal, rootThreadId: threadId, callerThreadId: threadId, parentThreadId: null,
        depth: 0, turnId, status: 'root', grantId: null, assignmentId: null,
        executionId: execution.executionId, mode: execution.request.mode,
      }
      const outcome = await h.callbacks.get(execution.executionId)!.onDynamicToolCall({
        threadId, turnId, callId: id, tool: name, namespace: null, arguments: args,
      }, context)
      assert.equal(outcome.success, success, JSON.stringify(outcome))
      return outcome.contentItems
    }
    const assignment = { assignment_id: `assign.${fixtureId}.staging`, responsibility_id: role1.responsibilityId, parent_assignment_id: null,
        role: 'researcher', instructions: scenario.assignment,
        participant_id: `researcher.${fixtureId}.staging`, launch_id: `launch.${fixtureId}.staging` }
    const request = { operation: 'assign_work', input: { ...assignment, routine_succession: 'manual' } }
    const [refusalItem] = await invoke(role1, 'rh_mission_organization', 'staging-bad-succession', request, false)
    const refusal = JSON.parse(refusalItem!.text)
    assert.equal(refusal.status, 'rejected')
    assert.equal(refusal.error.outcome, 'not_executed')
    assert.equal(refusal.correction.location, '$.input.routine_succession')
    const [original] = await invoke(role1, 'rh_mission_organization', 'staging-read-bad-succession', refusal.owner_read.arguments)
    assert.deepEqual(JSON.parse(original!.text).original_response, refusal)
    const [guide] = await invoke(role1, 'rh_mission_organization', 'staging-succession-guide', refusal.correction.usage_call.arguments)
    assert.equal(JSON.parse(guide!.text).routine_succession.type, 'boolean')
    const outcome = await invoke(role1, 'rh_mission_organization', 'staging-researcher', { operation: 'assign_work',
      input: { ...assignment, routine_succession: true } })
    assert.ok(JSON.stringify(outcome).includes(`assign.${fixtureId}.staging`))
    const researcher = await until(() => active('researcher'))
    assert.notEqual(researcher.nativeThreadId, role1.nativeThreadId)
    for (const execution of [role1, researcher]) {
      const request = h.nativeRequests.find(entry => entry.operation === 'start' && entry.request.executionId === execution.executionId)!.request
      if (execution.role === 'role1') {
        assert.match(request.objective, /current Mission objective/)
        assert.match(request.initialContextText ?? '', scenario.opening)
      } else {
        assert.ok(request.objective.includes(scenario.assignment))
        const opening = JSON.parse(request.initialContextText!)
        assert.equal(opening.assignment.instructions, scenario.assignment)
        assert.equal(opening.participant_continuity.assignment_id, assignment.assignment_id)
      }
      assert.ok(request.developerInstructions.includes(scenario.claim))
      assert.match(request.developerInstructions, /"model":"gpt-6\.2-astra","reasoning_effort":"ultra","helper_reasoning_effort":"ultra"/)
      assert.equal(request.allowInternalHelpers, true)
      const rendered = resolveGoalEpochInstructions(request, [release, execution.workspaceRoot])
      const researcherFacing = [rendered.developerInstructions, request.initialContextText, ...request.dynamicTools!.map(tool => tool.description)].join('\n')
      assert.ok(researcherFacing.includes(scenario.claim))
      assert.doesNotMatch(researcherFacing, scenario.otherProject)
      const toolNames = request.dynamicTools!.map(tool => tool.name)
      for (const name of ['rh_mission_a1_review', 'rh_mission_admission']) assert.ok(!toolNames.includes(name), name)
      for (const name of ['rh_mission_admission_open', 'rh_mission_formal_grant']) {
        assert.equal(toolNames.includes(name), execution.role === 'role1', name)
      }
      for (const name of ['rh_mission', 'rh_mission_research_read', 'rh_mission_organization', 'rh_mission_calculation', 'rh_formal_attempt']) {
        assert.ok(request.dynamicTools!.some(tool => tool.name === name && tool.inputSchema && typeof tool.inputSchema === 'object'), name)
      }
      const result = await invoke(execution, 'rh_mission_research_read', 'read-target', { mode: 'retrieve',
        selection: { mode: 'read', purpose: 'Inspect the exact Mission claim.', ids: [`canonical:claims/${scenario.claim}@0`] } })
      assert.match(JSON.stringify(result), scenario.expectedClaim)
    }
    const candidateId = `candidate.${fixtureId}.staging.${scenario.candidate}`
    const phrase = scenario.statement
    const filed = await invoke(role1, 'rh_mission', 'save-staging-lemma', { operation: 'record_candidate', input: {
      candidate_id: 'candidate:' + candidateId, proposal_kind: 'lemma', exact_statement: phrase,
      mechanism: scenario.mechanism,
      standing: { status: 'open', basis: 'Staging exercise of an elementary identity.' },
      non_inferences: [scenario.limit],
    } })
    assert.ok(JSON.stringify(filed).includes(candidateId), JSON.stringify(filed))
    const snapshot = await bridge.hostSnapshot()
    const cut = (snapshot.current_state as JsonObject).observed_project_commit
    t.diagnostic(JSON.stringify({ mission_id: missionId, recorded_by: role1.participantId, candidate_id: candidateId, revision: 1, phrase, cut }))
  } catch (error) {
    t.diagnostic(String(error))
    throw error
  } finally {
    const binding = { mission_id: missionId, release_sha: config.releaseSha, workspace_root: workspace }
    const pause = await runtime.control.execute({ operation_id: 'staging-stop', operation: 'pause', binding,
      input: { reason: 'operator', detail: 'Staging participant rehearsal completed.' } })
    controller.abort()
    try {
      await running
      let settled = pause.state === 'completed'
      const deadline = Date.now() + 20_000
      while (!settled && Date.now() < deadline) {
        const original = await runtime.control.execute({ operation_id: 'staging-stop-read', operation: 'operation',
          binding, input: { operation_id: 'staging-stop' } })
        settled = (original.operation as JsonObject | undefined)?.state === 'completed'
        if (!settled) await new Promise(resolve => setTimeout(resolve, 100))
      }
      assert.ok(settled, 'Disposable native family failed to settle its original pause')
      await runtime.close()
    } finally { await bridge.close() }
  }
})

test('a helper gets the missing calculation execution selector while a scientific writer is busy', async t => {
  const h = await harness()
  let runtime: Awaited<ReturnType<typeof createParticipantRuntime>> | undefined
  t.after(async () => { try { await runtime?.close() } finally { await h.cleanup() } })
  await h.add('root', 'mission.role1', 'role1')
  await h.add('other', 'independent-investigation', 'executive')
  const principal = { participantId: 'participant-root', executionId: 'root', nativeThreadId: 'thread-root' }
  const helper = 'thread-helper'
  await h.store.update(state => { state.executions.root!.nativeCustodyId = 'custody-root' })
  await h.store.reconcileNativeHelpers({ executionId: 'root', rootNativeThreadId: principal.nativeThreadId,
    rootCustodyId: 'custody-root', members: [{ threadId: helper, parentThreadId: principal.nativeThreadId, custodyId: 'helper-custody' }] })
  const called: string[] = []
  const read = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (request, ...args) => {
    if (request.mode !== 'authorize_execution_control') return read(request, ...args)
    called.push(String(request.id))
    assert.deepEqual(args[0], principal)
    assert.equal(request.action, 'poll')
    if (request.id !== principal.participantId) throw new Error('unavailable to this principal')
    return { mission_id: 'mission', authorization: { target_participant_id: principal.participantId,
      target_execution_id: principal.executionId, target_native_thread_id: principal.nativeThreadId, action: request.action } }
  }
  const config = { ...h.config, pythonPath: 'python3', codexHome: h.directory, missionWorkspaceRoot: h.directory, releaseSha: 'a'.repeat(40) }
  runtime = await createParticipantRuntime(config, h.bridge, { create: () => { throw new Error('No model launch expected') } })
  const host = runtime.host as unknown as { callbacks(execution: ParticipantExecutionRecord): ParticipantBoundaryCallbacks; toolOwners: ParticipantToolOwners }
  const callbacks = host.callbacks(runtime.host.lookupExecution('root')!)
  const ownerRead = host.toolOwners.calculation.bind(host.toolOwners)
  let calculationCalls = 0
  host.toolOwners.calculation = (...args) => { calculationCalls++; return ownerRead(...args) }
  const root = { signal: new AbortController().signal, rootThreadId: 'thread-root', callerThreadId: 'thread-root',
    parentThreadId: null, depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: 'root', mode: 'goal' } as const satisfies GoalEpochOperationContext
  const context = { ...root, callerThreadId: helper, parentThreadId: root.rootThreadId, depth: 1, status: 'active', internalHelper: true, turnId: 'helper-turn' } as const satisfies GoalEpochOperationContext
  const lookup = (id: string, args: JsonObject): DynamicToolCall => ({ threadId: helper, turnId: context.turnId, callId: id,
    tool: 'rh_mission_calculation', namespace: null, arguments: args })
  const requests = ['kks-operator-saved-resume-20261121', 'kks-449-qualified-stop'].map(id =>
    lookup('read-' + id, { action: 'read', calculation_id: id }))
  const operations = new ParticipantOperationCustody(path.join(h.directory, 'participant-operations'),
    new ParticipantResultCustody(path.join(h.directory, 'participant-results')))
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let busy = false
  const submit = h.bridge.executeParticipantSemanticOperation.bind(h.bridge)
  h.bridge.executeParticipantSemanticOperation = async (...args) => { busy = true; await gate; return submit(...args) }
  const write = callbacks.onDynamicToolCall({ threadId: root.rootThreadId, turnId: root.turnId, callId: 'busy-writer',
    namespace: null, tool: 'rh_mission', arguments: { operation: 'record_context', input: { summary: 'Held fixture note' } } }, root)
  try {
    await h.waitFor(() => busy)
    for (const request of requests) {
      let returned = false
      const reply = callbacks.preflightDynamicToolCall!(request, context)
      void reply.then(() => { returned = true }, () => { returned = true })
      await h.waitFor(() => returned)
      const rejected = await reply
      assert.equal(rejected?.success, false)
      const body = JSON.parse(rejected!.contentItems[0]!.text)
      const operationId = createHash('sha256').update([principal.executionId, helper, request.callId].join('\0')).digest('hex')
      assert.equal(body.operation_id, operationId)
      assert.equal(body.status, 'read_failed')
      assert.deepEqual(body.error, { code: 'participant_calculation_execution_id_required', field: 'execution_id' })
      assert.deepEqual(body.correction.required, ['action', 'execution_id', 'calculation_id'])
      assert.deepEqual(body.correction.list_call, { tool: 'rh_mission_calculation', arguments: { action: 'list', execution_id: 'root' } })
      const original = await operations.read(operationId, principal)
      assert.equal(original.success, false)
      assert.deepEqual(original.request, { tool: request.tool, arguments: request.arguments, native_actor: {
        root_thread_id: root.rootThreadId, parent_thread_id: root.rootThreadId, thread_id: helper, turn_id: context.turnId, call_id: request.callId } })
      assert.deepEqual(original.response, body)
      assert.deepEqual(await callbacks.onDynamicToolCall(request, context), rejected)
    }
    assert.equal(calculationCalls, 0)
    assert.deepEqual(called, [])
    assert.equal(h.semanticCalls, 0)
  } finally { release(); await write }
  assert.equal(h.semanticCalls, 1)
  const scoped = lookup('with-execution', { action: 'read', execution_id: 'root', calculation_id: 'kks-449-qualified-stop' })
  assert.equal(await callbacks.preflightDynamicToolCall!(scoped, context), null)
  const readBack = await callbacks.onDynamicToolCall(scoped, context)
  assert.equal(readBack.success, true)
  assert.equal(JSON.parse(readBack.contentItems[0]!.text).calculation, null)
  const foreign = lookup('other-execution', { action: 'read', execution_id: 'other', calculation_id: 'kks-449-qualified-stop' })
  assert.equal(await callbacks.preflightDynamicToolCall!(foreign, context), null)
  const denied = await callbacks.onDynamicToolCall(foreign, context)
  assert.equal(denied.success, false)
  assert.equal(JSON.parse(denied.contentItems[0]!.text).status, 'read_failed')
  assert.deepEqual(called, ['participant-root', 'participant-other'])
  assert.equal(calculationCalls, 2)
  const guide = lookup('helper-guide', { action: 'usage' })
  assert.equal(callbacks.isIndependentDynamicToolRead(guide, context), true)
  for (const args of [{ action: 'register' }, { action: 'continuation' }, { action: 'read' }, { action: 'usage', extra: true }]) {
    assert.equal(callbacks.isIndependentDynamicToolRead(lookup('not-an-independent-guide', args), context), false)
  }
  const guideResult = await callbacks.onDynamicToolCall(guide, context)
  assert.equal(guideResult.success, true)
  const guideId = createHash('sha256').update([principal.executionId, helper, guide.callId].join('\0')).digest('hex')
  const originalGuide = await operations.read(guideId, principal)
  assert.equal(originalGuide.success, true)
  assert.deepEqual(await callbacks.onDynamicToolCall(guide, context), guideResult)
  assert.equal(calculationCalls, 3)
})

test('a shared Mission fence preserves the throwing module in durable participant state', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  const callback = (h.host as unknown as { callbacks(execution: ParticipantExecutionRecord): ParticipantBoundaryCallbacks })
    .callbacks(h.host.lookupExecution('root')!)
  let cause: unknown
  try { h.host.nativeCodeModeCollections('missing-execution') } catch (error) { cause = error }
  assert.ok(cause instanceof Error)
  await callback.onMissionFence({ threadId: 'thread-root', turnId: 'turn', reason: 'unknown_effect', containmentScope: 'mission_fence' }, cause)
  const failure = h.host.lookupExecution('root')!.failure!
  assert.equal(failure.reason, 'unknown_effect')
  assert.deepEqual(failure.original_failure, h.host.describeFailure(cause))
  assert.equal(((failure.original_failure as JsonObject).source_locations as JsonObject[])[0]!.module, 'participant-host')
  assert.ok(!JSON.stringify(failure).includes(cause.message))
  await assert.rejects(h.host.close(), /Host still owns unresolved or retained participant execution/)
})

test('a normal held pause and prepareResume preserve all three crash calculation outcomes and fence a new unknown registration', async t => {
  const { interruptedCalculationsFixture } = await import('./participant-interrupted-calculations.test.js')
  const fixture = interruptedCalculationsFixture()
  const h = await harness(undefined, undefined, undefined, fixture.install)
  t.after(h.cleanup)
  await h.add('root', 'mission.role1', 'role1')
  await h.host.initialize()
  await (h.host as unknown as { startExecution(e: ParticipantExecutionRecord, recovery: boolean): Promise<void> })
    .startExecution(h.host.lookupExecution('root')!, true)
  await fixture.exercise(h.host, h.store)
})

test('Role1 commissions one exact intermediate reviewer and resumes the original opening after interrupted replies', async t => {
  const h = await harness()
  t.after(() => h.cleanup())
  await h.add('root', 'mission.role1', 'role1')
  await h.add('research', 'mission.role1', 'researcher')
  const reference = { id: 'evidence:evidence:intermediate-admission-case:' + '1'.repeat(64), revision: 1, payload_sha256: '2'.repeat(64) }
  const input = { case: { candidate_ref: { id: 'candidate:proposition', revision: 1, payload_sha256: '3'.repeat(64) }, intermediate: {
    claim_id: 'claim.BSD-TEST', expected_head: null, dependencies: [], change_basis: 'Test the exact lemma.' } },
    reviewer: { assignment_id: 'review-1', responsibility_id: 'mission.role1', parent_assignment_id: null, instructions: 'Check this lemma independently.',
      launch_id: 'review-launch-1', participant_id: 'independent-mathematician', routine_succession: false,
      context: { id: 'context:review', revision: 1, payload_sha256: '4'.repeat(64) } } }
  let opens = 0, openingId = '', assignments = 0, prepared = 0
  const open: ParticipantToolOwners['formal'] = async (tool, request, _caller, _signal, id) => {
    assert.equal(tool, 'rh_mission_admission_open')
    assert.deepEqual(request, { commissioned_intermediate_case: input.case })
    opens++
    openingId = id
    throw new Error('lost reply after commit')
  }
  const originalRead = h.bridge.readOrganization.bind(h.bridge)
  h.bridge.readOrganization = async (request, binding, signal) => {
    if (request.mode !== 'prepare_operation') return originalRead(request, binding, signal)
    assert.equal(request.request?.operation, 'assign_work')
    prepared++
    if (prepared === 1) throw new Error('interrupted before assignment admission')
    return { proposed_changes: [] }
  }
  h.bridge.originalParticipantOperation = async id => {
    assert.equal(id, openingId)
    return { mission_id: 'mission', operation_id: id, operation: 'open_commissioned_intermediate_case',
      state: 'effects_recorded', original_binding: { participant_id: 'participant-root', execution_id: 'root', native_thread_id: 'thread-root' },
      effects: [{ participant_operation: { owner_references: [{ kind: 'evidence', identity: reference.id.slice('evidence:'.length),
        revision: 1, payload_sha256: reference.payload_sha256 }] } }] }
  }
  h.bridge.executeOrganizationOperation = async req => {
    assignments++
    assert.equal(req.operation, 'assign_work')
    const { context, ...selected } = input.reviewer
    assert.deepEqual(req.input, { ...selected, role: 'admission_reviewer', formal_scope: {
      role: 'admission_reviewer', context, target: { kind: 'evidence', identity: reference.id.slice('evidence:'.length),
        revision: reference.revision, payload_sha256: reference.payload_sha256 } } })
    return { status: 'completed', operation_id: req.operation_id, result: { assignment_id: selected.assignment_id }, changes: [] }
  }
  const call = async (host: ParticipantMissionHost, id: string, callId: string, payload: JsonObject = input) => {
    const threadId = 'thread-' + id
    const context = { signal: AbortSignal.timeout(5000), rootThreadId: threadId, callerThreadId: threadId, parentThreadId: null,
      depth: 0, turnId: 'turn', status: 'root', grantId: null, assignmentId: null, executionId: id, mode: 'goal' } as GoalEpochOperationContext
    const owner = host as unknown as { tool(id: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<DynamicToolCallResult> }
    const reply = await owner.tool(id, { threadId, turnId: 'turn', callId, namespace: null, tool: 'rh_mission_organization',
      arguments: { operation: 'commission_intermediate_review', input: payload } }, context)
    return JSON.parse(reply.contentItems[0]!.text)
  }
  const first = h.createHost(undefined, open)
  const unauthorized = await call(first, 'research', 'wrong-principal')
  assert.notEqual(unauthorized.status, 'commissioned')
  assert.equal(opens, 0)
  assert.equal((await call(first, 'root', 'lost')).status, 'case_opening_unconfirmed')
  const resumed = h.createHost(undefined, open)
  const partial = await call(resumed, 'root', 'resume')
  assert.equal(partial.status, 'case_opened_assignment_unconfirmed')
  assert.deepEqual(partial.case_ref, reference)
  const results = await Promise.all([call(resumed, 'root', 'retry-1'), call(resumed, 'root', 'retry-2')])
  assert.deepEqual(results.map(result => result.status), ['commissioned', 'commissioned'])
  const restarted = h.createHost(undefined, open)
  const replay = await call(restarted, 'root', 'replay')
  assert.deepEqual(replay, results[0])
  const changed = await call(restarted, 'root', 'conflict', { ...input, reviewer: { ...input.reviewer, participant_id: 'another' } })
  assert.notEqual(changed.status, 'commissioned')
  assert.equal(opens, 1)
  assert.equal(assignments, 1)
})
