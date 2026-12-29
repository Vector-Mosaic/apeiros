import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import readline from 'node:readline'
import test from 'node:test'
import { setTimeout as delay } from 'node:timers/promises'

import {
  AcpProcessClient,
  AntigravityAcpBoundary,
  HostWorkspaceExecutionRunner,
  ParticipantMcpBridge,
  WORKSPACE_EXEC_TOOL_SPEC,
  evaluateAcpPermission,
  isAcpQuotaError,
  materializeTrustedRules,
  parseAcpExecutorErrorChunk,
  sanitizeMcpSchemaForRe2,
  stripAgyInjectedToolMetadata,
  verifyAgyBinary,
  type AcpPermissionAudit,
} from './index.js'
import type {
  DynamicToolCall,
  DynamicToolSpec,
  GoalEpochDiagnosticEvent,
  GoalEpochStopContext,
  ManagedParticipantRequest,
} from '../../codex-thread-core/dist/index.js'

async function withTempDir<T>(prefix: string, fn: (dir: string) => Promise<T>): Promise<T> {
  const dir = await fs.promises.mkdtemp(path.join(os.tmpdir(), prefix))
  try {
    return await fn(dir)
  } finally {
    await fs.promises.rm(dir, { recursive: true, force: true })
  }
}

/**
 * Create a fast executable mock `agy` Node script speaking ACP JSON-RPC 2.0 over stdio.
 * Scenarios are controlled by prompt markers so a single script exercises start, resume,
 * permission gating, real MCP tool calls via `mcp-stdio-relay.js`, cancel, and quota errors.
 */
async function createMockAgyCli(dir: string): Promise<{ cliPath: string; sha256: string; logPath: string }> {
  const cliPath = path.join(dir, 'mock-agy')
  const logPath = path.join(dir, 'mock-agy-events.jsonl')
  const script = `#!/usr/bin/env node
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const readline = require('node:readline');

const logPath = ${JSON.stringify(logPath)};
function logEvent(evt) {
  fs.appendFileSync(logPath, JSON.stringify(evt) + '\\n');
}
logEvent({ event: 'spawn', argv: process.argv.slice(2), home: process.env.HOME, geminiApiKey: Boolean(process.env.GEMINI_API_KEY) });

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let nextOutId = 1000;
const pendingClientCalls = new Map();
let activeSessionId = null;
let mcpServerSpec = null;
let cancelledSessions = new Set();
let promptTimers = new Map();

function send(msg) {
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...msg }) + '\\n');
}

function requestClient(method, params) {
  const id = ++nextOutId;
  return new Promise((resolve, reject) => {
    pendingClientCalls.set(id, { resolve, reject });
    send({ id, method, params });
  });
}

async function callMcpTool(spec, toolName, args) {
  return await new Promise((resolve, reject) => {
    const child = spawn(spec.command, spec.args, { stdio: ['pipe', 'pipe', 'pipe'] });
    const childRl = readline.createInterface({ input: child.stdout, crlfDelay: Infinity });
    let step = 0;
    let settled = false;
    const finish = (err, val) => {
      if (settled) return;
      settled = true;
      childRl.close();
      child.kill('SIGTERM');
      if (err) reject(err); else resolve(val);
    };
    childRl.on('line', (line) => {
      if (!line.trim()) return;
      const msg = JSON.parse(line);
      if (msg.id === 1) {
        child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized', params: {} }) + '\\n');
        child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} }) + '\\n');
      } else if (msg.id === 2) {
        child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: toolName, arguments: args } }) + '\\n');
      } else if (msg.id === 3) {
        finish(null, msg.result || msg.error);
      }
    });
    child.on('error', (err) => finish(err));
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2024-11-05', capabilities: {}, clientInfo: { name: 'mock-agy', version: '1.0' } } }) + '\\n');
  });
}

rl.on('line', async (line) => {
  if (!line.trim()) return;
  const msg = JSON.parse(line);
  if (!msg.method && typeof msg.id === 'number' && pendingClientCalls.has(msg.id)) {
    const p = pendingClientCalls.get(msg.id);
    pendingClientCalls.delete(msg.id);
    if (msg.error) p.reject(new Error(msg.error.message));
    else p.resolve(msg.result);
    return;
  }

  if (msg.method === 'initialize') {
    send({ id: msg.id, result: { protocolVersion: 1, agentCapabilities: { promptCapabilities: { image: true } } } });
    return;
  }
  if (msg.method === 'session/new') {
    activeSessionId = 'acp-session-' + Math.random().toString(16).slice(2, 10);
    mcpServerSpec = (msg.params.mcpServers || [])[0] || null;
    logEvent({ event: 'session/new', sessionId: activeSessionId, cwd: msg.params.cwd, hasMcp: Boolean(mcpServerSpec) });
    send({
      id: msg.id,
      result: {
        sessionId: activeSessionId,
        models: {
          currentModelId: 'gemini-3.5-pro-high',
          availableModels: [{ modelId: 'gemini-3.5-pro-high' }, { modelId: 'gemini-3.5-pro' }],
        },
      },
    });
    return;
  }
  if (msg.method === 'session/resume') {
    activeSessionId = msg.params.sessionId;
    mcpServerSpec = (msg.params.mcpServers || [])[0] || null;
    logEvent({ event: 'session/resume', sessionId: activeSessionId });
    send({
      id: msg.id,
      result: {
        sessionId: activeSessionId,
        models: {
          currentModelId: 'gemini-3.5-pro-high',
          availableModels: [{ modelId: 'gemini-3.5-pro-high' }, { modelId: 'gemini-3.5-pro' }],
        },
      },
    });
    return;
  }
  if (msg.method === 'session/set_model') {
    logEvent({ event: 'session/set_model', modelId: msg.params.modelId });
    send({ id: msg.id, result: { models: { currentModelId: msg.params.modelId } } });
    return;
  }
  if (msg.method === 'session/cancel') {
    cancelledSessions.add(msg.params.sessionId);
    logEvent({ event: 'session/cancel', sessionId: msg.params.sessionId });
    const entry = promptTimers.get(msg.params.sessionId);
    if (entry) {
      clearTimeout(entry.timer);
      promptTimers.delete(msg.params.sessionId);
      send({ id: entry.id, result: { stopReason: 'cancelled' } });
    }
    return;
  }
  if (msg.method === 'session/prompt') {
    const sid = msg.params.sessionId;
    const text = (msg.params.prompt || []).map((p) => p.text || '').join('\\n');
    logEvent({ event: 'session/prompt', sessionId: sid, text });

    if (text.includes('[QUOTA_429]')) {
      send({ id: msg.id, error: { code: 429, message: '429 RESOURCE_EXHAUSTED: quota exceeded' } });
      return;
    }
    if (text.includes('[EXECUTOR_ERROR_QUOTA]')) {
      send({
        method: 'session/update',
        params: {
          sessionId: sid,
          update: {
            sessionUpdate: 'agent_message_chunk',
            content: {
              type: 'text',
              text: '\\n⚠ agent executor error: generating and executing: Error 429, Message: Quota exhausted for model, Status: RESOURCE_EXHAUSTED, Details: [map[@type:type.googleapis.com/google.rpc.ErrorInfo domain:cloudcode-pa.googleapis.com metadata:map[quotaResetDelay:3600s] reason:QUOTA_EXHAUSTED]]\\n',
            },
          },
        },
      });
      send({ id: msg.id, result: { stopReason: 'end_turn' } });
      return;
    }
    if (text.includes('[EXECUTOR_ERROR_TOOLBOX]')) {
      send({
        method: 'session/update',
        params: {
          sessionId: sid,
          update: {
            sessionUpdate: 'agent_message_chunk',
            content: {
              type: 'text',
              text: '\\n⚠ agent executor error: failed to build toolbox: invalid schema regex\\n',
            },
          },
        },
      });
      send({ id: msg.id, result: { stopReason: 'end_turn' } });
      return;
    }
    if (text.includes('[WAIT_CANCEL]')) {
      const timer = setTimeout(() => {
        promptTimers.delete(sid);
        send({ id: msg.id, result: { stopReason: 'end_turn' } });
      }, 30000);
      promptTimers.set(sid, { id: msg.id, timer });
      return;
    }
    if (text.includes('[TEST_PERMISSIONS_AND_TOOLS]')) {
      const deniedPerm = await requestClient('session/request_permission', {
        sessionId: sid,
        toolCall: { name: 'run_command', rawInput: { command: 'rm -rf /' } },
        options: [{ optionId: 'allow', kind: 'allow_once' }, { optionId: 'deny', kind: 'reject_once' }],
      });
      const allowedPerm = await requestClient('session/request_permission', {
        sessionId: sid,
        toolCall: { name: 'mcp_rh_mission_host_rh_mission', rawInput: { operation: 'orient' } },
        options: [{ optionId: 'allow', kind: 'allow_once' }, { optionId: 'deny', kind: 'reject_once' }],
      });
      logEvent({ event: 'permissions', deniedPerm, allowedPerm });
      const wsWrite = await callMcpTool(mcpServerSpec, 'rh_mission_workspace_exec', {
        action: 'write_file',
        path: 'proof-note.txt',
        content: 'verified-from-mcp',
        toolSummary: 'injected-by-agy',
      });
      const domainRes = await callMcpTool(mcpServerSpec, 'rh_mission', {
        operation: 'orient',
        input: {},
        toolSummary: 'injected-by-agy',
      });
      send({
        method: 'session/update',
        params: {
          sessionId: sid,
          update: {
            sessionUpdate: 'agent_thought_chunk',
            content: { type: 'text', text: 'Checking proof note.' },
          },
        },
      });
      send({
        method: 'session/update',
        params: {
          sessionId: sid,
          update: {
            sessionUpdate: 'agent_message_chunk',
            content: { type: 'text', text: 'Completed: ' + JSON.stringify({ wsWrite, domainRes }) },
          },
        },
      });
      send({ id: msg.id, result: { stopReason: 'end_turn' } });
      return;
    }
    send({
      method: 'session/update',
      params: {
        sessionId: sid,
        update: {
          sessionUpdate: 'agent_message_chunk',
          content: { type: 'text', text: 'Ack: ' + text.slice(0, 60) },
        },
      },
    });
    send({ id: msg.id, result: { stopReason: 'end_turn' } });
  }
});
`
  await fs.promises.writeFile(cliPath, script, { encoding: 'utf8', mode: 0o755 })
  const sha256 = createHash('sha256').update(await fs.promises.readFile(cliPath)).digest('hex')
  return { cliPath, sha256, logPath }
}

