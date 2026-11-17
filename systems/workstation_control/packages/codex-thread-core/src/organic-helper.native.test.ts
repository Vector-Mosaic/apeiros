/**
 * Opt-in, credentialless qualification of the actual Host boundary with native
 * organic helpers. Run only on RH staging with non-loopback egress denied.
 * RH_ORGANIC_HELPER_NATIVE_CODEX and RH_ORGANIC_HELPER_NATIVE_MODEL_CATALOG
 * select the admitted binary/catalog; RH_ORGANIC_HELPER_NATIVE_FIXTURE_ROOT is
 * a newly allocated empty parent. No account, Core Store or Mission is opened.
 * Scripted Responses choose fixture actions; native lineage, control, commands,
 * code-mode custody and the TypeScript boundary remain real implementations.
 */
import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import test from 'node:test'

import { CodexAppServerBoundary, type GoalEpochOperationContext } from './boundary.js'
import type { ManagedParticipantMaterializedIdentity, ManagedParticipantRequest,
  ManagedParticipantState } from './managed-participant.js'

type Wire = Record<string, any>
type ProviderCall = { threadId: string; sequence: number; body: Wire; response: http.ServerResponse; answered: boolean }
const MODEL = 'gpt-6.2-astra'
const CATALOG = 'systems/workstation_control/services/rh-mission-host/assets/codex-model-catalog.0.169.0.json'
const ROOT_MARKER = 'ORGANIC_HELPER_BOUNDARY_ROOT'
const CHILD_MARKER = 'ORGANIC_HELPER_BOUNDARY_CHILD'
const PROBE = 'rh_mission_research_read'
const COMMAND = '/bin/sh ./organic-helper-command.sh'
const CELL_CALL = 'organic-helper-command-cell'

function gate() {
  let release!: () => void
  const promise = new Promise<void>(resolve => { release = resolve })
  return { promise, release }
}

function object(value: unknown): Wire {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as Wire : {}
}

function selectedPath(name: string): string {
  const value = process.env[name]
  assert.ok(value && path.isAbsolute(value), 'fixture selector must be an absolute path')
  assert.equal(fs.lstatSync(value).isSymbolicLink(), false)
  return fs.realpathSync(value)
}

function message(text: string): Wire {
  return { type: 'message', id: randomUUID(), role: 'assistant', content: [{ type: 'output_text', text }] }
}

function advertisedTool(call: ProviderCall, type: 'function' | 'custom', name: string): { namespace?: string; spec: Wire } {
  // The authentic Astra catalog selects Responses Lite. Its actual provider
  // schema is a developer AdditionalTools input, not a top-level tools array.
  const catalogItems = call.body.input?.filter((item: Wire) => item.type === 'additional_tools')
  assert.equal(catalogItems?.length, 1, 'native request omitted its Responses Lite tool schema')
  assert.ok(Array.isArray(catalogItems[0].tools), 'native AdditionalTools input omitted its tools')
  const matches: Array<{ namespace?: string; spec: Wire }> = []
  for (const tool of catalogItems[0].tools) {
    if (tool.type === 'namespace') {
      assert.equal(typeof tool.name, 'string')
      assert.ok(Array.isArray(tool.tools))
      for (const nested of tool.tools) {
        if (nested.type === type && nested.name === name) matches.push({ namespace: tool.name, spec: nested })
      }
    } else if (tool.type === type && tool.name === name) matches.push({ spec: tool })
  }
  assert.equal(matches.length, 1, `native request must advertise one ${type} ${name} tool`)
  return matches[0]!
}

function spawnChild(call: ProviderCall): Wire {
  const offered = advertisedTool(call, 'function', 'spawn_agent')
  assert.equal(offered.namespace, 'collaboration', 'authentic V2 collaboration namespace changed')
  const args: Record<string, string> = { task_name: 'organic_child', message: CHILD_MARKER, fork_turns: 'none' }
  const schema = offered.spec.parameters
  assert.equal(schema?.type, 'object')
  assert.equal(schema.additionalProperties, false)
  assert.ok(Array.isArray(schema.required))
  for (const required of schema.required) assert.ok(Object.hasOwn(args, required), 'fixture omitted a required spawn argument')
  for (const [key, value] of Object.entries(args)) {
    assert.equal(schema.properties?.[key]?.type, 'string', `native spawn schema does not accept ${key}`)
    if (schema.properties[key].enum) assert.ok(schema.properties[key].enum.includes(value))
  }
  return { type: 'function_call', namespace: offered.namespace, name: 'spawn_agent',
    call_id: 'organic-root-spawn', arguments: JSON.stringify(args) }
}

