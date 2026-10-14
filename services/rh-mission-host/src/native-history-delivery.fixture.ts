/** Credentialless real-native delivery fixture, never a model-quality evaluation.
 * Staging supplies its retained native binary/companion and private loopback.
 * Only the provider's choices are scripted; Core, Host, owner and code mode run.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'

import { scrubObservationText } from '../../../packages/codex-remote-core/dist/observation-content.js'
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
const COMPLETION_RECEIPT = 'RH_NATIVE_HISTORY_COMPLETION:'
const COMPLETION_CONTEXT_ID = 'context:native-history-delivery'
const TURN_LIFETIME_PURPOSE = 'Fixture: observe a yielded read reply across a premature final answer.'
const START_ERROR_RECEIPT = 'RH_NATIVE_HISTORY_START_ERROR:'
const FAILURE_PHASES = [
  'setup', 'seed_import', 'seed_snapshot', 'seed_initialize', 'seed_authorize', 'seed_bind',
  'seed_inline_first', 'seed_inline_head', 'seed_paged_first', 'seed_paged_head', 'seed_checkpoint',
  'seed_projection', 'seed_process', 'seed_decode', 'config_projection', 'loopback_listen',
  'native_config', 'native_host', 'provider_request', 'provider_receipt', 'provider_websocket',
  'provider_method', 'provider_path', 'provider_credentials', 'provider_encoding', 'provider_size',
  'provider_model', 'provider_catalog', 'rpc_initialize', 'rpc_config_read', 'rpc_thread_start',
  'rpc_inject_items', 'rpc_goal_set', 'rpc_turn_start', 'rpc_thread_read', 'rpc_other', 'completion', 'cleanup',
] as const
type FailurePhase = typeof FAILURE_PHASES[number]
const FAILURE_CATEGORIES = new Set([
  'Error', 'AssertionError', 'TypeError', 'RangeError', 'ReferenceError', 'SyntaxError',
  'ValueError', 'KeyError', 'AttributeError', 'ImportError', 'ModuleNotFoundError',
  'FileNotFoundError', 'PermissionError', 'OSError', 'RuntimeError', 'MissionInterfaceError',
  'WorkspaceStoreError', 'WorkspaceIntegrityError', 'MissionBridgeError',
  'GoalEpochMissionConsistencyError', 'AggregateError', 'JsonRpcResponseError', 'GoalEpochCancelledError',
  'GoalEpochStartEffectUnknownError', 'GoalEpochInitialContextAppendError', 'GoalEpochSharedAuthorityLossError',
  'MissionBridgeCancelledError', 'RpcInvalidRequest', 'RpcMethodNotFound', 'RpcInvalidParams',
  'RpcInternalError', 'RpcServerError', 'RpcOtherError', 'OtherError',
])
const RPC_PHASES: Readonly<Record<string, FailurePhase>> = {
  initialize: 'rpc_initialize', 'config/read': 'rpc_config_read', 'thread/start': 'rpc_thread_start',
  'thread/inject_items': 'rpc_inject_items', 'thread/goal/set': 'rpc_goal_set',
  'turn/start': 'rpc_turn_start', 'thread/read': 'rpc_thread_read',
}

class NativeHistoryFailure extends Error {
  constructor(phase: FailurePhase, category: string, pythonFrame?: { file: string; line: number }) {
    super('Credentialless native history fixture failed; see the closed category and source.')
    this.name = `RhNativeHistory_${phase}_${FAILURE_CATEGORIES.has(category) ? category : 'OtherError'}`
    // This is the actual Python traceback frame, not a guessed JS-to-TS map.
    // The staging reader already admits genuine candidate .py source positions.
    if (pythonFrame) this.stack = `${this.name}: ${this.message}\n    at python (${pythonFrame.file}:${pythonFrame.line}:1)`
  }
}

function closedFailure(phase: FailurePhase, error: unknown): NativeHistoryFailure {
  if (error instanceof NativeHistoryFailure) return error
  // Core retains method/code separately from arbitrary native error messages.
  // Follow only its bounded error/cause wrappers, choosing the original error
  // before a later AggregateError containment failure. Never serialize objects.
  const pending: unknown[] = [error]
  for (let seen = 0; pending.length && seen < 8; seen++) {
    const item = pending.shift()
    if (!(item instanceof Error)) continue
    const rpc = item as Error & { jsonRpcMethod?: unknown; jsonRpcCode?: unknown }
    if (item.name === 'JsonRpcResponseError' && typeof rpc.jsonRpcMethod === 'string') {
      const category = rpc.jsonRpcCode === -32600 ? 'RpcInvalidRequest'
        : rpc.jsonRpcCode === -32601 ? 'RpcMethodNotFound'
          : rpc.jsonRpcCode === -32602 ? 'RpcInvalidParams'
            : rpc.jsonRpcCode === -32603 ? 'RpcInternalError'
              : typeof rpc.jsonRpcCode === 'number' && Number.isSafeInteger(rpc.jsonRpcCode)
                && rpc.jsonRpcCode >= -32099 && rpc.jsonRpcCode <= -32000 ? 'RpcServerError' : 'RpcOtherError'
      return new NativeHistoryFailure(RPC_PHASES[rpc.jsonRpcMethod] ?? 'rpc_other', category)
    }
    if (item instanceof AggregateError) pending.unshift(...item.errors.slice(0, 4))
    else if (item.cause !== undefined) pending.unshift(item.cause)
  }
  return new NativeHistoryFailure(phase, error instanceof Error ? error.name : 'OtherError')
}

export function nativeHistorySetupFailure(error: unknown): Error {
  return closedFailure('setup', error)
}

function seedFailure(stderr: string, sourceRepoRoot: string): NativeHistoryFailure {
  try {
    const value = JSON.parse(stderr)
    assert.deepEqual(Object.keys(value).sort(), ['category', 'phase', 'source'])
    assert.ok(FAILURE_PHASES.includes(value.phase) && value.phase.startsWith('seed_'))
    assert.ok(FAILURE_CATEGORIES.has(value.category))
    let frame: { file: string; line: number } | undefined
    if (value.source !== null) {
      assert.deepEqual(Object.keys(value.source).sort(), ['file', 'line'])
      assert.match(value.source.file, /^[A-Za-z0-9_./-]{1,512}\.py$/)
      assert.ok(!value.source.file.split('/').some((part: string) => ['', '.', '..'].includes(part)))
      const file = fs.realpathSync(path.join(sourceRepoRoot, value.source.file))
      assert.ok(file.startsWith(fs.realpathSync(sourceRepoRoot) + path.sep) && fs.statSync(file).isFile())
      assert.ok(Number.isSafeInteger(value.source.line) && value.source.line > 0 && value.source.line <= 9999999)
      frame = { file, line: value.source.line }
    }
    return new NativeHistoryFailure(value.phase, value.category, frame)
  } catch {
    return new NativeHistoryFailure('seed_process', 'OtherError')
  }
}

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

type NativeHistoryInput = {
  config: MissionHostConfig; sourceRepoRoot: string; stateStore: MissionHostStateStore;
  allocateWorkspace: (prospectivePath?: string) => Promise<string>; nativePath: string;
}

function sanitizedStartupText(value: string, input: NativeHistoryInput): JsonObject {
  const scrubbed = scrubObservationText(value)
  let text = scrubbed.text
  let redactions = scrubbed.redactionCount
  const paths = [
    [input.nativePath, '[fixture-native]'],
    [path.dirname(input.nativePath), '[fixture-native-dir]'],
    [input.sourceRepoRoot, '[fixture-source]'],
    [input.config.repoRoot, '[fixture-repo]'],
    [input.config.codexHome, '[fixture-codex-home]'],
    [input.config.missionWorkspaceRoot, '[fixture-mission]'],
    [input.config.goalsRoot, '[fixture-goals]'],
    [input.config.runtimeDir, '[fixture-runtime]'],
    [path.dirname(input.config.codexHome), '[fixture-root]'],
  ].sort((left, right) => right[0]!.length - left[0]!.length)
  for (const [pathValue, label] of paths) {
    const parts = text.split(pathValue!)
    redactions += parts.length - 1
    text = parts.join(label!)
  }
  text = text.replace(/\u001b\[[0-?]*[ -/]*[@-~]/g, '')
    .replace(/[\u0000-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069]/g, ' ')
  const characters = Array.from(text, character =>
    character.length === 1 && /[\uD800-\uDFFF]/.test(character) ? '\uFFFD' : character)
  return { message: characters.slice(0, 1024).join(''), original_characters: characters.length,
    truncated: characters.length > 1024, redactions }
}

function nativeStartErrorDiagnostic(error: unknown, input: NativeHistoryInput): JsonObject | null {
  const pending: unknown[] = [error]
  for (let seen = 0; pending.length && seen < 8; seen++) {
    const item = pending.shift()
    if (!(item instanceof Error)) continue
    const rpc = item as Error & { jsonRpcMethod?: unknown; jsonRpcCode?: unknown }
    if (item.name === 'JsonRpcResponseError' && rpc.jsonRpcMethod === 'thread/start' && rpc.jsonRpcCode === -32603) {
      // Only the original startup error scalar; never requests or session records.
      return { method: 'thread/start', code: -32603, ...sanitizedStartupText(item.message, input) }
    }
    if (item instanceof AggregateError) pending.unshift(...item.errors.slice(0, 4))
    else if (item.cause !== undefined) pending.unshift(item.cause)
  }
  return null
}

export async function runNativeHistoryDelivery(input: NativeHistoryInput): Promise<JsonObject> {
  const progress: { phase: FailurePhase } = { phase: 'setup' }
  try {
    return await runNativeHistoryDeliveryInner(input, progress)
  } catch (error) {
    // Native/test/provider errors can contain full tool bodies. The TAP result
    // needs the real phase/category, not an arbitrary message or native dump.
    throw closedFailure(progress.phase, error)
  }
}

async function runNativeHistoryDeliveryInner(input: NativeHistoryInput,
  progress: { phase: FailurePhase }): Promise<JsonObject> {
  const { sourceRepoRoot, stateStore, allocateWorkspace } = input
  assert.equal(process.platform, 'linux', 'native delivery is a staging-only Linux fixture')
  const nativePath = fs.realpathSync(input.nativePath)
  assert.ok(fs.statSync(nativePath).isFile())
  assert.ok(fs.statSync(path.join(path.dirname(nativePath), 'codex-code-mode-host')).isFile())
  assert.equal(fs.existsSync(path.join(input.config.codexHome, 'auth.json')), false)
  assert.ok(!process.env.OPENAI_API_KEY && !process.env.CODEX_API_KEY && !process.env.OPENAI_ACCESS_TOKEN,
    'native fixture must not inherit provider credentials')
  // The ordinary fake-boundary harness copies the instruction owners but does
  // not need their built native-role carriers. Real Core validates those exact
  // files, so retain the already-generated candidate bytes in its fixture root.
  const roleRelative = 'services/rh-mission-host/dist/agent-roles'
  await fs.promises.mkdir(path.join(input.config.repoRoot, roleRelative), { recursive: true })
  for (const name of ['rh_researcher', 'rh_helper', 'rh_historical', 'rh_restricted_review', 'fallback']) {
    await fs.promises.copyFile(path.join(sourceRepoRoot, roleRelative, `${name}.toml`),
      path.join(input.config.repoRoot, roleRelative, `${name}.toml`), fs.constants.COPYFILE_EXCL)
  }
  await fs.promises.rmdir(input.config.missionWorkspaceRoot)
  progress.phase = 'seed_process'
  const seeded = spawnSync(input.config.pythonPath, [
    path.join(sourceRepoRoot, 'services/rh-mission-host/fixtures/native_history_delivery.py'),
    sourceRepoRoot, input.config.missionWorkspaceRoot, input.config.projectId, input.config.missionId, input.config.releaseSha,
  ], { cwd: sourceRepoRoot, encoding: 'utf8', maxBuffer: 4 * 1024 * 1024,
    env: { PATH: '/usr/bin:/bin', PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' } })
  if (seeded.status !== 0) throw seedFailure(seeded.stderr, sourceRepoRoot)
  progress.phase = 'seed_decode'
  const oracle = JSON.parse(seeded.stdout) as Oracle
  assert.deepEqual(oracle.cases.map(item => item.name), ['inline', 'paged'])
  progress.phase = 'config_projection'
  const projection = oracle.projection
  const config: MissionHostConfig = { ...input.config, codexCliPath: nativePath,
    missionScriptPath: path.join(sourceRepoRoot, 'scripts/rh_mission.py'),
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
  let completionSaved = false
  let checkpointResponseSent = false
  let turnProbe: 'unstarted' | 'running' | 'final_sent' | 'finished' = 'unstarted'
  let probeTurnId: string | null = null
  let probeTurnCompleted = false
  let probeFailed = false
  let probeOwnerCalls = 0
  let probeOwnerSucceeded = false
  let completionWriteCalls = 0
  let completionWriteYields = 0
  let releaseProbeReply!: () => void
  const probeReplyGate = new Promise<void>(resolve => { releaseProbeReply = resolve })
  let noteProbeStarted!: () => void
  const probeStarted = new Promise<void>(resolve => { noteProbeStarted = resolve })
  let noteProbeFailed!: () => void
  const probeFailure = new Promise<void>(resolve => { noteProbeFailed = resolve })
  let noteProbeTurnCompleted!: () => void
  const probeTurnCompletion = new Promise<void>(resolve => { noteProbeTurnCompleted = resolve })
  let releaseWriteReply!: () => void
  const writeReplyGate = new Promise<void>(resolve => { releaseWriteReply = resolve })
  const receipts: JsonObject[] = []
  const controller = new AbortController()
  const server = http.createServer(async (request, response) => {
    let providerPhase: FailurePhase = 'provider_request'
    try {
      providerPhase = 'provider_method'
      assert.equal(request.method, 'POST')
      providerPhase = 'provider_path'
      assert.equal(request.url, '/v1/responses')
      providerPhase = 'provider_credentials'
      assert.ok(!request.headers.authorization, 'credential unexpectedly reached fixture provider')
      providerPhase = 'provider_encoding'
      assert.ok(!request.headers['content-encoding'] || request.headers['content-encoding'] === 'identity')
      const chunks: Buffer[] = []
      let bytes = 0
      for await (const chunk of request) {
        bytes += chunk.length
        providerPhase = 'provider_size'
        assert.ok(bytes < 8 * 1024 * 1024, 'unexpected fixture request size')
        chunks.push(Buffer.from(chunk))
      }
      providerPhase = 'provider_request'
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
      if (requests === 0) {
        providerPhase = 'provider_model'
        assert.equal(body.model, config.expectedModel)
        // The synthetic catalog explicitly selects Responses Lite: the actual tool
        // catalog travels as additional_tools input, not top-level tools.
        providerPhase = 'provider_catalog'
        const tools = body.input?.filter((item: any) => item.type === 'additional_tools')
          .flatMap((item: any) => item.tools ?? []) ?? []
        const functions = tools.find((tool: any) => tool.type === 'namespace' && tool.name === 'functions')
        const exec = functions?.tools?.find((tool: any) => tool.name === 'exec')
        assert.equal(exec?.type, 'custom', 'actual native code-mode catalog is required')
      }
      let item: JsonObject | null = null
      if (turnProbe === 'unstarted') {
        // Hold only this real read's reply, not its authority or the native
        // lifecycle. This creates the pending condition without a sleep/timeout
        // or any abandoned write, and leaves native cancellation unchanged.
        turnProbe = 'running'
        item = { type: 'custom_tool_call', call_id: 'turn-lifetime-probe', name: 'exec', input:
          '// @exec: {"yield_time_ms": 1}\n'
          + `const result = await tools.rh_mission(${JSON.stringify({ operation: 'retrieve', input: {
            mode: 'history_read', purpose: TURN_LIFETIME_PURPOSE,
            ids: [oracle.cases[0]!.handle], include_raw_bodies: true,
          } })}); text(result);` }
        pendingCall = { callId: 'turn-lifetime-probe', outputType: 'custom_tool_call_output', outputText: '' }
      } else if (turnProbe === 'running') {
        providerPhase = 'provider_receipt'
        assert.ok(pendingCall)
        const output = returnedOutput(body, pendingCall.callId, pendingCall.outputType)
        assert.match(output, /^Script running with cell ID [^\r\n]+\r?\n/m)
        await probeStarted
        assert.equal(probeOwnerCalls, 1)
        assert.equal(probeOwnerSucceeded, true, 'the held original read must actually succeed at its owner')
        turnProbe = 'final_sent'
        pendingCall = null
        item = { type: 'message', id: 'turn-lifetime-premature-final', role: 'assistant',
          content: [{ type: 'output_text', text: 'The fixture intentionally ends this turn with its read still pending; the Goal remains active.' }] }
      } else if (turnProbe === 'final_sent') {
        // An active Goal continues, but the preceding turn's yielded reply did
        // not survive. Do not repeat that call or treat it as a lost write.
        await Promise.all([probeFailure, probeTurnCompletion])
        assert.equal(probeTurnCompleted, true)
        turnProbe = 'finished'
      }
      if (!item && pendingCall) {
        providerPhase = 'provider_receipt'
        const selected = oracle.cases[delivered]
        const output = returnedOutput(body, pendingCall.callId, pendingCall.outputType)
        const outputText = pendingCall.outputText + '\n' + output
        const cellId = /^Script running with cell ID ([^\r\n]+)\r?\n/m.exec(output)?.[1]
        if (cellId) {
          // A slow owner read may legitimately outlive the native exec yield.
          // Resume that exact live cell, never retry the historical operation.
          if (pendingCall.cellId) assert.equal(cellId, pendingCall.cellId)
          if (!selected && !completionSaved) {
            completionWriteYields++
            releaseWriteReply()
          }
          const callId = `history-${selected?.name ?? (completionSaved ? 'checkpoint' : 'completion')}-wait-${++continuations}`
          item = { type: 'function_call', call_id: callId, name: 'wait', arguments: JSON.stringify({
            cell_id: cellId, yield_time_ms: 10000, max_tokens: 10000,
          }) }
          pendingCall = { callId, outputType: 'function_call_output', cellId, outputText }
        } else if (selected) {
          const start = outputText.indexOf(RECEIPT)
          assert.ok(start >= 0, 'native code mode ended without its selected history receipt')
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
          // A rejected checkpoint is not terminal. In particular, the owner
          // correctly rejects a read-only epoch with no durable current work.
          const start = outputText.indexOf(COMPLETION_RECEIPT)
          assert.ok(start >= 0, 'native code mode ended without its completion operation receipt')
          const result = JSON.parse(outputText.slice(start + COMPLETION_RECEIPT.length).split('\n')[0]!)
          assert.equal(result.schema_version, 'mathematical_research.mission_semantic_result.v1')
          assert.equal(result.status, 'completed')
          assert.equal(result.error, null)
          if (!completionSaved) {
            assert.equal(result.operation, 'record_context')
            assert.equal(result.result.record_id, COMPLETION_CONTEXT_ID)
            assert.equal(result.result.revision, 1)
            completionSaved = true
            pendingCall = null
          } else {
            assert.equal(result.operation, 'checkpoint')
            assert.equal(result.result.state, 'checkpointed')
            assert.equal(typeof result.result.checkpoint_id, 'string')
            assert.ok(result.result.checkpoint_id.length > 0)
            assert.equal(typeof result.result.executive_epoch_id, 'string')
            assert.ok(result.result.executive_epoch_id.length > 0)
            // The owner checkpoint usually fences native execution before another
            // request. A racing terminal receipt needs no additional research call.
            item = { type: 'message', id: 'history-finished', role: 'assistant',
              content: [{ type: 'output_text', text: 'Native history delivery fixture finished.' }] }
            checkpointResponseSent = true
            pendingCall = null
          }
        }
      }
      if (!item) {
        providerPhase = 'completion'
        assert.equal(checkpointResponseSent, false, 'unexpected request after terminal response')
        const selected = oracle.cases[delivered]
        const callId = selected ? `history-${selected.name}` : completionSaved ? 'history-checkpoint' : 'history-completion'
        // Preserve the actual completed review in this disposable epoch before
        // requesting its checkpoint. This is fixture delivery evidence, not an
        // accepted mathematical conclusion or a fabricated Strategy decision.
        const completionOperation = completionSaved ? { operation: 'checkpoint', input: {} } : {
          operation: 'record_context', input: {
            context_id: COMPLETION_CONTEXT_ID,
            subject: 'Credentialless staging fixture verified exact original arguments and qualifications through native code mode.',
            question: 'Can the two selected synthetic historical arguments be delivered intact through the actual Host and owner?',
            material: oracle.cases.map(value => ({
              id: value.handle.replace(/@1$/, ''),
              why: `Current owning Candidate for the verified historical selection ${value.handle}; the current head was not the delivery target.`,
            })),
            known_omissions: ['Only the two explicitly selected revision-1 fixture arguments were compared; current heads and other history were not evaluated.'],
            restricted_uses: ['Synthetic transport evidence only; no mathematical acceptance, model understanding or production behavior is established.'],
          },
        }
        item = { type: 'custom_tool_call', call_id: callId, name: 'exec', input: selected
          ? codeFor(selected) : '// @exec: {"yield_time_ms": 1}\n'
            + `const result = JSON.parse(await tools.rh_mission(${JSON.stringify(completionOperation)})); text(${JSON.stringify(COMPLETION_RECEIPT)} + JSON.stringify(result));` }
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
      failure = closedFailure(providerPhase, error)
      releaseProbeReply()
      releaseWriteReply()
      noteProbeFailed()
      noteProbeTurnCompleted()
      response.writeHead(500, { 'Content-Length': 0 }); response.end()
      controller.abort('credentialless fixture failed')
    }
  })
  // Built-in openai remains selected by the real Core policy. Its supported
  // native 426 path falls back from WebSockets to Responses SSE immediately.
  // No provider override, invented auth token or native patch is required.
  server.on('upgrade', (request, socket) => {
    if (request.url !== '/v1/responses' || request.headers.authorization) {
      failure = new NativeHistoryFailure('provider_websocket', 'AssertionError')
      controller.abort('credentialless fixture failed')
    }
    socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
  })
  progress.phase = 'loopback_listen'
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  assert.ok(address && typeof address !== 'string')
  const priorHome = process.env.CODEX_HOME
  try {
    progress.phase = 'native_config'
    await fs.promises.writeFile(path.join(config.codexHome, 'config.toml'), [
      'model = "gpt-6-astra"', 'model_provider = "openai"', 'cli_auth_credentials_store = "file"',
      'project_root_markers = []', `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, '',
    ].join('\n'), { flag: 'wx', mode: 0o600 })
    // Core launches the real child using this isolated process environment. The
    // outer closed staging runner owns the loopback-only network boundary.
    process.env.CODEX_HOME = config.codexHome
    const bridge = new PythonMissionBridge(config)
    let rejectedRequestPhase: FailurePhase | null = null
    let nativeInitialized = false
    let startupStderr = ''
    let startupStderrTruncated = false
    let initializeFailure = ''
    const factory: CodexEpochBoundaryFactory = { create(workspace, callbacks) {
      return new CodexAppServerBoundary(nativePath, workspace, {
        restartOnUnexpectedExit: false,
        goalPolicy: { permissionProfileId: config.permissionProfileId, expectedCliVersion: config.expectedCliVersion,
          expectedModelProvider: config.expectedModelProvider, expectedModel: config.expectedModel,
          reasoningEffort: config.reasoningEffort, modelCatalogPath: config.modelCatalogPath,
          appServerCwd: config.runtimeDir, protectedRoot: config.codexHome, readOnlyRoots: [config.repoRoot] },
        trustedMcpServerIds: [], trustedAppIds: [],
        async dynamicToolHandler(call, context) {
          const args = call.arguments as JsonObject
          const operationInput = args.input as JsonObject | undefined
          if (call.tool === 'rh_mission' && operationInput?.purpose === TURN_LIFETIME_PURPOSE) {
            probeOwnerCalls++
            probeTurnId = call.turnId
            let result
            try {
              result = await callbacks.onDynamicToolCall(call, context)
              probeOwnerSucceeded = result.success
            } finally {
              // Do not hide this assertion inside Core's ordinary handler-error
              // conversion. The provider checks success before sending its final.
              noteProbeStarted()
            }
            await probeReplyGate
            return result
          }
          const result = await callbacks.onDynamicToolCall(call, context)
          if (call.tool === 'rh_mission' && args.operation === 'record_context'
            && operationInput?.context_id === COMPLETION_CONTEXT_ID) {
            completionWriteCalls++
            // Guarantee that this real write's receipt exercises exact-cell
            // collection even on an unusually fast staging fixture.
            await writeReplyGate
          }
          return result
        },
        isIndependentDynamicToolRead: callbacks.isIndependentDynamicToolRead,
        preflightDynamicToolCall: callbacks.preflightDynamicToolCall,
        onGoalEpochDiagnostic: callbacks.onGoalEpochDiagnostic,
        onExecutionObservation(event) {
          if (!nativeInitialized && event.source_method === 'core/native_process/stderr') {
            // This fixture has no credentials and no provider turn before initialize.
            // Retain only the first bounded startup diagnostic, emitted only on failure.
            for (const content of event.contents) {
              const remaining = Math.max(0, 4096 - startupStderr.length)
              startupStderr += content.text.slice(0, remaining)
              startupStderrTruncated ||= content.text.length > remaining
            }
          }
          if (event.source_method === 'initialize') {
            if (event.phase === 'processed') nativeInitialized = true
            if (event.phase === 'rejected') initializeFailure = event.contents
              .map(content => content.text).join('\n').slice(0, 4096)
          }
          if (event.phase === 'received' && event.source_method === 'turn/completed'
            && event.identity.turn_id === probeTurnId) {
            probeTurnCompleted = true
            noteProbeTurnCompleted()
          }
          if (event.phase === 'received' && event.source_method === 'item/completed'
            && event.kind === 'tool' && event.identity.turn_id === probeTurnId
            && event.details.tool_name === 'rh_mission'
            && event.details.status === 'failed' && event.details.success === false) {
            // This isolated probe turn has exactly one rh_mission call. Native
            // item IDs and request call IDs are not assumed interchangeable.
            probeFailed = true
            // Only the native failure releases the held reply, so scheduling
            // cannot convert the cancellation probe into a successful delivery.
            releaseProbeReply()
            noteProbeFailed()
          }
          // Retain only closed method/phase here, never native contents.
          const phase = RPC_PHASES[event.source_method]
          if (phase && event.kind === 'lifecycle' && event.phase === 'received' && !rejectedRequestPhase) {
            progress.phase = phase
          }
          if (phase && event.phase === 'rejected' && !rejectedRequestPhase) rejectedRequestPhase = phase
          return callbacks.onExecutionObservation(event)
        },
        onNativeMaterialObserved: callbacks.onNativeMaterialObserved, onGoalTermination: callbacks.onGoalTermination,
        onMissionFence: callbacks.onMissionFence, onGoalEpochIdentityMaterialized: callbacks.onEpochIdentityMaterialized,
        onDescendantToolGrantRevoked: callbacks.onDescendantToolGrantRevoked,
      })
    } }
    const host = new MissionHost(config, () => bridge, factory, stateStore, undefined, allocateWorkspace,
      null, async () => delivered === oracle.cases.length)
    progress.phase = 'native_host'
    let result: Awaited<ReturnType<MissionHost['run']>>
    try {
      result = await host.run(controller.signal)
    } catch (error) {
      // A scripted provider assertion deliberately aborts the fixture. Preserve
      // that already-classified failure even if Host cancellation also throws.
      if (failure) throw failure
      const diagnostic = nativeStartErrorDiagnostic(error, { ...input, nativePath })
      if (diagnostic) process.stdout.write(`${START_ERROR_RECEIPT}${JSON.stringify(diagnostic)}\n`)
      if (!nativeInitialized && (startupStderr || initializeFailure)) {
        process.stdout.write(`${START_ERROR_RECEIPT}${JSON.stringify({ method: 'initialize',
          stderr: sanitizedStartupText(startupStderr, { ...input, nativePath }),
          stderr_capture_truncated: startupStderrTruncated,
          failure: sanitizedStartupText(initializeFailure, { ...input, nativePath }),
        })}\n`)
      }
      throw closedFailure(rejectedRequestPhase ?? progress.phase, error)
    }
    if (failure) throw failure
    progress.phase = 'completion'
    assert.equal(delivered, oracle.cases.length)
    assert.equal(turnProbe, 'finished')
    assert.equal(probeOwnerCalls, 1)
    assert.equal(probeOwnerSucceeded, true)
    assert.equal(probeFailed, true)
    assert.equal(probeTurnCompleted, true)
    assert.equal(completionWriteCalls, 1)
    assert.ok(completionWriteYields > 0)
    assert.equal(completionSaved, true)
    assert.equal(result.status, 'operator_stopped_after_checkpoint')
    return { status: 'passed', provider: 'credentialless_private_loopback', native_code_mode: true,
      actual_host_and_python_owner: true, requests, continuations, receipts,
      turn_lifetime: { premature_final_cancelled: probeFailed, goal_continued: true,
        probe_owner_calls: probeOwnerCalls, completed_write_calls: completionWriteCalls,
        completed_write_yields: completionWriteYields },
      model_understanding_evaluated: false, production_accessed: false }
  } finally {
    releaseProbeReply()
    releaseWriteReply()
    if (priorHome === undefined) delete process.env.CODEX_HOME
    else process.env.CODEX_HOME = priorHome
    try {
      server.closeAllConnections()
      await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()))
    } catch (error) {
      throw closedFailure('cleanup', error)
    }
  }
}
