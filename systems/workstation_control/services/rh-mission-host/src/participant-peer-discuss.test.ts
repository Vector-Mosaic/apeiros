import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import type {
  DynamicToolCall,
  GoalEpochOperationContext,
  ManagedParticipantRequest,
  ManagedParticipantState,
} from '../../../packages/codex-thread-core/dist/index.js'
import type { MissionHostConfig, Role1CollaborationPolicy } from './config.js'
import { MissionExecutionObserver } from './execution-observer.js'
import type { JsonObject, ParticipantBinding, ParticipantMissionOwnerBridge } from './mission-bridge.js'
import { readRhObservationContent, readRhObservationRows } from './observation-store.js'
import {
  ParticipantMissionHost,
  type ParticipantBoundaryCallbacks,
  type ParticipantBoundaryFactory,
  type ParticipantNativeExecution,
  type ParticipantOperationalControl,
  type ParticipantToolOwners,
} from './participant-host.js'
import {
  effectiveParticipantModelRequest,
  participantFormalReviewCollaborationText,
  participantRole1CollaborationText,
} from './participant-model-policy.js'
import {
  AcpRole1PeerBackend,
  COMPLETE_CLAIM_ADMISSION_CASE_PREFIX,
  FORMAL_REVIEW_PEER_DISCUSS_ORGANIZATION_GUIDE,
  FORMAL_REVIEW_PEER_DISCUSS_TOOL_SPEC,
  FORMAL_REVIEW_PEER_RULE_CONTENT,
  INTERMEDIATE_ADMISSION_CASE_PREFIX,
  PEER_DISCUSS_ORGANIZATION_OPERATION,
  PEER_DISCUSS_TOOL_NAME,
  PEER_DISCUSS_TOOL_SPEC,
  PEER_FORMAL_REVIEW_ROLES,
  Role1PeerDeliberationController,
  buildDefaultPeerReadOnlyTools,
  formalReviewScopeKey,
  isFormalReviewPeerEligible,
  isFormalReviewPeerGated,
  isIntermediateAdmissionCaseIdentity,
  isRole1StrategicWriteLocked,
  parsePeerExchangeVerdict,
  type PairedRole1CollaborationPolicy,
  type Role1PeerBackend,
  type Role1PeerSessionRequest,
} from './participant-peer-discuss.js'
import { participantRuntimeHelperAuthorityText, participantRuntimePolicyText } from './participant-runtime-policy.js'
import { ParticipantStateStore } from './participant-state.js'
import { ParticipantTimings } from './participant-timing.js'
import { BSD_PROJECT_ID, RH_PROJECT_ID } from './scientific-project.js'

const PAIRED_POLICY: PairedRole1CollaborationPolicy = {
  mode: 'paired',
  peer_provider: 'antigravity',
  peer_runtime: 'agy_acp',
  peer_model: 'gemini-4-neon',
  peer_reasoning_effort: 'xhigh',
  max_rounds: 3,
  on_peer_unavailable: 'degrade_to_solo_with_notice',
}

const SOLO_POLICY: Role1CollaborationPolicy = { mode: 'solo' }

const CALLER_A: ParticipantBinding = {
  participantId: 'p-role1-gen1',
  executionId: 'exec-role1-1',
  nativeThreadId: 'thread-role1-1',
}

const CALLER_B: ParticipantBinding = {
  participantId: 'p-role1-gen2',
  executionId: 'exec-role1-2',
  nativeThreadId: 'thread-role1-2',
}

const SAMPLE_STORE_CUT: JsonObject = {
  authorization_cut: { project_commit: 42, current_root_digest: 'a'.repeat(64) },
  strategy_reference: { kind: 'strategy', identity: 'strategy.rh.1', revision: 4 },
}

async function withTempDir<T>(prefix: string, fn: (dir: string) => Promise<T>): Promise<T> {
  const dir = await fs.promises.mkdtemp(path.join(os.tmpdir(), prefix))
  try {
    return await fn(dir)
  } finally {
    await fs.promises.rm(dir, { recursive: true, force: true })
  }
}

class FakePeerBackend implements Role1PeerBackend {
  strategicInstructionId = () => 'fixture-release'
  readonly sessionRequests: Role1PeerSessionRequest[] = []
  readonly prompts: Array<{ sessionId: string; text: string }> = []
  readonly closedSessions: string[] = []
  cancelled = 0
  closed = 0
  nextError: Error | null = null
  responseFn: (promptText: string, sessionId: string) => string = (text) =>
    `Peer independent analysis for: ${text.slice(0, 80)}`
  private seq = 0

  async ensureSession(req: Role1PeerSessionRequest) {
    this.sessionRequests.push(req)
    if (this.nextError) {
      const err = this.nextError
      this.nextError = null
      throw err
    }
    if (req.existingSessionId) {
      return {
        sessionId: req.existingSessionId,
        selectedModelId: `${req.policy.peer_model}-${req.policy.peer_reasoning_effort}`,
        resumed: true,
      }
    }
    this.seq += 1
    return {
      sessionId: `peer-sess-${req.holderGeneration}-${this.seq}`,
      selectedModelId: `${req.policy.peer_model}-${req.policy.peer_reasoning_effort}`,
      resumed: false,
    }
  }

  async prompt(sessionId: string, text: string) {
    this.prompts.push({ sessionId, text })
    if (this.nextError) {
      const err = this.nextError
      this.nextError = null
      throw err
    }
    return { text: this.responseFn(text, sessionId), stopReason: 'end_turn' }
  }

  async cancelActive() {
    this.cancelled += 1
  }

  async closeSession(scopeKey: string) {
    this.closedSessions.push(scopeKey)
  }

  async close() {
    this.closed += 1
  }
}

function makeV4State(collaboration: Role1CollaborationPolicy, continuing = false): JsonObject {
  const purpose = {
    objective: 'Exact fixture mathematical objective',
    proof_standard: 'Preserve proof qualifications.',
    non_goals: [],
    closeout_conditions: {
      strategy_mission_continuation: 'closeout',
      semantic_effect: 'Record the exact final Strategy.',
    },
  }
  const executionPolicy = {
    schema_version: 4,
    provider: 'openai',
    runtime: 'codex',
    model: 'gpt-6.2-astra',
    reasoning_effort: continuing ? 'persistent' : 'ultra',
    helper_reasoning_effort: continuing ? 'persistent' : 'high',
    role1_collaboration: collaboration,
    model_fallback: false,
    baseline_capabilities: ['rh_mission', 'shell', 'web_search', 'native_delegation'],
    selected_capabilities: { local_roots: [], mcp_servers: [], apps: [], browser: null },
    network: {
      public_egress: true,
      secretless: true,
      credential_inheritance: false,
      denied_destinations: ['loopback', 'private_internal', 'link_local', 'cloud_metadata'],
    },
    filesystem: {
      release_access: 'read_only',
      goal_workspace: 'fresh_private_writable',
      protected_credentials_access: 'denied',
    },
    automatic_installation: false,
  }
  return {
    schema_version: 'mathematical_research.mission_host_current_state.v2',
    project_id: 'project.riemann_hypothesis',
    mission_id: 'mission',
    observed_project_commit: 9,
    mission: {
      reference: { kind: 'mission', identity: 'mission', revision: 1, payload_sha256: 'a'.repeat(64) },
      summary: {
        lifecycle: 'active',
        effective: true,
        autonomous: true,
        fence_reason: null,
        fenced_at: null,
        strategy_ids: ['strategy.fixture'],
        purpose,
        execution_policy: executionPolicy,
        scientific_context_id: null,
      },
    },
    strategy: {
      reference: { kind: 'strategy', identity: 'strategy.fixture', revision: 2, payload_sha256: 'd'.repeat(64) },
      summary: { mission_continuation: 'continue', integrated_comparison: 'Compare.', formal_requests: [] },
    },
    checkpoint: null,
    latest_executive_epoch: null,
    open_candidate_a1: [],
    admitted_result: null,
    canonical_authority: {
      source_commit: 'a'.repeat(40),
      canonical_state_sha256: 'b'.repeat(64),
      canonical_authority_digest: 'c'.repeat(64),
    },
  }
}

function makeHostSnapshot(collaboration: Role1CollaborationPolicy, continuing = false): JsonObject {
  const currentState = makeV4State(collaboration, continuing)
  const purpose = ((currentState.mission as JsonObject).summary as JsonObject).purpose as JsonObject
  return {
    schema_version: 'mathematical_research.mission_host_snapshot.v4',
    authorization_cut: {
      project_commit: 9,
      current_root_digest: 'a'.repeat(64),
      transition_head_digest: null,
      canonical_authority_digest: 'c'.repeat(64),
    },
    current_state: currentState,
    executive_orientation: {
      schema_version: 'mathematical_research.executive_orientation.v3',
      target: { target: 'riemann_hypothesis', statement: 'RH statement.', canonical_status: 'open' },
      mission: { handle: 'mission:mission@1', lifecycle: 'active', effective: true, autonomous: true, purpose, scientific_context_id: null },
      current_strategy: {
        handle: 'strategy:strategy.fixture@2',
        mission_continuation: 'continue',
        integrated_comparison: 'Compare.',
        formal_requests: [],
        causal_inputs: [],
        serious_opportunities: [],
        selected_bets: [],
        attention_actions: [],
        context_treatment: [],
        creativity_treatment: [],
        reconsideration_conditions: [],
        reversal_conditions: [],
        revival_conditions: [],
        owner_refs: [],
        field_revisions: { integrated_comparison: 1, serious_opportunities: 1, reconsideration_conditions: 1 },
        portfolio_counts: { selected_bets: 0, causal_inputs: 0, owner_refs: 0 },
      },
      scientific_context: {
        state: 'unbound',
        binding: null,
        root_reference: null,
        root_updated_at: null,
        purpose: null,
        question: null,
        known_omissions: [],
        restricted_uses: [],
        restrictions: [],
        independence_treatment: null,
        treatments: [],
        source_changes: [],
        activity_since_root: null,
        exposed_child_heads: [],
        unavailable: [],
      },
      continuity: {
        checkpoint: null,
        mission_relation_to_checkpoint: 'no_checkpoint',
        strategy_relation_to_checkpoint: 'no_checkpoint',
        mission_strategy_changes_since_checkpoint: { state: 'no_checkpoint', counts_by_kind: {}, retrieve_call: null },
        checkpoint_attention: { unresolved_pointer_count: 0, retrieve_call: null },
      },
      proof_attention: { open_candidate_a1: [], admitted_result: null },
      formal_attention: [],
      retrieval: { usage_call: { operation: 'usage', input: { for_operation: 'retrieve' } }, available_modes: ['read'], recommended_calls: [] },
    },
  }
}