function custom(call: ProviderCall, callId: string, input: string): Wire {
  const offered = advertisedTool(call, 'custom', 'exec')
  return { type: 'custom_tool_call', call_id: callId, name: 'exec',
    ...(offered.namespace ? { namespace: offered.namespace } : {}), input }
}

function hasOutput(body: Wire, callId: string): boolean {
  return body.input?.some((item: Wire) => item.call_id === callId
    && ['function_call_output', 'custom_tool_call_output'].includes(item.type)) === true
}

function answer(call: ProviderCall, item: Wire): void {
  assert.equal(call.answered, false, 'fixture response already answered')
  assert.equal(call.response.destroyed, false, 'fixture response already closed')
  call.answered = true
  const id = `organic-helper-${call.sequence}-${randomUUID()}`
  const events = [
    { type: 'response.created', response: { id } },
    { type: 'response.output_item.done', item },
    { type: 'response.completed', response: { id, usage: { input_tokens: 0, input_tokens_details: null,
      output_tokens: 0, output_tokens_details: null, total_tokens: 0 } } },
  ]
  const bytes = events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join('')
  call.response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Content-Length': Buffer.byteLength(bytes) })
  call.response.end(bytes)
}

class ObservedBoundary extends CodexAppServerBoundary {
  rpc(method: string, params: unknown): Promise<Wire> {
    return this.request(method, params).then(reply => object(object(reply).result ?? reply))
  }
}

function privateFailure(phase: string, error: unknown): Error {
  // Keep full native data in the protected fixture, never an assertion diff of
  // model instructions/history in the public test log.
  const text = error instanceof Error ? error.message : String(error)
  return new Error(`Organic helper native fixture failed in ${phase}; error bytes=${Buffer.byteLength(text)}, `
    + `sha256=${createHash('sha256').update(text).digest('hex')}`)
}