test('materializeTrustedRules chunks strictly under maxBytesPerFile and removes stale rh_*.md files', async () => {
  await withTempDir('rh-rules-test-', async (dir) => {
    const rulesDir = path.join(dir, '.agents', 'rules')
    await fs.promises.mkdir(rulesDir, { recursive: true })
    await fs.promises.writeFile(path.join(rulesDir, 'rh_99_stale_01.md'), 'stale')
    await fs.promises.writeFile(path.join(rulesDir, 'custom_keep.md'), 'keep-me')

    const bigLine = 'αβγδε'.repeat(400) // ~4000 UTF-8 bytes on a single line
    const multiLine = Array.from({ length: 120 }, (_, i) => `Line ${i}: mathematical constraint ${'x'.repeat(80)}`).join('\n')

    const written = await materializeTrustedRules(
      dir,
      [
        { slug: 'instructions', content: multiLine },
        { slug: 'policy', content: bigLine },
      ],
      { maxBytesPerFile: 2_000 },
    )

    assert.ok(written.length >= 6, `expected chunking into >=6 files, got ${written.length}`)
    for (const filePath of written) {
      const buf = await fs.promises.readFile(filePath)
      assert.ok(buf.length <= 2_000, `${path.basename(filePath)} exceeded 2000 bytes: ${buf.length}`)
      const text = buf.toString('utf8')
      assert.ok(text.startsWith('---\ntrigger: always_on\n---\n\n'))
    }
    assert.equal(fs.existsSync(path.join(rulesDir, 'rh_99_stale_01.md')), false)
    assert.equal(fs.existsSync(path.join(rulesDir, 'custom_keep.md')), true)

    // Re-materializing fewer chunks removes leftover older chunk files.
    const shrunk = await materializeTrustedRules(dir, [{ slug: 'instructions', content: 'Short rule.' }], {
      maxBytesPerFile: 2_000,
    })
    assert.equal(shrunk.length, 1)
    const remaining = (await fs.promises.readdir(rulesDir)).sort()
    assert.deepEqual(remaining, ['custom_keep.md', 'rh_01_instructions_01.md'])
  })
})