// Scenario 1: solo mode returns disabled / solo_selected and emits ZERO extra instruction text.
test('Scenario 1: solo mode returns disabled/solo_selected and adds zero instruction text', async () => {
  await withTempDir('rh-peer-s1-', async (dir) => {
    const backend = new FakePeerBackend()
    backend.strategicInstructionId = () => { throw new Error('Solo mode must never resolve peer instructions') }
    const controller = new Role1PeerDeliberationController({
      missionId: 'mission.rh.1',
      runtimeDir: dir,
      backend,
    })

    const usageRes = await controller.execute(
      { operation: 'usage' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: SOLO_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(usageRes.status, 'disabled')
    assert.equal(usageRes.mode, 'solo')
    assert.equal(usageRes.provenance, 'solo_selected')

    const beginRes = await controller.execute(
      { operation: 'begin', question: 'Test question', draft: 'Test draft' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: SOLO_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(beginRes.status, 'disabled')
    assert.equal(beginRes.provenance, 'solo_selected')
    assert.equal(backend.prompts.length, 0)

    // Verify zero instruction text delta for solo Role1 or non-Role1 even in paired mode.
    const basePolicy = {
      expectedModelProvider: 'openai' as const,
      expectedModel: 'gpt-6.2-astra',
      reasoningEffort: 'ultra',
      helperReasoningEffort: 'high',
    }
    assert.equal(participantRole1CollaborationText({ ...basePolicy, role: 'role1', role1Collaboration: SOLO_POLICY }), null)
    assert.equal(participantRole1CollaborationText({ ...basePolicy, role: 'researcher', role1Collaboration: PAIRED_POLICY }), null)
    assert.ok(participantRole1CollaborationText({ ...basePolicy, role: 'role1', role1Collaboration: PAIRED_POLICY })?.includes('rh_mission_peer_discuss'))

    const baseReq: ManagedParticipantRequest = {
      executionId: 'exec-1',
      mode: 'goal',
      allowInternalHelpers: true,
      objective: 'Test objective',
      developerInstructions: 'Base instructions.',
      environments: [{ environmentId: 'local', cwd: dir }],
      dynamicTools: [],
    }
    const soloOut = effectiveParticipantModelRequest(baseReq, { ...basePolicy, role: 'role1', role1Collaboration: SOLO_POLICY })
    // Vary the peer policy alone. Omitting the role also changes helper depth.
    const omittedOut = effectiveParticipantModelRequest(baseReq, { ...basePolicy, role: 'role1' })
    assert.equal(soloOut.developerInstructions, omittedOut.developerInstructions)
    assert.match(soloOut.developerInstructions, /two-generation limit/)
    assert.match(effectiveParticipantModelRequest(baseReq, basePolicy).developerInstructions, /one-generation limit/)

    const helperAuth = participantRuntimeHelperAuthorityText(true, undefined, 'role1')
    const runtimeSolo = participantRuntimePolicyText({
      ...basePolicy,
      role: 'role1',
      role1Collaboration: SOLO_POLICY,
      policyRevision: 'mission@1:' + 'a'.repeat(64),
      allowInternalHelpers: true,
      developerInstructions: `Base.\n${helperAuth}`,
    })
    const runtimeOmitted = participantRuntimePolicyText({
      ...basePolicy,
      role: 'role1',
      policyRevision: 'mission@1:' + 'a'.repeat(64),
      allowInternalHelpers: true,
      developerInstructions: `Base.\n${helperAuth}`,
    })
    assert.equal(runtimeSolo, runtimeOmitted)
  })
})

// Scenario 2: paired mode begin strictly withholds draft; exchange round 1 reveals draft + rebuttal; close seals run.
test('Scenario 2: paired begin withholds Role1 draft, exchange 1 reveals draft + message, close seals paired_deliberated', async () => {
  await withTempDir('rh-peer-s2-', async (dir) => {
    const backend = new FakePeerBackend()
    backend.responseFn = (_text, _sid) => 'Independent peer view: check conductor 389a1 obstructions.'
    const controller = new Role1PeerDeliberationController({
      missionId: 'mission.bsd.1',
      runtimeDir: dir,
      backend,
    })

    const secretDraft = 'PRIVATE_ROLE1_DRAFT_XYZ_987: Bet on Heegner points over Selmer descent.'
    const begin = await controller.execute(
      {
        operation: 'begin',
        question: 'Should Strategy prioritize rank-2 Selmer descent or Heegner-point bridges next?',
        draft: secretDraft,
        store_refs: ['evidence:ev-10@1', 'strategy:s-1@4'],
      },
      { caller: CALLER_A, turnId: 'turn-1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(begin.status, 'ok')
    assert.equal(begin.revision, 1)
    assert.equal(begin.draft_withheld, true)
    assert.equal(begin.rounds_remaining, 2)
    assert.equal(backend.prompts.length, 1)
    // CRITICAL INVARIANT: Role1's draft MUST NOT appear anywhere in the begin prompt sent to the peer!
    assert.equal(backend.prompts[0]!.text.includes(secretDraft), false)
    assert.equal(backend.prompts[0]!.text.includes('PRIVATE_ROLE1_DRAFT_XYZ_987'), false)
    assert.ok(backend.prompts[0]!.text.includes('evidence:ev-10@1'))

    const runId = String(begin.run_id)
    const runAfterBegin = controller.readRun(runId)!
    assert.equal(runAfterBegin.draftWithheld, true)
    assert.equal(runAfterBegin.draftRevealed, false)
    assert.equal(runAfterBegin.initialDraft, secretDraft)

    // First exchange reveals BOTH the withheld draft and Role1's critique message.
    backend.responseFn = () => 'Peer rebuttal: Heegner points vanish at analytic rank >= 2.\nPEER_VERDICT: CONTINUE'
    const ex1 = await controller.execute(
      {
        operation: 'exchange',
        run_id: runId,
        expected_revision: 1,
        message: 'Here is my critique of your Selmer obstruction point.',
      },
      { caller: CALLER_A, turnId: 'turn-1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(ex1.status, 'ok')
    assert.equal(ex1.revision, 2)
    assert.equal(ex1.draft_revealed, true)
    assert.equal(ex1.peer_verdict, 'continue')
    assert.equal(ex1.can_close, false)
    assert.equal(ex1.rounds_remaining, 1)
    assert.equal(backend.prompts.length, 2)
    assert.ok(backend.prompts[1]!.text.includes(secretDraft))
    assert.ok(backend.prompts[1]!.text.includes('Here is my critique of your Selmer obstruction point.'))

    // Second exchange does NOT re-dump the initial draft a second time.
    backend.responseFn = () => 'Agreed on Selmer discriminator refinement.\nPEER_VERDICT: CONCUR'
    const ex2 = await controller.execute(
      {
        operation: 'exchange',
        run_id: runId,
        expected_revision: 2,
        message: 'Agreed on rank-2 vanishing; let us refine the Selmer discriminator.',
      },
      { caller: CALLER_A, turnId: 'turn-1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(ex2.status, 'ok')
    assert.equal(ex2.revision, 3)
    assert.equal(ex2.peer_verdict, 'concur')
    assert.equal(ex2.can_close, true)
    assert.equal(ex2.rounds_remaining, 0)
    assert.equal(backend.prompts[2]!.text.includes(secretDraft), false)

    const closed = await controller.execute(
      {
        operation: 'close',
        run_id: runId,
        expected_revision: 3,
        summary: 'Adopted rank-2 Selmer discriminator; dropped naive Heegner step.',
        unresolved_disagreements: ['Exact p-adic height normalization choice'],
      },
      { caller: CALLER_A, turnId: 'turn-1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(closed.status, 'closed')
    assert.equal(closed.revision, 4)
    assert.equal(closed.resolution, 'agreed')
    assert.equal(closed.provenance, 'paired_deliberated')
    const finalRun = controller.readRun(runId)!
    assert.equal(finalRun.status, 'closed')
    assert.equal(finalRun.resolution, 'agreed')
    assert.deepEqual(finalRun.unresolvedDisagreements, ['Exact p-adic height normalization choice'])
  })
})

function writePeerRelease(root: string, includeProject: boolean) {
  const owner = 'docs/systems/mathematical_research/Instructions'
  const sources: [string, string][] = [
    [owner + '/AGENTS.md', 'Common start.\n' + 'Exact scientific guidance. '.repeat(1700) + 'Common end.\n'],
    [owner + '/executive/AGENTS.md', 'Shared executive guidance.\n'],
    [owner + '/executive/role1/AGENTS.md', 'Role1 holder guidance. You decide and write Strategy.\n'],
  ]
  if (includeProject) sources.push(['systems/mathematical_research/projects/birch_swinnerton_dyer/AGENTS.md', 'BSD project guide Ω.\n'])
  for (const [name, content] of sources) {
    const target = path.join(root, name)
    fs.mkdirSync(path.dirname(target), { recursive: true })
    fs.writeFileSync(target, content)
  }
  fs.writeFileSync(path.join(root, 'AGENTS.md'), 'PRIVATE_OPERATOR_GUIDANCE')
  return sources.map(pair => pair[1])
}

test('Changed or unbound strategic guidance cannot reuse a saved session, split, run or commit window', async () => {
  await withTempDir('rh-peer-deploy-', async (dir) => {
    writePeerRelease(dir, true)
    const release = () => new AcpRole1PeerBackend({
      runtimeDir: dir, repoRoot: dir, projectId: BSD_PROJECT_ID, agyCliPath: 'never-launched', agyAuthMode: 'gemini_api_key',
      readOnlyToolHandler: async () => { throw new Error('No provider in this test') },
    })
    const missionId = 'mission.deployment'
    const holderGeneration = CALLER_A.participantId
    const context = { holderGeneration, caller: CALLER_A, turnId: 't1', policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT }
    const subject = { ...context, tool: 'rh_mission', operation: 'record_strategy' }
    const open = { operation: 'begin', question: 'What next?', draft: 'PRIVATE_PRE_CHANGE_DRAFT' }
    const splitRequest = { ...context, cutFingerprint: 'fp', triggerKind: 'mission_resumed' as const, triggerSummary: 'Resumed' }
    const backend = new FakePeerBackend()
    const originalId = release().strategicInstructionId()
    backend.strategicInstructionId = () => originalId
    const old = new Role1PeerDeliberationController({ missionId, runtimeDir: dir, backend })
    const first = await old.execute(open, context)
    backend.responseFn = () => 'Agreed.\nPEER_VERDICT: CONCUR'
    await old.execute({ operation: 'exchange', run_id: first.run_id, expected_revision: 1, message: 'Check.' }, context)
    await old.execute({ operation: 'close', run_id: first.run_id, expected_revision: 2, summary: 'Resolved.' }, context)
    assert.equal(old.authorizeStrategicWrite(subject).allowed, true)
    const pending = await old.execute(open, context)
    const split = await old.startParallelSplit(splitRequest)
    await new Promise<void>(resolve => setImmediate(resolve))
    assert.equal(old.readSplit(split.splitId!)?.status, 'ready')
    await old.close()
    const saved = fs.readFileSync(old.statePath, 'utf8')
    const guide = path.join(dir, 'systems/mathematical_research/projects/birch_swinnerton_dyer/AGENTS.md')
    fs.appendFileSync(guide, 'Changed project guidance.\n')
    const changedId = release().strategicInstructionId()
    assert.notEqual(changedId, originalId)
    for (const legacy of [false, true]) {
      const copy = JSON.parse(saved)
      if (legacy) {
        for (const group of [copy.runs, copy.holders, copy.pendingSplits, copy.turnMarkers]) {
          for (const key of Object.keys(group)) delete group[key].strategicInstructionId
        }
      }
      fs.writeFileSync(old.statePath, JSON.stringify(copy))
      const freshBackend = new FakePeerBackend()
      freshBackend.strategicInstructionId = () => changedId
      const current = new Role1PeerDeliberationController({ missionId, runtimeDir: dir, backend: freshBackend })
      assert.equal(current.authorizeStrategicWrite(subject).allowed, false)
      const status = current.describeCollaborationStatus(holderGeneration, 't1', PAIRED_POLICY)
      assert.equal(status.open_run, null)
      assert.equal(status.active_split, null)
      for (const operation of [{ operation: 'exchange', message: 'Check.' }, { operation: 'close', summary: 'Close.' }]) {
        const result = await current.execute({ ...operation, run_id: pending.run_id, expected_revision: 1 }, context)
        assert.equal((result.error as JsonObject).code, 'peer_instructions_changed')
      }
      assert.equal(freshBackend.prompts.length, 0)
      assert.equal((await current.startParallelSplit(splitRequest)).status, 'started')
      const fresh = await current.execute({ ...open, draft: 'FRESH_PRIVATE_DRAFT' }, context)
      assert.equal(fresh.parallel_split_attached, true)
      assert.equal(freshBackend.sessionRequests[0]!.existingSessionId, null)
      assert.equal(freshBackend.prompts.length, 1)
      assert.equal(freshBackend.prompts[0]!.text.includes('PRIVATE'), false)
      assert.ok(current.readRun(String(first.run_id)), 'historical runs remain available')
      await current.close()
    }
    fs.writeFileSync(guide, '')
    assert.throws(() => release().strategicInstructionId(), /instruction binding/)
  })
})

// Scenario 3: Read-only peer enforcement via AcpRole1PeerBackend (both direct handler AND real ACP/MCP wire).
test('Scenario 3: AcpRole1PeerBackend enforces strict read-only Store access and hard-rejects writes', async () => {
  await withTempDir('rh-peer-s3-', async (dir) => {
    const sources = writePeerRelease(dir, true)
    const dispatchedCalls: Array<{ tool: string; args: Record<string, unknown> }> = []
    const mockAgyPath = path.join(dir, 'mock-peer-agy')
    await fs.promises.writeFile(
      mockAgyPath,
      `#!/usr/bin/env node
const { spawn } = require('node:child_process');
const readline = require('node:readline');
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let sid = null;
let mcpSpec = null;
const path = require('node:path');
const fs = require('node:fs');
const profile = process.argv[process.argv.indexOf('--agent') + 1];
const configRoot = path.join(process.env.HOME, process.argv[process.argv.indexOf('--gemini-dir') + 1]);
const remit = fs.readFileSync(path.join(configRoot, 'config', 'agents', profile + '.md'), 'utf8');
const settings = JSON.parse(fs.readFileSync(path.join(configRoot, 'rh-mission-cli', 'settings.json'), 'utf8'));
function send(m) { process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...m }) + '\\n'); }
function callMcp(spec, name, args) {
  return new Promise((resolve, reject) => {
    const c = spawn(spec.command, spec.args, { stdio: ['pipe', 'pipe', 'pipe'] });
    const crl = readline.createInterface({ input: c.stdout, crlfDelay: Infinity });
    crl.on('line', (l) => {
      if (!l.trim()) return;
      const m = JSON.parse(l);
      if (m.id === 1) {
        c.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized', params: {} }) + '\\n');
        c.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 2, method: name ? 'tools/call' : 'tools/list', params: name ? { name, arguments: args } : {} }) + '\\n');
      } else if (m.id === 2) {
        crl.close();
        c.stdin.end();
        c.once('close', () => resolve(m));
      }
    });
    c.on('error', reject);
    c.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2024-11-05', capabilities: {} } }) + '\\n');
  });
}
rl.on('line', async (line) => {
  if (!line.trim()) return;
  const msg = JSON.parse(line);
  if (msg.method === 'initialize') send({ id: msg.id, result: { protocolVersion: 1, agentCapabilities: {} } });
  else if (msg.method === 'session/new' || msg.method === 'session/resume') {
    sid = msg.params.sessionId || 'acp-peer-session-1';
    mcpSpec = (msg.params.mcpServers || [])[0];
    send({ id: msg.id, result: { sessionId: sid, models: { currentModelId: 'gemini-4-neon-xhigh', availableModels: [{ modelId: 'gemini-4-neon-xhigh' }] } } });
  } else if (msg.method === 'session/set_model') {
    send({ id: msg.id, result: { models: { currentModelId: msg.params.modelId } } });
  } else if (msg.method === 'session/prompt') {
    const text = (msg.params.prompt || []).map((p) => p.text || '').join('\\n');
    if (text.includes('[PEER_QUOTA_CHUNK]')) {
      send({
        method: 'session/update',
        params: {
          sessionId: sid,
          update: {
            sessionUpdate: 'agent_message_chunk',
            content: {
              type: 'text',
              text: '\\n⚠ agent executor error: generating and executing: Error 429, Message: Quota exhausted for model, Status: RESOURCE_EXHAUSTED, Details: [map[metadata:map[quotaResetDelay:120s] reason:QUOTA_EXHAUSTED]]\\n',
            },
          },
        },
      });
      send({ id: msg.id, result: { stopReason: 'end_turn' } });
      return;
    }
    if (profile !== 'rh_peer_readonly' || !remit.includes('tools: [call_mcp_tool]') ||
        !remit.includes('strictly read-only') || !settings.permissions.deny.includes('read_file(*)')) {
      send({ id: msg.id, error: { code: -32602, message: 'Missing controlling MCP-only profile' } });
      return;
    }
    const catalog = await callMcp(mcpSpec);
    const tools = catalog.result.tools.map((t) => t.name);
    if (!tools.includes('rh_mission')) throw new Error('no shared owner tools');
    const orientRes = await callMcp(mcpSpec, 'rh_mission', { operation: 'orient', input: {}, toolSummary: 'orient' });
    const handle = JSON.parse(orientRes.result.content[0].text).handle;
    const readRes = await callMcp(mcpSpec, 'rh_mission', { operation: 'retrieve', input: { mode: 'read', ids: [handle], purpose: 'Inspect actual Strategy' } });
    const inspectAttempt = await callMcp(mcpSpec, 'rh_mission_inspect', { mode: 'participant_history' });
    const writeAttempt = await callMcp(mcpSpec, 'rh_mission', { operation: 'record_strategy', input: { mission_continuation: 'continue' } });
    const orgWriteAttempt = await callMcp(mcpSpec, 'rh_mission_organization', { operation: 'assign_work', input: {} });
    const execAttempt = await callMcp(mcpSpec, 'rh_mission_workspace_exec', { action: 'run_command', command: 'id' });
    send({
      method: 'session/update',
      params: {
        sessionId: sid,
        update: {
          sessionUpdate: 'agent_message_chunk',
          content: { type: 'text', text: JSON.stringify({ text, tools, orientRes, readRes, inspectAttempt, writeAttempt, orgWriteAttempt, execAttempt }) },
        },
      },
    });
    send({ id: msg.id, result: { stopReason: 'end_turn' } });
  }
});
`,
      { mode: 0o755 },
    )
    const sha = createHash('sha256').update(await fs.promises.readFile(mockAgyPath)).digest('hex')

    const backend = new AcpRole1PeerBackend({
      runtimeDir: dir,
      repoRoot: dir,
      projectId: BSD_PROJECT_ID,
      agyCliPath: mockAgyPath,
      agyCliSha256: sha,
      agyAuthMode: 'gemini_api_key',
      agyGeminiApiKey: 'test-peer-key',
      readOnlyTools: [
        ...buildDefaultPeerReadOnlyTools(),
        // Even if someone passes a write tool spec, AcpRole1PeerBackend strips it.
        { type: 'function', name: 'rh_mission_workspace_exec', description: 'Must be filtered out', inputSchema: { type: 'object' } },
      ],
      readOnlyToolHandler: async (toolName, args) => {
        dispatchedCalls.push({ tool: toolName, args })
        const shared = args.operation === 'orient' ? { handle: 'strategy:s@2' } : { shared: 'PUBLIC_STRATEGY' }
        return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify(shared) }] }
      },
    })

    try {
      // Direct handler read-only checks.
      for (const allowed of [
        { tool: 'rh_mission', args: { operation: 'orient', input: {} } },
        { tool: 'rh_mission', args: { operation: 'retrieve', input: {} } },
        { tool: 'rh_mission_research_read', args: { mode: 'discover', query: 'BSD' } },
        { tool: 'rh_mission_organization', args: { operation: 'read', input: {} } },
        { tool: 'rh_mission_organization', args: { operation: 'list', input: {} } },
      ]) {
        const res = await backend.invokeReadOnlyTool(allowed.tool, allowed.args, CALLER_A)
        assert.equal(res.success, true, `expected ${allowed.tool}:${String(allowed.args.operation)} allowed`)
      }

      for (const denied of [
        { tool: 'rh_mission_inspect', args: { mode: 'participant_history' } },
        { tool: 'rh_mission', args: { operation: 'record_strategy', input: {} } },
        { tool: 'rh_mission', args: { operation: 'interpret_material', input: {} } },
        { tool: 'rh_mission_organization', args: { operation: 'assign_work', input: {} } },
        { tool: 'rh_mission_workspace_exec', args: { action: 'run_command', command: 'echo hi' } },
        { tool: 'rh_mission_message', args: { operation: 'send' } },
        { tool: 'rh_mission_calculation', args: { action: 'launch' } },
      ]) {
        const res = await backend.invokeReadOnlyTool(denied.tool, denied.args, CALLER_A)
        assert.equal(res.success, false, `expected ${denied.tool} hard-rejected`)
        const body = JSON.parse(res.contentItems[0]!.type === 'inputText' ? res.contentItems[0]!.text : '')
        assert.equal(body.error.code, 'peer_read_only_violation')
      }

      // Live ACP + real mcp-stdio-relay.js wire test.
      const sess = await backend.ensureSession({
        missionId: 'mission.rh.1',
        holderGeneration: CALLER_A.participantId,
        policy: PAIRED_POLICY,
        existingSessionId: null,
        caller: CALLER_A,
      })
      assert.equal(sess.sessionId, 'acp-peer-session-1')
      const hashPrefix = createHash('sha256').update(CALLER_A.participantId).digest('hex').slice(0, 16)
      const peerRulePath = path.join(dir, 'role1-peer', hashPrefix, '.agents', 'rules', 'rh_00_peer_role.md')
      assert.equal(fs.existsSync(peerRulePath), true)
      const peerRuleText = await fs.promises.readFile(peerRulePath, 'utf8')
      assert.ok(peerRuleText.includes('trigger: always_on'))
      assert.ok(peerRuleText.includes('excessive caution'))
      assert.ok(peerRuleText.includes('waste, duplication'))
      assert.ok(peerRuleText.includes('neither a veto nor mathematical proof'))
      assert.ok(!peerRuleText.includes('withhold `PEER_VERDICT: CONCUR`'))
      assert.ok(Buffer.byteLength(peerRuleText) < 24 * 1024)

      const controller = new Role1PeerDeliberationController({ runtimeDir: dir, missionId: 'mission.rh.1', backend })
      const context = {
        caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY,
        storeCut: SAMPLE_STORE_CUT, strategicOrientation: { mission: { purpose: 'EXACT_BSD_PURPOSE' } },
      }
      const begin = await controller.execute({ operation: 'begin', question: 'Evaluate BSD Strategy.', draft: 'PRIVATE_WIRE_DRAFT' }, context)
      assert.equal(begin.status, 'ok')
      const parsed = JSON.parse(String(begin.peer_independent_draft))
      assert.ok(parsed.text.includes('EXACT_BSD_PURPOSE'))
      assert.ok(parsed.text.includes('Evaluate BSD Strategy.'))
      for (const forbidden of ['PRIVATE_WIRE_DRAFT', 'PRIVATE_OPERATOR_GUIDANCE', 'current_root_digest', dir]) {
        assert.ok(!parsed.text.includes(forbidden), forbidden)
      }
      let previous = parsed.text.indexOf('Your controlling role')
      assert.ok(previous >= 0)
      for (const source of sources) {
        const start = parsed.text.indexOf(source)
        assert.ok(start > previous && parsed.text.lastIndexOf(source) === start, 'exact ordered source on first real prompt')
        previous = start
      }
      assert.ok(parsed.text.lastIndexOf('Your controlling role') > previous)
      assert.ok(parsed.text.indexOf('excessive caution') > previous)
      assert.ok(parsed.text.indexOf('waste, duplication') > previous)
      assert.deepEqual(parsed.tools.sort(), [
        'rh_mission', 'rh_mission_organization', 'rh_mission_page', 'rh_mission_research_read', 'rh_mission_research_read_page',
      ])
      assert.equal(parsed.inspectAttempt.error.code, -32602)
      assert.equal(JSON.parse(parsed.readRes.result.content[0].text).shared, 'PUBLIC_STRATEGY')
      assert.deepEqual(dispatchedCalls.at(-1)?.args.input, { mode: 'read', ids: ['strategy:s@2'], purpose: 'Inspect actual Strategy' })
      assert.equal(parsed.orientRes.result.isError, false)
      assert.equal(parsed.writeAttempt.result.isError, true)
      assert.ok(parsed.writeAttempt.result.content[0].text.includes('peer_read_only_violation'))
      assert.equal(parsed.orgWriteAttempt.result.isError, true)
      assert.ok(parsed.orgWriteAttempt.result.content[0].text.includes('peer_read_only_violation'))
      // Unregistered workspace_exec fails at MCP tools/call with Unknown tool error.
      assert.equal(parsed.execAttempt.error.code, -32602)

      // Verify NO write ever reached readOnlyToolHandler.
      assert.equal(dispatchedCalls.some((c) => c.args.operation === 'record_strategy' || c.args.operation === 'assign_work'), false)

      const followup = JSON.parse((await backend.prompt(sess.sessionId, 'A further question.')).text)
      assert.ok(followup.text.includes('Your controlling role'))
      assert.equal(followup.text.includes(sources[0]!), false)
      await backend.closeSession('role1_strategic')
      const resumed = await backend.ensureSession({
        missionId: 'mission.rh.1', holderGeneration: CALLER_A.participantId,
        policy: PAIRED_POLICY, existingSessionId: sess.sessionId, caller: CALLER_A,
      })
      assert.equal(resumed.resumed, true)
      const restored = JSON.parse((await backend.prompt(resumed.sessionId, 'Check current sources on resume.')).text)
      for (const source of sources) assert.ok(restored.text.includes(source))

      // Verify agy 1.5.25 quota executor error chunk throws quota error cleanly.
      await assert.rejects(() => backend.prompt(sess.sessionId, '[PEER_QUOTA_CHUNK]'), /429 RESOURCE_EXHAUSTED/)
    } finally {
      await backend.close()
    }
  })
})

// Scenario 4 & 5: max_rounds cap, stale expected_revision, closed run rejection, and holder-generation isolation.
test('Scenarios 4 & 5: enforces max_rounds, expected_revision, closed runs, and holder-generation isolation', async () => {
  await withTempDir('rh-peer-s45-', async (dir) => {
    const backend = new FakePeerBackend()
    const controller = new Role1PeerDeliberationController({
      missionId: 'mission.rh.1',
      runtimeDir: dir,
      backend,
    })

    const tightPolicy: PairedRole1CollaborationPolicy = { ...PAIRED_POLICY, max_rounds: 2 }
    const begin = await controller.execute(
      { operation: 'begin', question: 'Q1', draft: 'D1' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    const runId = String(begin.run_id)

    // Stale expected_revision rejected.
    const stale = await controller.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 99, message: 'M1' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(stale.status, 'error')
    assert.equal((stale.error as JsonObject).code, 'peer_run_revision_mismatch')

    // Holder-generation isolation: successor participant cannot exchange or close predecessor run.
    const crossExchange = await controller.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 1, message: 'Successor intrusion' },
      { caller: CALLER_B, turnId: 't2', holderGeneration: CALLER_B.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(crossExchange.status, 'error')
    assert.equal((crossExchange.error as JsonObject).code, 'peer_run_holder_mismatch')

    const crossClose = await controller.execute(
      { operation: 'close', run_id: runId, expected_revision: 1, summary: 'Successor close' },
      { caller: CALLER_B, turnId: 't2', holderGeneration: CALLER_B.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(crossClose.status, 'error')
    assert.equal((crossClose.error as JsonObject).code, 'peer_run_holder_mismatch')

    // Successor begins its own run -> gets brand-new peer session (existingSessionId === null).
    const succBegin = await controller.execute(
      { operation: 'begin', question: 'Successor Q', draft: 'Successor D' },
      { caller: CALLER_B, turnId: 't2', holderGeneration: CALLER_B.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(succBegin.status, 'ok')
    assert.equal(backend.sessionRequests[1]!.existingSessionId, null)
    assert.notEqual(
      controller.readRun(String(succBegin.run_id))!.peerSessionId,
      controller.readRun(runId)!.peerSessionId,
    )

    // Original holder hits max_rounds = 2 on second round, then 3rd round is rejected.
    backend.responseFn = () => 'Concurring on round 2.\nPEER_VERDICT: CONCUR'
    const ex1 = await controller.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 1, message: 'Round 2' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(ex1.status, 'ok')
    assert.equal(ex1.rounds_remaining, 0)
    assert.equal(ex1.peer_verdict, 'concur')

    const capHit = await controller.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 2, message: 'Round 3 over cap' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(capHit.status, 'error')
    assert.equal((capHit.error as JsonObject).code, 'peer_run_max_rounds_reached')

    // Close run, then subsequent exchange or close is rejected as peer_run_closed.
    const closed = await controller.execute(
      { operation: 'close', run_id: runId, expected_revision: 2, summary: 'Done' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(closed.status, 'closed')
    assert.equal(closed.resolution, 'agreed')
    const afterClose = await controller.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 3, message: 'Late' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(afterClose.status, 'error')
    assert.equal((afterClose.error as JsonObject).code, 'peer_run_closed')
  })
})

// Scenario 6 & 7: on_peer_unavailable (pause_role1 + degrade_to_solo_with_notice) & all 4 turn provenances.
test('Scenarios 6 & 7: handles on_peer_unavailable policies and tracks all 4 turn provenances', async () => {
  await withTempDir('rh-peer-s67-', async (dir) => {
    const backend = new FakePeerBackend()
    const pauseEvents: Array<{ reason: string; detail: JsonObject }> = []
    const controller = new Role1PeerDeliberationController({
      missionId: 'mission.rh.1',
      runtimeDir: dir,
      backend,
    })

    // 1. pause_role1 invokes onPauseRole1Required and records peer_unavailable provenance.
    const pausePolicy: PairedRole1CollaborationPolicy = { ...PAIRED_POLICY, on_peer_unavailable: 'pause_role1' }
    backend.nextError = new Error('429 RESOURCE_EXHAUSTED: peer quota depleted')
    const pauseRes = await controller.execute(
      { operation: 'begin', question: 'Q', draft: 'D' },
      {
        caller: CALLER_A,
        turnId: 'turn-pause',
        holderGeneration: CALLER_A.participantId,
        policy: pausePolicy,
        storeCut: SAMPLE_STORE_CUT,
        onPauseRole1Required: async (reason, detail) => { pauseEvents.push({ reason, detail }) },
      },
    )
    assert.equal(pauseRes.status, 'peer_unavailable')
    assert.equal(pauseRes.action, 'pause_role1')
    assert.equal(pauseRes.provenance, 'peer_unavailable')
    assert.equal(pauseRes.error_code, 'peer_quota_exhausted')
    assert.equal(pauseEvents.length, 1)
    assert.equal(pauseEvents[0]!.reason, 'role1_peer_unavailable')

    // 2. degrade_to_solo_with_notice does NOT pause and returns explicit notice.
    backend.nextError = new Error('Peer process crashed')
    const degradeRes = await controller.execute(
      { operation: 'begin', question: 'Q', draft: 'D' },
      {
        caller: CALLER_A,
        turnId: 'turn-degrade',
        holderGeneration: CALLER_A.participantId,
        policy: PAIRED_POLICY,
        storeCut: SAMPLE_STORE_CUT,
        onPauseRole1Required: async (reason, detail) => { pauseEvents.push({ reason, detail }) },
      },
    )
    assert.equal(degradeRes.status, 'peer_unavailable')
    assert.equal(degradeRes.action, 'degrade_to_solo_with_notice')
    assert.equal(degradeRes.provenance, 'peer_unavailable')
    assert.ok(String(degradeRes.notice).includes('peer_unavailable'))
    assert.equal(pauseEvents.length, 1)

    // 3. Deliberated turn.
    const okBegin = await controller.execute(
      { operation: 'begin', question: 'Q ok', draft: 'D ok' },
      { caller: CALLER_A, turnId: 'turn-delib', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(okBegin.status, 'ok')

    // Record consequential writes across all 4 provenance cases:
    const p1 = await controller.recordConsequentialWrite({
      executionId: 'exec-1', holderGeneration: CALLER_A.participantId, turnId: 'turn-delib',
      tool: 'rh_mission', operation: 'record_strategy', operationId: 'op-1', policy: PAIRED_POLICY,
    })
    const p2 = await controller.recordConsequentialWrite({
      executionId: 'exec-1', holderGeneration: CALLER_A.participantId, turnId: 'turn-degrade',
      tool: 'rh_mission', operation: 'record_strategy', operationId: 'op-2', policy: PAIRED_POLICY,
    })
    const p3 = await controller.recordConsequentialWrite({
      executionId: 'exec-1', holderGeneration: CALLER_A.participantId, turnId: 'turn-never-consulted',
      tool: 'rh_mission_organization', operation: 'assign_work', operationId: 'op-3', policy: PAIRED_POLICY,
    })
    const p4 = await controller.recordConsequentialWrite({
      executionId: 'exec-1', holderGeneration: CALLER_A.participantId, turnId: 'turn-solo',
      tool: 'rh_mission', operation: 'record_strategy', operationId: 'op-4', policy: SOLO_POLICY,
    })

    assert.equal(p1.provenance, 'paired_deliberated')
    assert.equal(p1.runId, okBegin.run_id)
    assert.equal(p2.provenance, 'peer_unavailable')
    assert.equal(p3.provenance, 'skipped_consultation')
    assert.equal(p4.provenance, 'solo_selected')
    assert.equal(controller.readProvenanceLog().length, 4)
  })
})

// Scenario 9: Pause/resume mid-deliberation preserves durable role1-peer-deliberations.json across cold reload.
test('Scenario 9: pause and cold controller reload preserve open deliberation run and resume exact peer session', async () => {
  await withTempDir('rh-peer-s9-', async (dir) => {
    const backend1 = new FakePeerBackend()
    const controller1 = new Role1PeerDeliberationController({
      missionId: 'mission.bsd.1',
      runtimeDir: dir,
      backend: backend1,
    })

    const begin = await controller1.execute(
      { operation: 'begin', question: 'Mid-delib pause question', draft: 'WITHHELD_BEFORE_PAUSE' },
      { caller: CALLER_A, turnId: 'turn-1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    const runId = String(begin.run_id)
    const savedSessionId = controller1.readRun(runId)!.peerSessionId

    await controller1.pause()
    assert.equal(backend1.cancelled, 1)
    await controller1.close()
    assert.equal(backend1.closed, 1)

    // Cold reload with brand-new controller & backend instances.
    const backend2 = new FakePeerBackend()
    const controller2 = new Role1PeerDeliberationController({
      missionId: 'mission.bsd.1',
      runtimeDir: dir,
      backend: backend2,
    })
    const reloadedRun = controller2.readRun(runId)!
    assert.equal(reloadedRun.status, 'open')
    assert.equal(reloadedRun.revision, 1)
    assert.equal(reloadedRun.draftRevealed, false)
    assert.equal(reloadedRun.peerSessionId, savedSessionId)

    // Continue exchange after cold reload -> must resume exact saved peerSessionId and reveal draft!
    backend2.responseFn = () => 'Looks solid after resume.\nPEER_VERDICT: CONCUR'
    const ex = await controller2.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 1, message: 'Continuing after pause' },
      { caller: CALLER_A, turnId: 'turn-2', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(ex.status, 'ok')
    assert.equal(ex.revision, 2)
    assert.equal(ex.draft_revealed, true)
    assert.equal(ex.peer_verdict, 'concur')
    assert.equal(ex.can_close, true)
    assert.equal(backend2.sessionRequests[0]!.existingSessionId, savedSessionId)
    assert.ok(backend2.prompts[0]!.text.includes('WITHHELD_BEFORE_PAUSE'))

    const closed = await controller2.execute(
      { operation: 'close', run_id: runId, expected_revision: 2, summary: 'Completed after pause/resume.' },
      { caller: CALLER_A, turnId: 'turn-2', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(closed.status, 'closed')
    assert.equal(closed.revision, 3)
    assert.equal(closed.resolution, 'agreed')
  })
})

// Scenario 4 (host-level non-Role1/helper refusal) & Scenario 8: Incumbent resumed Role1 toggled solo -> paired -> solo via ParticipantMissionHost.
test('Scenario 8 & Host RBAC: incumbent resumed Role1 toggles solo <-> paired via rh_mission_organization peer_discuss, refuses non-Role1/helpers, and logs provenance', async () => {
  await withTempDir('rh-peer-s8-', async (dir) => {
    const repoRoot = path.join(dir, 'release')
    const goalsRoot = path.join(dir, 'goals')
    const role1Ws = path.join(goalsRoot, 'exec-role1')
    const researcherWs = path.join(goalsRoot, 'exec-researcher')
    await fs.promises.mkdir(role1Ws, { recursive: true })
    await fs.promises.mkdir(researcherWs, { recursive: true })

    const instructionRoot = path.join(repoRoot, 'docs/systems/mathematical_research/Instructions')
    for (const name of [
      'AGENTS.md',
      'executive/AGENTS.md',
      'executive/role1/AGENTS.md',
      'executive/investigation/AGENTS.md',
      'Researcher.md',
      'Helper.md',
      'Restricted_Review.md',
      'Grounding_Discovery_And_Capabilities.md',
      'Admitted_Result_Closeout.md',
    ]) {
      const target = path.join(instructionRoot, name)
      await fs.promises.mkdir(path.dirname(target), { recursive: true })
      await fs.promises.writeFile(target, `Fixture: ${name}`)
    }

    let currentCollaboration: Role1CollaborationPolicy = SOLO_POLICY
    const rows = new Map<string, { record_kind: string; record_id: string; revision: number; payload_digest: string; document: JsonObject }>()
    const setRow = (kind: string, id: string, doc: JsonObject) =>
      rows.set(`${kind}:${id}`, { record_kind: kind, record_id: id, revision: 1, payload_digest: 'a'.repeat(64), document: { record_id: id, ...doc } })
    setRow('responsibility', 'mission.role1', {
      role: 'role1', mandate: 'Lead RH strategy.', parent_responsibility_id: null, lifecycle: 'active', current_holder_participant_id: 'p-role1',
    })
    setRow('participant', 'p-role1', { role: 'role1', status: 'active', responsibility_id: 'mission.role1', assignment_id: null })
    setRow('launch', 'launch-role1', {
      state: 'materialized', purpose: 'initial', participant_id: 'p-role1', execution_id: 'exec-role1', native_thread_id: 'thread-role1',
      target_kind: 'responsibility', target_id: 'mission.role1',
    })
    setRow('responsibility', 'resp.inv.1', {
      role: 'investigation', mandate: 'Investigate lemma.', parent_responsibility_id: 'mission.role1', lifecycle: 'active', current_holder_participant_id: 'p-res',
    })
    setRow('assignment', 'assign.res.1', {
      instructions: 'Check lemma.', lifecycle: 'active', parent_assignment_id: null, current_holder_participant_id: 'p-res', responsibility_id: 'resp.inv.1',
    })
    setRow('participant', 'p-res', { role: 'researcher', status: 'active', responsibility_id: 'resp.inv.1', assignment_id: 'assign.res.1' })
    setRow('launch', 'launch-res', {
      state: 'materialized', purpose: 'initial', participant_id: 'p-res', execution_id: 'exec-researcher', native_thread_id: 'thread-res',
      target_kind: 'assignment', target_id: 'assign.res.1',
    })

    const operations = ['orient', 'retrieve', 'record_strategy']
    const config = {
      runtimeDir: dir,
      statePath: path.join(dir, 'legacy.json'),
      goalsRoot,
      repoRoot,
      projectId: 'project.riemann_hypothesis',
      missionId: 'mission',
      pollIntervalMs: 10,
      expectedModelProvider: 'openai',
      expectedModelRuntime: 'codex',
      expectedModel: 'gpt-6.2-astra',
      reasoningEffort: 'persistent',
      helperReasoningEffort: 'persistent',
      missionModelProjection: {
        semanticRequestSchemaVersion: 'mathematical_research.mission_semantic_request.v1',
        inputSchema: {
          type: 'object',
          properties: { operation: { enum: ['usage', ...operations] }, input: { type: 'object' } },
          required: ['operation', 'input'],
          additionalProperties: false,
        },
        usageIndex: { status: 'ok', semantic_operation_count: operations.length, operations: [] },
        operationGuides: { record_strategy: { operation: 'record_strategy' } },
      },
      researchReadRequestSchema: { type: 'object', additionalProperties: true },
      admissionRequestSchema: { type: 'object', additionalProperties: true },
    } as unknown as MissionHostConfig

    const store = new ParticipantStateStore(path.join(dir, 'participants.json'), 'mission')
    await store.load()
    await store.update((state) => {
      state.executions['exec-role1'] = {
        participantId: 'p-role1', executionId: 'exec-role1', nativeThreadId: 'thread-role1', nativeCustodyId: 'custody-role1',
        nativeCodeModeCollections: {}, closedNativeCustodies: {}, launchId: 'launch-role1', dispatchId: 'd1',
        responsibilityId: 'mission.role1', assignmentId: null, role: 'role1', workspaceRoot: role1Ws, phase: 'running',
        // Incumbent Role1 thread started in SOLO mode: dynamicTools has NO rh_mission_peer_discuss!
        request: {
          executionId: 'exec-role1', mode: 'goal', objective: 'Lead RH strategy.', developerInstructions: 'Original solo opening.',
          dynamicTools: [], environments: [{ environmentId: 'local', cwd: role1Ws }],
        },
        originalOperationId: 'op-d1', dispatchRequest: {}, formalGrant: null, observationIncarnations: [], openingPortions: [],
        disposition: 'continue', failure: null, lastNativeState: null, createdAt: '2026-10-29T00:00:00Z', updatedAt: '2026-10-29T00:00:00Z',
        nativeHelpers: {
          'thread-helper-1': {
            nativeThreadId: 'thread-helper-1', parentThreadId: 'thread-role1', nativeCustodyId: 'helper-custody-1',
            nativeCodeModeCollections: {}, closedNativeCustodies: {},
          },
        },
      }
      state.executions['exec-researcher'] = {
        participantId: 'p-res', executionId: 'exec-researcher', nativeThreadId: 'thread-res', nativeCustodyId: 'custody-res',
        nativeCodeModeCollections: {}, closedNativeCustodies: {}, launchId: 'launch-res', dispatchId: 'd2',
        responsibilityId: 'resp.inv.1', assignmentId: 'assign.res.1', role: 'researcher', workspaceRoot: researcherWs, phase: 'running',
        request: {
          executionId: 'exec-researcher', mode: 'goal', objective: 'Check lemma.', developerInstructions: 'Researcher opening.',
          dynamicTools: [], environments: [{ environmentId: 'local', cwd: researcherWs }],
        },
        originalOperationId: 'op-d2', dispatchRequest: {}, formalGrant: null, observationIncarnations: [], openingPortions: [],
        disposition: 'continue', failure: null, lastNativeState: null, createdAt: '2026-10-29T00:00:00Z', updatedAt: '2026-10-29T00:00:00Z',
      }
    })

    const bridge = {
      hostSnapshot: async () => makeHostSnapshot(currentCollaboration, true),
      admitParticipantRuntime: async () => ({
        status: 'admitted', mission_id: 'mission', writer_epoch: 2, writer_owner: 'mission-runtime:mission',
        writer_creation_basis: 'same-principal-continuation', project_commit: 9,
        current_root_digest: 'a'.repeat(64), canonical_authority_digest: 'c'.repeat(64),
      }),
      readOrganization: async (req: { mode: string; kind?: string; id?: string }) => {
        if (req.mode === 'mission_execution') {
          return { mission_id: 'mission', effective: true, lifecycle: 'active', mission_continuation: 'continue', admitted_result: null, open_a1: [], proof_progress_key: 'empty' }
        }
        if (req.mode === 'usage') {
          return { status: 'ok', operations: ['read', 'list', 'assign_work'] }
        }
        return { mission_id: 'mission', records: req.mode === 'read' ? [rows.get(`${req.kind}:${req.id}`)!] : [...rows.values()], next_after: null }
      },
      executeOrganizationOperation: async () => ({ status: 'completed', operation_id: 'org-op', result: {}, changes: [] }),
      executeParticipantSemanticOperation: async () => ({ status: 'completed', error: null, result: { saved: true } }),
      originalParticipantOperation: async (opId: string) => ({ state: 'no_committed_effects', operation_id: opId }),
      close: async () => undefined,
    } as unknown as ParticipantMissionOwnerBridge

    const backend = new FakePeerBackend()
    const peerController = new Role1PeerDeliberationController({
      missionId: 'mission',
      runtimeDir: dir,
      backend,
    })

    const callbacksByExec = new Map<string, ParticipantBoundaryCallbacks>()
    const factory: ParticipantBoundaryFactory = {
      create(workspaceRoot, callbacks) {
        callbacksByExec.set(path.basename(workspaceRoot), callbacks)
        return {
          start: async () => undefined,
          stop: async () => undefined,
          waitForFatalBoundaryFence: async () => undefined,
          readManagedParticipantState: async () => ({} as ManagedParticipantState),
        } as unknown as ParticipantNativeExecution
      },
    }

    const host = new ParticipantMissionHost(config, bridge, factory, null, store)
    const control: ParticipantOperationalControl = {
      admit: async (cb) => cb(),
      settle: async (cb) => cb(),
      blocked: () => false,
      quotaOnlyBlocked: () => false,
      quotaSuspended: async () => undefined,
      pauseOperationIdentity: async () => 'pause-op-1',
      isPlannedPause: () => false,
      changed: () => undefined,
    }
    const tools: ParticipantToolOwners = {
      peerDiscuss: peerController,
      inspect: async () => ({}),
      communicate: async () => ({}),
      inputOpportunity: async () => undefined,
      queueStoppedScientificCall: async () => undefined,
      hasPendingStoppedScientificCalls: async () => false,
      deliverStoppedScientificCalls: async () => undefined,
      reconcileInput: async () => undefined,
      responsibilityChanged: async () => undefined,
      organizationChanged: async () => [],
      proofAttention: async () => undefined,
      researchBlock: async () => undefined,
      calculation: async () => ({}),
      stopCalculations: async () => ({ status: 'ready' }),
      calculationMaterials: async () => [],
      formal: async () => ({}),
      formalTools: () => [],
      excludedFormalToolNames: () => [],
    }
    host.installOwners(tools, control)
    await host.initialize()

    const invokeTool = (
      executionId: string,
      call: DynamicToolCall,
      context: GoalEpochOperationContext,
    ) => (host as unknown as {
      tool(executionId: string, call: DynamicToolCall, context: GoalEpochOperationContext): Promise<{ success: boolean; contentItems: Array<{ type: string; text: string }> }>
    }).tool(executionId, call, context)

    const rootCtx = (executionId: string, threadId: string, turnId: string): GoalEpochOperationContext =>
      ({
        signal: new AbortController().signal,
        rootThreadId: threadId,
        callerThreadId: threadId,
        parentThreadId: null,
        depth: 0,
        turnId,
        status: 'root',
        grantId: null,
        assignmentId: null,
        executionId,
      }) as GoalEpochOperationContext

    // 1. Initially SOLO: organization usage does NOT advertise peer_discuss; peer_discuss call returns disabled.
    const soloUsageRes = await invokeTool(
      'exec-role1',
      { threadId: 'thread-role1', turnId: 'turn-s', callId: 'c1', tool: 'rh_mission_organization', namespace: null, arguments: { operation: 'usage', input: {} } },
      rootCtx('exec-role1', 'thread-role1', 'turn-s'),
    )
    const soloUsageBody = JSON.parse(soloUsageRes.contentItems[0]!.text)
    assert.equal(PEER_DISCUSS_ORGANIZATION_OPERATION in soloUsageBody, false)

    // 2. Toggle Mission execution_policy to PAIRED on the exact same incumbent Role1 thread!
    currentCollaboration = PAIRED_POLICY

    // Fresh constructRequest for a new Role1 launch includes PEER_DISCUSS_TOOL_SPEC in dynamicTools.
    const builtRole1 = await (host as unknown as {
      constructRequest(launch: unknown, execId: string, ws: string): Promise<{ request: ManagedParticipantRequest }>
    }).constructRequest(rows.get('launch:launch-role1')!, 'exec-new-role1', role1Ws)
    assert.equal(builtRole1.request.dynamicTools?.some((t) => t.name === PEER_DISCUSS_TOOL_NAME), true)
    assert.ok(builtRole1.request.developerInstructions.includes('Role1 paired strategic peer collaboration is ENABLED'))

    // Incumbent resumed Role1 calls rh_mission_organization operation=peer_discuss (no thread replacement needed!).
    const pairedBeginRes = await invokeTool(
      'exec-role1',
      {
        threadId: 'thread-role1',
        turnId: 'turn-p1',
        callId: 'c2',
        tool: 'rh_mission_organization',
        namespace: null,
        arguments: {
          operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
          input: { operation: 'begin', question: 'Toggle test Q', draft: 'Incumbent draft' },
        },
      },
      rootCtx('exec-role1', 'thread-role1', 'turn-p1'),
    )
    const pairedBeginBody = JSON.parse(pairedBeginRes.contentItems[0]!.text)
    assert.equal(pairedBeginBody.status, 'ok')
    assert.equal(pairedBeginBody.draft_withheld, true)

    // Organization usage now advertises peer_discuss for Role1!
    const pairedUsageRes = await invokeTool(
      'exec-role1',
      { threadId: 'thread-role1', turnId: 'turn-p1', callId: 'c3', tool: 'rh_mission_organization', namespace: null, arguments: { operation: 'usage', input: {} } },
      rootCtx('exec-role1', 'thread-role1', 'turn-p1'),
    )
    const pairedUsageBody = JSON.parse(pairedUsageRes.contentItems[0]!.text)
    assert.equal(PEER_DISCUSS_ORGANIZATION_OPERATION in pairedUsageBody, true)

    // Non-Role1 researcher is hard-refused on both rh_mission_peer_discuss and organization peer_discuss!
    const resDeniedDirect = await invokeTool(
      'exec-researcher',
      { threadId: 'thread-res', turnId: 'turn-r1', callId: 'c4', tool: PEER_DISCUSS_TOOL_NAME, namespace: null, arguments: { operation: 'usage' } },
      rootCtx('exec-researcher', 'thread-res', 'turn-r1'),
    )
    assert.equal(resDeniedDirect.success, false)
    assert.equal(JSON.parse(resDeniedDirect.contentItems[0]!.text).error.code, 'mission_operation_not_allowed')

    const resDeniedOrg = await invokeTool(
      'exec-researcher',
      { threadId: 'thread-res', turnId: 'turn-r1', callId: 'c5', tool: 'rh_mission_organization', namespace: null, arguments: { operation: PEER_DISCUSS_ORGANIZATION_OPERATION, input: { operation: 'usage' } } },
      rootCtx('exec-researcher', 'thread-res', 'turn-r1'),
    )
    assert.equal(resDeniedOrg.success, false)
    assert.equal(JSON.parse(resDeniedOrg.contentItems[0]!.text).error.code, 'mission_operation_not_allowed')

    // Organic helper of Role1 is hard-refused on rh_mission_peer_discuss!
    const helperCtx = {
      signal: new AbortController().signal,
      rootThreadId: 'thread-role1',
      callerThreadId: 'thread-helper-1',
      parentThreadId: 'thread-role1',
      depth: 1,
      turnId: 'turn-p1',
      status: 'active',
      grantId: null,
      assignmentId: null,
      executionId: 'exec-role1',
      internalHelper: true,
    } as GoalEpochOperationContext
    const helperDenied = await invokeTool(
      'exec-role1',
      { threadId: 'thread-helper-1', turnId: 'turn-p1', callId: 'c6', tool: PEER_DISCUSS_TOOL_NAME, namespace: null, arguments: { operation: 'usage' } },
      helperCtx,
    )
    assert.equal(helperDenied.success, false)
    assert.equal(JSON.parse(helperDenied.contentItems[0]!.text).error.code, 'parent_participant_action_required')

    // Before exchange+close, record_strategy is hard-locked under Option 2!
    const blockedBeforeClose = await invokeTool(
      'exec-role1',
      { threadId: 'thread-role1', turnId: 'turn-p1', callId: 'c7-blocked', tool: 'rh_mission', namespace: null, arguments: { operation: 'record_strategy', input: { mission_continuation: 'continue' } } },
      rootCtx('exec-role1', 'thread-role1', 'turn-p1'),
    )
    assert.equal(blockedBeforeClose.success, false)
    assert.equal(JSON.parse(blockedBeforeClose.contentItems[0]!.text).error.code, 'peer_deliberation_required')

    // Complete exchange (with CONCUR) -> close via incumbent organization peer_discuss route!
    backend.responseFn = () => 'Aligned on toggle strategy.\nPEER_VERDICT: CONCUR'
    const pairedExRes = await invokeTool(
      'exec-role1',
      {
        threadId: 'thread-role1',
        turnId: 'turn-p1',
        callId: 'c7-ex',
        tool: 'rh_mission_organization',
        namespace: null,
        arguments: {
          operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
          input: { operation: 'exchange', run_id: pairedBeginBody.run_id, expected_revision: 1, message: 'Merging draft.' },
        },
      },
      rootCtx('exec-role1', 'thread-role1', 'turn-p1'),
    )
    assert.equal(JSON.parse(pairedExRes.contentItems[0]!.text).peer_verdict, 'concur')

    const pairedCloseRes = await invokeTool(
      'exec-role1',
      {
        threadId: 'thread-role1',
        turnId: 'turn-p1',
        callId: 'c7-close',
        tool: 'rh_mission_organization',
        namespace: null,
        arguments: {
          operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
          input: { operation: 'close', run_id: pairedBeginBody.run_id, expected_revision: 2, summary: 'Agreed toggle strategy.' },
        },
      },
      rootCtx('exec-role1', 'thread-role1', 'turn-p1'),
    )
    assert.equal(JSON.parse(pairedCloseRes.contentItems[0]!.text).status, 'closed')

    // Role1 consequential write (record_strategy) in turn-p1 now unlocks and records paired_deliberated provenance!
    const writeRes = await invokeTool(
      'exec-role1',
      { threadId: 'thread-role1', turnId: 'turn-p1', callId: 'c7', tool: 'rh_mission', namespace: null, arguments: { operation: 'record_strategy', input: { mission_continuation: 'continue' } } },
      rootCtx('exec-role1', 'thread-role1', 'turn-p1'),
    )
    assert.equal(writeRes.success, true)
    assert.equal(peerController.readProvenanceLog().at(-1)?.provenance, 'paired_deliberated')

    // 3. Toggle back PAIRED -> SOLO: peer_discuss immediately disables and disappears from organization usage!
    currentCollaboration = SOLO_POLICY
    const toggledOffRes = await invokeTool(
      'exec-role1',
      {
        threadId: 'thread-role1',
        turnId: 'turn-p2',
        callId: 'c8',
        tool: 'rh_mission_organization',
        namespace: null,
        arguments: { operation: PEER_DISCUSS_ORGANIZATION_OPERATION, input: { operation: 'begin', question: 'Q', draft: 'D' } },
      },
      rootCtx('exec-role1', 'thread-role1', 'turn-p2'),
    )
    const toggledOffBody = JSON.parse(toggledOffRes.contentItems[0]!.text)
    assert.equal(toggledOffBody.status, 'disabled')
    assert.equal(toggledOffBody.provenance, 'solo_selected')

    const soloAgainUsage = await invokeTool(
      'exec-role1',
      { threadId: 'thread-role1', turnId: 'turn-p2', callId: 'c9', tool: 'rh_mission_organization', namespace: null, arguments: { operation: 'usage', input: {} } },
      rootCtx('exec-role1', 'thread-role1', 'turn-p2'),
    )
    assert.equal(PEER_DISCUSS_ORGANIZATION_OPERATION in JSON.parse(soloAgainUsage.contentItems[0]!.text), false)

    // Verify PEER_DISCUSS_TOOL_SPEC has no Go-RE2-incompatible lookarounds.
    assert.equal(/\(\?[=!<]/.test(JSON.stringify(PEER_DISCUSS_TOOL_SPEC)), false)
  })
})

// Option 2 Suite 1: Choice 2 Strategic Write Classification matrix + Peer Verdict Parser matrix.
test('Option 2 Suite 1: isRole1StrategicWriteLocked matrix and parsePeerExchangeVerdict edge cases', () => {
  // Verify exact formal review role set.
  assert.deepEqual([...PEER_FORMAL_REVIEW_ROLES].sort(), ['admission_reviewer', 'admitter', 'candidate_a1_reviewer'])

  // Locked strategic writes -> true.
  const lockedCases = [
    { tool: 'rh_mission', operation: 'record_strategy' },
    { tool: 'rh_mission_organization', operation: 'establish_investigation' },
    { tool: 'rh_mission_organization', operation: 'revise_investigation' },
    { tool: 'rh_mission_organization', operation: 'prepare_successor' },
    { tool: 'rh_mission_organization', operation: 'transfer_responsibility' },
    { tool: 'rh_mission_organization', operation: 'transfer_supervision' },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: { role: 'researcher' } },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: { role: 'executive' } },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: { role: 'helper' } },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: { role: 'advisory' } },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: {} },
    { tool: 'rh_mission_organization', operation: 'revise_assignment', targetAssignmentRole: 'researcher' },
    { tool: 'rh_mission_organization', operation: 'revise_assignment', targetAssignmentRole: null },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'responsibility', state: 'suspended' } },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'responsibility', state: 'closed' } },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'assignment', state: 'completed' }, targetAssignmentRole: 'researcher' },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'assignment', state: 'withdrawn' }, targetAssignmentRole: 'admission_reviewer' },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'assignment', state: 'suspended' }, targetAssignmentRole: 'admitter' },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'assignment', state: 'completed' }, targetAssignmentRole: null },
  ]
  for (const subject of lockedCases) {
    assert.equal(isRole1StrategicWriteLocked(subject), true, `expected LOCKED: ${JSON.stringify(subject)}`)
  }

  // Unlocked rote, read-only, maintenance, and formal-review operations -> false.
  const unlockedCases = [
    { tool: 'rh_mission', operation: 'usage' },
    { tool: 'rh_mission', operation: 'orient' },
    { tool: 'rh_mission', operation: 'retrieve' },
    { tool: 'rh_mission', operation: 'record_context' },
    { tool: 'rh_mission', operation: 'record_candidate' },
    { tool: 'rh_mission', operation: 'record_evidence' },
    { tool: 'rh_mission', operation: 'interpret_material' },
    { tool: 'rh_mission_organization', operation: 'usage' },
    { tool: 'rh_mission_organization', operation: 'read' },
    { tool: 'rh_mission_organization', operation: 'list' },
    { tool: 'rh_mission_organization', operation: 'original_operation' },
    { tool: 'rh_mission_organization', operation: 'peer_discuss' },
    { tool: 'rh_mission_organization', operation: 'open_intermediate_admission_case' },
    { tool: 'rh_mission_organization', operation: 'commission_independent_review' },
    { tool: 'rh_mission_organization', operation: 'commission_intermediate_review' },
    { tool: 'rh_mission_organization', operation: 'grant_maintenance' },
    { tool: 'rh_mission_organization', operation: 'revoke_maintenance' },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: { role: 'admission_reviewer' } },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: { role: 'admitter' } },
    { tool: 'rh_mission_organization', operation: 'assign_work', input: { role: 'candidate_a1_reviewer' } },
    { tool: 'rh_mission_organization', operation: 'revise_assignment', targetAssignmentRole: 'admission_reviewer' },
    { tool: 'rh_mission_organization', operation: 'revise_assignment', targetAssignmentRole: 'admitter' },
    { tool: 'rh_mission_organization', operation: 'revise_assignment', targetAssignmentRole: 'candidate_a1_reviewer' },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'assignment', state: 'completed' }, targetAssignmentRole: 'admission_reviewer' },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'assignment', state: 'completed' }, targetAssignmentRole: 'admitter' },
    { tool: 'rh_mission_organization', operation: 'set_work_state', input: { target_kind: 'assignment', state: 'completed' }, targetAssignmentRole: 'candidate_a1_reviewer' },
    { tool: 'rh_mission_research_read', operation: 'retrieve' },
    { tool: 'rh_mission_page', operation: 'read' },
    { tool: 'rh_mission_inspect', operation: 'read' },
    { tool: 'rh_mission_admission_open', operation: 'open' },
    { tool: 'rh_mission_formal_grant', operation: 'resolve_grant' },
    { tool: 'rh_formal_attempt', operation: 'prepare' },
    { tool: 'rh_mission_message', operation: 'send' },
    { tool: PEER_DISCUSS_TOOL_NAME, operation: 'begin' },
  ]
  for (const subject of unlockedCases) {
    assert.equal(isRole1StrategicWriteLocked(subject), false, `expected UNLOCKED: ${JSON.stringify(subject)}`)
  }

  // Verdict parser checks.
  assert.deepEqual(parsePeerExchangeVerdict('Analysis complete.\nPEER_VERDICT: CONCUR'), {
    verdict: 'concur',
    dissentStatement: null,
  })
  assert.deepEqual(parsePeerExchangeVerdict('Need more proof.\n**PEER_VERDICT:** `CONTINUE`'), {
    verdict: 'continue',
    dissentStatement: null,
  })
  assert.deepEqual(parsePeerExchangeVerdict('Omitted footer entirely.'), {
    verdict: 'continue',
    dissentStatement: null,
  })
  assert.deepEqual(parsePeerExchangeVerdict('PEER_VERDICT: MAYBE'), {
    verdict: 'continue',
    dissentStatement: null,
  })
  // Last verdict line wins.
  assert.deepEqual(
    parsePeerExchangeVerdict('Earlier draft said:\nPEER_VERDICT: CONCUR\n\nWait, gap remains.\npeer_verdict: continue'),
    { verdict: 'continue', dissentStatement: null },
  )
  // Dissent with explicit multi-line PEER_DISSENT_STATEMENT.
  assert.deepEqual(
    parsePeerExchangeVerdict(
      'Detailed critique.\nPEER_VERDICT: DISSENT\n**PEER_DISSENT_STATEMENT:** Lemma 4 assumes uniform convergence.\nAlso missing p=2 check.',
    ),
    {
      verdict: 'dissent',
      dissentStatement: 'Lemma 4 assumes uniform convergence.\nAlso missing p=2 check.',
    },
  )
  // Dissent without explicit statement falls back to trimmed text (capped at 4000 chars).
  const longDissent = 'X'.repeat(4500) + '\nPEER_VERDICT: DISSENT'
  const parsedLong = parsePeerExchangeVerdict(longDissent)
  assert.equal(parsedLong.verdict, 'dissent')
  assert.equal(parsedLong.dissentStatement?.length, 4000)
})

async function createOption2HostHarness(
  dir: string,
  initialCollaboration: Role1CollaborationPolicy,
  backend: FakePeerBackend,
  strategyRevisionRef: { rev: number } = { rev: 2 },
) {
  const repoRoot = path.join(dir, 'release')
  const goalsRoot = path.join(dir, 'goals')
  const role1Ws = path.join(goalsRoot, 'exec-role1')
  await fs.promises.mkdir(role1Ws, { recursive: true })

  const instructionRoot = path.join(repoRoot, 'docs/systems/mathematical_research/Instructions')
  for (const name of [
    'AGENTS.md',
    'executive/AGENTS.md',
    'executive/role1/AGENTS.md',
    'executive/investigation/AGENTS.md',
    'Researcher.md',
    'Helper.md',
    'Restricted_Review.md',
    'Grounding_Discovery_And_Capabilities.md',
    'Admitted_Result_Closeout.md',
  ]) {
    const target = path.join(instructionRoot, name)
    await fs.promises.mkdir(path.dirname(target), { recursive: true })
    await fs.promises.writeFile(target, `Fixture: ${name}`)
  }

  let currentCollaboration: Role1CollaborationPolicy = initialCollaboration
  const orgWrites: Array<{ operation: string; input: JsonObject }> = []
  const semanticOps: Array<{ operation: string; input: JsonObject }> = []
  const rows = new Map<string, { record_kind: string; record_id: string; revision: number; payload_digest: string; document: JsonObject }>()
  const setRow = (kind: string, id: string, doc: JsonObject, revision = 1) =>
    rows.set(`${kind}:${id}`, {
      record_kind: kind,
      record_id: id,
      revision,
      payload_digest: createHash('sha256').update(JSON.stringify({ kind, id, revision, doc })).digest('hex'),
      document: { record_id: id, ...doc },
    })

  setRow('responsibility', 'mission.role1', {
    role: 'role1',
    mandate: 'Lead RH strategy.',
    parent_responsibility_id: null,
    lifecycle: 'active',
    current_holder_participant_id: 'p-role1',
  })
  setRow('participant', 'p-role1', {
    role: 'role1',
    status: 'active',
    execution_state: 'running',
    responsibility_id: 'mission.role1',
    assignment_id: null,
  })
  setRow('launch', 'launch-role1', {
    state: 'materialized',
    purpose: 'initial',
    participant_id: 'p-role1',
    execution_id: 'exec-role1',
    native_thread_id: 'thread-role1',
    target_kind: 'responsibility',
    target_id: 'mission.role1',
  })
  setRow('responsibility', 'resp.inv.1', {
    role: 'executive',
    mandate: 'Investigate line A.',
    parent_responsibility_id: 'mission.role1',
    lifecycle: 'active',
    current_holder_participant_id: 'p-exec-1',
  })
  setRow('participant', 'p-exec-1', {
    role: 'executive',
    status: 'active',
    execution_state: 'running',
    responsibility_id: 'resp.inv.1',
    assignment_id: null,
  })
  setRow('assignment', 'assign.res.1', {
    role: 'researcher',
    instructions: 'Check lemma A.',
    lifecycle: 'active',
    parent_assignment_id: null,
    current_holder_participant_id: 'p-res-1',
    responsibility_id: 'resp.inv.1',
  })
  setRow('participant', 'p-res-1', {
    role: 'researcher',
    status: 'active',
    execution_state: 'running',
    responsibility_id: 'resp.inv.1',
    assignment_id: 'assign.res.1',
  })
  setRow('assignment', 'assign.rev.1', {
    role: 'admission_reviewer',
    instructions: 'Review intermediate claim.',
    lifecycle: 'active',
    parent_assignment_id: null,
    current_holder_participant_id: 'p-rev-1',
    responsibility_id: 'mission.role1',
  })
  setRow('participant', 'p-rev-1', {
    role: 'admission_reviewer',
    status: 'active',
    execution_state: 'running',
    responsibility_id: 'mission.role1',
    assignment_id: 'assign.rev.1',
  })

  const operations = ['orient', 'retrieve', 'record_context', 'record_candidate', 'record_strategy']
  const config = {
    runtimeDir: dir,
    statePath: path.join(dir, 'legacy.json'),
    goalsRoot,
    repoRoot,
    projectId: 'project.riemann_hypothesis',
    missionId: 'mission',
    pollIntervalMs: 10,
    expectedModelProvider: 'openai',
    expectedModelRuntime: 'codex',
    expectedModel: 'gpt-6.2-astra',
    reasoningEffort: 'ultra',
    helperReasoningEffort: 'high',
    missionModelProjection: {
      semanticRequestSchemaVersion: 'mathematical_research.mission_semantic_request.v1',
      inputSchema: {
        type: 'object',
        properties: { operation: { enum: ['usage', ...operations] }, input: { type: 'object' } },
        required: ['operation', 'input'],
        additionalProperties: false,
      },
      usageIndex: { status: 'ok', semantic_operation_count: operations.length, operations: [] },
      operationGuides: { record_strategy: { operation: 'record_strategy' }, record_context: { operation: 'record_context' } },
    },
    researchReadRequestSchema: { type: 'object', additionalProperties: true },
    admissionRequestSchema: { type: 'object', additionalProperties: true },
  } as unknown as MissionHostConfig

  const store = new ParticipantStateStore(path.join(dir, 'participants.json'), 'mission')
  await store.load()
  await store.update((state) => {
    state.executions['exec-role1'] = {
      participantId: 'p-role1',
      executionId: 'exec-role1',
      nativeThreadId: 'thread-role1',
      nativeCustodyId: 'custody-role1-1',
      nativeCodeModeCollections: {},
      closedNativeCustodies: {},
      launchId: 'launch-role1',
      dispatchId: 'd1',
      responsibilityId: 'mission.role1',
      assignmentId: null,
      role: 'role1',
      workspaceRoot: role1Ws,
      phase: 'running',
      request: {
        executionId: 'exec-role1',
        mode: 'goal',
        objective: 'Lead RH strategy.',
        developerInstructions: 'Role1 opening.',
        dynamicTools: [PEER_DISCUSS_TOOL_SPEC],
        environments: [{ environmentId: 'local', cwd: role1Ws }],
      },
      originalOperationId: 'op-d1',
      dispatchRequest: {},
      formalGrant: null,
      observationIncarnations: [],
      openingPortions: [],
      disposition: 'continue',
      failure: null,
      lastNativeState: null,
      createdAt: '2026-10-29T00:00:00Z',
      updatedAt: '2026-10-29T00:00:00Z',
    }
  })

  const bridge = {
    hostSnapshot: async () => {
      const snap = makeHostSnapshot(currentCollaboration)
      const cs = snap.current_state as JsonObject
      const strat = cs.strategy as JsonObject
      const ref = strat.reference as JsonObject
      ref.revision = strategyRevisionRef.rev
      const eo = snap.executive_orientation as JsonObject
      const curStrat = eo.current_strategy as JsonObject
      curStrat.handle = `strategy:strategy.fixture@${strategyRevisionRef.rev}`
      return snap
    },
    admitParticipantRuntime: async () => ({
      status: 'admitted',
      mission_id: 'mission',
      writer_epoch: 2,
      writer_owner: 'mission-runtime:mission',
      writer_creation_basis: 'same-principal-continuation',
      project_commit: 9,
      current_root_digest: 'a'.repeat(64),
      canonical_authority_digest: 'c'.repeat(64),
    }),
    readOrganization: async (req: { mode: string; kind?: string; id?: string; request?: { operation_id?: string } }) => {
      if (req.mode === 'mission_execution') {
        return {
          mission_id: 'mission',
          effective: true,
          lifecycle: 'active',
          mission_continuation: 'continue',
          admitted_result: null,
          open_a1: [],
          proof_progress_key: 'empty',
        }
      }
      if (req.mode === 'usage') {
        return { status: 'ok', operations: ['read', 'list', 'assign_work'] }
      }
      if (req.mode === 'prepare_operation') {
        return {
          state: 'prepared',
          operation_id: req.request?.operation_id ?? 'prep-op',
          proposed_changes: [],
        }
      }
      return {
        mission_id: 'mission',
        records: req.mode === 'read' ? [rows.get(`${req.kind}:${req.id}`)!] : [...rows.values()],
        next_after: null,
      }
    },
    executeOrganizationOperation: async (req: { operation_id: string; operation: string; input: JsonObject }) => {
      orgWrites.push({ operation: req.operation, input: req.input })
      return { status: 'completed', operation_id: req.operation_id, result: { ok: true }, changes: [] }
    },
    executeParticipantSemanticOperation: async (req: { operation: string; input: JsonObject }) => {
      semanticOps.push({ operation: req.operation, input: req.input })
      if (req.operation === 'orient') {
        return { status: 'ok', operation: 'orient', strategy_handle: `strategy:strategy.fixture@${strategyRevisionRef.rev}` }
      }
      if (req.operation === 'record_strategy') {
        strategyRevisionRef.rev += 1
      }
      return { status: 'completed', error: null, result: { saved: true, strategy_revision: strategyRevisionRef.rev } }
    },
    originalParticipantOperation: async (opId: string) => ({ state: 'no_committed_effects', operation_id: opId }),
    close: async () => undefined,
  } as unknown as ParticipantMissionOwnerBridge

  const pauseRequests: Array<{ reason: string; detail: JsonObject }> = []
  const peerController = new Role1PeerDeliberationController({
    missionId: 'mission',
    runtimeDir: dir,
    backend,
    requestPause: async (reason, detail) => {
      pauseRequests.push({ reason, detail })
    },
  })

  const factory: ParticipantBoundaryFactory = {
    create() {
      return {
        start: async () => undefined,
        stop: async () => undefined,
        waitForFatalBoundaryFence: async () => undefined,
        readManagedParticipantState: async () => ({} as ManagedParticipantState),
      } as unknown as ParticipantNativeExecution
    },
  }

  let controlBlocked = false
  const host = new ParticipantMissionHost(config, bridge, factory, null, store)
  const control: ParticipantOperationalControl = {
    admit: async (cb) => cb(),
    settle: async (cb) => cb(),
    blocked: () => controlBlocked,
    quotaOnlyBlocked: () => false,
    quotaSuspended: async () => undefined,
    pauseOperationIdentity: async () => 'pause-op-1',
    isPlannedPause: () => false,
    changed: () => undefined,
  }
  const tools: ParticipantToolOwners = {
    peerDiscuss: peerController,
    inspect: async () => ({}),
    communicate: async () => ({}),
    inputOpportunity: async () => undefined,
    queueStoppedScientificCall: async () => undefined,
    hasPendingStoppedScientificCalls: async () => false,
    deliverStoppedScientificCalls: async () => undefined,
    reconcileInput: async () => undefined,
    responsibilityChanged: async () => undefined,
    organizationChanged: async () => [],
    proofAttention: async () => undefined,
    researchBlock: async () => undefined,
    calculation: async () => ({}),
    stopCalculations: async () => ({ status: 'ready' }),
    calculationMaterials: async () => [],
    formal: async () => ({}),
    formalTools: () => [],
    excludedFormalToolNames: () => [],
  }
  host.installOwners(tools, control)
  await host.initialize()

  const invokeRole1 = (
    turnId: string,
    callId: string,
    tool: string,
    args: JsonObject,
  ) =>
    (host as unknown as {
      tool(
        executionId: string,
        call: DynamicToolCall,
        context: GoalEpochOperationContext,
      ): Promise<{ success: boolean; contentItems: Array<{ type: string; text: string }> }>
    }).tool(
      'exec-role1',
      { threadId: 'thread-role1', turnId, callId, tool, namespace: null, arguments: args },
      {
        signal: new AbortController().signal,
        rootThreadId: 'thread-role1',
        callerThreadId: 'thread-role1',
        parentThreadId: null,
        depth: 0,
        turnId,
        status: 'root',
        grantId: null,
        assignmentId: null,
        executionId: 'exec-role1',
      } as GoalEpochOperationContext,
    )

  return {
    host,
    peerController,
    orgWrites,
    semanticOps,
    pauseRequests,
    rows,
    setRow,
    store,
    invokeRole1,
    setCollaboration: (next: Role1CollaborationPolicy) => { currentCollaboration = next },
    setBlocked: (blocked: boolean) => { controlBlocked = blocked },
  }
}

// Option 2 Suite 2: Hard write-gate enforcement in real ParticipantMissionHost, convergence, commit window, and auto re-lock.
test('Option 2 Suite 2: Host enforces strategic write lock, allows rote/review writes, requires convergence, unlocks commit window, and auto re-locks on next turn', async () => {
  await withTempDir('rh-peer-opt2-gate-', async (dir) => {
    const backend = new FakePeerBackend()
    const h = await createOption2HostHarness(dir, PAIRED_POLICY, backend)

    // 1. orient in paired mode surfaces role1_paired_collaboration with strategic_writes_locked: true.
    const orientLocked = await h.invokeRole1('turn-1', 'o1', 'rh_mission', { operation: 'orient', input: {} })
    assert.equal(orientLocked.success, true)
    const orientLockedBody = JSON.parse(orientLocked.contentItems[0]!.text)
    assert.equal(orientLockedBody.role1_paired_collaboration.mode, 'paired')
    assert.equal(orientLockedBody.role1_paired_collaboration.strategic_writes_locked, true)
    assert.equal(orientLockedBody.role1_paired_collaboration.authorized_run_id, null)

    // 2. Strategic writes BEFORE split-merge are hard-rejected with peer_deliberation_required and ZERO bridge dispatch!
    for (const [callId, tool, args] of [
      ['blk-strat', 'rh_mission', { operation: 'record_strategy', input: { mission_continuation: 'continue' } }],
      ['blk-assign-res', 'rh_mission_organization', { operation: 'assign_work', input: { role: 'researcher', instructions: 'Run experiment' } }],
      ['blk-est-inv', 'rh_mission_organization', { operation: 'establish_investigation', input: { mandate: 'New line' } }],
      ['blk-rev-assign', 'rh_mission_organization', { operation: 'revise_assignment', input: { assignment_id: 'assign.res.1', instructions: 'Change direction' } }],
      ['blk-stop-line', 'rh_mission_organization', { operation: 'set_work_state', input: { target_kind: 'assignment', target_id: 'assign.res.1', state: 'withdrawn' } }],
      ['blk-stop-inv', 'rh_mission_organization', { operation: 'set_work_state', input: { target_kind: 'responsibility', target_id: 'resp.inv.1', state: 'suspended' } }],
    ] as const) {
      const res = await h.invokeRole1('turn-1', callId, tool, args as JsonObject)
      assert.equal(res.success, false, `expected ${callId} rejected`)
      const body = JSON.parse(res.contentItems[0]!.text)
      assert.equal(body.status, 'rejected')
      assert.equal(body.error.code, 'peer_deliberation_required')
      assert.equal(body.error.outcome, 'not_executed')
      assert.ok(body.correction.next_call)
      assert.ok(body.correction.incumbent_fallback_call)
    }
    assert.equal(h.orgWrites.length, 0)
    assert.equal(h.semanticOps.filter((op) => op.operation === 'record_strategy').length, 0)

    // 3. Rote & formal-review writes SUCCEED while locked!
    const roteCtx = await h.invokeRole1('turn-1', 'ok-ctx', 'rh_mission', { operation: 'record_context', input: { note: 'Synthesis note' } })
    assert.equal(roteCtx.success, true)
    const revAssign = await h.invokeRole1('turn-1', 'ok-rev-assign', 'rh_mission_organization', {
      operation: 'assign_work',
      input: { role: 'admission_reviewer', instructions: 'Review claim' },
    })
    assert.equal(revAssign.success, true)
    const revRevise = await h.invokeRole1('turn-1', 'ok-rev-revise', 'rh_mission_organization', {
      operation: 'revise_assignment',
      input: { assignment_id: 'assign.rev.1', instructions: 'Clarify review scope' },
    })
    assert.equal(revRevise.success, true)
    const revComplete = await h.invokeRole1('turn-1', 'ok-rev-close', 'rh_mission_organization', {
      operation: 'set_work_state',
      input: { target_kind: 'assignment', target_id: 'assign.rev.1', state: 'completed' },
    })
    assert.equal(revComplete.success, true)
    const maintGrant = await h.invokeRole1('turn-1', 'ok-maint', 'rh_mission_organization', {
      operation: 'grant_maintenance',
      input: { responsibility_id: 'resp.inv.1' },
    })
    assert.equal(maintGrant.success, true)
    assert.equal(h.orgWrites.length, 4)

    // 4. begin alone keeps strategic writes LOCKED; close before exchange fails with peer_exchange_required!
    backend.responseFn = () => 'Independent peer take: test Selmer obstruction first.'
    const beginRes = await h.invokeRole1('turn-1', 'b1', PEER_DISCUSS_TOOL_NAME, {
      operation: 'begin',
      question: 'Prioritize line A or line B?',
      draft: 'Role1 draft: pivot to line B.',
    })
    const beginBody = JSON.parse(beginRes.contentItems[0]!.text)
    assert.equal(beginBody.status, 'ok')
    assert.equal(beginBody.parallel_split_attached, false)
    assert.ok(backend.prompts[0]!.text.includes('Exact fixture mathematical objective'))
    assert.ok(backend.prompts[0]!.text.includes('RH statement.'))
    assert.ok(backend.prompts[0]!.text.includes('"operation":"orient","input":{}'))
    assert.ok(!backend.prompts[0]!.text.includes('canonical_authority_digest'))
    const runId = String(beginBody.run_id)

    const closeBeforeExchange = await h.invokeRole1('turn-1', 'cl-early', PEER_DISCUSS_TOOL_NAME, {
      operation: 'close',
      run_id: runId,
      expected_revision: 1,
      summary: 'Trying to skip exchange.',
    })
    assert.equal(JSON.parse(closeBeforeExchange.contentItems[0]!.text).error.code, 'peer_exchange_required')

    const stratAfterBegin = await h.invokeRole1('turn-1', 'blk-after-begin', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(stratAfterBegin.success, false)
    assert.equal(JSON.parse(stratAfterBegin.contentItems[0]!.text).error.code, 'peer_deliberation_required')
    assert.equal(JSON.parse(stratAfterBegin.contentItems[0]!.text).open_run.run_id, runId)

    // 5. Exchange returning CONTINUE (or missing verdict) with rounds remaining -> close fails with peer_convergence_required!
    backend.responseFn = () => 'Line B lacks a local-global bridge; clarify hypothesis 2.\nPEER_VERDICT: CONTINUE'
    const ex1 = await h.invokeRole1('turn-1', 'ex1', PEER_DISCUSS_TOOL_NAME, {
      operation: 'exchange',
      run_id: runId,
      expected_revision: 1,
      message: 'Comparing my line B draft against your Selmer note.',
    })
    const ex1Body = JSON.parse(ex1.contentItems[0]!.text)
    assert.equal(ex1Body.peer_verdict, 'continue')
    assert.equal(ex1Body.can_close, false)

    const closeBeforeConcur = await h.invokeRole1('turn-1', 'cl-noconcur', PEER_DISCUSS_TOOL_NAME, {
      operation: 'close',
      run_id: runId,
      expected_revision: 2,
      summary: 'Shutting down prematurely.',
    })
    const closeNoConcurBody = JSON.parse(closeBeforeConcur.contentItems[0]!.text)
    assert.equal(closeNoConcurBody.error.code, 'peer_convergence_required')
    assert.equal(closeNoConcurBody.error.rounds_remaining, 1)

    // 6. Exchange returning CONCUR -> close succeeds (resolution='agreed') -> strategic writes UNLOCK for turn-1!
    backend.responseFn = () => 'Hypothesis 2 bridge addresses my objection.\nPEER_VERDICT: CONCUR'
    const ex2 = await h.invokeRole1('turn-1', 'ex2', PEER_DISCUSS_TOOL_NAME, {
      operation: 'exchange',
      run_id: runId,
      expected_revision: 2,
      message: 'Adding explicit local-global bridge discriminator to line B.',
    })
    const ex2Body = JSON.parse(ex2.contentItems[0]!.text)
    assert.equal(ex2Body.peer_verdict, 'concur')
    assert.equal(ex2Body.can_close, true)

    const closed = await h.invokeRole1('turn-1', 'cl-ok', PEER_DISCUSS_TOOL_NAME, {
      operation: 'close',
      run_id: runId,
      expected_revision: 3,
      summary: 'Agreed to pivot to line B with explicit bridge test.',
    })
    const closedBody = JSON.parse(closed.contentItems[0]!.text)
    assert.equal(closedBody.status, 'closed')
    assert.equal(closedBody.resolution, 'agreed')

    // orient now reports strategic_writes_locked: false and authorized_run_id = runId.
    const orientUnlocked = await h.invokeRole1('turn-1', 'o2', 'rh_mission', { operation: 'orient', input: {} })
    const orientUnlockedBody = JSON.parse(orientUnlocked.contentItems[0]!.text)
    assert.equal(orientUnlockedBody.role1_paired_collaboration.strategic_writes_locked, false)
    assert.equal(orientUnlockedBody.role1_paired_collaboration.authorized_run_id, runId)

    // Multiple strategic writes succeed within turn-1 commit window!
    const stratOk = await h.invokeRole1('turn-1', 'ok-strat', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(stratOk.success, true)
    const assignOk = await h.invokeRole1('turn-1', 'ok-assign-res', 'rh_mission_organization', {
      operation: 'assign_work',
      input: { role: 'researcher', instructions: 'Run bridge discriminator' },
    })
    assert.equal(assignOk.success, true)
    const stopOk = await h.invokeRole1('turn-1', 'ok-stop-old', 'rh_mission_organization', {
      operation: 'set_work_state',
      input: { target_kind: 'assignment', target_id: 'assign.res.1', state: 'withdrawn' },
    })
    assert.equal(stopOk.success, true)

    const persistedRun = h.peerController.readRun(runId)!
    assert.equal(persistedRun.committedOperations?.length, 3)

    // 7. Next turn (turn-2) AUTOMATICALLY RE-LOCKS strategic writes!
    const orientRelocked = await h.invokeRole1('turn-2', 'o3', 'rh_mission', { operation: 'orient', input: {} })
    assert.equal(JSON.parse(orientRelocked.contentItems[0]!.text).role1_paired_collaboration.strategic_writes_locked, true)

    const relockedStrat = await h.invokeRole1('turn-2', 'blk-turn2', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(relockedStrat.success, false)
    assert.equal(JSON.parse(relockedStrat.contentItems[0]!.text).error.code, 'peer_deliberation_required')
  })
})

// Option 2 Suite 3: Dissent at max_rounds without deadlock veto + verbatim peer_final_dissent preservation.
test('Option 2 Suite 3: resolves dissent at max_rounds without deadlock veto and preserves verbatim peer_final_dissent', async () => {
  await withTempDir('rh-peer-opt2-dissent-', async (dir) => {
    const backend = new FakePeerBackend()
    const h = await createOption2HostHarness(dir, PAIRED_POLICY, backend)

    backend.responseFn = () => 'Independent analysis: focus on p-adic L-function.'
    const beginBody = JSON.parse(
      (await h.invokeRole1('turn-1', 'b1', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Should we invest in spectral line C?',
        draft: 'Draft: yes, invest in spectral line C.',
      })).contentItems[0]!.text,
    )
    const runId = String(beginBody.run_id)

    // Round 2 (rounds remaining = 1): even if peer says DISSENT, Role1 must address objection in remaining round!
    backend.responseFn = () =>
      'I disagree with spectral line C.\nPEER_VERDICT: DISSENT\nPEER_DISSENT_STATEMENT: Spectral trace formula has unproved error bound.'
    const ex1Body = JSON.parse(
      (await h.invokeRole1('turn-1', 'e1', PEER_DISCUSS_TOOL_NAME, {
        operation: 'exchange',
        run_id: runId,
        expected_revision: 1,
        message: 'Spectral line C has promising numerics.',
      })).contentItems[0]!.text,
    )
    assert.equal(ex1Body.peer_verdict, 'dissent')
    assert.equal(ex1Body.can_close, false)

    const earlyDissentClose = JSON.parse(
      (await h.invokeRole1('turn-1', 'cl-early', PEER_DISCUSS_TOOL_NAME, {
        operation: 'close',
        run_id: runId,
        expected_revision: 2,
        summary: 'Closing early despite remaining round.',
        unresolved_disagreements: ['Peer doubts error bound'],
      })).contentItems[0]!.text,
    )
    assert.equal(earlyDissentClose.error.code, 'peer_convergence_required')

    // Round 3 (max_rounds = 3 reached): peer maintains verbatim DISSENT.
    const exactVerbatimDissent = 'Spectral trace formula lacks an unconditional remainder bound for conductor > 10^6.'
    backend.responseFn = () =>
      `Still unconvinced after reply.\nPEER_VERDICT: DISSENT\nPEER_DISSENT_STATEMENT: ${exactVerbatimDissent}`
    const ex2Body = JSON.parse(
      (await h.invokeRole1('turn-1', 'e2', PEER_DISCUSS_TOOL_NAME, {
        operation: 'exchange',
        run_id: runId,
        expected_revision: 2,
        message: 'We will gate line C behind an explicit remainder-bound check first.',
      })).contentItems[0]!.text,
    )
    assert.equal(ex2Body.peer_verdict, 'dissent')
    assert.equal(ex2Body.can_close, true)
    assert.equal(ex2Body.rounds_remaining, 0)

    // Close without unresolved_disagreements -> rejected with peer_dissent_acknowledgment_required!
    const missingAck = JSON.parse(
      (await h.invokeRole1('turn-1', 'cl-noack', PEER_DISCUSS_TOOL_NAME, {
        operation: 'close',
        run_id: runId,
        expected_revision: 3,
        summary: 'Proceeding with gated spectral line C.',
      })).contentItems[0]!.text,
    )
    assert.equal(missingAck.error.code, 'peer_dissent_acknowledgment_required')

    const emptyAck = JSON.parse(
      (await h.invokeRole1('turn-1', 'cl-emptyack', PEER_DISCUSS_TOOL_NAME, {
        operation: 'close',
        run_id: runId,
        expected_revision: 3,
        summary: 'Proceeding with gated spectral line C.',
        unresolved_disagreements: [],
      })).contentItems[0]!.text,
    )
    assert.equal(emptyAck.error.code, 'peer_dissent_acknowledgment_required')

    // Close WITH non-empty unresolved_disagreements -> succeeds with resolved_with_dissent + verbatim peer_final_dissent!
    const closedBody = JSON.parse(
      (await h.invokeRole1('turn-1', 'cl-ok', PEER_DISCUSS_TOOL_NAME, {
        operation: 'close',
        run_id: runId,
        expected_revision: 3,
        summary: 'Proceeding with gated spectral line C despite peer dissent.',
        unresolved_disagreements: ['Peer believes remainder bound blocks line C'],
      })).contentItems[0]!.text,
    )
    assert.equal(closedBody.status, 'closed')
    assert.equal(closedBody.resolution, 'resolved_with_dissent')
    assert.equal(closedBody.peer_final_dissent, exactVerbatimDissent)

    const savedRun = h.peerController.readRun(runId)!
    assert.equal(savedRun.resolution, 'resolved_with_dissent')
    assert.equal(savedRun.peerFinalDissent, exactVerbatimDissent)

    // Strategic write UNLOCKS cleanly (no deadlock veto!).
    const stratOk = await h.invokeRole1('turn-1', 'w1', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(stratOk.success, true)
  })
})

// Option 2 Suite 4: 1A Parallel Auto-Split, deduplication, seamless begin attachment (zero duplicate blind call),
// pause cancellation preserving peerSessionId, Host auto-split trigger signals, and v1 backward compatibility.
test('Option 2 Suite 4: 1A parallel auto-split attaches seamlessly on begin, deduplicates, handles pause/v1-load, and wires Host triggers', async () => {
  await withTempDir('rh-peer-opt2-split-', async (dir) => {
    // 4a. Verify backward compatibility when loading a legacy v1 file without pendingSplits/lastAutoSplitCutByHolder.
    const legacyStatePath = path.join(dir, 'role1-peer-deliberations.json')
    await fs.promises.writeFile(
      legacyStatePath,
      JSON.stringify({ version: 1, missionId: 'mission.split', holders: {}, runs: {}, turnMarkers: {}, provenanceLog: [] }),
    )

    let resolvePrompt!: (value: { text: string; stopReason: string }) => void
    let promptGate: Promise<{ text: string; stopReason: string }> | null = null
    const backend = new FakePeerBackend()
    const origPrompt = backend.prompt.bind(backend)
    backend.prompt = async (sessionId: string, text: string) => {
      if (promptGate) {
        backend.prompts.push({ sessionId, text })
        const p = promptGate
        promptGate = null
        return p
      }
      return origPrompt(sessionId, text)
    }

    const controller = new Role1PeerDeliberationController({
      missionId: 'mission.split',
      runtimeDir: dir,
      backend,
    })

    // Start a slow background parallel split on proof_progress.
    promptGate = new Promise((resolve) => { resolvePrompt = resolve })
    const s1 = await controller.startParallelSplit({
      holderGeneration: CALLER_A.participantId,
      caller: CALLER_A,
      policy: PAIRED_POLICY,
      storeCut: SAMPLE_STORE_CUT,
      cutFingerprint: 'fp-proof-1',
      triggerKind: 'proof_progress',
      triggerSummary: 'New A1 candidate opened',
    })
    assert.equal(s1.status, 'started')
    assert.ok(s1.splitId)

    // Repeated call while running deduplicates with already_active (ZERO duplicate Gemini call!).
    const dupWhileRunning = await controller.startParallelSplit({
      holderGeneration: CALLER_A.participantId,
      caller: CALLER_A,
      policy: PAIRED_POLICY,
      storeCut: SAMPLE_STORE_CUT,
      cutFingerprint: 'fp-proof-1',
      triggerKind: 'proof_progress',
      triggerSummary: 'New A1 candidate opened',
    })
    assert.equal(dupWhileRunning.status, 'already_active')
    assert.equal(dupWhileRunning.splitId, s1.splitId)

    // Role1 calls begin WHILE split is still running -> awaits the in-flight split and attaches with ZERO 2nd prompt!
    const secretDraft = 'ROLE1_PRIVATE_DRAFT_PARALLEL_42'
    let clockMs = 0
    const timings = new ParticipantTimings(() => clockMs)
    const beginPromise = controller.execute(
      {
        operation: 'begin',
        question: 'How should we triage the new A1 candidate?',
        draft: secretDraft,
        store_refs: ['candidate:c-9@1'],
      },
      { caller: CALLER_A, turnId: 'turn-1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT, timings },
    )
    await new Promise<void>((resolve) => setImmediate(resolve))
    clockMs = 450
    resolvePrompt({ text: 'Parallel blind Gemini assessment: verify Lemma 7 hypothesis first.', stopReason: 'end_turn' })
    const beginRes = await beginPromise
    const stages = timings.snapshot()
    assert.equal(stages.peer_split_wait?.wall_inclusive_seconds, 0.45)
    assert.equal(stages.peer_begin?.wall_inclusive_seconds, 0.45)
    assert.equal(stages.peer_session, undefined)
    assert.equal(stages.peer_prompt, undefined)
    assert.equal(beginRes.status, 'ok')
    assert.equal(beginRes.parallel_split_attached, true)
    assert.equal(beginRes.split_id, s1.splitId)
    assert.equal(beginRes.draft_withheld, true)
    assert.equal(beginRes.peer_independent_draft, 'Parallel blind Gemini assessment: verify Lemma 7 hypothesis first.')
    assert.equal(backend.prompts.length, 1, 'must NOT issue a second blind Gemini prompt on attached split')
    assert.equal(backend.prompts[0]!.text.includes(secretDraft), false)
    assert.equal(controller.readSplit(s1.splitId!)?.status, 'attached')

    // Deduplication after completion/attachment returns already_completed.
    const dupAfterAttach = await controller.startParallelSplit({
      holderGeneration: CALLER_A.participantId,
      caller: CALLER_A,
      policy: PAIRED_POLICY,
      storeCut: SAMPLE_STORE_CUT,
      cutFingerprint: 'fp-proof-1',
      triggerKind: 'proof_progress',
      triggerSummary: 'New A1 candidate opened',
    })
    assert.equal(dupAfterAttach.status, 'already_completed')

    // Exchange 1 on attached parallel split reveals BOTH Role1's question, store_refs, AND withheld draft!
    backend.responseFn = () => 'Confirmed.\nPEER_VERDICT: CONCUR'
    const ex1 = await controller.execute(
      { operation: 'exchange', run_id: String(beginRes.run_id), expected_revision: 1, message: 'Let us compare.' },
      { caller: CALLER_A, turnId: 'turn-1', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(ex1.status, 'ok')
    assert.equal(ex1.draft_revealed, true)
    assert.ok(backend.prompts[1]!.text.includes(secretDraft))
    assert.ok(backend.prompts[1]!.text.includes('How should we triage the new A1 candidate?'))
    assert.ok(backend.prompts[1]!.text.includes('candidate:c-9@1'))

    // Pause mid-split cancels cleanly (status='interrupted') AND preserves peerSessionId!
    const savedSessionId = controller.readRun(String(beginRes.run_id))!.peerSessionId
    promptGate = new Promise(() => { /* intentionally never resolves until pause aborts */ })
    const s2 = await controller.startParallelSplit({
      holderGeneration: CALLER_A.participantId,
      caller: CALLER_A,
      policy: PAIRED_POLICY,
      storeCut: SAMPLE_STORE_CUT,
      cutFingerprint: 'fp-line-2',
      triggerKind: 'line_transition',
      triggerSummary: 'Researcher line completed',
    })
    assert.equal(s2.status, 'started')
    // Yield microtasks so ensureSession completes and prompt begins.
    await new Promise((r) => setTimeout(r, 15))
    await controller.pause()
    assert.equal(backend.cancelled >= 1, true)
    assert.equal(controller.readSplit(s2.splitId!)?.status, 'interrupted')

    // Cold reload verifies peerSessionId is preserved and a new split resumes the exact session.
    const backend2 = new FakePeerBackend()
    const controller2 = new Role1PeerDeliberationController({
      missionId: 'mission.split',
      runtimeDir: dir,
      backend: backend2,
    })
    const s3 = await controller2.startParallelSplit({
      holderGeneration: CALLER_A.participantId,
      caller: CALLER_A,
      policy: PAIRED_POLICY,
      storeCut: SAMPLE_STORE_CUT,
      cutFingerprint: 'fp-resume-3',
      triggerKind: 'mission_resumed',
      triggerSummary: 'Resumed after pause',
    })
    assert.equal(s3.status, 'started')
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(controller2.readSplit(s3.splitId!)?.status, 'ready')
    assert.equal(backend2.sessionRequests[0]!.existingSessionId, savedSessionId)

    // Failed split falls back gracefully on begin to a fresh backend call once (succeeding if backend recovered).
    backend2.nextError = new Error('Transient peer error during background split')
    const sFail = await controller2.startParallelSplit({
      holderGeneration: CALLER_A.participantId,
      caller: CALLER_A,
      policy: PAIRED_POLICY,
      storeCut: SAMPLE_STORE_CUT,
      cutFingerprint: 'fp-fail-4',
      triggerKind: 'proof_progress',
      triggerSummary: 'Transient error cut',
    })
    assert.equal(sFail.status, 'started')
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(controller2.readSplit(sFail.splitId!)?.status, 'failed')
    assert.equal(controller2.readSplit(sFail.splitId!)?.errorCode, 'peer_backend_error')
    const fallbackBegin = await controller2.execute(
      { operation: 'begin', question: 'Recover after failed split', draft: 'Draft after fail' },
      { caller: CALLER_A, turnId: 'turn-recover', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(fallbackBegin.status, 'ok')
    assert.equal(fallbackBegin.parallel_split_attached, false)

    // 4b. Host-level 1A auto-split trigger via ParticipantMissionHost.maybeTriggerRole1AutoSplit.
    await withTempDir('rh-peer-opt2-host-split-', async (hostDir) => {
      const hostBackend = new FakePeerBackend()
      hostBackend.responseFn = () => 'Host auto-split independent assessment.'
      const h = await createOption2HostHarness(hostDir, PAIRED_POLICY, hostBackend)
      const trigger = (mission: JsonObject) =>
        (h.host as unknown as { maybeTriggerRole1AutoSplit(m: JsonObject): void; work: Map<string, Promise<void>> }).maybeTriggerRole1AutoSplit(mission)
      const drainWork = async () => {
        const work = (h.host as unknown as { work: Map<string, Promise<void>> }).work
        await Promise.all([...work.values()])
        await new Promise((r) => setTimeout(r, 20))
      }

      // First trigger: mission_resumed.
      trigger({ proof_progress_key: 'empty' })
      await drainWork()
      assert.equal(hostBackend.prompts.length, 1)
      assert.ok(hostBackend.prompts[0]!.text.includes('Trigger Kind: mission_resumed'))
      assert.ok(hostBackend.prompts[0]!.text.includes('Exact fixture mathematical objective'))
      assert.ok(hostBackend.prompts[0]!.text.includes('"scientific_context":{"state":"unbound"'))
      assert.ok(!hostBackend.prompts[0]!.text.includes('authorization_cut'))
      assert.ok(!hostBackend.prompts[0]!.text.includes('custody'))

      // Identical poll -> deduplicated (still 1 prompt).
      trigger({ proof_progress_key: 'empty' })
      await drainWork()
      assert.equal(hostBackend.prompts.length, 1)

      // Formal review assignment completion is IGNORED by strategicLineTransitions (still 1 prompt).
      h.setRow('assignment', 'assign.rev.1', {
        role: 'admission_reviewer',
        instructions: 'Review intermediate claim.',
        lifecycle: 'completed',
        parent_assignment_id: null,
        current_holder_participant_id: 'p-rev-1',
        responsibility_id: 'mission.role1',
      }, 2)
      await (h.host as unknown as { reloadOrganization(): Promise<void> }).reloadOrganization()
      trigger({ proof_progress_key: 'empty' })
      await drainWork()
      assert.equal(hostBackend.prompts.length, 1)

      // proof_progress_key changes -> triggers proof_progress split (superseding previous ready split).
      trigger({ proof_progress_key: 'a1-open-1' })
      await drainWork()
      assert.equal(hostBackend.prompts.length, 2)
      assert.ok(hostBackend.prompts[1]!.text.includes('Trigger Kind: proof_progress'))

      // Researcher assignment completes -> triggers line_transition split!
      h.setRow('assignment', 'assign.res.1', {
        role: 'researcher',
        instructions: 'Check lemma A.',
        lifecycle: 'completed',
        parent_assignment_id: null,
        current_holder_participant_id: 'p-res-1',
        responsibility_id: 'resp.inv.1',
      }, 2)
      await (h.host as unknown as { reloadOrganization(): Promise<void> }).reloadOrganization()
      trigger({ proof_progress_key: 'a1-open-1' })
      await drainWork()
      assert.equal(hostBackend.prompts.length, 3)
      assert.ok(hostBackend.prompts[2]!.text.includes('Trigger Kind: line_transition'))

      // orient exposes the ready active_split, and begin attaches directly with ZERO 4th prompt!
      const orientBody = JSON.parse((await h.invokeRole1('turn-1', 'o-split', 'rh_mission', { operation: 'orient', input: {} })).contentItems[0]!.text)
      assert.equal(orientBody.role1_paired_collaboration.active_split.status, 'ready')
      assert.equal(orientBody.role1_paired_collaboration.active_split.trigger_kind, 'line_transition')

      const beginBody = JSON.parse(
        (await h.invokeRole1('turn-1', 'b-attach', PEER_DISCUSS_TOOL_NAME, {
          operation: 'begin',
          question: 'Next step after lemma A completed?',
          draft: 'Role1 draft after lemma A.',
        })).contentItems[0]!.text,
      )
      assert.equal(beginBody.parallel_split_attached, true)
      assert.equal(hostBackend.prompts.length, 3)
    })
  })
})

// Option 2 Suite 5: Pause/resume right after close (before first commit) preserves commit window on unchanged strategy_reference, then re-locks!
test('Option 2 Suite 5: pause/resume right after close preserves commit window on unchanged strategy_reference and re-locks after commit or strategy drift', async () => {
  await withTempDir('rh-peer-opt2-resume-window-', async (dir) => {
    const strategyRev = { rev: 5 }
    const backend1 = new FakePeerBackend()
    const h1 = await createOption2HostHarness(dir, PAIRED_POLICY, backend1, strategyRev)

    // Turn 1: complete begin -> exchange (CONCUR) -> close, then pause BEFORE committing!
    const b1 = JSON.parse(
      (await h1.invokeRole1('turn-1', 'b1', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Resume window Q',
        draft: 'Resume window draft',
      })).contentItems[0]!.text,
    )
    backend1.responseFn = () => 'Agreed.\nPEER_VERDICT: CONCUR'
    await h1.invokeRole1('turn-1', 'e1', PEER_DISCUSS_TOOL_NAME, {
      operation: 'exchange',
      run_id: b1.run_id,
      expected_revision: 1,
      message: 'Merging before pause.',
    })
    const cl1 = JSON.parse(
      (await h1.invokeRole1('turn-1', 'cl1', PEER_DISCUSS_TOOL_NAME, {
        operation: 'close',
        run_id: b1.run_id,
        expected_revision: 2,
        summary: 'Agreed prior to pause.',
      })).contentItems[0]!.text,
    )
    assert.equal(cl1.status, 'closed')
    await h1.peerController.pause()
    await h1.peerController.close()

    // Cold reload Host & controller on the SAME runtimeDir -> Turn 2 with unchanged strategy_reference (rev 5)!
    const backend2 = new FakePeerBackend()
    const h2 = await createOption2HostHarness(dir, PAIRED_POLICY, backend2, strategyRev)

    // Both record_strategy AND follow-up assign_work in resumed turn-2 succeed!
    const stratAfterResume = await h2.invokeRole1('turn-2', 'w-strat', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(stratAfterResume.success, true)
    assert.equal(h2.peerController.readProvenanceLog().at(-1)?.provenance, 'paired_deliberated')
    assert.equal(h2.peerController.readProvenanceLog().at(-1)?.runId, b1.run_id)

    const orgAfterResume = await h2.invokeRole1('turn-2', 'w-org', 'rh_mission_organization', {
      operation: 'assign_work',
      input: { role: 'researcher', instructions: 'Follow-up in same resumed commit turn' },
    })
    assert.equal(orgAfterResume.success, true)

    // Turn 3 after commit AUTOMATICALLY RE-LOCKS!
    const turn3Blocked = await h2.invokeRole1('turn-3', 'w-t3', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(turn3Blocked.success, false)
    assert.equal(JSON.parse(turn3Blocked.contentItems[0]!.text).error.code, 'peer_deliberation_required')

    // If strategy_reference changed externally before the first commit, the unused closed run does NOT unlock!
    const b2 = JSON.parse(
      (await h2.invokeRole1('turn-3', 'b2', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Drift Q',
        draft: 'Drift D',
      })).contentItems[0]!.text,
    )
    backend2.responseFn = () => 'Agreed.\nPEER_VERDICT: CONCUR'
    await h2.invokeRole1('turn-3', 'e2', PEER_DISCUSS_TOOL_NAME, {
      operation: 'exchange',
      run_id: b2.run_id,
      expected_revision: 1,
      message: 'Merge.',
    })
    await h2.invokeRole1('turn-3', 'cl2', PEER_DISCUSS_TOOL_NAME, {
      operation: 'close',
      run_id: b2.run_id,
      expected_revision: 2,
      summary: 'Closed on rev 6.',
    })
    strategyRev.rev += 10 // Strategy moved externally before turn-4!
    const driftBlocked = await h2.invokeRole1('turn-4', 'w-drift', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(driftBlocked.success, false)
    assert.equal(JSON.parse(driftBlocked.contentItems[0]!.text).error.code, 'peer_deliberation_required')
  })
})

// Option 2 Suite 6: on_peer_unavailable (degrade_to_solo_with_notice vs pause_role1) write-gate rules.
test('Option 2 Suite 6: degrade_to_solo_with_notice unlocks only after observed peer unavailability on that turn; pause_role1 never unlocks writes', async () => {
  await withTempDir('rh-peer-opt2-unavail-', async (dir) => {
    // 6a. degrade_to_solo_with_notice
    const dirDegrade = path.join(dir, 'degrade')
    await fs.promises.mkdir(dirDegrade, { recursive: true })
    const b1 = new FakePeerBackend()
    const h1 = await createOption2HostHarness(dirDegrade, PAIRED_POLICY, b1)

    // Locked BEFORE unavailability is observed.
    const preFail = await h1.invokeRole1('turn-1', 'w-pre', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(preFail.success, false)

    // Peer fails on begin -> returns peer_unavailable with degrade_to_solo_with_notice.
    b1.nextError = new Error('429 RESOURCE_EXHAUSTED: Gemini peer quota exhausted')
    const failRes = JSON.parse(
      (await h1.invokeRole1('turn-1', 'b-fail', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Q',
        draft: 'D',
      })).contentItems[0]!.text,
    )
    assert.equal(failRes.status, 'peer_unavailable')
    assert.equal(failRes.action, 'degrade_to_solo_with_notice')

    // Now strategic write UNLOCKS for turn-1 with peer_unavailable provenance!
    const postFail = await h1.invokeRole1('turn-1', 'w-post', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(postFail.success, true)
    assert.equal(h1.peerController.readProvenanceLog().at(-1)?.provenance, 'peer_unavailable')

    // Turn 2 is LOCKED again!
    const turn2Locked = await h1.invokeRole1('turn-2', 'w-t2', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(turn2Locked.success, false)
    assert.equal(JSON.parse(turn2Locked.contentItems[0]!.text).error.code, 'peer_deliberation_required')

    // 6b. pause_role1
    const dirPause = path.join(dir, 'pause')
    await fs.promises.mkdir(dirPause, { recursive: true })
    const b2 = new FakePeerBackend()
    const pausePolicy: PairedRole1CollaborationPolicy = { ...PAIRED_POLICY, on_peer_unavailable: 'pause_role1' }
    const h2 = await createOption2HostHarness(dirPause, pausePolicy, b2)

    b2.nextError = new Error('429 RESOURCE_EXHAUSTED: Gemini peer quota exhausted')
    const pauseBegin = JSON.parse(
      (await h2.invokeRole1('turn-1', 'b-pause', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Q',
        draft: 'D',
      })).contentItems[0]!.text,
    )
    assert.equal(pauseBegin.status, 'peer_unavailable')
    assert.equal(pauseBegin.action, 'pause_role1')
    assert.equal(h2.pauseRequests.length, 1)

    // pause_role1 MUST NEVER unlock strategic writes!
    const stillLocked = await h2.invokeRole1('turn-1', 'w-still-locked', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(stillLocked.success, false)
    assert.equal(JSON.parse(stillLocked.contentItems[0]!.text).error.code, 'peer_deliberation_required')
  })
})

// Option 2 Suite 7: solo mode has ZERO write-lock and ZERO orient delta!
test('Option 2 Suite 7: solo mode has zero strategic write-lock and zero orient delta', async () => {
  await withTempDir('rh-peer-opt2-solo-', async (dir) => {
    const backend = new FakePeerBackend()
    const h = await createOption2HostHarness(dir, SOLO_POLICY, backend)

    const orientSolo = await h.invokeRole1('turn-1', 'o-solo', 'rh_mission', { operation: 'orient', input: {} })
    assert.equal(orientSolo.success, true)
    const orientSoloBody = JSON.parse(orientSolo.contentItems[0]!.text)
    assert.equal('role1_paired_collaboration' in orientSoloBody, false)

    const stratSolo = await h.invokeRole1('turn-1', 's-solo', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(stratSolo.success, true)

    const assignSolo = await h.invokeRole1('turn-1', 'a-solo', 'rh_mission_organization', {
      operation: 'assign_work',
      input: { role: 'researcher', instructions: 'Solo researcher work' },
    })
    assert.equal(assignSolo.success, true)
    assert.equal(backend.prompts.length, 0)
    assert.equal(h.peerController.readProvenanceLog().at(-1)?.provenance, 'solo_selected')
  })
})

// ============================================================================
// Pivotal & A1 Formal Review Host-Enforced Cross-Model Peer Participation Tests
// ============================================================================

test('Formal Review Suite 1: scope classifier and dedicated adversarial review peer rule content', () => {
  const a1CaseId = `${COMPLETE_CLAIM_ADMISSION_CASE_PREFIX}${'a'.repeat(64)}`
  const interCaseId = `${INTERMEDIATE_ADMISSION_CASE_PREFIX}${'b'.repeat(64)}`
  const candId = 'candidate-complete-rh-1'

  assert.equal(isIntermediateAdmissionCaseIdentity(interCaseId), true)
  assert.equal(isIntermediateAdmissionCaseIdentity(`evidence:${interCaseId}`), true)
  assert.equal(isIntermediateAdmissionCaseIdentity(a1CaseId), false)
  assert.equal(isIntermediateAdmissionCaseIdentity(candId), false)
  assert.equal(isIntermediateAdmissionCaseIdentity(null), false)

  // candidate_a1_reviewer and admitter are ALWAYS eligible & gated in paired mode.
  assert.equal(isFormalReviewPeerEligible('candidate_a1_reviewer', candId), true)
  assert.equal(isFormalReviewPeerEligible('candidate_a1_reviewer', null), true)
  assert.equal(isFormalReviewPeerEligible('admitter', interCaseId), true)
  assert.equal(isFormalReviewPeerEligible('admitter', a1CaseId), true)
  assert.equal(isFormalReviewPeerGated('candidate_a1_reviewer', candId, PAIRED_POLICY), true)
  assert.equal(isFormalReviewPeerGated('admitter', interCaseId, PAIRED_POLICY), true)
  assert.equal(isFormalReviewPeerGated('admitter', a1CaseId, PAIRED_POLICY), true)

  // admission_reviewer is gated ONLY for A1 complete-target Cases; routine intermediate stays unlocked!
  assert.equal(isFormalReviewPeerEligible('admission_reviewer', a1CaseId), true)
  assert.equal(isFormalReviewPeerGated('admission_reviewer', a1CaseId, PAIRED_POLICY), true)
  assert.equal(isFormalReviewPeerEligible('admission_reviewer', interCaseId), false)
  assert.equal(isFormalReviewPeerGated('admission_reviewer', interCaseId, PAIRED_POLICY), false)
  assert.equal(isFormalReviewPeerEligible('admission_reviewer', `evidence:${interCaseId}`), false)
  assert.equal(isFormalReviewPeerEligible('admission_reviewer', null), false)

  // Non-formal roles and solo mode are NEVER gated.
  assert.equal(isFormalReviewPeerGated('role1', a1CaseId, PAIRED_POLICY), false)
  assert.equal(isFormalReviewPeerGated('researcher', a1CaseId, PAIRED_POLICY), false)
  assert.equal(isFormalReviewPeerGated('closeout', a1CaseId, PAIRED_POLICY), false)
  assert.equal(isFormalReviewPeerGated('candidate_a1_reviewer', candId, SOLO_POLICY), false)
  assert.equal(isFormalReviewPeerGated('admitter', a1CaseId, SOLO_POLICY), false)
  assert.equal(isFormalReviewPeerGated('admission_reviewer', a1CaseId, SOLO_POLICY), false)

  // Dedicated adversarial mathematical review peer rule covers all 5 audit dimensions + verdict footer
  // and does NOT contain Role1 portfolio / zero-based-continuation language.
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('trigger: always_on'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('Exact statement, hypotheses, quantifiers, domains, normalizations'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('External literature and preprint reliance'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('arXiv'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('Circular reliance on the target conjecture'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('Computational and formal claims'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('Local, ramification, bad-reduction, singular, and boundary edge cases'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('PEER_VERDICT: CONCUR'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('PEER_VERDICT: CONTINUE'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('PEER_VERDICT: DISSENT'))
  assert.ok(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('PEER_DISSENT_STATEMENT:'))
  assert.equal(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('zero-based continuation'), false)
  assert.equal(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('one-sided non-terminating searches'), false)
  assert.equal(FORMAL_REVIEW_PEER_RULE_CONTENT.includes('Role1'), false)

  // Runtime policy delivery includes formal-review guidance ONLY for gated formal reviews in paired mode.
  const basePolicy = {
    expectedModelProvider: 'openai' as const,
    expectedModel: 'gpt-6.2-astra',
    reasoningEffort: 'ultra',
    helperReasoningEffort: 'high',
  }
  const helperAuth = participantRuntimeHelperAuthorityText(true)
  const gatedText = participantFormalReviewCollaborationText({
    ...basePolicy,
    role: 'admission_reviewer',
    role1Collaboration: PAIRED_POLICY,
    formalReviewPeerGated: true,
  })
  assert.ok(gatedText?.includes('fail_closed_pause'))
  assert.equal(
    participantFormalReviewCollaborationText({
      ...basePolicy,
      role: 'admission_reviewer',
      role1Collaboration: PAIRED_POLICY,
      formalReviewPeerGated: false,
    }),
    null,
  )
  const runtimeGated = participantRuntimePolicyText({
    ...basePolicy,
    role: 'admission_reviewer',
    role1Collaboration: PAIRED_POLICY,
    formalReviewPeerGated: true,
    policyRevision: 'mission@1:' + 'a'.repeat(64),
    allowInternalHelpers: true,
    developerInstructions: `Base.\n${helperAuth}`,
  })
  assert.ok(runtimeGated.includes(gatedText!))
})

test('Formal Review Suite 2: AcpRole1PeerBackend isolates concurrent Role1 and formal-review ACP slots, rules, bridges, and closeSession', async () => {
  await withTempDir('rh-peer-formal-acp-iso-', async (dir) => {
    const dispatchedCalls: Array<{ tool: string; args: Record<string, unknown>; callerId: string }> = []
    const mockAgyPath = path.join(dir, 'mock-concurrent-agy')
    await fs.promises.writeFile(
      mockAgyPath,
      `#!/usr/bin/env node
const { spawn } = require('node:child_process');
const path = require('node:path');
const readline = require('node:readline');
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let sid = null;
let mcpSpec = null;
const wsName = path.basename(process.cwd());
function send(m) { process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...m }) + '\\n'); }
function callMcp(spec, name, args) {
  return new Promise((resolve, reject) => {
    const c = spawn(spec.command, spec.args, { stdio: ['pipe', 'pipe', 'pipe'] });
    const crl = readline.createInterface({ input: c.stdout, crlfDelay: Infinity });
    crl.on('line', (l) => {
      if (!l.trim()) return;
      const m = JSON.parse(l);
      if (m.id === 1) {
        c.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized', params: {} }) + '\\n');
        c.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name, arguments: args } }) + '\\n');
      } else if (m.id === 2) {
        crl.close();
        c.stdin.end();
        c.once('close', () => resolve(m));
      }
    });
    c.on('error', reject);
    c.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2024-11-05', capabilities: {} } }) + '\\n');
  });
}
rl.on('line', async (line) => {
  if (!line.trim()) return;
  const msg = JSON.parse(line);
  if (msg.method === 'initialize') send({ id: msg.id, result: { protocolVersion: 1, agentCapabilities: {} } });
  else if (msg.method === 'session/new' || msg.method === 'session/resume') {
    sid = msg.params.sessionId || ('acp-sess-' + wsName + '-' + process.pid);
    mcpSpec = (msg.params.mcpServers || [])[0];
    send({ id: msg.id, result: { sessionId: sid, models: { currentModelId: 'gemini-4-neon-xhigh', availableModels: [{ modelId: 'gemini-4-neon-xhigh' }] } } });
  } else if (msg.method === 'session/set_model') {
    send({ id: msg.id, result: { models: { currentModelId: msg.params.modelId } } });
  } else if (msg.method === 'session/prompt') {
    const text = (msg.params.prompt || []).map((p) => p.text || '').join('\\n');
    await new Promise((r) => setTimeout(r, text.includes('[SLOW]') ? 40 : 10));
    const readRes = await callMcp(mcpSpec, 'rh_mission', { operation: 'retrieve', input: { handle: 'candidate:c1@1' }, toolSummary: 'retrieve' });
    const formalWriteAttempt = await callMcp(mcpSpec, 'rh_mission_a1_review', { mode: 'submit' });
    send({
      method: 'session/update',
      params: {
        sessionId: sid,
        update: {
          sessionUpdate: 'agent_message_chunk',
          content: { type: 'text', text: JSON.stringify({ sid, wsName, tag: text.slice(-40), hasRole1Source: text.includes('Role1 holder guidance.'), hasStrategicRemit: text.includes('Your controlling role'), readOk: !readRes.result?.isError, formalWriteErr: formalWriteAttempt.error?.code ?? null }) },
        },
      },
    });
    send({ id: msg.id, result: { stopReason: 'end_turn' } });
  }
});
`,
      { mode: 0o755 },
    )
    const sha = createHash('sha256').update(await fs.promises.readFile(mockAgyPath)).digest('hex')

    const formalCaller: ParticipantBinding = {
      participantId: 'p-a1-reviewer-1',
      executionId: 'exec-a1-wire',
      nativeThreadId: 'thread-a1-wire',
    }
    const formalScope = formalReviewScopeKey(formalCaller.executionId)

    writePeerRelease(dir, false)
    const backend = new AcpRole1PeerBackend({
      runtimeDir: dir,
      repoRoot: dir,
      agyCliPath: mockAgyPath,
      agyCliSha256: sha,
      agyAuthMode: 'gemini_api_key',
      agyGeminiApiKey: 'test-peer-key',
      readOnlyTools: buildDefaultPeerReadOnlyTools(),
      readOnlyToolHandler: async (toolName, args, caller) => {
        dispatchedCalls.push({ tool: toolName, args, callerId: caller.participantId })
        return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify({ ok: true, caller: caller.participantId }) }] }
      },
    })

    try {
      const role1Sess = await backend.ensureSession({
        missionId: 'mission.rh.1',
        holderGeneration: CALLER_A.participantId,
        policy: PAIRED_POLICY,
        existingSessionId: null,
        caller: CALLER_A,
        peerKind: 'role1_strategic',
      })
      const formalSess = await backend.ensureSession({
        missionId: 'mission.rh.1',
        holderGeneration: formalScope,
        policy: PAIRED_POLICY,
        existingSessionId: null,
        caller: formalCaller,
        peerKind: 'formal_review',
        formalReviewRole: 'candidate_a1_reviewer',
      })
      assert.notEqual(role1Sess.sessionId, formalSess.sessionId)

      // Separate workspaces and separate rule files!
      const role1RulePath = path.join(dir, 'role1-peer', createHash('sha256').update(CALLER_A.participantId).digest('hex').slice(0, 16), '.agents', 'rules', 'rh_00_peer_role.md')
      const formalRulePath = path.join(dir, 'formal-review-peer', createHash('sha256').update(formalScope).digest('hex').slice(0, 16), '.agents', 'rules', 'rh_00_peer_role.md')
      const role1RuleText = await fs.promises.readFile(role1RulePath, 'utf8')
      const formalRuleText = await fs.promises.readFile(formalRulePath, 'utf8')
      assert.ok(role1RuleText.includes('excessive caution'))
      assert.equal(formalRuleText.includes('zero-based continuation'), false)
      assert.ok(formalRuleText.includes('External literature and preprint reliance'))
      assert.ok(formalRuleText.includes('Circular reliance on the target conjecture'))

      // Truly concurrent prompts on Role1 and Formal Review slots with ZERO cross-talk!
      const [role1Reply, formalReply] = await Promise.all([
        backend.prompt(role1Sess.sessionId, '[SLOW] ROLE1_PROMPT_ALPHA'),
        backend.prompt(formalSess.sessionId, 'FORMAL_PROMPT_BETA'),
      ])
      const parsedRole1 = JSON.parse(role1Reply.text)
      const parsedFormal = JSON.parse(formalReply.text)
      assert.equal(parsedRole1.sid, role1Sess.sessionId)
      assert.equal(parsedFormal.sid, formalSess.sessionId)
      assert.equal(parsedRole1.hasRole1Source, true)
      assert.equal(parsedFormal.hasRole1Source, false)
      assert.equal(parsedFormal.hasStrategicRemit, false)
      assert.ok(parsedRole1.tag.includes('ROLE1_PROMPT_ALPHA'))
      assert.ok(parsedFormal.tag.includes('FORMAL_PROMPT_BETA'))
      assert.equal(parsedRole1.readOk, true)
      assert.equal(parsedFormal.readOk, true)
      // Formal review peer cannot invoke rh_mission_a1_review (unregistered tool error -32602).
      assert.equal(parsedFormal.formalWriteErr, -32602)
      // Each MCP bridge preserves its own caller identity!
      assert.ok(dispatchedCalls.some((c) => c.callerId === CALLER_A.participantId))
      assert.ok(dispatchedCalls.some((c) => c.callerId === formalCaller.participantId))

      // Closing ONLY the formal review session leaves Role1's session alive and healthy!
      await backend.closeSession(formalScope)
      await assert.rejects(() => backend.prompt(formalSess.sessionId, 'after close'), /not running/)
      const role1After = await backend.prompt(role1Sess.sessionId, 'ROLE1_STILL_ALIVE')
      assert.ok(JSON.parse(role1After.text).tag.includes('ROLE1_STILL_ALIVE'))
    } finally {
      await backend.close()
    }
  })
})

async function createFormalReviewHostHarness(
  dir: string,
  initialCollaboration: Role1CollaborationPolicy,
  backend: FakePeerBackend | null,
  options?: { pauseThrows?: boolean; bsd?: boolean; observer?: MissionExecutionObserver },
) {
  const repoRoot = path.join(dir, 'release')
  const goalsRoot = path.join(dir, 'goals')
  await fs.promises.mkdir(path.join(goalsRoot, 'exec-role1'), { recursive: true })

  const instructionRoot = path.join(repoRoot, 'docs/systems/mathematical_research/Instructions')
  for (const name of [
    'AGENTS.md',
    'executive/AGENTS.md',
    'executive/role1/AGENTS.md',
    'executive/investigation/AGENTS.md',
    'Researcher.md',
    'Helper.md',
    'Restricted_Review.md',
    'Grounding_Discovery_And_Capabilities.md',
    'Admitted_Result_Closeout.md',
  ]) {
    const target = path.join(instructionRoot, name)
    await fs.promises.mkdir(path.dirname(target), { recursive: true })
    await fs.promises.writeFile(target, `Fixture: ${name}`)
  }
  const projectId = options?.bsd ? BSD_PROJECT_ID : RH_PROJECT_ID
  if (options?.bsd) {
    const bsdGuide = path.join(repoRoot, 'systems/mathematical_research/projects/birch_swinnerton_dyer/AGENTS.md')
    await fs.promises.mkdir(path.dirname(bsdGuide), { recursive: true })
    await fs.promises.writeFile(bsdGuide, 'Fixture: BSD guide')
  }

  let currentCollaboration: Role1CollaborationPolicy = initialCollaboration
  const formalCalls: Array<{ tool: string; request: unknown; caller: ParticipantBinding }> = []
  const orgWrites: Array<{ operation: string; input: JsonObject }> = []
  const rows = new Map<string, { record_kind: string; record_id: string; revision: number; payload_digest: string; document: JsonObject }>()
  const setRow = (kind: string, id: string, doc: JsonObject, revision = 1) =>
    rows.set(`${kind}:${id}`, {
      record_kind: kind,
      record_id: id,
      revision,
      payload_digest: createHash('sha256').update(JSON.stringify({ kind, id, revision, doc })).digest('hex'),
      document: { record_id: id, ...doc },
    })

  setRow('responsibility', 'mission.role1', {
    role: 'role1',
    mandate: 'Lead mission.',
    parent_responsibility_id: null,
    lifecycle: 'active',
    current_holder_participant_id: 'p-role1',
  })
  setRow('participant', 'p-role1', {
    role: 'role1',
    status: 'active',
    execution_state: 'running',
    responsibility_id: 'mission.role1',
    assignment_id: null,
  })
  setRow('launch', 'launch-role1', {
    state: 'materialized',
    purpose: 'initial',
    participant_id: 'p-role1',
    execution_id: 'exec-role1',
    native_thread_id: 'thread-role1',
    target_kind: 'responsibility',
    target_id: 'mission.role1',
  })

  const store = new ParticipantStateStore(path.join(dir, 'participants.json'), 'mission')
  await store.load()
  const now = new Date().toISOString()
  await store.update((state) => {
    state.executions['exec-role1'] = {
      participantId: 'p-role1',
      executionId: 'exec-role1',
      nativeThreadId: 'thread-role1',
      nativeCustodyId: 'custody-role1',
      nativeCodeModeCollections: {},
      closedNativeCustodies: {},
      launchId: 'launch-role1',
      dispatchId: 'dispatch-role1',
      responsibilityId: 'mission.role1',
      assignmentId: null,
      role: 'role1',
      workspaceRoot: path.join(goalsRoot, 'exec-role1'),
      phase: 'running',
      request: {
        executionId: 'exec-role1',
        mode: 'goal',
        allowInternalHelpers: true,
        objective: 'Lead mission',
        developerInstructions: 'Lead mission',
        initialContextText: '{}',
        dynamicTools: [PEER_DISCUSS_TOOL_SPEC],
        environments: [{ environmentId: 'local', cwd: path.join(goalsRoot, 'exec-role1') }],
      },
      originalOperationId: 'op-dispatch-role1',
      dispatchRequest: {},
      formalGrant: null,
      observationIncarnations: [],
      openingPortions: [],
      disposition: 'continue',
      failure: null,
      lastNativeState: null,
      createdAt: now,
      updatedAt: now,
    }
  })

  const admissionSchema: JsonObject = {
    oneOf: [
      { type: 'object', properties: { mode: { const: 'retrieve' } }, required: ['mode'] },
      {
        type: 'object',
        properties: { mode: { const: 'submit' }, review_finding: { type: 'string' }, second_judgment_reason: { type: 'string' } },
        required: ['mode', 'review_finding'],
      },
    ],
  }
  const retainedOldAdmissionSchema: JsonObject = {
    oneOf: [
      { type: 'object', properties: { mode: { const: 'retrieve' } }, required: ['mode'] },
      {
        type: 'object',
        properties: { mode: { const: 'submit' }, review_finding: { type: 'string' } },
        required: ['mode', 'review_finding'],
      },
    ],
  }

  const config = {
    missionId: 'mission',
    projectId,
    repoRoot,
    runtimeDir: dir,
    goalsRoot,
    expectedModelProvider: 'openai',
    expectedModel: 'gpt-6.2-astra',
    reasoningEffort: 'ultra',
    helperReasoningEffort: 'high',
    pollIntervalMs: 50,
    researchReadRequestSchema: { type: 'object' },
    admissionRequestSchema: admissionSchema,
    admissionCaseInputSchema: { oneOf: [{ type: 'object', properties: {} }, { type: 'object', properties: {} }] },
    participantAdmissionCaseInputSchema: { oneOf: [{ type: 'object', properties: {} }, { type: 'object', properties: {} }] },
    missionModelProjection: {
      inputSchema: { type: 'object', properties: { operation: { type: 'string', enum: ['usage', 'orient', 'retrieve', 'record_strategy'] }, input: { type: 'object' } }, required: ['operation', 'input'] },
      usageIndex: { operations: [{ operation: 'orient' }, { operation: 'record_strategy' }], semantic_operation_count: 2 },
      operationGuides: { orient: {}, record_strategy: {} },
    },
    closeoutMissionModelProjection: {
      inputSchema: { type: 'object', properties: { operation: { type: 'string', enum: ['usage', 'record_strategy'] }, input: { type: 'object' } }, required: ['operation', 'input'] },
      usageIndex: { operations: [{ operation: 'record_strategy' }], semantic_operation_count: 1 },
      operationGuides: { record_strategy: {} },
    },
  } as unknown as MissionHostConfig

  const bridge = {
    hostSnapshot: async () => {
      const snap = makeHostSnapshot(currentCollaboration)
      ;(snap.current_state as JsonObject).project_id = projectId
      if (options?.bsd) {
        const eo = snap.executive_orientation as JsonObject
        ;(eo.target as JsonObject).target = 'birch_swinnerton_dyer'
      }
      return snap
    },
    admitParticipantRuntime: async () => ({
      status: 'admitted',
      mission_id: 'mission',
      writer_epoch: 2,
      writer_owner: 'mission-runtime:mission',
      writer_creation_basis: 'same-principal-continuation',
      project_commit: 9,
      current_root_digest: 'a'.repeat(64),
      canonical_authority_digest: 'c'.repeat(64),
    }),
    readOrganization: async (req: { mode: string; kind?: string; id?: string }) => {
      if (req.mode === 'usage') return { status: 'ok', operations: ['read', 'list', 'assign_work'] }
      if (req.mode === 'prepare_operation') return { state: 'prepared', operation_id: 'prep', proposed_changes: [] }
      if (req.mode === 'read' && req.kind && req.id) {
        const hit = rows.get(`${req.kind}:${req.id}`)
        return { mission_id: 'mission', records: hit ? [hit] : [], next_after: null }
      }
      return { mission_id: 'mission', records: [...rows.values()], next_after: null }
    },
    executeOrganizationOperation: async (req: { operation_id: string; operation: string; input: JsonObject }) => {
      orgWrites.push({ operation: req.operation, input: req.input })
      return { status: 'completed', operation_id: req.operation_id, result: { ok: true }, changes: [] }
    },
    executeParticipantSemanticOperation: async (req: { operation: string }) => {
      if (req.operation === 'orient') return { status: 'ok', operation: 'orient' }
      return { status: 'completed', error: null, result: { saved: true } }
    },
    originalParticipantOperation: async (opId: string) => ({ state: 'no_committed_effects', operation_id: opId }),
    close: async () => undefined,
  } as unknown as ParticipantMissionOwnerBridge

  const pauseRequests: Array<{ reason: string; detail: JsonObject }> = []
  const peerController = new Role1PeerDeliberationController({
    missionId: 'mission',
    runtimeDir: dir,
    backend,
    requestPause: async (reason, detail) => {
      pauseRequests.push({ reason, detail })
      if (options?.pauseThrows) {
        throw new Error('simulated control pause failure')
      }
    },
  })

  const factory: ParticipantBoundaryFactory = {
    create() {
      return {
        start: async () => undefined,
        stop: async () => undefined,
        waitForFatalBoundaryFence: async () => undefined,
        readManagedParticipantState: async () => ({} as ManagedParticipantState),
      } as unknown as ParticipantNativeExecution
    },
  }

  const host = new ParticipantMissionHost(config, bridge, factory, options?.observer ?? null, store)
  const control: ParticipantOperationalControl = {
    admit: async (cb) => cb(),
    settle: async (cb) => cb(),
    blocked: () => false,
    quotaOnlyBlocked: () => false,
    quotaSuspended: async () => undefined,
    pauseOperationIdentity: async () => 'pause-op-1',
    isPlannedPause: () => false,
    changed: () => undefined,
  }
  const tools: ParticipantToolOwners = {
    peerDiscuss: peerController,
    inspect: async () => ({}),
    communicate: async () => ({}),
    inputOpportunity: async () => undefined,
    queueStoppedScientificCall: async () => undefined,
    hasPendingStoppedScientificCalls: async () => false,
    deliverStoppedScientificCalls: async () => undefined,
    reconcileInput: async () => undefined,
    responsibilityChanged: async () => undefined,
    organizationChanged: async () => [],
    proofAttention: async () => undefined,
    researchBlock: async () => undefined,
    calculation: async () => ({}),
    stopCalculations: async () => ({ status: 'ready' }),
    calculationMaterials: async () => [],
    formal: async (tool, request, caller) => {
      formalCalls.push({ tool, request, caller })
      return { status: 'ok', tool, mode: (request as JsonObject)?.mode ?? 'grant', dispatched: true }
    },
    formalTools: (role) => {
      if (role === 'candidate_a1_reviewer') {
        return [{ type: 'function', name: 'rh_mission_a1_review', description: 'A1 review', inputSchema: { type: 'object' } }]
      }
      if (role === 'admission_reviewer' || role === 'admitter') {
        return [{ type: 'function', name: 'rh_mission_admission', description: 'Admission', inputSchema: admissionSchema }]
      }
      return []
    },
    excludedFormalToolNames: () => [],
  }
  host.installOwners(tools, control)
  await host.initialize()

  const addFormalParticipant = async (spec: {
    executionId: string
    participantId: string
    assignmentId: string
    role: 'candidate_a1_reviewer' | 'admission_reviewer' | 'admitter'
    targetKind: 'candidate' | 'evidence'
    targetIdentity: string
    resumedWithoutPeerTool?: boolean
    retainedOldAdmissionTool?: boolean
  }) => {
    const ws = path.join(goalsRoot, spec.executionId)
    await fs.promises.mkdir(ws, { recursive: true })
    const formalScope = {
      role: spec.role,
      target: { kind: spec.targetKind, identity: spec.targetIdentity, revision: 1, payload_sha256: 'a'.repeat(64) },
      context: { id: 'context:formal-ctx-1', revision: 2, payload_sha256: 'b'.repeat(64) },
    }
    setRow('assignment', spec.assignmentId, {
      role: spec.role,
      instructions: `Review ${spec.targetIdentity}`,
      lifecycle: 'active',
      parent_assignment_id: null,
      current_holder_participant_id: spec.participantId,
      responsibility_id: 'mission.role1',
      formal_scope: formalScope,
    })
    setRow('participant', spec.participantId, {
      role: spec.role,
      status: 'active',
      execution_state: 'running',
      responsibility_id: 'mission.role1',
      assignment_id: spec.assignmentId,
    })
    setRow('launch', `launch-${spec.executionId}`, {
      state: 'materialized',
      purpose: 'initial',
      participant_id: spec.participantId,
      execution_id: spec.executionId,
      native_thread_id: `thread-${spec.executionId}`,
      target_kind: 'assignment',
      target_id: spec.assignmentId,
    })
    await (host as unknown as { reloadOrganization(): Promise<void> }).reloadOrganization()
    const built = await (host as unknown as {
      constructRequest(launch: unknown, id: string, root: string): Promise<{ request: ManagedParticipantRequest }>
    }).constructRequest(rows.get(`launch:launch-${spec.executionId}`)!, spec.executionId, ws)

    let dynamicTools = [...(built.request.dynamicTools ?? [])]
    if (spec.resumedWithoutPeerTool) {
      dynamicTools = dynamicTools.filter((t) => t.name !== PEER_DISCUSS_TOOL_NAME)
    }
    if (spec.retainedOldAdmissionTool) {
      dynamicTools = dynamicTools.map((t) =>
        t.name === 'rh_mission_admission' ? { ...t, inputSchema: retainedOldAdmissionSchema } : t,
      )
    }
    const request: ManagedParticipantRequest = { ...built.request, dynamicTools }

    await store.update((state) => {
      state.executions[spec.executionId] = {
        participantId: spec.participantId,
        executionId: spec.executionId,
        nativeThreadId: `thread-${spec.executionId}`,
        nativeCustodyId: `custody-${spec.executionId}`,
        nativeCodeModeCollections: {},
        closedNativeCustodies: {},
        launchId: `launch-${spec.executionId}`,
        dispatchId: `dispatch-${spec.executionId}`,
        responsibilityId: 'mission.role1',
        assignmentId: spec.assignmentId,
        role: spec.role,
        workspaceRoot: ws,
        phase: 'running',
        request,
        originalOperationId: `op-dispatch-${spec.executionId}`,
        dispatchRequest: {},
        formalGrant: {
          grant_id: `grant-${spec.executionId}`,
          ...(spec.targetKind === 'evidence'
            ? { case_ref: { evidence_id: spec.targetIdentity, revision: 1 } }
            : { candidate_ref: { candidate_id: spec.targetIdentity, revision: 1 } }),
        },
        observationIncarnations: [],
        openingPortions: [],
        disposition: 'continue',
        failure: null,
        lastNativeState: null,
        createdAt: now,
        updatedAt: now,
      }
    })
    return { builtRequest: built.request }
  }

  const invoke = (executionId: string, turnId: string, callId: string, tool: string, args: JsonObject) => {
    const exec = host.lookupExecution(executionId)!
    return (host as unknown as {
      tool(
        id: string,
        call: DynamicToolCall,
        context: GoalEpochOperationContext,
      ): Promise<{ success: boolean; contentItems: Array<{ type: string; text: string }> }>
    }).tool(
      executionId,
      { threadId: exec.nativeThreadId!, turnId, callId, tool, namespace: null, arguments: args },
      {
        signal: new AbortController().signal,
        rootThreadId: exec.nativeThreadId!,
        callerThreadId: exec.nativeThreadId!,
        parentThreadId: null,
        depth: 0,
        turnId,
        status: 'root',
        grantId: null,
        assignmentId: exec.assignmentId,
        executionId,
      } as GoalEpochOperationContext,
    )
  }

  return {
    host,
    peerController,
    formalCalls,
    orgWrites,
    pauseRequests,
    addFormalParticipant,
    invoke,
    setCollaboration: (next: Role1CollaborationPolicy) => { currentCollaboration = next },
  }
}

test('participant peer timings separate retained exchanges, formal sessions and failure handling', async () => {
  await withTempDir('rh-peer-timing-', async (dir) => {
    const observer = new MissionExecutionObserver({ runtimeDir: dir, missionId: 'mission', releaseSha: 'a'.repeat(40) },
      { limits: { diskReserveBytes: 0 } })
    try {
      const backend = new FakePeerBackend()
      backend.responseFn = () => 'PRIVATE independent assessment.\nPEER_VERDICT: CONCUR'
      const h = await createFormalReviewHostHarness(dir, PAIRED_POLICY, backend, { observer, bsd: true })
      await h.addFormalParticipant({
        executionId: 'formal', participantId: 'p-formal', assignmentId: 'assignment-formal', role: 'admitter',
        targetKind: 'evidence', targetIdentity: COMPLETE_CLAIM_ADMISSION_CASE_PREFIX + 'e'.repeat(64),
      })
      for (const execution of ['exec-role1', 'formal']) {
        const invoke = async (id: string, args: JsonObject) => {
          const result = execution === 'exec-role1'
            ? await h.invoke(execution, 'turn', execution + id, 'rh_mission_organization',
              { operation: PEER_DISCUSS_ORGANIZATION_OPERATION, input: args })
            : await h.invoke(execution, 'turn', execution + id, PEER_DISCUSS_TOOL_NAME, args)
          return JSON.parse(result.contentItems[0]!.text)
        }
        const begin = await invoke('-b', { operation: 'begin', question: 'PRIVATE question', draft: 'PRIVATE draft' })
        assert.equal(begin.draft_withheld, true)
        const exchanged = await invoke('-e', { operation: 'exchange', run_id: begin.run_id, expected_revision: 1,
          message: 'PRIVATE challenge' })
        assert.equal(exchanged.peer_verdict, 'concur')
        const closed = await invoke('-c', { operation: 'close', run_id: begin.run_id, expected_revision: 2,
          summary: 'PRIVATE summary' })
        assert.equal(closed.status, 'closed')
      }
      backend.nextError = new Error('PRIVATE session failure')
      const refusal = await h.invoke('formal', 'turn', 'failed', PEER_DISCUSS_TOOL_NAME,
        { operation: 'begin', question: 'PRIVATE retry', draft: 'PRIVATE draft' })
      assert.equal(JSON.parse(refusal.contentItems[0]!.text).action, 'pause_formal_review')
      await observer.flush()
      const { observations } = await readRhObservationRows(dir, observer.incarnation)
      const rows = observations.filter(row => row.source_method === 'rh_mission/participant_operation_timing')
      assert.equal(rows.length, 7)
      const read = async (id: string, action: string) => {
        const row = rows.find(item => item.identity.operation_id === id)
        assert.ok(row)
        const { text } = await readRhObservationContent(dir, row.content[0]!)
        assert.doesNotMatch(text, /PRIVATE|peer-run-/)
        const snapshot = JSON.parse(text)
        assert.equal(snapshot.action, action)
        const measured = snapshot.host_stage_timings as ReturnType<ParticipantTimings['snapshot']>
        assert.equal(measured.peer_snapshot?.calls, 1)
        assert.equal(measured.peer_scope_queue?.calls, 1)
        return measured
      }
      const retained = await read('exec-role1-e', 'peer_discuss')
      assert.equal(retained.peer_formal_metadata, undefined)
      assert.equal(retained.peer_exchange?.calls, 1)
      assert.equal(retained.peer_session?.calls, 1)
      assert.equal(retained.peer_prompt?.calls, 1)
      assert.equal(retained.peer_persist?.calls, 1)
      assert.equal(retained.peer_split_wait, undefined)
      const formal = await read('formal-b', 'begin')
      assert.equal(formal.peer_formal_metadata?.calls, 1)
      assert.equal(formal.peer_begin?.calls, 1)
      assert.equal(formal.peer_prompt?.calls, 1)
      const closed = await read('formal-c', 'close')
      assert.equal(closed.peer_close?.calls, 1)
      assert.equal(closed.peer_session_close?.calls, 1)
      assert.equal(closed.peer_prompt, undefined)
      const failed = await read('failed', 'begin')
      assert.equal(failed.peer_session?.failed_calls, 1)
      assert.equal(failed.peer_prompt, undefined)
      assert.equal(failed.peer_pause?.calls, 1)
    } finally {
      await observer.close()
    }
  })
})

test('Formal Review Suite 3: routine intermediate admission_reviewer is NOT gated in paired mode; A1 & pivotal reviews ARE gated in paired and unlocked in solo', async () => {
  await withTempDir('rh-peer-formal-gate-', async (dir) => {
    const backend = new FakePeerBackend()
    const h = await createFormalReviewHostHarness(dir, PAIRED_POLICY, backend, { bsd: true })

    // 1. Routine intermediate admission_reviewer -> UNLOCKED, NO peer tool, NO formal collaboration policy!
    const interCase = `${INTERMEDIATE_ADMISSION_CASE_PREFIX}${'1'.repeat(64)}`
    const { builtRequest: interReq } = await h.addFormalParticipant({
      executionId: 'exec-inter-rev',
      participantId: 'p-inter-rev',
      assignmentId: 'assign-inter-rev',
      role: 'admission_reviewer',
      targetKind: 'evidence',
      targetIdentity: interCase,
      retainedOldAdmissionTool: true,
    })
    assert.equal(interReq.dynamicTools?.some((t) => t.name === PEER_DISCUSS_TOOL_NAME), false)
    assert.equal(interReq.developerInstructions.includes('Cross-model formal review peer deliberation'), false)

    const interOrgUsage = JSON.parse(
      (await h.invoke('exec-inter-rev', 't1', 'u-inter', 'rh_mission_organization', { operation: 'usage', input: {} })).contentItems[0]!.text,
    )
    assert.equal(PEER_DISCUSS_ORGANIZATION_OPERATION in interOrgUsage, false)

    const interPeerAttempt = JSON.parse(
      (await h.invoke('exec-inter-rev', 't1', 'p-inter', PEER_DISCUSS_TOOL_NAME, { operation: 'usage' })).contentItems[0]!.text,
    )
    assert.equal(interPeerAttempt.error.code, 'mission_operation_not_allowed')

    // Routine intermediate submit succeeds immediately with ZERO Gemini prompt!
    const interSubmit = await h.invoke('exec-inter-rev', 't1', 'sub-inter', 'rh_mission_admission', {
      mode: 'submit',
      review_finding: 'no_material_objection',
    })
    assert.equal(interSubmit.success, true)
    assert.equal(backend.prompts.length, 0)
    assert.equal(h.formalCalls.length, 1)

    // Retained submit_intermediate_review for routine intermediate reviewer also succeeds immediately!
    const interRetainedSubmit = await h.invoke('exec-inter-rev', 't1', 'sub-inter-ret', 'rh_mission_organization', {
      operation: 'submit_intermediate_review',
      input: { mode: 'submit', review_finding: 'no_material_objection', second_judgment_reason: 'Pivotal step check' },
    })
    assert.equal(interRetainedSubmit.success, true)
    assert.equal(h.formalCalls.length, 2)
    assert.equal(backend.prompts.length, 0)

    // 2. candidate_a1_reviewer -> GATED in paired mode!
    const { builtRequest: a1Req } = await h.addFormalParticipant({
      executionId: 'exec-a1-triage',
      participantId: 'p-a1-triage',
      assignmentId: 'assign-a1-triage',
      role: 'candidate_a1_reviewer',
      targetKind: 'candidate',
      targetIdentity: 'cand-rh-complete-7',
    })
    assert.equal(a1Req.dynamicTools?.some((t) => t.name === PEER_DISCUSS_TOOL_NAME), true)
    assert.equal(a1Req.dynamicTools?.find((t) => t.name === PEER_DISCUSS_TOOL_NAME)?.description, FORMAL_REVIEW_PEER_DISCUSS_TOOL_SPEC.description)
    assert.ok(a1Req.developerInstructions.includes('Cross-model formal review peer deliberation is ENABLED'))

    // Read-only formal calls remain COMPLETELY UNLOCKED before peer_discuss!
    const a1Retrieve = await h.invoke('exec-a1-triage', 't1', 'a1-ret', 'rh_mission_a1_review', { mode: 'retrieve', page_size: 1 })
    assert.equal(a1Retrieve.success, true)
    const a1Usage = await h.invoke('exec-a1-triage', 't1', 'a1-usg', 'rh_mission_a1_review', { mode: 'usage' })
    assert.equal(a1Usage.success, true)
    const a1Grant = await h.invoke('exec-a1-triage', 't1', 'a1-gnt', 'rh_mission_formal_grant', { participant_id: 'p-a1-triage', assignment_revision: 1 })
    assert.equal(a1Grant.success, true)

    // Submit BEFORE peer_discuss -> hard rejected BEFORE Core dispatch!
    const formalCallsBeforeReject = h.formalCalls.length
    const a1Blocked = await h.invoke('exec-a1-triage', 't1', 'a1-sub-blocked', 'rh_mission_a1_review', {
      mode: 'submit',
      disposition: 'admission_ready',
    })
    assert.equal(a1Blocked.success, false)
    const a1BlockedBody = JSON.parse(a1Blocked.contentItems[0]!.text)
    assert.equal(a1BlockedBody.status, 'rejected')
    assert.equal(a1BlockedBody.error.code, 'peer_deliberation_required')
    assert.equal(a1BlockedBody.error.outcome, 'not_executed')
    assert.equal(h.formalCalls.length, formalCallsBeforeReject, 'Core formal() must NOT be called before deliberation closes')

    // Begin withholds adjudicator draft, uses adversarial formal-review prompt (NOT Role1 prompt)!
    const secretA1Draft = 'SECRET_A1_TRIAGE_DRAFT_991: Candidate looks admission_ready.'
    const a1Begin = JSON.parse(
      (await h.invoke('exec-a1-triage', 't1', 'a1-beg', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Audit candidate cand-rh-complete-7 for fatal gaps, preprint reliance, or circularity.',
        draft: secretA1Draft,
        store_refs: ['evidence:proof-body@1'],
      })).contentItems[0]!.text,
    )
    assert.equal(a1Begin.status, 'ok')
    assert.equal(a1Begin.peer_kind, 'formal_review')
    assert.equal(a1Begin.draft_withheld, true)
    assert.equal(backend.prompts.length, 1)
    assert.equal(backend.prompts[0]!.text.includes(secretA1Draft), false, 'begin MUST withhold adjudicator draft')
    assert.ok(backend.prompts[0]!.text.includes('candidate:cand-rh-complete-7@1'))
    assert.ok(backend.prompts[0]!.text.includes('arXiv'))
    assert.equal(backend.prompts[0]!.text.includes('zero-based continuation'), false)

    // Still locked while run is open!
    const a1BlockedOpen = await h.invoke('exec-a1-triage', 't1', 'a1-sub-open', 'rh_mission_a1_review', {
      mode: 'submit',
      disposition: 'admission_ready',
    })
    assert.equal(a1BlockedOpen.success, false)
    assert.equal(JSON.parse(a1BlockedOpen.contentItems[0]!.text).open_run.run_id, a1Begin.run_id)
    assert.equal(h.formalCalls.length, formalCallsBeforeReject)

    // Exchange reveals draft -> CONCUR -> close -> ephemeral session closed -> submit SUCCEEDS!
    backend.responseFn = () => 'Checked all hypotheses, local primes, and citations.\nPEER_VERDICT: CONCUR'
    const a1Ex = JSON.parse(
      (await h.invoke('exec-a1-triage', 't1', 'a1-ex1', PEER_DISCUSS_TOOL_NAME, {
        operation: 'exchange',
        run_id: a1Begin.run_id,
        expected_revision: 1,
        message: 'Here is my draft assessment; check p=2 normalization.',
      })).contentItems[0]!.text,
    )
    assert.equal(a1Ex.status, 'ok')
    assert.equal(a1Ex.draft_revealed, true)
    assert.equal(a1Ex.peer_verdict, 'concur')
    assert.equal(a1Ex.can_close, true)
    assert.ok(backend.prompts[1]!.text.includes(secretA1Draft))

    const a1Close = JSON.parse(
      (await h.invoke('exec-a1-triage', 't1', 'a1-cl1', PEER_DISCUSS_TOOL_NAME, {
        operation: 'close',
        run_id: a1Begin.run_id,
        expected_revision: 2,
        summary: 'Independent adversarial check concurred after p=2 verification.',
      })).contentItems[0]!.text,
    )
    assert.equal(a1Close.status, 'closed')
    assert.equal(a1Close.peer_kind, 'formal_review')
    assert.equal(a1Close.formal_submission_unlocked, true)
    assert.equal(a1Close.resolution, 'agreed')
    assert.ok(backend.closedSessions.includes(formalReviewScopeKey('exec-a1-triage')))

    const a1SubmitOk = await h.invoke('exec-a1-triage', 't1', 'a1-sub-ok', 'rh_mission_a1_review', {
      mode: 'submit',
      disposition: 'admission_ready',
    })
    assert.equal(a1SubmitOk.success, true)
    assert.equal(h.formalCalls.length, formalCallsBeforeReject + 1)
    const a1Prov = h.peerController.readProvenanceLog().at(-1)!
    assert.equal(a1Prov.provenance, 'paired_deliberated')
    assert.equal(a1Prov.peerKind, 'formal_review')
    assert.equal(a1Prov.formalReviewRole, 'candidate_a1_reviewer')
    assert.equal(a1Prov.formalTargetIdentity, 'cand-rh-complete-7')
    assert.equal(a1Prov.resolution, 'agreed')
    assert.equal(a1Prov.runId, a1Begin.run_id)

    // 3. A1 complete-target admission_reviewer (resumed thread without native peer tool -> uses rh_mission_organization peer_discuss!)
    //    AND closes at max_rounds with DISSENT -> reminds adjudicator to address/preserve concrete objections and unlocks submit!
    const a1CaseId = `${COMPLETE_CLAIM_ADMISSION_CASE_PREFIX}${'c'.repeat(64)}`
    const { builtRequest: a1AdmRevReq } = await h.addFormalParticipant({
      executionId: 'exec-a1-adm-rev',
      participantId: 'p-a1-adm-rev',
      assignmentId: 'assign-a1-adm-rev',
      role: 'admission_reviewer',
      targetKind: 'evidence',
      targetIdentity: a1CaseId,
      resumedWithoutPeerTool: true,
    })
    assert.equal(a1AdmRevReq.dynamicTools?.some((t) => t.name === PEER_DISCUSS_TOOL_NAME), true)

    // Organization usage exposes formal-review peer_discuss guide for resumed A1 admission_reviewer!
    const a1AdmOrgUsage = JSON.parse(
      (await h.invoke('exec-a1-adm-rev', 't1', 'u-a1-adm', 'rh_mission_organization', { operation: 'usage', input: {} })).contentItems[0]!.text,
    )
    assert.deepEqual(a1AdmOrgUsage[PEER_DISCUSS_ORGANIZATION_OPERATION], FORMAL_REVIEW_PEER_DISCUSS_ORGANIZATION_GUIDE)

    // Submit blocked before peer_discuss!
    const a1AdmBlocked = await h.invoke('exec-a1-adm-rev', 't1', 'sub-a1-adm-blk', 'rh_mission_admission', {
      mode: 'submit',
      review_finding: 'no_material_objection',
    })
    assert.equal(a1AdmBlocked.success, false)
    assert.equal(JSON.parse(a1AdmBlocked.contentItems[0]!.text).error.code, 'peer_deliberation_required')

    // Run full Split -> Merge (max_rounds=3 DISSENT) via rh_mission_organization operation="peer_discuss"!
    backend.responseFn = () => 'Independent review finds arXiv:2501.99999 hypothesis unchecked.'
    const admBeg = JSON.parse(
      (await h.invoke('exec-a1-adm-rev', 't1', 'org-b', 'rh_mission_organization', {
        operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
        input: { operation: 'begin', question: 'Check A1 Case complete proof', draft: 'Draft: no_material_objection' },
      })).contentItems[0]!.text,
    )
    assert.equal(admBeg.status, 'ok')
    backend.responseFn = () => 'Unconvinced.\nPEER_VERDICT: CONTINUE'
    const admEx1 = JSON.parse(
      (await h.invoke('exec-a1-adm-rev', 't1', 'org-e1', 'rh_mission_organization', {
        operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
        input: { operation: 'exchange', run_id: admBeg.run_id, expected_revision: 1, message: 'Lemma 3 suffices.' },
      })).contentItems[0]!.text,
    )
    assert.equal(admEx1.can_close, false)

    // Premature close rejected while rounds remain!
    const prematureClose = JSON.parse(
      (await h.invoke('exec-a1-adm-rev', 't1', 'org-cl-pre', 'rh_mission_organization', {
        operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
        input: { operation: 'close', run_id: admBeg.run_id, expected_revision: 2, summary: 'Closing early' },
      })).contentItems[0]!.text,
    )
    assert.equal(prematureClose.error.code, 'peer_convergence_required')

    backend.responseFn = () => 'Still fatal.\nPEER_VERDICT: DISSENT\nPEER_DISSENT_STATEMENT: Preprint Theorem 4.2 requires squarefree conductor; not checked at p=2.'
    const admEx2 = JSON.parse(
      (await h.invoke('exec-a1-adm-rev', 't1', 'org-e2', 'rh_mission_organization', {
        operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
        input: { operation: 'exchange', run_id: admBeg.run_id, expected_revision: 2, message: 'Maintained position.' },
      })).contentItems[0]!.text,
    )
    assert.equal(admEx2.peer_verdict, 'dissent')
    assert.equal(admEx2.can_close, true)

    const admClose = JSON.parse(
      (await h.invoke('exec-a1-adm-rev', 't1', 'org-cl', 'rh_mission_organization', {
        operation: PEER_DISCUSS_ORGANIZATION_OPERATION,
        input: {
          operation: 'close',
          run_id: admBeg.run_id,
          expected_revision: 3,
          summary: 'Closed at max_rounds with dissent recorded.',
          unresolved_disagreements: ['Preprint Theorem 4.2 squarefree conductor hypothesis at p=2'],
        },
      })).contentItems[0]!.text,
    )
    assert.equal(admClose.status, 'closed')
    assert.equal(admClose.resolution, 'resolved_with_dissent')
    assert.ok(String(admClose.peer_final_dissent).includes('squarefree conductor'))
    assert.ok(String(admClose.adjudication_reminder).includes('directly address or explicitly preserve'))

    // Submit now unlocks (Option 2: Gemini cannot unilaterally veto, Astra retains adjudication authority)!
    const a1AdmOk = await h.invoke('exec-a1-adm-rev', 't1', 'sub-a1-adm-ok', 'rh_mission_admission', {
      mode: 'submit',
      review_finding: 'material_objection',
    })
    assert.equal(a1AdmOk.success, true)
    assert.equal(h.peerController.readProvenanceLog().at(-1)?.resolution, 'resolved_with_dissent')

    // 4. admitter on a PIVOTAL intermediate Case (second_judgment_reason) -> ALWAYS gated in paired mode!
    const pivotalInterCase = `${INTERMEDIATE_ADMISSION_CASE_PREFIX}${'2'.repeat(64)}`
    const { builtRequest: admitterReq } = await h.addFormalParticipant({
      executionId: 'exec-admitter-pivotal',
      participantId: 'p-admitter-pivotal',
      assignmentId: 'assign-admitter-pivotal',
      role: 'admitter',
      targetKind: 'evidence',
      targetIdentity: pivotalInterCase,
    })
    assert.equal(admitterReq.dynamicTools?.some((t) => t.name === PEER_DISCUSS_TOOL_NAME), true)

    const admitterBlocked = await h.invoke('exec-admitter-pivotal', 't1', 'adm-blk', 'rh_mission_admission', {
      mode: 'submit',
      disposition: 'authorize_exact_delta',
    })
    assert.equal(admitterBlocked.success, false)
    assert.equal(JSON.parse(admitterBlocked.contentItems[0]!.text).error.code, 'peer_deliberation_required')

    // 5. Switch to SOLO mode -> admitter & newly constructed A1 reviewer are completely UNLOCKED!
    h.setCollaboration(SOLO_POLICY)
    const { builtRequest: soloA1Req } = await h.addFormalParticipant({
      executionId: 'exec-a1-solo',
      participantId: 'p-a1-solo',
      assignmentId: 'assign-a1-solo',
      role: 'candidate_a1_reviewer',
      targetKind: 'candidate',
      targetIdentity: 'cand-solo-1',
    })
    assert.equal(soloA1Req.dynamicTools?.some((t) => t.name === PEER_DISCUSS_TOOL_NAME), false)
    assert.equal(soloA1Req.developerInstructions.includes('Cross-model formal review peer deliberation'), false)

    const admitterSoloOk = await h.invoke('exec-admitter-pivotal', 't2', 'adm-solo-ok', 'rh_mission_admission', {
      mode: 'submit',
      disposition: 'authorize_exact_delta',
    })
    assert.equal(admitterSoloOk.success, true)
    assert.equal(h.peerController.readProvenanceLog().at(-1)?.provenance, 'solo_selected')
  })
})

test('Formal Review Suite 4: strict session & state isolation under concurrent Role1 and formal-review deliberations', async () => {
  await withTempDir('rh-peer-formal-iso-', async (dir) => {
    let resolveRole1Prompt!: (v: { text: string; stopReason: string }) => void
    let markRole1Started!: () => void
    const role1PromptEntered = new Promise<void>((resolve) => { markRole1Started = resolve })

    const backend = new FakePeerBackend()
    const origPrompt = backend.prompt.bind(backend)
    backend.prompt = async (sessionId: string, text: string) => {
      if (text.includes('ROLE1_CONCURRENT_QUESTION')) {
        backend.prompts.push({ sessionId, text })
        markRole1Started()
        return new Promise((resolve) => { resolveRole1Prompt = resolve })
      }
      return origPrompt(sessionId, text)
    }

    const h = await createFormalReviewHostHarness(dir, PAIRED_POLICY, backend)
    await h.addFormalParticipant({
      executionId: 'exec-a1-iso',
      participantId: 'p-a1-iso',
      assignmentId: 'assign-a1-iso',
      role: 'candidate_a1_reviewer',
      targetKind: 'candidate',
      targetIdentity: 'cand-iso-1',
    })
    await h.addFormalParticipant({
      executionId: 'exec-admitter-iso',
      participantId: 'p-admitter-iso',
      assignmentId: 'assign-admitter-iso',
      role: 'admitter',
      targetKind: 'evidence',
      targetIdentity: `${COMPLETE_CLAIM_ADMISSION_CASE_PREFIX}${'e'.repeat(64)}`,
    })

    // Kick off a slow Role1 begin prompt in flight!
    const role1BeginPromise = h.invoke('exec-role1', 't-r1', 'r1-beg', PEER_DISCUSS_TOOL_NAME, {
      operation: 'begin',
      question: 'ROLE1_CONCURRENT_QUESTION: portfolio reallocation',
      draft: 'Role1 private strategic draft',
    })
    await role1PromptEntered

    // WHILE Role1 is still blocked inside Gemini prompt, formal reviewer completes its ENTIRE begin -> exchange -> close
    // WITHOUT being blocked by Role1 and WITHOUT clobbering Role1's session or holders state!
    backend.responseFn = () => 'Independent formal check.\nPEER_VERDICT: CONCUR'
    const a1Beg = JSON.parse(
      (await h.invoke('exec-a1-iso', 't-a1', 'a1-b', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Audit cand-iso-1',
        draft: 'A1 draft',
      })).contentItems[0]!.text,
    )
    assert.equal(a1Beg.status, 'ok')

    const a1Ex = JSON.parse(
      (await h.invoke('exec-a1-iso', 't-a1', 'a1-e', PEER_DISCUSS_TOOL_NAME, {
        operation: 'exchange',
        run_id: a1Beg.run_id,
        expected_revision: 1,
        message: 'Confirming.',
      })).contentItems[0]!.text,
    )
    assert.equal(a1Ex.peer_verdict, 'concur')

    const a1Cl = JSON.parse(
      (await h.invoke('exec-a1-iso', 't-a1', 'a1-c', PEER_DISCUSS_TOOL_NAME, {
        operation: 'close',
        run_id: a1Beg.run_id,
        expected_revision: 2,
        summary: 'Concurred.',
      })).contentItems[0]!.text,
    )
    assert.equal(a1Cl.status, 'closed')

    // Now finish Role1's concurrent begin!
    resolveRole1Prompt({ text: 'Role1 independent peer analysis.', stopReason: 'end_turn' })
    const role1Beg = JSON.parse((await role1BeginPromise).contentItems[0]!.text)
    assert.equal(role1Beg.status, 'ok')

    // Verify ZERO session reuse and ZERO holders pollution in role1-peer-deliberations.json!
    const role1Run = h.peerController.readRun(role1Beg.run_id)!
    const a1Run = h.peerController.readRun(a1Beg.run_id)!
    assert.notEqual(role1Run.peerSessionId, a1Run.peerSessionId)
    assert.equal(backend.sessionRequests.find((r) => r.peerKind === 'formal_review')?.existingSessionId, null)
    const persisted = JSON.parse(await fs.promises.readFile(h.peerController.statePath, 'utf8')) as {
      holders: Record<string, { peerSessionId: string }>
    }
    assert.deepEqual(Object.keys(persisted.holders), ['p-role1'])
    assert.equal(persisted.holders['p-role1']!.peerSessionId, role1Run.peerSessionId)

    // Cross-scope run hijacking is blocked!
    const crossEx = JSON.parse(
      (await h.invoke('exec-admitter-iso', 't-adm', 'x-ex', PEER_DISCUSS_TOOL_NAME, {
        operation: 'exchange',
        run_id: role1Beg.run_id,
        expected_revision: 1,
        message: 'Hijack attempt',
      })).contentItems[0]!.text,
    )
    assert.equal(crossEx.error.code, 'peer_run_holder_mismatch')

    // Closing A1 reviewer's run does NOT unlock admitter or Role1!
    const admitterStillLocked = await h.invoke('exec-admitter-iso', 't-adm', 'adm-lock', 'rh_mission_admission', {
      mode: 'submit',
      disposition: 'authorize_exact_delta',
    })
    assert.equal(admitterStillLocked.success, false)
    assert.equal(JSON.parse(admitterStillLocked.contentItems[0]!.text).error.code, 'peer_deliberation_required')

    const role1StillLocked = await h.invoke('exec-role1', 't-r1', 'r1-lock', 'rh_mission', {
      operation: 'record_strategy',
      input: { mission_continuation: 'continue' },
    })
    assert.equal(role1StillLocked.success, false)
    assert.equal(JSON.parse(role1StillLocked.contentItems[0]!.text).error.code, 'peer_deliberation_required')
  })
})

test('Formal Review Suite 5: peer quota/unavailability ALWAYS fails closed on gated formal reviews without bypassing or crashing Host', async () => {
  await withTempDir('rh-peer-formal-failclosed-', async (dir) => {
    const backend = new FakePeerBackend()
    // Even with Role1 configured to degrade_to_solo_with_notice AND a throwing pause callback,
    // gated formal reviews MUST fail closed without bypassing Gemini or crashing the Host!
    const h = await createFormalReviewHostHarness(dir, PAIRED_POLICY, backend, { pauseThrows: true })
    await h.addFormalParticipant({
      executionId: 'exec-a1-quota',
      participantId: 'p-a1-quota',
      assignmentId: 'assign-a1-quota',
      role: 'candidate_a1_reviewer',
      targetKind: 'candidate',
      targetIdentity: 'cand-quota-1',
    })

    backend.nextError = new Error('429 RESOURCE_EXHAUSTED: Gemini peer quota exhausted')
    const unavailRes = JSON.parse(
      (await h.invoke('exec-a1-quota', 't1', 'b-quota', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Verify cand-quota-1',
        draft: 'Draft assessment',
      })).contentItems[0]!.text,
    )
    assert.equal(unavailRes.status, 'peer_unavailable')
    assert.equal(unavailRes.action, 'pause_formal_review')
    assert.equal(unavailRes.peer_kind, 'formal_review')
    assert.equal(unavailRes.error_code, 'peer_quota_exhausted')
    assert.equal(h.pauseRequests.length, 1)
    assert.equal(h.pauseRequests[0]!.reason, 'formal_review_peer_unavailable')
    assert.equal(h.pauseRequests[0]!.detail.error_code, 'peer_quota_exhausted')

    // Formal submit MUST STILL BE REJECTED (no silent solo bypass)!
    const submitBlocked = await h.invoke('exec-a1-quota', 't1', 'sub-quota', 'rh_mission_a1_review', {
      mode: 'submit',
      disposition: 'admission_ready',
    })
    assert.equal(submitBlocked.success, false)
    const submitBody = JSON.parse(submitBlocked.contentItems[0]!.text)
    assert.equal(submitBody.status, 'rejected')
    assert.equal(submitBody.error.code, 'peer_deliberation_required')
    assert.equal(submitBody.error.outcome, 'not_executed')
    assert.equal(submitBody.error.peer_unavailable_error_code, 'peer_quota_exhausted')
    assert.equal(h.formalCalls.length, 0)

    // Unconfigured backend (null) also fails closed!
    const dirUnconf = path.join(dir, 'unconfigured')
    await fs.promises.mkdir(dirUnconf, { recursive: true })
    const hUnconf = await createFormalReviewHostHarness(dirUnconf, PAIRED_POLICY, null)
    await hUnconf.addFormalParticipant({
      executionId: 'exec-adm-unconf',
      participantId: 'p-adm-unconf',
      assignmentId: 'assign-adm-unconf',
      role: 'admitter',
      targetKind: 'evidence',
      targetIdentity: `${COMPLETE_CLAIM_ADMISSION_CASE_PREFIX}${'f'.repeat(64)}`,
    })
    const unconfBegin = JSON.parse(
      (await hUnconf.invoke('exec-adm-unconf', 't1', 'b-unconf', PEER_DISCUSS_TOOL_NAME, {
        operation: 'begin',
        question: 'Audit Case',
        draft: 'Draft Decision',
      })).contentItems[0]!.text,
    )
    assert.equal(unconfBegin.status, 'peer_unavailable')
    assert.equal(unconfBegin.action, 'pause_formal_review')
    assert.equal(unconfBegin.error_code, 'peer_backend_unconfigured')
    assert.equal(hUnconf.pauseRequests.length, 1)

    const unconfSubmit = await hUnconf.invoke('exec-adm-unconf', 't1', 'sub-unconf', 'rh_mission_admission', {
      mode: 'submit',
      disposition: 'authorize_exact_delta',
    })
    assert.equal(unconfSubmit.success, false)
    assert.equal(JSON.parse(unconfSubmit.contentItems[0]!.text).error.code, 'peer_deliberation_required')
    assert.equal(hUnconf.formalCalls.length, 0)
  })
})
