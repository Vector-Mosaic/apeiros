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
import type { JsonObject, ParticipantBinding, ParticipantMissionOwnerBridge } from './mission-bridge.js'
import {
  ParticipantMissionHost,
  type ParticipantBoundaryCallbacks,
  type ParticipantBoundaryFactory,
  type ParticipantNativeExecution,
  type ParticipantOperationalControl,
  type ParticipantToolOwners,
} from './participant-host.js'
import { effectiveParticipantModelRequest, participantRole1CollaborationText } from './participant-model-policy.js'
import {
  AcpRole1PeerBackend,
  PEER_DISCUSS_ORGANIZATION_OPERATION,
  PEER_DISCUSS_TOOL_NAME,
  PEER_DISCUSS_TOOL_SPEC,
  Role1PeerDeliberationController,
  buildDefaultPeerReadOnlyTools,
  type PairedRole1CollaborationPolicy,
  type Role1PeerBackend,
  type Role1PeerSessionRequest,
} from './participant-peer-discuss.js'
import { participantRuntimeHelperAuthorityText, participantRuntimePolicyText } from './participant-runtime-policy.js'
import { ParticipantStateStore } from './participant-state.js'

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
  readonly sessionRequests: Role1PeerSessionRequest[] = []
  readonly prompts: Array<{ sessionId: string; text: string }> = []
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

  async close() {
    this.closed += 1
  }
}

function makeV4State(collaboration: Role1CollaborationPolicy): JsonObject {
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
    reasoning_effort: 'ultra',
    helper_reasoning_effort: 'high',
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

function makeHostSnapshot(collaboration: Role1CollaborationPolicy): JsonObject {
  const currentState = makeV4State(collaboration)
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
    const controller = new Role1PeerDeliberationController({
      missionId: 'mission.example.rh.fixture1',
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
    const omittedOut = effectiveParticipantModelRequest(baseReq, basePolicy)
    assert.equal(soloOut.developerInstructions, omittedOut.developerInstructions)

    const helperAuth = participantRuntimeHelperAuthorityText(true)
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
      missionId: 'mission.example.bsd.fixture1',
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
    backend.responseFn = () => 'Peer rebuttal: Heegner points vanish at analytic rank >= 2.'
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
    assert.equal(ex1.rounds_remaining, 1)
    assert.equal(backend.prompts.length, 2)
    assert.ok(backend.prompts[1]!.text.includes(secretDraft))
    assert.ok(backend.prompts[1]!.text.includes('Here is my critique of your Selmer obstruction point.'))

    // Second exchange does NOT re-dump the initial draft a second time.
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
    assert.equal(closed.provenance, 'paired_deliberated')
    const finalRun = controller.readRun(runId)!
    assert.equal(finalRun.status, 'closed')
    assert.deepEqual(finalRun.unresolvedDisagreements, ['Exact p-adic height normalization choice'])
  })
})