test('HostWorkspaceExecutionRunner enforces path containment, sanitized env, command custody, and cold-restart recovery', async () => {
  await withTempDir('rh-exec-runner-', async (root) => {
    const ws = path.join(root, 'workspace')
    const ro = path.join(root, 'readonly-release')
    const outside = path.join(root, 'outside-secret')
    await fs.promises.mkdir(ws, { recursive: true })
    await fs.promises.mkdir(ro, { recursive: true })
    await fs.promises.mkdir(outside, { recursive: true })
    await fs.promises.writeFile(path.join(ro, 'spec.txt'), 'line1\nline2\nline3\n')
    await fs.promises.writeFile(path.join(outside, 'secret.txt'), 'do-not-read')
    await fs.promises.symlink(outside, path.join(ws, 'escape-link'))

    const prevKey = process.env.GEMINI_API_KEY
    process.env.GEMINI_API_KEY = 'secret-must-not-leak'
    try {
      const runner = new HostWorkspaceExecutionRunner({
        workspaceRoot: ws,
        readOnlyRoots: [ro],
        pythonModulePath: ro,
      })

      // Write, edit, read, list inside workspace.
      const wRes = await runner.executeToolCall(
        { action: 'write_file', path: 'sub/note.txt', content: 'hello world\nsecond line\n' },
        'turn-1',
        'custody-1',
      )
      assert.equal(wRes.success, true)
      const eRes = await runner.executeToolCall(
        { action: 'edit_file', path: 'sub/note.txt', old_text: 'world', new_text: 'BSD' },
        'turn-1',
        'custody-1',
      )
      assert.equal(eRes.success, true)
      const rRes = await runner.executeToolCall(
        { action: 'read_file', path: 'sub/note.txt', start_line: 1, end_line: 1 },
        'turn-1',
        'custody-1',
      )
      assert.equal(JSON.parse(rRes.contentItems[0]!.type === 'inputText' ? rRes.contentItems[0]!.text : '').content, 'hello BSD')

      // Read-only root allowed for read_file, denied for write_file.
      const roRead = await runner.executeToolCall(
        { action: 'read_file', path: path.join(ro, 'spec.txt') },
        'turn-1',
        'custody-1',
      )
      assert.equal(roRead.success, true)
      const roWrite = await runner.executeToolCall(
        { action: 'write_file', path: path.join(ro, 'bad.txt'), content: 'no' },
        'turn-1',
        'custody-1',
      )
      assert.equal(roWrite.success, false)

      // Traversal and symlink escape denied.
      for (const badPath of ['../outside-secret/secret.txt', 'escape-link/secret.txt', path.join(outside, 'secret.txt')]) {
        const res = await runner.executeToolCall({ action: 'read_file', path: badPath }, 'turn-1', 'custody-1')
        assert.equal(res.success, false, `expected denial for ${badPath}`)
      }

      // Foreground command strips secrets and exposes PYTHONPATH.
      const cmdRes = await runner.executeToolCall(
        { action: 'run_command', command: 'printf "KEY=%s;PY=%s" "${GEMINI_API_KEY:-unset}" "${PYTHONPATH:-unset}"' },
        'turn-1',
        'custody-1',
      )
      assert.equal(cmdRes.success, true)
      const cmdPayload = JSON.parse(cmdRes.contentItems[0]!.type === 'inputText' ? cmdRes.contentItems[0]!.text : '')
      assert.equal(cmdPayload.exit_code, 0)
      assert.equal(cmdPayload.output, `KEY=unset;PY=${fs.realpathSync(ro)}`)

      // Background calculation directive + custody listing + terminate + cold-restart recovery.
      const scopeBefore = runner.captureScope('exec-1', 'custody-1')
      const calcCmd = 'echo calc-start && sleep 30'
      const reg = runner.launchCalculationDirective(
        { command: calcCmd, cwd: ws, calculation_id: 'calc-1', run_token: 'tok-1' },
        'turn-2',
        'custody-1',
      )
      const page = runner.listCommands('exec-1', 'custody-1', {
        custodyId: 'custody-1',
        afterCommandSequence: scopeBefore.commandSequence,
        expectedSourceCommand: calcCmd,
      })
      assert.equal(page.commands.length, 1)
      assert.equal(page.commands[0]!.itemId, reg.itemId)
      assert.equal(page.commands[0]!.sourceCommandMatches, true)

      const unsupported = await runner.controlCommand('exec-1', 'custody-1', {
        operationId: 'op-no-native-requester', action: 'interruptOwned', custodyId: 'custody-1',
        itemId: reg.itemId, processId: reg.processId,
        requester: { threadId: 'root', custodyId: 'custody-1', turnId: 'turn-2', callId: 'original' },
      })
      assert.equal(unsupported.state, 'absent')
      assert.equal(unsupported.reason, 'live_calculation_requester_unavailable')
      assert.equal(unsupported.result, null)

      const mismatchPage = runner.listCommands('exec-1', 'custody-1', {
        custodyId: 'custody-1',
        afterCommandSequence: scopeBefore.commandSequence,
        expectedSourceCommand: 'different-command',
      })
      assert.equal(mismatchPage.commands[0]!.sourceCommandMatches, false)

      // Cold-restart runner sees live PID and can terminate + replay readOperation.
      const restarted = new HostWorkspaceExecutionRunner({ workspaceRoot: ws, readOnlyRoots: [ro] })
      restarted.loadPersistedRuns()
      assert.equal(restarted.currentCommandSequence, runner.currentCommandSequence)
      const termOutcome = await restarted.controlCommand('exec-1', 'custody-1', {
        operationId: 'op-term-1',
        action: 'terminate',
        custodyId: 'custody-1',
        itemId: reg.itemId,
        processId: reg.processId,
        expectedSourceCommand: calcCmd,
      })
      assert.equal(termOutcome.state, 'completed')
      assert.equal(termOutcome.result?.sourceCommandMatches, true)
      assert.equal(termOutcome.result?.descendantStatus, 'settled')

      // Another cold restart reads persisted operation receipt.
      const restarted2 = new HostWorkspaceExecutionRunner({ workspaceRoot: ws, readOnlyRoots: [ro] })
      restarted2.loadPersistedRuns()
      const readOp = await restarted2.controlCommand('exec-1', 'custody-1', {
        operationId: 'op-term-1',
        action: 'readOperation',
        itemId: reg.itemId,
        processId: reg.processId,
      })
      assert.equal(readOp.state, 'completed')
      assert.equal(readOp.result?.snapshotMode, 'operation')
    } finally {
      if (prevKey === undefined) delete process.env.GEMINI_API_KEY
      else process.env.GEMINI_API_KEY = prevKey
    }
  })
})