test('actual boundary gives organic helpers inherited Ultra and separate held native custody', {
  skip: process.env.RH_ORGANIC_HELPER_NATIVE_CODEX ? false : 'requires the RH staging organic-helper native selector',
  timeout: 180_000,
}, async t => {
  let phase = 'setup'
  let root: string | null = null
  let server: http.Server | null = null
  let boundary: ObservedBoundary | null = null
  let identity: ManagedParticipantMaterializedIdentity | null = null
  let providerFailure: unknown = null
  let cleaning = false
  let passed = false
  let priorHome: string | undefined
  let homeChanged = false
  let nativeClosed = false
  let policyStopObserved = false
  let policyContainmentCompleted = false
  let policyRejectionObserved = false
  let receivedRequests = 0
  const probeRelease = gate()
  const providerCalls: ProviderCall[] = []
  const pending = new Set<ProviderCall>()
  const counts = new Map<string, number>()
  const probeContexts: GoalEpochOperationContext[] = []
  const completedTurns: Array<{ threadId: string; turnId: string; status: string }> = []
  const materials: Array<{ observationId: string; rootThreadId: string; parentThreadId: string; childThreadId: string; materialKind: string }> = []
  const until = async (predicate: () => boolean | Promise<boolean>, label: string, timeout = 20_000): Promise<void> => {
    const deadline = Date.now() + timeout
    for (;;) {
      if (providerFailure) throw providerFailure
      t.signal.throwIfAborted()
      if (await predicate()) return
      assert.ok(Date.now() < deadline, label)
      await new Promise(resolve => setTimeout(resolve, 20))
    }
  }
  const nextChildCall = async (childId: string, sequence: number): Promise<ProviderCall> => {
    await until(() => providerCalls.some(call => call.threadId === childId && call.sequence === sequence),
      'child did not reach the expected request')
    return providerCalls.find(call => call.threadId === childId && call.sequence === sequence)!
  }
  const fresh = async (threadId: string): Promise<ManagedParticipantState> => {
    let observed: ManagedParticipantState | null = null
    await until(async () => {
      observed = await boundary!.readManagedParticipantState(threadId)
      return observed.freshness === 'fresh'
    }, 'native boundary did not establish fresh member state')
    return observed!
  }

  try {
    assert.equal(process.platform, 'linux')
    for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_ACCESS_TOKEN']) {
      assert.equal(Boolean(process.env[key]), false, 'fixture must not inherit provider credentials')
    }
    const native = selectedPath('RH_ORGANIC_HELPER_NATIVE_CODEX')
    const catalog = selectedPath('RH_ORGANIC_HELPER_NATIVE_MODEL_CATALOG')
    const parent = selectedPath('RH_ORGANIC_HELPER_NATIVE_FIXTURE_ROOT')
    assert.ok(fs.statSync(native).isFile())
    assert.ok(fs.statSync(path.join(path.dirname(native), 'codex-code-mode-host')).isFile())
    assert.deepEqual(fs.readdirSync(parent), [], 'fixture parent must be newly allocated')
    const repo = fs.realpathSync(path.resolve(path.dirname(catalog), '../../../../..'))
    assert.equal(catalog, path.join(repo, CATALOG))
    const catalogBytes = fs.readFileSync(catalog)
    const model = JSON.parse(catalogBytes.toString('utf8')).models.find((row: Wire) => row.slug === MODEL)
    assert.ok(model && model.multi_agent_reasoning_effort === 'xhigh', 'qualified catalog mapping must be explicit')
    for (const effort of ['ultra', 'xhigh']) assert.ok(model.supported_reasoning_levels.some((row: Wire) => row.effort === effort))
    root = fs.mkdtempSync(path.join(parent, 'organic-helper-native-'))
    const codexHome = path.join(root, 'codex-home')
    const workspace = path.join(root, 'workspace')
    const appServerCwd = path.join(root, 'runtime')
    for (const directory of [codexHome, workspace, appServerCwd]) fs.mkdirSync(directory, { mode: 0o700 })
    fs.writeFileSync(path.join(workspace, 'organic-helper-command.sh'),
      'printf ORGANIC_HELPER_COMMAND_STARTED\nwhile test ! -f organic-helper-command-release; do sleep 0.05; done\nprintf ORGANIC_HELPER_COMMAND_FINISHED\n',
      { flag: 'wx', mode: 0o600 })
    assert.equal(fs.existsSync(path.join(codexHome, 'auth.json')), false)

    server = http.createServer((request, response) => {
      void (async () => {
        assert.equal(request.method, 'POST')
        assert.equal(request.url, '/v1/responses')
        assert.equal(Boolean(request.headers.authorization), false, 'fixture received credentials')
        assert.ok(!request.headers['content-encoding'] || request.headers['content-encoding'] === 'identity')
        const chunks: Buffer[] = []
        let size = 0
        for await (const chunk of request) {
          size += chunk.length
          assert.ok(size < 8 * 1024 * 1024, 'fixture request unexpectedly large')
          chunks.push(Buffer.from(chunk))
        }
        const body = JSON.parse(Buffer.concat(chunks).toString('utf8')) as Wire
        // Retain the actual offered schema and history before assertions so a
        // protocol mismatch can be diagnosed without exposing them in test logs.
        fs.writeFileSync(path.join(root!, `provider-request-${++receivedRequests}.json`), JSON.stringify({
          phase, thread_id: request.headers['thread-id'], session_id: request.headers['session-id'], body,
        }, null, 2) + '\n', { flag: 'wx', mode: 0o600 })
        const threadId = request.headers['thread-id']
        assert.equal(typeof threadId, 'string', 'native HTTP request omitted thread identity')
        assert.equal(body.client_metadata?.thread_id, threadId)
        assert.equal(body.client_metadata?.session_id, request.headers['session-id'])
        assert.ok(identity, 'native inference preceded Host identity materialization')
        assert.equal(body.model, MODEL)
        assert.equal(body.reasoning?.effort, 'xhigh', 'actual Ultra request did not use its explicit mapping')
        if (threadId !== identity!.threadId) {
          const state = await boundary!.readManagedParticipantState(identity!.threadId)
          const member = state.control?.helperMembers?.find(row => row.threadId === threadId)
          assert.ok(member, 'child inferred before native family admission')
          assert.equal(member.parentThreadId, identity!.threadId)
          assert.notEqual(member.custodyId, identity!.custodyId)
        }
        const sequence = (counts.get(String(threadId)) ?? 0) + 1
        counts.set(String(threadId), sequence)
        assert.ok(sequence <= 12, 'unexpected fixture continuation count')
        if (threadId !== identity!.threadId && sequence === 1) {
          // V2 delivers an agent_message input, not an ordinary user message or
          // a differently named spawn argument. HTTP identity/census remain the
          // actor authority; these fields check the actual assignment envelope.
          const assignments = body.input?.filter((item: Wire) => item.type === 'agent_message'
            && item.author === '/root' && item.recipient === '/root/organic_child')
          assert.equal(assignments?.length, 1, 'native helper omitted its parent assignment envelope')
          assert.ok(Array.isArray(assignments[0].content))
          // The scripted Lite response preserves this exact synthetic marker in
          // the encrypted-content slot. Match it directly; no decryption or scan.
          assert.equal(assignments[0].content.filter((part: Wire) => part.type === 'encrypted_content'
            && part.encrypted_content === CHILD_MARKER).length, 1)
        }
        const call: ProviderCall = { threadId: String(threadId), sequence, body, response, answered: false }
        providerCalls.push(call)
        pending.add(call)
        response.once('close', () => pending.delete(call))
        if (cleaning) answer(call, message('Disposable fixture cleanup'))
        else if (threadId === identity!.threadId) {
          if (!hasOutput(body, 'organic-root-spawn')) answer(call, spawnChild(call))
          else answer(call, message('Root fixture turn complete; child remains parent-owned.'))
        }
      })().catch(error => {
        fs.appendFileSync(path.join(root!, 'provider-failures.jsonl'), JSON.stringify({ phase,
          message: error instanceof Error ? error.message : String(error),
          stack: error instanceof Error ? error.stack : null }) + '\n', { mode: 0o600 })
        providerFailure = privateFailure('loopback_provider', error)
        if (!response.headersSent) response.writeHead(500, { 'Content-Length': 0 })
        response.end()
      })
    })
    server.on('upgrade', (request, socket) => {
      if (request.url !== '/v1/responses' || request.headers.authorization) providerFailure = new Error('invalid fixture WebSocket request')
      socket.end('HTTP/1.1 426 Upgrade Required\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
    })
    await new Promise<void>((resolve, reject) => { server!.once('error', reject); server!.listen(0, '127.0.0.1', resolve) })
    const address = server.address()
    assert.ok(address && typeof address !== 'string')
    fs.writeFileSync(path.join(codexHome, 'config.toml'), [
      `model = "${MODEL}"`, 'model_provider = "openai"', 'cli_auth_credentials_store = "file"',
      'project_root_markers = []', `openai_base_url = "http://127.0.0.1:${address.port}/v1"`, '',
    ].join('\n'), { flag: 'wx', mode: 0o600 })
    priorHome = process.env.CODEX_HOME
    process.env.CODEX_HOME = codexHome
    homeChanged = true
    boundary = new ObservedBoundary(native, workspace, {
      restartOnUnexpectedExit: false,
      goalPolicy: { permissionProfileId: 'organic-helper-fixture', expectedCliVersion: '0.169.0',
        expectedModelProvider: 'openai', expectedModel: MODEL, reasoningEffort: 'ultra', organicHelperReasoningEffort: 'ultra',
        modelCatalogPath: catalog, appServerCwd, protectedRoot: codexHome,
        readOnlyRoots: [repo, path.dirname(native)], networkAccess: false },
      onGoalTermination: async context => {
        if (phase === 'negative_effort_override' && context.reason === 'model_contract_violation') {
          assert.equal(context.threadId, identity?.threadId)
          policyStopObserved = true
        }
      },
      onMissionFence: async () => undefined,
      onManagedParticipantIdentityMaterialized: async value => {
        assert.equal(value.executionId, 'organic-helper-boundary-fixture')
        assert.equal(value.workspaceRoot, workspace)
        identity = value
      },
      dynamicToolHandler: async (call, context) => {
        assert.equal(call.tool, PROBE)
        assert.equal(object(call.arguments).mode, 'usage')
        assert.equal(context.internalHelper, true)
        assert.equal(context.executionId, identity!.executionId)
        assert.equal(context.rootThreadId, identity!.threadId)
        assert.equal(context.parentThreadId, identity!.threadId)
        assert.equal(context.callerThreadId, call.threadId)
        assert.notEqual(context.callerThreadId, identity!.threadId)
        assert.equal(context.turnId, call.turnId)
        assert.equal(context.depth, 1)
        assert.equal(context.grantId, null)
        probeContexts.push(context)
        await probeRelease.promise
        return { success: true, contentItems: [{ type: 'inputText', text: 'ORGANIC_HELPER_READ_RESULT' }] }
      },
      onNativeMaterialObserved: async (observation, context) => {
        assert.equal(observation.rootThreadId, identity!.threadId)
        assert.equal(context.executionId, identity!.executionId)
        assert.equal(context.internalHelper, true)
        materials.push({ observationId: observation.observationId, rootThreadId: observation.rootThreadId,
          parentThreadId: observation.parentThreadId, childThreadId: observation.childThreadId, materialKind: observation.materialKind })
        // This test has no Core. Acknowledgement is deliberately not a fake CAS receipt.
      },
      onExecutionObservation: event => {
        if (event.source_method === 'core/native_process/close') nativeClosed = true
        if (phase === 'negative_effort_override' && event.kind === 'error' && event.contents.some(content =>
          typeof content.text === 'string' && /Ultra|required reasoning policy/.test(content.text))) policyRejectionObserved = true
        if (event.phase === 'received' && event.kind === 'lifecycle' && event.source_method === 'turn/completed'
            && event.details.stage === 'turn_completed' && event.identity.thread_id && event.identity.turn_id) {
          completedTurns.push({ threadId: event.identity.thread_id, turnId: event.identity.turn_id, status: String(event.details.state) })
        }
      },
    })
    const participant: ManagedParticipantRequest = { executionId: 'organic-helper-boundary-fixture', mode: 'turn',
      objective: 'Qualify native organic helper ownership without research or external effects.',
      developerInstructions: 'This is an isolated scripted protocol fixture. Preserve exact source identity and original outcomes.',
      initialInput: { deliveryId: 'organic-helper-root-input', text: ROOT_MARKER },
      dynamicTools: [{ type: 'function', name: PROBE, description: 'Read the fixture; no external effect.',
        inputSchema: { type: 'object', properties: { mode: { const: 'usage' } }, required: ['mode'], additionalProperties: false } }],
      environments: [{ environmentId: 'local', cwd: workspace }],
      selectedCapabilities: { localRoots: [], mcpServers: [], apps: [], browser: null },
    }
    phase = 'native_child_admission'
    await boundary.startManagedParticipant(participant, t.signal)
    const materialized = identity as ManagedParticipantMaterializedIdentity | null
    assert.ok(materialized)
    const rootId = materialized.threadId
    await until(() => providerCalls.some(call => call.threadId !== rootId), 'native child never requested inference')
    const childId = providerCalls.find(call => call.threadId !== rootId)!.threadId
    const first = await nextChildCall(childId, 1)
    await until(() => completedTurns.some(row => row.threadId === rootId && row.status === 'completed'), 'root spawn turn did not complete')
    let held = await boundary.holdManagedParticipant(rootId)
    assert.ok((held.familyActiveInference ?? 0) > 0, 'held parent omitted live child inference')
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'retained_execution')
    await boundary.resumeManagedParticipant(rootId, participant, t.signal)

    phase = 'native_child_dynamic_read'
    answer(first, custom(first, 'organic-helper-read', `text(await tools.${PROBE}({mode:"usage"}));`))
    await until(() => probeContexts.length === 1, 'native helper dynamic tool did not reach its actual boundary')
    held = await boundary.holdManagedParticipant(rootId)
    const childDuringTool = await fresh(childId)
    assert.ok(childDuringTool.control && childDuringTool.control.admittedTools > 0)
    assert.ok((held.familyAdmittedTools ?? 0) >= childDuringTool.control.admittedTools)
    assert.equal(held.admittedTools, 0, 'child tool was falsely attributed to the root Session')
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'retained_execution')
    probeRelease.release()
    await until(async () => {
      const control = (await fresh(rootId)).control!
      return control.familyAdmittedTools === 0 && (control.familyWaitingInference ?? 0) > 0
    }, 'released child tool did not settle behind the family hold')
    assert.equal(counts.get(childId), 1, 'held helper continued model inference')
    await boundary.resumeManagedParticipant(rootId, participant, t.signal)
    const second = await nextChildCall(childId, 2)
    assert.ok(hasOutput(second.body, 'organic-helper-read'), 'original dynamic read output was lost')

    phase = 'separate_child_command_and_cell_custody'
    answer(second, custom(second, CELL_CALL, '// @exec: {"yield_time_ms": 10000, "max_output_tokens": 500}\n'
      + `text(await tools.exec_command(${JSON.stringify({ cmd: COMMAND, workdir: workspace,
        shell: '/bin/sh', login: false, yield_time_ms: 1000, max_output_tokens: 100 })}));\n`
      + 'yield_control(); await new Promise(resolve => setTimeout(resolve, 2000)); text("ORGANIC_HELPER_CELL_FINISHED");'))
    const third = await nextChildCall(childId, 3)
    assert.ok(hasOutput(third.body, CELL_CALL))
    await boundary.holdManagedParticipant(rootId)
    const family = await fresh(rootId)
    const helper = family.internalHelpers?.find(row => row.threadId === childId)
    assert.ok(helper?.control && family.control)
    assert.notEqual(helper.control.custodyId, family.control.custodyId)
    assert.deepEqual(family.control.unresolvedCodeModeExecutions, [])
    assert.deepEqual(family.commands, [])
    const cell = helper.control.unresolvedCodeModeExecutions.find(row => row.callId === CELL_CALL)
    assert.ok(cell?.cellId, 'child retained cell was absent from its original custody')
    const commands = await boundary.listManagedCommands(childId, { custodyId: helper.control.custodyId,
      afterCommandSequence: 0, limit: 10, expectedSourceCommand: COMMAND }, t.signal)
    assert.equal(commands.commands.length, 1)
    const command = commands.commands[0]!
    assert.equal(command.sourceCommandMatches, true)
    assert.equal(command.turnId, cell.turnId)
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'retained_execution')
    fs.writeFileSync(path.join(workspace, 'organic-helper-command-release'), 'complete the original fixture command\n', { flag: 'wx', mode: 0o600 })
    const commandOperation = { operationId: 'organic-helper-poll-command', custodyId: helper.control.custodyId,
      itemId: command.itemId, processId: command.processId }
    let commandOutcome = await boundary.controlManagedCommand(childId, { ...commandOperation, action: 'poll' })
    await until(async () => {
      if (commandOutcome.state === 'completed' && commandOutcome.result?.exited
          && commandOutcome.result.descendantStatus === 'settled') return true
      commandOutcome = await boundary!.controlManagedCommand(childId, { ...commandOperation, action: 'readOperation' })
      return commandOutcome.state === 'completed' && commandOutcome.result?.exited === true
        && commandOutcome.result.descendantStatus === 'settled'
    }, 'original helper command did not finish cooperatively with settled descendants')
    assert.equal(commandOutcome.result?.exitCode, 0)
    assert.ok(commandOutcome.result?.output.includes('ORGANIC_HELPER_COMMAND_FINISHED'))
    let terminal = false
    let collectionCount = 0
    let collectedText = ''
    const collectionBoundary = boundary
    const collectionRoot = root
    const cellBinding = { custodyId: helper.control.custodyId,
      turnId: cell.turnId, callId: cell.callId, cellId: cell.cellId }
    await until(async () => {
      collectionCount++
      const operation = { operationId: `organic-helper-cell-${collectionCount}`, ...cellBinding }
      const result = await collectionBoundary.controlManagedCodeMode(childId, { ...operation, action: 'poll' })
      assert.equal(result.state, 'completed')
      assert.ok(result.result && result.result.source === 'live')
      assert.equal(result.result.cellId, cellBinding.cellId)
      const response = object(result.result.runtimeResponse)
      const payload = object(response.Result ?? response.Yielded)
      for (const item of payload.content_items ?? []) if (item.type === 'input_text') collectedText += item.text
      // Retain the exact original owner receipt before acknowledging consumption.
      fs.writeFileSync(path.join(collectionRoot, `${operation.operationId}.json`), JSON.stringify(result) + '\n', { flag: 'wx', mode: 0o600 })
      const acknowledged = await collectionBoundary.controlManagedCodeMode(childId, { ...operation, action: 'acknowledge' })
      assert.equal(acknowledged.result?.acknowledged, true)
      terminal = result.result.terminal
      return terminal
    }, 'original helper code-mode execution did not finish')
    assert.ok(collectedText.includes('ORGANIC_HELPER_CELL_FINISHED'))
    assert.deepEqual((await fresh(childId)).control!.unresolvedCodeModeExecutions, [])
    answer(third, message('ORGANIC_HELPER_FINAL_OUTPUT: original command and cell settled.'))
    await until(() => completedTurns.some(row => row.threadId === childId && row.status === 'completed'), 'child final turn did not complete')
    await until(() => materials.some(row => row.childThreadId === childId && row.materialKind === 'output'), 'child output was not offered for custody')
    // The exact V2 assignment envelope was checked in the first child request
    // and remains in native history. Its opaque payload is not plaintext Core
    // assignment material; the actual readable child output is captured above.
    assert.equal((await boundary.parkManagedParticipant(rootId, 'operator_stop')).state, 'parked')

    phase = 'negative_effort_override'
    await boundary.resumeManagedParticipant(rootId, participant, t.signal)
    await until(async () => {
      const control = (await fresh(rootId)).control!
      return control.familyAdmittedTools === 0 && control.familyActiveInference === 0 && control.familyWaitingInference === 0
    }, 'original helper completion did not settle before negative request')
    const before = providerCalls.length
    const priorCompleted = completedTurns.length
    let rejectedBeforeTurn = false
    let failedTurnId: string | null = null
    try {
      const started = await boundary.rpc('turn/start', { threadId: rootId, effort: 'medium',
        input: [{ type: 'text', text: 'Intentional incompatible fixture effort.', text_elements: [] }] })
      assert.ok(started.turn?.id)
      failedTurnId = started.turn.id
    } catch (error) {
      rejectedBeforeTurn = error instanceof Error && /Ultra|required reasoning policy/.test(error.message)
    }
    await until(() => rejectedBeforeTurn || nativeClosed || completedTurns.slice(priorCompleted)
      .some(row => row.turnId === failedTurnId && row.status === 'failed'), 'incompatible effort did not fail or contain its native turn')
    if (!rejectedBeforeTurn && !policyRejectionObserved && !policyStopObserved && boundary.isReady()) {
      const read = await boundary.rpc('thread/read', { threadId: rootId, includeTurns: true })
      const failed = read.thread?.turns?.find((row: Wire) => row.id === failedTurnId)
      policyRejectionObserved = /Ultra|required reasoning policy/.test(JSON.stringify(failed?.error))
    }
    assert.ok(rejectedBeforeTurn || policyRejectionObserved || policyStopObserved, 'negative request failed for an unrelated reason')
    if (policyStopObserved) {
      // The callback observes the original containment before its native archive
      // finishes. Join that same root operation before treating it as closed.
      const contained = await boundary.stopBoundedGoalEpoch(rootId, 'model_contract_violation')
      assert.equal(contained.threadId, rootId)
      assert.equal(contained.descendantsContained, 1)
      const terminal = await boundary.readGoalEpochState(rootId)
      assert.equal(terminal.activeTurnId, null)
      assert.deepEqual(terminal.descendants.map(member => ({ threadId: member.threadId,
        parentThreadId: member.parentThreadId, activeTurnId: member.activeTurnId, status: member.status })),
      [{ threadId: childId, parentThreadId: rootId, activeTurnId: null, status: 'archived' }])
      policyContainmentCompleted = true
    }
    assert.equal(providerCalls.length, before, 'incompatible reasoning effort reached HTTP')
    const summary = { schema_version: 'workstation_control.organic_helper_boundary_native.v1',
      catalog_sha256: createHash('sha256').update(catalogBytes).digest('hex'),
      root_thread_id: rootId, child_thread_id: childId, requested_root_effort: 'ultra', requested_helper_effort: 'ultra',
      wire_effort: 'xhigh', actual_provider_requests: providerCalls.length, child_dynamic_reads: probeContexts.length,
      assignment_evidence: 'Exact native V2 parent/recipient envelope and known synthetic marker; opaque payload retained in native history, not readable Core assignment capture.',
      separate_command_and_cell_custody: true, lower_effort_override_provider_requests: 0,
      scope: 'Credentialless scripted native/Boundary behavior; no provider account or mathematical effectiveness claim.' }
    fs.writeFileSync(path.join(root, 'qualification.json'), JSON.stringify(summary, null, 2) + '\n', { flag: 'wx', mode: 0o600 })
    passed = true
    t.diagnostic(JSON.stringify(summary))
  } catch (error) {
    if (root) fs.writeFileSync(path.join(root, 'failure.json'), JSON.stringify({ phase,
      message: error instanceof Error ? error.message : String(error),
      stack: error instanceof Error ? error.stack : null }, null, 2) + '\n', { flag: 'wx', mode: 0o600 })
    throw privateFailure(phase, providerFailure ?? error)
  } finally {
    cleaning = true
    probeRelease.release()
    if (root) {
      const release = path.join(root, 'workspace', 'organic-helper-command-release')
      if (fs.existsSync(path.dirname(release)) && !fs.existsSync(release)) fs.writeFileSync(release, 'fixture cleanup\n', { flag: 'wx', mode: 0o600 })
    }
    for (const call of pending) if (!call.answered && !call.response.destroyed) answer(call, message('Fixture cleanup'))
    const cleanupErrors: unknown[] = []
    const retainedIdentity = identity as ManagedParticipantMaterializedIdentity | null
    if (boundary && retainedIdentity && boundary.isReady() && !policyContainmentCompleted) {
      try { await boundary.holdManagedParticipant(retainedIdentity.threadId) } catch (error) { cleanupErrors.push(error) }
      try { await boundary.retireManagedParticipant(retainedIdentity.threadId,
        { interrupt: !passed || phase === 'negative_effort_override' }) } catch (error) { cleanupErrors.push(error) }
    }
    try { await boundary?.stop() } catch (error) { cleanupErrors.push(error) }
    if (homeChanged) {
      if (priorHome === undefined) delete process.env.CODEX_HOME
      else process.env.CODEX_HOME = priorHome
    }
    if (server) {
      server.closeAllConnections()
      await new Promise<void>(resolve => server!.close(() => resolve()))
    }
    // Keep the exact original fixture/history and receipts with the staging run.
    if (root) t.diagnostic(`Original organic-helper native fixture retained at ${root}`)
    if (cleanupErrors.length) {
      if (root) fs.writeFileSync(path.join(root, 'cleanup-failure.json'), JSON.stringify({ phase,
        errors: cleanupErrors.map(error => ({
          name: error instanceof Error ? error.name : null,
          message: error instanceof Error ? error.message : String(error),
          stack: error instanceof Error ? error.stack : null,
        })),
      }, null, 2) + '\n', { flag: 'wx', mode: 0o600 })
      const failure = privateFailure('cleanup', cleanupErrors[0])
      if (passed) throw failure
      t.diagnostic(failure.message)
    }
  }
})
