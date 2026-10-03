/** Credentialless real-native delivery fixture, never a model-quality evaluation.
 * Staging supplies its retained native binary/companion and private loopback.
 * Only the provider's choices are scripted; Core, Host, owner and code mode run.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'

import { CodexAppServerBoundary } from '../../../packages/codex-thread-core/dist/index.js'
import type { MissionHostConfig, MissionModelProjection } from './config.js'
import { PythonMissionBridge, type JsonObject } from './mission-bridge.js'
import { MissionHost, type CodexEpochBoundaryFactory, type MissionHostStateStore } from './mission-host.js'

type HistoryCase = {
  name: 'inline' | 'paged'; handle: string; statement: string; qualifications: string[];
  statement_characters: number; standing_status: string; limitations: string[]; non_inferences: string[];
}
type Oracle = { cases: HistoryCase[]; projection: Record<string, any> }
const RECEIPT = 'RH_NATIVE_HISTORY_RECEIPT:'

function deliveryChecksum(text: string): string {
  // A transport regression checksum, not a replacement for Store authentication.
  let value = 2166136261
  for (let index = 0; index < text.length; index++) value = Math.imul(value ^ text.charCodeAt(index), 16777619)
  return (value >>> 0).toString(16)
}

function codeFor(selected: HistoryCase): string {
  // Do not place any expected scientific text in the code. The next provider
  // request must contain qualifications actually read from the owner response.
  return `
function decode(value) { if (typeof value !== "string") throw new Error("native dynamic result is not text"); return JSON.parse(value); }
let result = decode(await tools.rh_mission(${JSON.stringify({ operation: 'retrieve', input: {
    mode: 'history_read', purpose: 'Read the exact historical argument and preserve its qualifications.',
    ids: [selected.handle], include_raw_bodies: true,
  } })}));
const transport = result.transport || "inline";
let pages = 0;
if (result.transport === "host_private_json_pages") {
  let content = "";
  const handle = result.handle;
  let expectedOffset = 0;
  while (true) {
    if (result.handle !== handle || result.offset !== expectedOffset) throw new Error("history page did not advance exactly");
    content += result.content; pages++;
    if (result.complete) break;
    if (!(result.next_offset > expectedOffset)) throw new Error("history page cursor stalled");
    expectedOffset = result.next_offset;
    result = decode(await tools.rh_mission_page({handle, offset: expectedOffset}));
  }
  result = JSON.parse(content);
}
if (result.status !== "completed" || result.operation !== "retrieve") throw new Error("history read rejected");
const item = result.result.items[0];
const doc = JSON.parse(item.readable_content);
const statement = doc.exact_statement;
let checksum = 2166136261;
for (let index = 0; index < statement.length; index++) checksum = Math.imul(checksum ^ statement.charCodeAt(index), 16777619);
text(${JSON.stringify(RECEIPT)} + JSON.stringify({
  handle:item.id, transport, pages, statement_characters:statement.length, statement_checksum:(checksum >>> 0).toString(16),
  qualifications:statement.split("\\n").filter(line => line.startsWith("QUALIFICATION_")),
  standing_status:doc.standing.status, limitations:doc.limitations, non_inferences:doc.non_inferences,
  ${selected.name === 'inline' ? 'statement,' : ''}
}));`
}

function returnedOutput(body: any, callId: string, outputType: string): string {
  const output = body.input?.find((item: any) => item.type === outputType && item.call_id === callId)?.output
  assert.notEqual(output, undefined, `missing real code-mode output for ${callId}`)
  if (typeof output === 'string') return output
  assert.ok(Array.isArray(output), 'code-mode output is neither text nor typed content')
  assert.ok(output.every((item: any) => item.type === 'input_text' && typeof item.text === 'string'))
  return output.map((item: any) => item.text).join('\n')
}

function modelProjection(value: any): MissionModelProjection {
  return { inputSchema: value.input_schema, semanticRequestSchemaVersion: value.semantic_request_schema_version,
    usageIndex: value.usage.index, operationGuides: value.usage.operation_guides }
}

export async function runNativeHistoryDelivery(input: {
  config: MissionHostConfig; sourceRepoRoot: string; stateStore: MissionHostStateStore;
  allocateWorkspace: (prospectivePath?: string) => Promise<string>; nativePath: string;
}): Promise<JsonObject> {
  const { sourceRepoRoot, stateStore, allocateWorkspace } = input
  assert.equal(process.platform, 'linux', 'native delivery is a staging-only Linux fixture')
  const nativePath = fs.realpathSync(input.nativePath)
  assert.ok(fs.statSync(nativePath).isFile())
  assert.ok(fs.statSync(path.join(path.dirname(nativePath), 'codex-code-mode-host')).isFile())
  assert.equal(fs.existsSync(path.join(input.config.codexHome, 'auth.json')), false)
  assert.ok(!process.env.OPENAI_API_KEY && !process.env.CODEX_API_KEY && !process.env.OPENAI_ACCESS_TOKEN,
    'native fixture must not inherit provider credentials')
  await fs.promises.rmdir(input.config.missionWorkspaceRoot)
  const seeded = spawnSync(input.config.pythonPath, [
    path.join(sourceRepoRoot, 'systems/workstation_control/services/rh-mission-host/fixtures/native_history_delivery.py'),
    sourceRepoRoot, input.config.missionWorkspaceRoot, input.config.projectId, input.config.missionId, input.config.releaseSha,
  ], { cwd: sourceRepoRoot, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024,
    env: { PATH: '/usr/bin:/bin', PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' } })
  assert.equal(seeded.status, 0, seeded.stderr)
  const oracle = JSON.parse(seeded.stdout) as Oracle
  assert.deepEqual(oracle.cases.map(item => item.name), ['inline', 'paged'])
  const projection = oracle.projection
  const config: MissionHostConfig = { ...input.config, codexCliPath: nativePath,
    missionScriptPath: path.join(sourceRepoRoot, 'scripts/tools/rh_mission.py'),
    missionModelProjection: modelProjection(projection.root_tool.model_projection),
    closeoutMissionModelProjection: modelProjection(projection.closeout_root_tool.model_projection),
    researchReadRequestSchema: projection.research_read_tool.request_schema,
    candidateA1ReviewGrantInputSchema: projection.candidate_a1_review_tool.grant_input_schema,
    candidateA1ReviewRequestSchema: projection.candidate_a1_review_tool.request_schema,
    admissionCaseInputSchema: projection.admission_tool.case_input_schema,
    admissionGrantInputSchema: projection.admission_tool.grant_input_schema,
    admissionRequestSchema: projection.admission_tool.request_schema }
  let requests = 0
  let delivered = 0
  let failure: Error | null = null
  let pendingCall: { callId: string; outputType: string; cellId?: string; outputText: string } | null = null
  let continuations = 0
  let checkpointResponseSent = false
  const receipts: JsonObject[] = []
  const controller = new AbortController()
  const server = http.createServer(async (request, response) => {
    try {
      assert.equal(request.method, 'POST')
      assert.equal(request.url, '/v1/responses')
      assert.ok(!request.headers.authorization, 'credential unexpectedly reached fixture provider')
      assert.ok(!request.headers['content-encoding'] || request.headers['content-encoding'] === 'identity')
      const chunks: Buffer[] = []
      let bytes = 0
      for await (const chunk of request) {
        bytes += chunk.length
        assert.ok(bytes < 8 * 1024 * 1024, 'unexpected fixture request size')
        chunks.push(Buffer.from(chunk))
      }
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
      if (requests === 0) {
        assert.equal(body.model, config.expectedModel)
        // The pinned Astra catalog selects Responses Lite: the actual tool
        // catalog travels as additional_tools input, not top-level tools.
        const tools = body.input?.filter((item: any) => item.type === 'additional_tools')
          .flatMap((item: any) => item.tools ?? []) ?? []
        const functions = tools.find((tool: any) => tool.type === 'namespace' && tool.name === 'functions')
        const exec = functions?.tools?.find((tool: any) => tool.name === 'exec')
        assert.equal(exec?.type, 'custom', 'actual native code-mode catalog is required')
      }
      let item: JsonObject | null = null
      if (pendingCall) {
        const selected = oracle.cases[delivered]
        const output = returnedOutput(body, pendingCall.callId, pendingCall.outputType)
        const outputText = pendingCall.outputText + '\n' + output
        const cellId = /^Script running with cell ID ([^\r\n]+)\r?\n/m.exec(output)?.[1]
        if (cellId) {
          // A slow owner read may legitimately outlive the native exec yield.
          // Resume that exact live cell, never retry the historical operation.
          if (pendingCall.cellId) assert.equal(cellId, pendingCall.cellId)
          const callId = `history-${selected?.name ?? 'checkpoint'}-wait-${++continuations}`
          item = { type: 'function_call', call_id: callId, name: 'wait', arguments: JSON.stringify({
            cell_id: cellId, yield_time_ms: 10000, max_tokens: 10000,
          }) }
          pendingCall = { callId, outputType: 'function_call_output', cellId, outputText }
        } else if (selected) {
          const start = outputText.indexOf(RECEIPT)
          assert.ok(start >= 0, `native code mode ended without its selected history receipt: ${output.slice(0, 2000)}`)
          const receipt = JSON.parse(outputText.slice(start + RECEIPT.length).split('\n')[0]!)
          assert.equal(receipt.handle, selected.handle)
          assert.equal(receipt.statement_characters, selected.statement_characters)
          assert.equal(receipt.statement_checksum, deliveryChecksum(selected.statement))
          assert.deepEqual(receipt.qualifications, selected.qualifications)
          assert.equal(receipt.standing_status, selected.standing_status)
          assert.deepEqual(receipt.limitations, selected.limitations)
          assert.deepEqual(receipt.non_inferences, selected.non_inferences)
          if (selected.name === 'inline') {
            assert.equal(receipt.transport, 'inline')
            assert.equal(receipt.pages, 0)
            assert.equal(receipt.statement, selected.statement)
          } else {
            assert.equal(receipt.transport, 'host_private_json_pages')
            assert.ok(receipt.pages >= 2, 'large result did not exercise real Host pagination')
          }
          const { statement: _statement, ...smallReceipt } = receipt
          receipts.push(smallReceipt)
          delivered++
          pendingCall = null
        } else {
          // The owner checkpoint usually fences native execution before another
          // request. A racing terminal receipt needs no additional research call.
          item = { type: 'message', id: 'history-finished', role: 'assistant',
            content: [{ type: 'output_text', text: 'Native history delivery fixture finished.' }] }
          checkpointResponseSent = true
          pendingCall = null
        }
      }
      if (!item) {
        assert.equal(checkpointResponseSent, false, 'unexpected request after terminal response')
        const selected = oracle.cases[delivered]
        const callId = selected ? `history-${selected.name}` : 'history-checkpoint'
        item = { type: 'custom_tool_call', call_id: callId, name: 'exec', input: selected
          ? codeFor(selected) : 'text(await tools.rh_mission({operation:"checkpoint",input:{}}));' }
        pendingCall = { callId, outputType: 'custom_tool_call_output', outputText: '' }
      }
      requests++
      const id = `native-history-response-${requests}`
      const events = [
        { type: 'response.created', response: { id } },
        { type: 'response.output_item.done', item },
        { type: 'response.completed', response: { id, usage: {
          input_tokens: 0, input_tokens_details: null, output_tokens: 0, output_tokens_details: null, total_tokens: 0,
        } } },
      ]
      const payload = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
      response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(payload) })
      response.end(payload)
    } catch (error) {
      failure = error instanceof Error ? error : new Error(String(error))
      response.writeHead(500, { 'Content-Length': 0 }); response.end()
      controller.abort('credentialless fixture failed')
    }
  })
  // Built-in openai remains selected by the real Core policy. Its supported
  // native 426 path falls back from WebSockets to Responses SSE immediately.
  // No provider override, invented auth token or native patch is required.
  server.on('upgrade', (request, socket) => {
    if (request.url !== '/v1/responses' || request.headers.authorization) {
      failure = new Error('unexpected native WebSocket endpoint or authorization')
      controller.abort('credentialless fixture failed')
    }
    socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
  })
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  assert.ok(address && typeof address !== 'string')
  const priorHome = process.env.CODEX_HOME
  try {
    await fs.promises.writeFile(path.join(config.codexHome, 'config.toml'), [
      'model = "gpt-6-astra"', 'model_provider = "openai"', 'cli_auth_credentials_store = "file"',
      'project_root_markers = []', `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, '',
    ].join('\n'), { flag: 'wx', mode: 0o600 })
    // Core launches the real child using this isolated process environment. The
    // outer closed staging runner owns the loopback-only network boundary.
    process.env.CODEX_HOME = config.codexHome
    const bridge = new PythonMissionBridge(config)
    const factory: CodexEpochBoundaryFactory = { create(workspace, callbacks) {
      return new CodexAppServerBoundary(nativePath, workspace, {
        restartOnUnexpectedExit: false,
        goalPolicy: { permissionProfileId: config.permissionProfileId, expectedCliVersion: config.expectedCliVersion,
          expectedModelProvider: config.expectedModelProvider, expectedModel: config.expectedModel,
          reasoningEffort: config.reasoningEffort, modelCatalogPath: config.modelCatalogPath,
          appServerCwd: config.runtimeDir, protectedRoot: config.codexHome, readOnlyRoots: [config.repoRoot] },
        trustedMcpServerIds: [], trustedAppIds: [], dynamicToolHandler: callbacks.onDynamicToolCall,
        isIndependentDynamicToolRead: callbacks.isIndependentDynamicToolRead,
        preflightDynamicToolCall: callbacks.preflightDynamicToolCall,
        onGoalEpochDiagnostic: callbacks.onGoalEpochDiagnostic, onExecutionObservation: callbacks.onExecutionObservation,
        onNativeMaterialObserved: callbacks.onNativeMaterialObserved, onGoalTermination: callbacks.onGoalTermination,
        onMissionFence: callbacks.onMissionFence, onGoalEpochIdentityMaterialized: callbacks.onEpochIdentityMaterialized,
        onDescendantToolGrantRevoked: callbacks.onDescendantToolGrantRevoked,
      })
    } }
    const host = new MissionHost(config, () => bridge, factory, stateStore, undefined, allocateWorkspace,
      null, async () => delivered === oracle.cases.length)
    const result = await host.run(controller.signal)
    if (failure) throw failure
    assert.equal(delivered, oracle.cases.length)
    assert.equal(result.status, 'operator_stopped_after_checkpoint')
    return { status: 'passed', provider: 'credentialless_private_loopback', native_code_mode: true,
      actual_host_and_python_owner: true, requests, continuations, receipts,
      model_understanding_evaluated: false, production_accessed: false }
  } finally {
    if (priorHome === undefined) delete process.env.CODEX_HOME
    else process.env.CODEX_HOME = priorHome
    server.closeAllConnections()
    await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()))
  }
}