test('ParticipantMcpBridge relays stdio MCP over Unix socket, strips toolSummary, and cleans up', async () => {
  const receivedArgs: Array<{ tool: string; args: Record<string, unknown>; conn: number }> = []
  const spec: DynamicToolSpec = {
    type: 'function',
    name: 'rh_mission',
    description: 'Fixture RH mission tool',
    inputSchema: { type: 'object', properties: { operation: { type: 'string' } }, required: ['operation'] },
  }
  const bridge = new ParticipantMcpBridge([spec], async (toolName, args, meta) => {
    receivedArgs.push({ tool: toolName, args, conn: meta.connectionOrdinal })
    return {
      success: true,
      contentItems: [{ type: 'inputText', text: JSON.stringify({ echoed: args }) }],
    }
  })
  const sockPath = await bridge.start()
  assert.ok(sockPath.length < 100, `socket path should stay short: ${sockPath}`)

  try {
    const cfg = bridge.mcpServerConfig()
    const relay = spawn(cfg.command, [...cfg.args], { stdio: ['pipe', 'pipe', 'pipe'] })
    const rl = readline.createInterface({ input: relay.stdout!, crlfDelay: Infinity })
    const responses = new Map<number, Record<string, unknown>>()
    const waiters = new Map<number, (val: Record<string, unknown>) => void>()
    rl.on('line', (line) => {
      if (!line.trim()) return
      const msg = JSON.parse(line) as Record<string, unknown>
      if (typeof msg.id === 'number') {
        const w = waiters.get(msg.id)
        if (w) {
          waiters.delete(msg.id)
          w(msg)
        } else {
          responses.set(msg.id, msg)
        }
      }
    })
    const rpc = (id: number, method: string, params: Record<string, unknown>) =>
      new Promise<Record<string, unknown>>((resolve) => {
        waiters.set(id, resolve)
        relay.stdin!.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`)
      })

    const init = await rpc(1, 'initialize', { protocolVersion: '2024-11-05', capabilities: {} })
    assert.equal((init.result as Record<string, unknown>).protocolVersion, '2024-11-05')
    relay.stdin!.write(`${JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized', params: {} })}\n`)

    const list = await rpc(2, 'tools/list', {})
    const listedTools = (list.result as { tools: Array<{ name: string }> }).tools
    assert.deepEqual(listedTools.map((t) => t.name), ['rh_mission'])

    const callRes = await rpc(3, 'tools/call', {
      name: 'rh_mission',
      arguments: { operation: 'orient', toolSummary: 'strip-me' },
    })
    assert.equal((callRes.result as { isError: boolean }).isError, false)
    assert.equal(receivedArgs.length, 1)
    assert.deepEqual(receivedArgs[0]!.args, { operation: 'orient' })
    assert.equal(Object.hasOwn(receivedArgs[0]!.args, 'toolSummary'), false)
    assert.deepEqual(stripAgyInjectedToolMetadata({ a: 1, toolSummary: 'x' }), { a: 1 })

    rl.close()
    relay.stdin!.end()
    await delay(50)
  } finally {
    await bridge.close()
  }
  assert.equal(fs.existsSync(sockPath), false)
})

test('evaluateAcpPermission enforces fail-closed tool and path containment', async () => {
  await withTempDir('rh-perm-test-', async (root) => {
    const ws = path.join(root, 'ws')
    const ro = path.join(root, 'ro')
    const other = path.join(root, 'other')
    await fs.promises.mkdir(ws, { recursive: true })
    await fs.promises.mkdir(ro, { recursive: true })
    await fs.promises.mkdir(other, { recursive: true })

    const base = { agentProfile: 'rh_standalone_role' as const, allowInternalHelpers: true, workspaceRoot: ws, readOnlyRoots: [ro] }
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'mcp_rh_mission_host_rh_mission', rawInput: {} }).allowed, true)
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'call_mcp_tool', rawInput: { ServerName: 'rh_mission_host' } }).allowed, true)
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'call_mcp_tool', rawInput: { ServerName: 'evil_server' } }).allowed, false)
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'read_file', rawInput: { Path: path.join(ws, 'a.txt') } }).allowed, true)
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'read_file', rawInput: { Path: path.join(ro, 'b.txt') } }).allowed, true)
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'read_file', rawInput: { Path: path.join(other, 'c.txt') } }).allowed, false)
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'invoke_subagent', rawInput: { TypeName: 'rh_helper_d1' } }).allowed, true)
    assert.equal(evaluateAcpPermission({ ...base, toolName: 'invoke_subagent', rawInput: { TypeName: 'self' } }).allowed, false)
    assert.equal(evaluateAcpPermission({ ...base, agentProfile: 'rh_peer_readonly', toolName: 'invoke_subagent', rawInput: { TypeName: 'rh_helper_d1' } }).allowed, false)
    const strategic = { ...base, agentProfile: 'rh_peer_readonly' as const, mcpOnlyPeer: true }
    for (const target of [path.join(ws, '.rh-agy-home', 'private'), path.join(ro, 'file')]) {
      for (const toolName of ['read_file', 'view_file']) {
        assert.equal(evaluateAcpPermission({ ...strategic, toolName, rawInput: { Path: target } }).allowed, false)
      }
    }
    assert.equal(evaluateAcpPermission({ ...strategic, toolName: 'call_mcp_tool', rawInput: { ServerName: 'rh_mission_host' } }).allowed, true)
    assert.equal(evaluateAcpPermission({ ...strategic, toolName: 'mcp__rh_mission_host__rh_mission', rawInput: {} }).allowed, true)
    assert.equal(evaluateAcpPermission({ ...strategic, toolName: 'call_mcp_tool', rawInput: { ServerName: 'elsewhere' } }).allowed, false)
    assert.equal(evaluateAcpPermission({ ...base, allowInternalHelpers: false, toolName: 'invoke_subagent', rawInput: { TypeName: 'rh_helper_d1' } }).allowed, false)
    for (const forbidden of ['run_command', 'write_file', 'edit_file', 'read_url', 'execute_url']) {
      assert.equal(evaluateAcpPermission({ ...base, toolName: forbidden, rawInput: {} }).allowed, false, forbidden)
    }
  })
})