// Scenario 3: Read-only peer enforcement via AcpRole1PeerBackend (both direct handler AND real ACP/MCP wire).
test('Scenario 3: AcpRole1PeerBackend enforces strict read-only Store access and hard-rejects writes', async () => {
  await withTempDir('rh-peer-s3-', async (dir) => {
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
    const orientRes = await callMcp(mcpSpec, 'rh_mission', { operation: 'orient', input: {}, toolSummary: 'orient' });
    const writeAttempt = await callMcp(mcpSpec, 'rh_mission', { operation: 'record_strategy', input: { mission_continuation: 'continue' } });
    const orgWriteAttempt = await callMcp(mcpSpec, 'rh_mission_organization', { operation: 'assign_work', input: {} });
    const execAttempt = await callMcp(mcpSpec, 'rh_mission_workspace_exec', { action: 'run_command', command: 'id' });
    send({
      method: 'session/update',
      params: {
        sessionId: sid,
        update: {
          sessionUpdate: 'agent_message_chunk',
          content: { type: 'text', text: JSON.stringify({ orientRes, writeAttempt, orgWriteAttempt, execAttempt }) },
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
        return { success: true, contentItems: [{ type: 'inputText', text: JSON.stringify({ ok: true, tool: toolName }) }] }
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
        missionId: 'mission.example.rh.fixture1',
        holderGeneration: CALLER_A.participantId,
        policy: PAIRED_POLICY,
        existingSessionId: null,
        caller: CALLER_A,
      })
      assert.equal(sess.sessionId, 'acp-peer-session-1')
      const hashPrefix = createHash('sha256').update(CALLER_A.participantId).digest('hex').slice(0, 16)
      const peerRulePath = path.join(dir, 'role1-peer', hashPrefix, '.agents', 'rules', 'rh_00_peer_role.md')
      assert.equal(fs.existsSync(peerRulePath), true)
      assert.ok((await fs.promises.readFile(peerRulePath, 'utf8')).includes('trigger: always_on'))

      const reply = await backend.prompt(sess.sessionId, 'Evaluate BSD Strategy.')
      const parsed = JSON.parse(reply.text)
      assert.equal(parsed.orientRes.result.isError, false)
      assert.equal(parsed.writeAttempt.result.isError, true)
      assert.ok(parsed.writeAttempt.result.content[0].text.includes('peer_read_only_violation'))
      assert.equal(parsed.orgWriteAttempt.result.isError, true)
      assert.ok(parsed.orgWriteAttempt.result.content[0].text.includes('peer_read_only_violation'))
      // Unregistered workspace_exec fails at MCP tools/call with Unknown tool error.
      assert.equal(parsed.execAttempt.error.code, -32602)

      // Verify NO write ever reached readOnlyToolHandler.
      assert.equal(dispatchedCalls.some((c) => c.args.operation === 'record_strategy' || c.args.operation === 'assign_work'), false)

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
      missionId: 'mission.example.rh.fixture1',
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
    const ex1 = await controller.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 1, message: 'Round 2' },
      { caller: CALLER_A, turnId: 't1', holderGeneration: CALLER_A.participantId, policy: tightPolicy, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(ex1.status, 'ok')
    assert.equal(ex1.rounds_remaining, 0)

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
      missionId: 'mission.example.rh.fixture1',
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
      missionId: 'mission.example.bsd.fixture1',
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
      missionId: 'mission.example.bsd.fixture1',
      runtimeDir: dir,
      backend: backend2,
    })
    const reloadedRun = controller2.readRun(runId)!
    assert.equal(reloadedRun.status, 'open')
    assert.equal(reloadedRun.revision, 1)
    assert.equal(reloadedRun.draftRevealed, false)
    assert.equal(reloadedRun.peerSessionId, savedSessionId)

    // Continue exchange after cold reload -> must resume exact saved peerSessionId and reveal draft!
    const ex = await controller2.execute(
      { operation: 'exchange', run_id: runId, expected_revision: 1, message: 'Continuing after pause' },
      { caller: CALLER_A, turnId: 'turn-2', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(ex.status, 'ok')
    assert.equal(ex.revision, 2)
    assert.equal(ex.draft_revealed, true)
    assert.equal(backend2.sessionRequests[0]!.existingSessionId, savedSessionId)
    assert.ok(backend2.prompts[0]!.text.includes('WITHHELD_BEFORE_PAUSE'))

    const closed = await controller2.execute(
      { operation: 'close', run_id: runId, expected_revision: 2, summary: 'Completed after pause/resume.' },
      { caller: CALLER_A, turnId: 'turn-2', holderGeneration: CALLER_A.participantId, policy: PAIRED_POLICY, storeCut: SAMPLE_STORE_CUT },
    )
    assert.equal(closed.status, 'closed')
    assert.equal(closed.revision, 3)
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
      hostSnapshot: async () => makeHostSnapshot(currentCollaboration),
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

    // Role1 consequential write (record_strategy) in turn-p1 records paired_deliberated provenance!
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