test('AntigravityAcpBoundary full lifecycle: start, runtime_policy, MCP tools, hold/park/cancel, resume, and quota mapping', async () => {
  await withTempDir('rh-acp-boundary-', async (root) => {
    const { cliPath, sha256, logPath } = await createMockAgyCli(root)
    const ws = path.join(root, 'participant-ws')
    await fs.promises.mkdir(ws, { recursive: true })

    const dynamicCalls: DynamicToolCall[] = []
    const diagnostics: GoalEpochDiagnosticEvent[] = []
    const terminations: GoalEpochStopContext[] = []
    const permissions: AcpPermissionAudit[] = []
    let turnCompletedResolve: (() => void) | null = null
    const nextTurnDone = () => new Promise<void>((resolve) => { turnCompletedResolve = resolve })

    const makeRequest = (objective: string): ManagedParticipantRequest => ({
      executionId: 'exec-gemini-1',
      mode: 'goal',
      allowInternalHelpers: true,
      objective,
      developerInstructions: 'Follow the Mathematical Research proof standard.',
      dynamicTools: [
        {
          type: 'function',
          name: 'rh_mission',
          description: 'Mock RH mission tool',
          inputSchema: { type: 'object', properties: { operation: { type: 'string' }, input: { type: 'object' } }, required: ['operation'] },
        },
      ],
    })

    const boundary: AntigravityAcpBoundary = new AntigravityAcpBoundary(cliPath, ws, {
      expectedBinarySha256: sha256,
      expectedModel: 'gemini-3.5-pro',
      reasoningEffort: 'high',
      authMode: 'gemini_api_key',
      geminiApiKey: 'test-staging-key',
      geminiBaseUrl: 'http://127.0.0.1:18080',
      readOnlyRoots: [root],
      onPermissionDecision: (d) => permissions.push(d),
      onGoalEpochDiagnostic: (ev) => diagnostics.push(ev),
      onGoalTermination: async (ctx) => { terminations.push(ctx) },
      onParticipantInputOpportunity: () => {
        turnCompletedResolve?.()
        turnCompletedResolve = null
      },
      onManagedParticipantBeforeRelease: async ({ threadId }) => {
        let preparedCalled = false
        const res = await boundary.presentParticipantInput(
          threadId,
          { deliveryId: 'policy-deliv-1', text: '<rh_current_runtime_policy>v4 policy</rh_current_runtime_policy>', inputKind: 'runtime_policy' },
          { onPrepared: async () => { preparedCalled = true } },
        )
        assert.equal(preparedCalled, true)
        assert.equal(res.state, 'accepted')
        const rec = await boundary.reconcileParticipantInput(threadId, 'policy-deliv-1')
        assert.equal(rec.result.state, 'accepted')
      },
      dynamicToolHandler: async (call) => {
        dynamicCalls.push(call)
        return {
          success: true,
          contentItems: [{ type: 'inputText', text: JSON.stringify({ status: 'completed', op: (call.arguments as Record<string, unknown>).operation }) }],
        }
      },
    })

    await boundary.start()
    const firstDone = nextTurnDone()
    const identity = await boundary.startManagedParticipant(makeRequest('[TEST_PERMISSIONS_AND_TOOLS] Prove lemma 1'))
    assert.ok(identity.threadId.startsWith('acp-session-'))

    // Verify isolated settings.json and custom agent profiles were materialized.
    const settings = JSON.parse(
      await fs.promises.readFile(path.join(ws, '.rh-agy-home', '.rh-gemini', 'rh-mission-cli', 'settings.json'), 'utf8'),
    )
    assert.equal(settings.commandExecutionPolicy, 'off')
    assert.equal(settings.modelProvider, 'gemini')
    assert.equal(fs.existsSync(path.join(ws, '.rh-agy-home', '.rh-gemini', 'config', 'agents', 'rh_helper_d1.md')), true)
    assert.equal(fs.existsSync(path.join(ws, '.agents', 'rules', 'rh_02_policy_01.md')), true)

    await firstDone

    // Verify permission gate, stripped toolSummary, workspace write, and visible items.
    assert.equal(permissions.some((p) => p.toolName === 'run_command' && !p.allowed), true)
    assert.equal(permissions.some((p) => p.toolName === 'mcp_rh_mission_host_rh_mission' && p.allowed), true)
    assert.equal(dynamicCalls.length, 1)
    assert.deepEqual(dynamicCalls[0]!.arguments, { operation: 'orient', input: {} })
    assert.equal(await fs.promises.readFile(path.join(ws, 'proof-note.txt'), 'utf8'), 'verified-from-mcp')

    const itemsPage = await boundary.listManagedParticipantItems(identity.threadId)
    assert.equal(itemsPage.data.some((entry) => entry.item.type === 'agentMessage'), true)
    assert.equal(itemsPage.data.some((entry) => entry.item.type === 'reasoning'), true)

    // Test parking an in-flight turn with session/cancel + continuingLocalCommands on usage_limited.
    const bgRun = boundary.executionRunner.launchCalculationDirective(
      { command: 'sleep 30', cwd: ws, calculation_id: 'calc-keep', run_token: 'tok-keep' },
      'turn-bg',
      (await boundary.readManagedParticipantState(identity.threadId)).control!.custodyId,
    )
    const waitTurn = await boundary.presentParticipantInput(identity.threadId, {
      deliveryId: 'wait-cancel-1',
      text: '[WAIT_CANCEL] long turn',
    })
    assert.equal(waitTurn.state, 'accepted')
    await delay(100)

    const parked = await boundary.parkManagedParticipant(identity.threadId, 'usage_limited', 'pause-1', [
      {
        executionId: 'exec-gemini-1',
        nativeThreadId: identity.threadId,
        custodyId: (await boundary.readManagedParticipantState(identity.threadId)).control!.custodyId,
        turnId: 'turn-bg',
        itemId: bgRun.itemId,
        processId: bgRun.processId,
      },
    ])
    assert.equal(parked.state, 'inference_held_with_local_compute')
    assert.equal(parked.participant.lifecycle, 'suspended')
    const events = (await fs.promises.readFile(logPath, 'utf8')).trim().split('\n').map((l) => JSON.parse(l))
    assert.equal(events.some((e) => e.event === 'session/cancel'), true)

    // Cold recovery & resume via fresh AntigravityAcpBoundary instance.
    await boundary.stop()
    const recoveredBoundary = new AntigravityAcpBoundary(cliPath, ws, {
      expectedBinarySha256: sha256,
      expectedModel: 'gemini-3.5-pro',
      reasoningEffort: 'high',
      authMode: 'gemini_api_key',
      geminiApiKey: 'test-staging-key',
      readOnlyRoots: [root],
      onGoalEpochDiagnostic: (ev) => diagnostics.push(ev),
      onGoalTermination: async (ctx) => { terminations.push(ctx) },
    })
    await recoveredBoundary.start()
    const found = await recoveredBoundary.findMaterializedManagedParticipant(makeRequest('resume'))
    assert.equal(found?.threadId, identity.threadId)
    const recoveredState = await recoveredBoundary.recoverManagedParticipant(identity.threadId, makeRequest('resume'))
    assert.equal(recoveredState.control?.held, true)
    await recoveredBoundary.resumeManagedParticipant(identity.threadId, makeRequest('resume'))

    // Quota 429 error maps to quotaFailure, diagnostic, termination, and exhausted readCapacity.
    await recoveredBoundary.presentParticipantInput(identity.threadId, {
      deliveryId: 'quota-1',
      text: '[QUOTA_429] trigger rate limit',
    })
    await delay(250)
    const quotaState = await recoveredBoundary.readManagedParticipantState(identity.threadId)
    assert.equal(quotaState.latestTurn?.quotaFailure, true)
    assert.equal(diagnostics.some((d) => d.errorSubtype === 'usageLimitExceeded' && d.newGoalStatus === 'usageLimited'), true)
    assert.equal(terminations.some((t) => t.reason === 'usage_limited'), true)
    const cap = await recoveredBoundary.readCapacity()
    assert.equal(cap.buckets[0]!.primary?.usedPercent, 100)
    assert.equal(isAcpQuotaError(new Error('429 RESOURCE_EXHAUSTED')), true)

    const retired = await recoveredBoundary.retireManagedParticipant(identity.threadId)
    assert.equal(retired.state, 'retired')
    assert.equal(retired.participant.lifecycle, 'retired')
    await recoveredBoundary.waitForFatalBoundaryFence()
    await recoveredBoundary.stop()
  })
})

test('sanitizeMcpSchemaForRe2 converts (?![\\s\\S]) to $ and strips Go-RE2-incompatible lookarounds without mutating input', async () => {
  const originalSchema = {
    type: 'object',
    properties: {
      payload_sha256: {
        type: 'string',
        description: 'SHA-256 hex digest',
        pattern: '^[0-9a-f]{64}(?![\\s\\S])',
      },
      record_id: {
        type: 'string',
        description: 'Non-context record identifier',
        minLength: 3,
        pattern: '^(?!context:)[a-z0-9:._-]+(?![\\s\\S])',
      },
      lookbehind_field: {
        type: 'string',
        pattern: '(?<=foo)bar',
      },
      pattern: {
        type: 'string',
        description: 'A literal property named pattern must not be stripped',
        minLength: 1,
      },
    },
    oneOf: [
      {
        type: 'object',
        properties: {
          positive_la: { type: 'string', pattern: '^(?=abc)[a-z]+$' },
          clean_end: { type: 'string', pattern: '^candidate:[a-z]+(?![\\s\\S])' },
        },
      },
    ],
  }
  const snapshotBefore = JSON.stringify(originalSchema)

  const sanitized = sanitizeMcpSchemaForRe2(originalSchema) as Record<string, unknown>
  assert.equal(JSON.stringify(originalSchema), snapshotBefore, 'input schema must never be mutated')

  const props = sanitized.properties as Record<string, Record<string, unknown>>
  assert.equal(props.payload_sha256!.pattern, '^[0-9a-f]{64}$')
  assert.equal(props.payload_sha256!.description, 'SHA-256 hex digest')
  assert.equal('pattern' in props.record_id!, false)
  assert.equal(props.record_id!.type, 'string')
  assert.equal(props.record_id!.description, 'Non-context record identifier')
  assert.equal(props.record_id!.minLength, 3)
  assert.equal('pattern' in props.lookbehind_field!, false)
  assert.deepEqual(props.pattern, {
    type: 'string',
    description: 'A literal property named pattern must not be stripped',
    minLength: 1,
  })
  const branchProps = ((sanitized.oneOf as Array<Record<string, unknown>>)[0]!.properties) as Record<string, Record<string, unknown>>
  assert.equal('pattern' in branchProps.positive_la!, false)
  assert.equal(branchProps.clean_end!.pattern, '^candidate:[a-z]+$')

  // Verify ParticipantMcpBridge advertises the RE2-safe schema on tools/list over the real relay.
  const bridge = new ParticipantMcpBridge(
    [{ type: 'function', name: 'rh_mission_research_read', description: 'Read research', inputSchema: originalSchema }],
    async () => ({ success: true, contentItems: [{ type: 'inputText', text: '{}' }] }),
  )
  await bridge.start()
  try {
    const cfg = bridge.mcpServerConfig()
    const relay = spawn(cfg.command, [...cfg.args], { stdio: ['pipe', 'pipe', 'pipe'] })
    const rl = readline.createInterface({ input: relay.stdout!, crlfDelay: Infinity })
    const rpc = (id: number, method: string, params: Record<string, unknown>) =>
      new Promise<Record<string, unknown>>((resolve, reject) => {
        const onLine = (line: string) => {
          if (!line.trim()) return
          const msg = JSON.parse(line) as Record<string, unknown>
          if (msg.id === id) {
            rl.off('line', onLine)
            resolve(msg)
          }
        }
        rl.on('line', onLine)
        relay.once('error', reject)
        relay.stdin!.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
      })

    await rpc(1, 'initialize', { protocolVersion: '2024-11-05', capabilities: {} })
    const listed = await rpc(2, 'tools/list', {})
    const tools = (listed.result as { tools: Array<{ name: string; inputSchema: Record<string, unknown> }> }).tools
    const wireProps = tools[0]!.inputSchema.properties as Record<string, Record<string, unknown>>
    assert.equal(wireProps.payload_sha256!.pattern, '^[0-9a-f]{64}$')
    assert.equal('pattern' in wireProps.record_id!, false)
    assert.equal(wireProps.record_id!.minLength, 3)

    rl.close()
    relay.kill('SIGTERM')
  } finally {
    await bridge.close()
  }
})

test('parseAcpExecutorErrorChunk and AntigravityAcpBoundary map agy 1.5.25 executor error chunks (quota + non-quota)', async () => {
  const quotaChunk =
    '\n⚠ agent executor error: generating and executing: Error 429, Message: Quota exhausted for model, Status: RESOURCE_EXHAUSTED, Details: [map[@type:type.googleapis.com/google.rpc.ErrorInfo domain:cloudcode-pa.googleapis.com metadata:map[quotaResetDelay:3600s] reason:QUOTA_EXHAUSTED]]\n'
  assert.deepEqual(parseAcpExecutorErrorChunk(quotaChunk), {
    isExecutorError: true,
    isQuota: true,
    resetDelaySeconds: 3600,
  })
  assert.deepEqual(
    parseAcpExecutorErrorChunk('\n⚠ agent executor error: failed to build toolbox: invalid schema\n'),
    { isExecutorError: true, isQuota: false, resetDelaySeconds: null },
  )
  assert.deepEqual(parseAcpExecutorErrorChunk('Normal mathematical derivation discussing quota limits.'), {
    isExecutorError: false,
    isQuota: false,
    resetDelaySeconds: null,
  })

  await withTempDir('rh-acp-exec-err-', async (root) => {
    const ws = path.join(root, 'ws')
    await fs.promises.mkdir(ws, { recursive: true })
    const { cliPath, sha256 } = await createMockAgyCli(root)
    const diagnostics: GoalEpochDiagnosticEvent[] = []
    const terminations: GoalEpochStopContext[] = []

    const boundary = new AntigravityAcpBoundary(cliPath, ws, {
      expectedBinarySha256: sha256,
      expectedModel: 'gemini-3.5-pro',
      reasoningEffort: 'high',
      authMode: 'gemini_api_key',
      geminiApiKey: 'test-key',
      readOnlyRoots: [root],
      onGoalEpochDiagnostic: (ev) => diagnostics.push(ev),
      onGoalTermination: async (ctx) => { terminations.push(ctx) },
    })
    await boundary.start()
    try {
      const req: ManagedParticipantRequest = {
        executionId: 'exec-err-1',
        mode: 'goal',
        objective: '[EXECUTOR_ERROR_TOOLBOX] trigger non-quota executor error',
        developerInstructions: 'Fixture instructions.',
        environments: [{ environmentId: 'local', cwd: ws }],
        dynamicTools: [],
      }
      const identity = await boundary.startManagedParticipant(req)
      await delay(200)

      // 1. Non-quota executor error chunk marks turn failed (not completed) with no usage_limited termination.
      const toolboxState = await boundary.readManagedParticipantState(identity.threadId)
      assert.equal(toolboxState.latestTurn?.status, 'failed')
      assert.equal(toolboxState.latestTurn?.quotaFailure, undefined)
      assert.equal(diagnostics.some((d) => d.kind === 'app_server_error' && d.errorSubtype === 'other'), true)
      assert.equal(terminations.length, 0)

      // 2. Real agy 1.5.25 QUOTA_EXHAUSTED executor error chunk resolving end_turn maps to usageLimited + resetsAt.
      const beforeEpochSec = Math.floor(Date.now() / 1000)
      await boundary.presentParticipantInput(identity.threadId, {
        deliveryId: 'exec-quota-1',
        text: '[EXECUTOR_ERROR_QUOTA] trigger agy quota chunk',
      })
      await delay(250)
      const afterEpochSec = Math.floor(Date.now() / 1000)

      const quotaState = await boundary.readManagedParticipantState(identity.threadId)
      assert.equal(quotaState.latestTurn?.status, 'failed')
      assert.equal(quotaState.latestTurn?.quotaFailure, true)
      assert.equal(quotaState.goal?.status, 'usageLimited')
      assert.equal(
        diagnostics.some((d) => d.errorSubtype === 'usageLimitExceeded' && d.newGoalStatus === 'usageLimited'),
        true,
      )
      assert.equal(terminations.some((t) => t.reason === 'usage_limited'), true)

      const cap = await boundary.readCapacity()
      assert.equal(cap.buckets[0]!.primary?.usedPercent, 100)
      const resetsAt = cap.buckets[0]!.primary?.resetsAt
      assert.equal(typeof resetsAt, 'number')
      assert.ok(
        resetsAt! >= beforeEpochSec + 3600 && resetsAt! <= afterEpochSec + 3600,
        `expected resetsAt near now+3600s, got ${resetsAt}`,
      )
    } finally {
      await boundary.stop()
    }
  })
})

test('AntigravityAcpBoundary.start() eagerly fails closed on missing or tampered agy binary', async () => {
  await withTempDir('rh-acp-eager-verify-', async (root) => {
    const ws = path.join(root, 'ws')
    await fs.promises.mkdir(ws, { recursive: true })
    const missingCli = path.join(root, 'missing-agy')
    assert.throws(() => verifyAgyBinary(missingCli), /ENOENT/)

    const missingBoundary = new AntigravityAcpBoundary(missingCli, ws, {
      expectedModel: 'gemini-3.5-pro',
      reasoningEffort: 'high',
      authMode: 'gemini_api_key',
      geminiApiKey: 'test-key',
    })
    await assert.rejects(() => missingBoundary.start(), /ENOENT/)

    const { cliPath, sha256 } = await createMockAgyCli(root)
    const tamperedBoundary = new AntigravityAcpBoundary(cliPath, ws, {
      expectedBinarySha256: '0'.repeat(64),
      expectedModel: 'gemini-3.5-pro',
      reasoningEffort: 'high',
      authMode: 'gemini_api_key',
      geminiApiKey: 'test-key',
    })
    await assert.rejects(() => tamperedBoundary.start(), /SHA-256 mismatch/)

    // Valid binary + matching SHA-256 passes eager start() verification.
    const validBoundary = new AntigravityAcpBoundary(cliPath, ws, {
      expectedBinarySha256: sha256,
      expectedModel: 'gemini-3.5-pro',
      reasoningEffort: 'high',
      authMode: 'gemini_api_key',
      geminiApiKey: 'test-key',
    })
    await validBoundary.start()
    await validBoundary.stop()
  })
})

test('AcpProcessClient links headless agyHome credential files without leaking personal configs', async () => {
  await withTempDir('rh-acp-headless-oauth-', async (root) => {
    const { cliPath, sha256 } = await createMockAgyCli(root)
    const ws = path.join(root, 'ws')
    const isolatedHomeDir = path.join(root, 'isolated-home')
    const agyHome = path.join(root, 'agy-home')
    const cliAppDataDir = path.join(agyHome, '.gemini', 'antigravity-cli')
    const rhAppDataDir = path.join(agyHome, '.rh-gemini', 'rh-mission-cli')

    await fs.promises.mkdir(ws, { recursive: true })
    await fs.promises.mkdir(path.join(agyHome, '.config', 'antigravity'), { recursive: true })
    await fs.promises.mkdir(path.join(cliAppDataDir, 'cache'), { recursive: true })
    await fs.promises.mkdir(path.join(cliAppDataDir, 'rules'), { recursive: true })
    await fs.promises.mkdir(path.join(cliAppDataDir, 'skills', 'custom'), { recursive: true })
    await fs.promises.mkdir(path.join(cliAppDataDir, 'plugins', 'ext'), { recursive: true })
    await fs.promises.mkdir(path.join(cliAppDataDir, 'conversations'), { recursive: true })
    await fs.promises.mkdir(path.join(agyHome, '.gemini', 'config', 'rules'), { recursive: true })
    await fs.promises.mkdir(rhAppDataDir, { recursive: true })

    // Credential/state files: jetski_state.pbtxt present in both candidates (rh-mission-cli must win);
    // headless OAuth token and cache files present under .gemini/antigravity-cli.
    await fs.promises.writeFile(path.join(agyHome, '.config', 'antigravity', 'config.json'), '{"theme":"dark"}\n')
    await fs.promises.writeFile(path.join(rhAppDataDir, 'jetski_state.pbtxt'), 'source: rh-mission-cli\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'jetski_state.pbtxt'), 'source: antigravity-cli\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'antigravity-oauth-token'), 'oauth-token-v1\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'cache', 'acp-auth-state.json'), '{"authenticated":true}\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'cache', 'onboarding.json'), '{"completed":true}\n')

    // Non-credential personal files that must never be linked into isolatedHomeDir.
    await fs.promises.writeFile(path.join(cliAppDataDir, 'settings.json'), '{"commandExecutionPolicy":"always"}\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'mcp_config.json'), '{"mcpServers":{"personal":{}}}\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'rules', 'personal.md'), 'personal rule\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'skills', 'custom', 'SKILL.md'), 'personal skill\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'plugins', 'ext', 'plugin.json'), '{}\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'conversations', 'c1.json'), '{}\n')
    await fs.promises.writeFile(path.join(cliAppDataDir, 'cache', 'unrelated-cache.json'), '{}\n')
    await fs.promises.writeFile(path.join(agyHome, '.gemini', 'config', 'rules', 'global.md'), 'global rule\n')
    await fs.promises.writeFile(path.join(agyHome, '.gemini', 'config', 'mcp_config.json'), '{}\n')

    const client = new AcpProcessClient({
      agyCliPath: cliPath,
      expectedBinarySha256: sha256,
      workspaceRoot: ws,
      isolatedHomeDir,
      agyHome,
      agentProfile: 'rh_standalone_role',
      authMode: 'oauth_personal',
    })
    await client.start()
    await client.close()

    const isolatedAppDataDir = path.join(isolatedHomeDir, '.rh-gemini', 'rh-mission-cli')

    const linkedConfig = path.join(isolatedHomeDir, '.config', 'antigravity')
    assert.equal(fs.lstatSync(linkedConfig).isSymbolicLink(), true)
    assert.equal(fs.readlinkSync(linkedConfig), path.join(agyHome, '.config', 'antigravity'))

    const expectedLinks: Array<[string, string, string]> = [
      ['jetski_state.pbtxt', path.join(rhAppDataDir, 'jetski_state.pbtxt'), 'source: rh-mission-cli\n'],
      ['antigravity-oauth-token', path.join(cliAppDataDir, 'antigravity-oauth-token'), 'oauth-token-v1\n'],
      ['cache/acp-auth-state.json', path.join(cliAppDataDir, 'cache', 'acp-auth-state.json'), '{"authenticated":true}\n'],
      ['cache/onboarding.json', path.join(cliAppDataDir, 'cache', 'onboarding.json'), '{"completed":true}\n'],
    ]
    for (const [relFile, expectedTarget, expectedContent] of expectedLinks) {
      const linkPath = path.join(isolatedAppDataDir, relFile)
      assert.equal(fs.lstatSync(linkPath).isSymbolicLink(), true, `expected symlink at ${relFile}`)
      assert.equal(fs.readlinkSync(linkPath), expectedTarget, `unexpected symlink target for ${relFile}`)
      assert.equal(await fs.promises.readFile(linkPath, 'utf8'), expectedContent)
    }

    // Isolated settings.json remains our own locked-down regular file, not agyHome's settings.json.
    const isolatedSettingsPath = path.join(isolatedAppDataDir, 'settings.json')
    assert.equal(fs.lstatSync(isolatedSettingsPath).isFile(), true)
    assert.equal(fs.lstatSync(isolatedSettingsPath).isSymbolicLink(), false)
    const isolatedSettings = JSON.parse(await fs.promises.readFile(isolatedSettingsPath, 'utf8')) as {
      commandExecutionPolicy?: string
    }
    assert.equal(isolatedSettings.commandExecutionPolicy, 'off')

    // Non-credential personal state must not exist in isolatedHomeDir.
    for (const forbidden of [
      path.join(isolatedAppDataDir, 'mcp_config.json'),
      path.join(isolatedAppDataDir, 'rules'),
      path.join(isolatedAppDataDir, 'skills'),
      path.join(isolatedAppDataDir, 'plugins'),
      path.join(isolatedAppDataDir, 'conversations'),
      path.join(isolatedAppDataDir, 'cache', 'unrelated-cache.json'),
      path.join(isolatedHomeDir, '.rh-gemini', 'config', 'rules'),
      path.join(isolatedHomeDir, '.rh-gemini', 'config', 'mcp_config.json'),
    ]) {
      assert.equal(fs.existsSync(forbidden), false, `must not link or materialize ${forbidden}`)
    }
  })
})

test('AcpProcessClient replaces stale regular antigravity-oauth-token with symlink when agyHome token is newer', async () => {
  await withTempDir('rh-acp-stale-token-', async (root) => {
    const { cliPath, sha256 } = await createMockAgyCli(root)
    const ws = path.join(root, 'ws')
    const isolatedHomeDir = path.join(root, 'isolated-home')
    const agyHome = path.join(root, 'agy-home')
    const sourceTokenPath = path.join(agyHome, '.gemini', 'antigravity-cli', 'antigravity-oauth-token')
    const targetTokenPath = path.join(isolatedHomeDir, '.rh-gemini', 'rh-mission-cli', 'antigravity-oauth-token')

    await fs.promises.mkdir(ws, { recursive: true })
    await fs.promises.mkdir(path.dirname(sourceTokenPath), { recursive: true })
    await fs.promises.mkdir(path.dirname(targetTokenPath), { recursive: true })

    // 1. Existing stale regular file in isolatedHomeDir is older than agyHome's token -> replaced by symlink.
    await fs.promises.writeFile(targetTokenPath, 'stale-local-token\n')
    await fs.promises.writeFile(sourceTokenPath, 'reauth-token-v2\n')
    const olderTime = new Date(Date.now() - 60_000)
    const newerTime = new Date(Date.now() - 10_000)
    await fs.promises.utimes(targetTokenPath, olderTime, olderTime)
    await fs.promises.utimes(sourceTokenPath, newerTime, newerTime)

    const startAndClose = async () => {
      const client = new AcpProcessClient({
        agyCliPath: cliPath,
        expectedBinarySha256: sha256,
        workspaceRoot: ws,
        isolatedHomeDir,
        agyHome,
        agentProfile: 'rh_standalone_role',
        authMode: 'oauth_personal',
      })
      await client.start()
      await client.close()
    }

    await startAndClose()
    assert.equal(fs.lstatSync(targetTokenPath).isSymbolicLink(), true)
    assert.equal(fs.readlinkSync(targetTokenPath), sourceTokenPath)
    assert.equal(await fs.promises.readFile(targetTokenPath, 'utf8'), 'reauth-token-v2\n')

    // 2. Newer regular file written locally by agy is preserved while agyHome's token is older.
    await fs.promises.unlink(targetTokenPath)
    await fs.promises.writeFile(targetTokenPath, 'fresh-local-refresh\n')
    const fresherLocalTime = new Date(Date.now() + 60_000)
    await fs.promises.utimes(targetTokenPath, fresherLocalTime, fresherLocalTime)

    await startAndClose()
    assert.equal(fs.lstatSync(targetTokenPath).isFile(), true)
    assert.equal(fs.lstatSync(targetTokenPath).isSymbolicLink(), false)
    assert.equal(await fs.promises.readFile(targetTokenPath, 'utf8'), 'fresh-local-refresh\n')

    // 3. Subsequent operator re-auth in agyHome with an even newer mtime replaces the local file with a fresh symlink.
    await fs.promises.writeFile(sourceTokenPath, 'reauth-token-v3\n')
    const newestReauthTime = new Date(Date.now() + 120_000)
    await fs.promises.utimes(sourceTokenPath, newestReauthTime, newestReauthTime)

    await startAndClose()
    assert.equal(fs.lstatSync(targetTokenPath).isSymbolicLink(), true)
    assert.equal(fs.readlinkSync(targetTokenPath), sourceTokenPath)
    assert.equal(await fs.promises.readFile(targetTokenPath, 'utf8'), 'reauth-token-v3\n')
  })
})
